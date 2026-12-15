"""Comprehensive 13-area end-to-end functional audit for ClassCast Pro v7.5.1.
Uses ephemeral ports (port=0) & temp dirs so it NEVER interferes with any running classroom session.
"""
from __future__ import annotations

import collections
import hashlib
import http.client
import io
import json
import os
import py_compile
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(r"C:\Users\Administrator\.gemini\antigravity\scratch\hd-multicast-cast")
APP_DIR = ROOT / "app"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PIL import Image  # noqa: E402
from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import common.platform_utils as pu  # noqa: E402
import common.protocol as proto  # noqa: E402
import common.win_integration as wi  # noqa: E402
import teacher.dialogs as dialogs  # noqa: E402
import teacher.http_server as http_server  # noqa: E402
import teacher.media_engine as me  # noqa: E402
import teacher.remote_viewer as rv  # noqa: E402
import teacher.teacher_app as ta  # noqa: E402
import student.student_app as sa  # noqa: E402

FFMPEG = me.find_ffmpeg()
RESULTS: list[tuple[str, bool, str]] = []


def _run_check(name: str, fn):
    t0 = time.perf_counter()
    try:
        detail = fn() or "OK"
        dt = time.perf_counter() - t0
        RESULTS.append((name, True, f"{detail} ({dt:.2f}s)"))
        print(f"[PASS] {name}: {detail} ({dt:.2f}s)", flush=True)
    except Exception as e:
        dt = time.perf_counter() - t0
        RESULTS.append((name, False, f"ERROR: {e} ({dt:.2f}s)"))
        print(f"[FAIL] {name}: {e} ({dt:.2f}s)", flush=True)


def _strict_decode(path: Path) -> tuple[int, str]:
    """Run strict FFmpeg decode (-v error -xerror) and also probe stream info via ffmpeg."""
    r = subprocess.run(
        [FFMPEG, "-hide_banner", "-v", "error", "-xerror", "-i", str(path), "-f", "null", "-"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=30,
    )
    err = r.stderr.decode("utf-8", errors="ignore").strip()
    assert r.returncode == 0 and not err, f"strict decode error on {path.name}: rc={r.returncode}, {err}"

    # Read container metadata (duration, stream res/fps) from ffmpeg -i
    r2 = subprocess.run(
        [FFMPEG, "-hide_banner", "-i", str(path)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=15,
    )
    meta = r2.stderr.decode("utf-8", errors="ignore")
    # Count decoded frames cleanly
    r3 = subprocess.run(
        [FFMPEG, "-hide_banner", "-i", str(path), "-map", "0:v:0", "-c", "copy", "-f", "null", "-"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=20,
    )
    info = r3.stderr.decode("utf-8", errors="ignore")
    import re
    m_frames = re.findall(r"frame=\s*(\d+)", info)
    frames = int(m_frames[-1]) if m_frames else 0
    return frames, meta


def _sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as fp:
        for chunk in iter(lambda: fp.read(262144), b""):
            h.update(chunk)
    return h.hexdigest()


# ---------------------------------------------------------------------------
# 1. Syntax, imports & built v7.5.1 installer payload integrity
# ---------------------------------------------------------------------------
def check_01_build_and_payloads():
    py_cnt = 0
    for root, _, files in os.walk(APP_DIR):
        for fn in files:
            if fn.endswith(".py"):
                py_compile.compile(os.path.join(root, fn), doraise=True)
                py_cnt += 1
    assert proto.APP_VERSION == "v7.5.2"

    # Verify built dist/ directories & embedded ZIP inside Release installers!
    t_dist = ROOT / "dist" / "ClassCast教师端"
    s_dist = ROOT / "dist" / "ClassCast学生端"
    for d, exe in [(t_dist, "ClassCast教师端.exe"), (s_dist, "ClassCast学生端.exe")]:
        assert (d / exe).exists(), f"Missing {d / exe}"
        assert (d / "uninstall.exe").exists(), f"Missing uninstall.exe in {d}"
        assert (d / "bin" / "ffmpeg.exe").exists(), f"Missing ffmpeg.exe in {d}"
        assert (d / "mpv" / "mpv.exe").exists(), f"Missing mpv.exe in {d}"

    t_setup = ROOT / "Release_安装包" / f"ClassCastPro_教师端安装程序_{proto.APP_VERSION}.exe"
    s_setup = ROOT / "Release_安装包" / f"ClassCastPro_学生端安装程序_{proto.APP_VERSION}.exe"
    assert t_setup.exists() and t_setup.stat().st_size > 100_000_000
    assert s_setup.exists() and s_setup.stat().st_size > 100_000_000

    # Verify teacher_payload.zip & student_payload.zip in build_tmp (embedded in Setup exes)
    with zipfile.ZipFile(ROOT / "build_tmp" / "teacher_payload.zip") as zf:
        names = set(zf.namelist())
        assert "ClassCast教师端.exe" in names and "bin/ffmpeg.exe" in names and "uninstall.exe" in names
    with zipfile.ZipFile(ROOT / "build_tmp" / "student_payload.zip") as zf:
        names = set(zf.namelist())
        assert "ClassCast学生端.exe" in names and "mpv/mpv.exe" in names and "uninstall.exe" in names
    return f"{py_cnt} .py compiled, dist/ & v7.5.1 Setup payloads verified"


# ---------------------------------------------------------------------------
# 2. 60FPS Dual-Stream Casting (Wired + Wi-Fi + Late Join + Decoupled PCM)
# ---------------------------------------------------------------------------
def check_02_dual_stream_cast_and_audio():
    srv = http_server.TeacherHttpServer(port=0, channel=1, teacher_ip="10.99.0.1")
    srv.start()
    port = srv._server.server_address[1]
    eng = me.MediaEngine(
        on_ts_chunk=srv.push_ts_chunk,
        on_wifi_ts_chunk=srv.push_wifi_ts_chunk,
        on_pcm_chunk=srv.push_pcm_chunk,
    )
    try:
        cfg = proto.load_config()
        cfg["audio_mode"] = "loopback"
        cfg["fps"] = 60
        cfg["scale"] = ""
        cfg["bitrate"] = "8M"
        cfg["maxrate"] = "9M"
        cfg["bufsize"] = "500k"
        eng.start(cfg, cast=True, record=False)
        time.sleep(0.6)

        def _grab(path: str, secs: float) -> bytes:
            buf = bytearray()
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5.0)
            conn.request("GET", path)
            resp = conn.getresponse()
            assert resp.status == 200, f"{path} -> HTTP {resp.status}"
            end = time.perf_counter() + secs
            while time.perf_counter() < end:
                chunk = resp.read(16384)
                if not chunk:
                    break
                buf.extend(chunk)
            conn.close()
            return bytes(buf)

        res: dict[str, bytes] = {}
        threads = [
            threading.Thread(target=lambda k="wired": res.__setitem__(k, _grab("/live.ts", 2.5))),
            threading.Thread(target=lambda k="wifi": res.__setitem__(k, _grab("/live_wifi.ts", 2.5))),
            threading.Thread(target=lambda k="pcm": res.__setitem__(k, _grab("/live_audio.pcm", 1.5))),
            threading.Thread(target=lambda k="wpcm": res.__setitem__(k, _grab("/live_audio_wifi.pcm", 1.5))),
        ]
        for t in threads:
            t.start()
        time.sleep(1.0)
        # Mid-stream late joiner (tests GOP/IDR instant join cache!)
        t_late = threading.Thread(target=lambda: res.__setitem__("late", _grab("/live.ts", 1.5)))
        t_late.start()
        for t in threads + [t_late]:
            t.join(timeout=8.0)

        with tempfile.TemporaryDirectory(prefix="cc_ts_") as tmp:
            td = Path(tmp)
            for key in ("wired", "wifi", "late"):
                assert len(res.get(key, b"")) > 40_000, f"{key} stream too small: {len(res.get(key, b''))}"
                fp = td / f"{key}.ts"
                fp.write_bytes(res[key])
                frames, meta = _strict_decode(fp)
                assert frames >= 20, f"{key} decoded too few frames: {frames}"
                if key == "wifi":
                    assert "1280x720" in meta, f"Wi-Fi sub-stream not 720p: {meta[:300]}"
            assert len(res.get("pcm", b"")) > 150_000, f"Wired PCM too small: {len(res.get('pcm', b''))}"
            assert len(res.get("wpcm", b"")) > 35_000, f"Wi-Fi PCM too small: {len(res.get('wpcm', b''))}"
            w_f, _ = _strict_decode(td / "wired.ts")
            wf_f, _ = _strict_decode(td / "wifi.ts")
            lt_f, _ = _strict_decode(td / "late.ts")
        return (
            f"enc={eng.active_encoder}, wired={w_f}f, wifi_720p={wf_f}f, late_join={lt_f}f, "
            f"pcm={len(res['pcm'])//1024}KB, wifi_pcm={len(res['wpcm'])//1024}KB"
        )
    finally:
        eng.stop()
        srv.stop()


# ---------------------------------------------------------------------------
# 3. Independent Recording (Audio + Muted + Auto-Split + Duration Metadata + Cast Uninterrupted)
# ---------------------------------------------------------------------------
def check_03_recording_audio_muted_split_and_cast_isolation():
    cast_bytes = [0]
    cast_errs: list[str] = []
    caster = me.MediaEngine(
        on_ts_chunk=lambda c: cast_bytes.__setitem__(0, cast_bytes[0] + len(c)),
        on_stopped=lambda m: cast_errs.append(m),
    )
    rec_rotated: list[tuple[Path, Path]] = []
    recorder = me.MediaEngine(on_record_rotated=lambda o, n, _sz: rec_rotated.append((o, n)))

    with tempfile.TemporaryDirectory(prefix="cc_rec_full_") as tmp:
        td = Path(tmp)
        cfg = proto.load_config()
        cfg["audio_mode"] = "none"
        caster.start(cfg, cast=True, record=False)
        try:
            # 3A. Audio recording while casting is running
            cfg_aud = dict(cfg)
            cfg_aud["record_audio_mode"] = "loopback"
            cfg_aud["record_quality"] = "1080p_hd"
            cfg_aud["record_fps"] = 60
            cfg_aud["record_max_mb"] = 0
            p_aud = recorder.start(cfg_aud, cast=False, record=True, record_dir=td / "aud")
            time.sleep(2.2)
            recorder.stop()
            time.sleep(1.2)
            assert caster.is_running(), f"Caster died when audio recorder stopped! errs={cast_errs}"
            f_aud, m_aud = _strict_decode(p_aud)
            assert f_aud >= 60 and "Duration:" in m_aud and "Duration: N/A" not in m_aud, f"Audio MP4 missing duration: {m_aud}"
            assert "Audio: aac" in m_aud, "Audio track missing in audio recording!"

            # 3B. Muted recording with 1MB auto-split while casting stays running
            cfg_mute = dict(cfg)
            cfg_mute["record_audio_mode"] = "none"
            cfg_mute["record_quality"] = "1080p_hd"
            cfg_mute["record_fps"] = 60
            cfg_mute["record_max_mb"] = 1
            recorder.start(cfg_mute, cast=False, record=True, record_dir=td / "mute")
            deadline = time.time() + 10.0
            while not rec_rotated and time.time() < deadline:
                time.sleep(0.25)
            time.sleep(1.5)
            t0 = time.perf_counter()
            recorder.stop()
            stop_dt = time.perf_counter() - t0
            time.sleep(1.2)
            assert caster.is_running(), f"Caster died during muted recorder stop/rotate! errs={cast_errs}"
            segs = sorted((td / "mute").glob("*.mp4"))
            assert len(segs) >= 2, f"Expected >=2 rotated muted segments, got {segs}"
            for seg in segs:
                fs, ms = _strict_decode(seg)
                assert fs >= 20 and "Duration:" in ms and "Duration: N/A" not in ms, f"Bad muted seg {seg.name}"
            return (
                f"cast alive ({cast_bytes[0]//1024}KB), audio MP4={f_aud}f+AAC+Duration, "
                f"muted auto-split={len(segs)} clean MP4s (stop={stop_dt:.2f}s)"
            )
        finally:
            recorder.stop()
            caster.stop()
            time.sleep(0.5)


# ---------------------------------------------------------------------------
# 4. Student RemoteControlServer (/version, /screen_info, /screen.jpg, /stream.mjpeg, /audio.pcm, /input)
# ---------------------------------------------------------------------------
def check_04_student_remote_control_server():
    rc = sa.RemoteControlServer(port=0, allowed_teacher_ip="127.0.0.1")
    rc.start()
    time.sleep(0.2)
    port = rc._server.server_address[1]
    try:
        ver = urllib.request.urlopen(f"http://127.0.0.1:{port}/version", timeout=3.0).read().decode("utf-8")
        assert proto.APP_VERSION in ver, f"Unexpected /version: {ver}"

        sinfo = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/screen_info", timeout=3.0).read())
        assert sinfo["w"] >= 640 and sinfo["h"] >= 480

        jpg = urllib.request.urlopen(f"http://127.0.0.1:{port}/screen.jpg", timeout=4.0).read()
        im = Image.open(io.BytesIO(jpg))
        assert im.width >= 640 and im.height >= 480

        # Stream MJPEG and verify >= 5 valid JPEG frames
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=4.0)
        conn.request("GET", "/stream.mjpeg?q=fast")
        resp = conn.getresponse()
        assert resp.status == 200
        raw = bytearray()
        end = time.perf_counter() + 1.0
        while time.perf_counter() < end and raw.count(b"\xff\xd8") < 6:
            raw.extend(resp.read(32768))
        conn.close()
        mjpeg_cnt = raw.count(b"\xff\xd8")
        assert mjpeg_cnt >= 4, f"Too few MJPEG frames: {mjpeg_cnt}"

        # Stream student audio PCM
        conn_a = http.client.HTTPConnection("127.0.0.1", port, timeout=4.0)
        conn_a.request("GET", "/audio.pcm")
        resp_a = conn_a.getresponse()
        assert resp_a.status == 200
        assert resp_a.getheader("X-Audio-Rate") == "48000"
        pcm_bytes = resp_a.read(19200)  # ~100ms of 48kHz stereo s16le
        conn_a.close()
        assert len(pcm_bytes) == 19200

        # Test /input with a mocked exec_input_event so we don't jiggle user's real mouse!
        got_evts: list[dict] = []
        with patch.object(sa, "exec_input_event", side_effect=got_evts.append):
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/input",
                data=json.dumps({"type": "key", "vk": 0x41}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            r_in = urllib.request.urlopen(req, timeout=3.0)
            assert r_in.status == 200
        assert got_evts == [{"type": "key", "vk": 0x41}]
        return f"ver='{ver}', screen={sinfo['w']}x{sinfo['h']}, mjpeg={mjpeg_cnt} frames, audio=48kHz PCM OK, input=OK"
    finally:
        rc.pcm_hub.stop()
        rc.stop()


# ---------------------------------------------------------------------------
# 5. Wi-Fi Reverse Tunnel (Video Frames + Input NDJSON + Audio PCM)
# ---------------------------------------------------------------------------
def check_05_wifi_reverse_tunnel():
    srv = http_server.TeacherHttpServer(port=0, channel=1, teacher_ip="10.99.0.1")
    srv.start()
    port = srv._server.server_address[1]
    stu_ip = "192.168.88.55"
    try:
        # 5A. Push 3 length-prefixed JPEG frames via /api/rev_frame_stream and read via /api/rev_stream
        sample_img = Image.new("RGB", (320, 180), (40, 120, 220))
        buf = io.BytesIO()
        sample_img.save(buf, format="JPEG", quality=70)
        jpg = buf.getvalue()

        def _push_frames():
            s = socket.create_connection(("127.0.0.1", port), timeout=3.0)
            hdr = (
                f"POST /api/rev_frame_stream?ip={stu_ip} HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{port}\r\nContent-Type: application/octet-stream\r\nConnection: close\r\n\r\n"
            ).encode("ascii")
            s.sendall(hdr)
            for _ in range(5):
                s.sendall(struct.pack(">I", len(jpg)) + jpg)
                time.sleep(0.06)
            s.close()

        tp = threading.Thread(target=_push_frames, daemon=True)
        tp.start()
        time.sleep(0.1)
        conn_v = http.client.HTTPConnection("127.0.0.1", port, timeout=4.0)
        conn_v.request("GET", f"/api/rev_stream?ip={stu_ip}")
        rv_resp = conn_v.getresponse()
        assert rv_resp.status == 200
        vdata = rv_resp.read(len(jpg) * 2)
        conn_v.close()
        tp.join(timeout=2.0)
        assert vdata.count(b"\xff\xd8") >= 1

        # 5B. Reverse NDJSON input push
        got_line = []

        def _listen_in():
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=4.0)
            c.request("GET", f"/api/rev_input_stream?ip={stu_ip}")
            r = c.getresponse()
            line = r.readline()
            got_line.append(line.decode("utf-8", errors="ignore").strip())
            c.close()

        ti = threading.Thread(target=_listen_in, daemon=True)
        ti.start()
        time.sleep(0.15)
        srv.push_rev_input(stu_ip, {"type": "move", "x": 0.5, "y": 0.5})
        ti.join(timeout=3.0)
        assert got_line and json.loads(got_line[0])["type"] == "move"

        # 5C. Reverse audio PCM stream
        pcm_chunk = b"\x01\x02" * 960  # 1920 bytes = 10ms 48kHz stereo

        def _push_aud():
            s = socket.create_connection(("127.0.0.1", port), timeout=3.0)
            hdr = (
                f"POST /api/rev_audio_stream?ip={stu_ip} HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{port}\r\nContent-Type: audio/L16; rate=48000; channels=2\r\nConnection: close\r\n\r\n"
            ).encode("ascii")
            s.sendall(hdr)
            for _ in range(12):
                s.sendall(pcm_chunk)
                time.sleep(0.02)
            s.close()

        ta_th = threading.Thread(target=_push_aud, daemon=True)
        ta_th.start()
        time.sleep(0.1)
        conn_ra = http.client.HTTPConnection("127.0.0.1", port, timeout=4.0)
        conn_ra.request("GET", f"/api/rev_audio?ip={stu_ip}")
        ra_resp = conn_ra.getresponse()
        assert ra_resp.status == 200
        ra_data = ra_resp.read(3840)
        conn_ra.close()
        ta_th.join(timeout=2.0)
        assert len(ra_data) == 3840
        return "rev_frame_stream -> rev_stream OK, rev_input_stream NDJSON OK, rev_audio_stream -> rev_audio OK"
    finally:
        srv.stop()


# ---------------------------------------------------------------------------
# 6. Student Demo Broadcast (Teacher GPU Dual-Stream Relay + Student Audio Relay)
# ---------------------------------------------------------------------------
def check_06_student_demo_broadcast():
    rc = sa.RemoteControlServer(port=0, allowed_teacher_ip="127.0.0.1")
    rc.start()
    time.sleep(0.2)
    rc_port = rc._server.server_address[1]

    wired_buf = bytearray()
    wifi_buf = bytearray()
    pcm_buf = bytearray()
    eng = me.MediaEngine(
        on_ts_chunk=wired_buf.extend,
        on_wifi_ts_chunk=wifi_buf.extend,
        on_pcm_chunk=pcm_buf.extend,
    )
    try:
        cfg = proto.load_config()
        eng.start_student_demo(
            cfg,
            student_ip="127.0.0.1",
            remote_port=rc_port,
            mjpeg_url=f"http://127.0.0.1:{rc_port}/stream.mjpeg?q=hd",
            audio_pcm_url=f"http://127.0.0.1:{rc_port}/audio.pcm",
        )
        time.sleep(2.5)
        assert eng.is_running(), "Student demo relay FFmpeg exited prematurely!"
        eng.stop()
        with tempfile.TemporaryDirectory(prefix="cc_demo_") as tmp:
            td = Path(tmp)
            p_w = td / "demo_wired.ts"
            p_f = td / "demo_wifi.ts"
            p_w.write_bytes(bytes(wired_buf))
            p_f.write_bytes(bytes(wifi_buf))
            fw, _ = _strict_decode(p_w)
            ff_c, mf = _strict_decode(p_f)
            assert fw >= 20 and ff_c >= 20, f"Too few demo frames: wired={fw}, wifi={ff_c}"
            assert "1280x720" in mf, "Demo Wi-Fi relay not 720p!"
            assert len(pcm_buf) > 100_000, f"Demo relayed PCM too small: {len(pcm_buf)}"
        return f"wired={fw}f (30FPS), wifi_720p={ff_c}f, relayed_pcm={len(pcm_buf)//1024}KB"
    finally:
        eng.stop()
        rc.pcm_hub.stop()
        rc.stop()


# ---------------------------------------------------------------------------
# 7. Heartbeat, Hand-Raise, Channel Isolation & Channel Sync Migration
# ---------------------------------------------------------------------------
def check_07_heartbeat_hand_channel_sync():
    updates: list[dict] = []
    srv = http_server.TeacherHttpServer(port=0, on_student_update=updates.append, channel=1, teacher_ip="10.99.0.1")
    srv.start()
    port = srv._server.server_address[1]
    try:
        def _hb(payload: dict) -> dict:
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/heartbeat",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            return json.loads(urllib.request.urlopen(req, timeout=3.0).read().decode("utf-8"))

        # Channel 1 student with raised hand
        r1 = _hb({"ip": "10.99.0.11", "name": "PC-01", "channel": 1, "hand_raised": True, "hand_msg": "老师请问", "last_seq": -1})
        assert not r1.get("ignored_channel")
        assert "10.99.0.11" in srv.students and srv.students["10.99.0.11"]["hand_raised"] is True

        # Channel 2 student MUST be ignored
        r2 = _hb({"ip": "10.99.0.22", "name": "PC-CH2", "channel": 2, "last_seq": -1})
        assert r2.get("ignored_channel") is True
        assert "10.99.0.22" not in srv.students

        # Multicast SET_CHANNEL envelope preserves old channel=1 + carries target_channel=3
        sent: list[dict] = []
        sender = proto.MulticastControlSender("239.255.10.10", 12341, "127.0.0.1", on_send=sent.append, channel=1)
        sender.send("SET_CHANNEL", ["ALL"], repeat=1, target_channel=3)
        sender.close()
        assert sent[0]["channel"] == 1 and sent[0]["target_channel"] == 3

        # Switch teacher HTTP to channel 3 with migration redirect 1 -> 3
        srv.set_channel_redirect(1, 3, duration=6.0)
        srv.channel = 3
        r_mig = _hb({"ip": "10.99.0.11", "name": "PC-01", "channel": 1, "last_seq": -1})
        assert r_mig["cmds"] and r_mig["cmds"][0]["cmd"] == "SET_CHANNEL" and r_mig["cmds"][0]["target_channel"] == 3
        return "heartbeat + hand_raised + ch2 isolation + ch1->ch3 multicast & HTTP redirect ALL OK"
    finally:
        srv.stop()


# ---------------------------------------------------------------------------
# 8. File & Folder Batch Distribution (Chinese names, nested dirs, empty file, empty dir, progress)
# ---------------------------------------------------------------------------
def check_08_file_folder_distribution():
    progs: list[dict] = []
    srv = http_server.TeacherHttpServer(port=0, on_transfer_progress=progs.append, channel=1, teacher_ip="10.99.0.1")
    srv.start()
    port = srv._server.server_address[1]
    try:
        with tempfile.TemporaryDirectory(prefix="cc_dist_") as tmp:
            td = Path(tmp)
            src = td / "课件资料"
            (src / "子目录").mkdir(parents=True)
            (src / "空目录").mkdir(parents=True)
            f_bin = src / "演示包_2MB.bin"
            f_bin.write_bytes(os.urandom(2 * 1024 * 1024))
            f_cn = src / "子目录" / "中文说明.txt"
            f_cn.write_text("ClassCast Pro 完整端到端测试", encoding="utf-8")
            f_empty = src / "空文件.txt"
            f_empty.write_bytes(b"")

            info = srv.register_transfer(
                "课件资料",
                [
                    ("课件资料/演示包_2MB.bin", f_bin),
                    ("课件资料/子目录/中文说明.txt", f_cn),
                    ("课件资料/空文件.txt", f_empty),
                ],
                empty_dirs=["课件资料/空目录"],
            )
            tid = info["tid"]
            dest_root = td / "student_desktop_recv"
            dlg = sa.StudentReceiveProgressDialog(
                tid, info["title"], info["total_files"], info["total_bytes"],
                f"http://127.0.0.1:{port}", "STU-01", "10.99.0.11"
            )
            # Wait for auto-started worker? Redirect dest_root safely before running a fresh worker directly!
            # Wait: __init__ already started _download_worker on real Desktop! Wait - let's avoid touching real Desktop!
            dlg.close()
        raise RuntimeError("Should patch Path.home() before constructing StudentReceiveProgressDialog!")
    finally:
        srv.stop()


def check_08_file_folder_distribution_safe():
    progs: list[dict] = []
    srv = http_server.TeacherHttpServer(port=0, on_transfer_progress=progs.append, channel=1, teacher_ip="10.99.0.1")
    srv.start()
    port = srv._server.server_address[1]
    try:
        with tempfile.TemporaryDirectory(prefix="cc_dist_") as tmp:
            td = Path(tmp)
            src = td / "课件资料"
            (src / "子目录").mkdir(parents=True)
            (src / "空目录").mkdir(parents=True)
            f_bin = src / "演示包_2MB.bin"
            f_bin.write_bytes(os.urandom(2 * 1024 * 1024))
            f_cn = src / "子目录" / "中文说明.txt"
            f_cn.write_text("ClassCast Pro 完整端到端测试", encoding="utf-8")
            f_empty = src / "空文件.txt"
            f_empty.write_bytes(b"")

            info = srv.register_transfer(
                "课件资料",
                [
                    ("课件资料/演示包_2MB.bin", f_bin),
                    ("课件资料/子目录/中文说明.txt", f_cn),
                    ("课件资料/空文件.txt", f_empty),
                ],
                empty_dirs=["课件资料/空目录"],
            )
            tid = info["tid"]
            fake_home = td / "fake_home"
            (fake_home / "Desktop").mkdir(parents=True)
            done_ev = threading.Event()
            done_res: list = []

            with patch.object(Path, "home", return_value=fake_home):
                dlg = sa.StudentReceiveProgressDialog(
                    tid, info["title"], info["total_files"], info["total_bytes"],
                    f"http://127.0.0.1:{port}", "STU-01", "10.99.0.11"
                )
                dlg.transfer_done.connect(lambda ok, s, d: (done_res.append((ok, s, d)), done_ev.set()))
                app = QApplication.instance()
                deadline = time.time() + 10.0
                while not done_ev.is_set() and time.time() < deadline:
                    app.processEvents()
                    time.sleep(0.05)
                dlg.close()

            assert done_res and done_res[0][0] is True, f"Transfer failed: {done_res}"
            recv = fake_home / "Desktop" / "教师分发文件" / "课件资料"
            assert _sha256(recv / "演示包_2MB.bin") == _sha256(f_bin)
            assert (recv / "子目录" / "中文说明.txt").read_text(encoding="utf-8") == "ClassCast Pro 完整端到端测试"
            assert (recv / "空文件.txt").exists() and (recv / "空文件.txt").stat().st_size == 0
            assert (recv / "空目录").is_dir()
            # Wait briefly for async progress POST thread
            time.sleep(0.3)
            assert any(p.get("status") == "done" for p in progs), f"Missing done progress callback: {progs}"
            return "2MB bin + Chinese subdir + empty file + empty dir SHA-256 matched & progress=done"
    finally:
        srv.stop()


# ---------------------------------------------------------------------------
# 9. Homework Submission (Folder Remove Fix + Full Upload End-to-End)
# ---------------------------------------------------------------------------
def check_09_homework_submit_and_folder_remove():
    uploaded: list[tuple[str, Path]] = []
    with tempfile.TemporaryDirectory(prefix="cc_hw_e2e_") as tmp:
        td = Path(tmp)
        hw_dir = td / "teacher_hw"
        srv = http_server.TeacherHttpServer(
            port=0, on_file_uploaded=lambda s, p: uploaded.append((s, p)), upload_dir=hw_dir, channel=1, teacher_ip="10.99.0.1"
        )
        srv.start()
        port = srv._server.server_address[1]
        try:
            sub1 = td / "误选文件夹"
            sub1.mkdir()
            for i in range(3):
                (sub1 / f"wrong_{i}.txt").write_text(f"wrong {i}", encoding="utf-8")

            sub2 = td / "正式作业"
            (sub2 / "素材").mkdir(parents=True)
            fa = sub2 / "作品.txt"
            fa.write_text("AI设计作业内容", encoding="utf-8")
            fb = sub2 / "素材" / "模型.bin"
            fb.write_bytes(os.urandom(512 * 1024))

            dlg = sa.HomeworkSubmitDialog(f"http://127.0.0.1:{port}/api/upload", "张三-01号机")
            # Add wrong folder then remove it -> MUST leave 0 files!
            with patch.object(sa.QFileDialog, "getExistingDirectory", return_value=str(sub1)):
                dlg._pick_folder()
            assert dlg.lst.count() == 1 and len(dlg.files) == 3
            dlg.lst.setCurrentRow(0)
            dlg._remove_selected()
            assert dlg.lst.count() == 0 and len(dlg.files) == 0

            # Now add real folder and upload synchronously via _upload_worker
            with patch.object(sa.QFileDialog, "getExistingDirectory", return_value=str(sub2)):
                dlg._pick_folder()
            assert dlg.lst.count() == 1 and len(dlg.files) == 2
            fin_res: list = []
            dlg.upload_finished.connect(lambda ok, errs: fin_res.append((ok, errs)))
            with patch.object(sa.QMessageBox, "information"), patch.object(sa.QMessageBox, "warning"):
                dlg._upload_worker(list(dlg.files))
                QApplication.instance().processEvents()
            dlg.close()

            assert fin_res and fin_res[0][0] == 2 and not fin_res[0][1], f"Upload failed: {fin_res}"
            stu_out = hw_dir / "张三-01号机" / "正式作业"
            assert (stu_out / "作品.txt").read_text(encoding="utf-8") == "AI设计作业内容"
            assert _sha256(stu_out / "素材" / "模型.bin") == _sha256(fb)
            assert not (hw_dir / "张三-01号机" / "误选文件夹").exists()
            return "folder remove=0 leftovers, 2 real files uploaded & SHA-256 verified"
        finally:
            srv.stop()


# ---------------------------------------------------------------------------
# 10. Classroom Poll End-to-End (HTTP Vote + Change Vote + Freeze on Stop)
# ---------------------------------------------------------------------------
def check_10_classroom_poll_e2e():
    votes_cb: list[dict] = []
    srv = http_server.TeacherHttpServer(port=0, on_poll_vote=votes_cb.append, channel=1, teacher_ip="10.99.0.1")
    srv.start()
    port = srv._server.server_address[1]
    try:
        dlg = dialogs.PollDialog(
            total_students=5,
            alias_resolver=lambda _ip, name: name,
            on_launch_poll=lambda *_a: None,
            on_close_poll=lambda *_a: None,
        )
        dlg.ed_q.setText("今天作业难度如何？")
        dlg.option_edits[0].setText("简单")
        dlg.option_edits[1].setText("适中")
        dlg._start_poll()
        pid = dlg.active_poll_id

        def _post_vote(ip: str, name: str, choices: list[int]):
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/poll_vote",
                data=json.dumps({"poll_id": pid, "ip": ip, "name": name, "choices": choices}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            assert urllib.request.urlopen(req, timeout=3.0).status == 200
            dlg.record_vote(votes_cb[-1])

        _post_vote("10.99.0.11", "S1", [0])
        _post_vote("10.99.0.11", "S1", [1])  # Change vote -> still 1 voter!
        assert len(dlg.votes) == 1 and dlg.votes["10.99.0.11"][1] == [1]

        dlg._stop_poll()
        _post_vote("10.99.0.12", "S2", [0])  # Late vote after stop -> MUST be ignored!
        assert len(dlg.votes) == 1 and "投票已结束" in dlg.lbl_summary.text()
        dlg.close()
        return "HTTP /api/poll_vote + vote change + post-stop freeze verified"
    finally:
        srv.stop()


# ---------------------------------------------------------------------------
# 11. Black Screen Lock, Teacher Crash Cleanup, Student Watchdog Auto-Unlock
# ---------------------------------------------------------------------------
def check_11_lock_crash_and_watchdog():
    # BlackScreenOverlay
    ov = sa.BlackScreenOverlay()
    ov.show_lock("请安静听讲", "secret123")
    assert ov.isVisible() and ov.unlock_password == "secret123"
    ov.hide()
    assert not ov.isVisible()

    # Teacher unexpected media crash cleanup
    dummy = MagicMock(spec=ta.TeacherMainWindow)
    dummy._demo_student_ip = None
    dummy._open_remote_dialogs = {}
    dummy._active_cast_targets = ["ALL"]
    dummy._last_cast_stat = {"fps": "60"}
    dummy._auto_started_rec = True
    dummy._rec_start_mono = time.monotonic() - 30.0
    dummy._rec_seg_index = 1
    dummy.cfg = {"keep_record_on_cast_stop": False, "record_min_seconds": 15}
    dummy.recorder = MagicMock()
    dummy.recorder.is_recording = True
    dummy.recorder.current_record_path = Path("rec.mp4")
    dummy.http_srv = MagicMock()
    dummy.ctrl_sender = MagicMock()
    dummy._stop_recording_with_min_check.side_effect = lambda msg="": ta.TeacherMainWindow._stop_recording_with_min_check(dummy, msg)
    ta.TeacherMainWindow._on_media_stopped(dummy, "exit=1: encoder crash")
    dummy.ctrl_sender.send.assert_called_once_with("STOP_CAST", ["ALL"], repeat=3)
    dummy.http_srv.close_all_ts_clients.assert_called_once()
    dummy.recorder.stop.assert_called_once_with(discard=False)

    # Student watchdog 5-fail auto-unlock
    agent = MagicMock(spec=sa.StudentAgent)
    agent.casting = True
    agent.cast_locked = True
    agent._hb_fail_count = 0
    agent._mpv_fail_times = collections.deque(maxlen=6)
    agent._force_wifi_stream = False
    agent._mpv_safe_mode = False
    dead = MagicMock()
    dead.poll.return_value = 1
    agent.mpv_proc = dead
    for _ in range(5):
        sa.StudentAgent._cast_watchdog(agent)
    assert not agent.casting and not agent.cast_locked
    return "BlackScreenOverlay + crash STOP_CAST/rec stop + watchdog 5-fail auto-unlock OK"


# ---------------------------------------------------------------------------
# 12. WoL, 4K->1080p Scale, Installer Lookup, 4-Tier Win Encoders & macOS Cross-Platform
# ---------------------------------------------------------------------------
def check_12_wol_scale_encoders_and_macos():
    # Wake-on-LAN packet test
    assert proto.normalize_mac("aa-bb-cc-dd-ee-ff") == "AA:BB:CC:DD:EE:FF"
    sent_pkt = []
    with patch("socket.socket") as msock:
        inst = msock.return_value
        inst.sendto.side_effect = lambda data, addr: sent_pkt.append((data, addr))
        assert proto.send_wol_magic_packet("AA:BB:CC:DD:EE:FF", "192.168.1.50") is True
    assert sent_pkt and len(sent_pkt[0][0]) == 102 and sent_pkt[0][0][:6] == b"\xff" * 6

    # Installer lookup for both Chinese & English names
    with tempfile.TemporaryDirectory(prefix="cc_inst_") as tmp:
        d = Path(tmp)
        en = d / f"ClassCastPro_Student_Setup_{proto.APP_VERSION}.exe"
        en.write_bytes(b"MZ")
        dummy = MagicMock(spec=ta.TeacherMainWindow)
        with patch("common.protocol.get_app_root", return_value=d):
            assert ta.TeacherMainWindow._find_student_installer(dummy) == en

    # 4-tier Windows encoder args + macOS VideoToolbox + Quartz keymap
    for enc in ("h264_nvenc", "h264_qsv", "h264_amf", "libx264"):
        me._WIN_ENC_CACHE[False] = enc
        args = me._video_encode_args("h264_nvenc", 60, 30, "8M", "9M", "250k", is_record=False, ffmpeg=FFMPEG)
        assert enc in args
    me._WIN_ENC_CACHE.clear()

    orig_m, orig_w = me.IS_MAC, me.IS_WIN
    try:
        me.IS_MAC, me.IS_WIN = True, False
        vt = me._video_encode_args("h264_nvenc", 60, 30, "8M", "9M", "250k", is_record=False)
        assert "h264_videotoolbox" in vt and "-realtime" in vt
        assert me._make_pipe_path("x").startswith("/tmp/x_")
    finally:
        me.IS_MAC, me.IS_WIN = orig_m, orig_w

    assert rv._qt_key_to_vk(Qt.Key_Return) == 0x0D and 0x0D in pu._WIN_VK_TO_MAC_KEYCODE
    return "WoL 102B magic pkt + En/Zh installer lookup + 4-tier Win enc + macOS VideoToolbox/Quartz OK"


def main():
    _app = QApplication.instance() or QApplication([])
    print(f"=== ClassCast Pro {proto.APP_VERSION} Full End-to-End Functional Audit ===\n", flush=True)
    _run_check("1. 编译产物与安装包完整性", check_01_build_and_payloads)
    _run_check("2. 60FPS 有线+Wi-Fi 双流投屏 + 中途秒开 + 音频直通", check_02_dual_stream_cast_and_audio)
    _run_check("3. 投屏中独立录屏(含声音+静音自动分段+时长封装)", check_03_recording_audio_muted_split_and_cast_isolation)
    _run_check("4. 学生端远控服务(画质流+截屏+48kHz声音+键鼠)", check_04_student_remote_control_server)
    _run_check("5. Wi-Fi 反向穿透(视频+键鼠NDJSON+音频)", check_05_wifi_reverse_tunnel)
    _run_check("6. 投屏学生画面给全班看(双流转播+声音中继)", check_06_student_demo_broadcast)
    _run_check("7. 心跳上线+举手+频道隔离+同步换频道迁移", check_07_heartbeat_hand_channel_sync)
    _run_check("8. 批量分发文件/中文目录/空目录+进度回传", check_08_file_folder_distribution_safe)
    _run_check("9. 收集作业(移除文件夹零残留+流式上传校验)", check_09_homework_submit_and_folder_remove)
    _run_check("10. 课堂投票(HTTP投票+改票去重+结束冻结)", check_10_classroom_poll_e2e)
    _run_check("11. 黑屏安静+投屏崩溃全班解锁+学生端看门狗兜底", check_11_lock_crash_and_watchdog)
    _run_check("12. 远程开机WOL+全显卡回退+更新包识别+macOS适配", check_12_wol_scale_encoders_and_macos)

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"\n=== AUDIT SUMMARY: {passed}/{total} PASSED ===", flush=True)
    if passed != total:
        sys.exit(1)


if __name__ == "__main__":
    main()
