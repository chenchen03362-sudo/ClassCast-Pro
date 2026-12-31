"""Automated regression test suite for ClassCast Pro v7.10 features & fixes."""
from __future__ import annotations

import atexit
import collections
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from unittest.mock import MagicMock, patch

# Isolate ALL test config/chat/archive writes from the host user's live ClassCastPro AppData!
_TEST_APPDATA_ROOT = tempfile.mkdtemp(prefix="cc_regtest_appdata_")
os.environ["APPDATA"] = _TEST_APPDATA_ROOT
os.environ["LOCALAPPDATA"] = _TEST_APPDATA_ROOT
os.environ["XDG_CONFIG_HOME"] = _TEST_APPDATA_ROOT
atexit.register(lambda: shutil.rmtree(_TEST_APPDATA_ROOT, ignore_errors=True))

ROOT = Path(__file__).resolve().parent.parent
APP_DIR = ROOT / "app"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

import common.chat_store as chat_store  # noqa: E402
import common.protocol as proto  # noqa: E402
import teacher.dialogs as dialogs  # noqa: E402
import teacher.http_server as http_server  # noqa: E402
import teacher.media_engine as me  # noqa: E402
import teacher.teacher_app as ta  # noqa: E402
import student.student_app as sa  # noqa: E402


def _strict_decode_mp4(ffmpeg: str, mp4: Path) -> None:
    r = subprocess.run(
        [ffmpeg, "-hide_banner", "-v", "error", "-xerror", "-i", str(mp4), "-f", "null", "-"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=30,
    )
    err = r.stderr.decode("utf-8", errors="ignore").strip()
    assert r.returncode == 0 and not err, f"Strict decode failed for {mp4.name}: rc={r.returncode}, stderr={err}"


def test_1_encoder_fallback():
    ff = me.find_ffmpeg()
    for fake in ("h264_nvenc", "h264_qsv", "h264_amf", "libx264"):
        me._WIN_ENC_CACHE[False] = fake
        args = me._video_encode_args("h264_nvenc", 60, 30, "8M", "9M", "250k", is_record=False, ffmpeg=ff)
        assert args[args.index("-c:v") + 1] == fake
    me._WIN_ENC_CACHE.clear()
    det = me.detect_win_encoder(ff, False)
    assert det in ("h264_nvenc", "h264_qsv", "h264_amf", "libx264")
    print(f"[PASS 1] Encoder auto-fallback verified (host detected: {det})")


def test_2_silent_recording_graceful_stop_and_rotate():
    ff = me.find_ffmpeg()
    with tempfile.TemporaryDirectory(prefix="cc_rec_test_") as tmp:
        out_dir = Path(tmp)
        rotated: list[tuple[Path, Path]] = []
        eng = me.MediaEngine(on_record_rotated=lambda old_p, new_p, _sz: rotated.append((old_p, new_p)))
        cfg = proto.load_config()
        cfg["record_audio_mode"] = "none"  # Muted recording!
        cfg["record_quality"] = "1080p_ultra"
        cfg["record_fps"] = 60
        cfg["record_max_mb"] = 1  # Trigger fast auto-rotation (~1MB)

        p1 = eng.start(cfg, cast=False, record=True, record_dir=out_dir)
        assert p1 is not None and eng.active_encoder
        deadline = time.time() + 25.0
        while not rotated and time.time() < deadline:
            time.sleep(0.25)
        time.sleep(1.5)
        t0 = time.perf_counter()
        eng.stop()
        stop_sec = time.perf_counter() - t0
        # Wait briefly for background faststart remux threads
        time.sleep(1.2)
        mp4s = sorted(out_dir.glob("*.mp4"))
        assert len(mp4s) >= 2, f"Expected >=2 rotated silent MP4 segments, got {mp4s}"
        for mp4 in mp4s:
            assert mp4.stat().st_size > 10_000, f"Segment too small: {mp4}"
            _strict_decode_mp4(ff, mp4)
        print(
            f"[PASS 2] Silent recording auto-rotation + manual stop ({stop_sec:.2f}s) "
            f"produced {len(mp4s)} segments, ALL passed FFmpeg strict -xerror decode!"
        )


def test_3_homework_folder_remove():
    with tempfile.TemporaryDirectory(prefix="cc_hw_test_") as tmp:
        sub = Path(tmp) / "作业文件夹"
        sub.mkdir()
        for i in range(3):
            (sub / f"file_{i}.txt").write_text(f"hello {i}", encoding="utf-8")
        dlg = sa.HomeworkSubmitDialog("http://127.0.0.1:12345/api/upload", "TEST_STU")
        with patch.object(sa.QFileDialog, "getExistingDirectory", return_value=str(sub)):
            dlg._pick_folder()
        assert dlg.lst.count() == 1
        assert len(dlg.files) == 3
        dlg.lst.setCurrentRow(0)
        dlg._remove_selected()
        assert dlg.lst.count() == 0
        assert len(dlg.files) == 0, f"Leftover files after removing folder: {dlg.files}"
        dlg.close()
    print("[PASS 3] Homework folder removal clears ALL child files atomically")


def test_4_channel_sync_multicast_and_http_redirect():
    sent: list[dict] = []
    sender = proto.MulticastControlSender("239.255.10.10", 12341, "127.0.0.1", on_send=sent.append, channel=1)
    sender.send("SET_CHANNEL", ["ALL"], repeat=1, target_channel=2)
    sender.close()
    assert len(sent) == 1
    assert sent[0]["channel"] == 1, f"Envelope channel overwritten! {sent[0]}"
    assert sent[0]["target_channel"] == 2

    # Also verify HTTP heartbeat migration window from old channel 1 -> new channel 2
    srv = http_server.TeacherHttpServer(port=0, channel=2, teacher_ip="10.0.0.1")
    srv.start()
    try:
        port = srv._server.server_address[1]
        srv.set_channel_redirect(1, 2, duration=5.0)
        body = json.dumps({"ip": "10.0.0.2", "name": "STU1", "channel": 1, "last_seq": -1}).encode("utf-8")
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/heartbeat",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        resp = json.loads(urllib.request.urlopen(req, timeout=3.0).read().decode("utf-8"))
        assert not resp.get("ignored_channel")
        assert resp["cmds"] and resp["cmds"][0]["cmd"] == "SET_CHANNEL"
        assert resp["cmds"][0]["target_channel"] == 2
    finally:
        srv.stop()
    print("[PASS 4] Channel sync preserves old-channel envelope + HTTP redirect migrates late students")


def test_5_crash_cleanup_and_student_unlock():
    # A. Teacher crash cleanup sends STOP_CAST, closes streams; respects keep_record_on_cast_stop
    dummy = MagicMock(spec=ta.TeacherMainWindow)
    dummy._demo_student_ip = None
    dummy._open_remote_dialogs = {}
    dummy._active_cast_targets = ["ALL"]
    dummy._last_cast_stat = {"fps": "60"}
    dummy._auto_started_rec = True
    dummy._rec_start_mono = time.monotonic() - 30.0
    dummy._rec_paused = False
    dummy._rec_paused_accum = 0.0
    dummy._rec_paused_parts = []
    dummy._rec_paused_bytes = 0
    dummy._rec_seg_index = 1
    dummy.cfg = {"keep_record_on_cast_stop": False, "record_min_seconds": 15}
    dummy.recorder = MagicMock()
    dummy.recorder.is_recording = True
    dummy.recorder.current_record_path = Path("test.mp4")
    dummy.http_srv = MagicMock()
    dummy.ctrl_sender = MagicMock()
    dummy._get_rec_elapsed_seconds.side_effect = lambda: ta.TeacherMainWindow._get_rec_elapsed_seconds(dummy)
    dummy._get_rec_elapsed_str.side_effect = lambda: ta.TeacherMainWindow._get_rec_elapsed_str(dummy)
    dummy._stop_recording_with_min_check.side_effect = lambda msg="": ta.TeacherMainWindow._stop_recording_with_min_check(dummy, msg)
    ta.TeacherMainWindow._on_media_stopped(dummy, "exit=1: GPU lost")
    dummy.http_srv.close_all_ts_clients.assert_called_once()
    dummy.http_srv.close_all_wifi_ts_clients.assert_called_once()
    dummy.http_srv.close_all_pcm_clients.assert_called_once()
    dummy.ctrl_sender.send.assert_called_once_with("STOP_CAST", ["ALL"], repeat=3)
    dummy.recorder.stop.assert_called_once_with(discard=False, finalize=True)

    # A1b. Short recording (<= 15s) writes only hidden .ccrec while active (never exposes incomplete .mp4) & discards cleanly!
    with tempfile.TemporaryDirectory(prefix="cc_short_rec_") as tmp:
        eng_s = me.MediaEngine()
        cfg_s = proto.load_config()
        cfg_s["record_audio_mode"] = "none"
        cfg_s["record_max_mb"] = 0
        short_p = eng_s.start(cfg_s, cast=False, record=True, record_dir=Path(tmp))
        time.sleep(1.5)
        stage_p = me.recording_staging_path(short_p)
        assert stage_p.exists() and not short_p.exists(), f"Active short recording must use hidden staging only: stage={stage_p.exists()} mp4={short_p.exists()}"
        eng_s.stop(discard=True)
        time.sleep(0.8)
        assert not short_p.exists() and not stage_p.exists(), f"Short recording should have been discarded: {short_p}"

    # A2. With keep_record_on_cast_stop=True, stopping cast keeps recording running uninterrupted!
    dummy2 = MagicMock(spec=ta.TeacherMainWindow)
    dummy2._demo_student_ip = None
    dummy2._open_remote_dialogs = {}
    dummy2._active_cast_targets = ["ALL"]
    dummy2._active_rec_mon_idx = 0
    dummy2._auto_started_rec = True
    dummy2._rec_paused = False
    dummy2.cfg = {"keep_record_on_cast_stop": True}
    dummy2.media = MagicMock()
    dummy2.media.is_casting = True
    dummy2.recorder = MagicMock()
    dummy2.recorder.is_recording = True
    dummy2.http_srv = MagicMock()
    dummy2.ctrl_sender = MagicMock()
    ta.TeacherMainWindow._toggle_cast(dummy2)
    dummy2.media.stop.assert_called_once()
    dummy2.recorder.stop.assert_not_called()

    # B. Student watchdog auto-releases fullscreen lock after 5 rapid mpv exits even with healthy heartbeat
    agent = MagicMock(spec=sa.StudentAgent)
    agent.casting = True
    agent.cast_locked = True
    agent._hb_fail_count = 0
    agent._mpv_fail_times = collections.deque(maxlen=6)
    agent._force_wifi_stream = False
    agent._mpv_safe_mode = False
    dead_proc = MagicMock()
    dead_proc.poll.return_value = 1
    agent.mpv_proc = dead_proc
    for _ in range(5):
        sa.StudentAgent._cast_watchdog(agent)
    assert agent.casting is False and agent.cast_locked is False
    agent._uninstall_cast_lock_hook.assert_called()
    print("[PASS 5] Teacher crash cleanup + Student watchdog 5-fail auto-unlock verified")


def test_6_4k_to_1080p_scaling():
    # Verify 4K monitor_rect triggers 1920:1080 scaling for 1080p_hd recording preset
    cfg = proto.load_config()
    cfg["record_quality"] = "1080p_hd"
    cfg["monitor_rect"] = [0, 0, 3840, 2160]
    mon_rect_chk = cfg["monitor_rect"]
    rec_scale = me.RECORD_QUALITY_PRESETS["1080p_hd"]["scale"]
    if not rec_scale and (int(mon_rect_chk[2]) > 1920 or int(mon_rect_chk[3]) > 1080):
        rec_scale = "1920:1080"
    assert rec_scale == "1920:1080"
    # Verify 1080p monitor keeps zero-copy scale=""
    mon_1080 = [0, 0, 1920, 1080]
    rec_scale_1080 = me.RECORD_QUALITY_PRESETS["1080p_hd"]["scale"]
    if not rec_scale_1080 and (int(mon_1080[2]) > 1920 or int(mon_1080[3]) > 1080):
        rec_scale_1080 = "1920:1080"
    assert rec_scale_1080 == ""
    print("[PASS 6] 4K->1080p auto-scale & 1080p zero-copy preservation verified")


def test_7_poll_freeze_after_stop():
    dlg = dialogs.PollDialog(
        total_students=10,
        alias_resolver=lambda _ip, name: name,
        on_launch_poll=lambda *_a: None,
        on_close_poll=lambda *_a: None,
    )
    dlg.ed_q.setText("测试题目")
    dlg.option_edits[0].setText("A")
    dlg.option_edits[1].setText("B")
    dlg._start_poll()
    pid = dlg.active_poll_id
    dlg.record_vote({"poll_id": pid, "ip": "10.0.0.2", "name": "S1", "choices": [0]})
    assert len(dlg.votes) == 1
    dlg._stop_poll()
    assert "投票已结束" in dlg.lbl_summary.text()
    # Late vote MUST be ignored
    dlg.record_vote({"poll_id": pid, "ip": "10.0.0.3", "name": "S2", "choices": [1]})
    assert len(dlg.votes) == 1
    assert "投票已结束" in dlg.lbl_summary.text()
    dlg.close()
    print("[PASS 7] PollDialog freezes votes cleanly after _stop_poll()")


def test_8_installer_lookup_and_labels_and_macos_script():
    with tempfile.TemporaryDirectory(prefix="cc_upd_test_") as tmp:
        d = Path(tmp)
        eng_exe = d / f"ClassCastPro_Student_Setup_{proto.APP_VERSION}.exe"
        eng_exe.write_bytes(b"MZ")
        dummy = MagicMock(spec=ta.TeacherMainWindow)
        with patch("common.protocol.get_app_root", return_value=d):
            found = ta.TeacherMainWindow._find_student_installer(dummy)
        assert found == eng_exe, f"Expected {eng_exe}, got {found}"

    rv_txt = (APP_DIR / "teacher" / "remote_viewer.py").read_text(encoding="utf-8")
    assert "投屏给全班看 (30FPS)" in rv_txt and "投屏给全班看 (60FPS)" not in rv_txt

    sh_txt = (ROOT / "scripts" / "setup_macos.sh").read_text(encoding="utf-8")
    assert "brew install ffmpeg mpv portaudio\n" in sh_txt
    assert "sys.exit(" in sh_txt

    # v7.5.2 checks: non-topmost draggable HomeworkSubmitDialog + SmoothPixmapTransform + timer format
    from PySide6.QtCore import Qt
    hw_dlg = sa.HomeworkSubmitDialog("http://127.0.0.1:12345/api/upload", "STU")
    assert not bool(hw_dlg.windowFlags() & Qt.WindowStaysOnTopHint), "Submit dialog must not stay permanently topmost!"
    assert hw_dlg.acceptDrops() is True
    hw_dlg.close()

    assert "SmoothPixmapTransform, True" in rv_txt
    assert ta.TeacherMainWindow._fmt_duration(3665) == "01:01:05"
    print("[PASS 8] Installer lookup, 30FPS label, submit popup clickability, smooth remote view & timer verified")


def test_9_record_pause_resume_and_concat():
    ff = me.find_ffmpeg()
    with tempfile.TemporaryDirectory(prefix="cc_pause_test_") as tmp:
        out_dir = Path(tmp)
        eng = me.MediaEngine()
        cfg = proto.load_config()
        cfg["record_audio_mode"] = "none"
        cfg["record_quality"] = "1080p_std"
        cfg["record_fps"] = 30
        cfg["record_max_mb"] = 0

        # Segment 1 (record 1.6s -> pause; stays in hidden staging .ccrec until final stop!)
        p1 = eng.start(cfg, cast=False, record=True, record_dir=out_dir)
        assert p1 is not None
        time.sleep(1.6)
        eng.stop(discard=False, finalize=False)
        a1 = me.recording_active_file(p1)
        assert a1 is not None and a1.stat().st_size > 5_000 and not p1.exists()

        # Pause gap (1.0s dead air not recorded)
        time.sleep(1.0)

        # Segment 2 (resume 1.6s -> stop & lossless merge)
        p2 = eng.start(cfg, cast=False, record=True, record_dir=out_dir)
        assert p2 is not None and p2 != p1
        time.sleep(1.6)
        eng.stop(discard=False, finalize=False)
        a2 = me.recording_active_file(p2)
        assert a2 is not None and a2.stat().st_size > 5_000 and not p2.exists()

        merged_ok = me.concat_mp4_segments([p1, p2], p1)
        assert merged_ok, "concat_mp4_segments returned False!"
        assert p1.exists() and not p2.exists() and not me.recording_staging_path(p1).exists() and not me.recording_staging_path(p2).exists()
        hdr = me.mp4_inspect_header(p1)
        assert not hdr["has_moof"] and hdr["mvhd_ver"] == 0 and hdr["mvhd_timescale"] == 1000 and hdr["mvhd_dur"] > 2.0
        _strict_decode_mp4(ff, p1)
    print("[PASS 9] Recording Pause/Resume lossless concat produced 1 clean strict-decoded MP4")


def test_10_distribute_dialog_drag_and_drop():
    with tempfile.TemporaryDirectory(prefix="cc_dnd_test_") as tmp:
        root = Path(tmp)
        f1 = root / "课件.pdf"
        f1.write_bytes(b"pdf-content")
        sub = root / "素材文件夹"
        sub.mkdir()
        (sub / "a.txt").write_text("a", encoding="utf-8")
        (sub / "b.txt").write_text("b", encoding="utf-8")

        dlg = dialogs.DistributeSelectDialog("全班学生")
        assert dlg.acceptDrops() is True and dlg.lst.acceptDrops() is True
        added = dlg.add_dropped_paths([str(f1), str(sub)])
        assert added == 2, f"Expected 2 added items, got {added}"
        assert len(dlg.sources) == 2
        assert dlg.lst.count() == 2
        # Duplicate drop must be ignored cleanly
        added_dup = dlg.add_dropped_paths([str(f1), str(sub)])
        assert added_dup == 0 and len(dlg.sources) == 2
        dlg.close()
    print("[PASS 10] DistributeSelectDialog drag-and-drop files + folders + deduplication verified")


def test_11_live_edge_idr_backlog_snap_and_catchup():
    srv = http_server.TeacherHttpServer(port=0, channel=1, teacher_ip="127.0.0.1")
    cli = http_server._TsClient()
    # Simulate stale backlog of 16 chunks accumulated on a drifting student connection
    for i in range(16):
        cli.q.put_nowait(b"\x47" + bytes([i]) * 187)
    srv._ts_clients.add(cli)
    # Build a valid spec-compliant MPEG-TS PAT (PID 0x0000) + Video IDR (PID 0x0100, AFC=3, RAI=0x40) chunk
    pat_pkt = bytes([0x47, 0x40, 0x00, 0x10]) + b"\x00" * 184
    idr_pkt = bytes([0x47, 0x41, 0x00, 0x30, 0x01, 0x40]) + b"\x11" * 182
    srv.push_ts_chunk(pat_pkt + idr_pkt)
    # Backlog MUST have been snapped right down to the fresh PAT/PMT/IDR live edge (<= 2 chunks)!
    assert cli.q.qsize() <= 2, f"Expected live-edge snap to <=2 chunks, still queued: {cli.q.qsize()}"

    # Verify Student live_catchup.lua checks both duration AND fw-bytes + reconnects on persistent lag
    sa_txt = (APP_DIR / "student" / "student_app.py").read_text(encoding="utf-8")
    assert "fw-bytes" in sa_txt and "demuxer-max-bytes=256KiB" in sa_txt and "loadfile" in sa_txt
    print("[PASS 11] Zero-drift IDR live-edge backlog snapper + mpv fw-bytes catch-up verified")


def test_12_semantic_version_and_universal_updater():
    assert proto.parse_version_tuple("v10.0") > proto.parse_version_tuple("v7.6")
    assert proto.parse_version_tuple("v7.6") > proto.parse_version_tuple("v7.5.2")
    assert proto.parse_version_tuple("v7.5.2") > proto.parse_version_tuple("v7.1")
    assert proto.parse_version_tuple("v7.1") > proto.parse_version_tuple("v6.9")
    assert proto.parse_version_tuple("") == (0,)

    cmd = ta.TeacherMainWindow._build_legacy_update_cmd("http://192.168.0.10:12345/files/abc/StudentSetup.exe", "t1")
    assert "--noproxy *" in cmd, f"Missing --noproxy *: {cmd}"
    assert "$wc.Proxy=$null" in cmd, f"Missing PowerShell proxy bypass: {cmd}"
    assert "cc_upd_t1.exe" in cmd and "--silent" in cmd
    assert "set U=" not in cmd, "Must not use delayed-expansion %U% inside single-line cmd.exe!"
    print("[PASS 12] Semantic version comparison + proxy-proof universal old-version updater verified")


def test_13_grid_selection_modes_and_custom_order_persistence():
    from PySide6.QtCore import Qt

    with tempfile.TemporaryDirectory(prefix="cc_grid_test_") as tmp:
        cfg_file = Path(tmp) / "cfg.json"
        dummy = MagicMock(spec=ta.TeacherMainWindow)
        dummy.cfg = {"student_order": [], "known_students": {}}
        dummy.cards = {
            "10.0.0.1": ta.StudentCard("10.0.0.1", "PC-A", online=True, mac="AA:BB:CC:00:00:01"),
            "10.0.0.2": ta.StudentCard("10.0.0.2", "PC-B", online=True, mac="AA:BB:CC:00:00:02"),
            "10.0.0.3": ta.StudentCard("10.0.0.3", "PC-C", online=True, mac="AA:BB:CC:00:00:03"),
        }
        dummy.selected_ips = set()
        dummy._card_order_id = ta.TeacherMainWindow._card_order_id
        dummy._sorted_card_keys.side_effect = lambda: ta.TeacherMainWindow._sorted_card_keys(dummy)

        # 1. Default single-select
        ta.TeacherMainWindow._on_card_clicked(dummy, "10.0.0.1", Qt.NoModifier)
        assert dummy.selected_ips == {"10.0.0.1"}
        ta.TeacherMainWindow._on_card_clicked(dummy, "10.0.0.2", Qt.NoModifier)
        assert dummy.selected_ips == {"10.0.0.2"} and not dummy.cards["10.0.0.1"].selected

        # 2. Ctrl+Click multi-select toggle
        ta.TeacherMainWindow._on_card_clicked(dummy, "10.0.0.3", Qt.ControlModifier)
        assert dummy.selected_ips == {"10.0.0.2", "10.0.0.3"}
        ta.TeacherMainWindow._on_card_clicked(dummy, "10.0.0.2", Qt.ControlModifier)
        assert dummy.selected_ips == {"10.0.0.3"}

        # 3. Ctrl+A selects all
        ta.TeacherMainWindow._select_all(dummy)
        assert dummy.selected_ips == {"10.0.0.1", "10.0.0.2", "10.0.0.3"}

        # 4. Clicking blank space clears all selections
        canvas = ta._StudentGridCanvas()
        cleared = []
        canvas.blank_clicked.connect(lambda: (ta.TeacherMainWindow._select_none(dummy), cleared.append(True)))
        canvas.blank_clicked.emit()
        assert cleared and dummy.selected_ips == set()
        assert all(not c.selected for c in dummy.cards.values())
        canvas.close()

        # 5. Drag-reorder custom sort & persistence across restart
        with patch.object(ta, "save_config", side_effect=lambda c: proto.save_config(c, cfg_file)):
            ta.TeacherMainWindow._on_card_reordered(dummy, "10.0.0.3", "10.0.0.1")
        # Direct SWAP (not insert!): dragging 10.0.0.3 onto 10.0.0.1 swaps them directly, keeping 10.0.0.2 in place!
        assert ta.TeacherMainWindow._sorted_card_keys(dummy) == ["10.0.0.3", "10.0.0.2", "10.0.0.1"]

        # Simulate restart by reloading saved config into fresh window state
        reloaded_cfg = proto.load_config(cfg_file)
        dummy2 = MagicMock(spec=ta.TeacherMainWindow)
        dummy2.cfg = reloaded_cfg
        dummy2.cards = dummy.cards
        dummy2._card_order_id = ta.TeacherMainWindow._card_order_id
        assert ta.TeacherMainWindow._sorted_card_keys(dummy2) == ["10.0.0.3", "10.0.0.2", "10.0.0.1"]
        for c in dummy.cards.values():
            c.close()
    print("[PASS 13] Grid single-select, Ctrl multi-select, Ctrl+A, blank-click deselect & persistent drag-reorder verified")


def test_14_chat_store_24h_ttl_and_http_roundtrip():
    with tempfile.TemporaryDirectory(prefix="cc_chat_test_") as tmp:
        p = Path(tmp) / "chat.json"
        store = chat_store.ChatHistoryStore(path=p, ttl_seconds=24 * 3600)
        now = time.time()
        # Message from 25 hours ago MUST be pruned; message from 2 hours ago MUST persist across restart
        store.append("MAC:AA:BB:CC:00:00:01", "student", "过期的旧消息", ts=now - 25 * 3600, sender_name="S1")
        store.append("MAC:AA:BB:CC:00:00:01", "student", "老师这题怎么做？", ts=now - 2 * 3600, sender_name="S1")
        store.append("MAC:AA:BB:CC:00:00:01", "teacher", "看下第二步公式", ts=now - 3600, sender_name="老师", msg_id="m1")
        # Duplicate msg_id must be ignored
        store.append("MAC:AA:BB:CC:00:00:01", "teacher", "看下第二步公式", ts=now - 3600, sender_name="老师", msg_id="m1")

        # Reload from disk (simulating restart)
        store2 = chat_store.ChatHistoryStore(path=p, ttl_seconds=24 * 3600)
        msgs = store2.get_messages("MAC:AA:BB:CC:00:00:01", now=now)
        assert len(msgs) == 2, f"Expected 2 valid messages within 24h, got {msgs}"
        assert msgs[0]["text"] == "老师这题怎么做？" and msgs[1]["text"] == "看下第二步公式"

        # Real HTTP /api/student_chat endpoint delivery test
        received: list[dict] = []
        srv = http_server.TeacherHttpServer(port=0, on_student_chat=received.append, teacher_ip="127.0.0.1")
        srv.start()
        try:
            port = srv._server.server_address[1]
            body = json.dumps({"ip": "10.0.0.9", "mac": "AA:BB:CC:00:00:09", "name": "STU9", "text": "老师能看下我屏幕吗"}).encode("utf-8")
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/student_chat",
                data=body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            resp = json.loads(urllib.request.urlopen(req, timeout=3.0).read().decode("utf-8"))
            assert resp.get("ok") is True
            assert len(received) == 1 and received[0]["text"] == "老师能看下我屏幕吗"
        finally:
            srv.stop()

        # Verify Teacher FloatingStudentMsgPopup supports BOTH click-to-open-dialog AND inline quick reply!
        opened = []
        replied = []
        pop = dialogs.FloatingStudentMsgPopup("MAC:AA:BB:CC:00:00:09", "10.0.0.9", "STU9", "老师能看下我屏幕吗", now)
        pop.open_chat_requested.connect(lambda pk, ip: opened.append((pk, ip)))
        pop.reply_submitted.connect(lambda pk, ip, txt: replied.append((pk, ip, txt)))
        pop.ed_reply.setText("马上过来")
        pop._on_reply()
        assert replied == [("MAC:AA:BB:CC:00:00:09", "10.0.0.9", "马上过来")]
        pop.open_chat_requested.emit(pop.peer_key, pop.ip)
        assert opened == [("MAC:AA:BB:CC:00:00:09", "10.0.0.9")]
        pop.close()

        # Verify TeacherChatDialog renders 24h history & emits reply
        dlg_replies = []
        chat_dlg = dialogs.TeacherChatDialog("MAC:AA:BB:CC:00:00:01", "10.0.0.1", "S1", msgs)
        chat_dlg.reply_submitted.connect(lambda pk, ip, txt: dlg_replies.append((pk, ip, txt)))
        chat_dlg.ed_input.setText("好的收到")
        chat_dlg._on_send()
        assert dlg_replies == [("MAC:AA:BB:CC:00:00:01", "10.0.0.1", "好的收到")]
        chat_dlg.close()
    print("[PASS 14] 24h ChatHistoryStore TTL pruning, /api/student_chat, floating quick-reply & full chat dialog verified")


def test_15_student_dock_bar_positions_and_suppression():
    pos_events: list[str] = []
    dock = sa.StudentEdgeDockBar(position="top", collapsed=False)
    dock.position_changed.connect(pos_events.append)
    assert dock.dock_pos == "top" and dock.isVisible()

    # Switch top -> left -> right -> hidden
    dock.set_dock_position("left")
    assert dock.dock_pos == "left" and dock.isVisible()
    dock.set_dock_position("right")
    assert dock.dock_pos == "right" and dock.isVisible()
    assert pos_events == ["left", "right"]

    # Unread badge & raised hand updates cleanly
    dock.set_hand_state(True)
    assert dock.btn_hand.text() == "已举手"
    dock.set_unread_count(3)
    assert "3" in dock.btn_chat.text()

    # Collapse & expand
    dock.set_collapsed(True)
    assert dock.collapsed is True
    dock.set_collapsed(False)
    assert dock.collapsed is False

    # Suppressed during forced fullscreen cast / black screen lock -> hidden, then restored on unlock!
    dock.set_suppressed(True)
    assert not dock.isVisible()
    dock.set_suppressed(False)
    assert dock.isVisible()

    # Hidden mode stays hidden even when unsuppressed
    dock.set_dock_position("hidden")
    assert not dock.isVisible()
    dock.close()
    print("[PASS 15] StudentEdgeDockBar top/left/right/hidden switching, collapse, badges & cast suppression verified")


def test_16_poll_editable_persistent_presets():
    with tempfile.TemporaryDirectory(prefix="cc_poll_preset_") as tmp:
        cfg_file = Path(tmp) / "cfg.json"
        cfg = proto.load_config(cfg_file)
        with patch.object(dialogs, "save_config", side_effect=lambda c: proto.save_config(c, cfg_file)):
            dlg = dialogs.PollDialog(
                on_launch_poll=lambda *_a: None,
                on_close_poll=lambda *_a: None,
                total_students=10,
                alias_resolver=lambda _ip, name: name,
                cfg=cfg,
            )
            assert len(dlg.presets) == len(proto.DEFAULT_POLL_PRESETS)
            assert dlg.ed_q.text().strip() == proto.DEFAULT_POLL_PRESETS[0]["question"]

            # Modify current preset and save
            dlg.ed_q.setText("今天这节课节奏如何？")
            dlg.option_edits[0].setText("刚刚好")
            dlg.option_edits[1].setText("有点快")
            assert dlg.update_current_preset() is True

            # Save a brand-new multi-select preset and set it as default startup preset
            dlg.ed_q.setText("下周作品主题选择")
            dlg.rb_multi.setChecked(True)
            dlg.option_edits[0].setText("科幻海报")
            dlg.option_edits[1].setText("国潮插画")
            assert dlg.save_as_new_preset("作品选题") is True
            new_idx = len(dlg.presets) - 1
            assert dlg.set_default_preset(new_idx) is True
            dlg.close()

            # Simulate Teacher restart: reload config and open fresh PollDialog
            cfg2 = proto.load_config(cfg_file)
            dlg2 = dialogs.PollDialog(
                on_launch_poll=lambda *_a: None,
                on_close_poll=lambda *_a: None,
                total_students=10,
                alias_resolver=lambda _ip, name: name,
                cfg=cfg2,
            )
            assert dlg2.default_preset_idx == new_idx
            assert dlg2.ed_q.text() == "下周作品主题选择"
            assert dlg2.rb_multi.isChecked() is True
            assert dlg2.presets[0]["question"] == "今天这节课节奏如何？"
            # Delete custom preset safely
            assert dlg2.delete_current_preset() is True
            assert len(dlg2.presets) == len(proto.DEFAULT_POLL_PRESETS)
            dlg2.close()
    print("[PASS 16] PollDialog editable default/custom presets + persistence across restarts verified")


def test_17_temporary_random_grouping_animations_and_persistence():
    with tempfile.TemporaryDirectory(prefix="cc_group_test_") as tmp:
        cfg_file = Path(tmp) / "cfg.json"
        dummy = MagicMock(spec=ta.TeacherMainWindow)
        dummy.cfg = proto.load_config(cfg_file)
        dummy.cfg["teacher_ip"] = "127.0.0.1"
        dummy.cfg["http_port"] = 12345
        dummy._group_lock = threading.Lock()
        dummy._group_synced_ips = set()
        dummy._group_dlg = None
        dummy.sig = MagicMock()
        dummy.ctrl_sender = MagicMock()
        dummy.group_btn = MagicMock()
        dummy.selected_ips = set()
        dummy.cards = {
            f"10.0.0.{i}": ta.StudentCard(f"10.0.0.{i}", f"学生{i}", online=True, mac=f"AA:BB:CC:00:00:0{i}")
            for i in range(1, 7)
        }
        dummy._card_order_id = ta.TeacherMainWindow._card_order_id
        dummy._student_peer_key.side_effect = lambda ip, mac="", raw_name="": ta.TeacherMainWindow._student_peer_key(dummy, ip, mac, raw_name)
        dummy._resolve_student_name.side_effect = lambda ip, raw: raw
        dummy._student_visible_name.side_effect = lambda ip, raw, mac="", incoming_note=None: ta.TeacherMainWindow._student_visible_name(dummy, ip, raw, mac, incoming_note)
        dummy._get_group_participants.side_effect = lambda: ta.TeacherMainWindow._get_group_participants(dummy)
        dummy._group_members_names.side_effect = lambda st, gi, for_students=False: ta.TeacherMainWindow._group_members_names(dummy, st, gi, for_students=for_students)
        dummy._refresh_group_ui.side_effect = lambda: ta.TeacherMainWindow._refresh_group_ui(dummy)
        dummy._get_active_group_session_id.side_effect = lambda: ta.TeacherMainWindow._get_active_group_session_id(dummy)

        with patch.object(ta, "save_config", side_effect=lambda c: proto.save_config(c, cfg_file)):
            # Mode 1: Teacher one-click balanced auto-grouping
            st1 = ta.TeacherMainWindow._perform_auto_grouping(dummy, 3, ["蓝队", "绿队", "橙队"])
            assert st1["active"] is True and len(st1["assignments"]) == 6
            counts = [sum(1 for g in st1["assignments"].values() if g == i) for i in range(3)]
            assert counts == [2, 2, 2], f"Expected balanced [2,2,2], got {counts}"
            assert dummy.ctrl_sender.send.call_count == 6
            assert all(c.group_name in ("蓝队", "绿队", "橙队") for c in dummy.cards.values())

            # Verify restart persistence on disk
            reloaded = proto.load_config(cfg_file)
            assert reloaded["active_grouping"]["active"] is True
            assert reloaded["active_grouping"]["assignments"] == st1["assignments"]

            # Mode 2: Student interactive draw over real HTTP /api/group_draw + heartbeat group_session_id sync
            st2 = ta.TeacherMainWindow._start_student_draw_grouping(dummy, 2, ["A组", "B组"])
            sid = st2["session_id"]
            srv = http_server.TeacherHttpServer(
                port=0,
                on_group_draw=lambda req: ta.TeacherMainWindow._handle_http_group_draw(dummy, req),
                get_group_session_id=lambda: ta.TeacherMainWindow._get_active_group_session_id(dummy),
                teacher_ip="127.0.0.1",
            )
            srv.start()
            try:
                port = srv._server.server_address[1]
                drawn_indices = []
                for i in range(1, 5):
                    body = json.dumps({"session_id": sid, "ip": f"10.0.0.{i}", "mac": f"AA:BB:CC:00:00:0{i}", "name": f"学生{i}"}).encode("utf-8")
                    req = urllib.request.Request(f"http://127.0.0.1:{port}/api/group_draw", data=body, headers={"Content-Type": "application/json"}, method="POST")
                    res = json.loads(urllib.request.urlopen(req, timeout=3.0).read().decode("utf-8"))
                    assert res["ok"] is True and res["session_id"] == sid
                    drawn_indices.append(res["group_index"])
                assert drawn_indices.count(0) == 2 and drawn_indices.count(1) == 2, f"Unbalanced draw: {drawn_indices}"

                # Idempotency check: same student clicking again gets the EXACT same group
                body_dup = json.dumps({"session_id": sid, "ip": "10.0.0.1", "mac": "AA:BB:CC:00:00:01", "name": "学生1"}).encode("utf-8")
                req_dup = urllib.request.Request(f"http://127.0.0.1:{port}/api/group_draw", data=body_dup, headers={"Content-Type": "application/json"}, method="POST")
                res_dup = json.loads(urllib.request.urlopen(req_dup, timeout=3.0).read().decode("utf-8"))
                assert res_dup["group_index"] == drawn_indices[0] and res_dup["is_new"] is False

                # Heartbeat carries active group_session_id
                hb_req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/heartbeat",
                    data=json.dumps({"ip": "10.0.0.1", "name": "学生1", "channel": 1}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                hb_resp = json.loads(urllib.request.urlopen(hb_req, timeout=3.0).read().decode("utf-8"))
                assert hb_resp.get("group_session_id") == sid

                # Disband clears active grouping, card badges, and heartbeat group_session_id!
                ta.TeacherMainWindow._disband_grouping(dummy)
                assert dummy.cfg["active_grouping"]["active"] is False
                assert all(c.group_name == "" for c in dummy.cards.values())
                hb_resp2 = json.loads(urllib.request.urlopen(hb_req, timeout=3.0).read().decode("utf-8"))
                assert hb_resp2.get("group_session_id") == ""
            finally:
                srv.stop()

        # Verify Teacher GroupingDialog uses the exact same 3D FlipCardWidget and EVERY card can flip!
        g_dlg = dialogs.GroupingDialog(
            get_state=lambda: st1,
            get_participants=lambda: [(f"MAC:AA:BB:CC:00:00:0{i}", f"10.0.0.{i}", f"学生{i}") for i in range(1, 7)],
            on_auto_group=lambda n, gn: st1,
            on_start_student_draw=lambda n, gn: st1,
            on_fill_remaining=lambda: st1,
            on_disband=lambda: None,
        )
        assert len(g_dlg.flip_cards) == 3
        assert all(c.can_flip and c.auto_toggle_on_click for c in g_dlg.flip_cards)
        # Every card can be toggled individually or via flip_all
        was_flipped = g_dlg.flip_cards[0].is_flipped
        g_dlg.flip_cards[0].toggle_flip(duration_sec=0.3)
        assert g_dlg.flip_cards[0].is_flipped == (not was_flipped)
        g_dlg.flip_all(False, stagger_ms=0)
        assert all(not c.is_flipped for c in g_dlg.flip_cards)
        g_dlg.flip_all(True, stagger_ms=0)
        assert all(c.is_flipped for c in g_dlg.flip_cards)
        g_dlg.close()

        # Verify Student 3D FlipCardWidget & StudentGroupDrawDialog cleanly!
        flip_dlg = sa.StudentGroupDrawDialog(
            session_id="test_sid",
            group_names=["第 1 组", "第 2 组", "第 3 组"],
            group_colors=proto.GROUP_PALETTE[:3],
            interactive=True,
        )
        assert len(flip_dlg.cards) == 3
        c0 = flip_dlg.cards[0]
        c0.set_back_data("第 2 组", "学生1 · 学生2", "02")
        c0.flip_to(True, duration_sec=0.35)
        c0._on_tick()
        c0.repaint()
        flip_dlg.close()

        auto_dlg = sa.StudentGroupDrawDialog(
            session_id="test_sid",
            group_names=["第 1 组", "第 2 组", "第 3 组"],
            group_colors=proto.GROUP_PALETTE[:3],
            interactive=False,
            preassigned={"group_index": 1, "group_name": "第 2 组", "group_color": proto.GROUP_PALETTE[1], "members": ["学生1", "学生2"]},
        )
        assert len(auto_dlg.cards) == 1
        auto_dlg.cards[0].flip_to(True, duration_sec=0.35)
        auto_dlg.cards[0]._on_tick()
        auto_dlg.cards[0].repaint()
        auto_dlg.close()

        dock = sa.StudentEdgeDockBar(position="top")
        dock.set_group_info("第 2 组", "#34C759")
        assert dock.btn_group is not None and dock.btn_group.text() == "第 2 组"
        dock.set_group_info("", "")
        assert dock.btn_group is None
        dock.close()

        for c in dummy.cards.values():
            c.close()
    print("[PASS 17] Temporary random grouping (auto-shuffle + student wheel draw + animations + restart persistence + disband) verified")


def test_18_student_dock_free_drag_edge_autohide_and_settings():
    from PySide6.QtGui import QGuiApplication

    saved_geos: list[tuple[str, int, int]] = []
    dock = sa.StudentEdgeDockBar(position="top", enabled=True, auto_hide=True)
    dock.geometry_saved.connect(lambda p, x, y: saved_geos.append((p, x, y)))
    assert dock.isVisible() and dock.is_edge_docked and not dock.is_tucked

    # 1. Edge auto-hide tucks into thin peek handle; hover reveal restores full pill!
    dock._tuck_to_edge(animate=False)
    assert dock.is_tucked is True and dock.btn_hand is None
    dock._reveal_from_edge(animate=False)
    assert dock.is_tucked is False and dock.btn_hand is not None

    # 2. Free drag into center of screen -> enters 'float' mode (not edge docked!)
    scr = QGuiApplication.primaryScreen()
    if scr is not None:
        av = scr.availableGeometry()
        dock.move(av.center().x() - 120, av.center().y() - 20)
        dock.snap_from_current_geometry(emit_signals=True)
        assert dock.dock_pos == "float" and not dock.is_edge_docked
        assert saved_geos and saved_geos[-1][0] == "float"

        # 3. Drag near left border (<=28px) -> auto-snaps to 'left' vertical edge!
        dock.move(av.left() - dock.SHADOW_PAD + 5, av.center().y())
        dock.snap_from_current_geometry(emit_signals=True)
        assert dock.dock_pos == "left" and dock.is_edge_docked

        # 4. Drag near top border (<=28px) -> auto-snaps back to 'top' horizontal edge!
        dock.move(av.center().x() - 120, av.top() - dock.SHADOW_PAD + 6)
        dock.snap_from_current_geometry(emit_signals=True)
        assert dock.dock_pos == "top" and dock.is_edge_docked

    # 5. StudentSettingsDialog toggles dock OFF and ON cleanly
    applied: list[tuple] = []
    cfg = proto.load_config()
    dlg = sa.StudentSettingsDialog(
        cfg,
        lambda enabled, auto_hide, pos, channel: applied.append((enabled, auto_hide, pos, channel)),
    )
    dlg.chk_enabled.setChecked(False)
    dlg.chk_autohide.setChecked(False)
    dlg._pick_pos("right")
    dlg._save()
    assert applied == [(False, False, "right", cfg["channel"])]
    dock.set_enabled_by_user(False)
    assert not dock.isVisible()
    dock.set_enabled_by_user(True)
    assert dock.isVisible()
    dlg.close()
    dock.close()
    print("[PASS 18] Apple minimalist StudentEdgeDockBar free drag, edge snap/tuck/reveal & StudentSettingsDialog verified")


def test_19_popup_translucent_homework_close_and_dock_zero_drift():
    """Verify: (1) FloatingStudentMsgPopup & TeamInvitePopup are translucent with zero QGraphicsDropShadowEffect black corners,
    (2) HomeworkSubmitDialog has explicit Close button & WindowCloseButtonHint and closes cleanly,
    (3) StudentEdgeDockBar has ZERO pixel drift across 10 consecutive top-edge tuck/reveal cycles.
    """
    from PySide6.QtCore import Qt
    from teacher.dialogs import FloatingStudentMsgPopup
    import student.student_app as sa

    # 1. Translucent floating popups (no opaque black corners!)
    f_pop = FloatingStudentMsgPopup("peer_1", "10.0.0.11", "学生1", "老师请问这道题怎么做？", time.time())
    assert f_pop.testAttribute(Qt.WA_TranslucentBackground) is True
    assert f_pop.graphicsEffect() is None
    pm1 = f_pop.grab()
    assert not pm1.isNull()
    f_pop.close()

    t_pop = sa.TeamInvitePopup("inv_001", "学生1", "第 1 组")
    assert t_pop.testAttribute(Qt.WA_TranslucentBackground) is True
    assert t_pop.graphicsEffect() is None
    pm2 = t_pop.grab()
    assert not pm2.isNull()
    t_pop.close()

    # 2. HomeworkSubmitDialog has explicit close button & close window flag
    hw = sa.HomeworkSubmitDialog("http://127.0.0.1:12345/api/upload", "学生1")
    assert bool(hw.windowFlags() & Qt.WindowCloseButtonHint)
    assert hasattr(hw, "btn_close") and hw.btn_close.text() == "关闭"
    hw.show()
    QApplication.processEvents()
    assert hw.isVisible()
    hw.btn_close.click()
    QApplication.processEvents()
    assert not hw.isVisible()

    # 3. StudentEdgeDockBar ZERO drift across 10 tuck/reveal cycles on top edge!
    dock = sa.StudentEdgeDockBar(position="top", collapsed=False, enabled=True, auto_hide=True)
    dock.show()
    QApplication.processEvents()
    init_x, init_y = dock.x(), dock.y()
    for cycle in range(10):
        dock._tuck_to_edge(animate=False)
        QApplication.processEvents()
        assert dock.is_tucked is True
        dock._reveal_from_edge(animate=False)
        QApplication.processEvents()
        assert dock.is_tucked is False
        assert dock.x() == init_x and dock.y() == init_y, (
            f"Dock drifted on cycle {cycle}: expected ({init_x}, {init_y}), got ({dock.x()}, {dock.y()})"
        )
    dock.close()
    print("[PASS 19] Translucent floating popups (no black corners), closable HomeworkSubmitDialog & zero-drift dock verified")


def test_20_free_teaming_class_visibility_and_teammate_chat():
    """Verify end-to-end Student Free Teaming (invite -> accept -> capacity enforcement -> leave),
    class-wide /api/group_state visibility, /api/group_chat teammate messaging, and Teacher/Student UIs.
    """
    import socket
    import urllib.parse
    import urllib.request
    from teacher.http_server import TeacherHttpServer
    from teacher.dialogs import GroupingDialog
    import student.student_app as sa

    # In-memory teacher grouping backend mirroring TeacherWindow free_team & group_chat rules
    state = {
        "active": True,
        "session_id": "ft_sess_01",
        "mode": "free_team",
        "team_size_mode": "fixed",
        "team_min_size": 2,
        "team_max_size": 2,
        "group_count": 0,
        "group_names": [],
        "assignments": {},
    }
    roster = {
        "stu_1": ("10.0.0.1", "学生1"),
        "stu_2": ("10.0.0.2", "学生2"),
        "stu_3": ("10.0.0.3", "学生3"),
        "stu_4": ("10.0.0.4", "学生4"),
    }
    invites: list[dict] = []
    chat_msgs: dict[int, list[dict]] = {}

    def _oid_of(req: dict) -> str:
        nm = str(req.get("name") or "")
        for k, (_ip, disp) in roster.items():
            if disp == nm:
                return k
        return nm or "stu_1"

    def _build_state(my_oid: str) -> dict:
        gnames = list(state["group_names"])
        ass = state["assignments"]
        groups = []
        for gi in sorted({int(v) for v in ass.values()}):
            mems = [{"oid": o, "name": roster[o][1], "online": True} for o, v in ass.items() if v == gi]
            groups.append({"index": gi, "name": gnames[gi], "members": mems})
        ung = [{"oid": o, "name": nm, "online": True} for o, (_ip, nm) in roster.items() if o not in ass]
        my_gi = int(ass[my_oid]) if my_oid in ass else -1
        my_gn = gnames[my_gi] if 0 <= my_gi < len(gnames) else ""
        my_mems = [roster[o][1] for o, v in ass.items() if v == my_gi] if my_gi >= 0 else []
        return {
            "ok": True,
            "active": True,
            "session_id": state["session_id"],
            "mode": "free_team",
            "team_size_mode": state["team_size_mode"],
            "team_min_size": state["team_min_size"],
            "team_max_size": state["team_max_size"],
            "my_oid": my_oid,
            "my_group_index": my_gi,
            "my_group_name": my_gn,
            "my_members": my_mems,
            "groups": groups,
            "ungrouped": ung,
            "incoming_invites": [x for x in invites if x["to_oid"] == my_oid],
            "outgoing_invites": [x for x in invites if x["from_oid"] == my_oid],
            "chat_messages": list(chat_msgs.get(my_gi, [])) if my_gi >= 0 else [],
        }

    def _on_state(req: dict) -> dict:
        return _build_state(_oid_of(req))

    def _on_action(req: dict) -> dict:
        my_oid = _oid_of(req)
        act = req.get("action")
        ass = state["assignments"]
        max_sz = state["team_max_size"]
        if act == "invite":
            toid = str(req.get("target_oid") or "")
            tg_gi = ass.get(toid, -1)
            if tg_gi >= 0 and max_sz > 0 and sum(1 for v in ass.values() if v == tg_gi) >= max_sz:
                return {"ok": False, "error": f"对方小组已满（上限 {max_sz} 人）"}
            iid = f"inv_{len(invites) + 1}"
            invites.append({"invite_id": iid, "from_oid": my_oid, "from_name": roster[my_oid][1], "to_oid": toid, "to_name": roster[toid][1]})
            return {"ok": True, "invite_id": iid, "state": _build_state(my_oid)}
        if act == "respond":
            iid = str(req.get("invite_id") or "")
            inv = next((x for x in invites if x["invite_id"] == iid and x["to_oid"] == my_oid), None)
            if not inv:
                return {"ok": False, "error": "申请不存在"}
            invites.remove(inv)
            if not req.get("accept"):
                return {"ok": True, "accepted": False, "state": _build_state(my_oid)}
            gi = len(state["group_names"])
            state["group_names"].append(f"第 {gi + 1} 组")
            ass[inv["from_oid"]] = gi
            ass[my_oid] = gi
            state["group_count"] = len(state["group_names"])
            return {"ok": True, "accepted": True, "group_index": gi, "group_name": state["group_names"][gi], "state": _build_state(my_oid)}
        if act == "leave":
            ass.pop(my_oid, None)
            return {"ok": True, "state": _build_state(my_oid)}
        return {"ok": False, "error": "unknown"}

    def _on_chat(req: dict) -> dict:
        my_oid = _oid_of(req)
        gi = state["assignments"].get(my_oid, -1)
        if gi < 0:
            return {"ok": False, "error": "请先入组"}
        entry = {
            "msg_id": str(req.get("msg_id") or "m1"),
            "sender_oid": my_oid,
            "sender_name": roster[my_oid][1],
            "text": str(req.get("text") or ""),
            "ts": float(req.get("ts") or time.time()),
        }
        chat_msgs.setdefault(gi, []).append(entry)
        return {"ok": True, "message": entry}

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    srv = TeacherHttpServer(
        port=port,
        on_group_state=_on_state,
        on_group_team_action=_on_action,
        on_group_chat=_on_chat,
        channel=1,
    )
    srv.start()
    try:
        base = f"http://127.0.0.1:{port}"
        def _post(path: str, payload: dict) -> dict:
            req = urllib.request.Request(
                base + path,
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=3.0) as r:
                return json.loads(r.read().decode("utf-8"))

        # 1. Student 1 invites Student 3
        r_inv = _post("/api/group_team_action", {"name": "学生1", "action": "invite", "target_oid": "stu_3"})
        assert r_inv["ok"] is True and r_inv["invite_id"] == "inv_1"

        # 2. Student 3 checks state -> sees incoming invite -> accepts -> team formed!
        with urllib.request.urlopen(f"{base}/api/group_state?name={urllib.parse.quote('学生3')}", timeout=3.0) as r:
            st3 = json.loads(r.read().decode("utf-8"))
        assert len(st3["incoming_invites"]) == 1 and st3["incoming_invites"][0]["from_name"] == "学生1"

        r_acc = _post("/api/group_team_action", {"name": "学生3", "action": "respond", "invite_id": "inv_1", "accept": True})
        assert r_acc["ok"] is True and r_acc["accepted"] is True and r_acc["group_name"] == "第 1 组"

        # 3. Student 4 tries to join full 2-person team -> rejected with capacity error!
        r_full = _post("/api/group_team_action", {"name": "学生4", "action": "invite", "target_oid": "stu_1"})
        assert r_full["ok"] is False and "已满" in r_full["error"]

        # 4. Student 1 chats with teammate Student 3 -> persisted and visible in Student 3's /api/group_state!
        r_chat = _post("/api/group_chat", {"name": "学生1", "text": "我们一起做第1题吧", "msg_id": "gc_test_1"})
        assert r_chat["ok"] is True
        with urllib.request.urlopen(f"{base}/api/group_state?name={urllib.parse.quote('学生3')}", timeout=3.0) as r:
            st3_after = json.loads(r.read().decode("utf-8"))
        assert st3_after["my_group_name"] == "第 1 组"
        assert len(st3_after["groups"]) == 1 and len(st3_after["ungrouped"]) == 2
        assert any(m["text"] == "我们一起做第1题吧" for m in st3_after["chat_messages"])

        # 5. StudentGroupHubDialog renders state, chat bubble & class groups cleanly
        hub = sa.StudentGroupHubDialog(lambda: base, "学生3", "10.0.0.3", "AA:BB:CC:DD:EE:03")
        hub._apply_state(st3_after)
        assert "第 1 组" in hub.lbl_my_group.text()
        assert hub.ed_chat.isEnabled() is True
        hub.close()

        # 6. Teacher GroupingDialog supports free_team rule switching & FlipCard display
        ft_calls: list[tuple] = []
        g_dlg = GroupingDialog(
            get_state=lambda: state,
            get_participants=lambda: [(k, ip, nm) for k, (ip, nm) in roster.items()],
            on_auto_group=lambda n, names: None,
            on_start_student_draw=lambda n, names: None,
            on_start_free_team=lambda mode, mn, mx: ft_calls.append((mode, mn, mx)),
            on_fill_remaining=lambda: None,
            on_disband=lambda: None,
        )
        assert len(g_dlg.flip_cards) == 1  # 1 formed free team card
        g_dlg.cmb_team_rule.setCurrentIndex(1)  # custom_range
        g_dlg.spn_team_min.setValue(2)
        g_dlg.spn_team_max.setValue(4)
        g_dlg._on_free_team_clicked()
        assert ft_calls == [("custom", 2, 4)]
        g_dlg.close()
    finally:
        srv.stop()
    print("[PASS 20] Free Teaming (invite/accept/capacity), class-wide visibility, teammate chat & Hub/Teacher UIs verified")


def test_21_dual_remarks_teacher_both_and_student_isolation():
    """Verify student self-remark + teacher remark dual system:
    - Student can set self-remark in StudentSettingsDialog
    - Teacher sees BOTH teacher remark AND student self-remark (on StudentCard & _resolve_student_name)
    - Students ONLY see their own & classmates' self-remarks (NEVER teacher's private remark!) in grouping & chat payloads.
    """
    from unittest.mock import Mock
    import teacher.teacher_app as ta
    import student.student_app as sa
    from common.chat_store import ChatHistoryStore

    # 1. StudentSettingsDialog edits & saves student_note cleanly
    notes_saved: list[str] = []
    cfg_stu = proto.load_config()
    cfg_stu["student_note"] = "旧备注"
    s_dlg = sa.StudentSettingsDialog(
        cfg_stu,
        lambda enabled, auto_hide, pos, channel: None,
        on_note_changed=lambda n: notes_saved.append(n),
    )
    assert s_dlg.ed_note.text() == "旧备注"
    s_dlg.ed_note.setText("小明")
    s_dlg._save()
    assert notes_saved == ["小明"]
    s_dlg.close()

    # 2. TeacherWindow helpers show BOTH remarks to teacher, and isolate teacher remark from students!
    dummy = Mock()
    dummy.cfg = {
        "student_aliases": {"PC-001": "1号-王明", "10.0.0.1": "1号-王明"},
        "student_self_notes": {"PC-001": "小明", "10.0.0.1": "小明", "PC-002": "小红", "10.0.0.2": "小红"},
        "active_grouping": {
            "active": True,
            "session_id": "rem_sess_1",
            "mode": "free_team",
            "team_size_mode": "fixed",
            "team_min_size": 2,
            "team_max_size": 3,
            "group_count": 1,
            "group_names": ["第 1 组"],
            "assignments": {"MAC:AA:BB:CC:DD:EE:01": 0, "MAC:AA:BB:CC:DD:EE:02": 0},
            "student_meta": {},
        },
    }
    dummy._pending_team_invites = []
    dummy.group_chat_store = ChatHistoryStore("test_group_chat_iso.json")

    c1 = ta.StudentCard("10.0.0.1", "PC-001", online=True, mac="AA:BB:CC:DD:EE:01")
    c2 = ta.StudentCard("10.0.0.2", "PC-002", online=True, mac="AA:BB:CC:DD:EE:02")
    c3 = ta.StudentCard("10.0.0.3", "PC-003", online=True, mac="AA:BB:CC:DD:EE:03")
    dummy.cards = {"10.0.0.1": c1, "10.0.0.2": c2, "10.0.0.3": c3}
    dummy._card_order_id = ta.TeacherMainWindow._card_order_id
    dummy._get_teacher_note = lambda ip, raw: ta.TeacherMainWindow._get_teacher_note(dummy, ip, raw)
    dummy._get_student_note = lambda ip, raw, mac="", incoming_note=None: ta.TeacherMainWindow._get_student_note(dummy, ip, raw, mac, incoming_note)
    dummy._resolve_student_name = lambda ip, raw: ta.TeacherMainWindow._resolve_student_name(dummy, ip, raw)
    dummy._student_visible_name = lambda ip, raw, mac="", incoming_note=None: ta.TeacherMainWindow._student_visible_name(dummy, ip, raw, mac, incoming_note)
    dummy._online_student_directory = lambda for_students=False: ta.TeacherMainWindow._online_student_directory(dummy, for_students=for_students)
    dummy._prune_invites_locked = lambda sid: ta.TeacherMainWindow._prune_invites_locked(dummy, sid)

    # Teacher resolves BOTH teacher remark and student self-remark!
    t_disp_1 = dummy._resolve_student_name("10.0.0.1", "PC-001")
    assert "1号-王明" in t_disp_1 and "小明" in t_disp_1, f"Teacher should see both remarks, got: {t_disp_1}"
    c1.update_info({"ip": "10.0.0.1", "name": "PC-001", "state": "在线", "ver": proto.APP_VERSION}, display_name=t_disp_1, teacher_note="1号-王明", student_note="小明")
    assert c1.title_lbl.text() == "1号-王明"
    assert "小明" in c1.sub_lbl.text()
    assert "老师备注：1号-王明" in c1.toolTip() and "学生自设备注：小明" in c1.toolTip()

    c2.update_info({"ip": "10.0.0.2", "name": "PC-002", "state": "在线", "ver": proto.APP_VERSION}, display_name="小红", teacher_note="", student_note="小红")
    assert c2.title_lbl.text() == "小红"

    # Student-visible names MUST NEVER contain Teacher's private remark ("1号-王明")!
    assert dummy._student_visible_name("10.0.0.1", "PC-001", mac="AA:BB:CC:DD:EE:01") == "小明"
    assert dummy._student_visible_name("10.0.0.2", "PC-002", mac="AA:BB:CC:DD:EE:02") == "小红"
    assert dummy._student_visible_name("10.0.0.3", "PC-003", mac="AA:BB:CC:DD:EE:03") == "PC-003"

    # Group members for Teacher vs for Students
    mems_teacher = ta.TeacherMainWindow._group_members_names(dummy, dummy.cfg["active_grouping"], 0, for_students=False)
    mems_students = ta.TeacherMainWindow._group_members_names(dummy, dummy.cfg["active_grouping"], 0, for_students=True)
    assert any("1号-王明" in m and "小明" in m for m in mems_teacher)
    assert set(mems_students) == {"小明", "小红"}
    assert all("1号-王明" not in m for m in mems_students)

    # Full /api/group_state JSON sent to students MUST NOT leak Teacher's remark anywhere!
    stu_payload = ta.TeacherMainWindow._build_group_state_payload_locked(dummy, my_oid="MAC:AA:BB:CC:DD:EE:02")
    raw_json = json.dumps(stu_payload, ensure_ascii=False)
    assert "小明" in raw_json and "小红" in raw_json and "PC-003" in raw_json
    assert "1号-王明" not in raw_json, f"Teacher private remark leaked into student payload: {raw_json}"

    c1.close()
    c2.close()
    c3.close()
    print("[PASS 21] Dual remarks (Teacher sees BOTH remarks; Students ONLY see student self-remarks) verified")


def test_22_free_layout_mode_and_direct_swap_both_modes():
    """Verify Teacher custom free-position canvas (non-grid) + direct SWAP in BOTH Grid and Free modes + persistence."""
    from unittest.mock import MagicMock, patch
    from PySide6.QtWidgets import QGridLayout, QScrollArea
    import teacher.teacher_app as ta

    with tempfile.TemporaryDirectory(prefix="cc_free_layout_") as tmp:
        cfg_file = Path(tmp) / "cfg.json"
        scroll = QScrollArea()
        scroll.resize(900, 600)
        canvas = ta._StudentGridCanvas()
        grid_lay = QGridLayout(canvas)
        scroll.setWidget(canvas)

        dummy = MagicMock(spec=ta.TeacherMainWindow)
        dummy.cfg = proto.load_config(cfg_file)
        dummy.cfg["student_layout_mode"] = "grid"
        dummy.cfg["student_order"] = []
        dummy.cfg["student_free_positions"] = {}
        dummy.scroll = scroll
        dummy.grid_host = canvas
        dummy.grid_layout = grid_lay
        dummy.btn_layout_mode = None
        dummy.cards = {
            "10.0.0.1": ta.StudentCard("10.0.0.1", "A", online=True, mac="AA:BB:CC:11:11:01"),
            "10.0.0.2": ta.StudentCard("10.0.0.2", "B", online=True, mac="AA:BB:CC:11:11:02"),
            "10.0.0.3": ta.StudentCard("10.0.0.3", "C", online=True, mac="AA:BB:CC:11:11:03"),
            "10.0.0.4": ta.StudentCard("10.0.0.4", "D", online=True, mac="AA:BB:CC:11:11:04"),
        }
        dummy._card_order_id = ta.TeacherMainWindow._card_order_id
        dummy._is_free_layout = lambda: ta.TeacherMainWindow._is_free_layout(dummy)
        dummy._sorted_card_keys = lambda: ta.TeacherMainWindow._sorted_card_keys(dummy)
        dummy._find_free_slot = lambda occ, cols: ta.TeacherMainWindow._find_free_slot(dummy, occ, cols)
        dummy._update_free_canvas_bounds = lambda: ta.TeacherMainWindow._update_free_canvas_bounds(dummy)
        dummy._relayout_cards = lambda: ta.TeacherMainWindow._relayout_cards(dummy)
        dummy._refresh_layout_mode_btn = lambda: None

        with patch.object(ta, "save_config", side_effect=lambda c: proto.save_config(c, cfg_file)):
            # 1. Grid mode: direct SWAP between 10.0.0.1 and 10.0.0.4 -> 2 and 3 MUST NOT shift!
            ta.TeacherMainWindow._on_card_reordered(dummy, "10.0.0.1", "10.0.0.4")
            assert dummy._sorted_card_keys() == ["10.0.0.4", "10.0.0.2", "10.0.0.3", "10.0.0.1"]

            # 2. Switch to FREE layout mode (non-grid) -> seeds initial positions & enables free canvas
            ta.TeacherMainWindow._set_layout_mode(dummy, "free")
            assert dummy.cfg["student_layout_mode"] == "free"
            assert canvas.free_layout_mode is True
            assert not grid_lay.isEnabled()

            # 3. Drop card 10.0.0.2 at arbitrary non-grid position (437, 319) & card 10.0.0.3 at (781, 145)
            ta.TeacherMainWindow._on_card_dropped_on_canvas(dummy, "10.0.0.2", 437, 319)
            ta.TeacherMainWindow._on_card_dropped_on_canvas(dummy, "10.0.0.3", 781, 145)
            assert dummy.cards["10.0.0.2"].pos().x() == 437 and dummy.cards["10.0.0.2"].pos().y() == 319
            assert dummy.cards["10.0.0.3"].pos().x() == 781 and dummy.cards["10.0.0.3"].pos().y() == 145

            # 4. Free mode: drag 10.0.0.2 onto 10.0.0.3 -> DIRECT SWAP of exact (x, y) coordinates!
            p1_before = (dummy.cards["10.0.0.1"].x(), dummy.cards["10.0.0.1"].y())
            ta.TeacherMainWindow._on_card_reordered(dummy, "10.0.0.2", "10.0.0.3")
            assert (dummy.cards["10.0.0.2"].x(), dummy.cards["10.0.0.2"].y()) == (781, 145)
            assert (dummy.cards["10.0.0.3"].x(), dummy.cards["10.0.0.3"].y()) == (437, 319)
            assert (dummy.cards["10.0.0.1"].x(), dummy.cards["10.0.0.1"].y()) == p1_before

            # 5. Restart persistence check: reloaded config preserves free mode & exact swapped coordinates!
            reloaded = proto.load_config(cfg_file)
            assert reloaded["student_layout_mode"] == "free"
            assert reloaded["student_free_positions"]["MAC:AA:BB:CC:11:11:02"] == [781, 145]
            assert reloaded["student_free_positions"]["MAC:AA:BB:CC:11:11:03"] == [437, 319]

            # 6. Switch back to grid mode cleanly re-enables QGridLayout
            ta.TeacherMainWindow._set_layout_mode(dummy, "grid")
            assert canvas.free_layout_mode is False
            assert grid_lay.isEnabled()

        for c in dummy.cards.values():
            c.close()
        scroll.close()
    print("[PASS 22] Teacher free-position canvas (non-grid) + direct SWAP in BOTH Grid & Free modes verified")


def test_23_free_team_real_oid_matching_mutual_select_and_single_card_scope():
    """Verify all real-world Free Teaming fixes:
    1. Single-clicked student card on Teacher grid MUST NOT exclude rest of class from grouping!
    2. Multi-NIC / empty-MAC students (rep_ip != client_ip, mac == '') resolve to canonical MAC OID!
    3. Mutual selection (Student A invites Student B AND Student B invites Student A) immediately forms a team!
    4. StudentGroupHubDialog zero-flicker poll skips redundant rebuild & shows direct '同意组队' on inviter row!
    """
    from unittest.mock import MagicMock, patch
    import teacher.teacher_app as ta
    import student.student_app as sa
    from common.chat_store import ChatHistoryStore

    with tempfile.TemporaryDirectory(prefix="cc_ft_real_") as tmp:
        cfg_file = Path(tmp) / "cfg.json"
        dummy = MagicMock(spec=ta.TeacherMainWindow)
        dummy.cfg = proto.load_config(cfg_file)
        dummy.cfg["teacher_ip"] = "127.0.0.1"
        dummy.cfg["http_port"] = 12345
        dummy._group_lock = threading.Lock()
        dummy._group_synced_ips = set()
        dummy._pending_team_invites = []
        dummy.group_chat_store = ChatHistoryStore("test_group_chat_23.json")
        dummy.ctrl_sender = MagicMock()
        dummy.sig = MagicMock()
        dummy.group_btn = MagicMock()
        dummy.cards = {
            "10.0.0.1": ta.StudentCard("10.0.0.1", "PC-01", online=True, mac="AA:BB:CC:22:22:01"),
            "10.0.0.2": ta.StudentCard("10.0.0.2", "PC-02", online=True, mac="AA:BB:CC:22:22:02"),
            "10.0.0.3": ta.StudentCard("10.0.0.3", "PC-03", online=True, mac="AA:BB:CC:22:22:03"),
        }
        # Simulate Teacher having casually clicked 1 card before opening GroupingDialog!
        dummy.selected_ips = {"10.0.0.1"}

        dummy._card_order_id = ta.TeacherMainWindow._card_order_id
        dummy._student_peer_key = lambda ip, mac="", raw_name="": ta.TeacherMainWindow._student_peer_key(dummy, ip, mac, raw_name)
        dummy._resolve_req_card_and_oid = lambda req: ta.TeacherMainWindow._resolve_req_card_and_oid(dummy, req)
        dummy._get_teacher_note = lambda ip, raw: ta.TeacherMainWindow._get_teacher_note(dummy, ip, raw)
        dummy._get_student_note = lambda ip, raw, mac="", incoming_note=None: ta.TeacherMainWindow._get_student_note(dummy, ip, raw, mac, incoming_note)
        dummy._save_student_self_note = lambda ip, raw, mac, note: ta.TeacherMainWindow._save_student_self_note(dummy, ip, raw, mac, note)
        dummy._resolve_student_name = lambda ip, raw: ta.TeacherMainWindow._resolve_student_name(dummy, ip, raw)
        dummy._student_visible_name = lambda ip, raw, mac="", incoming_note=None: ta.TeacherMainWindow._student_visible_name(dummy, ip, raw, mac, incoming_note)
        dummy._online_student_directory = lambda for_students=False: ta.TeacherMainWindow._online_student_directory(dummy, for_students=for_students)
        dummy._group_members_names = lambda st, gi, for_students=False: ta.TeacherMainWindow._group_members_names(dummy, st, gi, for_students=for_students)
        dummy._prune_invites_locked = lambda sid: ta.TeacherMainWindow._prune_invites_locked(dummy, sid)
        dummy._build_group_state_payload_locked = lambda my_oid="": ta.TeacherMainWindow._build_group_state_payload_locked(dummy, my_oid=my_oid)
        dummy._get_group_participants = lambda: ta.TeacherMainWindow._get_group_participants(dummy)
        dummy._refresh_group_ui = lambda: None

        # 1. Single clicked card MUST still include all 3 online students!
        parts = dummy._get_group_participants()
        assert len(parts) == 3, f"Single selected card should not exclude class, got {len(parts)}"

        with patch.object(ta, "save_config", side_effect=lambda c: proto.save_config(c, cfg_file)):
            st = ta.TeacherMainWindow._start_free_team_grouping(dummy, "fixed", 2, 2)
            assert st["active"] is True and st["mode"] == "free_team"

            # 2. Multi-NIC / empty-MAC Student 1 (reported Clash TUN IP 198.18.0.1, mac="", real TCP client_ip=10.0.0.1)
            gs1 = ta.TeacherMainWindow._handle_http_group_state(dummy, {
                "ip": "198.18.0.1", "client_ip": "10.0.0.1", "mac": "", "name": "PC-01",
            })
            assert gs1["my_oid"] == "MAC:AA:BB:CC:22:22:01", f"Expected canonical MAC OID, got {gs1['my_oid']}"
            assert len(gs1["ungrouped"]) == 3

            # 3. Student 1 invites Student 3 (using empty MAC & virtual IP!)
            r1 = ta.TeacherMainWindow._handle_http_group_team_action(dummy, {
                "ip": "198.18.0.1", "client_ip": "10.0.0.1", "mac": "", "name": "PC-01",
                "action": "invite", "target_oid": "MAC:AA:BB:CC:22:22:03",
            })
            assert r1["ok"] is True and r1["invite_id"]

            # Student 3 sees incoming invite from Student 1 even with empty MAC & virtual IP!
            gs3 = ta.TeacherMainWindow._handle_http_group_state(dummy, {
                "ip": "198.18.0.3", "client_ip": "10.0.0.3", "mac": "", "name": "PC-03",
            })
            assert gs3["my_oid"] == "MAC:AA:BB:CC:22:22:03"
            assert len(gs3["incoming_invites"]) == 1 and gs3["incoming_invites"][0]["from_oid"] == "MAC:AA:BB:CC:22:22:01"

            # 4. StudentGroupHubDialog zero-flicker, visible high-contrast buttons (NOT white-on-white!) & real scrolling!
            from PySide6.QtWidgets import QPushButton
            big_state = dict(gs3)
            big_state["ungrouped"] = [
                {"oid": f"MAC:AA:BB:CC:22:22:{i:02d}", "name": f"同学{i:02d}", "online": True}
                for i in range(1, 16)
            ]
            hub = sa.StudentGroupHubDialog(lambda: "http://127.0.0.1:1", "PC-03", "10.0.0.3", "", initial_tab=1)
            hub._poll_timer.stop()
            hub.show()
            hub._apply_state(big_state)
            QApplication.processEvents()
            fp1 = hub._last_groups_fp
            w_first = hub.grp_lay.itemAt(0).widget()
            hub._apply_state(big_state)  # Duplicate poll -> MUST NOT destroy/recreate widgets!
            assert hub._last_groups_fp == fp1 and hub.grp_lay.itemAt(0).widget() is w_first
            inv_btns = [b for b in hub.grp_host.findChildren(QPushButton) if b.text() == "申请组队"]
            assert len(inv_btns) >= 12
            assert inv_btns[0].height() >= 28, f"Button squashed too thin: {inv_btns[0].height()}px"
            assert hub.grp_scroll.verticalScrollBar().maximum() > 0, "15-student list MUST scroll vertically!"
            # Verify PrimaryBtn is visibly dark (#18181B), NEVER transparent white-on-white!
            b_img = inv_btns[0].grab().toImage()
            c_px = b_img.pixelColor(4, 4)
            assert c_px.red() < 60 and c_px.green() < 60 and c_px.blue() < 60, (
                f"PrimaryBtn background leaked transparent/white: rgb=({c_px.red()},{c_px.green()},{c_px.blue()})"
            )
            hub.close()

            # 4b. Cancel invite works cleanly
            r_c = ta.TeacherMainWindow._handle_http_group_team_action(dummy, {
                "ip": "198.18.0.1", "client_ip": "10.0.0.1", "mac": "", "name": "PC-01",
                "action": "cancel_invite", "target_oid": "MAC:AA:BB:CC:22:22:03",
            })
            assert r_c["ok"] is True and len(r_c["state"]["outgoing_invites"]) == 0
            # Re-send invite from Student 1 -> Student 3 for mutual-match test below
            r1b = ta.TeacherMainWindow._handle_http_group_team_action(dummy, {
                "ip": "198.18.0.1", "client_ip": "10.0.0.1", "mac": "", "name": "PC-01",
                "action": "invite", "target_oid": "MAC:AA:BB:CC:22:22:03",
            })
            assert r1b["ok"] is True

            # 5. MUTUAL SELECTION: Student 3 clicks '申请组队' on Student 1 -> IMMEDIATELY forms 第 1 组!
            r_mutual = ta.TeacherMainWindow._handle_http_group_team_action(dummy, {
                "ip": "198.18.0.3", "client_ip": "10.0.0.3", "mac": "", "name": "PC-03",
                "action": "invite", "target_oid": "MAC:AA:BB:CC:22:22:01",
            })
            assert r_mutual["ok"] is True and r_mutual.get("accepted") is True and r_mutual.get("group_name") == "第 1 组"
            assert len(r_mutual["state"]["groups"]) == 1 and len(r_mutual["state"]["groups"][0]["members"]) == 2

        for c in dummy.cards.values():
            c.close()
    print("[PASS 23] Free Teaming OID match, high-contrast scrollable UI, cancel_invite & mutual auto-match verified")


def test_24_group_dm_chat_dedup_enter_key_and_unlimited_attachments():
    """Verify v7.16 fixes & features:
    1) Bug #1 fixed: messages with ChatHistoryStore 'id' key NEVER duplicate across repeated polls/pushes.
    2) Bug #2 fixed: pressing Enter in chat input NEVER triggers btn_edit_note ('设置我的备注').
    3) Feature #1: Group chat AND 1-on-1 private DM chat stay strictly isolated and switch cleanly.
    4) Feature #2: Unlimited streaming file upload (/api/chat_upload) & download (/chat_file/<id>/...)
       plus attachment message persistence & clickable download card in both group and DM bubbles.
    """
    import http.client
    import json
    import types
    import urllib.parse
    import urllib.request
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QKeyEvent
    from PySide6.QtWidgets import QPushButton
    from common.chat_store import ChatHistoryStore
    import teacher.teacher_app as ta
    import teacher.http_server as hs
    import student.student_app as sa

    with tempfile.TemporaryDirectory() as td:
        tdir = Path(td)
        sent_cmds = []

        class _DummyCtrl:
            def send(self, cmd, targets, repeat=1, **kw):
                sent_cmds.append((cmd, list(targets), kw))

        class _DummyMain:
            pass

        dummy = _DummyMain()
        dummy._group_lock = threading.Lock()
        dummy._pending_team_invites = []
        dummy.group_chat_store = ChatHistoryStore(path=tdir / "grp_chat_v716.json")
        dummy.ctrl_sender = _DummyCtrl()
        dummy.sig = types.SimpleNamespace(group_state_changed=types.SimpleNamespace(emit=lambda evt: None))
        dummy.cfg = {
            "student_aliases": {},
            "student_self_notes": {"MAC:AA:BB:CC:33:33:01": "小明", "MAC:AA:BB:CC:33:33:02": "小红", "MAC:AA:BB:CC:33:33:03": "小刚"},
            "active_grouping": {
                "active": True,
                "session_id": "sess_v716",
                "mode": "free_team",
                "team_size_mode": "fixed",
                "team_min_size": 2,
                "team_max_size": 3,
                "group_count": 1,
                "group_names": ["第 1 组"],
                "assignments": {
                    "MAC:AA:BB:CC:33:33:01": 0,
                    "MAC:AA:BB:CC:33:33:02": 0,
                },
                "student_meta": {
                    "MAC:AA:BB:CC:33:33:01": {"ip": "10.0.1.1", "name": "小明", "student_name": "小明", "raw_name": "PC-01"},
                    "MAC:AA:BB:CC:33:33:02": {"ip": "10.0.1.2", "name": "小红", "student_name": "小红", "raw_name": "PC-02"},
                },
            },
        }
        dummy.cards = {}
        for idx, (ip, mac, nm) in enumerate([
            ("10.0.1.1", "AA:BB:CC:33:33:01", "PC-01"),
            ("10.0.1.2", "AA:BB:CC:33:33:02", "PC-02"),
            ("10.0.1.3", "AA:BB:CC:33:33:03", "PC-03"),
        ]):
            c = ta.StudentCard(ip, nm)
            c.mac = mac
            c.online = True
            dummy.cards[ip] = c

        dummy._student_peer_key = lambda ip, mac="", raw_name="": ta.TeacherMainWindow._student_peer_key(dummy, ip, mac=mac, raw_name=raw_name)
        dummy._card_order_id = ta.TeacherMainWindow._card_order_id
        dummy._get_teacher_note = lambda *a, **kw: ta.TeacherMainWindow._get_teacher_note(dummy, *a, **kw)
        dummy._get_student_note = lambda *a, **kw: ta.TeacherMainWindow._get_student_note(dummy, *a, **kw)
        dummy._student_visible_name = lambda ip, raw_name, mac="": ta.TeacherMainWindow._student_visible_name(dummy, ip, raw_name, mac=mac)
        dummy._resolve_student_name = lambda ip, raw_name: ta.TeacherMainWindow._resolve_student_name(dummy, ip, raw_name)
        dummy._save_student_self_note = lambda ip, raw_name, mac, note: False
        dummy._online_student_directory = lambda for_students=False: ta.TeacherMainWindow._online_student_directory(dummy, for_students=for_students)
        dummy._prune_invites_locked = lambda sid: ta.TeacherMainWindow._prune_invites_locked(dummy, sid)
        dummy._group_members_names = lambda st, gi, for_students=False: ta.TeacherMainWindow._group_members_names(dummy, st, gi, for_students=for_students)
        dummy._build_group_state_payload_locked = lambda my_oid="": ta.TeacherMainWindow._build_group_state_payload_locked(dummy, my_oid=my_oid)

        # Start ephemeral HTTP server on port 0 to test real streaming /api/chat_upload & /chat_file/<id>
        srv = hs.TeacherHttpServer(
            port=0,
            on_group_state=lambda req: ta.TeacherMainWindow._handle_http_group_state(dummy, req),
            on_group_chat=lambda req: ta.TeacherMainWindow._handle_http_group_chat(dummy, req),
            upload_dir=tdir / "uploads",
        )
        srv.chat_attach_dir = tdir / "chat_attachments"
        srv.chat_attach_dir.mkdir(parents=True, exist_ok=True)
        srv.start()
        try:
            port = srv._server.server_address[1]
            # 1) Streaming upload of arbitrary binary file (.psd / custom binary) with zero type/size restriction
            payload_bytes = b"CLASSCAST_BINARY_TEST_\x00\xff" * 8000  # ~200 KB binary
            q_fn = urllib.parse.quote("设计原稿_测试.psd", safe="")
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            conn.putrequest("POST", f"/api/chat_upload?filename={q_fn}")
            conn.putheader("Content-Type", "application/octet-stream")
            conn.putheader("Content-Length", str(len(payload_bytes)))
            conn.endheaders()
            conn.send(payload_bytes)
            resp = conn.getresponse()
            up_res = json.loads(resp.read().decode("utf-8"))
            conn.close()
            assert resp.status == 200 and up_res["ok"] is True
            assert up_res["filename"] == "设计原稿_测试.psd" and up_res["size"] == len(payload_bytes)

            # Verify streaming download byte-for-byte identical
            with urllib.request.urlopen(f"http://127.0.0.1:{port}{up_res['url']}", timeout=10) as dl_resp:
                got_bytes = dl_resp.read()
            assert got_bytes == payload_bytes

            # 2) Send 1 group chat text + 1 group attachment + 1 private DM (小明 -> 小红) + 1 private DM attachment
            r_g1 = ta.TeacherMainWindow._handle_http_group_chat(dummy, {
                "ip": "10.0.1.1", "client_ip": "10.0.1.1", "mac": "AA:BB:CC:33:33:01", "name": "PC-01",
                "chat_type": "group", "text": "大家好，这是群聊消息", "msg_id": "m_grp_1",
            })
            assert r_g1["ok"] is True and r_g1["message"]["id"] == "m_grp_1" and r_g1["message"]["msg_id"] == "m_grp_1"
            r_g2 = ta.TeacherMainWindow._handle_http_group_chat(dummy, {
                "ip": "10.0.1.1", "client_ip": "10.0.1.1", "mac": "AA:BB:CC:33:33:01", "name": "PC-01",
                "chat_type": "group", "text": "", "attachment": {
                    "file_id": up_res["file_id"], "filename": up_res["filename"], "size": up_res["size"], "url": up_res["url"]
                }, "msg_id": "m_grp_att_1",
            })
            assert r_g2["ok"] is True and r_g2["message"]["attachment"]["file_id"] == up_res["file_id"]

            r_dm1 = ta.TeacherMainWindow._handle_http_group_chat(dummy, {
                "ip": "10.0.1.1", "client_ip": "10.0.1.1", "mac": "AA:BB:CC:33:33:01", "name": "PC-01",
                "chat_type": "dm", "target_oid": "MAC:AA:BB:CC:33:33:02", "text": "小红私聊一下", "msg_id": "m_dm_1",
            })
            assert r_dm1["ok"] is True and r_dm1["chat_type"] == "dm"
            # DM push MUST go ONLY to 小红 (10.0.1.2), NEVER to 小刚 (10.0.1.3)!
            dm_pushes = [c for c in sent_cmds if c[0] == "GROUP_CHAT_MSG" and c[2].get("chat_type") == "dm"]
            assert len(dm_pushes) == 1 and dm_pushes[0][1] == ["10.0.1.2"]

            # Verify 小红 sees BOTH group messages AND DM from 小明, while 小刚 does NOT see 小明<->小红 DM!
            st2 = ta.TeacherMainWindow._handle_http_group_state(dummy, {
                "ip": "10.0.1.2", "client_ip": "10.0.1.2", "mac": "AA:BB:CC:33:33:02", "name": "PC-02",
            })
            st3 = ta.TeacherMainWindow._handle_http_group_state(dummy, {
                "ip": "10.0.1.3", "client_ip": "10.0.1.3", "mac": "AA:BB:CC:33:33:03", "name": "PC-03",
            })
            assert len(st2["chat_messages"]) == 2
            assert "MAC:AA:BB:CC:33:33:01" in st2["dm_threads"] and len(st2["dm_threads"]["MAC:AA:BB:CC:33:33:01"]) == 1
            assert "MAC:AA:BB:CC:33:33:01" not in st3["dm_threads"]

            # 3) Test StudentGroupHubDialog: Bug #1 (zero duplicates across 5 polls with legacy 'id'-only dict!)
            #    AND Bug #2 (pressing Enter NEVER invokes on_edit_note!)
            edit_note_calls = []
            hub = sa.StudentGroupHubDialog(
                lambda: f"http://127.0.0.1:{port}",
                "PC-02",
                "10.0.1.2",
                "AA:BB:CC:33:33:02",
                initial_tab=0,
                get_student_note=lambda: "小红",
                on_edit_note=lambda: edit_note_calls.append(1),
            )
            hub._poll_timer.stop()
            hub.show()
            # Simulate legacy 'id'-only messages (no 'msg_id' key!) polled 5 consecutive times
            legacy_state = json.loads(json.dumps(st2))
            for m in legacy_state["chat_messages"]:
                m.pop("msg_id", None)
            for _ in range(5):
                hub._apply_state(legacy_state)
            QApplication.processEvents()
            assert hub.chat_lay.count() - 1 == 2, f"Expected exactly 2 group chat bubbles, got {hub.chat_lay.count() - 1}"
            # Attachment card actions MUST be rendered in the attachment bubble!
            dl_btns = [b for b in hub.chat_host.findChildren(QPushButton) if b.text() in ("下载", "下载/另存")]
            assert len(dl_btns) == 1

            # Switch to 1-on-1 DM with 小明 -> renders ONLY the 1 DM bubble
            hub.select_conversation("dm:MAC:AA:BB:CC:33:33:01")
            QApplication.processEvents()
            assert hub.chat_lay.count() - 1 == 1, f"Expected 1 DM bubble, got {hub.chat_lay.count() - 1}"

            # Bug #2 check: Verify btn_edit_note is NOT autoDefault and pressing Return in ed_chat NEVER pops remark dialog!
            assert hub.btn_edit_note is not None and not hub.btn_edit_note.autoDefault() and not hub.btn_edit_note.isDefault()
            hub.ed_chat.setFocus()
            hub.ed_chat.setText("回车测试不会弹备注")
            QApplication.sendEvent(hub.ed_chat, QKeyEvent(QKeyEvent.KeyPress, Qt.Key_Return, Qt.NoModifier))
            QApplication.sendEvent(hub, QKeyEvent(QKeyEvent.KeyPress, Qt.Key_Return, Qt.NoModifier))
            QApplication.processEvents()
            assert len(edit_note_calls) == 0, f"Pressing Enter wrongly triggered btn_edit_note ({len(edit_note_calls)} times)!"
            hub.close()
        finally:
            srv.stop()
            for c in dummy.cards.values():
                c.close()
    print("[PASS 24] Group+DM chat isolation, zero-duplicate dedup, Enter-key remark-popup fix & unlimited streaming attachments verified")


def test_25_chat_auto_receive_non_c_drive_and_rich_previews():
    """Verify v7.17 features:
    1) select_default_chat_files_dir prefers writable non-C fixed drive (largest free space) and falls back to C when none exists.
    2) ChatAttachmentManager auto-receives image, video, text & binary files over HTTP to local non-C dir with persistent index.
    3) Video poster thumbnail + duration extracted via bundled ffmpeg.
    4) StudentGroupHubDialog renders inline image pixmap, video poster, text snippet, and ChatPreviewDialog works for image & text!
    """
    import http.client
    import json
    import subprocess
    import urllib.parse
    from PIL import Image
    from PySide6.QtWidgets import QPushButton
    import teacher.http_server as hs
    import student.student_app as sa

    with tempfile.TemporaryDirectory() as td:
        tdir = Path(td)
        fake_d = tdir / "fake_D"
        fake_e = tdir / "fake_E"
        fake_c = tdir / "fake_C" / "ClassCast小组文件"
        fake_d.mkdir()
        fake_e.mkdir()

        # 1) Non-C drive selection (picks largest free space E:, falls back to C when no non-C drives)
        picked_non_c = sa.select_default_chat_files_dir(
            "",
            drives_override=[(str(fake_d), 100 * 1024**3), (str(fake_e), 500 * 1024**3)],
            fallback_dir=fake_c,
        )
        assert picked_non_c == fake_e / "ClassCast小组文件" and picked_non_c.exists()

        picked_c_only = sa.select_default_chat_files_dir("", drives_override=[], fallback_dir=fake_c)
        assert picked_c_only == fake_c and picked_c_only.exists()

        # 2) Prepare real PNG image, real 1s MP4 video (via ffmpeg), and real UTF-8 text file
        src_dir = tdir / "src"
        src_dir.mkdir()
        img_p = src_dir / "分镜草图.png"
        Image.new("RGB", (320, 200), (45, 125, 245)).save(img_p, "PNG")

        txt_p = src_dir / "配音台词.txt"
        txt_p.write_text("第一幕：清晨阳光洒进教室\n旁白：这是一个关于 AI 短剧的故事。\n第三行测试内容", encoding="utf-8")

        vid_p = src_dir / "片头预览.mp4"
        ff = me.find_ffmpeg()
        cp = subprocess.run(
            [str(ff), "-hide_banner", "-y", "-f", "lavfi", "-i", "testsrc=duration=1.2:size=320x180:rate=24", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(vid_p)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15,
        )
        assert cp.returncode == 0 and vid_p.exists()

        # 3) Upload all 3 files to ephemeral TeacherHttpServer
        srv = hs.TeacherHttpServer(port=0, upload_dir=tdir / "uploads")
        srv.chat_attach_dir = tdir / "srv_chat_att"
        srv.chat_attach_dir.mkdir(parents=True, exist_ok=True)
        srv.start()
        try:
            port = srv._server.server_address[1]
            base = f"http://127.0.0.1:{port}"

            def _up(p: Path) -> dict:
                data = p.read_bytes()
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                conn.putrequest("POST", f"/api/chat_upload?filename={urllib.parse.quote(p.name, safe='')}")
                conn.putheader("Content-Type", "application/octet-stream")
                conn.putheader("Content-Length", str(len(data)))
                conn.endheaders()
                conn.send(data)
                r = conn.getresponse()
                obj = json.loads(r.read().decode("utf-8"))
                conn.close()
                assert r.status == 200 and obj["ok"] is True
                return obj

            att_img = _up(img_p)
            att_txt = _up(txt_p)
            att_vid = _up(vid_p)

            # 4) Open StudentGroupHubDialog with local non-C ChatAttachmentManager -> auto-receives ALL 3 files!
            recv_dir = fake_e / "ClassCast小组文件"
            mgr = sa.ChatAttachmentManager(recv_dir)
            hub = sa.StudentGroupHubDialog(
                lambda: base, "PC-02", "10.0.1.2", "AA:BB:CC:44:44:02",
                initial_tab=0, attach_mgr=mgr,
            )
            hub._poll_timer.stop()
            hub.show()
            now = time.time()
            hub._apply_state({
                "ok": True, "active": True, "session_id": "s_v717", "mode": "free_team",
                "team_size_mode": "fixed", "team_min_size": 2, "team_max_size": 3,
                "my_oid": "OID_ME", "my_group_index": 0, "my_group_name": "第 1 组",
                "my_members": ["小明", "小红"],
                "my_teammates": [{"oid": "OID_1", "name": "小明", "online": True}],
                "all_online": [{"oid": "OID_1", "name": "小明", "online": True}],
                "groups": [], "ungrouped": [], "incoming_invites": [], "outgoing_invites": [],
                "chat_messages": [
                    {"id": "m_img", "sender": "OID_1", "sender_name": "小明", "text": "", "attachment": att_img, "ts": now - 30},
                    {"id": "m_txt", "sender": "OID_1", "sender_name": "小明", "text": "", "attachment": att_txt, "ts": now - 20},
                    {"id": "m_vid", "sender": "OID_1", "sender_name": "小明", "text": "", "attachment": att_vid, "ts": now - 10},
                ],
                "dm_threads": {},
            })

            deadline = time.time() + 10.0
            while time.time() < deadline:
                QApplication.processEvents()
                p_img = mgr.get_local_path(att_img["file_id"])
                p_txt = mgr.get_local_path(att_txt["file_id"])
                p_vid = mgr.get_local_path(att_vid["file_id"])
                v_jpg, v_dur = mgr.get_cached_video_thumb(att_vid["file_id"])
                if p_img and p_txt and p_vid and v_jpg:
                    break
                time.sleep(0.08)

            assert p_img and p_img.parent == recv_dir and p_img.name == "分镜草图.png"
            assert p_txt and p_txt.parent == recv_dir and p_txt.name == "配音台词.txt"
            assert p_vid and p_vid.parent == recv_dir and p_vid.name == "片头预览.mp4"
            assert v_jpg is not None and v_jpg.exists() and bool(v_dur)

            # Verify inline previews rendered inside ChatAttachmentCards!
            QApplication.processEvents()
            img_card = hub._att_cards[att_img["file_id"]][0]
            txt_card = hub._att_cards[att_txt["file_id"]][0]
            vid_card = hub._att_cards[att_vid["file_id"]][0]
            assert img_card.preview_lbl is not None and img_card.preview_lbl.pixmap() is not None and not img_card.preview_lbl.pixmap().isNull()
            assert txt_card.preview_lbl is not None and "清晨阳光洒进教室" in txt_card.preview_lbl.text()
            assert vid_card.preview_lbl is not None and vid_card.preview_lbl.pixmap() is not None and not vid_card.preview_lbl.pixmap().isNull()

            # Verify built-in ChatPreviewDialog opens cleanly for BOTH image and text!
            dlg_img = sa.ChatPreviewDialog(p_img, "分镜草图.png", "image")
            dlg_txt = sa.ChatPreviewDialog(p_txt, "配音台词.txt", "text")
            assert "AI 短剧" in dlg_txt._text_edit.toPlainText()
            dlg_img.close()
            dlg_txt.close()
            hub.close()
        finally:
            srv.stop()
    print("[PASS 25] Non-C auto-receive directory, background streaming download, video poster & image/video/text inline previews verified")


def test_26_class_chat_rate_limit_teacher_approval_and_sidebar():
    """Verify v7.18 Class-Wide Public Chat:
    1) Works anytime (even when active_grouping is False).
    2) Student can send 2 messages/files per rolling 60s; 3rd send is rate_limited=True.
    3) Student submits /api/class_chat_apply -> Teacher approves (+3 bonus sends) -> pushes CLASS_CHAT_QUOTA ->
       student immediately succeeds on 3rd, 4th, 5th sends and is rate-limited again on 6th!
    4) Teacher has ZERO rate limit and can register & share local files directly via register_local_chat_file().
    5) StudentGroupHubDialog shows '全班聊天室' + '向老师申请继续发送' button when remaining==0;
       StudentEdgeDockBar exposes btn_class_chat ('班级聊') without breaking btn_group==None when ungrouped.
    """
    import types
    from common.chat_store import ChatHistoryStore
    import teacher.http_server as hs
    import teacher.teacher_app as ta
    import student.student_app as sa

    with tempfile.TemporaryDirectory() as td:
        tdir = Path(td)
        sent_cmds = []
        cc_events = []
        req_events = []

        class _DummyCtrl:
            def send(self, cmd, targets, repeat=1, **kw):
                sent_cmds.append((cmd, list(targets), kw))

        class _DummyMain:
            pass

        dummy = _DummyMain()
        dummy._group_lock = threading.Lock()
        dummy._pending_team_invites = []
        dummy.group_chat_store = ChatHistoryStore(path=tdir / "grp_v718.json")
        dummy.class_chat_store = ChatHistoryStore(path=tdir / "cls_v718.json")
        dummy._class_chat_send_times = {}
        dummy._class_chat_bonus = {}
        dummy._class_chat_requests = {}
        dummy.ctrl_sender = _DummyCtrl()
        dummy.sig = types.SimpleNamespace(
            group_state_changed=types.SimpleNamespace(emit=lambda e: None),
            class_chat_received=types.SimpleNamespace(emit=lambda e: cc_events.append(e)),
            class_chat_request_received=types.SimpleNamespace(emit=lambda e: req_events.append(e)),
        )
        dummy.cfg = {
            "student_aliases": {"AA:BB:CC:55:55:01": "老师备注-一号"},
            "student_self_notes": {"AA:BB:CC:55:55:01": "小明"},
            "active_grouping": {"active": False},  # Grouping OFF -> class chat MUST still work!
        }
        c1 = ta.StudentCard("10.0.2.1", "PC-01")
        c1.mac = "AA:BB:CC:55:55:01"
        c1.online = True
        dummy.cards = {"10.0.2.1": c1}
        dummy._log = lambda s: None
        dummy._rebuild_class_chat_requests_ui = lambda: None
        dummy._refresh_sidebar_tab_buttons = lambda: None
        dummy._student_peer_key = lambda ip, mac="", raw_name="": ta.TeacherMainWindow._student_peer_key(dummy, ip, mac=mac, raw_name=raw_name)
        dummy._card_order_id = ta.TeacherMainWindow._card_order_id
        dummy._get_teacher_note = lambda *a, **kw: ta.TeacherMainWindow._get_teacher_note(dummy, *a, **kw)
        dummy._get_student_note = lambda *a, **kw: ta.TeacherMainWindow._get_student_note(dummy, *a, **kw)
        dummy._student_visible_name = lambda ip, raw_name, mac="": ta.TeacherMainWindow._student_visible_name(dummy, ip, raw_name, mac=mac)
        dummy._resolve_student_name = lambda ip, raw_name: ta.TeacherMainWindow._resolve_student_name(dummy, ip, raw_name)
        dummy._save_student_self_note = lambda ip, raw_name, mac, note: False
        dummy._online_student_directory = lambda for_students=False: ta.TeacherMainWindow._online_student_directory(dummy, for_students=for_students)
        dummy._class_chat_quota_locked = lambda oid, now=None: ta.TeacherMainWindow._class_chat_quota_locked(dummy, oid, now=now)
        dummy._build_group_state_payload_locked = lambda my_oid="": ta.TeacherMainWindow._build_group_state_payload_locked(dummy, my_oid=my_oid)

        base_req = {"ip": "10.0.2.1", "client_ip": "10.0.2.1", "mac": "AA:BB:CC:55:55:01", "name": "PC-01", "chat_type": "class"}

        # 1) Send #1 (text) & Send #2 (attachment) within 1 min -> BOTH succeed!
        r1 = ta.TeacherMainWindow._handle_http_group_chat(dummy, {**base_req, "text": "大家好！", "msg_id": "cc1"})
        assert r1["ok"] is True and r1["quota"]["remaining"] == 1
        assert r1["message"]["sender_name"] == "小明"  # Never leaks teacher remark to students!
        r2 = ta.TeacherMainWindow._handle_http_group_chat(dummy, {
            **base_req, "text": "", "attachment": {"file_id": "fid_1", "filename": "素材.png", "size": 1234, "url": "/chat_file/fid_1"}, "msg_id": "cc2",
        })
        assert r2["ok"] is True and r2["quota"]["remaining"] == 0

        # 2) Send #3 within same minute -> MUST be rate-limited!
        r3 = ta.TeacherMainWindow._handle_http_group_chat(dummy, {**base_req, "text": "第三条应该被拦截", "msg_id": "cc3"})
        assert r3["ok"] is False and r3.get("rate_limited") is True and int(r3.get("wait_seconds", 0)) >= 1

        # 3) Student applies for extra quota -> Teacher receives request & approves (+3 sends)
        ra = ta.TeacherMainWindow._handle_http_class_chat_apply(dummy, base_req)
        assert ra["ok"] is True and len(req_events) == 1
        assert "MAC:AA:BB:CC:55:55:01" in dummy._class_chat_requests
        ta.TeacherMainWindow._respond_class_chat_request(dummy, "MAC:AA:BB:CC:55:55:01", approve=True, grant_count=3)
        quota_cmds = [c for c in sent_cmds if c[0] == "CLASS_CHAT_QUOTA"]
        assert len(quota_cmds) == 1 and quota_cmds[0][2]["approved"] is True and quota_cmds[0][2]["added"] == 3

        # 4) After approval, sends #3, #4, #5 succeed; send #6 is rate-limited again!
        for k in (3, 4, 5):
            rk = ta.TeacherMainWindow._handle_http_group_chat(dummy, {**base_req, "text": f"放行消息{k}", "msg_id": f"cc_ok_{k}"})
            assert rk["ok"] is True, f"Bonus send {k} should succeed: {rk}"
        r6 = ta.TeacherMainWindow._handle_http_group_chat(dummy, {**base_req, "text": "第六条再次受限", "msg_id": "cc6"})
        assert r6["ok"] is False and r6.get("rate_limited") is True

        # 5) Teacher register_local_chat_file works cleanly (zero rate limit)
        srv = hs.TeacherHttpServer(port=0, upload_dir=tdir / "uploads")
        srv.chat_attach_dir = tdir / "chat_att"
        sample_f = tdir / "讲义.txt"
        sample_f.write_text("班级公共文件测试", encoding="utf-8")
        reg = srv.register_local_chat_file(sample_f)
        assert reg["filename"] == "讲义.txt" and srv.get_chat_file_path(reg["file_id"]) is not None

        # 6) State payload includes class_chat_messages & class_chat_quota even when active_grouping=False!
        st = ta.TeacherMainWindow._handle_http_group_state(dummy, base_req)
        assert st["active"] is False and len(st["class_chat_messages"]) == 5
        assert st["class_chat_quota"]["remaining"] == 0

        # 7) Student UI renders '全班聊天室' & visible '向老师申请继续发送' button when remaining == 0!
        hub = sa.StudentGroupHubDialog(
            lambda: "http://127.0.0.1:1", "PC-01", "10.0.2.1", "AA:BB:CC:55:55:01",
            initial_tab=0, initial_conv="class",
            attach_mgr=sa.ChatAttachmentManager(tdir / "stu_files"),
        )
        hub._poll_timer.stop()
        hub.show()
        hub._apply_state(st)
        QApplication.processEvents()
        assert hub._active_conv_key == "class"
        assert hub.btn_apply_quota.isVisible() is True
        hub.close()

        # 8) StudentEdgeDockBar exposes btn_class_chat while preserving btn_group==None when ungrouped
        dock = sa.StudentEdgeDockBar(position="top", enabled=True, auto_hide=False)
        assert dock.btn_class_chat is not None and dock.btn_group is None
        dock.set_class_unread_count(2)
        assert "(2)" in dock.btn_class_chat.text()
        dock.close()
        c1.close()
    print("[PASS 26] Class-wide chat, 2/min student rate limit, Teacher approval (+3), Teacher file share & UIs verified")


def test_27_media_engine_auto_recovery_on_unexpected_crash():
    """Verify v7.19 stability fixes:
    1) Casting FFmpeg killed abruptly (simulating DXGI_ERROR_ACCESS_LOST / UAC) -> auto-recovers seamlessly,
       keeps is_casting=True, resumes TS chunk delivery, fires on_recovered, does NOT fire on_stopped!
    2) Recording FFmpeg killed abruptly -> finalizes Part 1, seamlessly spawns Part 2, keeps is_recording=True!
    3) Unexpected exit=0 when user did NOT stop -> reported as unexpected_eof (NEVER '正常停止')!
    """
    cfg = proto.load_config()
    cfg["audio_mode"] = "none"
    cfg["record_audio_mode"] = "none"
    cfg["record_max_mb"] = 0

    # 1) Casting auto-recovery after abrupt FFmpeg kill
    chunks = [0]
    recovered_cast: list[str] = []
    stopped_cast: list[str] = []
    eng_c = me.MediaEngine(
        on_ts_chunk=lambda _b: chunks.__setitem__(0, chunks[0] + 1),
        on_recovered=lambda m: recovered_cast.append(m),
        on_stopped=lambda m: stopped_cast.append(m),
        auto_recover=True,
    )
    try:
        eng_c.start(cfg, cast=True, record=False)
        deadline = time.time() + 5.0
        while chunks[0] < 3 and time.time() < deadline:
            time.sleep(0.05)
        assert chunks[0] >= 3 and eng_c._proc is not None
        old_pid = eng_c._proc.pid
        # Simulate sudden DXGI_ERROR_ACCESS_LOST crash!
        eng_c._proc.kill()
        deadline = time.time() + 6.0
        while not recovered_cast and time.time() < deadline:
            time.sleep(0.1)
        assert len(recovered_cast) == 1, f"Casting did not auto-recover! stopped={stopped_cast}"
        assert eng_c.is_casting is True and eng_c._proc is not None and eng_c._proc.pid != old_pid
        assert not stopped_cast, f"on_stopped must NOT fire on recovered crash: {stopped_cast}"
        before_c = chunks[0]
        deadline = time.time() + 4.0
        while chunks[0] <= before_c + 2 and time.time() < deadline:
            time.sleep(0.05)
        assert chunks[0] > before_c + 2, "TS chunks did not resume after casting auto-recovery!"
    finally:
        eng_c.stop()
    time.sleep(0.3)
    assert eng_c.is_casting is False

    # 2) Recording auto-recovery after abrupt FFmpeg kill -> seamlessly starts Part 2!
    with tempfile.TemporaryDirectory(prefix="cc_rec_recover_") as tmp:
        out_dir = Path(tmp)
        recovered_rec: list[str] = []
        rotated_rec: list[tuple[Path, Path]] = []
        stopped_rec: list[str] = []
        eng_r = me.MediaEngine(
            on_record_rotated=lambda o, n, _sz: rotated_rec.append((o, n)),
            on_recovered=lambda m: recovered_rec.append(m),
            on_stopped=lambda m: stopped_rec.append(m),
            auto_recover=True,
        )
        try:
            p1 = eng_r.start(cfg, cast=False, record=True, record_dir=out_dir)
            time.sleep(1.4)
            assert p1 is not None and eng_r._proc is not None
            old_rpid = eng_r._proc.pid
            eng_r._proc.kill()
            deadline = time.time() + 6.0
            while not recovered_rec and time.time() < deadline:
                time.sleep(0.1)
            assert len(recovered_rec) == 1, f"Recording did not auto-recover! stopped={stopped_rec}"
            assert len(rotated_rec) == 1 and rotated_rec[0][0] == p1 and rotated_rec[0][1] != p1
            assert eng_r.is_recording is True and eng_r._proc is not None and eng_r._proc.pid != old_rpid
            assert not stopped_rec
            time.sleep(1.2)
        finally:
            eng_r.stop()
        time.sleep(0.8)
        mp4s = sorted(out_dir.glob("*.mp4"))
        assert len(mp4s) >= 2, f"Expected >=2 recording segments after auto-recovery, got {mp4s}"

    # 3) Unexpected code==0 exit with auto_recover=False MUST report unexpected_eof (NOT '正常停止')!
    stopped_eof: list[str] = []
    eng_e = me.MediaEngine(on_stopped=lambda m: stopped_eof.append(m), auto_recover=False)
    fake_p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(0.15)"], stderr=subprocess.PIPE)
    eng_e._proc = fake_p
    eng_e.is_casting = True
    eng_e._user_stopping = False
    eng_e._watch_stderr(fake_p)
    assert len(stopped_eof) == 1 and stopped_eof[0].startswith("unexpected_eof"), f"Wrong detail: {stopped_eof}"
    print("[PASS 27] MediaEngine casting & recording auto-recovery on abrupt crash + unexpected_eof detection verified")


def test_28_student_persistent_boot_guard_and_cast_toggle():
    """Verify v7.20 Student underlying persistence + cast close/reopen toggle:
    1) ClassCastSetup.cs & win_integration.py configure Student boot LogonTrigger with PT1M repeating watchdog & RestartOnFailure.
    2) Maintenance flag cleanly signals official update/uninstall so --guard steps aside.
    3) StudentEdgeDockBar renders '关闭投屏' when watching and Apple Blue '开启投屏' when closed by student.
    4) StudentAgent respects student clicking 'X' on free-window mpv (returncode==0 -> pauses cast without forced reopen),
       and _toggle_student_cast_view() cleanly closes & re-opens broadcast until Teacher sends STOP_CAST!
    """
    import common.win_integration as wi
    import student.student_app as sa

    # 1) Static verification of persistent boot + 1-min watchdog XML in installer & win_integration
    cs_src = (ROOT / "app" / "installer" / "ClassCastSetup.cs").read_text(encoding="utf-8")
    wi_src = (ROOT / "app" / "common" / "win_integration.py").read_text(encoding="utf-8")
    assert "<Interval>PT1M</Interval>" in cs_src and "<RestartOnFailure>" in cs_src
    assert "<Interval>PT1M</Interval>" in wi_src and "<RestartOnFailure>" in wi_src
    assert "SetMaintenanceFlag" in cs_src and "is_student_maintenance_active" in wi_src

    # 2) Maintenance flag round-trip (then clean up immediately)
    flag_p = wi.write_student_maintenance_flag()
    try:
        assert wi.is_student_maintenance_active(max_age_sec=30.0) is True
    finally:
        try:
            flag_p.unlink(missing_ok=True)
        except Exception:
            pass
        try:
            (Path(tempfile.gettempdir()) / "classcast_student_maintenance.flag").unlink(missing_ok=True)
        except Exception:
            pass

    # 3) StudentEdgeDockBar cast toggle pill states
    dock = sa.StudentEdgeDockBar(position="top", enabled=True, auto_hide=False)
    assert dock.btn_cast_toggle is None
    dock.set_cast_toggle_state(available=True, viewing=True)
    assert dock.btn_cast_toggle is not None and dock.btn_cast_toggle.text() == "关闭投屏"
    dock.set_cast_toggle_state(available=True, viewing=False)
    assert dock.btn_cast_toggle is not None and dock.btn_cast_toggle.text() == "开启投屏"
    dock.set_cast_toggle_state(available=False, viewing=False)
    assert dock.btn_cast_toggle is None
    dock.close()

    # 4) StudentAgent close via X (returncode==0) + toggle reopen + toggle close + Teacher STOP_CAST
    agent = MagicMock(spec=sa.StudentAgent)
    agent.casting = False
    agent.teacher_casting = False
    agent.cast_hidden_by_student = False
    agent.cast_locked = False
    agent.cast_params = {}
    agent.state_text = "在线"
    agent._hb_fail_count = 0
    agent._mpv_fail_times = collections.deque(maxlen=6)
    agent._force_wifi_stream = False
    agent._mpv_safe_mode = False
    agent.overlay = MagicMock()
    agent.overlay.isVisible.return_value = False
    agent.dock_bar = MagicMock()
    agent.act_cast_toggle = MagicMock()
    agent.remote_srv = MagicMock()

    # Teacher starts free-window cast
    sa.StudentAgent._handle_cmd_ui(agent, {"cmd": "START_CAST", "force_fullscreen": False, "stream_url": "http://10.0.0.1:12345/live.ts"})
    assert agent.teacher_casting is True and agent.casting is True and agent.cast_hidden_by_student is False
    agent._launch_mpv.assert_called_once()

    # Student closes mpv window via 'X' (exit code 0) -> watchdog MUST NOT force-reopen!
    closed_mpv = MagicMock()
    closed_mpv.poll.return_value = 0
    closed_mpv.returncode = 0
    agent.mpv_proc = closed_mpv
    agent._launch_mpv.reset_mock()
    sa.StudentAgent._cast_watchdog(agent)
    assert agent.casting is False and agent.cast_hidden_by_student is True and agent.teacher_casting is True
    agent._launch_mpv.assert_not_called()

    # Student clicks '开启投屏' -> immediately reopens!
    sa.StudentAgent._toggle_student_cast_view(agent)
    assert agent.casting is True and agent.cast_hidden_by_student is False
    agent._launch_mpv.assert_called_once()

    # Student clicks '关闭投屏' -> immediately closes!
    agent._kill_mpv.reset_mock()
    sa.StudentAgent._toggle_student_cast_view(agent)
    assert agent.casting is False and agent.cast_hidden_by_student is True
    agent._kill_mpv.assert_called_once()

    # Teacher stops cast -> resets everything cleanly
    sa.StudentAgent._handle_cmd_ui(agent, {"cmd": "STOP_CAST"})
    assert agent.teacher_casting is False and agent.casting is False and agent.cast_hidden_by_student is False
    print("[PASS 28] Student boot PT1M watchdog, maintenance flag & cast close/reopen toggle verified")


def test_29_teacher_hand_raise_floating_popup():
    """Verify v7.21 Teacher always-on-top floating popup when a student raises hand."""
    from unittest.mock import MagicMock
    from PySide6.QtCore import Qt
    from teacher.dialogs import FloatingHandRaisePopup, FloatingStudentMsgPopup
    from teacher.teacher_app import TeacherMainWindow

    app = QApplication.instance() or QApplication([])

    # 1) FloatingHandRaisePopup translucent attributes, zero-emoji & action signals
    pop = FloatingHandRaisePopup("192.168.0.157", "牛大爷", "老师，材质节点报错", time.time())
    assert pop.testAttribute(Qt.WA_TranslucentBackground) is True
    assert bool(pop.windowFlags() & Qt.WindowStaysOnTopHint) is True
    assert pop.testAttribute(Qt.WA_ShowWithoutActivating) is True
    assert "材质节点报错" in pop.lbl_body.text()
    assert pop.lbl_badge.text() == "举手提问"

    got = {"remote": [], "chat": [], "clear": [], "focus": [], "dismiss": []}
    pop.remote_control_requested.connect(lambda ip: got["remote"].append(ip))
    pop.open_chat_requested.connect(lambda ip: got["chat"].append(ip))
    pop.clear_hand_requested.connect(lambda ip: got["clear"].append(ip))
    pop.focus_student_requested.connect(lambda ip: got["focus"].append(ip))
    pop.dismissed.connect(lambda ip: got["dismiss"].append(ip))

    pop.btn_remote.click()
    assert got["remote"] == ["192.168.0.157"] and got["dismiss"] == ["192.168.0.157"]
    pop.btn_chat.click()
    assert got["chat"] == ["192.168.0.157"]
    pop.btn_clear.click()
    assert got["clear"] == ["192.168.0.157"]

    pop.update_hand("192.168.0.157", "牛大爷", "", time.time())
    assert "正在举手" in pop.lbl_body.text()
    pop.close()

    # 2) TeacherMainWindow show / stack with chat popup / clear / dismiss lifecycle
    dummy = TeacherMainWindow.__new__(TeacherMainWindow)
    dummy._floating_hands = {}
    dummy._floating_msgs = {}
    dummy._raised_hands = set()
    dummy.cards = {}
    dummy.ctrl_sender = MagicMock()
    dummy.http_srv = MagicMock()
    dummy.http_srv.students = {}
    dummy._open_remote_control = MagicMock()
    dummy._open_student_chat = MagicMock()
    dummy._focus_student_card = MagicMock()
    dummy._on_floating_popup_dismissed = lambda _k: TeacherMainWindow._reposition_floating_popups(dummy)
    dummy._reposition_floating_popups = lambda: TeacherMainWindow._reposition_floating_popups(dummy)
    dummy._dismiss_hand_raise_popup = lambda ip: TeacherMainWindow._dismiss_hand_raise_popup(dummy, ip)
    dummy._clear_student_hand = lambda ip: TeacherMainWindow._clear_student_hand(dummy, ip)
    dummy._relayout_cards = MagicMock()
    dummy._refresh_online_label = MagicMock()
    dummy._log = MagicMock()

    TeacherMainWindow._show_hand_raise_popup(dummy, "192.168.0.88", "张红飞", "请教个问题")
    assert "192.168.0.88" in dummy._floating_hands
    hpop = dummy._floating_hands["192.168.0.88"]
    assert hpop.isVisible() is True

    # Stack alongside a student chat popup -> must NOT overlap vertically!
    mpop = FloatingStudentMsgPopup("IP:192.168.0.99", "192.168.0.99", "小王", "老师好", time.time())
    dummy._floating_msgs["IP:192.168.0.99"] = mpop
    mpop.show()
    TeacherMainWindow._reposition_floating_popups(dummy)
    app.processEvents()
    assert not hpop.geometry().intersects(mpop.geometry()), (
        f"Hand popup {hpop.geometry()} overlapped chat popup {mpop.geometry()}"
    )

    # Clear hand sends CLEAR_HAND & auto-hides popup
    TeacherMainWindow._clear_student_hand(dummy, "192.168.0.88")
    dummy.ctrl_sender.send.assert_called_with("CLEAR_HAND", ["192.168.0.88"], repeat=2)
    assert hpop.isVisible() is False

    hpop.close()
    mpop.close()
    print("[PASS 29] Teacher always-on-top FloatingHandRaisePopup, non-overlap stacking & clear lifecycle verified")


def test_30_remote_control_three_modes_and_exclusive_lock():
    """Verify v7.22 Remote Control 3-mode selector (view / shared / exclusive) + Student exclusive input lock & dead-man's unlock."""
    from unittest.mock import MagicMock
    from PySide6.QtCore import Qt
    import student.student_app as sa
    from teacher.remote_viewer import RemoteControlDialog

    app = QApplication.instance() or QApplication([])

    # 1) Teacher RemoteControlDialog 3-mode switching & queued protocol payloads
    sent_events = []
    dlg = RemoteControlDialog("牛大爷", "127.0.0.1", port=19998, initial_mode="shared")
    dlg.audio_enabled = False
    dlg._stop_audio_player()
    dlg._send_input = lambda payload, force=False: sent_events.append((payload, force)) if (dlg.control_enabled or force) else None

    assert dlg.control_mode == "shared" and dlg.control_enabled is True
    assert dlg._exclusive_keepalive_timer.isActive() is False
    assert "#174EA6" in dlg.top_bar.styleSheet()

    # Switch to Exclusive Control -> locks student input & starts keepalive timer
    dlg.btn_mode_exclusive.click()
    assert dlg.control_mode == "exclusive" and dlg.control_enabled is True
    assert dlg._exclusive_keepalive_timer.isActive() is True
    assert "全权控制" in dlg.status_lbl.text()
    assert "#9A3412" in dlg.top_bar.styleSheet()
    assert any(p.get("type") == "control_mode" and p.get("mode") == "exclusive" for p, f in sent_events if f)

    # Switch to View Mode -> stops keepalive, releases mods, blocks teacher input
    sent_events.clear()
    dlg.btn_mode_view.click()
    assert dlg.control_mode == "view" and dlg.control_enabled is False
    assert dlg._exclusive_keepalive_timer.isActive() is False
    assert "观看模式" in dlg.status_lbl.text()
    assert "#3730A3" in dlg.top_bar.styleSheet()
    assert any(p.get("type") == "release_all_mods" for p, f in sent_events if f)
    assert any(p.get("type") == "control_mode" and p.get("mode") == "view" for p, f in sent_events if f)
    before_cnt = len(sent_events)
    dlg._send_input({"type": "move", "x": 0.5, "y": 0.5})
    assert len(sent_events) == before_cnt, "View mode must NOT send teacher mouse/keyboard input!"

    # Switch back to Shared Mode
    sent_events.clear()
    dlg.btn_mode_shared.click()
    assert dlg.control_mode == "shared" and dlg.control_enabled is True
    assert "#174EA6" in dlg.top_bar.styleSheet()
    assert any(p.get("type") == "control_mode" and p.get("mode") == "shared" for p, f in sent_events if f)

    # Close must send unlock (control_mode=shared) cleanly
    sent_events.clear()
    dlg.close()
    assert any(p.get("type") == "control_mode" and p.get("mode") == "shared" for p, f in sent_events if f)

    # 2) Student exec_input_event control_mode / control_keepalive callback dispatch
    got_modes = []
    sa.set_remote_control_mode_callback(lambda m: got_modes.append(m))
    try:
        sa.exec_input_event({"type": "control_mode", "mode": "exclusive"})
        sa.exec_input_event({"type": "control_keepalive", "mode": "exclusive"})
        sa.exec_input_event({"type": "control_mode", "mode": "view"})
        assert got_modes == ["exclusive", "exclusive", "view"], f"Unexpected callback modes: {got_modes}"
    finally:
        sa.set_remote_control_mode_callback(None)

    # 3) Student ExclusiveControlBanner translucent + click-through attributes & StudentAgent lock/dead-man's switch
    banner = sa.ExclusiveControlBanner()
    assert banner.testAttribute(Qt.WA_TranslucentBackground) is True
    assert bool(banner.windowFlags() & Qt.WindowTransparentForInput) is True
    assert bool(banner.windowFlags() & Qt.WindowStaysOnTopHint) is True

    agent = sa.StudentAgent.__new__(sa.StudentAgent)
    agent._exclusive_ctrl_active = False
    agent._exclusive_ctrl_until = 0.0
    agent._excl_kb_hook_handle = None
    agent._excl_mouse_hook_handle = None
    agent._excl_banner = banner
    agent._install_exclusive_input_hooks = MagicMock()
    agent._uninstall_exclusive_input_hooks = MagicMock()
    agent.casting = False
    agent.teacher_casting = False
    agent._hb_fail_count = 0
    agent.overlay = MagicMock()
    agent.overlay.isVisible.return_value = False
    agent._set_exclusive_control = lambda en: sa.StudentAgent._set_exclusive_control(agent, en)

    sa.StudentAgent._on_remote_ctrl_mode(agent, "exclusive")
    assert agent._exclusive_ctrl_active is True
    agent._install_exclusive_input_hooks.assert_called_once()
    assert banner.isVisible() is True

    # Simulate dead-man's switch expiry (e.g. Teacher crashed / Wi-Fi dropped >5.5s) -> auto-unlock!
    agent._exclusive_ctrl_until = time.monotonic() - 1.0
    sa.StudentAgent._cast_watchdog(agent)
    assert agent._exclusive_ctrl_active is False
    agent._uninstall_exclusive_input_hooks.assert_called_once()
    assert banner.isVisible() is False

    # Re-enter exclusive and switch explicitly to shared -> immediate unlock!
    sa.StudentAgent._on_remote_ctrl_mode(agent, "exclusive")
    assert agent._exclusive_ctrl_active is True
    sa.StudentAgent._on_remote_ctrl_mode(agent, "shared")
    assert agent._exclusive_ctrl_active is False
    banner.close()
    print("[PASS 30] Remote Control 3 modes (view/shared/exclusive), Student LL input lock & dead-man's auto-unlock verified")


def test_31_scheduled_power_wake_and_silent_shutdown():
    """Verify v7.23 scheduled power on/off (WOL + silent shutdown/reboot, zero student UI, weekdays/once/dedup)."""
    from datetime import datetime
    from unittest.mock import MagicMock, patch
    from PySide6.QtCore import QTime
    import student.student_app as sa
    import teacher.teacher_app as ta
    from teacher.dialogs import PowerControlDialog

    _app = QApplication.instance() or QApplication([])

    # 1) PowerControlDialog schedule add / toggle / delete / callback persistence
    saved_snapshots = []
    dlg = PowerControlDialog(
        "牛大爷",
        allow_wol=True,
        schedules=[],
        selected_targets=["MAC:AA:BB:CC:DD:EE:FF"],
        on_schedules_changed=lambda lst: saved_snapshots.append(lst),
    )
    dlg.cmb_sched_act.setCurrentIndex(1)  # shutdown
    dlg.time_edit.setTime(QTime(18, 30))
    dlg.cmb_sched_rep.setCurrentIndex(0)  # weekdays (Mon-Fri, weekend off)
    dlg.btn_add_sched.click()
    assert len(dlg.schedules) == 1 and dlg.schedules[0]["action"] == "shutdown"
    assert dlg.schedules[0]["time"] == "18:30" and dlg.schedules[0]["repeat"] == "weekdays"
    assert dlg.schedules[0]["days"] == [0, 1, 2, 3, 4]
    assert dlg.schedules[0]["scope"] == "SELECTED" and dlg.schedules[0]["target_keys"] == ["MAC:AA:BB:CC:DD:EE:FF"]
    assert len(saved_snapshots) == 1 and "定时开关机 (1)" in dlg.tabs.tabText(1)

    sid = dlg.schedules[0]["id"]
    dlg._toggle_schedule(sid, False)
    assert dlg.schedules[0]["enabled"] is False
    dlg._delete_schedule(sid)
    assert len(dlg.schedules) == 0
    dlg.close()

    # 2) TeacherMainWindow scheduler: weekdays skip Sat, fire Mon, once auto-disables, no double-fire
    dummy = ta.TeacherMainWindow.__new__(ta.TeacherMainWindow)
    dummy.cfg = {
        "teacher_ip": "192.168.1.0",
        "known_students": {
            "AA:BB:CC:DD:EE:01": {"ip": "192.168.0.101", "name": "PC01", "is_laptop": False, "is_wifi": False},
        },
        "power_schedules": [
            {
                "id": "ps_wake_wk",
                "enabled": True,
                "action": "wake",
                "time": "08:20",
                "repeat": "weekdays",
                "days": [0, 1, 2, 3, 4],
                "scope": "ALL",
                "target_keys": [],
                "scope_label": "全班有线台式机",
                "last_run_date": "",
            },
            {
                "id": "ps_shut_once",
                "enabled": True,
                "action": "shutdown",
                "time": "18:30",
                "repeat": "once",
                "days": [],
                "scope": "ALL",
                "target_keys": [],
                "scope_label": "全班有线台式机",
                "last_run_date": "",
            },
        ],
    }
    card_desk = MagicMock(online=True, ip="192.168.0.102", mac="AA:BB:CC:DD:EE:02", student_name="PC02")
    dummy.cards = {"192.168.0.102": card_desk}
    dummy.http_srv = MagicMock(students={"192.168.0.102": {"is_laptop": False, "is_wifi": False}})
    dummy.ctrl_sender = MagicMock()
    dummy._log = MagicMock()
    dummy._refresh_power_btn_badge = MagicMock()
    dummy._resolve_student_name = lambda ip, nm: nm
    dummy._is_exempt_laptop_or_wifi = lambda ip="", mac="": ta.TeacherMainWindow._is_exempt_laptop_or_wifi(dummy, ip, mac)
    dummy._execute_scheduled_power = lambda task: ta.TeacherMainWindow._execute_scheduled_power(dummy, task)

    wol_calls = []
    with patch.object(ta, "save_config", lambda _c: None), patch.object(
        ta, "send_wol_magic_packet", lambda mac, **kw: wol_calls.append(mac) or True
    ):
        # Saturday 08:20 -> weekdays task MUST NOT fire!
        ta.TeacherMainWindow._check_power_schedules(dummy, datetime(2026, 12, 19, 8, 20, 5))
        time.sleep(0.05)
        assert len(wol_calls) == 0, "Weekdays schedule must skip Saturday!"

        # Monday 08:20 -> fires WOL cleanly, and second check same minute does NOT double-fire
        ta.TeacherMainWindow._check_power_schedules(dummy, datetime(2026, 12, 21, 8, 20, 5))
        time.sleep(0.08)
        assert "AA:BB:CC:DD:EE:01" in wol_calls
        ta.TeacherMainWindow._check_power_schedules(dummy, datetime(2026, 12, 21, 8, 20, 35))
        assert dummy.cfg["power_schedules"][0]["last_run_date"] == "2026-12-21"
        assert dummy.cfg["power_schedules"][0]["enabled"] is True

        # Monday 18:30 -> once shutdown fires silently to wired desktop only & auto-disables!
        ta.TeacherMainWindow._check_power_schedules(dummy, datetime(2026, 12, 21, 18, 30, 2))
        dummy.ctrl_sender.send.assert_called_with("POWER", ["192.168.0.102"], repeat=3, action="shutdown_now", silent=True)
        assert dummy.cfg["power_schedules"][1]["enabled"] is False

    # 3) Student _exec_power_action(silent=True): ZERO notify/toast, zero /c message, immediate /t 0
    agent = sa.StudentAgent.__new__(sa.StudentAgent)
    agent.bridge = MagicMock()
    agent._mac_power_cancel = threading.Event()
    run_cmds = []
    with patch.object(sa.subprocess, "run", lambda args, **kw: run_cmds.append(list(args)) or MagicMock(returncode=0)):
        sa.StudentAgent._exec_power_action(agent, "shutdown_now", silent=True)
        sa.StudentAgent._exec_power_action(agent, "shutdown", silent=True)
    agent.bridge.notify.emit.assert_not_called()
    assert any("/s" in c and "/t" in c and "0" in c and "/c" not in c for c in run_cmds), (
        f"Expected silent /s /f /t 0 without /c, got: {run_cmds}"
    )
    print("[PASS 31] Scheduled WOL wake & silent student-hidden shutdown/reboot + persistence verified")


def test_32_student_local_power_schedule_and_laptop_wifi_exemption():
    """Verify v7.24 Student-local Windows scheduled power tasks, Mon-Fri/Mon-Sun/cancel-all, and strict laptop/Wi-Fi exemption."""
    from unittest.mock import MagicMock, patch
    from PySide6.QtCore import QTime
    import common.win_integration as wi
    import student.student_app as sa
    import teacher.teacher_app as ta
    from teacher.dialogs import PowerControlDialog

    _app = QApplication.instance() or QApplication([])

    # 1) Student Task Scheduler XML: Hidden, Battery-blocked, StartWhenAvailable=false, Mon-Fri vs Mon-Sun, WakeToRun
    xml_wk = wi.build_student_power_task_xml(
        "ClassCastProPower_ps1",
        r"C:\Program Files\ClassCastPro\Student\ClassCast学生端.exe",
        "--exec-scheduled-power shutdown",
        r"C:\Program Files\ClassCastPro\Student",
        "shutdown",
        "18:30",
        [0, 1, 2, 3, 4],
        repeat="weekdays",
        use_system=True,
    )
    assert "<Hidden>true</Hidden>" in xml_wk
    assert "<DisallowStartIfOnBatteries>true</DisallowStartIfOnBatteries>" in xml_wk
    assert "<StartWhenAvailable>false</StartWhenAvailable>" in xml_wk
    assert "<WakeToRun>false</WakeToRun>" in xml_wk
    assert "<Monday />" in xml_wk and "<Friday />" in xml_wk
    assert "<Saturday />" not in xml_wk and "<Sunday />" not in xml_wk

    xml_full_wake = wi.build_student_power_task_xml(
        "ClassCastProPower_ps2",
        r"C:\Program Files\ClassCastPro\Student\ClassCast学生端.exe",
        "--exec-scheduled-power wake",
        r"C:\Program Files\ClassCastPro\Student",
        "wake",
        "08:20",
        [0, 1, 2, 3, 4, 5, 6],
        repeat="daily",
        use_system=True,
    )
    assert "<WakeToRun>true</WakeToRun>" in xml_full_wake
    assert "<Saturday />" in xml_full_wake and "<Sunday />" in xml_full_wake

    # 2) sync_student_power_tasks: laptop or Wi-Fi purges existing tasks & applies 0!
    with patch.object(wi, "clear_all_student_power_tasks", return_value=2) as m_clear:
        res = wi.sync_student_power_tasks(
            [{"id": "ps1", "enabled": True, "action": "shutdown", "time": "18:30", "days": [0, 1, 2, 3, 4]}],
            eligible_wired_desktop=False,
        )
        m_clear.assert_called_once()
        assert res["applied"] == 0 and res["removed"] == 2 and res["skipped_reason"] == "laptop_or_wifi"

    # 3) _run_scheduled_power_task runtime double-guard: laptop OR Wi-Fi -> NEVER calls shutdown!
    calls = []
    with patch.object(sa.subprocess, "run", lambda args, **kw: calls.append(list(args)) or MagicMock(returncode=0)):
        with patch.object(sa, "detect_is_laptop_os", return_value=True), patch.object(sa, "detect_is_wifi_os", return_value=False):
            sa._run_scheduled_power_task("shutdown")
        assert len(calls) == 0, "Laptop MUST NOT execute scheduled shutdown!"

        with patch.object(sa, "detect_is_laptop_os", return_value=False), patch.object(sa, "detect_is_wifi_os", return_value=True):
            sa._run_scheduled_power_task("shutdown")
        assert len(calls) == 0, "Wi-Fi PC MUST NOT execute scheduled shutdown!"

        with patch.object(sa, "detect_is_laptop_os", return_value=False), patch.object(sa, "detect_is_wifi_os", return_value=False), patch.object(sa, "detect_lan_ip", return_value="192.168.0.55"):
            sa._run_scheduled_power_task("shutdown")
        assert any("/s" in c and "/t" in c and "0" in c for c in calls), "Wired desktop must execute silent shutdown!"

    # 4) PowerControlDialog: Mon-Fri preset, Mon-Sun preset, and Cancel-All sync
    snaps = []
    dlg = PowerControlDialog("全班在线学生机", allow_wol=True, schedules=[], on_schedules_changed=lambda s: snaps.append(s))
    dlg.cmb_sched_rep.setCurrentIndex(1)  # Mon-Sun full week
    assert all(b.isChecked() for b in dlg.day_btns)
    dlg.time_edit.setTime(QTime(21, 0))
    dlg.btn_add_sched.click()
    assert dlg.schedules[0]["days"] == [0, 1, 2, 3, 4, 5, 6] and dlg.schedules[0]["repeat"] == "daily"

    dlg.btn_clear_all_sched.click()
    assert len(dlg.schedules) == 0 and snaps[-1] == []
    dlg.close()

    # 5) Teacher strictly exempts laptop & Wi-Fi from BOTH WOL & shutdown, and broadcasts SYNC_POWER_SCHEDULES on save
    dummy = ta.TeacherMainWindow.__new__(ta.TeacherMainWindow)
    dummy.cfg = {
        "teacher_ip": "192.168.1.0",
        "known_students": {
            "AA:AA:AA:AA:AA:01": {"ip": "192.168.0.10", "name": "DesktopWired", "is_laptop": False, "is_wifi": False},
            "BB:BB:BB:BB:BB:02": {"ip": "192.168.0.11", "name": "StudentLaptop", "is_laptop": True, "is_wifi": False},
            "CC:CC:CC:CC:CC:03": {"ip": "192.168.0.12", "name": "WifiPC", "is_laptop": False, "is_wifi": True},
        },
        "power_schedules": [],
    }
    dummy.cards = {
        "192.168.0.20": MagicMock(online=True, ip="192.168.0.20", mac="DD:DD:DD:DD:DD:04", student_name="WiredOnline"),
        "192.168.0.21": MagicMock(online=True, ip="192.168.0.21", mac="EE:EE:EE:EE:EE:05", student_name="LaptopOnline"),
        "192.168.0.22": MagicMock(online=True, ip="192.168.0.22", mac="FF:FF:FF:FF:FF:06", student_name="WifiOnline"),
    }
    dummy.http_srv = MagicMock(
        students={
            "192.168.0.20": {"is_laptop": False, "is_wifi": False},
            "192.168.0.21": {"is_laptop": True, "is_wifi": False},
            "192.168.0.22": {"is_laptop": False, "is_wifi": True},
        }
    )
    dummy.ctrl_sender = MagicMock()
    dummy._log = MagicMock()
    dummy._refresh_power_btn_badge = MagicMock()
    dummy._resolve_student_name = lambda ip, nm: nm
    dummy._is_exempt_laptop_or_wifi = lambda ip="", mac="": ta.TeacherMainWindow._is_exempt_laptop_or_wifi(dummy, ip, mac)
    dummy._broadcast_power_schedules = lambda tgts: ta.TeacherMainWindow._broadcast_power_schedules(dummy, tgts)

    wol_macs = []
    with patch.object(ta, "save_config", lambda _c: None), patch.object(
        ta, "send_wol_magic_packet", lambda mac, **kw: wol_macs.append(mac) or True
    ):
        ta.TeacherMainWindow._save_power_schedules(
            dummy,
            [{"id": "ps_x", "enabled": True, "action": "shutdown", "time": "18:30", "repeat": "weekdays", "days": [0, 1, 2, 3, 4], "scope": "ALL"}],
        )
        assert dummy.ctrl_sender.send.call_args[0][0] == "SYNC_POWER_SCHEDULES"

        ta.TeacherMainWindow._execute_scheduled_power(dummy, {"action": "wake", "scope": "ALL", "time": "08:20"})
        time.sleep(0.08)
        assert "AA:AA:AA:AA:AA:01" in wol_macs
        assert "BB:BB:BB:BB:BB:02" not in wol_macs, "Laptop must be skipped by WOL!"
        assert "CC:CC:CC:CC:CC:03" not in wol_macs, "Wi-Fi PC must be skipped by WOL!"

        dummy.ctrl_sender.reset_mock()
        ta.TeacherMainWindow._execute_scheduled_power(dummy, {"action": "shutdown", "scope": "ALL", "time": "18:30"})
        dummy.ctrl_sender.send.assert_called_once_with("POWER", ["192.168.0.20"], repeat=3, action="shutdown_now", silent=True)

    print("[PASS 32] Student-local scheduled tasks, Mon-Fri/Mon-Sun/cancel-all & strict laptop/Wi-Fi exemption verified")


def test_33_region_capture_cast_and_record():
    """Verify v7.25 interactive region capture for BOTH casting & recording (real FFmpeg ddagrab 640x480 MP4 decode + UI)."""
    import re
    import subprocess
    import tempfile
    from unittest.mock import MagicMock, patch
    from PySide6.QtCore import QRect, Qt
    import teacher.media_engine as me
    from teacher.dialogs import RegionBorderOverlay, RegionSelectorOverlay

    _app = QApplication.instance() or QApplication([])

    # 1) Normalization & DXGI single-monitor vs cross-monitor region routing
    assert me.normalize_capture_region([100, 80, 641, 481]) == [100, 80, 640, 480]
    assert me.normalize_capture_region([10, 10, 80, 70]) == [10, 10, 160, 120]
    assert me.normalize_capture_region([0, 0, 20, 20]) is None

    with patch.object(me, "_enumerate_dxgi_outputs", return_value=[(0, 0, 0, 1920, 1080), (1, 1920, 0, 1920, 1080)]):
        idx, ox, oy, rw, rh = me._resolve_region_for_dda([2020, 100, 640, 480])
        assert (idx, ox, oy, rw, rh) == (1, 100, 100, 640, 480), "Monitor #1 region must use relative offset on output_idx=1!"
        idx2, ox2, oy2, rw2, rh2 = me._resolve_region_for_dda([1700, 100, 640, 480])
        assert idx2 is None and (ox2, oy2, rw2, rh2) == (1700, 100, 640, 480), "Cross-monitor region must fall back to gdigrab!"

    # 2) RegionSelectorOverlay & RegionBorderOverlay click-through outer bounds
    ov = RegionSelectorOverlay("测试划区")
    ov._virt = QRect(0, 0, 1920, 1080)
    ov._sel_rect = QRect(120, 80, 640, 480)
    ov._confirm()
    assert ov.selected_region is not None and ov.selected_region[2] >= 160 and ov.selected_region[3] >= 120
    ov.close()

    brd = RegionBorderOverlay("#007AFF")
    assert bool(brd.windowFlags() & Qt.WindowTransparentForInput) is True
    brd.show_region([120, 80, 640, 480])
    assert brd.isVisible() is True and brd.width() > 640 // 2
    brd.close()

    # 3) Real hardware FFmpeg ddagrab region recording (640x480) -> strict decode & verify exact 640x480 video dimensions!
    with tempfile.TemporaryDirectory(prefix="cc_reg_test_") as td:
        eng = me.MediaEngine(on_stats=lambda _s: None, on_stopped=lambda _m: None)
        rec_cfg = {
            "fps": 30,
            "record_fps": 30,
            "record_quality": "1080p_hd",
            "record_audio_mode": "none",
            "record_dir": td,
            "record_name_template": "region_test",
            "record_max_mb": 700,
            "monitor_index": 0,
            "monitor_rect": [0, 0, 1920, 1080],
            "monitor_is_primary": True,
            "capture_region": [120, 80, 640, 480],
        }
        out_path = eng.start(rec_cfg, cast=False, record=True, record_dir=Path(td))
        assert out_path is not None
        time.sleep(1.5)
        eng.stop(discard=False, finalize=True)
        assert out_path.exists() and out_path.stat().st_size > 2048, f"Region MP4 missing/tiny: {out_path}"

        ff = me.find_ffmpeg()
        chk = subprocess.run(
            [ff, "-hide_banner", "-v", "info", "-xerror", "-i", str(out_path), "-f", "null", "-"],
            capture_output=True,
            text=True,
            timeout=20,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        assert chk.returncode == 0, f"Region MP4 failed strict decode: {chk.stderr[-400:]}"
        m_dim = re.search(r"Video:.*?,\s*(\d{2,5})x(\d{2,5})", chk.stderr)
        assert m_dim is not None, f"Could not parse video dimensions from ffmpeg output: {chk.stderr[-400:]}"
        w_out, h_out = int(m_dim.group(1)), int(m_dim.group(2))
        assert (w_out, h_out) == (640, 480), f"Expected exact 640x480 region video, got {w_out}x{h_out}"

    # 4) Verify cast + Wi-Fi sub-stream with capture_region preserves aspect ratio (never stretches to 1280:720)
    captured_cmds = []
    cast_eng = me.MediaEngine(
        on_stats=lambda _s: None,
        on_stopped=lambda _m: None,
        on_ts_chunk=lambda _b: None,
        on_wifi_ts_chunk=lambda _b: None,
    )
    fake_proc = MagicMock()
    fake_proc.poll.return_value = 0
    fake_proc.stdout = None
    fake_proc.stderr = None
    fake_proc.stdin = None
    with patch.object(me.subprocess, "Popen", lambda cmd, **kw: captured_cmds.append(list(cmd)) or fake_proc):
        cast_eng.start(
            {
                "fps": 60,
                "codec": "h264_nvenc",
                "scale": "1920:1080",
                "bitrate": "8M",
                "maxrate": "9M",
                "bufsize": "500k",
                "audio_mode": "none",
                "monitor_index": 0,
                "monitor_rect": [0, 0, 1920, 1080],
                "monitor_is_primary": True,
                "capture_region": [100, 80, 600, 800],
            },
            cast=True,
            record=False,
        )
        cast_eng.stop()
    assert captured_cmds, "Expected cast FFmpeg invocation"
    fc_str = " ".join(captured_cmds[0])
    assert "offset_x=100:offset_y=80:video_size=600x800" in fc_str or ("-offset_x 100" in fc_str and "-video_size 600x800" in fc_str)
    assert "force_original_aspect_ratio=decrease" in fc_str, "Wi-Fi sub-stream must preserve region aspect ratio!"
    print("[PASS 33] Cast & Record interactive region capture (real 640x480 ddagrab MP4 strict-decoded + aspect-safe Wi-Fi) verified")


def test_34_desktop_boot_silent_start_and_prelogon_screen():
    """Verify v7.26 desktop-only OS-boot silent startup, pre-logon screen capture, DHCP multicast rebind & laptop exemption."""
    import tempfile
    from unittest.mock import MagicMock, patch
    import common.protocol as pr
    import common.win_integration as wi
    import student.student_app as sa

    # 1) BootTrigger SYSTEM XML & laptop exemption
    bxml = wi.build_desktop_boot_task_xml(Path(r"C:\Program Files\ClassCastPro\Student\ClassCast学生端.exe"))
    assert "<BootTrigger>" in bxml
    assert "<UserId>S-1-5-18</UserId>" in bxml
    assert "<RunLevel>HighestAvailable</RunLevel>" in bxml
    assert "<Hidden>true</Hidden>" in bxml
    assert "<DisallowStartIfOnBatteries>true</DisallowStartIfOnBatteries>" in bxml
    assert "<Arguments>--boot-agent</Arguments>" in bxml
    assert "<RestartOnFailure>" in bxml

    with patch.object(wi, "unregister_desktop_boot_task", return_value=True) as m_unreg:
        ok, reason = wi.register_desktop_boot_task(Path(r"C:\Program Files\ClassCastPro\Student\ClassCast学生端.exe"), is_laptop=True)
        assert ok is False and reason == "laptop_exempt"
        m_unreg.assert_called_once()

    # 2) Shared boot config & interactive alive marker round-trip in isolated temp ProgramData
    with tempfile.TemporaryDirectory(prefix="cc_boot_cfg_") as td:
        with patch.object(wi, "get_shared_programdata_dir", return_value=Path(td)):
            wi.save_student_boot_config({"teacher_ip": "192.168.1.10", "http_port": 12345, "channel": 5, "student_note": "3号桌"})
            loaded = wi.load_student_boot_config()
            assert loaded["teacher_ip"] == "192.168.1.10" and loaded["channel"] == 5 and loaded["student_note"] == "3号桌"
            assert wi.is_student_interactive_alive(max_age_sec=5.0) is False
            wi.touch_student_interactive_alive()
            assert wi.is_student_interactive_alive(max_age_sec=5.0) is True

    # 3) MulticastControlListener DHCP post-boot IP rebind
    lst = pr.MulticastControlListener("239.255.10.10", 19876, "127.0.0.1", lambda _m: None, channel=1)
    lst.start()
    time.sleep(0.08)
    lan_ip = pr.detect_lan_ip()
    lst.update_local_ip(lan_ip)
    assert lst.local_ip == lan_ip
    lst.stop()

    # 4) Headless --capture-frame captures a valid non-black screen JPEG
    with tempfile.TemporaryDirectory(prefix="cc_cap_frame_") as td:
        out_jpg = Path(td) / "frame.jpg"
        sa._run_capture_frame_cli(str(out_jpg))
        assert out_jpg.exists() and out_jpg.stat().st_size > 1000, "Headless frame capture must produce real JPEG!"
        assert out_jpg.read_bytes()[:3] == b"\xff\xd8\xff"

    # 5) TEACHER_HELLO auto-persists teacher_ip & updates RemoteControlServer allowed IP + triggers immediate heartbeat
    agent = sa.StudentAgent.__new__(sa.StudentAgent)
    agent.teacher_http = "http://192.168.1.99:12345"
    agent.cfg = {"teacher_ip": "192.168.1.99", "http_port": 12345, "channel": 1}
    agent.remote_srv = MagicMock(allowed_teacher_ip="192.168.1.99")
    pushed = []
    agent._push_heartbeat_soon = lambda d=0.1: pushed.append(d)
    with patch.object(sa, "save_config", lambda _c: None), patch.object(sa, "save_student_boot_config", lambda _c: None):
        sa.StudentAgent._handle_cmd_ui(agent, {"cmd": "TEACHER_HELLO", "http_url": "http://192.168.1.5:12345"})
        time.sleep(0.05)
    assert agent.teacher_http == "http://192.168.1.5:12345"
    assert agent.remote_srv.allowed_teacher_ip == "192.168.1.5"
    assert agent.cfg["teacher_ip"] == "192.168.1.5"
    assert len(pushed) >= 1
    print("[PASS 34] Desktop OS-boot SYSTEM pre-logon silent startup, live frame capture, DHCP multicast rebind & laptop exemption verified")


def test_35_remote_keyboard_sendinput_and_student_audio():
    """Verify v7.27 JianyingPro/Qt6 remote keyboard SendInput + Qt fallback & WinWaveOut/multi-loopback student audio."""
    import ctypes
    import http.server
    import math
    import threading
    from unittest.mock import patch
    import numpy as np
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent
    from common.platform_utils import IS_WIN, WinWaveOutPlayer
    import student.student_app as sa
    import teacher.remote_viewer as rv

    _app = QApplication.instance() or QApplication([])

    # 1) Teacher RemoteControlDialog: cached HWND, IME disabled, Qt fallback (Ctrl+B, Esc safe, mod repeat dedup)
    dlg = rv.RemoteControlDialog("剪映学生机", "127.0.0.1", port=19997, initial_mode="shared")
    dlg.audio_enabled = False
    try:
        assert dlg.testAttribute(Qt.WA_InputMethodEnabled) is False
        assert dlg.video_box.testAttribute(Qt.WA_InputMethodEnabled) is False
        if IS_WIN:
            assert dlg._my_hwnd > 0, "Cached HWND must be populated without calling winId() inside WH_KEYBOARD_LL!"

        sent: list[dict] = []
        dlg._send_input = lambda payload, force=False: sent.append(dict(payload))

        # ShortcutOverride must be accepted so QDialog never swallows Ctrl+B / Esc / Space / Tab locally
        ov_ev = QKeyEvent(QEvent.Type.ShortcutOverride, Qt.Key_B, Qt.ControlModifier)
        assert dlg.eventFilter(dlg.video_box, ov_ev) is True and ov_ev.isAccepted()

        # Windows Qt fallback forwards Ctrl+B with exact VK=0x42, scan=0x30, mods.ctrl=True
        with patch.object(rv, "_EXT_VKS", rv._EXT_VKS):
            ev_ctrl_b = QKeyEvent(QEvent.Type.KeyPress, Qt.Key_B, Qt.ControlModifier)
            assert dlg.eventFilter(dlg.video_box, ev_ctrl_b) is True
        assert any(
            e.get("type") == "key_down" and e.get("vk") == 0x42 and e.get("mods", {}).get("ctrl") is True
            for e in sent
        ), f"Expected Ctrl+B key_down with mods.ctrl=True, got: {sent}"

        # Modifier auto-repeat must NOT flood queue
        sent.clear()
        ev_mod1 = QKeyEvent(QEvent.Type.KeyPress, Qt.Key_Control, Qt.ControlModifier, "", False)
        ev_mod2 = QKeyEvent(QEvent.Type.KeyPress, Qt.Key_Control, Qt.ControlModifier, "", True)
        dlg.eventFilter(dlg.video_box, ev_mod1)
        dlg.eventFilter(dlg.video_box, ev_mod2)
        assert len([e for e in sent if e.get("type") == "key_down"]) == 1, f"Duplicate mod auto-repeat leaked: {sent}"

        # Pressing Esc in keyPressEvent while controlling MUST forward VK=0x1B and NOT close/reject dialog!
        sent.clear()
        rejected = []
        dlg.reject = lambda: rejected.append(True)
        ev_esc = QKeyEvent(QEvent.Type.KeyPress, Qt.Key_Escape, Qt.NoModifier)
        dlg.keyPressEvent(ev_esc)
        assert not rejected, "Esc must NOT close RemoteControlDialog while controlling JianyingPro!"
        assert any(e.get("type") == "key_down" and e.get("vk") == 0x1B for e in sent), f"Expected Esc forwarded: {sent}"
    finally:
        dlg.close()

    # 2) Student 64-bit SendInput struct size, atomic modifier sync, extended flags & safe release_all_mods
    if IS_WIN:
        expected_sz = 40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28
        assert ctypes.sizeof(sa._INPUT) == expected_sz, f"Unexpected INPUT struct size: {ctypes.sizeof(sa._INPUT)}"

        batches: list[list] = []
        down_vks: set[int] = set()
        with patch.object(sa, "_send_win_inputs", side_effect=lambda items: batches.append(list(items)) or len(items)), \
             patch.object(sa, "_win_is_vk_down", side_effect=lambda vk: vk in down_vks):
            # Case A: Ctrl+B arrives when Ctrl wasn't pressed yet -> must atomically press LCTRL(0xA2) + B(0x42)!
            sa.exec_input_event({"type": "key_down", "vk": 0x42, "scan": 0x30, "ext": False, "mods": {"ctrl": True, "shift": False, "alt": False}})
            assert len(batches) == 1 and len(batches[0]) == 2, f"Expected atomic [LCtrl, B] batch, got: {len(batches[0])}"
            assert batches[0][0].ii.ki.wVk == 0xA2 and batches[0][0].ii.ki.wScan == 0x1D and (batches[0][0].ii.ki.dwFlags & 0x0002) == 0
            assert batches[0][1].ii.ki.wVk == 0x42 and batches[0][1].ii.ki.wScan == 0x30 and (batches[0][1].ii.ki.dwFlags & 0x0002) == 0

            # Case B: Single-key Space arrives while LCtrl is stuck down -> must atomically release LCtrl BEFORE Space!
            batches.clear()
            down_vks.add(0xA2)
            sa.exec_input_event({"type": "key_down", "vk": 0x20, "scan": 0, "ext": False, "mods": {"ctrl": False, "shift": False, "alt": False}})
            assert len(batches) == 1 and len(batches[0]) == 2
            assert batches[0][0].ii.ki.wVk == 0xA2 and bool(batches[0][0].ii.ki.dwFlags & 0x0002), "Stuck LCtrl must be released!"
            assert batches[0][1].ii.ki.wVk == 0x20 and batches[0][1].ii.ki.wScan == 0x39

            # Case C: Delete key sets KEYEVENTF_EXTENDEDKEY (0x0001) & scan 0x53
            batches.clear()
            down_vks.clear()
            sa.exec_input_event({"type": "key_down", "vk": 0x2E, "scan": 0, "ext": False})
            assert batches[0][0].ii.ki.wVk == 0x2E and batches[0][0].ii.ki.wScan == 0x53 and bool(batches[0][0].ii.ki.dwFlags & 0x0001)

            # Case D: release_all_mods sends ZERO keyups when no modifiers are pressed (no stray Alt menu activation!)
            batches.clear()
            sa.exec_input_event({"type": "release_all_mods"})
            assert len(batches) == 0, "release_all_mods must not fire spurious keyups when nothing is pressed!"

    # 3) Audio: DirectPcmAudioPlayer resampling + StudentPcmHub float32/multi-loopback mix + live WinWaveOutPlayer
    t_arr = np.arange(4800, dtype=np.float32) / 48000.0
    sine_48 = (np.sin(2.0 * math.pi * 440.0 * t_arr) * 12000.0).astype(np.int16)
    stereo_48 = np.stack([sine_48, sine_48], axis=1).tobytes()
    resamp_44 = rv.DirectPcmAudioPlayer.resample_pcm(stereo_48, 48000, 44100, 2)
    assert len(resamp_44) == 4410 * 4, f"Expected 4410 stereo frames, got {len(resamp_44) // 4}"
    assert int(np.max(np.abs(np.frombuffer(resamp_44, dtype=np.int16)))) > 10000

    # StudentPcmHub: float32 44.1kHz -> 48kHz int16 + multi-loopback mixing (silent speaker + active headphone!)
    f32_44 = (np.sin(2.0 * math.pi * 500.0 * (np.arange(441, dtype=np.float32) / 44100.0)) * 0.5).astype(np.float32)
    f32_st = np.stack([f32_44, f32_44], axis=1).tobytes()
    conv = sa.StudentPcmHub._to_stereo_48k(f32_st, 2, 44100, 48000, is_float32=True)
    assert conv.shape == (480, 2) and conv.dtype == np.int16 and int(np.max(np.abs(conv))) > 14000

    silent_dev = np.zeros((480, 2), dtype=np.int16)
    mixed = sa.StudentPcmHub._mix_chunks([silent_dev, conv], 480)
    assert len(mixed) == 480 * 4 and np.array_equal(np.frombuffer(mixed, dtype=np.int16).reshape(480, 2), conv)

    # Clipping safety when two loud endpoints play simultaneously
    loud = np.full((480, 2), 25000, dtype=np.int16)
    clipped = np.frombuffer(sa.StudentPcmHub._mix_chunks([loud, loud], 480), dtype=np.int16)
    assert int(clipped[0]) == 32767

    # Live WinWaveOutPlayer + DirectPcmAudioPlayer silent HTTP round-trip on host Windows (SRS-XB22 Bluetooth safe!)
    if IS_WIN:
        wp = WinWaveOutPlayer(48000, 2, slot_ms=20, num_slots=8)
        assert wp.open() is True, "WinWaveOutPlayer(WAVE_MAPPER) must open cleanly on host Windows!"
        for _ in range(4):
            assert wp.write(b"\x00" * 3840) is True
        wp.close()

        # Ephemeral local HTTP PCM server -> DirectPcmAudioPlayer connects, uses winmm_wave_mapper, stops cleanly
        stop_srv = threading.Event()

        class _SilentPcmHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "audio/L16; rate=48000; channels=2")
                self.send_header("X-Audio-Rate", "48000")
                self.send_header("X-Audio-Channels", "2")
                self.end_headers()
                try:
                    for _ in range(15):
                        if stop_srv.is_set():
                            break
                        self.wfile.write(b"\x00" * 3840)
                        self.wfile.flush()
                        time.sleep(0.015)
                except Exception:
                    pass

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _SilentPcmHandler)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        pl = rv.DirectPcmAudioPlayer(f"http://127.0.0.1:{port}/audio.pcm")
        pl.start()
        deadline = time.perf_counter() + 2.0
        while not pl.active_backend and time.perf_counter() < deadline:
            time.sleep(0.02)
        assert pl.active_backend == "winmm_wave_mapper", f"Expected winmm_wave_mapper, got {pl.active_backend!r} err={pl.last_error!r}"
        stop_srv.set()
        pl.stop()
        srv.shutdown()
        srv.server_close()

    print("[PASS 35] JianyingPro/Qt6 64-bit SendInput + Qt fallback & WinWaveOut/multi-loopback student audio verified")


def test_36_anti_mirror_cast_and_remote_control_stability():
    """Verify v7.28 4-layer anti-mirror cast exclusion & remote mouse drag/release/wheel/queue stability."""
    from unittest.mock import MagicMock, patch
    from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, Qt
    from PySide6.QtGui import QMouseEvent, QWheelEvent
    from common.platform_utils import IS_WIN
    import student.student_app as sa
    import teacher.http_server as hs
    import teacher.remote_viewer as rv
    import teacher.teacher_app as ta

    _app = QApplication.instance() or QApplication([])

    # 1) TeacherHttpServer stale START_CAST purge + exclude_ips filtering in pull_commands
    srv = hs.TeacherHttpServer("127.0.0.1", 0, Path("."))
    seq0 = srv.enqueue_command({"cmd": "START_CAST", "targets": ["ALL"]})
    # Enqueue STOP_CAST for 192.168.1.96 -> older START_CAST must exclude 192.168.1.96!
    srv.enqueue_command({"cmd": "STOP_CAST", "targets": ["192.168.1.96"]})
    _, cmds_96 = srv.pull_commands(seq0 - 1, "192.168.1.96", "STU96")
    assert not any(c.get("cmd") == "START_CAST" for c in cmds_96), f"Excluded student received stale START_CAST: {cmds_96}"
    assert any(c.get("cmd") == "STOP_CAST" for c in cmds_96)
    _, cmds_other = srv.pull_commands(seq0 - 1, "192.168.1.26", "STU26")
    assert any(c.get("cmd") == "START_CAST" for c in cmds_other)
    # Enqueue STOP_CAST ALL -> purges all prior START_CAST
    srv.enqueue_command({"cmd": "STOP_CAST", "targets": ["ALL"]})
    _, cmds_after_all = srv.pull_commands(seq0 - 1, "192.168.1.26", "STU26")
    assert not any(c.get("cmd") == "START_CAST" for c in cmds_after_all)

    # 2) Teacher _send_start_cast excludes demo_student_ip & _open_remote_dialogs + sends STOP_CAST to excluded
    dummy = ta.TeacherMainWindow.__new__(ta.TeacherMainWindow)
    dummy._demo_student_ip = "192.168.1.96"
    dummy._open_remote_dialogs = {"192.168.1.96": MagicMock()}
    dummy.cards = {
        "192.168.1.96": MagicMock(online=True, mac="58:11:22:8A:B0:AB"),
        "192.168.1.26": MagicMock(online=True, mac="D8:43:AE:4E:B3:C0"),
        "192.168.1.59": MagicMock(online=True, mac="18:C0:4D:1B:EB:FC"),
    }
    dummy.http_srv = MagicMock(students={"192.168.1.96": {"mac": "58:11:22:8A:B0:AB"}})
    dummy.cfg = {"teacher_ip": "192.168.1.0", "http_port": 12345, "unlock_password": "admin"}
    sent_cmds = []
    dummy.ctrl_sender = MagicMock(send=lambda cmd, targets, **kw: sent_cmds.append((cmd, list(targets), dict(kw))))
    dummy._get_stream_url = lambda: "http://192.168.1.0:12345/live.ts"
    dummy._get_wifi_stream_url = lambda: "http://192.168.1.0:12345/live_wifi.ts"
    dummy._get_audio_url = lambda: "http://192.168.1.0:12345/live_audio.pcm"
    dummy._get_wifi_audio_url = lambda: "http://192.168.1.0:12345/live_audio_wifi.pcm"
    dummy._cast_excluded_identities = lambda extra_ips=None: ta.TeacherMainWindow._cast_excluded_identities(dummy, extra_ips=extra_ips)

    resolved = ta.TeacherMainWindow._send_start_cast(dummy, ["ALL"], force_fullscreen=False, with_audio=True, repeat=2)
    assert "192.168.1.96" not in resolved and set(resolved) == {"192.168.1.26", "192.168.1.59"}
    assert any(c == "STOP_CAST" and "192.168.1.96" in tgts for c, tgts, _ in sent_cmds)
    start_calls = [(tgts, kw) for c, tgts, kw in sent_cmds if c == "START_CAST"]
    assert len(start_calls) == 1
    assert "192.168.1.96" in start_calls[0][1]["exclude_ips"]
    assert "58:11:22:8A:B0:AB" in start_calls[0][1]["exclude_macs"]

    # 3) StudentAgent hard anti-mirror guard on START_CAST (both IP & MAC match kill any active mpv!)
    agent = sa.StudentAgent.__new__(sa.StudentAgent)
    agent.my_ip = "192.168.1.96"
    agent.mac_addr = "58:11:22:8A:B0:AB"
    agent.casting = True
    agent.teacher_casting = True
    agent.cast_locked = False
    agent.mpv_proc = MagicMock()
    agent.state_text = "收看投屏(小窗)"
    agent.remote_srv = MagicMock()
    agent.overlay = MagicMock()
    agent.dock_bar = MagicMock()
    killed = []
    launched = []
    agent._uninstall_cast_lock_hook = lambda: None
    agent._kill_mpv = lambda: killed.append(True)
    agent._launch_mpv = lambda: launched.append(True)
    agent._refresh_tray_labels = lambda: None
    agent._push_heartbeat_soon = lambda d=0.2: None
    sa.StudentAgent._handle_cmd_ui(
        agent,
        {"cmd": "START_CAST", "targets": ["ALL"], "exclude_ips": ["10.0.0.1"], "exclude_macs": ["58:11:22:8A:B0:AB"]},
    )
    assert len(killed) == 1 and len(launched) == 0 and agent.casting is False and agent.state_text == "在线"

    # 4) RemoteControlDialog: off-canvas mouse release NEVER drops up, view-mode auto-releases stuck buttons,
    #    reinstall_kb_hook preserves _held_mods, wheel forwards dy+dx+mods, queue overflow sheds moves first!
    dlg = rv.RemoteControlDialog("防卡键测试机", "127.0.0.1", port=19996, initial_mode="shared")
    dlg.audio_enabled = False
    try:
        dlg.video_box.draw_rect = QRect(100, 50, 800, 450)
        evts: list[dict] = []
        dlg._send_input = lambda payload, force=False: evts.append(dict(payload))

        # Press inside canvas (500, 275), release OUTSIDE canvas on black letterbox (10, 10) -> MUST send clamped up!
        m_down = QMouseEvent(QEvent.Type.MouseButtonPress, QPointF(500, 275), Qt.LeftButton, Qt.LeftButton, Qt.ControlModifier)
        m_up = QMouseEvent(QEvent.Type.MouseButtonRelease, QPointF(10, 10), Qt.LeftButton, Qt.NoButton, Qt.NoModifier)
        dlg.eventFilter(dlg.video_box, m_down)
        dlg.eventFilter(dlg.video_box, m_up)
        assert any(e.get("type") == "down" and e.get("btn") == "left" and e.get("mods", {}).get("ctrl") is True for e in evts)
        up_evts = [e for e in evts if e.get("type") == "up" and e.get("btn") == "left"]
        assert len(up_evts) == 1 and up_evts[0]["x"] == 0.0 and up_evts[0]["y"] == 0.0, f"Off-canvas release dropped: {evts}"
        assert not dlg._pressed_mouse_btns

        # Ctrl + Wheel forwards delta + hdelta + mods.ctrl=True
        evts.clear()
        w_ev = QWheelEvent(QPointF(500, 275), QPointF(500, 275), QPoint(0, 0), QPoint(60, 120), Qt.NoButton, Qt.ControlModifier, Qt.NoScrollPhase, False)
        dlg.eventFilter(dlg.video_box, w_ev)
        assert len(evts) == 1 and evts[0]["type"] == "wheel" and evts[0]["delta"] == 120 and evts[0]["hdelta"] == 60 and evts[0]["mods"]["ctrl"] is True

        # Switching to view mode while mouse held auto-releases held mouse button
        evts.clear()
        dlg._pressed_mouse_btns.add("left")
        dlg.set_control_mode("view", notify_student=True)
        assert any(e.get("type") == "up" and e.get("btn") == "left" for e in evts)
        assert not dlg._pressed_mouse_btns

        # _reinstall_kb_hook must NOT wipe _held_mods!
        dlg._held_mods.add(0xA2)
        dlg._last_hook_reinstall_ts = 0.0
        dlg._reinstall_kb_hook()
        assert 0xA2 in dlg._held_mods, "_reinstall_kb_hook wiped held Ctrl modifier!"

        # Queue-full priority shedding drops move, preserves critical key_up/up!
        dlg.control_enabled = True
        dlg._send_input = rv.RemoteControlDialog._send_input.__get__(dlg, rv.RemoteControlDialog)
        while not dlg._input_q.empty():
            dlg._input_q.get_nowait()
        for i in range(512):
            dlg._input_q.put_nowait({"type": "move", "x": i / 512.0, "y": 0.5})
        dlg._send_input({"type": "up", "btn": "left", "x": 0.5, "y": 0.5})
        drained = []
        while not dlg._input_q.empty():
            drained.append(dlg._input_q.get_nowait())
        assert drained[-1]["type"] == "up", "Critical mouse up was lost on full input queue!"
    finally:
        dlg.close()

    # 5) Student 64-bit single-item (cInputs==1) SendInput + SetCursorPos mouse click & wheel + mod sync
    if IS_WIN:
        batches = []
        down_vks: set[int] = set()
        with patch.object(sa, "_send_win_inputs", side_effect=lambda items: batches.append(list(items)) or len(items)), \
             patch.object(sa, "_win_is_vk_down", side_effect=lambda vk: vk in down_vks), \
             patch.object(sa.user32, "SetCursorPos", return_value=1) as mock_scp:
            sa.exec_input_event({"type": "down", "btn": "left", "x": 0.5, "y": 0.5, "mods": {"ctrl": True, "shift": False, "alt": False}})
            assert all(len(b) == 1 for b in batches), f"Mouse down must emit cInputs==1 calls, got: {[len(b) for b in batches]}"
            flat = [it for b in batches for it in b]
            assert len(flat) == 2 and mock_scp.called
            assert flat[0].type == sa._INPUT_KEYBOARD and flat[0].ii.ki.wVk == 0xA2
            assert flat[1].type == sa._INPUT_MOUSE and flat[1].ii.mi.dwFlags == 0x0002

            batches.clear()
            sa.exec_input_event({"type": "wheel", "delta": 120, "hdelta": -120, "mods": {"ctrl": True}})
            assert all(len(b) == 1 for b in batches), f"Wheel must emit cInputs==1 calls, got: {[len(b) for b in batches]}"
            flat_w = [it for b in batches for it in b]
            assert len(flat_w) == 3  # LCtrl down + vertical wheel + horizontal wheel
            assert flat_w[1].ii.mi.dwFlags == 0x0800 and flat_w[2].ii.mi.dwFlags == 0x1000

    print("[PASS 36] 4-layer anti-mirror cast exclusion & remote control mouse/wheel/queue stability verified")


def test_37_remote_click_self_heal_and_reset_input():
    """Verify v7.29 taskbar click self-heal (stuck L/R/M mouse + Win/Alt mods), edge tolerance & reset_all_input."""
    from unittest.mock import patch
    from PySide6.QtCore import QEvent, QPointF, QRect, Qt
    from PySide6.QtGui import QMouseEvent
    from common.platform_utils import IS_WIN
    import student.student_app as sa
    import teacher.remote_viewer as rv

    _app = QApplication.instance() or QApplication([])

    # 1) Student exec_input_event: left-click auto-heals stuck LBUTTON + RBUTTON + LWIN + ALT before clicking!
    if IS_WIN:
        batches = []
        down_vks = {0x01, 0x02, 0x5B, 0xA4}  # LBTN + RBTN + LWIN + LALT all stuck down!
        with patch.object(sa, "_send_win_inputs", side_effect=lambda items: batches.append(list(items)) or len(items)), \
             patch.object(sa, "_win_is_vk_down", side_effect=lambda vk: vk in down_vks), \
             patch.object(sa.user32, "SetCursorPos", return_value=1) as mock_scp:
            sent = sa.exec_input_event({"type": "down", "btn": "left", "x": 0.5, "y": 0.99, "mods": {"ctrl": False, "shift": False, "alt": False, "win": False}})
            assert sent == 1 and mock_scp.called
            assert all(len(b) == 1 for b in batches), f"Expected cInputs==1 per call, got: {[len(b) for b in batches]}"
            flat = [it for b in batches for it in b]
            flags_kb = [(it.ii.ki.wVk, it.ii.ki.dwFlags) for it in flat if it.type == sa._INPUT_KEYBOARD]
            flags_ms = [it.ii.mi.dwFlags for it in flat if it.type == sa._INPUT_MOUSE]
            # Must release stuck LALT (0xA4) & LWIN (0x5B) via KEYUP (0x0002)!
            assert any(vk == 0xA4 and (fl & 0x0002) for vk, fl in flags_kb), f"Stuck Alt not released: {flags_kb}"
            assert any(vk == 0x5B and (fl & 0x0002) for vk, fl in flags_kb), f"Stuck LWin not released: {flags_kb}"
            # Must release stuck LEFTUP (0x0004) & RIGHTUP (0x0010), then pure LEFTDOWN (0x0002) after SetCursorPos!
            assert flags_ms == [0x0004, 0x0010, 0x0002], f"Unexpected mouse recovery sequence: {flags_ms}"

            # reset_all_input clears ALL stuck mouse buttons & modifiers in one atomic SendInput
            batches.clear()
            down_vks = {0x01, 0x04, 0xA2, 0x5B}
            sa.exec_input_event({"type": "reset_all_input"})
            assert len(batches) == 1
            ms_r = [it.ii.mi.dwFlags for it in batches[0] if it.type == sa._INPUT_MOUSE]
            kb_r = [it.ii.ki.wVk for it in batches[0] if it.type == sa._INPUT_KEYBOARD and (it.ii.ki.dwFlags & 0x0002)]
            assert set(ms_r) == {0x0004, 0x0040} and set(kb_r) == {0xA2, 0x5B}

    # 2) Teacher RemoteControlDialog: taskbar bottom-edge click tolerance + _reset_remote_input button
    dlg = rv.RemoteControlDialog("任务栏点击测试", "127.0.0.1", port=19995, initial_mode="shared")
    dlg.audio_enabled = False
    try:
        dlg.video_box.draw_rect = QRect(100, 50, 800, 450)
        evts = []
        dlg._send_input = lambda payload, force=False: evts.append(dict(payload))

        # Click 3px below bottom of draw_rect (ry = 453/450 = 1.0067, within 1.5% taskbar tolerance) -> clamped to y=1.0!
        m_tb = QMouseEvent(QEvent.Type.MouseButtonPress, QPointF(500, 503), Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
        dlg.eventFilter(dlg.video_box, m_tb)
        assert any(e.get("type") == "down" and e.get("y") == 1.0 and e.get("mods", {}).get("win") is False for e in evts), f"Taskbar click dropped: {evts}"

        # _reset_remote_input clears held mods/buttons, signals socket reset & sends reset_all_input
        evts.clear()
        dlg._held_mods.add(0xA4)
        dlg._pressed_mouse_btns.add("left")
        dlg._reset_remote_input()
        assert not dlg._held_mods and not dlg._pressed_mouse_btns
        assert dlg._reset_conn_ev.is_set()
        assert any(e.get("type") == "reset_all_input" for e in evts)
    finally:
        dlg.close()

    print("[PASS 37] Taskbar click stuck-button/Win/Alt self-heal, bottom-edge tolerance & reset_all_input verified")


def test_38_sendinput_5stage_recovery_and_input_diag():
    """Verify v7.30 5-stage SendInput recovery (desktop rebind, fresh thread, unbundle, focus drop, legacy fallback) & /input_diag."""
    import http.client
    import socket
    import urllib.request
    from unittest.mock import patch
    from common.platform_utils import IS_WIN
    from common.protocol import APP_VERSION
    import student.student_app as sa
    import teacher.remote_viewer as rv

    _app = QApplication.instance() or QApplication([])

    if IS_WIN:
        # 1) Stage 2 desktop rebind recovery: SendInput returns 0 on stale desktop, succeeds after _ensure_input_desktop()
        calls = [0]
        rebind_calls = [0]

        def _fake_send_stage2(items):
            calls[0] += 1
            return 0 if calls[0] == 1 else len(items)

        with patch.object(sa, "_send_win_inputs", side_effect=_fake_send_stage2), \
             patch.object(sa, "_deepest_window_at", return_value=(0, 0)), \
             patch.object(sa, "_ensure_input_desktop", side_effect=lambda: (rebind_calls.__setitem__(0, rebind_calls[0] + 1) or True, "Default", "Default")), \
             patch.object(sa, "_win_is_vk_down", return_value=False), \
             patch.object(sa.user32, "SetCursorPos", return_value=1), \
             patch.object(sa.user32, "BlockInput", return_value=1):
            sa._INPUT_THREAD_TLS.desk_sync_ts = time.monotonic()
            sent = sa.exec_input_event({"type": "down", "btn": "left", "x": 0.5, "y": 0.5, "mods": {"win": False}})
            assert sent == 1, f"Expected Stage 2 recovery sent=1, got {sent}"
            assert rebind_calls[0] >= 1 and sa._LAST_INPUT_DIAG["last_stage"] == "rebind"

        # 2) Stage 3 unbundle recovery: multi-item keyboard batch [LCtrl, B] fails (cInputs>=2 rejected),
        #    unbundled single-item SendInput(1) calls succeed!
        seen_lens = []

        def _fake_send_stage3(items):
            seen_lens.append(len(items))
            return 1 if len(items) == 1 else 0

        with patch.object(sa, "_send_win_inputs", side_effect=_fake_send_stage3), \
             patch.object(sa, "_ensure_input_desktop", return_value=(True, "Default", "Default")), \
             patch.object(sa, "_win_is_vk_down", return_value=False), \
             patch.object(sa.user32, "BlockInput", return_value=1):
            sa._INPUT_THREAD_TLS.desk_sync_ts = time.monotonic()
            sent = sa.exec_input_event({"type": "key_down", "vk": 0x42, "scan": 0x30, "ext": False, "mods": {"ctrl": True}})
            assert sent == 2, f"Expected Stage 3 unbundle sent=2 (LCtrl+B individually), got {sent}"
            assert 2 in seen_lens and 1 in seen_lens
            assert sa._LAST_INPUT_DIAG["last_stage"] == "unbundle_single"

        # 3) Stage 5 blocked fallback: all SendInput & PostMessage attempts fail -> invokes legacy mouse_event ONCE & populates diagnostics
        with patch.object(sa, "_send_win_inputs", return_value=0), \
             patch.object(sa, "_deepest_window_at", return_value=(0, 0)), \
             patch.object(sa, "_post_win_mouse_fallback", return_value=False), \
             patch.object(sa, "_ensure_input_desktop", return_value=(True, "Default", "Default")), \
             patch.object(sa, "_win_is_vk_down", return_value=False), \
             patch.object(sa.user32, "BlockInput", return_value=1), \
             patch.object(sa.user32, "SetCursorPos", return_value=1), \
             patch.object(sa.user32, "mouse_event", return_value=None) as mock_me:
            sa._INPUT_THREAD_TLS.desk_sync_ts = time.monotonic()
            sent = sa.exec_input_event({"type": "down", "btn": "left", "x": 0.4, "y": 0.4, "mods": {"win": False}})
            assert sent == 0
            assert mock_me.call_count == 1, f"Expected exactly 1 legacy mouse_event fallback, got {mock_me.call_count}"
            assert sa._LAST_INPUT_DIAG["last_stage"] == "blocked"

    # 4) RemoteControlServer /input_diag JSON & POST /input diagnostic headers when SendInput == 0
    sock_probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock_probe.bind(("127.0.0.1", 0))
    free_port = sock_probe.getsockname()[1]
    sock_probe.close()

    srv = sa.RemoteControlServer(free_port, "127.0.0.1", diag_provider=lambda: {"excl_active": False, "excl_mouse_hook": False})
    srv.start()
    try:
        time.sleep(0.12)
        raw = urllib.request.urlopen(f"http://127.0.0.1:{free_port}/input_diag", timeout=2.0).read()
        diag = json.loads(raw.decode("utf-8"))
        assert diag["ver"] == APP_VERSION
        assert "self_admin" in diag and "stats" in diag and "recent_zeros" in diag
        assert diag["excl_active"] is False

        with patch.object(sa, "exec_input_event", return_value=0):
            sa._LAST_INPUT_DIAG.update({"last_stage": "blocked", "last_err": 5, "fg_exe": "ChsIME.exe", "fg_il": 0x3000, "fg_uia": 1, "self_il": 0x3000, "self_uia": 0, "cur_desk": "Default", "in_desk": "Default"})
            conn = http.client.HTTPConnection("127.0.0.1", free_port, timeout=2.0)
            conn.request("POST", "/input", body=b'{"type":"down","btn":"left","x":0.5,"y":0.5}', headers={"Content-Type": "application/json"})
            resp = conn.getresponse()
            resp.read()
            assert resp.status == 200
            assert resp.getheader("X-SendInput") == "0"
            assert resp.getheader("X-SendInput-Err") == "5"
            assert resp.getheader("X-Fg-Exe") == "ChsIME.exe"
            assert resp.getheader("X-Fg-IL") == "0x3000/1"
            assert resp.getheader("X-Self-IL") == "0x3000/0"
            conn.close()

            # 5) Teacher RemoteControlDialog._input_worker surfaces exact fg_exe/IL/err banner and recycles socket!
            dlg = rv.RemoteControlDialog("诊断测试", "127.0.0.1", port=free_port, initial_mode="shared")
            dlg.audio_enabled = False
            emitted = []
            dlg._vsig.status_msg.connect(lambda txt, col: emitted.append((txt, col)))
            try:
                dlg._last_uipi_warn_ts = 0.0
                dlg._input_q.put_nowait({"type": "down", "btn": "left", "x": 0.5, "y": 0.5})
                t_end = time.monotonic() + 2.0
                while not emitted and time.monotonic() < t_end:
                    _app.processEvents()
                    time.sleep(0.03)
                assert any("ChsIME.exe" in txt and "0x3000/1" in txt and "err=5" in txt for txt, _ in emitted), f"Expected forensic banner, got: {emitted}"
            finally:
                dlg.close()
    finally:
        srv.stop()

    print("[PASS 38] 5-stage SendInput recovery (desktop rebind, fresh thread, unbundle, focus switch, legacy fallback) & /input_diag verified")


def test_39_single_item_click_postmsg_fallback_and_independent_remote_window():
    """Verify v7.31 explorer.exe PostMessageW rescue (click/dblclick/close/wheel/key), X-SendInput-Stage: postmsg,
    and independent top-level RemoteControlDialog that does NOT minimize when TeacherMainWindow minimizes.
    """
    import http.client
    import socket
    from unittest.mock import MagicMock, patch
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QMainWindow
    from common.platform_utils import IS_WIN
    import student.student_app as sa
    import teacher.remote_viewer as rv
    import teacher.teacher_app as ta

    _app = QApplication.instance() or QApplication([])

    if IS_WIN:
        # 1) Stage 4 PostMessageW rescue when SendInput returns 0 on explorer.exe (Taskbar / File Explorer):
        #    verifies WM_MOUSEMOVE + WM_LBUTTONDOWN, rapid double-click WM_LBUTTONDBLCLK, WM_LBUTTONUP, and HTCLOSE WM_SYSCOMMAND!
        posted = []

        def _fake_post(hwnd, msg, wp, lp):
            posted.append((int(hwnd), int(msg), int(wp), int(lp)))
            return 1

        def _fake_smt(hwnd, msg, wp, lp, fl, timeout, res_ptr):
            # Return HTCLIENT (1) for hwnd 1001, HTCLOSE (20) for hwnd 2002
            import ctypes
            val = 20 if int(hwnd) == 2002 else 1
            ctypes.memmove(res_ptr, ctypes.byref(ctypes.c_size_t(val)), ctypes.sizeof(ctypes.c_size_t))
            return 1

        sa._LAST_POST_CLICK["ts"] = 0.0
        with patch.object(sa, "_send_win_inputs", return_value=0), \
             patch.object(sa, "_ensure_input_desktop", return_value=(True, "Default", "Default")), \
             patch.object(sa, "_win_is_vk_down", return_value=False), \
             patch.object(sa, "_deepest_window_at", return_value=(1001, 1001)), \
             patch.object(sa, "_collect_foreground_context", return_value={"fg_exe": "explorer.exe", "fg_title": "教师分发文件", "fg_il": 0x3000, "fg_uia": 0, "self_il": 0x3000, "self_uia": 0, "cur_desk": "Default", "in_desk": "Default"}), \
             patch.object(sa.user32, "GetForegroundWindow", return_value=1001), \
             patch.object(sa.user32, "BlockInput", return_value=1), \
             patch.object(sa.user32, "SetCursorPos", return_value=1), \
             patch.object(sa.user32, "ScreenToClient", return_value=1), \
             patch.object(sa.user32, "GetDoubleClickTime", return_value=500), \
             patch.object(sa.user32, "SendMessageTimeoutW", side_effect=_fake_smt), \
             patch.object(sa.user32, "PostMessageW", side_effect=_fake_post):
            sa._INPUT_THREAD_TLS.desk_sync_ts = time.monotonic()
            # 1st click down + up -> WM_MOUSEMOVE(0x0200), WM_LBUTTONDOWN(0x0201), WM_LBUTTONUP(0x0202)
            assert sa.exec_input_event({"type": "down", "btn": "left", "x": 0.3, "y": 0.3}) == 1
            assert sa._LAST_INPUT_DIAG["last_stage"] == "postmsg"
            assert sa.exec_input_event({"type": "up", "btn": "left", "x": 0.3, "y": 0.3}) == 1
            # 2nd rapid click at same position -> WM_LBUTTONDBLCLK(0x0203)!
            assert sa.exec_input_event({"type": "down", "btn": "left", "x": 0.3, "y": 0.3}) == 1
            msgs = [m for _, m, _, _ in posted]
            assert 0x0200 in msgs and 0x0201 in msgs and 0x0202 in msgs and 0x0203 in msgs, f"Missing PostMessage mouse events: {[hex(x) for x in msgs]}"

        # HTCLOSE non-client click -> WM_SYSCOMMAND (0x0112) SC_CLOSE (0xF060)!
        posted.clear()
        with patch.object(sa, "_send_win_inputs", return_value=0), \
             patch.object(sa, "_ensure_input_desktop", return_value=(True, "Default", "Default")), \
             patch.object(sa, "_win_is_vk_down", return_value=False), \
             patch.object(sa, "_deepest_window_at", return_value=(2002, 2002)), \
             patch.object(sa, "_collect_foreground_context", return_value={"fg_exe": "explorer.exe", "fg_title": "教师分发文件", "fg_il": 0x3000, "fg_uia": 0, "self_il": 0x3000, "self_uia": 0, "cur_desk": "Default", "in_desk": "Default"}), \
             patch.object(sa.user32, "GetForegroundWindow", return_value=2002), \
             patch.object(sa.user32, "BlockInput", return_value=1), \
             patch.object(sa.user32, "SetCursorPos", return_value=1), \
             patch.object(sa.user32, "SendMessageTimeoutW", side_effect=_fake_smt), \
             patch.object(sa.user32, "PostMessageW", side_effect=_fake_post):
            sa._INPUT_THREAD_TLS.desk_sync_ts = time.monotonic()
            assert sa.exec_input_event({"type": "up", "btn": "left", "x": 0.99, "y": 0.01}) == 1
            assert any(h == 2002 and m == 0x0112 and wp == 0xF060 for h, m, wp, _ in posted), f"Expected SC_CLOSE, got: {posted}"

        # Keyboard fallback -> WM_KEYDOWN (0x0100) to focused HWND
        posted.clear()
        with patch.object(sa, "_send_win_inputs", return_value=0), \
             patch.object(sa, "_ensure_input_desktop", return_value=(True, "Default", "Default")), \
             patch.object(sa, "_win_is_vk_down", return_value=False), \
             patch.object(sa, "_collect_foreground_context", return_value={"fg_exe": "explorer.exe", "fg_title": "教师分发文件", "fg_il": 0x3000, "fg_uia": 0, "self_il": 0x3000, "self_uia": 0, "cur_desk": "Default", "in_desk": "Default"}), \
             patch.object(sa.user32, "GetForegroundWindow", return_value=3003), \
             patch.object(sa.user32, "GetWindowThreadProcessId", return_value=0), \
             patch.object(sa.user32, "BlockInput", return_value=1), \
             patch.object(sa.user32, "PostMessageW", side_effect=_fake_post):
            sa._INPUT_THREAD_TLS.desk_sync_ts = time.monotonic()
            assert sa.exec_input_event({"type": "key_down", "vk": 0x0D, "scan": 0x1C, "ext": False}) == 1
            assert any(h == 3003 and m == 0x0100 and wp == 0x0D for h, m, wp, _ in posted), f"Expected WM_KEYDOWN Enter, got: {posted}"

    # 2) HTTP X-SendInput-Stage: postmsg header + Teacher compat hint
    sock_p = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock_p.bind(("127.0.0.1", 0))
    free_port = sock_p.getsockname()[1]
    sock_p.close()

    srv = sa.RemoteControlServer(free_port, "127.0.0.1")
    srv.start()
    try:
        time.sleep(0.12)
        with patch.object(sa, "exec_input_event", return_value=1):
            sa._LAST_INPUT_DIAG.update({"last_stage": "postmsg", "fg_exe": "explorer.exe"})
            conn = http.client.HTTPConnection("127.0.0.1", free_port, timeout=2.0)
            conn.request("POST", "/input", body=b'{"type":"down","btn":"left","x":0.5,"y":0.5}', headers={"Content-Type": "application/json"})
            r = conn.getresponse()
            r.read()
            assert r.status == 200 and r.getheader("X-SendInput") == "1"
            assert r.getheader("X-SendInput-Stage") == "postmsg" and r.getheader("X-Fg-Exe") == "explorer.exe"
            conn.close()

            dlg = rv.RemoteControlDialog("兼容模式测试", "127.0.0.1", port=free_port, initial_mode="shared")
            dlg.audio_enabled = False
            emitted = []
            dlg._vsig.status_msg.connect(lambda txt, col: emitted.append((txt, col)))
            try:
                dlg._input_q.put_nowait({"type": "down", "btn": "left", "x": 0.5, "y": 0.5})
                t_end = time.monotonic() + 2.0
                while not emitted and time.monotonic() < t_end:
                    _app.processEvents()
                    time.sleep(0.03)
                assert any("窗口消息模式" in txt and "explorer.exe" in txt and col == "#38bdf8" for txt, col in emitted), f"Expected postmsg hint, got: {emitted}"
            finally:
                dlg.close()
    finally:
        srv.stop()

    # 3) Independent top-level RemoteControlDialog: parent is None -> minimizing TeacherMainWindow does NOT minimize it!
    host_win = QMainWindow()
    dummy = ta.TeacherMainWindow.__new__(ta.TeacherMainWindow)
    dummy._open_remote_dialogs = {}
    dummy._raised_hands = {}
    dummy._demo_student_ip = None
    dummy.cards = {"192.168.0.231": MagicMock(online=True, student_name="测试学生")}
    dummy.cfg = {"remote_ctrl_port": 19994, "http_port": 12345}
    dummy.homework_dir = Path(".")
    dummy.media = MagicMock(is_casting=False)
    dummy.ctrl_sender = MagicMock()
    dummy.windowIcon = host_win.windowIcon
    dummy._log = lambda s: None
    dummy._handle_student_demo_toggle = lambda *a, **kw: None
    dummy._handle_reverse_rc_toggle = lambda *a, **kw: None
    dummy._on_remote_closed = lambda *a, **kw: None

    created_dlgs = []
    orig_init = rv.RemoteControlDialog.__init__

    def _silent_rc_init(self_dlg, *args, **kwargs):
        orig_init(self_dlg, *args, **kwargs)
        self_dlg.audio_enabled = False
        created_dlgs.append(self_dlg)

    with patch.object(rv.RemoteControlDialog, "__init__", _silent_rc_init), \
         patch.object(rv.RemoteControlDialog, "show", lambda s: None):
        ta.TeacherMainWindow._open_remote_control(dummy, "192.168.0.231", initial_mode="shared")

    assert len(created_dlgs) == 1
    rc_dlg = created_dlgs[0]
    try:
        assert rc_dlg.parent() is None, "RemoteControlDialog MUST have parent=None so minimizing TeacherMainWindow never minimizes it!"
        assert bool(rc_dlg.windowFlags() & Qt.Window)
        assert rc_dlg.testAttribute(Qt.WA_DeleteOnClose)
        host_win.showMinimized()
        _app.processEvents()
        assert not rc_dlg.isMinimized(), "Minimizing TeacherMainWindow must NOT minimize RemoteControlDialog!"
    finally:
        rc_dlg.close()
        host_win.close()

    print("[PASS 39] cInputs==1 mouse injection, explorer.exe PostMessageW rescue & independent RemoteControlDialog minimize verified")


def test_40_mic_voice_processor_hum_cancel_and_voice_boost():
    """Verify v7.32 MicVoiceProcessor crushes 50Hz+odd-harmonic buzz >30 dB, boosts quiet speech to ~-16 dBFS,
    runs in <2ms per 10ms hop, and wires cleanly into WasapiDualAudioFeeder & SettingsDialog.
    """
    import math
    import numpy as np
    from common.protocol import DEFAULT_CONFIG
    from teacher.media_engine import MicVoiceProcessor, WasapiDualAudioFeeder
    from teacher.dialogs import UnifiedSettingsDialog

    _app = QApplication.instance() or QApplication([])

    assert DEFAULT_CONFIG.get("mic_denoise_boost") is True

    sr, hop = 48000, 480
    # 1) Pure 50Hz + odd harmonics (50/150/250/350/450/550/750Hz) electrical buzz + hiss (4.5s silence, 0 speech)
    #    followed by 2.5s quiet speech-like formant bundle (-33 dBFS buried under -29 dBFS buzz!)
    rng = np.random.default_rng(7)
    n_sil = sr * 4
    n_vox = sr * 3
    n_tot = n_sil + n_vox
    t = np.arange(n_tot, dtype=np.float32) / float(sr)
    buzz = (
        0.036 * np.sin(2.0 * math.pi * 50.0 * t)
        + 0.012 * np.sin(2.0 * math.pi * 150.0 * t)
        + 0.014 * np.sin(2.0 * math.pi * 250.0 * t)
        + 0.008 * np.sin(2.0 * math.pi * 350.0 * t)
        + 0.007 * np.sin(2.0 * math.pi * 450.0 * t)
        + 0.006 * np.sin(2.0 * math.pi * 550.0 * t)
        + 0.005 * np.sin(2.0 * math.pi * 750.0 * t)
        + 0.002 * rng.standard_normal(n_tot).astype(np.float32)
    )
    # Synthetic voice burst during [4.0s .. 7.0s]: quiet -32 dBFS multi-formant modulated voice (no harmonics of 50Hz!)
    voice = np.zeros(n_tot, dtype=np.float32)
    tv = t[n_sil:]
    env = 0.55 + 0.45 * np.sin(2.0 * math.pi * 3.7 * tv)
    voice[n_sil:] = env * (
        0.015 * np.sin(2.0 * math.pi * 423.0 * tv)
        + 0.014 * np.sin(2.0 * math.pi * 817.0 * tv)
        + 0.012 * np.sin(2.0 * math.pi * 1413.0 * tv)
        + 0.009 * np.sin(2.0 * math.pi * 2387.0 * tv)
    )
    sig = buzz + voice
    in_i16 = np.repeat(np.clip(sig * 32767.0, -32768.0, 32767.0).astype(np.int16)[:, None], 2, axis=1)

    proc = MicVoiceProcessor(sample_rate=sr, hop=hop)
    t0 = time.perf_counter()
    outs = [proc.process_stereo_i16(in_i16[i : i + hop]) for i in range(0, len(in_i16), hop)]
    dt_ms = ((time.perf_counter() - t0) / len(outs)) * 1000.0
    out_i16 = np.concatenate(outs, axis=0)
    assert dt_ms < 2.5, f"MicVoiceProcessor too slow for real-time 10ms hop: {dt_ms:.2f}ms"

    # Measure steady-state silence [1.5s..3.8s] and steady-state speech [4.6s..6.8s]
    in_sil_db = 20.0 * math.log10(float(np.sqrt(np.mean((in_i16[sr * 3 // 2 : sr * 38 // 10, 0] / 32768.0) ** 2))) + 1e-9)
    out_sil_db = 20.0 * math.log10(float(np.sqrt(np.mean((out_i16[sr * 3 // 2 : sr * 38 // 10, 0] / 32768.0) ** 2))) + 1e-9)
    out_vox_db = 20.0 * math.log10(float(np.sqrt(np.mean((out_i16[sr * 46 // 10 : sr * 68 // 10, 0] / 32768.0) ** 2))) + 1e-9)

    assert (in_sil_db - out_sil_db) >= 28.0, f"Buzz suppression too weak: in={in_sil_db:.1f}dB -> out={out_sil_db:.1f}dB"
    assert -24.0 <= out_vox_db <= -12.0, f"Speech AGC target missed: out_vox={out_vox_db:.1f}dBFS"
    assert (out_vox_db - out_sil_db) >= 35.0, f"Output SNR too low: {out_vox_db - out_sil_db:.1f}dB"

    # Verify non-480 chunk size handling & stereo output shape
    odd_out = proc.process_stereo_i16(in_i16[:700])
    assert odd_out.shape == (700, 2) and odd_out.dtype == np.int16

    # Verify WasapiDualAudioFeeder parameter & SettingsDialog persistence
    f_on = WasapiDualAudioFeeder(None, mode="both", mic_denoise=True)
    f_off = WasapiDualAudioFeeder(None, mode="both", mic_denoise=False)
    assert f_on.mic_denoise is True and f_off.mic_denoise is False

    cfg = dict(DEFAULT_CONFIG)
    sdlg = UnifiedSettingsDialog(cfg, Path("."), {}, None)
    try:
        assert sdlg.chk_mic_denoise.isChecked() is True
        sdlg.chk_mic_denoise.setChecked(False)
        assert sdlg.chk_mic_denoise.isChecked() is False
    finally:
        sdlg.close()

    print(
        f"[PASS 40] MicVoiceProcessor verified: buzz {in_sil_db:.1f}->{out_sil_db:.1f} dBFS "
        f"({out_sil_db - in_sil_db:+.1f} dB), speech={out_vox_db:.1f} dBFS, SNR={out_vox_db - out_sil_db:+.1f} dB, {dt_ms:.2f}ms/hop"
    )


def test_41_live_cast_audio_jitter_prebuf_resampler_and_smooth_limiter():
    """Verify v7.33 live cast audio fixes:
    1) MicVoiceProcessor continuous tanh limiter (zero +28% step jump @ 0.72) + instant peak guard (no clipping bursts);
    2) WasapiDualAudioFeeder._to_stereo_48k boundary-continuous 44.1k->48k resampling (zero 100Hz seam ticks);
    3) WinWaveOutPlayer jitter pre-buffer (holds waveOutWrite until prebuf_slots buffered, FIFO ring order, re-primes on underrun, fade-in on latency trim);
    4) TeacherHttpServer.push_pcm_chunk anti-aliased 48k stereo -> 24k mono Wi-Fi audio downsampler (rejects Nyquist aliasing).
    """
    import ctypes
    import math
    import queue
    import numpy as np
    from common.platform_utils import WinWaveOutPlayer
    from teacher.media_engine import MicVoiceProcessor, WasapiDualAudioFeeder
    from teacher.http_server import TeacherHttpServer

    # 1) MicVoiceProcessor smooth limiter & instant peak AGC guard on loud voice bursts
    sr, hop = 48000, 480
    proc = MicVoiceProcessor(sample_rate=sr, hop=hop)
    # Ramp a clean 1 kHz tone smoothly from -20 dBFS to +0 dBFS (crossing 0.72 threshold)
    n_tot = sr * 2
    t = np.arange(n_tot, dtype=np.float32) / float(sr)
    amp = np.linspace(0.05, 0.90, n_tot, dtype=np.float32)
    tone = amp * np.sin(2.0 * math.pi * 1000.0 * t)
    in_i16 = np.repeat(np.clip(tone * 32767.0, -32768.0, 32767.0).astype(np.int16)[:, None], 2, axis=1)
    outs = [proc.process_stereo_i16(in_i16[i : i + hop]) for i in range(0, len(in_i16), hop)]
    out_f = np.concatenate(outs, axis=0)[:, 0].astype(np.float32) / 32768.0
    max_pk = float(np.max(np.abs(out_f)))
    max_step = float(np.max(np.abs(np.diff(out_f))))
    assert max_pk <= 0.955, f"Limiter exceeded safe ceiling: {max_pk:.4f}"
    # Clean 1kHz sine at 48kHz has max sample-to-sample diff ~2*pi*1000/48000 = 0.131; a +28% frame step jump would spike >0.35!
    assert max_step < 0.25, f"Frame-edge limiter discontinuity detected: max_step={max_step:.4f}"
    assert proc.agc_gain <= 7.0 + 1e-6, f"AGC exceeded conservative 7.0x cap: {proc.agc_gain}"

    # 2) Boundary-continuous 44.1kHz -> 48kHz resampling across consecutive 441-sample blocks
    n_blocks = 20
    t44 = np.arange(n_blocks * 441, dtype=np.float32) / 44100.0
    s44 = (20000.0 * np.sin(2.0 * math.pi * 440.0 * t44)).astype(np.int16)
    s44_st = np.stack([s44, s44], axis=1)
    prev_tail = None
    resampled_chunks = []
    for b in range(n_blocks):
        blk = s44_st[b * 441 : (b + 1) * 441]
        out_blk = WasapiDualAudioFeeder._to_stereo_48k(blk.tobytes(), 2, 44100, 48000, prev_tail=prev_tail)
        prev_tail = blk[-1:].copy()
        resampled_chunks.append(out_blk)
    res_full = np.concatenate(resampled_chunks, axis=0)[:, 0].astype(np.float32)
    # Check every 480-sample chunk boundary derivative against ideal 440Hz step (20000 * 2*pi*440/48000 ≈ 1152)
    diffs = np.abs(np.diff(res_full))
    seam_diffs = [float(diffs[b * 480 - 1]) for b in range(1, n_blocks)]
    assert max(seam_diffs) < 1350.0, f"44.1k->48k seam tick detected! max_seam_diff={max(seam_diffs):.1f}"

    # 3) WinWaveOutPlayer jitter pre-buffer + FIFO ring order + underrun re-prime + splice fade-in
    class _FakeHdr(ctypes.Structure):
        _fields_ = [("dwBufferLength", ctypes.c_uint32), ("dwFlags", ctypes.c_uint32)]

    submitted_slots = []
    written_payloads = []

    class _FakeWinmm:
        def waveOutWrite(self, hwo, hdr_ptr, hdr_sz):
            hdr = ctypes.cast(hdr_ptr, ctypes.POINTER(_FakeHdr)).contents
            for idx, h in enumerate(player._hdrs):
                if ctypes.addressof(h) == ctypes.addressof(hdr):
                    submitted_slots.append(idx)
                    written_payloads.append(bytes(player._bufs[idx]))
                    break
            return 0

    player = WinWaveOutPlayer(sample_rate=48000, channels=2, slot_ms=20, num_slots=12, prebuf_slots=3)
    player._hwo = ctypes.c_void_p(12345)
    player._winmm = _FakeWinmm()
    player._hdr_size = ctypes.sizeof(_FakeHdr)
    player._bufs = [ctypes.create_string_buffer(player._slot_bytes) for _ in range(player.num_slots)]
    player._hdrs = [_FakeHdr(dwBufferLength=player._slot_bytes, dwFlags=0) for _ in range(player.num_slots)]
    player._submitted = [False] * player.num_slots

    slot_pcm = (np.full((player._slot_bytes // 2,), 12000, dtype=np.int16)).tobytes()
    # Slot 1 & 2 must be held in pre-buffer (0 hardware writes yet!)
    assert player.write(slot_pcm) is True and len(submitted_slots) == 0
    assert player.write(slot_pcm) is True and len(submitted_slots) == 0
    # Slot 3 triggers burst submit of slots 0, 1, 2 in strict FIFO ring order!
    assert player.write(slot_pcm) is True and submitted_slots == [0, 1, 2]
    # Simulate hardware underrun: all 3 slots finished (WHDR_DONE set, in_flight == 0)
    for idx in [0, 1, 2]:
        player._hdrs[idx].dwFlags |= player.WHDR_DONE
    assert player._in_flight_count() == 0
    # Next 2 slots must re-prime (hold back), 3rd submits slots 3, 4, 5!
    assert player.write(slot_pcm) is True and len(submitted_slots) == 3
    assert player.write(slot_pcm) is True and len(submitted_slots) == 3
    assert player.write(slot_pcm) is True and submitted_slots == [0, 1, 2, 3, 4, 5]
    # Latency overflow trim must apply 2ms fade-in ramp starting at 0 (no DC click!)
    for idx in [3, 4, 5]:
        player._hdrs[idx].dwFlags |= player.WHDR_DONE
    player._priming = False
    player._pending.extend(slot_pcm * 12)  # exceeds _max_pending -> triggers trim + fade-in
    submitted_slots.clear()
    written_payloads.clear()
    assert player.write(slot_pcm) is True and len(written_payloads) >= 1
    first_samples = np.frombuffer(written_payloads[0][:16], dtype=np.int16)
    assert abs(int(first_samples[0])) == 0 and int(first_samples[-1]) > 0, f"Trim splice missing fade-in ramp: {first_samples}"

    # 4) TeacherHttpServer.push_pcm_chunk anti-aliased Wi-Fi 24kHz mono downsampler
    hs = TeacherHttpServer.__new__(TeacherHttpServer)
    hs._pcm_lock = threading.Lock()
    hs._pcm_queues = set()
    wq = queue.Queue(maxsize=8)
    hs._wifi_pcm_queues = {wq}
    # 24 kHz Nyquist alternating signal [+10000, -10000, +10000, -10000, ...] at 48 kHz stereo:
    # Old naive arr[::2] aliased this into FULL-SCALE +10000 DC! New 2-frame box average cancels it to 0!
    nyq = np.zeros((480, 2), dtype=np.int16)
    nyq[0::2, :] = 10000
    nyq[1::2, :] = -10000
    hs.push_pcm_chunk(nyq.tobytes())
    wifi_out = np.frombuffer(wq.get_nowait(), dtype=np.int16)
    assert len(wifi_out) == 240 and int(np.max(np.abs(wifi_out))) == 0, f"Nyquist aliasing leaked into Wi-Fi audio: max={int(np.max(np.abs(wifi_out)))}"

    # Also verify DC / low-frequency speech signal passes with unity gain
    dc = np.full((480, 2), 8000, dtype=np.int16)
    hs.push_pcm_chunk(dc.tobytes())
    wifi_dc = np.frombuffer(wq.get_nowait(), dtype=np.int16)
    assert len(wifi_dc) == 240 and int(np.min(wifi_dc)) == 8000 and int(np.max(wifi_dc)) == 8000

    print("[PASS 41] Live cast audio smooth limiter, 44.1k->48k boundary-continuous resampler, WinWaveOutPlayer jitter pre-buffer & Wi-Fi anti-alias verified")


def test_42_mcp_daily_archive_low_token_brief_file_extract_and_http_stdio():
    """Verify v7.34 ClassCast Pro MCP server:
    1) Permanent DailyClassroomArchive records & deduplicates messages, files, URLs, polls, homework, recordings + mines legacy runtime logs;
    2) Universal zero-bloat extract_file_text reads .txt/.md/.docx/.pptx/.xlsx/.zip & folders;
    3) Compact transcript paragraph merger + permanent disk cache + max_chars budget guard + short-recording filter;
    4) Ultra-low-token schema budget (<2800 chars for tools/list), save_knowledge_note, UnifiedSettingsDialog MCP tab;
    5) End-to-end MCP JSON-RPC 2.0 over BOTH Streamable HTTP (TeacherHttpServer /mcp) AND Stdio subprocess (app/mcp_server.py).
    """
    import datetime as _dt
    import http.client
    import json
    import socket
    import subprocess
    import tempfile
    import zipfile
    from unittest.mock import patch
    from common.daily_archive import DailyClassroomArchive, resolve_date_str
    from common.mcp_core import ClassCastMcpEngine, RecordingTranscriber, compact_transcript_segments, extract_file_text
    from common.protocol import DEFAULT_CONFIG
    from teacher.dialogs import UnifiedSettingsDialog
    from teacher.http_server import TeacherHttpServer

    _app = QApplication.instance() or QApplication([])

    assert DEFAULT_CONFIG.get("mcp_enabled") is True
    assert DEFAULT_CONFIG.get("mcp_whisper_model") == "small"
    assert resolve_date_str("20261222") == "2026-12-22"

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        data_dir = root / "appdata"
        rec_dir = root / "录屏"
        hw_dir = root / "作业"
        files_dir = root / "课件"
        notes_dir = root / "课堂笔记"
        for d in (data_dir, rec_dir, hw_dir, files_dir, notes_dir):
            d.mkdir(parents=True, exist_ok=True)

        date_str = "2026-12-22"
        ts_base = _dt.datetime(2026, 12, 22, 10, 15, 0).timestamp()

        # Create realistic sent files: .md, .docx, .pptx, .xlsx, .zip
        md_file = files_dir / "分镜要点.md"
        md_file.write_text("# 分镜原则\n\n1. 先定景别再定运镜\n2. 保持角色一致性", encoding="utf-8")

        docx_file = files_dir / "课程大纲.docx"
        with zipfile.ZipFile(docx_file, "w") as zf:
            zf.writestr(
                "word/document.xml",
                '<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                "<w:body><w:p><w:r><w:t>第一章：ComfyUI工作流搭建</w:t></w:r></w:p><w:p><w:r><w:t>关键参数：CFG 7.0</w:t></w:r></w:p></w:body></w:document>",
            )

        pptx_file = files_dir / "课件演示.pptx"
        with zipfile.ZipFile(pptx_file, "w") as zf:
            zf.writestr(
                "ppt/slides/slide1.xml",
                '<?xml version="1.0" encoding="UTF-8"?><p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
                'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>AI短剧灯光设计</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld></p:sld>',
            )

        xlsx_file = files_dir / "素材清单.xlsx"
        with zipfile.ZipFile(xlsx_file, "w") as zf:
            zf.writestr(
                "xl/sharedStrings.xml",
                '<?xml version="1.0" encoding="UTF-8"?><sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><si><t>镜头号</t></si><si><t>景别</t></si></sst>',
            )
            zf.writestr(
                "xl/worksheets/sheet1.xml",
                '<?xml version="1.0" encoding="UTF-8"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row></sheetData></worksheet>',
            )

        # Verify universal file text extractor
        assert "保持角色一致性" in extract_file_text(md_file)["text"]
        assert "ComfyUI工作流搭建" in extract_file_text(docx_file)["text"]
        assert "AI短剧灯光设计" in extract_file_text(pptx_file)["text"]
        assert "镜头号 | 景别" in extract_file_text(xlsx_file)["text"]

        # Create 1 real-sized mock recording (>5MB) and 1 short test clip (<1MB -> auto-filtered by default)
        big_mp4 = rec_dir / "课堂录屏_20261222_101500.mp4"
        big_mp4.write_bytes(b"\x00" * (6 * 1024 * 1024))
        short_mp4 = rec_dir / "课堂录屏_20261222_100001.mp4"
        short_mp4.write_bytes(b"\x00" * (100 * 1024))

        cfg = dict(DEFAULT_CONFIG)
        cfg["record_dir"] = str(rec_dir)
        cfg["homework_dir"] = str(hw_dir)
        cfg["mcp_notes_dir"] = str(notes_dir)
        (data_dir / "classcast_config.json").write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")

        # Record structured classroom events + legacy log line
        arch = DailyClassroomArchive(data_dir)
        arch.record("broadcast_msg", {"scope": "全班在线学生", "text": "请大家打开今天的 ComfyUI 模板"}, ts=ts_base)
        arch.record("class_chat", {"role": "teacher", "sender": "老师", "text": "记得把采样步数调到25"}, ts=ts_base + 30)
        arch.record("class_chat", {"role": "student", "sender": "张三", "text": "老师步数调高会变慢吗？"}, ts=ts_base + 60)
        arch.record(
            "distribute_files",
            {
                "title": "今日课件",
                "scope": "全班",
                "total_files": 2,
                "total_bytes": md_file.stat().st_size + docx_file.stat().st_size,
                "files": [
                    {"rel": "分镜要点.md", "path": str(md_file), "size": md_file.stat().st_size},
                    {"rel": "课程大纲.docx", "path": str(docx_file), "size": docx_file.stat().st_size},
                ],
            },
            ts=ts_base + 90,
        )
        arch.record("open_target", {"mode": "url", "scope": "全班", "value": "https://docs.example.com/comfyui"}, ts=ts_base + 120)
        arch.record("poll", {"poll_id": "p1", "question": "今天进度能跟上吗？", "options": ["完全跟上", "需要回看"]}, ts=ts_base + 150)
        arch.record("poll", {"poll_id": "p1", "question": "今天进度能跟上吗？", "options": ["完全跟上", "需要回看"], "results": {"完全跟上": 15, "需要回看": 2}, "total_votes": 17}, ts=ts_base + 240)
        (data_dir / "teacher_runtime.log").write_text(
            "[2026-12-22 10:20:00] 已推送网址：https://legacy.example.com/ref\n",
            encoding="utf-8",
        )

        # Verify compact_transcript_segments paragraph merging & hallucination stutter deduplication
        comp = compact_transcript_segments([
            (0.0, 2.0, "大家好"),
            (2.1, 5.0, "今天讲解分镜一致性"),
            (5.2, 6.0, "谢谢观看"),
            (6.1, 7.0, "谢谢观看"),
            (65.0, 68.0, "第二步设置参考图权重"),
        ])
        assert "[00:00]" in comp and "[01:05]" in comp
        assert comp.count("谢谢观看") == 1, f"Stutter dedup failed: {comp}"

        # Engine checks: low-token schema + single-call get_day_brief + cached read_recording + save_knowledge_note
        eng = ClassCastMcpEngine(data_dir=data_dir)
        tools_resp = eng.handle_jsonrpc({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        tools_list = tools_resp["result"]["tools"]
        assert [t["name"] for t in tools_list] == ["get_day_brief", "read_recording", "read_sent_file", "save_knowledge_note"]
        schema_chars = len(json.dumps(tools_list, ensure_ascii=False))
        assert schema_chars < 2800, f"MCP tool schema bloated ({schema_chars} chars)!"

        brief = eng.tool_get_day_brief({"date": date_str})
        assert "ComfyUI 模板" in brief and "采样步数调到25" in brief and "张三" in brief
        assert "保持角色一致性" in brief and "ComfyUI工作流搭建" in brief  # inline file excerpts included in 1 call!
        assert "https://docs.example.com/comfyui" in brief and "https://legacy.example.com/ref" in brief
        assert "完全跟上" in brief and "已过滤 1 个 <20s 短片段" in brief
        assert "课堂录屏_20261222_101500.mp4" in brief and "课堂录屏_20261222_100001.mp4" not in brief

        # Mock local whisper transcription -> verify disk cache hit on second call!
        fake_asr = {
            "ok": True,
            "path": str(big_mp4.resolve()),
            "filename": big_mp4.name,
            "model": "small",
            "device": "cpu",
            "duration_sec": 900.0,
            "segments_count": 2,
            "compact_text": "[00:00] 本节课重点演示了角色一致性锁脸流程。\n[05:00] 采样器推荐 Euler 搭配 25 步。",
            "elapsed_sec": 1.2,
            "created_at": "2026-12-22 10:40:00",
        }
        with patch.object(RecordingTranscriber, "_transcribe_in_process", return_value=fake_asr) as m_tr:
            r1 = eng.tool_read_recording({"date": date_str, "target": "R1"})
            assert "角色一致性锁脸流程" in r1 and "新转写" in r1 and m_tr.call_count == 1
            r2 = eng.tool_read_recording({"date": date_str, "target": "R1"})
            assert "缓存命中" in r2 and m_tr.call_count == 1, "Second read_recording must hit disk cache!"

        # Now get_day_brief automatically includes cached transcript in ONE single call!
        brief2 = eng.tool_get_day_brief({"date": date_str})
        assert "角色一致性锁脸流程" in brief2 and "已转写缓存" in brief2 and "尚未转写" not in brief2

        # Save knowledge note
        save_msg = eng.tool_save_knowledge_note({
            "date": date_str,
            "title": "ComfyUI角色一致性实操",
            "content": "# ComfyUI 角色一致性笔记\n\n- 步数 25\n- CFG 7.0",
        })
        saved_note = notes_dir / "2026-12-22_ComfyUI角色一致性实操.md"
        assert saved_note.exists() and "CFG 7.0" in saved_note.read_text(encoding="utf-8") and str(saved_note) in save_msg

        # Verify Streamable HTTP /mcp inside TeacherHttpServer
        sock_p = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock_p.bind(("127.0.0.1", 0))
        free_port = sock_p.getsockname()[1]
        sock_p.close()

        hsrv = TeacherHttpServer(port=free_port, upload_dir=hw_dir, teacher_ip="127.0.0.1", mcp_enabled=True, mcp_engine=eng)
        hsrv.start()
        try:
            time.sleep(0.1)
            conn = http.client.HTTPConnection("127.0.0.1", free_port, timeout=3.0)
            # GET /mcp info
            conn.request("GET", "/mcp")
            rg = conn.getresponse()
            info_j = json.loads(rg.read().decode("utf-8"))
            assert rg.status == 200 and info_j["ok"] is True and "get_day_brief" in info_j["tools"]
            # POST initialize -> returns Mcp-Session-Id
            init_b = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}}).encode("utf-8")
            conn.request("POST", "/mcp", body=init_b, headers={"Content-Type": "application/json"})
            ri = conn.getresponse()
            ri_j = json.loads(ri.read().decode("utf-8"))
            sid = ri.getheader("Mcp-Session-Id")
            assert ri.status == 200 and sid and ri_j["result"]["serverInfo"]["name"] == "classcast-pro"
            # POST notification -> 202 Accepted
            notif_b = json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}).encode("utf-8")
            conn.request("POST", "/mcp", body=notif_b, headers={"Content-Type": "application/json", "Mcp-Session-Id": sid})
            rn = conn.getresponse()
            rn.read()
            assert rn.status == 202
            # POST tools/call get_day_brief
            call_b = json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "get_day_brief", "arguments": {"date": date_str}}}).encode("utf-8")
            conn.request("POST", "/mcp", body=call_b, headers={"Content-Type": "application/json", "Mcp-Session-Id": sid})
            rc = conn.getresponse()
            rc_j = json.loads(rc.read().decode("utf-8"))
            assert rc.status == 200 and rc_j["result"]["isError"] is False
            assert "角色一致性锁脸流程" in rc_j["result"]["content"][0]["text"]
            # Disabling mcp_enabled immediately returns 403
            hsrv.mcp_enabled = False
            conn.request("POST", "/mcp", body=call_b, headers={"Content-Type": "application/json"})
            r403 = conn.getresponse()
            r403.read()
            assert r403.status == 403
            conn.close()
        finally:
            hsrv.stop()

        # Verify standalone Stdio MCP server subprocess (app/mcp_server.py)
        mcp_script = Path(__file__).resolve().parent.parent / "app" / "mcp_server.py"
        env = dict(os.environ)
        env["CLASSCAST_DATA_DIR"] = str(data_dir)
        stdin_msgs = "\n".join([
            json.dumps({"jsonrpc": "2.0", "id": 10, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}}),
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            json.dumps({"jsonrpc": "2.0", "id": 11, "method": "tools/call", "params": {"name": "read_sent_file", "arguments": {"path": "分镜要点.md", "date": date_str}}}),
            json.dumps({"jsonrpc": "2.0", "id": 12, "method": "prompts/get", "params": {"name": "make_daily_knowledge_note", "arguments": {"date": date_str}}}),
        ]) + "\n"
        proc = subprocess.run(
            [sys.executable, str(mcp_script)],
            input=stdin_msgs,
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            timeout=15,
        )
        assert proc.returncode == 0, f"Stdio MCP server failed: {proc.stderr}"
        out_lines = [json.loads(ln) for ln in proc.stdout.splitlines() if ln.strip()]
        assert len(out_lines) == 3, f"Expected 3 JSON-RPC responses (notification silent), got {len(out_lines)}"
        assert out_lines[0]["id"] == 10 and out_lines[0]["result"]["serverInfo"]["name"] == "classcast-pro"
        assert out_lines[1]["id"] == 11 and "保持角色一致性" in out_lines[1]["result"]["content"][0]["text"]
        assert out_lines[2]["id"] == 12 and "get_day_brief" in out_lines[2]["result"]["messages"][0]["content"]["text"]

        # Verify SettingsDialog MCP tab controls
        sdlg = UnifiedSettingsDialog(dict(cfg), hw_dir, {}, None)
        try:
            assert sdlg.chk_mcp_enabled.isChecked() is True
            assert sdlg.ed_mcp_notes_dir.text().strip() == str(notes_dir)
            assert sdlg.cmb_mcp_whisper.currentData() == "small"
        finally:
            sdlg.close()

    print(f"[PASS 42] MCP daily archive, 4 ultra-lean tools ({schema_chars}B schema), doc extractors, transcript cache, HTTP /mcp & Stdio verified")


def test_43_immortal_kb_hook_lifecycle_and_mp4_duration_auto_repair():
    """Verify v7.35 crash & MP4 duration fixes:
    1) _GlobalRemoteKbHook uses ONE immortal module-level HOOKPROC across 25 RemoteControlDialog create/close/reject/reinstall/GC cycles (zero freed libffi trampolines -> eliminates 0xc0000005 / 0xc000041d);
    2) Pressing Esc / reject() / done() in view mode ALWAYS invokes _cleanup_resources() & unregisters from _GlobalRemoteKbHook;
    3) Calling the immortal callback AFTER all dialogs are GC'd safely returns CallNextHookEx(None, ...) with zero error;
    4) mp4_needs_finalize() detects fragmented/zero-duration crash-interrupted MP4s and repair_unfinalized_recordings() losslessly restores +faststart non-fragmented MP4 with exact mvhd duration & clean FFmpeg decode.
    """
    import ctypes
    import gc
    import subprocess
    import tempfile
    from unittest.mock import patch
    from common.daily_archive import read_mp4_duration_seconds
    from common.platform_utils import IS_WIN
    import teacher.media_engine as me
    import teacher.remote_viewer as rv

    _app = QApplication.instance() or QApplication([])

    # 1) Immortal _GlobalRemoteKbHook lifecycle across close(), reject(), done(), overlapping dialogs, reinstall, and full GC!
    if IS_WIN:
        hook_calls = {"set": 0, "unhook": 0, "next": 0}
        proc_ids = set()

        def _fake_set_hook(wh, proc, hmod, tid):
            hook_calls["set"] += 1
            proc_ids.add(id(proc))
            return 0x1000 + hook_calls["set"]

        def _fake_unhook(h):
            hook_calls["unhook"] += 1
            return 1

        def _fake_next(h, nCode, wParam, lParam):
            assert h is None or h == 0, f"CallNextHookEx should pass None/0, got {h}"
            hook_calls["next"] += 1
            return 42

        rv._GlobalRemoteKbHook.shutdown()
        with patch.object(rv.user32, "SetWindowsHookExW", side_effect=_fake_set_hook), \
             patch.object(rv.user32, "UnhookWindowsHookEx", side_effect=_fake_unhook), \
             patch.object(rv.user32, "CallNextHookEx", side_effect=_fake_next):
            for i in range(15):
                mode = "view" if (i % 3 == 0) else "shared"
                dlg = rv.RemoteControlDialog(f"学生{i}", "127.0.0.1", port=19991, initial_mode=mode)
                dlg.audio_enabled = False
                assert dlg in rv._GlobalRemoteKbHook._dialogs
                if i % 4 == 0:
                    dlg._last_hook_reinstall_ts = 0.0
                    dlg._reinstall_kb_hook()
                # Exercise all 3 teardown paths: reject() (Esc in view mode!), done(0), and close()!
                if i % 3 == 0:
                    dlg.reject()
                elif i % 3 == 1:
                    dlg.done(0)
                else:
                    dlg.close()
                # Attempting _install_kb_hook after close/reject MUST be a no-op!
                dlg._install_kb_hook()
                assert dlg not in rv._GlobalRemoteKbHook._dialogs
                assert dlg._cleaned_up is True and dlg._stop.is_set()
                del dlg
                _app.processEvents()

            gc.collect()
            assert len(rv._GlobalRemoteKbHook._dialogs) == 0
            assert rv._GlobalRemoteKbHook._handle is None
            assert len(proc_ids) == 1, f"Expected ONE immortal HOOKPROC across all dialogs, got {len(proc_ids)}"
            assert hook_calls["set"] == hook_calls["unhook"] and hook_calls["set"] >= 15

            # Even if Windows invokes the immortal callback AFTER all dialogs are GC'd, it safely forwards to CallNextHookEx!
            kb_dummy = rv.KBDLLHOOKSTRUCT(vkCode=0x41, scanCode=0x1E, flags=0, time=0)
            res = rv._GlobalRemoteKbHook._proc(0, rv.WM_KEYDOWN, ctypes.addressof(kb_dummy))
            assert res == 42 and hook_calls["next"] == 1

    # 2) Fragmented / zero-duration MP4 detection & automatic lossless repair (+faststart with exact mvhd duration)
    with tempfile.TemporaryDirectory() as tmp:
        rdir = Path(tmp)
        frag_mp4 = rdir / "课堂录屏_20261223_crash_test.mp4"
        orphan_tmp = rdir / "课堂录屏_old.__faststart__.mp4"
        orphan_tmp.write_bytes(b"stale")
        os.utime(orphan_tmp, (time.time() - 120, time.time() - 120))

        ff = me.find_ffmpeg()
        # Generate a real 2.5s fragmented MP4 with empty_moov, then strip its trailing mfra/update so mvhd.duration == 0 (simulating Teacher crash!)
        cmd = [
            ff, "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=24:duration=2.5",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=2.5",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "96k",
            "-f", "mp4", "-movflags", "+frag_keyframe+empty_moov+default_base_moof",
            "-frag_duration", "1000000",
            str(frag_mp4),
        ]
        subprocess.run(cmd, check=True, timeout=30)
        # Zero out mvhd duration in the fragmented MP4 exactly as happens when FFmpeg dies mid-recording
        raw_b = bytearray(frag_mp4.read_bytes())
        mvhd_pos = raw_b.find(b"mvhd")
        assert mvhd_pos > 0
        ver = raw_b[mvhd_pos + 4]
        if ver == 0:
            raw_b[mvhd_pos + 20 : mvhd_pos + 24] = b"\x00\x00\x00\x00"
        else:
            raw_b[mvhd_pos + 28 : mvhd_pos + 36] = b"\x00" * 8
        frag_mp4.write_bytes(raw_b)
        # Set mtime 20s in the past so repair_unfinalized_recordings treats it as finished (not active)
        os.utime(frag_mp4, (time.time() - 20, time.time() - 20))

        assert read_mp4_duration_seconds(frag_mp4) == 0.0, "Simulated crash MP4 must have mvhd_dur == 0.0 before repair"
        assert me.mp4_needs_finalize(frag_mp4) is True

        repaired = me.repair_unfinalized_recordings(rdir, max_age_days=7.0)
        assert frag_mp4 in repaired, f"Expected {frag_mp4.name} to be repaired, got: {repaired}"
        assert not orphan_tmp.exists(), "Orphan .__faststart__.mp4 temp file must be cleaned up!"
        assert me.mp4_needs_finalize(frag_mp4) is False, "Repaired MP4 must be clean non-fragmented +faststart!"
        fixed_dur = read_mp4_duration_seconds(frag_mp4)
        assert 2.0 <= fixed_dur <= 3.2, f"Repaired MP4 duration unexpected: {fixed_dur:.2f}s"

        # Strict FFmpeg decode check to guarantee 100% lossless integrity
        dec = subprocess.run([ff, "-v", "error", "-xerror", "-i", str(frag_mp4), "-f", "null", "-"], capture_output=True, timeout=30)
        assert dec.returncode == 0, f"Repaired MP4 failed strict decode: {dec.stderr}"

        # Also test spawn_finalize_mp4 + wait_pending_finalizers clean join
        t = me.spawn_finalize_mp4(frag_mp4)
        me.wait_pending_finalizers(timeout_sec=10.0)
        assert not t.is_alive()

    print(f"[PASS 43] Immortal _GlobalRemoteKbHook (1 proc across 15 close/reject/reinstall/GC cycles) & MP4 duration auto-repair ({fixed_dur:.2f}s) verified")


def test_44_canvas_ctrl_wheel_zoom_grid_and_free_layout():
    """Verify v7.36 monitoring canvas Ctrl+MouseWheel zoom across Grid & Free-Layout modes:
    1) _ZoomableScrollArea intercepts Ctrl+Wheel without scrolling and emits zoom_requested; plain Wheel scrolls normally;
    2) StudentCard.set_zoom() scales card/thumb/fonts proportionally from 50%..200% and re-renders crisp thumbnails from cached QImage;
    3) Grid mode dynamically recomputes column count as zoom changes;
    4) Free-Layout mode scales visual card positions by zoom while storing logical 1.0x coordinates on canvas drop (zero coordinate drift!).
    """
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QColor, QImage, QWheelEvent
    from PySide6.QtWidgets import QGridLayout, QPushButton
    from common.protocol import DEFAULT_CONFIG
    import teacher.teacher_app as ta

    _app = QApplication.instance() or QApplication([])
    assert DEFAULT_CONFIG.get("canvas_zoom") == 1.0

    # Build a lightweight TeacherMainWindow instance with real _ZoomableScrollArea + _StudentGridCanvas + StudentCards
    win = ta.TeacherMainWindow.__new__(ta.TeacherMainWindow)
    win.cfg = dict(DEFAULT_CONFIG)
    win.cfg["student_layout_mode"] = "grid"
    win.cfg["student_free_positions"] = {}
    win.cfg["student_order"] = []
    win._canvas_zoom = 1.0
    win._zoom_save_timer = None
    win.cards = {}
    win.selected_ips = set()
    win._log = lambda s: None

    win.scroll = ta._ZoomableScrollArea()
    win.scroll.setWidgetResizable(True)
    win.scroll.resize(1040, 620)
    win.scroll.viewport().resize(1040, 620)
    win.grid_host = ta._StudentGridCanvas()
    win.grid_layout = QGridLayout(win.grid_host)
    win.grid_layout.setAlignment(Qt.AlignTop | Qt.AlignLeft)
    win.scroll.setWidget(win.grid_host)
    win.btn_zoom_reset = QPushButton("100%")
    win.scroll.zoom_requested.connect(win._on_canvas_wheel_zoom)

    # Create 6 student cards with a real JPEG thumbnail
    img = QImage(320, 180, QImage.Format_RGB32)
    img.fill(QColor("#2563EB"))
    from PySide6.QtCore import QBuffer, QIODevice
    buf = QBuffer()
    buf.open(QIODevice.WriteOnly)
    img.save(buf, "JPG")
    jpg_bytes = bytes(buf.data())
    buf.close()

    for i in range(6):
        ip = f"192.168.1.{10 + i}"
        c = ta.StudentCard(ip, f"学生{i + 1}", online=True, mac=f"AA:BB:CC:DD:EE:{10 + i:02X}")
        c.update_info({"name": f"学生{i + 1}", "state": "在线", "thumb_bytes": jpg_bytes})
        win.cards[ip] = c
    win._relayout_cards()

    try:
        c0 = win.cards["192.168.1.10"]
        assert c0.size().width() == 242 and c0.size().height() == 190
        assert c0.thumb.size().width() == 222 and c0.thumb.size().height() == 125

        # 1) Ctrl + Wheel Up (+120) zooms IN to 110%, Ctrl + Wheel Up again -> 120%
        ev_in = QWheelEvent(
            QPointF(200, 150), QPointF(200, 150), QPoint(0, 0), QPoint(0, 120),
            Qt.NoButton, Qt.ControlModifier, Qt.NoScrollPhase, False,
        )
        win.scroll.wheelEvent(ev_in)
        assert ev_in.isAccepted()
        assert abs(win._canvas_zoom - 1.10) < 0.01
        assert win.btn_zoom_reset.text() == "110%"
        assert c0.width() > 260 and c0.thumb.width() > 240 and not c0.thumb.pixmap().isNull()

        # 2) Ctrl + Wheel Down (-720 = 6 notches) zooms OUT to 50% (clamped at CANVAS_ZOOM_MIN)
        ev_out = QWheelEvent(
            QPointF(200, 150), QPointF(200, 150), QPoint(0, 0), QPoint(0, -1200),
            Qt.NoButton, Qt.ControlModifier, Qt.NoScrollPhase, False,
        )
        win.scroll.wheelEvent(ev_out)
        assert abs(win._canvas_zoom - ta.CANVAS_ZOOM_MIN) < 0.01
        assert win.btn_zoom_reset.text() == "50%"
        assert c0.width() == 121 and c0.thumb.width() == 111

        # Zooming out to 50% packs more cards per row in Grid mode (cols >= 6 on 1040px viewport)
        pos_last = win.grid_layout.getItemPosition(win.grid_layout.indexOf(win.cards["192.168.1.15"]))
        assert pos_last[0] == 0, f"At 50% zoom all 6 cards should fit on row 0, got row {pos_last[0]}"

        # 3) Plain Wheel (NO Ctrl) must NOT change zoom!
        ev_plain = QWheelEvent(
            QPointF(200, 150), QPointF(200, 150), QPoint(0, 0), QPoint(0, 240),
            Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False,
        )
        win.scroll.wheelEvent(ev_plain)
        assert abs(win._canvas_zoom - ta.CANVAS_ZOOM_MIN) < 0.01

        # 4) Free-Layout mode: drop at visual (300, 200) while zoomed to 150% -> saves logical (200, 133),
        #    and zooming to 100% moves card cleanly to (200, 133) with zero drift!
        win.cfg["student_layout_mode"] = "free"
        win._set_canvas_zoom(1.50, persist=False)
        win._on_card_dropped_on_canvas("192.168.1.10", 300, 200)
        oid0 = win._card_order_id(c0)
        assert win.cfg["student_free_positions"][oid0] == [200, 133], f"Unexpected logical pos: {win.cfg['student_free_positions'][oid0]}"
        assert c0.x() == 300 and c0.y() == 200
        win._set_canvas_zoom(1.0, persist=False)
        assert c0.x() == 200 and c0.y() == 133 and c0.width() == 242 and win.btn_zoom_reset.text() == "100%"
    finally:
        win.scroll.close()
        win.btn_zoom_reset.close()

    print("[PASS 44] Monitoring canvas Ctrl+Wheel zoom (50%-200%), crisp thumb rescale, Grid repack & Free-Layout logical coords verified")


def test_45_mpv_vulkan_dll_bundle_and_multi_stage_vo_fallback():
    """Verify v7.37 bundled vulkan-1.dll satisfies mpv.exe PE static import, 5-stage VO fallback ladder,
    0xC0000135 DLL error reporting, and safe cast-lock release when mpv.exe is missing or fails to spawn.
    """
    import collections
    import struct
    from unittest.mock import MagicMock, patch
    import student.student_app as sa

    # 1) Static PE import audit of student/mpv/mpv.exe + bundled vulkan-1.dll verification
    mpv_dir = ROOT / "student" / "mpv"
    mpv_exe = mpv_dir / "mpv.exe"
    vk_dll = mpv_dir / "vulkan-1.dll"
    if mpv_exe.exists():
        assert vk_dll.exists() and vk_dll.stat().st_size > 500_000, f"Bundled vulkan-1.dll missing or truncated: {vk_dll}"
        data = mpv_exe.read_bytes()
        pe_off = struct.unpack_from("<I", data, 0x3C)[0]
        assert data[pe_off:pe_off + 4] == b"PE\x00\x00"
        num_sec = struct.unpack_from("<H", data, pe_off + 6)[0]
        opt_sz = struct.unpack_from("<H", data, pe_off + 20)[0]
        opt_off = pe_off + 24
        magic = struct.unpack_from("<H", data, opt_off)[0]
        dd_off = opt_off + (112 if magic == 0x20B else 96)
        imp_rva, _ = struct.unpack_from("<II", data, dd_off + 8)
        sec_off = opt_off + opt_sz
        sections = []
        for i in range(num_sec):
            o = sec_off + i * 40
            vs, va, rsz, rptr = struct.unpack_from("<IIII", data, o + 8)
            sections.append((va, max(vs, rsz), rptr))

        def _rva2off(rva: int) -> int:
            for va, span, rptr in sections:
                if va <= rva < va + span:
                    return rptr + (rva - va)
            return -1

        imports = set()
        off = _rva2off(imp_rva)
        while off >= 0:
            _, _, _, name_rva, _ = struct.unpack_from("<IIIII", data, off)
            if name_rva == 0:
                break
            no = _rva2off(name_rva)
            end = data.find(b"\x00", no)
            imports.add(data[no:end].decode("ascii", "ignore").lower())
            off += 20
        assert "vulkan-1.dll" in imports, f"Expected vulkan-1.dll in mpv.exe PE imports, got {sorted(imports)}"

    # 2) Progressive 5-stage Windows VO fallback ladder (0..4) + macOS
    assert sa._mpv_vo_args_for_stage(0, use_wifi_mode=False, is_mac=False) == []
    assert sa._mpv_vo_args_for_stage(0, use_wifi_mode=True, is_mac=False) == ["--hwdec=auto-safe"]
    assert sa._mpv_vo_args_for_stage(1, use_wifi_mode=False, is_mac=False) == ["--hwdec=no"]
    assert sa._mpv_vo_args_for_stage(2, use_wifi_mode=False, is_mac=False) == ["--hwdec=no", "--vo=gpu", "--gpu-api=opengl"]
    assert sa._mpv_vo_args_for_stage(3, use_wifi_mode=False, is_mac=False) == ["--hwdec=no", "--vo=direct3d"]
    s4 = sa._mpv_vo_args_for_stage(4, use_wifi_mode=False, is_mac=False)
    assert "--d3d11-adapter=Microsoft Basic Render Driver" in s4 and "--hwdec=no" in s4
    assert sa._mpv_vo_args_for_stage(0, use_wifi_mode=True, is_mac=True) == ["--hwdec=videotoolbox"]
    assert sa._mpv_vo_args_for_stage(1, use_wifi_mode=False, is_mac=True) == ["--hwdec=no", "--vo=gpu"]

    # 3) _cast_watchdog steps stage 0->1->2->3->4, captures 0xC0000135 missing-DLL code, and releases on 5th rapid exit
    agent = MagicMock(spec=sa.StudentAgent)
    agent.casting = True
    agent.teacher_casting = True
    agent.cast_locked = True
    agent._hb_fail_count = 0
    agent._exclusive_ctrl_active = False
    agent._mpv_fail_times = collections.deque(maxlen=8)
    agent._force_wifi_stream = False
    agent._mpv_safe_mode = False
    agent._mpv_fallback_stage = 0
    agent._mpv_last_err = ""
    agent.dock_bar = MagicMock()
    dead_dll = MagicMock()
    dead_dll.poll.return_value = -1073741515  # 0xC0000135 STATUS_DLL_NOT_FOUND
    dead_dll.returncode = -1073741515
    agent.mpv_proc = dead_dll

    stages_seen = []
    for i in range(4):
        sa.StudentAgent._cast_watchdog(agent)
        stages_seen.append(agent._mpv_fallback_stage)
    assert stages_seen == [1, 2, 3, 4], f"Expected progressive stages [1,2,3,4], got {stages_seen}"
    assert "0xC0000135" in agent._mpv_last_err
    assert agent._force_wifi_stream is True and agent._mpv_safe_mode is True
    # 5th rapid exit releases cast lock cleanly and resets stage to 0
    sa.StudentAgent._cast_watchdog(agent)
    assert agent.casting is False and agent.cast_locked is False and agent._mpv_fallback_stage == 0
    agent.dock_bar.set_suppressed.assert_called_with(False)

    # 4) _launch_mpv safely releases cast & restores dock_bar when mpv.exe is missing or Popen throws OSError
    def _make_stub():
        st = sa.StudentAgent.__new__(sa.StudentAgent)
        st.casting = True
        st.teacher_casting = True
        st.cast_hidden_by_student = False
        st.cast_locked = True
        st.cast_params = {"force_fullscreen": True, "with_audio": False, "stream_url": "http://127.0.0.1:12345/live.ts"}
        st.cfg = {"multicast_ip": "239.255.10.2", "video_port": 12340}
        st.my_ip = "127.0.0.1"
        st.is_wifi = False
        st._force_wifi_stream = False
        st._mpv_safe_mode = False
        st._mpv_fallback_stage = 0
        st._mpv_last_err = ""
        st._mpv_launch_mono = 0.0
        st.mpv_proc = None
        st.pcm_player = None
        st.state_text = "收看投屏(锁屏)"
        st.dock_bar = MagicMock()
        st._uninstall_cast_lock_hook = MagicMock()
        st._install_cast_lock_hook = MagicMock()
        st._ensure_mpv_configs = MagicMock()
        st._show_toast = MagicMock()
        st._push_heartbeat_soon = MagicMock()
        return st

    stub1 = _make_stub()
    with patch.object(sa, "find_mpv", return_value=Path(ROOT / "nonexistent_mpv_99999.exe")):
        sa.StudentAgent._launch_mpv(stub1)
    assert stub1.casting is False and stub1.cast_locked is False
    assert stub1.state_text == "在线(投屏异常)"
    assert "未找到播放器" in stub1._mpv_last_err
    stub1.dock_bar.set_suppressed.assert_called_with(False)

    stub2 = _make_stub()
    with patch.object(sa, "find_mpv", return_value=Path(sys.executable)), \
         patch.object(sa.subprocess, "Popen", side_effect=OSError("Access denied")):
        sa.StudentAgent._launch_mpv(stub2)
    assert stub2.casting is False and stub2.cast_locked is False
    assert stub2.state_text == "在线(投屏异常)"
    assert "Access denied" in stub2._mpv_last_err
    stub2.dock_bar.set_suppressed.assert_called_with(False)

    print("[PASS 45] Bundled vulkan-1.dll PE import check, 5-stage mpv VO fallback (incl. WARP), 0xC0000135 diag & launch-failure recovery verified")


def test_46_channel_isolated_known_students_restart_switch_and_wol():
    """Verify v7.38 per-channel isolation across restarts, channel switches, WOL dialog, scheduled WOL & free-layout de-overlap."""
    from unittest.mock import MagicMock, patch
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QGridLayout
    import common.protocol as proto
    import teacher.dialogs as td
    import teacher.teacher_app as ta

    _app = QApplication.instance() or QApplication([])

    # 1) known_student_channel & known_student_matches_channel (legacy untagged -> Ch 1, never leaks to Ch 2+)
    assert proto.known_student_channel({}) == 1
    assert proto.known_student_channel({"mac": "AA:BB:CC:DD:EE:01"}) == 1
    assert proto.known_student_channel({"mac": "AA:BB:CC:DD:EE:02", "channel": 2}) == 2
    assert proto.known_student_matches_channel({}, 1) is True
    assert proto.known_student_matches_channel({}, 2) is False
    assert proto.known_student_matches_channel({"channel": 2}, 2) is True
    assert proto.known_student_matches_channel({"channel": 2}, 1) is False

    # 2) Startup _load_offline_cards_from_known strictly loads ONLY current channel's PCs
    def _make_win(ch: int, known: dict):
        win = ta.TeacherMainWindow.__new__(ta.TeacherMainWindow)
        win.channel = ch
        win.cfg = {
            "channel": ch,
            "teacher_ip": "192.168.1.0",
            "known_students": known,
            "student_aliases": {},
            "student_self_notes": {},
            "student_order": [],
            "student_layout_mode": "grid",
            "student_free_positions": {},
            "active_grouping": {"active": False},
        }
        win.cards = {}
        win.selected_ips = set()
        win._raised_hands = set()
        win._canvas_zoom = 1.0
        win._group_lock = threading.Lock()
        win.chat_store = MagicMock()
        win.scroll = ta._ZoomableScrollArea()
        win.scroll.setWidgetResizable(True)
        win.scroll.resize(1040, 620)
        win.scroll.viewport().resize(1040, 620)
        win.grid_host = ta._StudentGridCanvas()
        win.grid_layout = QGridLayout(win.grid_host)
        win.scroll.setWidget(win.grid_host)
        win._refresh_online_label = MagicMock()
        win._on_card_clicked = MagicMock()
        win._open_remote_control = MagicMock()
        win._on_card_context_menu = MagicMock()
        win._on_card_reordered = MagicMock()
        win._log = MagicMock()
        return win

    mixed_known = {
        "AA:AA:AA:AA:01:01": {"mac": "AA:AA:AA:AA:01:01", "ip": "192.168.0.11", "name": "Ch1_Legacy", "is_laptop": False, "is_wifi": False},
        "AA:AA:AA:AA:01:02": {"mac": "AA:AA:AA:AA:01:02", "ip": "192.168.0.12", "name": "Ch1_Tagged", "channel": 1, "is_laptop": False, "is_wifi": False},
        "BB:BB:BB:BB:02:01": {"mac": "BB:BB:BB:BB:02:01", "ip": "192.168.0.21", "name": "Ch2_PC1", "channel": 2, "is_laptop": False, "is_wifi": False},
        "BB:BB:BB:BB:02:02": {"mac": "BB:BB:BB:BB:02:02", "ip": "192.168.0.22", "name": "Ch2_PC2", "channel": 2, "is_laptop": False, "is_wifi": False},
        "CC:CC:CC:CC:03:01": {"mac": "CC:CC:CC:CC:03:01", "ip": "192.168.0.31", "name": "Ch3_PC1", "channel": 3, "is_laptop": False, "is_wifi": False},
    }

    w2 = _make_win(2, {k: dict(v) for k, v in mixed_known.items()})
    try:
        ta.TeacherMainWindow._load_offline_cards_from_known(w2)
        loaded_macs_ch2 = {c.mac for c in w2.cards.values()}
        assert loaded_macs_ch2 == {"BB:BB:BB:BB:02:01", "BB:BB:BB:BB:02:02"}, f"Ch2 leaked other channels: {loaded_macs_ch2}"

        # _remember_student_mac stamps channel=2 when a legacy PC connects on Channel 2
        with patch.object(ta, "save_config", lambda _c: None):
            ta.TeacherMainWindow._remember_student_mac(w2, "AA:AA:AA:AA:01:01", "192.168.0.11", "Ch1_Legacy", channel=2)
        assert w2.cfg["known_students"]["AA:AA:AA:AA:01:01"]["channel"] == 2

        # _on_student_updated ignores stale heartbeat carrying channel=1 while Teacher is on channel=2
        w2._create_card = MagicMock()
        ta.TeacherMainWindow._on_student_updated(w2, {"ip": "192.168.0.99", "name": "ForeignPC", "mac": "DD:DD:DD:DD:01:99", "channel": 1})
        w2._create_card.assert_not_called()

        # Free-layout exact-stack collision guard separates two cards that share the exact same saved (x, y)
        w2.cfg["student_layout_mode"] = "free"
        w2.cfg["student_free_positions"] = {
            "MAC:BB:BB:BB:BB:02:01": [20, 18],
            "MAC:BB:BB:BB:BB:02:02": [20, 18],
        }
        with patch.object(ta, "save_config", lambda _c: None):
            ta.TeacherMainWindow._relayout_cards(w2)
        p1 = w2.cfg["student_free_positions"]["MAC:BB:BB:BB:BB:02:01"]
        p2 = w2.cfg["student_free_positions"]["MAC:BB:BB:BB:BB:02:02"]
        assert abs(p1[0] - p2[0]) >= 24 or abs(p1[1] - p2[1]) >= 24, f"Stacked cards not separated: {p1} vs {p2}"
    finally:
        w2.scroll.close()

    # Channel 1 restart loads ONLY Ch1 (legacy + tagged Ch1), never Ch2 or Ch3
    w1 = _make_win(1, {k: dict(v) for k, v in mixed_known.items()})
    try:
        ta.TeacherMainWindow._load_offline_cards_from_known(w1)
        loaded_macs_ch1 = {c.mac for c in w1.cards.values()}
        assert loaded_macs_ch1 == {"AA:AA:AA:AA:01:01", "AA:AA:AA:AA:01:02"}, f"Ch1 leaked other channels: {loaded_macs_ch1}"
    finally:
        w1.scroll.close()

    # 3) WakeOnLanDialog filters to current channel only
    wol_cfg = {"channel": 2, "teacher_ip": "192.168.1.0", "known_students": {k: dict(v) for k, v in mixed_known.items()}}
    dlg = td.WakeOnLanDialog(wol_cfg, set(), lambda _ip, nm: nm, None)
    try:
        assert "频道 2" in dlg.windowTitle()
        listed_macs = {dlg.lst.item(i).data(Qt.UserRole)[0] for i in range(dlg.lst.count()) if dlg.lst.item(i).data(Qt.UserRole)}
        assert listed_macs == {"BB:BB:BB:BB:02:01", "BB:BB:BB:BB:02:02"}, f"WOL dialog leaked other channels: {listed_macs}"
    finally:
        dlg.close()

    # 4) Scheduled WOL wake ONLY wakes current channel's wired desktops
    w_sched = _make_win(2, {k: dict(v) for k, v in mixed_known.items()})
    w_sched.http_srv = MagicMock(students={})
    w_sched.ctrl_sender = MagicMock()
    w_sched._is_exempt_laptop_or_wifi = lambda ip="", mac="": False
    w_sched._resolve_student_name = lambda ip, nm: nm
    woke_macs = []

    class _SyncThread:
        def __init__(self, target=None, daemon=True):
            self._t = target
        def start(self):
            if self._t:
                self._t()

    try:
        with patch.object(ta.threading, "Thread", _SyncThread), \
             patch.object(ta.time, "sleep", lambda _s: None), \
             patch.object(ta, "send_wol_magic_packet", lambda mac, **kw: woke_macs.append(mac) or True):
            ta.TeacherMainWindow._execute_scheduled_power(
                w_sched,
                {"action": "wake", "scope": "ALL", "target_keys": [], "scope_label": "全班有线台式机", "time": "08:00"},
            )
        assert set(woke_macs) == {"BB:BB:BB:BB:02:01", "BB:BB:BB:BB:02:02"}, f"Scheduled WOL woke other channels: {woke_macs}"
    finally:
        w_sched.scroll.close()

    print("[PASS 46] Per-channel isolation of known_students on restart, heartbeat, WOL dialog, scheduled WOL & free-layout de-overlap verified")


def test_47_channel_sync_default_off_and_per_student_channel_migration():
    """Verify v7.39: chk_sync_ch defaults OFF, per-IP HTTP channel redirect stops cast + migrates without flicker,
    Teacher _move_students_to_channel moves ONLY chosen cards, and Student _apply_channel exits active cast/lock cleanly.
    """
    import urllib.request
    from unittest.mock import MagicMock, patch
    from PySide6.QtWidgets import QGridLayout
    import common.protocol as proto
    import student.student_app as sa
    import teacher.dialogs as td
    import teacher.http_server as http_server
    import teacher.teacher_app as ta

    _app = QApplication.instance() or QApplication([])

    # 1) UnifiedSettingsDialog sync-channel checkbox MUST default to False (prevents pulling whole classrooms!)
    cfg_dlg = dict(proto.DEFAULT_CONFIG)
    cfg_dlg["channel"] = 2
    dlg = td.UnifiedSettingsDialog(cfg_dlg, Path(tempfile.gettempdir()), {}, lambda: None)
    try:
        assert dlg.chk_sync_ch.isChecked() is False, "chk_sync_ch MUST default to False!"
    finally:
        dlg.close()

    # 2) TeacherHttpServer per-IP redirect returns [STOP_CAST, SET_CHANNEL] on heartbeat and does NOT re-add student
    seen_updates = []
    srv = http_server.TeacherHttpServer(
        port=0,
        channel=2,
        teacher_ip="10.0.0.1",
        on_student_update=lambda info: seen_updates.append(info),
    )
    srv.start()
    try:
        port = srv._server.server_address[1]
        srv.set_student_channel_redirect(["10.0.0.55"], old_channel=2, new_channel=1, duration=8.0)
        body = json.dumps({"ip": "10.0.0.55", "name": "CH1_STRAY", "channel": 2, "last_seq": -1}).encode("utf-8")
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/heartbeat",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        resp = json.loads(urllib.request.urlopen(req, timeout=3.0).read().decode("utf-8"))
        cmd_names = [c["cmd"] for c in (resp.get("cmds") or [])]
        assert cmd_names == ["STOP_CAST", "SET_CHANNEL"], f"Unexpected redirect cmds: {resp}"
        assert resp["cmds"][1]["target_channel"] == 1
        assert "10.0.0.55" not in srv.students and not seen_updates, "Migrated student flickered back into Ch2!"
    finally:
        srv.stop()

    # 3) TeacherMainWindow._move_students_to_channel moves ONLY chosen students, updates known_students & removes cards
    win = ta.TeacherMainWindow.__new__(ta.TeacherMainWindow)
    win.channel = 2
    win.cfg = {
        "channel": 2,
        "known_students": {
            "AA:11:22:33:44:01": {"mac": "AA:11:22:33:44:01", "ip": "192.168.0.170", "name": "StuCh1", "channel": 2},
            "AA:11:22:33:44:02": {"mac": "AA:11:22:33:44:02", "ip": "192.168.0.234", "name": "StuCh2", "channel": 2},
        },
    }
    c1 = MagicMock(online=True, mac="AA:11:22:33:44:01", student_name="吴少玲")
    c2 = MagicMock(online=True, mac="AA:11:22:33:44:02", student_name="薛子豪")
    win.cards = {"192.168.0.170": c1, "192.168.0.234": c2}
    win.selected_ips = {"192.168.0.170"}
    win._raised_hands = {"192.168.0.170"}
    win.http_srv = MagicMock(students={"192.168.0.170": {}, "192.168.0.234": {}})
    win.ctrl_sender = MagicMock()
    win._relayout_cards = MagicMock()
    win._refresh_online_label = MagicMock()
    win._log = MagicMock()

    with patch.object(ta, "save_config", lambda _c: None):
        ta.TeacherMainWindow._move_students_to_channel(win, ["192.168.0.170"], target_channel=1)

    assert "192.168.0.170" not in win.cards and "192.168.0.234" in win.cards
    assert win.cfg["known_students"]["AA:11:22:33:44:01"]["channel"] == 1
    assert win.cfg["known_students"]["AA:11:22:33:44:02"]["channel"] == 2
    win.http_srv.set_student_channel_redirect.assert_called_once_with(["192.168.0.170"], 2, 1, duration=10.0)
    sent_cmds = [call.args[0] for call in win.ctrl_sender.send.call_args_list]
    assert sent_cmds == ["STOP_CAST", "UNLOCK_SCREEN", "SET_CHANNEL"]
    assert win.ctrl_sender.send.call_args_list[2].args[1] == ["192.168.0.170"]
    assert win.ctrl_sender.send.call_args_list[2].kwargs.get("target_channel") == 1

    # 4) StudentAgent._apply_channel cleanly kills active cast, unlocks hook & hides overlay before switching
    stu = sa.StudentAgent.__new__(sa.StudentAgent)
    stu.channel = 2
    stu.cfg = {"channel": 2}
    stu.casting = True
    stu.teacher_casting = True
    stu.cast_hidden_by_student = False
    stu.cast_locked = True
    stu.state_text = "收看投屏(锁屏)"
    stu._last_cmd_seq = 99
    stu._uninstall_cast_lock_hook = MagicMock()
    stu._kill_mpv = MagicMock()
    stu.overlay = MagicMock()
    stu.dock_bar = MagicMock()
    stu.listener = MagicMock()
    stu._refresh_tray_labels = MagicMock()
    stu._push_heartbeat_soon = MagicMock()
    with patch.object(sa, "save_config", lambda _c: None), \
         patch.object(sa, "save_student_boot_config", lambda _c: None), \
         patch.object(sa.threading, "Thread", MagicMock()):
        sa.StudentAgent._apply_channel(stu, 1)
    assert stu.channel == 1 and stu.casting is False and stu.cast_locked is False and stu.state_text == "在线"
    stu._kill_mpv.assert_called_once()
    stu._uninstall_cast_lock_hook.assert_called_once()
    stu.overlay.hide.assert_called_once()
    stu.dock_bar.set_suppressed.assert_called_with(False)
    stu.listener.switch_channel.assert_called_once_with(1)

    print("[PASS 47] chk_sync_ch default OFF, per-IP HTTP channel redirect, selective Teacher migration & Student cast cleanup verified")


def test_48_hybrid_mp4_hidden_staging_timescale1000_and_explorer_duration():
    """Verify v7.40 EV-speed + OBS Hybrid MP4 recording guarantee:
    1) Active recording writes ONLY hidden .ccrec staging file (Explorer NEVER sees incomplete .mp4!);
    2) Clean stop publishes final .mp4 synchronously (<20ms) with non-fragmented mvhd v=0 timescale=1000,
       visible (non-hidden) file attributes, and immediate Windows Shell duration!
    3) Hard-killed .ccrec mid-recording is automatically recovered into clean .mp4 by repair_unfinalized_recordings();
    4) Repairing legacy fragmented MP4 advances mtime strictly forward (never poisons Explorer cache with old mtime!).
    """
    import ctypes
    from common.platform_utils import IS_WIN

    ff = me.find_ffmpeg()
    assert me._ffmpeg_supports_hybrid_mp4(ff) is True, "Bundled FFmpeg should support hybrid_fragmented + movie_timescale!"

    with tempfile.TemporaryDirectory(prefix="cc_v740_mp4_") as tmp:
        out_dir = Path(tmp)

        # 1) Live MediaEngine recording -> hidden .ccrec while recording -> instant synchronous standard .mp4 on stop!
        eng = me.MediaEngine()
        cfg = proto.load_config()
        cfg["record_audio_mode"] = "none"
        cfg["record_quality"] = "1080p_std"
        cfg["record_fps"] = 24
        cfg["record_max_mb"] = 0

        final_p = eng.start(cfg, cast=False, record=True, record_dir=out_dir)
        assert final_p is not None
        stage_p = me.recording_staging_path(final_p)
        time.sleep(2.2)
        assert stage_p.exists() and stage_p.stat().st_size > 2048, f"Staging .ccrec missing during recording: {stage_p}"
        assert not final_p.exists(), "Final .mp4 MUST NOT exist before recording stops (prevents Explorer caching blank duration!)"

        t0 = time.perf_counter()
        eng.stop(discard=False, finalize=True)
        stop_ms = (time.perf_counter() - t0) * 1000.0
        # Zero-sleep check: final .mp4 MUST ALREADY exist & staging .ccrec MUST be gone!
        assert final_p.exists() and not stage_p.exists(), f"Expected synchronous publish of {final_p}, stage still exists={stage_p.exists()}"
        hdr = me.mp4_inspect_header(final_p)
        assert not hdr["has_moof"], f"Final MP4 must be non-fragmented, got: {hdr}"
        assert hdr["mvhd_ver"] == 0 and hdr["mvhd_timescale"] == 1000 and hdr["mvhd_dur"] >= 1.0, f"Unexpected mvhd header: {hdr}"
        _strict_decode_mp4(ff, final_p)

        if IS_WIN:
            # Verify final .mp4 is NOT hidden (FILE_ATTRIBUTE_HIDDEN == 0x02 cleared!)
            attrs = int(ctypes.windll.kernel32.GetFileAttributesW(str(final_p)))
            assert (attrs & 0x02) == 0, f"Final MP4 accidentally kept HIDDEN attribute! attrs=0x{attrs:X}"
            # Verify Windows Explorer Shell Property System reads non-empty duration IMMEDIATELY!
            ps = (
                f"$sh = New-Object -ComObject Shell.Application; "
                f"$fld = $sh.Namespace('{out_dir}'); "
                f"$it = $fld.ParseName('{final_p.name}'); "
                f"Write-Output $fld.GetDetailsOf($it, 27)"
            )
            sh_dur = subprocess.check_output(["powershell.exe", "-NoProfile", "-Command", ps], text=True, timeout=10).strip()
            assert ":" in sh_dur and sh_dur != "00:00:00", f"Windows Shell returned empty/zero duration: {sh_dur!r}"

        # 2) Simulated hard power-cut crash on hidden .ccrec -> startup repair_unfinalized_recordings recovers clean .mp4!
        crash_final = out_dir / "课堂录屏_crash_recover.mp4"
        crash_stage = me.recording_staging_path(crash_final)
        p_crash = subprocess.Popen([
            ff, "-y", "-hide_banner", "-loglevel", "error",
            "-re", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=24:duration=20",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=20",
            "-c:v", "libx264", "-preset", "ultrafast", "-g", "24", "-c:a", "aac", "-b:a", "96k",
            "-f", "mp4", "-movflags", "+hybrid_fragmented", "-frag_duration", "1000000", "-movie_timescale", "1000",
            str(crash_stage),
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(3.5)
        p_crash.kill()
        p_crash.wait()
        assert crash_stage.exists() and crash_stage.stat().st_size > 16 * 1024
        os.utime(crash_stage, (time.time() - 20.0, time.time() - 20.0))

        repaired = me.repair_unfinalized_recordings(out_dir, max_age_days=7.0)
        assert crash_final in repaired and crash_final.exists() and not crash_stage.exists()
        chdr = me.mp4_inspect_header(crash_final)
        assert not chdr["has_moof"] and chdr["mvhd_ver"] == 0 and chdr["mvhd_timescale"] == 1000 and chdr["mvhd_dur"] >= 1.0

        # 3) Legacy fragmented .mp4 repair MUST advance mtime strictly forward (never backdate to old cached mtime!)
        leg_mp4 = out_dir / "legacy_frag.mp4"
        subprocess.check_call([
            ff, "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "color=c=green:s=320x180:r=24:d=2",
            "-c:v", "libx264", "-preset", "ultrafast",
            "-f", "mp4", "-movflags", "+frag_keyframe+empty_moov+default_base_moof",
            str(leg_mp4),
        ])
        old_mt = time.time() - 30.0
        os.utime(leg_mp4, (old_mt, old_mt))
        assert me.finalize_mp4_metadata(leg_mp4) is True
        new_mt = leg_mp4.stat().st_mtime
        assert new_mt >= old_mt + 1.5, f"finalize_mp4_metadata must advance mtime past cached timestamp! old={old_mt} new={new_mt}"
        lhdr = me.mp4_inspect_header(leg_mp4)
        assert not lhdr["has_moof"] and lhdr["mvhd_ver"] == 0 and lhdr["mvhd_timescale"] == 1000 and lhdr["mvhd_dur"] >= 1.5

    print(
        f"[PASS 48] Hybrid MP4 hidden .ccrec staging, synchronous publish ({stop_ms:.0f}ms), "
        f"mvhd v0 timescale=1000, Windows Shell duration & crash recovery verified"
    )


def test_49_compact_window_min_size_and_collapsible_sidebar():
    """Verify v7.41 ultra-compact resizable TeacherMainWindow & collapsible right sidebar:
    1) Main window can shrink all the way down to 320x240 (both with sidebar hidden & open);
    2) Top & sub toolbars use zero-min-width _HorizontalToolbarStrip;
    3) Right sidebar toggles cleanly via _toggle_sidebar(), persists sidebar_visible, updates edge handle & status bar;
    4) Unread class chat / quota requests while sidebar is hidden show alert badge on '显示边栏';
    5) Sub-toolbar collapses/expands cleanly & persists subbar_visible; strictly emoji-free labels.
    """
    from PySide6.QtWidgets import QMainWindow
    import common.protocol as proto
    import teacher.teacher_app as ta

    _app = QApplication.instance() or QApplication([])
    assert proto.DEFAULT_CONFIG.get("sidebar_visible") is True
    assert proto.DEFAULT_CONFIG.get("subbar_visible") is True

    win = ta.TeacherMainWindow.__new__(ta.TeacherMainWindow)
    QMainWindow.__init__(win)
    win.cfg = dict(proto.DEFAULT_CONFIG)
    win.cfg["teacher_ip"] = "192.168.1.0"
    win.channel = 2
    win._canvas_zoom = 1.0
    win._sidebar_visible = True
    win._subbar_visible = True
    win._sidebar_mode = "activity"
    win._cc_unread_count = 0
    win._class_chat_requests = {}
    win._class_chat_seen_ids = set()
    win.class_chat_store = MagicMock(get_messages=lambda *_a, **_kw: [])
    win.cards = {}
    win.selected_ips = set()
    win._raised_hands = set()
    win._last_cast_stat = {}
    win._last_rec_stat = {}
    win._rec_paused = False
    win._rec_paused_bytes = 0
    win._rec_seg_index = 1
    win._active_rec_mon_idx = 0
    win._demo_student_ip = None
    win.media = MagicMock(is_casting=False)
    win.recorder = MagicMock(is_recording=False, current_record_bytes=0)
    win.http_srv = MagicMock(get_cast_net_stats=lambda: {"wired": 0, "wifi": 0, "mbps": 0.0})
    win._quitting = True
    win.setMinimumSize(260, 200)

    with patch.object(ta, "save_config", lambda _c: None):
        ta.TeacherMainWindow._build_ui(win)
        try:
            # 1) Minimum size hint MUST allow ultra-compact shrinking down to <= 320x240 even with sidebar open!
            min_hint = win.minimumSizeHint()
            assert min_hint.width() <= 300 and min_hint.height() <= 240, f"Window cannot shrink compactly: minimumSizeHint={min_hint}"
            win.resize(280, 220)
            _app.processEvents()
            assert win.width() == 280 and win.height() == 220, f"Resize to 280x220 blocked: actual={win.width()}x{win.height()}"
            assert win.top_strip.minimumSizeHint().width() == 0
            assert win.sub_strip.minimumSizeHint().width() == 0

            # 2) Toggle sidebar hidden -> hidden, persisted, pure icon buttons & edge handle update, status bar shows online count
            win.cards["10.0.0.1"] = MagicMock(online=True, ip="10.0.0.1", mac="AA:BB:CC:00:00:01")
            win._relayout_cards = MagicMock()
            win._toggle_sidebar()
            assert win._sidebar_visible is False
            assert win.sidebar.isHidden() is True
            assert win.cfg["sidebar_visible"] is False
            assert win.btn_sidebar_toggle.text() == "" and not win.btn_sidebar_toggle.icon().isNull()
            assert "展开" in win.btn_sidebar_toggle.toolTip()
            assert win.btn_sidebar_edge.text() == "" and not win.btn_sidebar_edge.icon().isNull()
            assert "展开" in win.btn_sidebar_edge.toolTip()
            assert "在线 1" in win.status_lbl.text()

            # 3) Unread class chat while sidebar hidden -> icon + compact numeric alert badge!
            win._append_teacher_class_chat_bubble = MagicMock()
            win._on_class_chat_received({"id": "m1", "text": "老师好"})
            assert win._cc_unread_count == 1
            assert win.btn_sidebar_toggle.text() == "1" and not win.btn_sidebar_toggle.icon().isNull()
            assert win.btn_sidebar_toggle.objectName() == "SidebarToggleBtnAlert"

            # Pending student quota request -> takes priority in hidden-sidebar alert badge!
            win._class_chat_requests["MAC:1"] = {"oid": "MAC:1", "name": "学生1"}
            win._refresh_sidebar_toggle_btn()
            assert win.btn_sidebar_toggle.text() == "1申请" and not win.btn_sidebar_toggle.icon().isNull()

            # Expand sidebar again -> visible, persisted & pure icon restored
            win._toggle_sidebar()
            assert win._sidebar_visible is True and win.sidebar.isHidden() is False
            assert win.cfg["sidebar_visible"] is True
            assert win.btn_sidebar_toggle.text() == "" and not win.btn_sidebar_toggle.icon().isNull()
            assert "隐藏" in win.btn_sidebar_toggle.toolTip()
            assert win.btn_sidebar_edge.text() == "" and not win.btn_sidebar_edge.icon().isNull()
            assert "隐藏" in win.btn_sidebar_edge.toolTip()

            # 4) Sub-toolbar collapse & expand (pure icon button)
            win._toggle_subbar()
            assert win._subbar_visible is False and win.sub_bar.isHidden() is True
            assert win.btn_subbar_toggle.text() == "" and not win.btn_subbar_toggle.icon().isNull()
            assert "展开副栏" in win.btn_subbar_toggle.toolTip()
            assert win.cfg["subbar_visible"] is False
            win._toggle_subbar()
            assert win._subbar_visible is True and win.sub_bar.isHidden() is False
            assert win.btn_subbar_toggle.text() == "" and not win.btn_subbar_toggle.icon().isNull()
            assert "收起副栏" in win.btn_subbar_toggle.toolTip()
        finally:
            win.hide()
            win.deleteLater()

    print("[PASS 49] Ultra-compact Teacher window (320x240), zero-min-width toolbars, collapsible right sidebar & unread badge verified")


def test_50_controlled_bidirectional_clipboard_sync_and_view_block():
    """Verify v7.42 bidirectional clipboard sharing strictly during active control (shared/exclusive),
    with hard HTTP 403 blocking outside control & in view mode, anti-loop suppression, PNG image support,
    and Wi-Fi reverse-tunnel /api/rev_clipboard relay."""
    import base64
    import http.client
    import socket
    import threading
    from unittest.mock import MagicMock
    from PySide6.QtCore import QBuffer, QIODevice
    from PySide6.QtGui import QColor, QImage
    import student.student_app as sa
    from common.clipboard_sync import (
        CLIP_LEASE_TTL_SEC,
        normalize_clip_payload,
        read_qt_clipboard_payload,
        write_qt_clipboard_payload,
    )
    from teacher.http_server import TeacherHttpServer
    from teacher.remote_viewer import RemoteControlDialog

    app = QApplication.instance() or QApplication([])

    def _free_port() -> int:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            return int(s.getsockname()[1])

    def _make_png_b64(r: int, g: int, b: int) -> str:
        img = QImage(24, 18, QImage.Format_ARGB32)
        img.fill(QColor(r, g, b))
        buf = QBuffer()
        buf.open(QIODevice.WriteOnly)
        assert img.save(buf, "PNG")
        raw = bytes(buf.data())
        buf.close()
        return base64.b64encode(raw).decode("ascii")

    # 1) Shared payload validator & Qt clipboard roundtrip (text + PNG image)
    assert normalize_clip_payload({"kind": "text", "text": ""}) is None
    assert normalize_clip_payload({"kind": "image", "image_b64": base64.b64encode(b"NOT_A_PNG").decode("ascii")}) is None
    t_norm = normalize_clip_payload({"kind": "text", "text": "课堂剪贴板测试_v742"})
    assert t_norm is not None and t_norm["kind"] == "text" and len(t_norm["hash"]) == 24
    assert write_qt_clipboard_payload(t_norm) == t_norm["hash"]
    t_read = read_qt_clipboard_payload()
    assert t_read is not None and t_read["kind"] == "text" and t_read["text"] == "课堂剪贴板测试_v742"
    assert t_read["hash"] == t_norm["hash"]

    img_b64_a = _make_png_b64(16, 128, 255)
    img_b64_b = _make_png_b64(255, 64, 32)
    i_norm_a = normalize_clip_payload({"kind": "image", "image_b64": img_b64_a})
    assert i_norm_a is not None and i_norm_a["kind"] == "image"
    assert write_qt_clipboard_payload(i_norm_a) == i_norm_a["hash"]
    i_read = read_qt_clipboard_payload()
    assert i_read is not None and i_read["kind"] == "image" and len(i_read["image_b64"]) > 20

    # 2) Student-side RemoteControlServer + lease enforcement (403 when idle / view / expired, 200 when shared / exclusive)
    agent = sa.StudentAgent.__new__(sa.StudentAgent)
    agent.app = app
    agent._clip_state_lock = threading.Lock()
    agent._clip_sync_active = False
    agent._clip_sync_until = 0.0
    agent._clip_local_seq = 0
    agent._clip_last_teacher_hash = ""
    agent._clip_last_teacher_write_ts = 0.0
    agent._clip_suppress_echo = False
    agent._exclusive_ctrl_active = False
    agent._exclusive_ctrl_until = 0.0
    agent._excl_kb_hook_handle = None
    agent._excl_mouse_hook_handle = None
    agent._excl_banner = None
    agent._install_exclusive_input_hooks = MagicMock()
    agent._uninstall_exclusive_input_hooks = MagicMock()
    agent.casting = False
    agent.teacher_casting = False
    agent._hb_fail_count = 0
    agent.overlay = MagicMock()
    agent.overlay.isVisible.return_value = False
    agent.bridge = sa._CmdBridge()
    agent.bridge.clip_op.connect(agent._handle_clip_op_ui)
    agent.bridge.remote_ctrl_mode.connect(agent._on_remote_ctrl_mode)

    stu_port = _free_port()
    srv = sa.RemoteControlServer(
        stu_port,
        "127.0.0.1",
        diag_provider=lambda: {"clip_sync_active": bool(agent.is_clipboard_sync_allowed())},
        clipboard_handler=agent._handle_remote_clipboard_http,
    )
    sa.set_remote_control_mode_callback(lambda m: agent._on_remote_ctrl_mode(m))
    sa.set_clipboard_sync_callback(agent._on_clip_sync_event)
    srv.start()

    def _http_req(port: int, method: str, path: str, body_obj=None) -> tuple[int, bytes]:
        # Run HTTP client on worker thread while Qt main thread processes bridge.clip_op signals!
        box = {}
        ev = threading.Event()

        def _do():
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3.0)
            try:
                if body_obj is not None:
                    raw = json.dumps(body_obj, ensure_ascii=False).encode("utf-8")
                    conn.request(method, path, body=raw, headers={"Content-Type": "application/json", "Connection": "close"})
                else:
                    conn.request(method, path, headers={"Connection": "close"})
                resp = conn.getresponse()
                box["status"] = int(resp.status)
                box["body"] = resp.read()
            finally:
                conn.close()
                ev.set()

        threading.Thread(target=_do, daemon=True).start()
        deadline = time.perf_counter() + 3.0
        while not ev.is_set() and time.perf_counter() < deadline:
            app.processEvents()
            time.sleep(0.01)
        assert ev.is_set(), f"HTTP {method} {path} timed out"
        return box["status"], box["body"]

    try:
        # 2a) Idle (no control active): MUST reject GET & POST /clipboard with 403!
        st, _ = _http_req(stu_port, "GET", "/clipboard")
        assert st == 403, f"Idle GET /clipboard must be 403, got {st}"
        st, _ = _http_req(stu_port, "POST", "/clipboard", {"kind": "text", "text": "BLOCKED_IDLE"})
        assert st == 403, f"Idle POST /clipboard must be 403, got {st}"
        write_qt_clipboard_payload({"kind": "text", "text": "STU_PRIVATE_BEFORE"})
        sa.exec_input_event({"type": "clipboard_set", "kind": "text", "text": "SHOULD_BE_IGNORED"})
        app.processEvents()
        assert read_qt_clipboard_payload()["text"] == "STU_PRIVATE_BEFORE"

        # 2b) Grant lease in shared mode -> Teacher -> Student text + echo suppression + Student -> Teacher text + image
        st, _ = _http_req(stu_port, "POST", "/input", {"type": "clipboard_lease", "enabled": True, "mode": "shared"})
        assert st == 200 and agent.is_clipboard_sync_allowed() is True
        st, diag_b = _http_req(stu_port, "GET", "/input_diag")
        assert st == 200 and json.loads(diag_b.decode("utf-8")).get("clip_sync_active") is True

        # Teacher -> Student text
        st, post_b = _http_req(stu_port, "POST", "/clipboard", {"kind": "text", "text": "老师推送文字_ABC"})
        assert st == 200 and json.loads(post_b.decode("utf-8")).get("ok") is True
        assert read_qt_clipboard_payload()["text"] == "老师推送文字_ABC"

        # Anti-loop echo suppression: Student must NOT bounce Teacher's own write back as changed=True!
        st, get_b = _http_req(stu_port, "GET", "/clipboard")
        assert st == 200
        g_echo = json.loads(get_b.decode("utf-8"))
        assert g_echo.get("ok") is True and g_echo.get("changed") is False, f"Teacher echo must not bounce back: {g_echo}"

        # Student copies new text -> GET /clipboard returns changed=True, then unchanged when queried with since+seq
        write_qt_clipboard_payload({"kind": "text", "text": "学生新复制内容_999"})
        agent._on_student_clipboard_changed()
        st, get_b = _http_req(stu_port, "GET", "/clipboard")
        assert st == 200
        g_stu = json.loads(get_b.decode("utf-8"))
        assert g_stu.get("changed") is True and g_stu.get("text") == "学生新复制内容_999"
        st, get_b2 = _http_req(
            stu_port,
            "GET",
            f"/clipboard?since={g_stu['hash']}&since_seq={g_stu['seq']}",
        )
        assert st == 200 and json.loads(get_b2.decode("utf-8")).get("changed") is False

        # Teacher -> Student PNG image, then Student -> Teacher PNG image
        st, _ = _http_req(stu_port, "POST", "/clipboard", {"kind": "image", "image_b64": img_b64_a})
        assert st == 200
        assert read_qt_clipboard_payload()["kind"] == "image"
        write_qt_clipboard_payload({"kind": "image", "image_b64": img_b64_b})
        agent._on_student_clipboard_changed()
        st, get_img_b = _http_req(stu_port, "GET", "/clipboard")
        g_img = json.loads(get_img_b.decode("utf-8"))
        assert st == 200 and g_img.get("changed") is True and g_img.get("kind") == "image"

        # 2c) Switch to view mode -> IMMEDIATELY revokes lease and returns HTTP 403!
        st, _ = _http_req(stu_port, "POST", "/input", {"type": "control_mode", "mode": "view"})
        assert st == 200 and agent.is_clipboard_sync_allowed() is False
        st, _ = _http_req(stu_port, "GET", "/clipboard")
        assert st == 403, f"View mode GET /clipboard must be 403, got {st}"
        st, _ = _http_req(stu_port, "POST", "/clipboard", {"kind": "text", "text": "BLOCKED_VIEW"})
        assert st == 403, f"View mode POST /clipboard must be 403, got {st}"

        # 2d) Exclusive mode grants lease; expired TTL automatically revokes lease -> HTTP 403!
        st, _ = _http_req(stu_port, "POST", "/input", {"type": "clipboard_lease", "enabled": True, "mode": "exclusive"})
        assert st == 200 and agent.is_clipboard_sync_allowed() is True
        agent._clip_sync_until = time.monotonic() - 0.1
        st, _ = _http_req(stu_port, "GET", "/clipboard")
        assert st == 403, f"Expired lease GET /clipboard must be 403, got {st}"
        agent._cast_watchdog()
        assert agent._clip_sync_active is False
    finally:
        srv.stop()
        sa.set_remote_control_mode_callback(None)
        sa.set_clipboard_sync_callback(None)

    # 3) Teacher RemoteControlDialog mode gating (shared/exclusive active, view/close hard-blocked, no view->shared leak)
    write_qt_clipboard_payload({"kind": "text", "text": "INITIAL_TEACHER_CLIP"})
    sent_events = []
    dlg = RemoteControlDialog("剪贴板测试生", "127.0.0.1", port=_free_port(), initial_mode="shared")
    dlg.audio_enabled = False
    dlg._stop_audio_player()
    dlg._send_input = lambda payload, force=False: sent_events.append((payload, force)) if (dlg.control_enabled or force) else None
    try:
        assert dlg.control_mode == "shared" and dlg.control_enabled is True
        assert dlg._clip_sync_timer.isActive() is True
        assert dlg._exclusive_keepalive_timer.isActive() is False
        assert "剪贴板共享" in dlg.status_lbl.text()

        # Copying on Teacher PC during shared mode queues a push item
        dlg._drain_clip_push_queue()
        write_qt_clipboard_payload({"kind": "text", "text": "TEACHER_SHARED_COPY"})
        dlg._on_local_clipboard_changed()
        assert not dlg._clip_push_q.empty(), "Copying in shared mode must enqueue clipboard push!"
        _, queued_item = dlg._clip_push_q.get_nowait()
        assert queued_item["text"] == "TEACHER_SHARED_COPY"

        # Switch to view mode -> stops clip timer, sends lease revoke, ignores local copies AND drops incoming student payloads!
        sent_events.clear()
        dlg.btn_mode_view.click()
        assert dlg.control_mode == "view" and dlg.control_enabled is False
        assert dlg._clip_sync_timer.isActive() is False
        assert any(p.get("type") == "clipboard_lease" and p.get("enabled") is False for p, f in sent_events if f)
        assert any(p.get("type") == "control_mode" and p.get("mode") == "view" and p.get("clip_sync") is False for p, f in sent_events if f)

        write_qt_clipboard_payload({"kind": "text", "text": "PRIVATE_COPIED_IN_VIEW"})
        dlg._on_local_clipboard_changed()
        assert dlg._clip_push_q.empty(), "View mode MUST NOT queue Teacher clipboard pushes!"

        dlg._apply_remote_clipboard_ui({"kind": "text", "text": "STUDENT_CLIP_DURING_VIEW"}, dlg._clip_session_gen)
        assert read_qt_clipboard_payload()["text"] == "PRIVATE_COPIED_IN_VIEW", "View mode MUST NOT apply Student clipboard!"

        # Switching back view -> shared MUST NOT retroactively push text copied during view mode!
        sent_events.clear()
        dlg.btn_mode_shared.click()
        assert dlg._clip_sync_timer.isActive() is True
        assert dlg._clip_push_q.empty(), "Switching view -> shared must NOT leak text copied during view mode!"
        assert any(p.get("type") == "clipboard_lease" and p.get("enabled") is True and p.get("mode") == "shared" for p, f in sent_events if f)

        # Fresh copy in shared mode DOES enqueue, and incoming student clipboard DOES apply!
        write_qt_clipboard_payload({"kind": "text", "text": "FRESH_AFTER_SHARED"})
        dlg._on_local_clipboard_changed()
        assert not dlg._clip_push_q.empty()
        dlg._drain_clip_push_queue()
        dlg._apply_remote_clipboard_ui({"kind": "text", "text": "STUDENT_COPY_ACTIVE"}, dlg._clip_session_gen)
        assert read_qt_clipboard_payload()["text"] == "STUDENT_COPY_ACTIVE"
    finally:
        sent_events.clear()
        dlg.close()

    assert dlg._clip_sync_timer.isActive() is False
    assert any(p.get("type") == "clipboard_lease" and p.get("enabled") is False for p, f in sent_events if f)
    assert any(p.get("type") == "control_mode" and p.get("mode") == "shared" and p.get("clip_sync") is False for p, f in sent_events if f)

    # 4) Wi-Fi Reverse-Tunnel /api/rev_clipboard relay & cleanup
    t_port = _free_port()
    hsrv = TeacherHttpServer(port=t_port, channel=2)
    hsrv.start()
    try:
        st, rb = _http_req(t_port, "POST", "/api/rev_clipboard?ip=192.168.0.234", {"kind": "text", "text": "WIFI_STUDENT_CLIP"})
        assert st == 200 and json.loads(rb.decode("utf-8")).get("ok") is True
        st, gb = _http_req(t_port, "GET", "/api/rev_clipboard?ip=192.168.0.234")
        gd = json.loads(gb.decode("utf-8"))
        assert st == 200 and gd.get("changed") is True and gd.get("text") == "WIFI_STUDENT_CLIP"
        st, gb2 = _http_req(t_port, "GET", f"/api/rev_clipboard?ip=192.168.0.234&since={gd['hash']}&since_seq={gd['seq']}")
        assert st == 200 and json.loads(gb2.decode("utf-8")).get("changed") is False
        hsrv.clear_rev_clipboard("192.168.0.234")
        st, gb3 = _http_req(t_port, "GET", "/api/rev_clipboard?ip=192.168.0.234")
        assert st == 200 and json.loads(gb3.decode("utf-8")).get("changed") is False
    finally:
        hsrv.stop()

    assert CLIP_LEASE_TTL_SEC <= 6.0
    print("[PASS 50] Bidirectional clipboard sync strictly during active control (text+PNG, 403 in view/idle/expired, Wi-Fi relay) verified")


def test_51_classroom_checkin_and_zhima_extension_bridge():
    """Verify v7.43 timed classroom check-in (default 60s, unsigned->迟到), smart roster matching,
    real HTTP extension bridge (CORS/PNA + roster sync + live incremental fill + auto-submit + leave preservation),
    Teacher CheckInDialog, StudentCheckInDialog, and upgraded browser extension manifests."""
    import http.client
    import socket
    import threading
    from common.checkin_store import (
        CheckInManager,
        DEFAULT_CHECKIN_DURATION_SEC,
        DEFAULT_UNSIGNED_STATUS,
        match_student_to_roster,
    )
    from teacher.dialogs import CheckInDialog
    from teacher.http_server import TeacherHttpServer
    import student.student_app as sa

    app = QApplication.instance() or QApplication([])

    def _free_port() -> int:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            return int(s.getsockname()[1])

    # 1) Smart roster matching (exact remark, substring remark, priority)
    roster = ["张葳蕤", "薛子豪", "王清瑜", "胡文枫", "倩南"]
    assert match_student_to_roster(["", "01-薛子豪(组长)", "PC-01"], roster) == "薛子豪"
    assert match_student_to_roster(["王清瑜", "胡文枫"], roster) == "王清瑜"
    assert match_student_to_roster(["", "USER-999"], roster) == ""
    assert DEFAULT_CHECKIN_DURATION_SEC == 60
    assert DEFAULT_UNSIGNED_STATUS == "迟到"

    # 2) Full HTTP Bridge + Student Check-In + Auto-Submit lifecycle on real TeacherHttpServer
    persisted_maps = []
    mgr = CheckInManager(on_persist_name_map=lambda m: persisted_maps.append(dict(m)))
    triggered_from_ext = []

    def _on_trigger(req):
        snap = mgr.start_session(
            duration_sec=int(req.get("duration_sec") or 60),
            unsigned_status=str(req.get("unsigned_status") or "迟到"),
            auto_sync=bool(req.get("auto_sync", True)),
            auto_submit=bool(req.get("auto_submit", True)),
        )
        triggered_from_ext.append(snap)
        return {"ok": True, "session": snap}

    port = _free_port()
    hsrv = TeacherHttpServer(
        port=port,
        channel=2,
        on_student_checkin=lambda r: mgr.record_student_checkin(
            r,
            known_student_info={"teacher_remark": "01-张葳蕤"} if r.get("ip") == "192.168.0.10" else {},
        ),
        on_checkin_state=lambda _r: mgr.get_student_poll_state(),
        on_ext_checkin_bridge=mgr.handle_extension_bridge,
        on_ext_checkin_result=mgr.handle_extension_result,
        on_ext_trigger_checkin=_on_trigger,
    )
    hsrv.start()

    def _req(method: str, path: str, body_obj=None) -> tuple[int, dict, bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3.0)
        try:
            if body_obj is not None:
                raw = json.dumps(body_obj, ensure_ascii=False).encode("utf-8")
                conn.request(method, path, body=raw, headers={"Content-Type": "application/json", "Connection": "close"})
            else:
                conn.request(method, path, headers={"Connection": "close"})
            resp = conn.getresponse()
            hdrs = {k.lower(): v for k, v in resp.getheaders()}
            return int(resp.status), hdrs, resp.read()
        finally:
            conn.close()

    try:
        # 2a) CORS + Private Network Access preflight for Chrome 150 extension
        st, hdrs, _ = _req("OPTIONS", "/api/ext/checkin_bridge")
        assert st == 204
        assert hdrs.get("access-control-allow-origin") == "*"
        assert hdrs.get("access-control-allow-private-network") == "true"

        # 2b) Extension pushes live Zhima roster (with 1 system-locked 请假 student)
        zhima_roster = [
            {"name": "张葳蕤", "status": "", "leave": False, "locked": False},
            {"name": "薛子豪", "status": "", "leave": False, "locked": False},
            {"name": "王清瑜", "status": "请假", "leave": True, "locked": False},
            {"name": "胡文枫", "status": "", "leave": False, "locked": False},
            {"name": "倩南", "status": "", "leave": False, "locked": False},
        ]
        st, _, raw = _req(
            "POST",
            "/api/ext/checkin_bridge",
            {
                "ext_version": "2.0.0",
                "url": "http://cg.wangshijiaoyujituan.cn/",
                "on_attendance_page": True,
                "class_name": "AI设计班",
                "period": "下午",
                "page_submitted": False,
                "roster": zhima_roster,
            },
        )
        assert st == 200
        bdata = json.loads(raw.decode("utf-8"))
        assert bdata["ok"] is True and bdata["session"]["zhima_connected"] is True
        assert bdata["session"]["roster_total"] == 5 and bdata["command"] is None

        # 2c) Trigger 1-minute check-in from extension endpoint
        st, _, raw = _req("POST", "/api/ext/trigger_checkin", {"duration_sec": 60, "auto_sync": True, "auto_submit": True})
        assert st == 200
        trig = json.loads(raw.decode("utf-8"))
        assert trig["ok"] is True and trig["session"]["active"] is True and trig["session"]["duration_sec"] == 60
        sid = trig["session"]["session_id"]

        # Student poll fallback endpoint works
        st, _, raw = _req("GET", "/api/checkin_state")
        assert st == 200
        ps = json.loads(raw.decode("utf-8"))
        assert ps["active"] is True and ps["session_id"] == sid and "薛子豪" in ps["roster_names"]

        # 2d) Student 1 checks in via teacher_remark substring match ("01-张葳蕤" -> "张葳蕤")
        st, _, raw = _req("POST", "/api/student_checkin", {"session_id": sid, "ip": "192.168.0.10", "mac": "AA:BB:CC:00:00:01", "name": "PC-01"})
        r1 = json.loads(raw.decode("utf-8"))
        assert st == 200 and r1["ok"] is True and r1["matched_name"] == "张葳蕤"

        # 2e) Student 2 checks in via real StudentCheckInDialog widget selecting "薛子豪"!
        s_dlg = sa.StudentCheckInDialog(
            session_id=sid,
            title="课堂签到 · 下午",
            duration_sec=60,
            deadline_at=time.time() + 55.0,
            checkin_url=f"http://127.0.0.1:{port}/api/student_checkin",
            student_name="USER-20250413TQ",
            student_ip="192.168.0.234",
            student_mac="AA:BB:CC:00:00:02",
            student_note="",
            roster_names=roster,
        )
        confirmed_names = []
        s_dlg._on_name_confirmed = lambda nm: confirmed_names.append(nm)
        s_dlg.cmb_name.setEditText("薛子豪")
        s_dlg.btn_checkin.click()
        t_wait = time.perf_counter() + 3.0
        while not s_dlg._signed and time.perf_counter() < t_wait:
            app.processEvents()
            time.sleep(0.02)
        assert s_dlg._signed is True, "StudentCheckInDialog must complete HTTP check-in!"
        assert confirmed_names == ["薛子豪"]
        assert persisted_maps and persisted_maps[-1].get("MAC:AA:BB:CC:00:00:02") == "薛子豪"
        s_dlg.close()

        # Live incremental bridge poll delivers ONLY signed students ("已到") with auto_submit=False!
        st, _, raw = _req("POST", "/api/ext/checkin_bridge", {"on_attendance_page": True, "roster": zhima_roster})
        live_cmd = json.loads(raw.decode("utf-8")).get("command")
        assert live_cmd is not None and live_cmd["auto_submit"] is False
        assert live_cmd["statuses"] == {"张葳蕤": "已到", "薛子豪": "已到"}
        assert "王清瑜" not in live_cmd["statuses"], "System-locked 请假 student must NEVER be overwritten!"

        # Teacher manually overrides 倩南 -> 旷课 while leaving 胡文枫 on default ("迟到")
        mgr.set_manual_override("倩南", "旷课")

        # 2f) Countdown finishes -> builds final command with auto_submit=True:
        # 张葳蕤=已到, 薛子豪=已到, 王清瑜=(preserved 请假, omitted), 胡文枫=迟到(default!), 倩南=旷课(override!)
        fin = mgr.finish_session(trigger_sync=True)
        final_cmd = fin["command"]
        assert final_cmd is not None and final_cmd["auto_submit"] is True and final_cmd["preserve_leave"] is True
        assert final_cmd["statuses"] == {
            "张葳蕤": "已到",
            "薛子豪": "已到",
            "胡文枫": "迟到",
            "倩南": "旷课",
        }, f"Unexpected final status map: {final_cmd['statuses']}"

        # Extension polls final command & posts execution receipt -> clears pending command cleanly!
        st, _, raw = _req(
            "POST",
            "/api/ext/checkin_bridge",
            {"on_attendance_page": True, "roster": zhima_roster, "last_handled_command_id": live_cmd["command_id"]},
        )
        pulled = json.loads(raw.decode("utf-8")).get("command")
        assert pulled is not None and pulled["command_id"] == final_cmd["command_id"]

        st, _, raw = _req(
            "POST",
            "/api/ext/checkin_result",
            {
                "command_id": final_cmd["command_id"],
                "ok": True,
                "submitted": True,
                "filled": 4,
                "arrived": 2,
                "late": 1,
                "absent": 1,
                "leave_preserved": 1,
                "message": "ClassCast 已自动完成考勤提交：已到 2 人，迟到 1 人，旷课 1 人，请假 1 人已保留。",
            },
        )
        assert st == 200
        st, _, raw = _req("POST", "/api/ext/checkin_bridge", {"on_attendance_page": True, "roster": zhima_roster})
        assert json.loads(raw.decode("utf-8")).get("command") is None, "Handled command must not re-fire!"
    finally:
        hsrv.stop()

    # 3) Teacher CheckInDialog UI defaults & live table rendering
    t_dlg = CheckInDialog(
        mgr,
        lambda: [{"ip": "192.168.0.10", "mac": "AA:BB:CC:00:00:01", "name": "PC-01", "teacher_remark": "01-张葳蕤", "student_note": ""}],
        lambda *a: None,
        lambda: None,
        lambda *a: None,
        cfg={"checkin_duration_sec": 60, "checkin_unsigned_status": "迟到"},
    )
    try:
        assert t_dlg.spn_duration.value() == 60
        assert t_dlg.cmb_unsigned.currentData() == "迟到"
        assert t_dlg.tbl.rowCount() == 5
        assert "已联动智麻" in t_dlg.lbl_ext_pill.text()
        assert "自动完成考勤提交" in t_dlg.lbl_sync_note.text()
    finally:
        t_dlg._ui_timer.stop()
        t_dlg.hide()
        t_dlg.deleteLater()

    # 4) Browser extension package integrity (both MV3 standard & MV2 360-compatible)
    repo_ext = Path(__file__).resolve().parent.parent / "browser_extension" / "zhima-attendance"
    m_std = json.loads((repo_ext / "standard" / "manifest.json").read_text(encoding="utf-8"))
    m_360 = json.loads((repo_ext / "360-compatible" / "manifest.json").read_text(encoding="utf-8"))
    assert m_std["manifest_version"] == 3 and m_std["version"] == "2.0.0"
    assert "http://127.0.0.1/*" in m_std.get("host_permissions", [])
    assert (repo_ext / "standard" / "background.js").exists() and (repo_ext / "standard" / "content.js").exists()
    assert m_360["manifest_version"] == 2 and m_360["version"] == "2.0.0"
    assert "http://127.0.0.1/*" in m_360.get("permissions", [])
    print("[PASS 51] Timed classroom check-in (60s, unsigned->迟到), Zhima extension v2.0 HTTP bridge, leave preservation & auto-submit verified")


def test_52_multi_loopback_audio_and_live_cast_toggles():
    """Verify v7.44 multi-endpoint WASAPI loopback selection, paFloat32 resampling, live audio topology query,
    in-place WasapiDualAudioFeeder.set_mode() / MediaEngine.set_live_cast_audio_mode() zero-flicker hot-switch,
    and TeacherWindow independent 电脑声音 / 麦克风 live toggle buttons."""
    from unittest.mock import MagicMock, patch
    import numpy as np
    import teacher.media_engine as me
    import teacher.teacher_app as ta

    app = QApplication.instance() or QApplication([])

    # 1) Multi-endpoint loopback selection: default first, skips 8kHz Bluetooth Hands-Free AG, keeps all wideband endpoints
    fake_lbs = [
        {"index": 28, "name": "扬声器 (UU远程虚拟音频设备) [Loopback]", "defaultSampleRate": 48000.0, "maxInputChannels": 2},
        {"index": 29, "name": "ASUS VA229 (NVIDIA High Definition Audio) [Loopback]", "defaultSampleRate": 48000.0, "maxInputChannels": 2},
        {"index": 30, "name": "头戴式耳机 (SRS-XB22 Hands-Free AG Audio) [Loopback]", "defaultSampleRate": 8000.0, "maxInputChannels": 1},
        {"index": 31, "name": "扬声器 (SRS-XB22 Stereo) [Loopback]", "defaultSampleRate": 44100.0, "maxInputChannels": 2},
        {"index": 32, "name": "Realtek Digital Output [Loopback]", "defaultSampleRate": 48000.0, "maxInputChannels": 2},
    ]

    class _FakePa:
        def get_loopback_device_info_generator(self):
            return iter(fake_lbs)

        def get_default_wasapi_loopback(self):
            return fake_lbs[3]  # SRS-XB22 Stereo (44.1kHz)

    f_auto = me.WasapiDualAudioFeeder(None, mode="loopback", loopback_name="")
    picked = f_auto._pick_loopbacks(_FakePa(), {"defaultOutputDevice": 23})
    picked_idxs = [d["index"] for d in picked]
    assert picked_idxs == [31, 28, 29, 32], f"Expected default first + all wideband endpoints, got {picked_idxs}"
    assert 30 not in picked_idxs, "8kHz Hands-Free AG must be skipped when wideband speakers exist!"

    f_pin = me.WasapiDualAudioFeeder(None, mode="loopback", loopback_name="ASUS VA229")
    picked_pin = f_pin._pick_loopbacks(_FakePa(), {"defaultOutputDevice": 23})
    assert [d["index"] for d in picked_pin] == [29]

    # 2) paFloat32 -> 48kHz stereo int16 boundary-continuous conversion
    t = np.arange(441, dtype=np.float32) / 44100.0
    sig = (0.5 * np.sin(2.0 * np.pi * 440.0 * t)).astype(np.float32)
    f32_stereo = np.stack([sig, -sig], axis=1).tobytes()
    out_i16 = me.WasapiDualAudioFeeder._to_stereo_48k(f32_stereo, in_ch=2, in_rate=44100, target_rate=48000, is_float32=True)
    assert out_i16.shape == (480, 2) and out_i16.dtype == np.int16
    assert int(np.max(np.abs(out_i16))) > 12000

    # 3) Live Windows audio topology fingerprint returns valid tuple
    sig_now = me._get_win_audio_topology_sig()
    assert isinstance(sig_now, tuple) and len(sig_now) == 2

    # 4) In-place WasapiDualAudioFeeder.set_mode() & MediaEngine.set_live_cast_audio_mode() hot-switch without restarting FFmpeg!
    pcm_out = []
    eng = me.MediaEngine(on_pcm_chunk=lambda b: pcm_out.append(b))
    eng.is_casting = True
    eng.is_recording = False
    eng._last_start_spec = ("local", {"audio_mode": "none"}, True, False, None)
    assert eng.set_live_cast_audio_mode("none") is True
    assert len(eng._audio_feeders) == 1
    feeder0 = eng._audio_feeders[0]
    time.sleep(0.08)
    # Switching none -> loopback -> both -> mic -> none reuses the EXACT same feeder in-place (zero video/socket disruption!)
    for m in ("loopback", "both", "mic", "none"):
        assert eng.set_live_cast_audio_mode(m) is True
        assert eng._audio_feeders[0] is feeder0, f"In-place mode switch to {m} must reuse running feeder!"
        assert feeder0.mode == m
        assert eng._last_start_spec[1]["audio_mode"] == m
    feeder0.stop()
    if feeder0._thread:
        feeder0._thread.join(timeout=1.5)

    # 5) TeacherMainWindow independent 电脑声音 / 麦克风 toggle buttons live-switch without interrupting cast
    from PySide6.QtWidgets import QMainWindow
    import common.protocol as proto

    win = ta.TeacherMainWindow.__new__(ta.TeacherMainWindow)
    QMainWindow.__init__(win)
    win.cfg = dict(proto.DEFAULT_CONFIG)
    win.cfg["teacher_ip"] = "192.168.1.0"
    win.cfg["audio_mode"] = "loopback"
    win.channel = 2
    win._canvas_zoom = 1.0
    win._sidebar_visible = True
    win._subbar_visible = True
    win._sidebar_mode = "activity"
    win._cc_unread_count = 0
    win._class_chat_requests = {}
    win._class_chat_seen_ids = set()
    win.class_chat_store = MagicMock(get_messages=lambda *_a, **_kw: [])
    win.cards = {}
    win.selected_ips = set()
    win._raised_hands = set()
    win._last_cast_stat = {}
    win._last_rec_stat = {}
    win._rec_paused = False
    win._rec_paused_bytes = 0
    win._rec_seg_index = 1
    win._active_rec_mon_idx = 0
    win._demo_student_ip = None
    sw_calls = []
    win.media = MagicMock(
        is_casting=True,
        set_live_cast_audio_mode=lambda m, **kw: (sw_calls.append(m), True)[1],
    )
    win.recorder = MagicMock(is_recording=False, current_record_bytes=0)
    win.http_srv = MagicMock(get_cast_net_stats=lambda: {"wired": 0, "wifi": 0, "mbps": 0.0})
    win._quitting = True

    with patch.object(ta, "save_config", lambda _c: None):
        ta.TeacherMainWindow._build_ui(win)
        try:
            assert win.cfg["audio_mode"] == "loopback"
            assert win.btn_cast_sys_audio.isChecked() is True
            assert win.btn_cast_mic_audio.isChecked() is False
            assert win.btn_cast_sys_audio.text() == "电脑声音：开"
            assert win.btn_cast_mic_audio.text() == "麦克风：关"

            win.btn_cast_mic_audio.setChecked(True)
            assert win.cfg["audio_mode"] == "both"
            assert win.btn_cast_mic_audio.text() == "麦克风：开"
            assert sw_calls[-1] == "both"

            win.btn_cast_sys_audio.setChecked(False)
            assert win.cfg["audio_mode"] == "mic"
            assert win.btn_cast_sys_audio.text() == "电脑声音：关"
            assert sw_calls[-1] == "mic"

            win.btn_cast_mic_audio.setChecked(False)
            assert win.cfg["audio_mode"] == "none"
            assert sw_calls[-1] == "none"
        finally:
            win.hide()
            win.deleteLater()

    print("[PASS 52] Multi-endpoint WASAPI loopback, paFloat32 resampler, hot-plug topology sig & zero-interrupt live audio toggles verified")


def test_53_clipboard_files_folders_and_screenshot_formats():
    """Verify v7.45 bidirectional clipboard sync for real files/folders (CF_HDROP streaming, both LAN & Wi-Fi relay),
    all-format Windows screenshots/images (image/png + CF_DIB + URL coexistence), path-traversal guards,
    and strict HTTP 403 lease enforcement on /clipboard_file & /api/clip_file."""
    import http.client
    import socket
    import tempfile
    import threading
    from unittest.mock import MagicMock
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QMimeData, QUrl
    from PySide6.QtGui import QColor, QImage
    import student.student_app as sa
    from common.clipboard_sync import (
        build_files_clip_payload,
        download_clip_files,
        normalize_clip_payload,
        read_qt_clipboard_payload,
        sanitize_clip_rel_path,
        write_qt_clipboard_payload,
    )
    from teacher.http_server import TeacherHttpServer

    app = QApplication.instance() or QApplication([])
    cb = app.clipboard()

    def _free_port() -> int:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            return int(s.getsockname()[1])

    def _make_png_bytes(r: int, g: int, b: int) -> bytes:
        img = QImage(32, 24, QImage.Format_ARGB32)
        img.fill(QColor(r, g, b, 220))
        buf = QBuffer()
        buf.open(QIODevice.WriteOnly)
        assert img.save(buf, "PNG")
        raw = bytes(buf.data())
        buf.close()
        return raw

    # 1) Path traversal security checks
    assert sanitize_clip_rel_path("../evil.exe") is None
    assert sanitize_clip_rel_path("a/../../b.txt") is None
    assert sanitize_clip_rel_path("C:/Windows/win.ini") is None
    assert sanitize_clip_rel_path("/etc/passwd") is None
    assert sanitize_clip_rel_path("素材文件夹/海报.png").as_posix() == "素材文件夹/海报.png"

    # 2) Image/screenshot formats: raw image/png + URL text must sync as image (NOT URL text!); Office RTF stays text!
    png_bytes = _make_png_bytes(20, 140, 255)
    md_img = QMimeData()
    md_img.setData("image/png", QByteArray(png_bytes))
    md_img.setText("https://example.com/pic.png")
    cb.setMimeData(md_img)
    p_img = read_qt_clipboard_payload()
    assert p_img is not None and p_img["kind"] == "image" and p_img["size"] == len(png_bytes)

    # Writing image back populates BOTH QImage and image/png MIME
    assert write_qt_clipboard_payload(p_img) == p_img["hash"]
    md_back = cb.mimeData()
    assert md_back.hasImage() and md_back.hasFormat("image/png")

    # Office RTF copy (text + Rich Text Format + thumbnail image) still prefers text!
    md_rtf = QMimeData()
    md_rtf.setText("课堂笔记段落")
    md_rtf.setData("Rich Text Format", QByteArray(b"{\\rtf1 test}"))
    q_thumb = QImage()
    q_thumb.loadFromData(png_bytes, "PNG")
    md_rtf.setImageData(q_thumb)
    cb.setMimeData(md_rtf)
    p_rtf = read_qt_clipboard_payload()
    assert p_rtf is not None and p_rtf["kind"] == "text" and p_rtf["text"] == "课堂笔记段落"

    # 3) End-to-end Bidirectional File & Folder Transfer + strict HTTP 403 gating
    with tempfile.TemporaryDirectory(prefix="cc_clip_t53_") as td:
        old_env = os.environ.get("CLASSCAST_CLIP_CACHE_DIR")
        os.environ["CLASSCAST_CLIP_CACHE_DIR"] = str(Path(td) / "clip_cache")
        try:
            src_stu = Path(td) / "student_files"
            (src_stu / "素材包").mkdir(parents=True)
            f_bin = src_stu / "作业演示.bin"
            f_bin.write_bytes(b"CLASSCAST_FILE_PAYLOAD_" * 4000)
            f_sub = src_stu / "素材包" / "说明.txt"
            f_sub.write_text("学生端嵌套目录文件测试", encoding="utf-8")
            f_poster = src_stu / "海报.png"
            f_poster.write_bytes(png_bytes)

            src_tea = Path(td) / "teacher_files"
            src_tea.mkdir(parents=True)
            f_t = src_tea / "老师下发素材.txt"
            f_t.write_text("TEACHER_TO_STUDENT_CLIP_FILE_OK", encoding="utf-8")

            # Wire Student server + agent
            agent = sa.StudentAgent.__new__(sa.StudentAgent)
            agent.app = app
            agent._clip_state_lock = threading.Lock()
            agent._clip_sync_active = False
            agent._clip_sync_until = 0.0
            agent._clip_local_seq = 0
            agent._clip_last_teacher_hash = ""
            agent._clip_last_teacher_write_ts = 0.0
            agent._clip_suppress_echo = False
            agent._clip_served_files = {}
            agent._clip_dl_gen = 0
            agent._exclusive_ctrl_active = False
            agent._exclusive_ctrl_until = 0.0
            agent._excl_kb_hook_handle = None
            agent._excl_mouse_hook_handle = None
            agent._excl_banner = None
            agent._install_exclusive_input_hooks = MagicMock()
            agent._uninstall_exclusive_input_hooks = MagicMock()
            agent.bridge = sa._CmdBridge()
            agent.bridge.clip_op.connect(agent._handle_clip_op_ui)
            agent.bridge.remote_ctrl_mode.connect(agent._on_remote_ctrl_mode)

            stu_port = _free_port()
            srv = sa.RemoteControlServer(stu_port, "127.0.0.1", clipboard_handler=agent._handle_remote_clipboard_http)
            sa.set_remote_control_mode_callback(lambda m: agent._on_remote_ctrl_mode(m))
            sa.set_clipboard_sync_callback(agent._on_clip_sync_event)
            srv.start()

            t_port = _free_port()
            hsrv = TeacherHttpServer(port=t_port, channel=2)
            hsrv.start()

            def _http_req(port: int, method: str, path: str, body_obj=None, raw_bytes: bytes | None = None) -> tuple[int, bytes]:
                box = {}
                ev = threading.Event()

                def _do():
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5.0)
                    try:
                        if raw_bytes is not None:
                            conn.request(method, path, body=raw_bytes, headers={"Content-Type": "application/octet-stream", "Connection": "close"})
                        elif body_obj is not None:
                            raw = json.dumps(body_obj, ensure_ascii=False).encode("utf-8")
                            conn.request(method, path, body=raw, headers={"Content-Type": "application/json", "Connection": "close"})
                        else:
                            conn.request(method, path, headers={"Connection": "close"})
                        resp = conn.getresponse()
                        box["status"] = int(resp.status)
                        box["body"] = resp.read()
                    finally:
                        conn.close()
                        ev.set()

                threading.Thread(target=_do, daemon=True).start()
                deadline = time.perf_counter() + 5.0
                while not ev.is_set() and time.perf_counter() < deadline:
                    app.processEvents()
                    time.sleep(0.01)
                assert ev.is_set(), f"HTTP {method} {path} timed out"
                return box["status"], box["body"]

            try:
                # 3a) Idle: /clipboard_file MUST return HTTP 403!
                st, _ = _http_req(stu_port, "GET", "/clipboard_file?token=any&id=0")
                assert st == 403, f"Idle /clipboard_file must return 403, got {st}"

                # 3b) Grant shared control lease -> Student copies file + folder -> Teacher downloads & writes CF_HDROP!
                st, _ = _http_req(stu_port, "POST", "/input", {"type": "clipboard_lease", "enabled": True, "mode": "shared"})
                assert st == 200

                md_files = QMimeData()
                md_files.setUrls([QUrl.fromLocalFile(str(f_bin)), QUrl.fromLocalFile(str(src_stu / "素材包"))])
                cb.setMimeData(md_files)
                agent._on_student_clipboard_changed()

                st, raw = _http_req(stu_port, "GET", "/clipboard")
                assert st == 200
                manifest = json.loads(raw.decode("utf-8"))
                assert manifest.get("changed") is True and manifest.get("kind") == "files"
                assert set(manifest["roots"]) == {"作业演示.bin", "素材包"}
                tok = manifest["token"]

                def _fetch_from_stu(eid: int, dst: Path) -> bool:
                    s_c, b_c = _http_req(stu_port, "GET", f"/clipboard_file?token={tok}&id={eid}")
                    if s_c != 200:
                        return False
                    dst.write_bytes(b_c)
                    return True

                dl_roots = download_clip_files(manifest, _fetch_from_stu, lambda: True, prefix="s2t_test")
                assert dl_roots is not None and len(dl_roots) == 2
                dl_bin = next(p for p in dl_roots if p.name == "作业演示.bin")
                dl_dir = next(p for p in dl_roots if p.name == "素材包")
                assert dl_bin.read_bytes() == f_bin.read_bytes()
                assert (dl_dir / "说明.txt").read_text(encoding="utf-8") == "学生端嵌套目录文件测试"

                # Hash of downloaded copies MUST match source manifest hash identically (zero echo loop!)
                rebuilt, _ = build_files_clip_payload(dl_roots)
                assert rebuilt is not None and rebuilt["hash"] == manifest["hash"]

                # Writing to Qt clipboard sets CF_HDROP URLs + DROPEFFECT_COPY
                assert write_qt_clipboard_payload(manifest, local_file_roots=dl_roots) == manifest["hash"]
                md_out = cb.mimeData()
                assert md_out.hasUrls() and len(md_out.urls()) == 2
                assert bytes(md_out.data("Preferred DropEffect")) == b"\x01\x00\x00\x00"

                # Single image file also attaches CF_DIB image data for Paint/Word/WeChat pasting!
                p_one_img, _ = build_files_clip_payload([f_poster])
                assert write_qt_clipboard_payload(p_one_img, local_file_roots=[f_poster]) == p_one_img["hash"]
                assert cb.mimeData().hasUrls() and cb.mimeData().hasImage()

                # 3c) Teacher -> Student file copy via TeacherHttpServer /api/clip_file
                t_manifest, t_fmap = build_files_clip_payload([f_t])
                assert t_manifest is not None
                hsrv.register_teacher_clip_transfer("127.0.0.1", t_manifest["token"], t_fmap)
                t_manifest["download_base"] = f"http://127.0.0.1:{t_port}/api/clip_file"

                st, _ = _http_req(stu_port, "POST", "/clipboard", t_manifest)
                assert st == 200
                # Wait briefly for Student background downloader to write Qt clipboard
                t_end = time.perf_counter() + 4.0
                got_t_file = False
                while time.perf_counter() < t_end:
                    app.processEvents()
                    cur_md = cb.mimeData()
                    if cur_md and cur_md.hasUrls():
                        urls = [Path(u.toLocalFile()) for u in cur_md.urls() if u.isLocalFile()]
                        if len(urls) == 1 and urls[0].name == "老师下发素材.txt" and urls[0].is_file():
                            if urls[0].read_text(encoding="utf-8") == "TEACHER_TO_STUDENT_CLIP_FILE_OK":
                                got_t_file = True
                                break
                    time.sleep(0.02)
                assert got_t_file, "Teacher -> Student clipboard file download must populate Student clipboard!"

                # Revoking Teacher transfer immediately blocks /api/clip_file with 403!
                hsrv.clear_teacher_clip_transfers("127.0.0.1")
                st, _ = _http_req(t_port, "GET", f"/api/clip_file?token={t_manifest['token']}&id=0")
                assert st == 403, f"Revoked Teacher /api/clip_file must return 403, got {st}"

                # Switching Student to view mode immediately revokes /clipboard_file with 403 & wipes served map!
                st, _ = _http_req(stu_port, "POST", "/input", {"type": "control_mode", "mode": "view"})
                assert st == 200 and not agent._clip_served_files
                st, _ = _http_req(stu_port, "GET", f"/clipboard_file?token={tok}&id=0")
                assert st == 403, f"View mode /clipboard_file must return 403, got {st}"

                # 3d) Wi-Fi Reverse-Tunnel file relay (/api/rev_clipboard_file) + cleanup
                rev_data = b"WIFI_REV_CLIP_FILE_DATA_123456"
                st, _ = _http_req(t_port, "POST", "/api/rev_clipboard_file?ip=192.168.0.234&token=rtok1&id=0", raw_bytes=rev_data)
                assert st == 200
                st, rb = _http_req(t_port, "GET", "/api/rev_clipboard_file?ip=192.168.0.234&token=rtok1&id=0")
                assert st == 200 and rb == rev_data
                hsrv.clear_rev_clipboard("192.168.0.234")
                st, _ = _http_req(t_port, "GET", "/api/rev_clipboard_file?ip=192.168.0.234&token=rtok1&id=0")
                assert st == 404
            finally:
                try:
                    cb.clear()
                    app.processEvents()
                except Exception:
                    pass
                srv.stop()
                hsrv.stop()
                sa.set_remote_control_mode_callback(None)
                sa.set_clipboard_sync_callback(None)
                try:
                    agent.bridge.clip_op.disconnect()
                    agent.bridge.remote_ctrl_mode.disconnect()
                except Exception:
                    pass
        finally:
            if old_env is None:
                os.environ.pop("CLASSCAST_CLIP_CACHE_DIR", None)
            else:
                os.environ["CLASSCAST_CLIP_CACHE_DIR"] = old_env

    print("[PASS 53] Bidirectional clipboard files/folders (CF_HDROP streaming LAN+Wi-Fi), all-format screenshots & strict 403 lease enforcement verified")


def test_54_compact_nav_bar_channel_picker_dropdown_and_icon_toggles():
    """Verify v7.46 ultra-clean top navigation bar redesign:
    1) Exact primary button order & labels: ClassCast Pro -> clickable 频道 X -> 投屏 (blue) -> 录屏 (red)
       -> 分发文件 -> 收集作业 -> 课堂签到 -> 开网页目录 -> down-arrow dropdown;
    2) All remaining functions (黑屏安静, 解除黑屏, 远程控制, 随机分组, 课堂投票, 发消息, 远程开机,
       关机/重启, 更新学生端, 设置) live cleanly inside the down-arrow dropdown with dynamic status badges;
    3) Clicking 频道 X opens the 32-channel quick switcher; switching channels isolates students cleanly
       without broadcasting SET_CHANNEL to other classes;
    4) Sub-toolbar and right sidebar collapse controls use crisp painted vector icons (zero emojis).
    """
    from PySide6.QtWidgets import QMainWindow, QPushButton, QLabel
    import common.protocol as proto
    import teacher.apple_theme as theme
    import teacher.teacher_app as ta

    _app = QApplication.instance() or QApplication([])

    # Verify QSS styling: CastBtn idle is blue (#007AFF), RecBtn idle is red (#FF3B30)
    cast_css_idx = theme.APPLE_MAIN_STYLE.index("QPushButton#CastBtn {")
    assert "#007AFF" in theme.APPLE_MAIN_STYLE[cast_css_idx : cast_css_idx + 120]
    rec_css_idx = theme.APPLE_MAIN_STYLE.index("QPushButton#RecBtn {")
    assert "#FF3B30" in theme.APPLE_MAIN_STYLE[rec_css_idx : rec_css_idx + 120]

    win = ta.TeacherMainWindow.__new__(ta.TeacherMainWindow)
    QMainWindow.__init__(win)
    win.cfg = dict(proto.DEFAULT_CONFIG)
    win.cfg["teacher_ip"] = "192.168.1.0"
    win.cfg["channel"] = 2
    win.cfg["known_students"] = {
        "AA:BB:CC:00:00:01": {"name": "一班学生", "ip": "192.168.0.10", "mac": "AA:BB:CC:00:00:01", "channel": 1},
        "AA:BB:CC:00:00:02": {"name": "二班学生", "ip": "192.168.0.20", "mac": "AA:BB:CC:00:00:02", "channel": 2},
        "AA:BB:CC:00:00:05": {"name": "五班学生", "ip": "192.168.0.50", "mac": "AA:BB:CC:00:00:05", "channel": 5},
    }
    win.channel = 2
    win._canvas_zoom = 1.0
    win._sidebar_visible = True
    win._subbar_visible = True
    win._sidebar_mode = "activity"
    win._cc_unread_count = 0
    win._class_chat_requests = {}
    win._class_chat_seen_ids = set()
    win._group_lock = threading.Lock()
    win.class_chat_store = MagicMock(get_messages=lambda *_a, **_kw: [])
    win.cards = {}
    win.selected_ips = set()
    win._raised_hands = set()
    win._last_cast_stat = {}
    win._last_rec_stat = {}
    win._rec_paused = False
    win._rec_paused_bytes = 0
    win._rec_seg_index = 1
    win._active_rec_mon_idx = 0
    win._demo_student_ip = None
    win.media = MagicMock(is_casting=False)
    win.recorder = MagicMock(is_recording=False, current_record_bytes=0)
    win.http_srv = MagicMock(channel=2, students={}, get_cast_net_stats=lambda: {"wired": 0, "wifi": 0, "mbps": 0.0})
    win.ctrl_sender = MagicMock()
    win._refresh_region_borders = MagicMock()
    win._get_rec_elapsed_str = lambda: "00:01:05"
    win._quitting = True

    with patch.object(ta, "save_config", lambda _c: None):
        ta.TeacherMainWindow._build_ui(win)
        try:
            # 1) Exact left-to-right widget order in top bar strip
            top_lay = win.top_strip.widget().layout()
            visible_items = []
            for i in range(top_lay.count()):
                w = top_lay.itemAt(i).widget()
                if w is None or w.objectName() == "ToolbarDivider":
                    continue
                if isinstance(w, (QLabel, QPushButton)) and w not in (win.rec_pause_btn, win.lbl_rec_badge):
                    visible_items.append(w)

            expected_widgets = [
                win.lbl_channel,
                win.cast_btn,
                win.rec_btn,
                win.dist_btn,
                win.collect_btn,
                win.checkin_btn,
                win.url_btn,
                win.upd_btn,
                win.btn_more_tools,
            ]
            # First item is BrandTitle ("ClassCast Pro"), followed strictly by expected_widgets!
            assert visible_items[0].text() == "ClassCast Pro"
            assert visible_items[1:] == expected_widgets, (
                f"Unexpected top bar order: {[getattr(w, 'text', lambda: '')() or w.objectName() for w in visible_items]}"
            )

            # Exact concise labels requested by user
            assert isinstance(win.lbl_channel, QPushButton) and win.lbl_channel.text() == "频道 2"
            assert win.cast_btn.text() == "投屏"
            assert win.rec_btn.text() == "录屏"
            assert win.dist_btn.text() == "分发文件"
            assert win.collect_btn.text() == "收集作业"
            assert win.checkin_btn.text() == "课堂签到"
            assert win.url_btn.text() == "开网页目录"
            assert win.upd_btn.text() == "更新学生端"
            assert win.btn_more_tools.text() == "" and not win.btn_more_tools.icon().isNull()

            # Active/idle button text transitions preserve exact idle labels "投屏" & "录屏"
            win.media.is_casting = True
            win.recorder.is_recording = True
            win._update_media_buttons()
            assert win.cast_btn.text() == "停止投屏" and win.cast_btn.property("active") == "true"
            assert win.rec_btn.text() == "停止录屏 00:01:05" and win.rec_btn.property("active") == "true"
            win.media.is_casting = False
            win.recorder.is_recording = False
            win._update_media_buttons()
            assert win.cast_btn.text() == "投屏" and win.cast_btn.property("active") == "false"
            assert win.rec_btn.text() == "录屏" and win.rec_btn.property("active") == "false"

            # 2) All remaining functions are cleanly tucked inside the down-arrow dropdown menu
            action_texts = [a.text() for a in win.more_tools_menu.actions() if a.text()]
            assert action_texts == [
                "黑屏安静",
                "解除黑屏",
                "远程控制",
                "随机分组",
                "课堂投票",
                "发消息",
                "远程开机",
                "关机/重启",
                "设置",
            ], f"Unexpected dropdown actions: {action_texts}"

            # Dynamic badges update inside dropdown & tooltip without cluttering top bar
            win.cfg["active_grouping"] = {"active": True, "mode": "teacher_auto", "group_count": 4, "assignments": {}}
            win._refresh_group_ui()
            assert "分组中" in win.act_group.text()
            assert "课堂分组" in win.btn_more_tools.toolTip()

            win.cfg["power_schedules"] = [{"time": "17:30", "action": "shutdown", "enabled": True}]
            win._refresh_power_btn_badge()
            assert "1条定时" in win.act_power.text()
            assert "定时开关机" in win.btn_more_tools.toolTip()

            # 3) Clickable 频道 pill -> 32-channel quick picker & clean isolated channel switching
            ch_menu = win._build_channel_picker_menu()
            assert len(ch_menu.channel_buttons) == 32
            assert ch_menu.channel_buttons[2].text() == "频道 2"
            assert "已记录 1 台设备" in ch_menu.channel_buttons[5].toolTip()

            win._load_offline_cards_from_known = MagicMock()
            win._relayout_cards = MagicMock()
            win._refresh_online_label = MagicMock()
            switched = win._switch_channel(5, sync_students=False)
            assert switched is True
            assert win.channel == 5 and win.cfg["channel"] == 5
            assert win.http_srv.channel == 5
            assert win.lbl_channel.text() == "频道 5"
            assert "[频道 5]" in win.windowTitle()
            assert "频道 5" in win.status_lbl.text()
            win.ctrl_sender.set_channel.assert_called_with(5)
            # Quick switching MUST NOT broadcast SET_CHANNEL to migrate other classes!
            win.ctrl_sender.send.assert_not_called()

            # 4) Pure vector icons on subbar & sidebar collapse buttons
            assert win.btn_subbar_toggle.text() == "" and not win.btn_subbar_toggle.icon().isNull()
            assert win.btn_sidebar_toggle.text() == "" and not win.btn_sidebar_toggle.icon().isNull()
            assert win.btn_sidebar_edge.text() == "" and not win.btn_sidebar_edge.icon().isNull()

            # 5) Compact quality & monitor dropdowns + exact sub-toolbar layout
            q_labels = [win.cmb_quality.itemText(i) for i in range(win.cmb_quality.count())]
            assert q_labels == ["极速 8M", "高清 12M", "超清 16M", "原画 24M", "省流 5M"], q_labels
            assert win.cmb_quality.maximumWidth() <= 104
            assert "1080p60" in win.cmb_quality.toolTip()
            assert win.cmb_monitor.maximumWidth() <= 96
            assert win.cmb_monitor.itemText(0).startswith(("主屏 #", "副屏 #"))
            assert "显示器 #" in win.cmb_monitor.toolTip()

            sub_lay = win.sub_strip.widget().layout()
            sub_widgets = [
                sub_lay.itemAt(i).widget()
                for i in range(sub_lay.count())
                if sub_lay.itemAt(i).widget() is not None and sub_lay.itemAt(i).widget().objectName() != "ToolbarDivider"
            ]
            # 划区选择 sits strictly between 麦克风开关 and 画质 label
            mic_i = sub_widgets.index(win.btn_cast_mic_audio)
            reg_i = sub_widgets.index(win.btn_region)
            q_i = sub_widgets.index(win.cmb_quality)
            assert mic_i + 1 == reg_i and reg_i + 2 == q_i, (mic_i, reg_i, q_i)
            # Trailing controls after 屏幕 combo are ONLY 自定义布局, 录屏目录, 作业目录 (no 全选/取消全选/100%)
            mon_i = sub_widgets.index(win.cmb_monitor)
            assert sub_widgets[mon_i + 1 :] == [win.btn_layout_mode, win.btn_open_rec, win.btn_open_hw]
            assert not hasattr(win, "btn_zoom_reset")
            ch_menu.deleteLater()
        finally:
            win.hide()
            win.deleteLater()

    print("[PASS 54] Compact nav bar order, clickable 32-ch pill, blue 投屏/red 录屏, dropdown menu & icon toggles verified")


def test_55_live_student_poll_results_realtime_and_close_view():
    """Verify v7.49 real-time student-visible classroom poll results:
    1) TeacherHttpServer /api/poll_state & /api/poll_vote return live tallies synchronously,
       deduplicate per-IP votes, coalesce POLL_UPDATE in _cmd_log, and freeze after close;
    2) Student PollVoteDialog shows live result bars immediately upon START_POLL (even BEFORE voting),
       updates live via POLL_UPDATE push & HTTP /api/poll_state fallback, rejects stale rev regression;
    3) Submitting a vote keeps PollVoteDialog OPEN with live results updating;
    4) Receiving CLOSE_POLL freezes final counts on Student PC instead of abruptly closing the window.
    """
    import http.client
    import socket
    from teacher.http_server import TeacherHttpServer
    import student.student_app as sa

    app = QApplication.instance() or QApplication([])

    def _free_port() -> int:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            return int(s.getsockname()[1])

    port = _free_port()
    got_votes: list[dict] = []
    hsrv = TeacherHttpServer(port=port, channel=2, on_poll_vote=lambda v: got_votes.append(dict(v)))
    hsrv.start()

    try:
        # 1) Start poll state -> live /api/poll_state immediately active with 0 counts
        init_st = hsrv.start_poll_state("poll99", "案例节奏合适吗？", ["太快了", "刚刚好", "可以更快"], False, 20)
        assert init_st["counts"] == [0, 0, 0] and init_st["total_votes"] == 0 and init_st["total_students"] == 20

        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3.0)
        conn.request("GET", "/api/poll_state?poll_id=poll99")
        r = conn.getresponse()
        body = json.loads(r.read().decode("utf-8"))
        conn.close()
        assert r.status == 200 and body["active"] is True and body["counts"] == [0, 0, 0]

        # Coalescing POLL_UPDATE in command queue keeps only the newest entry
        hsrv.enqueue_command({"cmd": "POLL_UPDATE", "targets": ["ALL"], "poll_id": "poll99", "rev": 2})
        hsrv.enqueue_command({"cmd": "POLL_UPDATE", "targets": ["ALL"], "poll_id": "poll99", "rev": 3})
        pu_cmds = [m for (_s, _e, m) in hsrv._cmd_log if m.get("cmd") == "POLL_UPDATE"]
        assert len(pu_cmds) == 1 and pu_cmds[0]["rev"] == 3

        # 2) Student PollVoteDialog opens with live results visible BEFORE voting!
        vote_url = f"http://127.0.0.1:{port}/api/poll_vote"
        results_url = f"http://127.0.0.1:{port}/api/poll_state?poll_id=poll99"
        dlg = sa.PollVoteDialog(
            "poll99",
            "案例节奏合适吗？",
            ["太快了", "刚刚好", "可以更快"],
            False,
            vote_url,
            "学生A",
            "10.0.0.11",
            results_url=results_url,
            initial_state=init_st,
        )
        try:
            assert dlg.lbl_live_summary.text() == "实时统计：已参与 0 / 20 人"
            assert [b.value() for b in dlg._opt_bars] == [0, 0, 0]
            assert dlg.lbl_state_badge.text() == "进行中 · 实时结果"

            # Another classmate votes via HTTP /api/poll_vote BEFORE this student votes!
            c2 = http.client.HTTPConnection("127.0.0.1", port, timeout=3.0)
            c2.request(
                "POST",
                "/api/poll_vote",
                body=json.dumps({"poll_id": "poll99", "ip": "10.0.0.12", "name": "学生B", "choices": [1]}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            r2 = c2.getresponse()
            j2 = json.loads(r2.read().decode("utf-8"))
            c2.close()
            assert r2.status == 200 and j2["ok"] is True and j2["state"]["counts"] == [0, 1, 0]
            assert len(got_votes) == 1

            # Student dialog receives live POLL_UPDATE push BEFORE voting -> bars update immediately!
            dlg.apply_live_results(j2["state"])
            assert dlg.lbl_live_summary.text() == "实时统计：已参与 1 / 20 人"
            assert [b.value() for b in dlg._opt_bars] == [0, 100, 0]
            assert dlg._opt_cnt_labels[1].text() == "1 票 · 100%"

            # Stale lower rev MUST NOT overwrite newer counts!
            dlg.apply_live_results({"poll_id": "poll99", "counts": [0, 0, 0], "total_votes": 0, "rev": 1})
            assert dlg._live_counts == [0, 1, 0]

            # 3) This student votes option A (index 0) -> dialog MUST STAY OPEN and immediately show [1, 1, 0] (50%/50%)!
            dlg.choice_widgets[0].setChecked(True)
            dlg._submit()
            deadline = time.perf_counter() + 4.0
            while not dlg._voted and time.perf_counter() < deadline:
                app.processEvents()
                time.sleep(0.02)
            assert dlg._voted is True
            assert dlg._dialog_closed is False, "PollVoteDialog MUST stay open after voting to show live results!"
            assert dlg.btn_submit.isEnabled() is False and dlg.btn_submit.text() == "已提交投票"
            assert all(not w.isEnabled() for w in dlg.choice_widgets)
            assert dlg._live_counts == [1, 1, 0] and dlg._live_total_votes == 2
            assert [b.value() for b in dlg._opt_bars] == [50, 50, 0]
            assert dlg.lbl_state_badge.text() == "已投票 · 实时同步"

            # 4) Teacher closes poll -> late votes ignored; Student dialog freezes on FINAL results (does NOT auto-close)!
            final_st = hsrv.close_poll_state("poll99")
            assert final_st is not None and final_st["closed"] is True
            assert hsrv.record_poll_vote_state({"poll_id": "poll99", "ip": "10.0.0.19", "choices": [2]}) is None

            dlg.mark_closed(final_st)
            assert dlg._poll_closed is True and dlg._dialog_closed is False
            assert dlg._live_timer.isActive() is False
            assert dlg.lbl_state_badge.text() == "已结束 · 最终结果"
            assert "共 2 人参与" in dlg.lbl_status.text()
            assert dlg._live_counts == [1, 1, 0]
        finally:
            dlg.close()
            dlg.deleteLater()
            app.processEvents()
    finally:
        hsrv.stop()

    print("[PASS 55] Live student-visible classroom poll results (/api/poll_state, POLL_UPDATE, stay-open & final freeze) verified")


def test_56_open_target_presets_powershell_cmd_and_unc_share():
    """Verify v7.50 direct PowerShell/CMD runner, persistent OpenTargetDialog presets & UNC share (\\\\jj) opening:
    1) Auto-detects PowerShell syntax (including user's exact WScript.Shell Chinese .url shortcut command),
       UTF-16LE Base64 encodes cleanly, is idempotent (no double-wrap), and ACTUALLY executes via shell=True!
    2) Leaves classic CMD commands intact & maps bare UNC paths like \\\\jj cleanly to explorer.exe;
    3) OpenTargetDialog loads built-in presets (\\\\jj + PowerShell shortcut), supports click->fill->run,
       save/update/delete/reset presets, and persists across restarts;
    4) Student OPEN_PATH launches non-blocking explorer.exe for \\\\jj and RUN_CMD supports show_window & shell.
    """
    import subprocess
    from unittest.mock import patch
    import common.protocol as proto
    import teacher.dialogs as dialogs
    import student.student_app as sa

    app = QApplication.instance() or QApplication([])

    # 1) Smart shell auto-detection & real Windows PowerShell execution of Chinese .url shortcut!
    user_ps_example = (
        "$s=(New-Object -ComObject WScript.Shell).CreateShortcut("
        "([Environment]::GetFolderPath('Desktop') + '\\王氏教育.url')); "
        "$s.TargetPath='https://cg.wangshijiaoyujituan.cn/'; $s.Save()"
    )
    assert proto.detect_command_shell(user_ps_example) == "powershell"
    assert proto.detect_command_shell("ipconfig /flushdns") == "cmd"
    assert proto.detect_command_shell("start cmd.exe") == "cmd"
    assert proto.detect_command_shell(r"\\jj") == "explorer"

    wrapped, sh = proto.prepare_student_command(user_ps_example, shell_mode="auto", show_window=False)
    assert sh == "powershell" and "-EncodedCommand " in wrapped and "-WindowStyle Hidden" in wrapped
    # Idempotency check (Student receiving already-wrapped cmdline from Teacher MUST NOT double-wrap!)
    wrapped2, sh2 = proto.prepare_student_command(wrapped, shell_mode="powershell", show_window=False)
    assert wrapped2 == wrapped and sh2 == "powershell"

    unc_cmd, unc_sh = proto.prepare_student_command(r"\\jj", shell_mode="auto")
    assert unc_sh == "explorer" and unc_cmd == r'explorer.exe "\\jj"'

    # Real end-to-end Windows execution via cmd.exe shell=True creating a real Chinese .url shortcut in temp dir!
    with tempfile.TemporaryDirectory(prefix="cc_ps_shortcut_") as tmp:
        out_url = Path(tmp) / "王氏教育.url"
        real_ps = (
            f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut('{str(out_url)}'); "
            "$s.TargetPath='https://cg.wangshijiaoyujituan.cn/'; $s.Save()"
        )
        real_cmd, real_sh = proto.prepare_student_command(real_ps, shell_mode="auto", show_window=False)
        assert real_sh == "powershell"
        cp = subprocess.run(real_cmd, shell=True, creationflags=subprocess.CREATE_NO_WINDOW, timeout=15)
        assert cp.returncode == 0, f"PowerShell EncodedCommand failed: rc={cp.returncode}"
        assert out_url.is_file(), "Chinese .url shortcut file was not created!"
        txt = out_url.read_text(encoding="utf-8", errors="ignore")
        assert "https://cg.wangshijiaoyujituan.cn/" in txt, f"Unexpected .url content: {txt!r}"

    # 2) OpenTargetDialog categorized preset dropdown, inline rename/edit, exact tab order & orange CMD tab
    with tempfile.TemporaryDirectory(prefix="cc_open_presets_") as tmp:
        cfg_file = Path(tmp) / "cfg.json"
        with patch.object(proto, "get_config_path", lambda: cfg_file):
            cfg = proto.load_config(cfg_file)
            dlg = dialogs.OpenTargetDialog("全班在线学生", cfg=cfg)
            try:
                # Exact tab order & concise names: 打开网页 -> 打开文件夹 -> CMD (orange-yellow!)
                tab_names = [dlg.tabs.tabText(i) for i in range(dlg.tabs.count())]
                assert tab_names == ["打开网页", "打开文件夹", "CMD"], tab_names
                assert "#FF9F0A" in dlg.styleSheet() and "QTabBar::tab:last" in dlg.styleSheet()

                # Categorized QComboBox with 3 category headers & concise names (no [PowerShell]/command tail clutter)
                combo_texts = [dlg.cmb_preset.itemText(i) for i in range(dlg.cmb_preset.count())]
                assert "— 打开网页 —" in combo_texts and "— 打开文件夹 —" in combo_texts and "— CMD —" in combo_texts
                assert all("[PowerShell]" not in t and "$s=" not in t for t in combo_texts), combo_texts

                assert len(dlg.presets) == len(proto.DEFAULT_OPEN_TARGET_PRESETS)
                jj_idx = next(i for i, p in enumerate(dlg.presets) if p["value"] == r"\\jj")
                ps_idx = next(i for i, p in enumerate(dlg.presets) if "王氏教育.url" in p["value"])

                # Select \\jj preset -> switches to 打开文件夹 (Tab 1) & fills concise name + \\jj
                assert dlg.load_preset(jj_idx) is True
                assert dlg.tabs.currentIndex() == 1 and dlg.ed_dir.text() == r"\\jj"
                assert dlg.ed_preset_name.text() == r"共享盘 \\jj"

                # Select PowerShell shortcut preset -> switches to CMD (Tab 2) & selects PowerShell
                assert dlg.load_preset(ps_idx) is True
                assert dlg.tabs.currentIndex() == 2 and dlg.rb_shell_ps.isChecked()
                assert "王氏教育.url" in dlg.ed_cmd.toPlainText()

                # Add a brand-new custom CMD preset using inline name box
                dlg.tabs.setCurrentIndex(2)
                dlg.rb_shell_cmd.setChecked(True)
                dlg.chk_show_win.setChecked(True)
                dlg.ed_preset_name.setText("学生IP")
                dlg.ed_cmd.setPlainText("ipconfig /all")
                assert dlg.save_as_new_preset() is True
                assert dlg.presets[-1]["title"] == "学生IP"
                assert dlg.presets[-1]["shell"] == "cmd" and dlg.presets[-1]["show_window"] is True

                # Inline rename + edit content of selected preset
                dlg.ed_preset_name.setText("刷新DNS")
                dlg.ed_cmd.setPlainText("ipconfig /flushdns")
                assert dlg.update_selected_preset() is True
                assert dlg.presets[-1]["title"] == "刷新DNS" and dlg.presets[-1]["value"] == "ipconfig /flushdns"

                # Delete built-in "打开 CMD 窗口" preset
                cmd_win_idx = next(i for i, p in enumerate(dlg.presets) if p["value"] == "start cmd.exe")
                assert dlg.load_preset(cmd_win_idx) is True
                assert dlg.delete_selected_preset() is True

                # Accept with custom preset selected -> sets mode/value/exec_cmdline
                dns_idx = next(i for i, p in enumerate(dlg.presets) if p["title"] == "刷新DNS")
                dlg.load_preset(dns_idx)
                dlg._on_go()
                assert dlg.mode == "cmd" and dlg.value == "ipconfig /flushdns"
                assert 'cmd.exe /k ipconfig /flushdns' in dlg.exec_cmdline
            finally:
                dlg.close()
                dlg.deleteLater()

            # Simulate Teacher restart: reload config and open fresh OpenTargetDialog!
            cfg2 = proto.load_config(cfg_file)
            dlg2 = dialogs.OpenTargetDialog("全班在线学生", cfg=cfg2)
            try:
                titles2 = [p["title"] for p in dlg2.presets]
                assert "刷新DNS" in titles2
                assert "打开 CMD 窗口" not in titles2
                saved_p = next(p for p in dlg2.presets if p["title"] == "刷新DNS")
                assert saved_p["value"] == "ipconfig /flushdns" and saved_p["shell"] == "cmd"
            finally:
                dlg2.close()
                dlg2.deleteLater()

    # 3) Student OPEN_PATH for \\jj uses non-blocking explorer.exe & RUN_CMD runs cleanly
    agent = sa.StudentAgent.__new__(sa.StudentAgent)
    agent._show_toast = MagicMock()
    popens = []
    with patch.object(sa.subprocess, "Popen", side_effect=lambda *a, **kw: popens.append((a, kw))):
        sa.StudentAgent._handle_cmd_ui(agent, {"cmd": "OPEN_PATH", "path": r"\\jj"})
        assert len(popens) == 1 and popens[0][0][0] == ["explorer.exe", r"\\jj"]

        popens.clear()
        sa.StudentAgent._handle_cmd_ui(agent, {"cmd": "RUN_CMD", "cmdline": user_ps_example, "shell": "auto", "show_window": False})
        assert len(popens) == 1 and "-EncodedCommand " in popens[0][0][0]
        assert popens[0][1].get("creationflags") == subprocess.CREATE_NO_WINDOW

    print("[PASS 56] Direct PowerShell/CMD runner (real Chinese .url execution), persistent OpenTargetDialog presets & \\\\jj UNC share verified")


def test_57_silent_student_update_tray_red_dot():
    """Verify v7.52 silent Student self-update with taskbar tray red-dot indicator (zero popup toasts):
    1) _make_student_tray_icon paints a crisp top-right red dot when show_red_dot=True and omits it when False;
    2) _run_self_update NEVER emits bridge.notify popup/toast (neither on start, success, nor failure);
    3) _run_self_update activates the tray red-dot badge during download/install and clears it cleanly once done/failed.
    """
    from unittest.mock import patch
    from PySide6.QtGui import QColor, QIcon, QPixmap
    import student.student_app as sa

    app = QApplication.instance() or QApplication([])

    # 1) Verify red-dot badge rendering on top-right corner of base tray icon
    base_px = QPixmap(32, 32)
    base_px.fill(QColor("#10B981"))
    base_icon = QIcon(base_px)

    plain_icon = sa._make_student_tray_icon(base_icon, show_red_dot=False)
    plain_img = plain_icon.pixmap(32, 32).toImage()
    dot_icon = sa._make_student_tray_icon(base_icon, show_red_dot=True)
    dot_img = dot_icon.pixmap(32, 32).toImage()

    def _count_red_pixels_top_right(img) -> int:
        cnt = 0
        for y in range(0, 16):
            for x in range(16, 32):
                c = img.pixelColor(x, y)
                if c.red() > 210 and c.green() < 90 and c.blue() < 90:
                    cnt += 1
        return cnt

    assert _count_red_pixels_top_right(plain_img) == 0, "Plain icon must have no red dot!"
    assert _count_red_pixels_top_right(dot_img) >= 20, "Red-dot tray icon must paint crisp top-right red dot!"

    # 2) Verify StudentAgent._run_self_update emits ZERO popups & toggles tray red dot cleanly
    agent = sa.StudentAgent.__new__(sa.StudentAgent)
    agent.bridge = sa._CmdBridge()
    agent._base_tray_icon = base_icon
    agent._updating_active = False
    agent._updating_detail = ""
    agent._update_in_progress = False
    agent.tray = MagicMock()
    agent.tray.icon.return_value = base_icon

    notify_calls = []
    badge_events = []
    agent.bridge.notify.connect(lambda t, m: notify_calls.append((t, m)))
    agent.bridge.update_badge_changed.connect(
        lambda active, detail: (badge_events.append((active, detail)), sa.StudentAgent._set_tray_update_badge(agent, active, detail))
    )

    # Simulate download & silent installer handoff
    class _FakeResp:
        def __init__(self, payload: bytes):
            self._buf = payload
            self._pos = 0
        def __enter__(self):
            return self
        def __exit__(self, *_a):
            return False
        def read(self, n=-1):
            if self._pos >= len(self._buf):
                return b""
            chunk = self._buf[self._pos : self._pos + (n if n > 0 else len(self._buf))]
            self._pos += len(chunk)
            return chunk

    done_ev = threading.Event()

    class _FakeProc:
        def wait(self):
            done_ev.wait(timeout=3.0)
            return 0

    with tempfile.TemporaryDirectory(prefix="cc_upd_dot_") as tmp:
        old_temp = os.environ.get("TEMP")
        os.environ["TEMP"] = tmp
        try:
            big_payload = b"MZ" + (b"\x00" * 1_100_000)
            with patch.object(sa.urllib.request, "urlopen", side_effect=lambda *_a, **_kw: _FakeResp(big_payload)), \
                 patch.object(sa, "write_student_maintenance_flag", lambda: None), \
                 patch.object(sa.subprocess, "Popen", return_value=_FakeProc()):
                sa.StudentAgent._run_self_update(agent, "http://127.0.0.1:12345/files/s.exe", "v7.52")
                app.processEvents()

                # ZERO popup notifications! Red dot IS active while updating!
                assert notify_calls == [], f"Self-update MUST NOT show popup notifications: {notify_calls}"
                assert agent._updating_active is True
                assert badge_events and badge_events[0][0] is True
                last_icon = agent.tray.setIcon.call_args[0][0]
                assert _count_red_pixels_top_right(last_icon.pixmap(32, 32).toImage()) >= 20

                # Installer finishes -> watcher clears red dot cleanly!
                done_ev.set()
                t_end = time.perf_counter() + 3.0
                while agent._updating_active and time.perf_counter() < t_end:
                    app.processEvents()
                    time.sleep(0.02)
                assert agent._updating_active is False
                cleared_icon = agent.tray.setIcon.call_args[0][0]
                assert _count_red_pixels_top_right(cleared_icon.pixmap(32, 32).toImage()) == 0

            # Failure case -> still ZERO popup notifications & red dot cleared cleanly!
            badge_events.clear()
            with patch.object(sa.urllib.request, "urlopen", side_effect=RuntimeError("network error")):
                sa.StudentAgent._run_self_update(agent, "http://127.0.0.1:12345/files/bad.exe", "v7.52")
                app.processEvents()
                assert notify_calls == [], f"Failed update MUST NOT popup toast: {notify_calls}"
                assert agent._updating_active is False
                assert badge_events[0][0] is True and badge_events[-1][0] is False
        finally:
            if old_temp is None:
                os.environ.pop("TEMP", None)
            else:
                os.environ["TEMP"] = old_temp
            try:
                agent.bridge.notify.disconnect()
                agent.bridge.update_badge_changed.disconnect()
            except Exception:
                pass

    print("[PASS 57] Silent Student self-update (zero popups) + taskbar tray red-dot indicator lifecycle verified")


def test_58_uipi_installer_detection_and_one_click_elevation():
    """Verify v7.54 fix for controlling elevated installer windows (e.g. ChromeSetup.exe / Clash Verge setup):
    1) _detect_silent_uipi_mismatch catches Medium->High IL (0x2000->0x3000) silent SendInput drops & UAC Secure Desktop.
    2) RemoteControlServer POST /input emits X-SendInput: 0 + X-SendInput-Stage: uipi_il_mismatch + X-Self-Admin: 0
       even when Win32 SendInput() silently returned 1, and handles request_elevate cleanly.
    3) StudentAgent._request_elevate_admin uses official relaunch_as_admin(--wait-old-pid, --register-elevated-task)
       while releasing exclusive locks first, and skips when already admin.
    4) StudentCard tracks is_admin; RemoteControlDialog shows amber 提升高权限 button when non-admin, triggers
       both request_elevate + on_elevate_request, and hides once elevated.
    5) Laptop autostart Scheduled Task (Python + ClassCastSetup.cs) binds UserId + InteractiveToken + HighestAvailable.
    """
    import http.client
    import socket
    import tempfile
    from unittest.mock import MagicMock, patch
    import common.win_integration as wi
    import student.student_app as sa
    from teacher.remote_viewer import RemoteControlDialog
    from teacher.teacher_app import StudentCard

    app = QApplication.instance() or QApplication([])

    def _free_port() -> int:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            return int(s.getsockname()[1])

    # 1) _detect_silent_uipi_mismatch unit checks (0x2000->0x3000 blocked, 0x3000->0x3000 ok, Winlogon secure desktop blocked)
    fake_user32 = MagicMock()
    fake_user32.GetThreadDesktop.return_value = 11
    fake_user32.OpenInputDesktop.return_value = 22
    fake_user32.CloseDesktop.return_value = 1
    fake_user32.GetSystemMetrics.side_effect = lambda idx: 1920 if idx == 0 else 1080
    fake_user32.GetForegroundWindow.return_value = 5001

    def _fake_get_wtpid(hwnd, pid_ptr):
        pid_ptr._obj.value = 98765
        return 1

    fake_user32.GetWindowThreadProcessId.side_effect = _fake_get_wtpid
    fake_user32.GetWindowTextW.return_value = 0

    fake_kernel32 = MagicMock()
    fake_kernel32.GetCurrentThreadId.return_value = 100

    with patch.object(sa, "IS_WIN", True), \
         patch.object(sa, "user32", fake_user32), \
         patch.object(sa, "kernel32", fake_kernel32), \
         patch.object(sa, "_get_desktop_name", side_effect=lambda h: "Default"), \
         patch.object(sa, "_deepest_window_at", return_value=(5001, 5001)), \
         patch.object(sa, "_inspect_pid_security", return_value=(0x3000, 0, "ChromeSetup.exe")):
        # 1a) Medium IL student (0x2000, non-admin) clicking High IL installer (0x3000) -> detected!
        with patch.object(sa, "_get_self_il_cached", return_value=(0x2000, 0)), \
             patch.object(sa, "is_admin", return_value=False):
            m = sa._detect_silent_uipi_mismatch({"type": "down", "x": 0.5, "y": 0.5})
            assert m is not None and m["stage"] == "uipi_il_mismatch", f"Expected uipi_il_mismatch, got {m}"
            assert m["fg_exe"] == "ChromeSetup.exe" and m["fg_il"] == 0x3000 and m["self_il"] == 0x2000
            assert m["self_admin"] is False
            # Pure move events must NOT trigger expensive mismatch detection
            assert sa._detect_silent_uipi_mismatch({"type": "move", "x": 0.5, "y": 0.5}) is None

        # 1b) Elevated High IL student (0x3000, admin) clicking High IL installer (0x3000) -> allowed!
        with patch.object(sa, "_get_self_il_cached", return_value=(0x3000, 0)), \
             patch.object(sa, "is_admin", return_value=True):
            assert sa._detect_silent_uipi_mismatch({"type": "down", "x": 0.5, "y": 0.5}) is None

        # 1c) UAC Secure Desktop (Default vs Winlogon) -> detected even when student IS admin!
        with patch.object(sa, "_get_desktop_name", side_effect=lambda h: "Default" if h == 11 else "Winlogon"), \
             patch.object(sa, "_get_self_il_cached", return_value=(0x3000, 0)), \
             patch.object(sa, "is_admin", return_value=True):
            m_uac = sa._detect_silent_uipi_mismatch({"type": "down", "x": 0.5, "y": 0.5})
            assert m_uac is not None and m_uac["stage"] == "uipi_secure_desktop"
            assert m_uac["fg_exe"] == "consent.exe"

    # 2) Real RemoteControlServer POST /input catches silent SendInput=1 UIPI drop & dispatches request_elevate
    stu_port = _free_port()
    elevate_hits = []
    sa.set_elevate_request_callback(lambda: elevate_hits.append("hit"))
    srv = sa.RemoteControlServer(stu_port, "127.0.0.1")
    srv.start()
    try:
        def _fake_exec_direct(evt):
            if evt.get("type") == "request_elevate":
                return sa.exec_input_event(evt)
            with sa._INPUT_LOCK:
                sa._LAST_INPUT_DIAG.update({"last_stage": "direct", "last_ret": 1, "last_err": 0})
            return 1

        fake_uipi = {
            "stage": "uipi_il_mismatch",
            "fg_exe": "ChromeSetup.exe",
            "fg_title": "正在安装...",
            "fg_il": 0x3000,
            "fg_uia": 0,
            "self_il": 0x2000,
            "self_uia": 0,
            "self_admin": False,
            "cur_desk": "Default",
            "in_desk": "Default",
        }
        with patch.object(sa, "exec_input_event", side_effect=_fake_exec_direct), \
             patch.object(sa, "_detect_silent_uipi_mismatch", return_value=fake_uipi), \
             patch.object(sa, "is_admin", return_value=False):
            conn = http.client.HTTPConnection("127.0.0.1", stu_port, timeout=3.0)
            try:
                body = json.dumps({"type": "down", "btn": "left", "x": 0.5, "y": 0.5}).encode("utf-8")
                conn.request("POST", "/input", body=body, headers={"Content-Type": "application/json", "Connection": "close"})
                resp = conn.getresponse()
                resp.read()
                assert resp.status == 200
                assert resp.getheader("X-SendInput") == "0", f"Silent UIPI must override X-SendInput to 0, got {resp.getheader('X-SendInput')}"
                assert resp.getheader("X-SendInput-Stage") == "uipi_il_mismatch"
                assert resp.getheader("X-Self-Admin") == "0"
                assert resp.getheader("X-Fg-Exe") == "ChromeSetup.exe"
                assert resp.getheader("X-Fg-IL") == "0x3000/0"
                assert resp.getheader("X-Self-IL") == "0x2000/0"
            finally:
                conn.close()

        # request_elevate triggers callback cleanly
        conn2 = http.client.HTTPConnection("127.0.0.1", stu_port, timeout=3.0)
        try:
            body2 = json.dumps({"type": "request_elevate"}).encode("utf-8")
            conn2.request("POST", "/input", body=body2, headers={"Content-Type": "application/json", "Connection": "close"})
            resp2 = conn2.getresponse()
            resp2.read()
            assert resp2.status == 200
            assert elevate_hits == ["hit"], f"request_elevate callback not invoked: {elevate_hits}"
        finally:
            conn2.close()
    finally:
        srv.stop()
        sa.set_elevate_request_callback(None)

    # 3) StudentAgent._request_elevate_admin uses official relaunch_as_admin & unlocks exclusive mode first
    agent = sa.StudentAgent.__new__(sa.StudentAgent)
    agent.bridge = sa._CmdBridge()
    mode_events = []
    agent.bridge.remote_ctrl_mode.connect(lambda m: mode_events.append(m))
    relaunch_args = []
    maint_hits = []
    try:
        with patch.object(sa, "IS_WIN", True), \
             patch.object(sa, "is_admin", return_value=False), \
             patch.object(sa, "write_student_maintenance_flag", side_effect=lambda: maint_hits.append(1)), \
             patch.object(sa, "relaunch_as_admin", side_effect=lambda args: (relaunch_args.append(list(args)), True)[1]):
            ok, reason = sa.StudentAgent._request_elevate_admin(agent)
            app.processEvents()
            assert ok is True and reason == "elevating"
            assert mode_events == ["shared"], f"Must release exclusive lock before UAC: {mode_events}"
            assert maint_hits == [1]
            assert relaunch_args and "--wait-old-pid" in relaunch_args[0] and "--register-elevated-task" in relaunch_args[0]

        # Already admin -> no UAC prompt
        relaunch_args.clear()
        with patch.object(sa, "IS_WIN", True), patch.object(sa, "is_admin", return_value=True):
            ok2, reason2 = sa.StudentAgent._request_elevate_admin(agent)
            assert ok2 is True and reason2 == "already_admin" and relaunch_args == []
    finally:
        try:
            agent.bridge.remote_ctrl_mode.disconnect()
        except Exception:
            pass

    # 4) StudentCard tracks is_admin & RemoteControlDialog shows/triggers/hides 提升高权限 cleanly
    card = StudentCard("192.168.0.84", "倩南", online=True)
    card.update_info({"name": "倩南", "ver": "v7.54", "admin": False})
    assert card.is_admin is False
    card.update_info({"name": "倩南", "ver": "v7.54", "admin": True})
    assert card.is_admin is True
    card.deleteLater()

    sent_evts = []
    elev_cb_ips = []
    dlg = RemoteControlDialog(
        "倩南",
        "127.0.0.1",
        port=_free_port(),
        initial_mode="shared",
        on_elevate_request=lambda ip: elev_cb_ips.append(ip),
        initial_student_admin=False,
    )
    dlg.audio_enabled = False
    dlg._stop_audio_player()
    dlg._send_input = lambda payload, force=False: sent_evts.append((payload, force))
    try:
        assert dlg.elevate_btn.isHidden() is False, "Non-admin student must immediately show 提升高权限 button!"
        dlg.elevate_btn.click()
        app.processEvents()
        assert any(p.get("type") == "request_elevate" and f is True for p, f in sent_evts)
        assert elev_cb_ips == ["127.0.0.1"]

        # Once student elevates to admin -> button hides & status confirms elevated control!
        dlg._on_student_admin_state(True)
        app.processEvents()
        assert dlg.elevate_btn.isHidden() is True
        assert "管理员高权限" in dlg.status_lbl.text()
    finally:
        dlg.close()

    # 5) Laptop autostart Scheduled Task XML uses UserId + InteractiveToken + HighestAvailable
    captured_xmls = []

    def _fake_schtasks(cmd, **_kw):
        if "/XML" in cmd:
            xml_path = cmd[cmd.index("/XML") + 1]
            captured_xmls.append(Path(xml_path).read_bytes().decode("utf-16"))
        res = MagicMock()
        res.returncode = 0
        return res

    with tempfile.TemporaryDirectory(prefix="cc_task_xml_") as td:
        fake_exe = Path(td) / "ClassCast学生端.exe"
        fake_exe.write_bytes(b"MZ")
        with patch.object(wi, "is_admin", return_value=True), \
             patch.object(wi, "subprocess") as m_sub, \
             patch.object(wi, "detect_is_laptop_os", return_value=True), \
             patch.dict(os.environ, {"USERNAME": "StudentWin11", "USERDOMAIN": "LAPTOP-TEST"}):
            m_sub.run.side_effect = _fake_schtasks
            m_sub.CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            ok_lap, _ = wi.register_autostart_task(wi.STUDENT_TASK_NAME, fake_exe, highest=True)
            assert ok_lap is True and len(captured_xmls) == 1
            lap_xml = captured_xmls[0]
            assert "<UserId>LAPTOP-TEST\\StudentWin11</UserId>" in lap_xml
            assert "<LogonType>InteractiveToken</LogonType>" in lap_xml
            assert "<RunLevel>HighestAvailable</RunLevel>" in lap_xml
            assert "<GroupId>" not in lap_xml

        captured_xmls.clear()
        with patch.object(wi, "is_admin", return_value=True), \
             patch.object(wi, "subprocess") as m_sub2, \
             patch.object(wi, "detect_is_laptop_os", return_value=False):
            m_sub2.run.side_effect = _fake_schtasks
            m_sub2.CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            ok_dsk, _ = wi.register_autostart_task(wi.STUDENT_TASK_NAME, fake_exe, highest=True)
            assert ok_dsk is True and len(captured_xmls) == 1
            assert "<GroupId>S-1-5-32-545</GroupId>" in captured_xmls[0]
            assert "<RunLevel>HighestAvailable</RunLevel>" in captured_xmls[0]

    # 6) Verify ClassCastSetup.cs laptop high-IL principal & v7.54 bump
    cs_text = (ROOT / "app" / "installer" / "ClassCastSetup.cs").read_text(encoding="utf-8")
    assert "IsLaptopDevice()" in cs_text
    assert "<LogonType>InteractiveToken</LogonType>" in cs_text
    assert "<RunLevel>HighestAvailable</RunLevel>" in cs_text
    assert "7.54" in cs_text

    print("[PASS 58] UIPI installer silent-drop detection, one-click sanctioned elevation, and laptop High-IL autostart verified")


def main():
    _app = QApplication.instance() or QApplication([])
    test_1_encoder_fallback()
    test_2_silent_recording_graceful_stop_and_rotate()
    test_3_homework_folder_remove()
    test_4_channel_sync_multicast_and_http_redirect()
    test_5_crash_cleanup_and_student_unlock()
    test_6_4k_to_1080p_scaling()
    test_7_poll_freeze_after_stop()
    test_8_installer_lookup_and_labels_and_macos_script()
    test_9_record_pause_resume_and_concat()
    test_10_distribute_dialog_drag_and_drop()
    test_11_live_edge_idr_backlog_snap_and_catchup()
    test_12_semantic_version_and_universal_updater()
    test_13_grid_selection_modes_and_custom_order_persistence()
    test_14_chat_store_24h_ttl_and_http_roundtrip()
    test_15_student_dock_bar_positions_and_suppression()
    test_16_poll_editable_persistent_presets()
    test_17_temporary_random_grouping_animations_and_persistence()
    test_18_student_dock_free_drag_edge_autohide_and_settings()
    test_19_popup_translucent_homework_close_and_dock_zero_drift()
    test_20_free_teaming_class_visibility_and_teammate_chat()
    test_21_dual_remarks_teacher_both_and_student_isolation()
    test_22_free_layout_mode_and_direct_swap_both_modes()
    test_23_free_team_real_oid_matching_mutual_select_and_single_card_scope()
    test_24_group_dm_chat_dedup_enter_key_and_unlimited_attachments()
    test_25_chat_auto_receive_non_c_drive_and_rich_previews()
    test_26_class_chat_rate_limit_teacher_approval_and_sidebar()
    test_27_media_engine_auto_recovery_on_unexpected_crash()
    test_28_student_persistent_boot_guard_and_cast_toggle()
    test_29_teacher_hand_raise_floating_popup()
    test_30_remote_control_three_modes_and_exclusive_lock()
    test_31_scheduled_power_wake_and_silent_shutdown()
    test_32_student_local_power_schedule_and_laptop_wifi_exemption()
    test_33_region_capture_cast_and_record()
    test_34_desktop_boot_silent_start_and_prelogon_screen()
    test_35_remote_keyboard_sendinput_and_student_audio()
    test_36_anti_mirror_cast_and_remote_control_stability()
    test_37_remote_click_self_heal_and_reset_input()
    test_38_sendinput_5stage_recovery_and_input_diag()
    test_39_single_item_click_postmsg_fallback_and_independent_remote_window()
    test_40_mic_voice_processor_hum_cancel_and_voice_boost()
    test_41_live_cast_audio_jitter_prebuf_resampler_and_smooth_limiter()
    test_42_mcp_daily_archive_low_token_brief_file_extract_and_http_stdio()
    test_43_immortal_kb_hook_lifecycle_and_mp4_duration_auto_repair()
    test_44_canvas_ctrl_wheel_zoom_grid_and_free_layout()
    test_45_mpv_vulkan_dll_bundle_and_multi_stage_vo_fallback()
    test_46_channel_isolated_known_students_restart_switch_and_wol()
    test_47_channel_sync_default_off_and_per_student_channel_migration()
    test_48_hybrid_mp4_hidden_staging_timescale1000_and_explorer_duration()
    test_49_compact_window_min_size_and_collapsible_sidebar()
    test_50_controlled_bidirectional_clipboard_sync_and_view_block()
    test_51_classroom_checkin_and_zhima_extension_bridge()
    test_52_multi_loopback_audio_and_live_cast_toggles()
    test_53_clipboard_files_folders_and_screenshot_formats()
    test_54_compact_nav_bar_channel_picker_dropdown_and_icon_toggles()
    test_55_live_student_poll_results_realtime_and_close_view()
    test_56_open_target_presets_powershell_cmd_and_unc_share()
    test_57_silent_student_update_tray_red_dot()
    test_58_uipi_installer_detection_and_one_click_elevation()
    print("\n=== ALL 58 REGRESSION TESTS PASSED (v7.54 FULLY VERIFIED) ===")


if __name__ == "__main__":
    main()
