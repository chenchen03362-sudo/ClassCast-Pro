import base64
import json
import queue
import shutil
import socket
import struct
import threading
import time
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, Optional

import numpy as np

from common.clipboard_sync import (
    MAX_CLIP_IMAGE_B64_LEN,
    MAX_CLIP_REV_FILES_BYTES,
    get_clip_cache_root,
    normalize_clip_payload,
)
from common.protocol import get_app_root, get_config_path


def _ts_scan_video_idr_and_tables(chunk: bytes) -> tuple[bool, bytes, bytes]:
    """Fast C-accelerated scan of 188-byte MPEG-TS packets for Video IDR (PID 0x0100 + RAI) and PAT/PMT."""
    # C-speed fast-path: skip Python loop on ~95% of chunks that contain no PAT, PMT, or Video PUSI packet!
    if (b"\x47\x40\x00" not in chunk) and (b"\x47\x50\x00" not in chunk) and (b"\x47\x41\x00" not in chunk):
        return False, b"", b""
    has_vid_idr = False
    pat = b""
    pmt = b""
    n = len(chunk)
    i = chunk.find(b"\x47")
    while 0 <= i and i + 188 <= n:
        if chunk[i] != 0x47:
            i = chunk.find(b"\x47", i + 1)
            continue
        pid = ((chunk[i + 1] & 0x1F) << 8) | chunk[i + 2]
        if pid == 0x0000:
            pat = chunk[i : i + 188]
        elif pid == 0x1000:
            pmt = chunk[i : i + 188]
        elif pid == 0x0100:
            afc = (chunk[i + 3] >> 4) & 0x03
            if afc in (2, 3):
                afl = chunk[i + 4]
                if afl >= 1 and (chunk[i + 5] & 0x40):
                    has_vid_idr = True
        i += 188
    return has_vid_idr, pat, pmt


def _ts_has_idr(chunk: bytes) -> bool:
    return _ts_scan_video_idr_and_tables(chunk)[0]


class _TsClient:
    __slots__ = ("q", "await_idr")

    def __init__(self, maxsize: int = 32, await_idr: bool = False):
        self.q: queue.Queue = queue.Queue(maxsize=maxsize)
        self.await_idr: bool = await_idr


class _ReuseThreadingHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class TeacherHttpServer:
    """Built-in Gigabit HTTP server for lossless HTTP-TS broadcast fanout, heartbeats, thumbnails, and file transfer."""

    def __init__(
        self,
        port: int = 12345,
        on_student_update: Optional[Callable[[dict], None]] = None,
        on_file_uploaded: Optional[Callable[[str, Path], None]] = None,
        on_poll_vote: Optional[Callable[[dict], None]] = None,
        on_transfer_progress: Optional[Callable[[dict], None]] = None,
        on_student_chat: Optional[Callable[[dict], None]] = None,
        on_group_draw: Optional[Callable[[dict], dict]] = None,
        on_group_state: Optional[Callable[[dict], dict]] = None,
        on_group_team_action: Optional[Callable[[dict], dict]] = None,
        on_group_chat: Optional[Callable[[dict], dict]] = None,
        on_class_chat_apply: Optional[Callable[[dict], dict]] = None,
        get_group_session_id: Optional[Callable[[], str]] = None,
        on_student_checkin: Optional[Callable[[dict], dict]] = None,
        on_checkin_state: Optional[Callable[[dict], dict]] = None,
        on_ext_checkin_bridge: Optional[Callable[[dict], dict]] = None,
        on_ext_checkin_result: Optional[Callable[[dict], dict]] = None,
        on_ext_trigger_checkin: Optional[Callable[[dict], dict]] = None,
        upload_dir: Optional[Path] = None,
        channel: int = 1,
        teacher_ip: str = "",
        mcp_enabled: bool = True,
        mcp_engine=None,
    ):
        self.port = port
        self.channel = max(1, min(32, int(channel or 1)))
        self._channel_redirect: Optional[tuple[int, int, float]] = None
        self._student_channel_redirects: dict[str, tuple[int, int, float]] = {}
        self.teacher_ip = (teacher_ip or "").strip()
        self.mcp_enabled = bool(mcp_enabled)
        self._mcp_engine = mcp_engine
        self._mcp_sessions: set[str] = set()
        self.on_student_update = on_student_update
        self.on_file_uploaded = on_file_uploaded
        self.on_poll_vote = on_poll_vote
        self.on_transfer_progress = on_transfer_progress
        self.on_student_chat = on_student_chat
        self.on_group_draw = on_group_draw
        self.on_group_state = on_group_state
        self.on_group_team_action = on_group_team_action
        self.on_group_chat = on_group_chat
        self.on_class_chat_apply = on_class_chat_apply
        self.get_group_session_id = get_group_session_id
        self.on_student_checkin = on_student_checkin
        self.on_checkin_state = on_checkin_state
        self.on_ext_checkin_bridge = on_ext_checkin_bridge
        self.on_ext_checkin_result = on_ext_checkin_result
        self.on_ext_trigger_checkin = on_ext_trigger_checkin
        self.students: dict[str, dict] = {}  # ip -> info dict
        self.shared_files: dict[str, Path] = {}  # file_id -> Path
        self.chat_attach_dir = get_config_path().parent / "chat_attachments"
        self.chat_attach_dir.mkdir(parents=True, exist_ok=True)
        self.chat_files: dict[str, tuple[Path, str, int]] = {}  # file_id -> (path, orig_filename, size)
        self._load_and_prune_chat_attachments()
        self.transfers: dict[str, dict] = {}  # tid -> {title, total_bytes, empty_dirs, items: [{idx, rel, path, size}]}
        self.upload_dir = upload_dir or (Path.home() / "Desktop" / "学生提交作业")
        self.upload_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._ts_clients: set[_TsClient] = set()
        self._ts_live_gop: list[bytes] = []
        self._ts_live_gop_ts: float = 0.0
        self._ts_pat: bytes = b""
        self._ts_pmt: bytes = b""
        self._ts_lock = threading.Lock()
        self._wifi_ts_clients: set[_TsClient] = set()
        self._wifi_live_gop: list[bytes] = []
        self._wifi_live_gop_ts: float = 0.0
        self._wifi_pat: bytes = b""
        self._wifi_pmt: bytes = b""
        self._wifi_ts_lock = threading.Lock()
        self._pcm_queues: set[queue.Queue] = set()
        self._wifi_pcm_queues: set[queue.Queue] = set()
        self._pcm_lock = threading.Lock()
        self._tx_bytes_wired: int = 0
        self._tx_bytes_wifi: int = 0
        self._tx_last_ts: float = time.perf_counter()
        self._tx_last_total: int = 0
        self._ts_drop_count: int = 0
        self._stu_queues: set[queue.Queue] = set()
        self._stu_lock = threading.Lock()
        self._stu_relay_ev: Optional[threading.Event] = None
        self._stu_relay_gen: int = 0
        self._stu_relay_resp = None
        self._stu_relay_ip: Optional[str] = None
        self._cmd_lock = threading.Lock()
        self._cmd_seq: int = 0
        self._cmd_log: list[tuple[int, float, dict]] = []  # (seq, expire_ts, msg)
        # Reverse-tunnel remote control buffers (for Wi-Fi laptops whose inbound :12346 is blocked by firewall/AP!)
        self._rev_lock = threading.Lock()
        self._rev_frames: dict[str, tuple[int, bytes]] = {}  # ip -> (seq, jpg_bytes)
        self._rev_conds: dict[str, threading.Condition] = {}  # ip -> Condition notified on new frame
        self._rev_input_qs: dict[str, queue.Queue] = {}  # ip -> Queue of input event dicts
        self._rev_audio_qs: dict[str, set[queue.Queue]] = {}  # ip -> set of PCM subscriber queues
        self._rev_clipboards: dict[str, tuple[int, dict]] = {}  # ip -> (seq, normalized clip payload)
        self._rev_clip_files: dict[str, dict[str, dict[int, Path]]] = {}  # ip -> {token -> {id -> Path}}
        self._teacher_clip_files: dict[str, tuple[str, dict[int, Path]]] = {}  # token -> (student_ip, {id -> Path})
        # Real-time classroom poll state (v7.49: visible live to every student from poll start!)
        self._poll_lock = threading.Lock()
        self._poll_state: Optional[dict] = None
        self._poll_votes: dict[str, list[int]] = {}  # ip -> [choice_indices]
        self._server: Optional[ThreadingHTTPServer] = None

    def _get_mcp_engine(self):
        if self._mcp_engine is None:
            from common.mcp_core import ClassCastMcpEngine
            self._mcp_engine = ClassCastMcpEngine()
        return self._mcp_engine

    def _load_and_prune_chat_attachments(self) -> None:
        """Load recent (<7d) chat attachments so MCP knowledge notes can still read recent files."""
        now = time.time()
        try:
            for p in self.chat_attach_dir.iterdir():
                if not p.is_file():
                    continue
                try:
                    st = p.stat()
                    if now - st.st_mtime > 7 * 24 * 3600:
                        p.unlink(missing_ok=True)
                        continue
                    name = p.name
                    if "_" in name:
                        fid, orig = name.split("_", 1)
                        if fid and orig:
                            self.chat_files[fid] = (p, orig, int(st.st_size))
                except Exception:
                    pass
        except Exception:
            pass

    def register_local_chat_file(self, src_path: Path) -> dict:
        """Register a local file from the Teacher PC into chat_attachments for instant unlimited student download."""
        p = Path(src_path)
        orig_name = p.name or f"file_{int(time.time())}"
        safe_name = "".join(c for c in orig_name if c not in r'\/:*?"<>|').strip() or f"file_{int(time.time())}"
        if len(safe_name) > 160:
            safe_name = f"{Path(safe_name).stem[:120]}{Path(safe_name).suffix[:30]}"
        fid = uuid.uuid4().hex[:12]
        self.chat_attach_dir.mkdir(parents=True, exist_ok=True)
        dest = self.chat_attach_dir / f"{fid}_{safe_name}"
        shutil.copy2(p, dest)
        fsize = int(dest.stat().st_size)
        with self._lock:
            self.chat_files[fid] = (dest, orig_name, fsize)
        q_nm = urllib.parse.quote(orig_name, safe="")
        return {
            "file_id": fid,
            "filename": orig_name,
            "size": fsize,
            "url": f"/chat_file/{fid}/{q_nm}",
            "local_path": str(dest),
        }

    def get_chat_file_path(self, file_id: str) -> Path | None:
        fid = str(file_id or "").strip()
        if not fid:
            return None
        with self._lock:
            rec = self.chat_files.get(fid)
        if rec is not None and rec[0].exists():
            return rec[0]
        try:
            for cand in self.chat_attach_dir.glob(f"{fid}_*"):
                if cand.is_file():
                    return cand
        except Exception:
            pass
        return None

    def set_channel_redirect(self, old_channel: int, new_channel: int, duration: float = 8.0) -> None:
        """Keep a short migration window so students still heartbeating on old_channel smoothly switch."""
        with self._lock:
            self._channel_redirect = (int(old_channel), int(new_channel), time.time() + max(1.0, float(duration)))

    def set_student_channel_redirect(self, ips: list[str], old_channel: int, new_channel: int, duration: float = 10.0) -> None:
        """Keep a short per-IP HTTP heartbeat redirect so specifically migrated students (incl. firewalled Wi-Fi)
        stop casting and switch cleanly to new_channel without flickering back onto old_channel."""
        exp = time.time() + max(1.0, float(duration))
        oc = max(1, min(32, int(old_channel or 1)))
        nc = max(1, min(32, int(new_channel or 1)))
        with self._lock:
            for ip in ips:
                s = str(ip or "").strip()
                if s:
                    self._student_channel_redirects[s] = (oc, nc, exp)

    def _get_rev_cond(self, ip: str) -> threading.Condition:
        with self._rev_lock:
            c = self._rev_conds.get(ip)
            if c is None:
                c = threading.Condition()
                self._rev_conds[ip] = c
            return c

    def _get_rev_input_q(self, ip: str) -> queue.Queue:
        with self._rev_lock:
            q = self._rev_input_qs.get(ip)
            if q is None:
                q = queue.Queue(maxsize=256)
                self._rev_input_qs[ip] = q
            return q

    def push_rev_frame(self, ip: str, jpg: bytes) -> None:
        cond = self._get_rev_cond(ip)
        with cond:
            prev_seq = self._rev_frames.get(ip, (0, b""))[0]
            self._rev_frames[ip] = (prev_seq + 1, jpg)
            cond.notify_all()

    def push_rev_audio(self, ip: str, pcm: bytes) -> None:
        with self._rev_lock:
            qs = list(self._rev_audio_qs.get(ip) or ())
        for q in qs:
            try:
                q.put_nowait(pcm)
            except queue.Full:
                try:
                    q.get_nowait()
                except queue.Empty:
                    pass
                try:
                    q.put_nowait(pcm)
                except queue.Full:
                    pass

    def push_rev_input(self, ip: str, evt: dict) -> None:
        q = self._get_rev_input_q(ip)
        try:
            q.put_nowait(evt)
        except queue.Full:
            try:
                q.get_nowait()
                q.put_nowait(evt)
            except Exception:
                pass

    def push_rev_clipboard(self, ip: str, payload: dict) -> int:
        norm = normalize_clip_payload(payload)
        if not ip or norm is None:
            return 0
        with self._rev_lock:
            prev_seq = self._rev_clipboards.get(ip, (0, {}))[0]
            seq = prev_seq + 1
            self._rev_clipboards[ip] = (seq, norm)
            return seq

    def get_rev_clipboard(self, ip: str, since_hash: str = "", since_seq: int = -1) -> dict:
        with self._rev_lock:
            rec = self._rev_clipboards.get(ip)
        if rec is None:
            return {"ok": True, "changed": False, "seq": 0, "hash": ""}
        seq, norm = rec
        cur_h = str(norm.get("hash") or "")
        if since_hash and cur_h == since_hash and (since_seq < 0 or seq == since_seq):
            return {"ok": True, "changed": False, "seq": seq, "hash": cur_h}
        out = dict(norm)
        out["ok"] = True
        out["changed"] = True
        out["seq"] = seq
        return out

    def clear_rev_clipboard(self, ip: str) -> None:
        if not ip:
            return
        with self._rev_lock:
            self._rev_clipboards.pop(ip, None)
            old_toks = self._rev_clip_files.pop(ip, None)
        if old_toks:
            for fmap in old_toks.values():
                for p in fmap.values():
                    try:
                        p.unlink(missing_ok=True)
                    except Exception:
                        pass

    def register_teacher_clip_transfer(self, student_ip: str, token: str, id_to_path: dict[int, Path]) -> None:
        """Register Teacher -> Student clipboard files strictly scoped to the actively controlled student_ip."""
        if not student_ip or not token or not id_to_path:
            return
        with self._rev_lock:
            stale = [t for t, (sip, _) in self._teacher_clip_files.items() if sip == student_ip]
            for t in stale:
                self._teacher_clip_files.pop(t, None)
            self._teacher_clip_files[token] = (student_ip, {int(k): Path(v) for k, v in id_to_path.items()})

    def clear_teacher_clip_transfers(self, student_ip: str) -> None:
        """Immediately revoke all Teacher -> Student clipboard file downloads when control ends or enters view mode."""
        if not student_ip:
            return
        with self._rev_lock:
            stale = [t for t, (sip, _) in self._teacher_clip_files.items() if sip == student_ip]
            for t in stale:
                self._teacher_clip_files.pop(t, None)

    def resolve_teacher_clip_file(self, client_ip: str, token: str, entry_id: int) -> Optional[Path]:
        with self._rev_lock:
            rec = self._teacher_clip_files.get(str(token or ""))
        if rec is None:
            return None
        allowed_ip, fmap = rec
        if client_ip not in (allowed_ip, "127.0.0.1"):
            return None
        p = fmap.get(int(entry_id))
        return p if (p is not None and p.is_file()) else None

    def store_rev_clip_file(self, student_ip: str, token: str, entry_id: int, dst_path: Path) -> None:
        with self._rev_lock:
            tok_map = self._rev_clip_files.setdefault(student_ip, {})
            if token not in tok_map and len(tok_map) >= 2:
                for old_t in list(tok_map.keys())[:-1]:
                    old_f = tok_map.pop(old_t, {})
                    for op in old_f.values():
                        try:
                            op.unlink(missing_ok=True)
                        except Exception:
                            pass
            tok_map.setdefault(token, {})[int(entry_id)] = dst_path

    def resolve_rev_clip_file(self, student_ip: str, token: str, entry_id: int) -> Optional[Path]:
        with self._rev_lock:
            p = self._rev_clip_files.get(student_ip, {}).get(str(token or ""), {}).get(int(entry_id))
        return p if (p is not None and p.is_file()) else None

    def clear_stale_cast_commands(self, target_ip: Optional[str] = None) -> None:
        """Purge older START_CAST entries from the TCP command log so stopped/demoed students never replay stale casts."""
        with self._cmd_lock:
            if not target_ip or target_ip == "ALL":
                self._cmd_log = [(s, e, m) for (s, e, m) in self._cmd_log if m.get("cmd") != "START_CAST"]
            else:
                kept = []
                for s, e, m in self._cmd_log:
                    if m.get("cmd") == "START_CAST":
                        ex = list(m.get("exclude_ips") or [])
                        if target_ip not in ex:
                            m = dict(m)
                            m["exclude_ips"] = ex + [target_ip]
                    kept.append((s, e, m))
                self._cmd_log = kept

    def enqueue_command(self, msg: dict, ttl_sec: float = 25.0) -> int:
        """Record a control command for TCP unicast delivery to Wi-Fi / cross-VLAN students."""
        now = time.time()
        cmd = msg.get("cmd")
        with self._cmd_lock:
            if cmd == "STOP_CAST":
                t_list = msg.get("targets") or ["ALL"]
                if "ALL" in t_list:
                    self._cmd_log = [(s, e, m) for (s, e, m) in self._cmd_log if m.get("cmd") != "START_CAST"]
                else:
                    stop_set = set(t_list)
                    updated = []
                    for s, e, m in self._cmd_log:
                        if m.get("cmd") == "START_CAST":
                            m = dict(m)
                            ex = set(m.get("exclude_ips") or []) | stop_set
                            m["exclude_ips"] = sorted(ex)
                        updated.append((s, e, m))
                    self._cmd_log = updated
            elif cmd == "START_CAST":
                # Keep only the newest START_CAST in queue so rapid mode switches never replay outdated cast targets
                self._cmd_log = [(s, e, m) for (s, e, m) in self._cmd_log if m.get("cmd") != "START_CAST"]
            elif cmd == "POLL_UPDATE":
                # Coalesce rapid live poll tallies so _cmd_log only carries the freshest snapshot
                self._cmd_log = [(s, e, m) for (s, e, m) in self._cmd_log if m.get("cmd") != "POLL_UPDATE"]
            self._cmd_seq += 1
            seq = self._cmd_seq
            self._cmd_log.append((seq, now + ttl_sec, msg))
            if len(self._cmd_log) > 64:
                self._cmd_log = self._cmd_log[-64:]
            return seq

    def pull_commands(self, last_seq: int, student_ip: str, student_name: str) -> tuple[int, list[dict]]:
        now = time.time()
        with self._cmd_lock:
            cur_seq = self._cmd_seq
            if last_seq < 0:
                return cur_seq, []
            if last_seq > cur_seq:
                last_seq = 0
            out: list[dict] = []
            for seq, exp, msg in self._cmd_log:
                if seq <= last_seq or exp < now:
                    continue
                exclude_ips = msg.get("exclude_ips") or []
                if student_ip in exclude_ips and msg.get("cmd") != "START_CAST":
                    continue
                if student_ip in exclude_ips and msg.get("cmd") == "START_CAST":
                    # Let START_CAST pass with exclude_ips ONLY if student is v7.28+ — safer: skip delivering START_CAST to excluded IP!
                    continue
                targets = msg.get("targets", ["ALL"])
                if "ALL" in targets or student_ip in targets or (student_name and student_name in targets):
                    out.append(msg)
            return cur_seq, out

    # ---- Real-time Classroom Poll State (v7.49) ----
    def start_poll_state(
        self,
        poll_id: str,
        question: str,
        options: list[str],
        multi: bool,
        total_students: int,
    ) -> dict:
        opts = [str(o) for o in (options or [])]
        with self._poll_lock:
            self._poll_votes = {}
            self._poll_state = {
                "poll_id": str(poll_id or ""),
                "question": str(question or ""),
                "options": opts,
                "multi": bool(multi),
                "counts": [0] * len(opts),
                "total_votes": 0,
                "total_students": max(1, int(total_students or 1)),
                "closed": False,
                "rev": 1,
            }
            return {**self._poll_state, "options": list(opts), "counts": list(self._poll_state["counts"])}

    def record_poll_vote_state(self, vote: dict) -> Optional[dict]:
        with self._poll_lock:
            st = self._poll_state
            if not st or st.get("closed"):
                return None
            pid = str(vote.get("poll_id") or "")
            if not pid or pid != st.get("poll_id"):
                return None
            opts = st.get("options") or []
            n_opts = len(opts)
            if n_opts <= 0:
                return None
            raw_choices = vote.get("choices") or []
            clean_choices: list[int] = []
            seen: set[int] = set()
            for c in raw_choices:
                try:
                    ci = int(c)
                except Exception:
                    continue
                if 0 <= ci < n_opts and ci not in seen:
                    seen.add(ci)
                    clean_choices.append(ci)
            if not clean_choices:
                return None
            if not st.get("multi"):
                clean_choices = clean_choices[:1]
            ip = str(vote.get("ip") or "").strip() or f"anon_{len(self._poll_votes)}"
            self._poll_votes[ip] = clean_choices
            counts = [0] * n_opts
            for chs in self._poll_votes.values():
                for ci in chs:
                    if 0 <= ci < n_opts:
                        counts[ci] += 1
            st["counts"] = counts
            st["total_votes"] = len(self._poll_votes)
            st["rev"] = int(st.get("rev", 0)) + 1
            return {**st, "options": list(opts), "counts": list(counts)}

    def close_poll_state(self, poll_id: str) -> Optional[dict]:
        with self._poll_lock:
            st = self._poll_state
            if not st:
                return None
            if poll_id and str(poll_id) != st.get("poll_id"):
                return None
            st["closed"] = True
            st["rev"] = int(st.get("rev", 0)) + 1
            return {**st, "options": list(st["options"]), "counts": list(st["counts"])}

    def get_poll_state(self, poll_id: str = "") -> dict:
        with self._poll_lock:
            st = self._poll_state
            if not st:
                return {"ok": True, "active": False}
            if poll_id and str(poll_id) != st.get("poll_id"):
                return {"ok": True, "active": False}
            return {
                "ok": True,
                "active": True,
                **st,
                "options": list(st["options"]),
                "counts": list(st["counts"]),
            }

    def start_student_relay(self, student_ip: str, remote_port: int = 12346, quality: str = "hd") -> None:
        with self._stu_lock:
            if self._stu_relay_ev is not None:
                self._stu_relay_ev.set()
            old_resp = self._stu_relay_resp
            self._stu_relay_resp = None
            old_qs = list(self._stu_queues)
            self._stu_queues.clear()
            self._stu_relay_gen += 1
            gen = self._stu_relay_gen
            ev = threading.Event()
            self._stu_relay_ev = ev
            self._stu_relay_ip = student_ip
        if old_resp is not None:
            try:
                old_resp.close()
            except Exception:
                pass
        for q in old_qs:
            try:
                q.put_nowait(None)
            except queue.Full:
                pass
        threading.Thread(
            target=self._run_student_relay,
            args=(student_ip, remote_port, quality, ev, gen),
            daemon=True,
        ).start()

    def stop_student_relay(self) -> None:
        with self._stu_lock:
            if self._stu_relay_ev is not None:
                self._stu_relay_ev.set()
                self._stu_relay_ev = None
            self._stu_relay_gen += 1
            old_resp = self._stu_relay_resp
            self._stu_relay_resp = None
            self._stu_relay_ip = None
            old_qs = list(self._stu_queues)
            self._stu_queues.clear()
        if old_resp is not None:
            try:
                old_resp.close()
            except Exception:
                pass
        for q in old_qs:
            try:
                q.put_nowait(None)
            except queue.Full:
                pass

    def _run_student_relay(
        self,
        student_ip: str,
        remote_port: int,
        quality: str,
        ev: threading.Event,
        gen: int,
    ) -> None:
        import urllib.request
        url = f"http://{student_ip}:{remote_port}/live.ts?q={quality}"
        while not ev.is_set():
            resp = None
            try:
                resp = urllib.request.urlopen(url, timeout=6.0)
                with self._stu_lock:
                    if ev.is_set() or gen != self._stu_relay_gen:
                        break
                    self._stu_relay_resp = resp
                while not ev.is_set():
                    chunk = resp.read(4096)
                    if not chunk:
                        break
                    with self._stu_lock:
                        if ev.is_set() or gen != self._stu_relay_gen:
                            break
                        qs = list(self._stu_queues)
                    dead = []
                    for q in qs:
                        try:
                            q.put_nowait(chunk)
                        except queue.Full:
                            dead.append(q)
                    if dead:
                        with self._stu_lock:
                            for q in dead:
                                self._stu_queues.discard(q)
                        for q in dead:
                            try:
                                while not q.empty():
                                    q.get_nowait()
                                q.put_nowait(None)
                            except Exception:
                                pass
            except Exception:
                if not ev.is_set():
                    time.sleep(0.3)
            finally:
                with self._stu_lock:
                    if self._stu_relay_resp is resp:
                        self._stu_relay_resp = None
                if resp:
                    try:
                        resp.close()
                    except Exception:
                        pass

    def get_cast_net_stats(self) -> dict:
        """Return live wired/Wi-Fi viewer counts, aggregate fanout Mbps, and drop counter."""
        now = time.perf_counter()
        with self._ts_lock:
            n_wired = len(self._ts_clients)
        with self._wifi_ts_lock:
            n_wifi = len(self._wifi_ts_clients)
        tot = self._tx_bytes_wired + self._tx_bytes_wifi
        dt = max(0.05, now - self._tx_last_ts)
        mbps = max(0.0, (tot - self._tx_last_total) * 8.0 / dt / 1e6)
        if dt >= 0.8:
            self._tx_last_ts = now
            self._tx_last_total = tot
        return {
            "wired": n_wired,
            "wifi": n_wifi,
            "mbps": mbps,
            "drops": self._ts_drop_count,
        }

    def push_ts_chunk(self, chunk: bytes) -> None:
        is_idr, pat, pmt = _ts_scan_video_idr_and_tables(chunk)
        now = time.perf_counter()
        with self._ts_lock:
            if pat:
                self._ts_pat = pat
            if pmt:
                self._ts_pmt = pmt
            tables = self._ts_pat + self._ts_pmt
            if is_idr:
                self._ts_live_gop = ([tables] if tables else []) + [chunk]
                self._ts_live_gop_ts = now
            elif self._ts_live_gop and len(self._ts_live_gop) < 40:
                self._ts_live_gop.append(chunk)
            clients = list(self._ts_clients)
        if not clients:
            return
        clen = len(chunk)
        for c in clients:
            if c.await_idr:
                if not is_idr:
                    continue
                c.await_idr = False
                if tables:
                    try:
                        c.q.put_nowait(tables)
                    except queue.Full:
                        pass
            elif is_idr and c.q.qsize() >= 14:
                # Zero-drift live-edge snapper: at every 0.5s IDR keyframe boundary, if a client has
                # accumulated >~200KB (~150-200ms) of unsent backlog, cleanly flush stale GOP and snap
                # right onto this fresh IDR so latency can NEVER drift over long classes!
                try:
                    while True:
                        c.q.get_nowait()
                except queue.Empty:
                    pass
                if tables:
                    try:
                        c.q.put_nowait(tables)
                    except queue.Full:
                        pass
            try:
                c.q.put_nowait(chunk)
                self._tx_bytes_wired += clen
            except queue.Full:
                self._ts_drop_count += 1
                # Client truly stalled >~600ms: drain stale backlog and snap cleanly to next Video IDR
                try:
                    while True:
                        c.q.get_nowait()
                except queue.Empty:
                    pass
                if is_idr:
                    if tables:
                        try:
                            c.q.put_nowait(tables)
                        except queue.Full:
                            pass
                    try:
                        c.q.put_nowait(chunk)
                    except queue.Full:
                        pass
                else:
                    c.await_idr = True

    def close_all_ts_clients(self) -> None:
        with self._ts_lock:
            clients = list(self._ts_clients)
            self._ts_live_gop = []
            self._ts_live_gop_ts = 0.0
            self._ts_pat = b""
            self._ts_pmt = b""
        for c in clients:
            try:
                while True:
                    c.q.get_nowait()
            except queue.Empty:
                pass
            try:
                c.q.put_nowait(None)
            except queue.Full:
                pass

    def push_wifi_ts_chunk(self, chunk: bytes) -> None:
        is_idr, pat, pmt = _ts_scan_video_idr_and_tables(chunk)
        now = time.perf_counter()
        with self._wifi_ts_lock:
            if pat:
                self._wifi_pat = pat
            if pmt:
                self._wifi_pmt = pmt
            tables = self._wifi_pat + self._wifi_pmt
            if is_idr:
                self._wifi_live_gop = ([tables] if tables else []) + [chunk]
                self._wifi_live_gop_ts = now
            elif self._wifi_live_gop and len(self._wifi_live_gop) < 64:
                self._wifi_live_gop.append(chunk)
            clients = list(self._wifi_ts_clients)
        for c in clients:
            if c.await_idr:
                if not is_idr:
                    continue
                c.await_idr = False
                if tables:
                    try:
                        c.q.put_nowait(tables)
                    except queue.Full:
                        pass
            elif is_idr and c.q.qsize() >= 16:
                # Zero-drift live-edge snapper for Wi-Fi laptops: flush stale backlog at IDR boundary!
                try:
                    while True:
                        c.q.get_nowait()
                except queue.Empty:
                    pass
                if tables:
                    try:
                        c.q.put_nowait(tables)
                    except queue.Full:
                        pass
            try:
                c.q.put_nowait(chunk)
            except queue.Full:
                try:
                    while True:
                        c.q.get_nowait()
                except queue.Empty:
                    pass
                if is_idr:
                    if tables:
                        try:
                            c.q.put_nowait(tables)
                        except queue.Full:
                            pass
                    try:
                        c.q.put_nowait(chunk)
                    except queue.Full:
                        pass
                else:
                    c.await_idr = True

    def close_all_wifi_ts_clients(self) -> None:
        with self._wifi_ts_lock:
            clients = list(self._wifi_ts_clients)
            self._wifi_live_gop = []
            self._wifi_live_gop_ts = 0.0
            self._wifi_pat = b""
            self._wifi_pmt = b""
        for c in clients:
            try:
                while True:
                    c.q.get_nowait()
            except queue.Empty:
                pass
            try:
                c.q.put_nowait(None)
            except queue.Full:
                pass

    def push_pcm_chunk(self, chunk: bytes) -> None:
        with self._pcm_lock:
            qs = list(self._pcm_queues)
            wqs = list(self._wifi_pcm_queues)
        for q in qs:
            try:
                q.put_nowait(chunk)
            except queue.Full:
                try:
                    q.get_nowait()
                except queue.Empty:
                    pass
                try:
                    q.put_nowait(chunk)
                except queue.Full:
                    pass
        if wqs and len(chunk) >= 8:
            # Anti-aliased 48kHz stereo s16le -> 24kHz mono s16le (2-frame average prevents >12kHz aliasing hiss on Wi-Fi!)
            try:
                arr = np.frombuffer(chunk, dtype=np.int16).reshape(-1, 2)
                n_pairs = len(arr) // 2
                if n_pairs > 0:
                    a0 = arr[: n_pairs * 2 : 2].astype(np.int32)
                    a1 = arr[1 : n_pairs * 2 : 2].astype(np.int32)
                    mono_24k = ((a0[:, 0] + a0[:, 1] + a1[:, 0] + a1[:, 1]) >> 2).astype(np.int16).tobytes()
                else:
                    mono_24k = b""
                if not mono_24k:
                    return
                for q in wqs:
                    try:
                        q.put_nowait(mono_24k)
                    except queue.Full:
                        try:
                            q.get_nowait()
                        except queue.Empty:
                            pass
                        try:
                            q.put_nowait(mono_24k)
                        except queue.Full:
                            pass
            except Exception:
                pass

    def close_all_pcm_clients(self) -> None:
        with self._pcm_lock:
            qs = list(self._pcm_queues) + list(self._wifi_pcm_queues)
        for q in qs:
            try:
                while True:
                    q.get_nowait()
            except queue.Empty:
                pass
            try:
                q.put_nowait(None)
            except queue.Full:
                pass

    def register_file(self, file_path: Path) -> tuple[str, str]:
        fid = uuid.uuid4().hex[:10]
        with self._lock:
            self.shared_files[fid] = file_path
        return fid, file_path.name

    def register_transfer(
        self,
        title: str,
        file_entries: list[tuple[str, Path]],
        empty_dirs: Optional[list[str]] = None,
    ) -> dict:
        """Register a multi-file or folder batch transfer for zero-copy streaming download."""
        tid = uuid.uuid4().hex[:10]
        items = []
        total_bytes = 0
        for idx, (rel_posix, fpath) in enumerate(file_entries):
            try:
                sz = fpath.stat().st_size
            except Exception:
                sz = 0
            items.append({"idx": idx, "rel": rel_posix, "path": fpath, "size": sz})
            total_bytes += sz
        record = {
            "tid": tid,
            "title": title,
            "total_bytes": total_bytes,
            "empty_dirs": list(empty_dirs or []),
            "items": items,
        }
        with self._lock:
            self.transfers[tid] = record
            # Keep last 30 transfers in memory
            if len(self.transfers) > 30:
                oldest = next(iter(self.transfers))
                self.transfers.pop(oldest, None)
        return {
            "tid": tid,
            "title": title,
            "total_files": len(items),
            "total_bytes": total_bytes,
        }

    def start(self) -> None:
        parent = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format, *args):
                pass

            def _send_mcp_cors(self):
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type, Accept, Mcp-Session-Id, MCP-Protocol-Version")
                self.send_header("Access-Control-Expose-Headers", "Mcp-Session-Id")

            def _send_ext_cors(self):
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type, Accept")
                self.send_header("Access-Control-Allow-Private-Network", "true")

            def do_OPTIONS(self):
                parsed = urllib.parse.urlparse(self.path)
                if parsed.path == "/mcp":
                    self.send_response(204)
                    self._send_mcp_cors()
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if parsed.path.startswith("/api/ext/"):
                    self.send_response(204)
                    self._send_ext_cors()
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_DELETE(self):
                parsed = urllib.parse.urlparse(self.path)
                if parsed.path == "/mcp":
                    sid = (self.headers.get("Mcp-Session-Id") or "").strip()
                    if sid:
                        parent._mcp_sessions.discard(sid)
                    self.send_response(204)
                    self._send_mcp_cors()
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_GET(self):
                parsed = urllib.parse.urlparse(self.path)
                if parsed.path == "/mcp":
                    if not parent.mcp_enabled:
                        err_b = b'{"error":"MCP endpoint disabled in settings"}'
                        self.send_response(403)
                        self._send_mcp_cors()
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(err_b)))
                        self.end_headers()
                        self.wfile.write(err_b)
                        return
                    info_b = json.dumps({
                        "ok": True,
                        "name": "classcast-pro",
                        "transport": "streamable-http",
                        "endpoint": "/mcp",
                        "tools": [t["name"] for t in parent._get_mcp_engine().TOOLS],
                    }, ensure_ascii=False).encode("utf-8")
                    self.send_response(200)
                    self._send_mcp_cors()
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(info_b)))
                    self.end_headers()
                    self.wfile.write(info_b)
                    return

                if parsed.path == "/api/ping":
                    body = b"OK"
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                if parsed.path == "/api/rev_audio":
                    qs = urllib.parse.parse_qs(parsed.query)
                    sip = qs.get("ip", [""])[0]
                    try:
                        self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                        self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 32768)
                    except Exception:
                        pass
                    self.send_response(200)
                    self.send_header("Content-Type", "audio/L16; rate=48000; channels=2")
                    self.send_header("X-Audio-Rate", "48000")
                    self.send_header("X-Audio-Channels", "2")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    q: queue.Queue = queue.Queue(maxsize=36)
                    with parent._rev_lock:
                        parent._rev_audio_qs.setdefault(sip, set()).add(q)
                    sendall = self.connection.sendall
                    try:
                        while True:
                            chunk = q.get(timeout=5.0)
                            if chunk is None:
                                break
                            sendall(chunk)
                    except Exception:
                        pass
                    finally:
                        with parent._rev_lock:
                            s = parent._rev_audio_qs.get(sip)
                            if s is not None:
                                s.discard(q)
                    return

                if parsed.path == "/api/rev_stream":
                    qs = urllib.parse.parse_qs(parsed.query)
                    sip = qs.get("ip", [""])[0]
                    try:
                        self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    except Exception:
                        pass
                    self.send_response(200)
                    self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    cond = parent._get_rev_cond(sip)
                    last_seq = 0
                    try:
                        while True:
                            with cond:
                                cur = parent._rev_frames.get(sip)
                                if cur is None or cur[0] == last_seq:
                                    cond.wait(timeout=3.0)
                                    cur = parent._rev_frames.get(sip)
                                if cur is None or cur[0] == last_seq:
                                    continue
                                last_seq, jpg = cur
                            pkt = (
                                b"--frame\r\n"
                                b"Content-Type: image/jpeg\r\n"
                                + f"Content-Length: {len(jpg)}\r\n\r\n".encode("ascii")
                                + jpg
                                + b"\r\n"
                            )
                            self.wfile.write(pkt)
                            self.wfile.flush()
                    except Exception:
                        pass
                    return

                if parsed.path == "/api/rev_input_stream":
                    qs = urllib.parse.parse_qs(parsed.query)
                    sip = qs.get("ip", [self.client_address[0]])[0]
                    try:
                        self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    except Exception:
                        pass
                    self.send_response(200)
                    self.send_header("Content-Type", "application/x-ndjson")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    q = parent._get_rev_input_q(sip)
                    try:
                        while True:
                            try:
                                evt = q.get(timeout=2.0)
                                line = (json.dumps(evt, separators=(",", ":")) + "\n").encode("utf-8")
                            except queue.Empty:
                                line = b"\n"  # keep-alive heartbeat
                            self.wfile.write(line)
                            self.wfile.flush()
                    except Exception:
                        pass
                    return

                if parsed.path == "/api/clip_file":
                    qs = urllib.parse.parse_qs(parsed.query)
                    tok = str(qs.get("token", [""])[0] or "").strip()
                    try:
                        eid = int(qs.get("id", ["-1"])[0])
                    except Exception:
                        eid = -1
                    fpath = parent.resolve_teacher_clip_file(self.client_address[0], tok, eid)
                    if fpath is None:
                        self.send_response(403)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    try:
                        fsize = int(fpath.stat().st_size)
                        self.send_response(200)
                        self.send_header("Content-Type", "application/octet-stream")
                        self.send_header("Cache-Control", "no-store")
                        self.send_header("Content-Length", str(fsize))
                        self.end_headers()
                        with open(fpath, "rb") as fp:
                            while True:
                                chunk = fp.read(1048576)
                                if not chunk:
                                    break
                                self.wfile.write(chunk)
                    except Exception:
                        pass
                    return

                if parsed.path == "/api/rev_clipboard_file":
                    if self.client_address[0] != "127.0.0.1":
                        self.send_response(403)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    qs = urllib.parse.parse_qs(parsed.query)
                    sip = str(qs.get("ip", [""])[0] or "").strip()
                    tok = str(qs.get("token", [""])[0] or "").strip()
                    try:
                        eid = int(qs.get("id", ["-1"])[0])
                    except Exception:
                        eid = -1
                    fpath = parent.resolve_rev_clip_file(sip, tok, eid)
                    if fpath is None:
                        self.send_response(404)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    try:
                        fsize = int(fpath.stat().st_size)
                        self.send_response(200)
                        self.send_header("Content-Type", "application/octet-stream")
                        self.send_header("Cache-Control", "no-store")
                        self.send_header("Content-Length", str(fsize))
                        self.end_headers()
                        with open(fpath, "rb") as fp:
                            while True:
                                chunk = fp.read(1048576)
                                if not chunk:
                                    break
                                self.wfile.write(chunk)
                    except Exception:
                        pass
                    return

                if parsed.path == "/api/rev_clipboard":
                    qs = urllib.parse.parse_qs(parsed.query)
                    sip = str(qs.get("ip", [""])[0] or "").strip()
                    since_h = str(qs.get("since", [""])[0] or "").strip()
                    try:
                        since_seq = int(qs.get("since_seq", ["-1"])[0])
                    except Exception:
                        since_seq = -1
                    res = parent.get_rev_clipboard(sip, since_h, since_seq) if sip else {"ok": True, "changed": False, "seq": 0, "hash": ""}
                    data = json.dumps(res, ensure_ascii=False).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return

                if parsed.path == "/api/rev_input_poll":
                    qs = urllib.parse.parse_qs(parsed.query)
                    sip = qs.get("ip", [self.client_address[0]])[0]
                    q = parent._get_rev_input_q(sip)
                    batch = []
                    try:
                        first = q.get(timeout=1.5)
                        batch.append(first)
                        while len(batch) < 32:
                            try:
                                batch.append(q.get_nowait())
                            except queue.Empty:
                                break
                    except queue.Empty:
                        pass
                    data = json.dumps({"cmds": batch}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return

                if parsed.path == "/api/poll_state":
                    qs = urllib.parse.parse_qs(parsed.query)
                    pid = (qs.get("poll_id", [""])[0] or "").strip()
                    res = parent.get_poll_state(pid)
                    resp_bytes = json.dumps(res, ensure_ascii=False).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", str(len(resp_bytes)))
                    self.end_headers()
                    self.wfile.write(resp_bytes)
                    return

                if parsed.path == "/api/checkin_state":
                    qs = urllib.parse.parse_qs(parsed.query)
                    req = {
                        "ip": (qs.get("ip", [""])[0] or self.client_address[0]).strip(),
                        "client_ip": self.client_address[0],
                        "mac": qs.get("mac", [""])[0].strip(),
                        "name": qs.get("name", [""])[0].strip(),
                    }
                    try:
                        if parent.on_checkin_state:
                            res = parent.on_checkin_state(req) or {"ok": True, "active": False}
                        else:
                            res = {"ok": True, "active": False}
                        resp_bytes = json.dumps(res, ensure_ascii=False).encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json; charset=utf-8")
                        self.send_header("Cache-Control", "no-store")
                        self.send_header("Content-Length", str(len(resp_bytes)))
                        self.end_headers()
                        self.wfile.write(resp_bytes)
                    except Exception as e:
                        err_b = json.dumps({"ok": False, "active": False, "error": str(e)}, ensure_ascii=False).encode("utf-8")
                        self.send_response(500)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(err_b)))
                        self.end_headers()
                        self.wfile.write(err_b)
                    return

                if parsed.path == "/api/ext/checkin_bridge":
                    # Lightweight GET ping for popup/status check
                    try:
                        if parent.on_ext_checkin_bridge:
                            res = parent.on_ext_checkin_bridge({"on_attendance_page": False}) or {"ok": True}
                        else:
                            res = {"ok": False, "error": "签到桥接未就绪"}
                        resp_bytes = json.dumps(res, ensure_ascii=False).encode("utf-8")
                        self.send_response(200)
                        self._send_ext_cors()
                        self.send_header("Content-Type", "application/json; charset=utf-8")
                        self.send_header("Cache-Control", "no-store")
                        self.send_header("Content-Length", str(len(resp_bytes)))
                        self.end_headers()
                        self.wfile.write(resp_bytes)
                    except Exception as e:
                        err_b = json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False).encode("utf-8")
                        self.send_response(500)
                        self._send_ext_cors()
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(err_b)))
                        self.end_headers()
                        self.wfile.write(err_b)
                    return

                if parsed.path == "/api/group_state":
                    qs = urllib.parse.parse_qs(parsed.query)
                    client_ip = self.client_address[0]
                    req = {
                        "ip": (qs.get("ip", [""])[0] or client_ip).strip(),
                        "client_ip": client_ip,
                        "mac": qs.get("mac", [""])[0].strip(),
                        "name": qs.get("name", [""])[0].strip(),
                    }
                    if "student_note" in qs:
                        req["student_note"] = qs.get("student_note", [""])[0].strip()
                    try:
                        if parent.on_group_state:
                            res = parent.on_group_state(req) or {"ok": False, "active": False}
                        else:
                            res = {"ok": False, "active": False, "error": "分组服务未就绪"}
                        resp_bytes = json.dumps(res, ensure_ascii=False).encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(resp_bytes)))
                        self.end_headers()
                        self.wfile.write(resp_bytes)
                    except Exception as e:
                        err_b = json.dumps({"ok": False, "active": False, "error": str(e)}, ensure_ascii=False).encode("utf-8")
                        self.send_response(500)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(err_b)))
                        self.end_headers()
                        self.wfile.write(err_b)
                    return

                if parsed.path == "/live_audio_wifi.pcm":
                    try:
                        self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                        self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 32768)
                    except Exception:
                        pass
                    self.send_response(200)
                    self.send_header("Content-Type", "audio/L16; rate=24000; channels=1")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    q: queue.Queue = queue.Queue(maxsize=36)
                    with parent._pcm_lock:
                        parent._wifi_pcm_queues.add(q)
                    sendall = self.connection.sendall
                    try:
                        while True:
                            chunk = q.get(timeout=5.0)
                            if chunk is None:
                                break
                            batch = [chunk]
                            while len(batch) < 8:
                                try:
                                    nxt = q.get_nowait()
                                    if nxt is None:
                                        chunk = None
                                        break
                                    batch.append(nxt)
                                except queue.Empty:
                                    break
                            sendall(batch[0] if len(batch) == 1 else b"".join(batch))
                            if chunk is None:
                                break
                    except Exception:
                        pass
                    finally:
                        with parent._pcm_lock:
                            parent._wifi_pcm_queues.discard(q)
                    return

                if parsed.path == "/live_wifi.ts":
                    try:
                        self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                        # Compact 64KB kernel send buffer (~280ms @ 1.8Mbps): prevents multi-second TCP drift on Wi-Fi!
                        self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 65536)
                    except Exception:
                        pass
                    self.send_response(200)
                    self.send_header("Content-Type", "video/mp2t")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    now = time.perf_counter()
                    with parent._wifi_ts_lock:
                        fresh_gop = (
                            list(parent._wifi_live_gop)
                            if (parent._wifi_live_gop and (now - parent._wifi_live_gop_ts) <= 0.8)
                            else []
                        )
                        client = _TsClient(maxsize=192, await_idr=(not bool(fresh_gop)))
                        for g_chunk in fresh_gop:
                            try:
                                client.q.put_nowait(g_chunk)
                            except queue.Full:
                                break
                        parent._wifi_ts_clients.add(client)
                    sendall = self.connection.sendall
                    try:
                        while True:
                            chunk = client.q.get(timeout=8.0)
                            if chunk is None:
                                break
                            batch = [chunk]
                            while len(batch) < 16:
                                try:
                                    nxt = client.q.get_nowait()
                                    if nxt is None:
                                        chunk = None
                                        break
                                    batch.append(nxt)
                                except queue.Empty:
                                    break
                            payload = batch[0] if len(batch) == 1 else b"".join(batch)
                            sendall(payload)
                            parent._tx_bytes_wifi += len(payload)
                            if chunk is None:
                                break
                    except Exception:
                        pass
                    finally:
                        with parent._wifi_ts_lock:
                            parent._wifi_ts_clients.discard(client)
                    return

                if parsed.path == "/live.ts":
                    try:
                        self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                        # 192KB kernel send buffer: absorbs IDR spikes cleanly without hiding >200ms of TCP lag!
                        self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 196608)
                    except Exception:
                        pass
                    self.send_response(200)
                    self.send_header("Content-Type", "video/mp2t")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    now = time.perf_counter()
                    with parent._ts_lock:
                        # If a very fresh IDR GOP (< 220ms old) is cached, seed it for instant 0ms decode;
                        # otherwise wait for the next IDR (<= 500ms away) so student joins right on live edge!
                        fresh_gop = (
                            list(parent._ts_live_gop)
                            if (parent._ts_live_gop and (now - parent._ts_live_gop_ts) <= 0.22)
                            else []
                        )
                        # 160 chunks (~2.4MB @ 15KB/chunk = ~800ms at 24Mbps): ZERO burst drops on 24M IDR spikes!
                        client = _TsClient(maxsize=160, await_idr=(not bool(fresh_gop)))
                        for g_chunk in fresh_gop:
                            try:
                                client.q.put_nowait(g_chunk)
                            except queue.Full:
                                break
                        parent._ts_clients.add(client)
                    sendall = self.connection.sendall
                    try:
                        while True:
                            chunk = client.q.get(timeout=5.0)
                            if chunk is None:
                                break
                            # Coalesce queued burst chunks into ONE raw TCP sendall() (cuts syscalls & GIL by ~6x!)
                            batch = [chunk]
                            while len(batch) < 16:
                                try:
                                    nxt = client.q.get_nowait()
                                    if nxt is None:
                                        chunk = None
                                        break
                                    batch.append(nxt)
                                except queue.Empty:
                                    break
                            sendall(batch[0] if len(batch) == 1 else b"".join(batch))
                            if chunk is None:
                                break
                    except Exception:
                        pass
                    finally:
                        with parent._ts_lock:
                            parent._ts_clients.discard(client)
                    return

                if parsed.path == "/live_audio.pcm":
                    try:
                        self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                        self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 32768)
                    except Exception:
                        pass
                    self.send_response(200)
                    self.send_header("Content-Type", "audio/L16; rate=48000; channels=2")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    q: queue.Queue = queue.Queue(maxsize=32)
                    with parent._pcm_lock:
                        parent._pcm_queues.add(q)
                    sendall = self.connection.sendall
                    try:
                        while True:
                            chunk = q.get(timeout=5.0)
                            if chunk is None:
                                break
                            batch = [chunk]
                            while len(batch) < 8:
                                try:
                                    nxt = q.get_nowait()
                                    if nxt is None:
                                        chunk = None
                                        break
                                    batch.append(nxt)
                                except queue.Empty:
                                    break
                            sendall(batch[0] if len(batch) == 1 else b"".join(batch))
                            if chunk is None:
                                break
                    except Exception:
                        pass
                    finally:
                        with parent._pcm_lock:
                            parent._pcm_queues.discard(q)
                    return

                if parsed.path == "/student_live.ts":
                    try:
                        self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                        self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 65536)
                    except Exception:
                        pass
                    self.send_response(200)
                    self.send_header("Content-Type", "video/mp2t")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    q: queue.Queue = queue.Queue(maxsize=48)
                    with parent._stu_lock:
                        my_gen = parent._stu_relay_gen
                        my_ev = parent._stu_relay_ev
                        parent._stu_queues.add(q)
                    try:
                        while my_ev is not None and not my_ev.is_set() and my_gen == parent._stu_relay_gen:
                            chunk = q.get(timeout=5.0)
                            if chunk is None:
                                break
                            self.wfile.write(chunk)
                            self.wfile.flush()
                    except Exception:
                        pass
                    finally:
                        with parent._stu_lock:
                            parent._stu_queues.discard(q)
                    return

                if parsed.path.startswith("/transfer/"):
                    parts = parsed.path.strip("/").split("/")
                    if len(parts) == 3:
                        tid, sub = parts[1], parts[2]
                        with parent._lock:
                            tr = parent.transfers.get(tid)
                        if tr is not None:
                            if sub == "manifest":
                                manifest = {
                                    "tid": tr["tid"],
                                    "title": tr["title"],
                                    "total_bytes": tr["total_bytes"],
                                    "empty_dirs": tr["empty_dirs"],
                                    "files": [
                                        {"idx": it["idx"], "rel": it["rel"], "size": it["size"]}
                                        for it in tr["items"]
                                    ],
                                }
                                data = json.dumps(manifest, ensure_ascii=False).encode("utf-8")
                                self.send_response(200)
                                self.send_header("Content-Type", "application/json")
                                self.send_header("Content-Length", str(len(data)))
                                self.end_headers()
                                self.wfile.write(data)
                                return
                            try:
                                idx = int(sub)
                                item = tr["items"][idx]
                                fpath: Path = item["path"]
                                if fpath.exists() and fpath.is_file():
                                    fsize = fpath.stat().st_size
                                    self.send_response(200)
                                    self.send_header("Content-Type", "application/octet-stream")
                                    self.send_header("Content-Length", str(fsize))
                                    self.end_headers()
                                    with open(fpath, "rb") as f:
                                        while True:
                                            chunk = f.read(1048576)  # 1 MB streaming chunks for multi-GB files
                                            if not chunk:
                                                break
                                            self.wfile.write(chunk)
                                    return
                            except Exception:
                                pass

                if parsed.path.startswith("/chat_file/"):
                    parts = parsed.path.strip("/").split("/")
                    if len(parts) >= 2:
                        fid = parts[1]
                        rec = None
                        with parent._lock:
                            rec = parent.chat_files.get(fid)
                        if rec is None:
                            # Fallback disk scan (e.g. if written by another process or after restart)
                            try:
                                for cand in parent.chat_attach_dir.glob(f"{fid}_*"):
                                    if cand.is_file():
                                        orig_nm = cand.name.split("_", 1)[1] if "_" in cand.name else cand.name
                                        rec = (cand, orig_nm, int(cand.stat().st_size))
                                        with parent._lock:
                                            parent.chat_files[fid] = rec
                                        break
                            except Exception:
                                pass
                        if rec is not None and rec[0].exists() and rec[0].is_file():
                            fpath, orig_nm, _ = rec
                            fsize = int(fpath.stat().st_size)
                            q_nm = urllib.parse.quote(orig_nm, safe="")
                            self.send_response(200)
                            self.send_header("Content-Type", "application/octet-stream")
                            self.send_header("Content-Length", str(fsize))
                            self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{q_nm}")
                            self.end_headers()
                            with open(fpath, "rb") as f:
                                while True:
                                    chunk = f.read(1048576)  # 1 MB streaming chunks (no size limit)
                                    if not chunk:
                                        break
                                    self.wfile.write(chunk)
                            return

                if parsed.path.startswith("/files/"):
                    parts = parsed.path.split("/")
                    if len(parts) >= 3:
                        fid = parts[2]
                        with parent._lock:
                            fpath = parent.shared_files.get(fid)
                        if fpath and fpath.exists():
                            self.send_response(200)
                            self.send_header("Content-Type", "application/octet-stream")
                            self.send_header("Content-Length", str(fpath.stat().st_size))
                            self.end_headers()
                            with open(fpath, "rb") as f:
                                while True:
                                    chunk = f.read(1048576)
                                    if not chunk:
                                        break
                                    self.wfile.write(chunk)
                            return
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_POST(self):
                parsed = urllib.parse.urlparse(self.path)
                length = int(self.headers.get("Content-Length", "0"))

                if parsed.path == "/mcp":
                    if not parent.mcp_enabled:
                        err_b = b'{"jsonrpc":"2.0","id":null,"error":{"code":-32000,"message":"MCP endpoint disabled"}}'
                        self.send_response(403)
                        self._send_mcp_cors()
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(err_b)))
                        self.end_headers()
                        self.wfile.write(err_b)
                        return
                    body = self.rfile.read(length) if length > 0 else b""
                    try:
                        payload = json.loads(body.decode("utf-8"))
                    except Exception as exc:
                        err_b = json.dumps(
                            {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Parse error: {exc}"}},
                            ensure_ascii=False,
                        ).encode("utf-8")
                        self.send_response(400)
                        self._send_mcp_cors()
                        self.send_header("Content-Type", "application/json; charset=utf-8")
                        self.send_header("Content-Length", str(len(err_b)))
                        self.end_headers()
                        self.wfile.write(err_b)
                        return

                    eng = parent._get_mcp_engine()
                    sid = (self.headers.get("Mcp-Session-Id") or "").strip()
                    if isinstance(payload, list):
                        resps = [r for r in (eng.handle_jsonrpc(it) for it in payload) if r is not None]
                        if not resps:
                            self.send_response(202)
                            self._send_mcp_cors()
                            self.send_header("Content-Length", "0")
                            self.end_headers()
                            return
                        out_b = json.dumps(resps, ensure_ascii=False).encode("utf-8")
                    else:
                        if isinstance(payload, dict) and payload.get("method") == "initialize" and not sid:
                            sid = uuid.uuid4().hex
                            parent._mcp_sessions.add(sid)
                        resp = eng.handle_jsonrpc(payload)
                        if resp is None:
                            self.send_response(202)
                            self._send_mcp_cors()
                            if sid:
                                self.send_header("Mcp-Session-Id", sid)
                            self.send_header("Content-Length", "0")
                            self.end_headers()
                            return
                        out_b = json.dumps(resp, ensure_ascii=False).encode("utf-8")

                    self.send_response(200)
                    self._send_mcp_cors()
                    if sid:
                        self.send_header("Mcp-Session-Id", sid)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(out_b)))
                    self.end_headers()
                    self.wfile.write(out_b)
                    return

                if parsed.path == "/api/heartbeat":
                    body = self.rfile.read(length)
                    try:
                        info = json.loads(body.decode("utf-8"))
                        stu_ch = int(info.get("channel", 1))
                        if stu_ch != parent.channel:
                            # If Teacher just migrated from stu_ch -> parent.channel, push SET_CHANNEL over HTTP fallback!
                            redir_cmd = None
                            with parent._lock:
                                redir = parent._channel_redirect
                            if redir is not None and stu_ch == redir[0] and time.time() <= redir[2]:
                                redir_cmd = {
                                    "cmd": "SET_CHANNEL",
                                    "targets": ["ALL"],
                                    "ts": time.time(),
                                    "teacher_ip": parent.teacher_ip,
                                    "channel": redir[0],
                                    "target_channel": redir[1],
                                }
                            if redir_cmd is not None:
                                resp_bytes = json.dumps({"ok": True, "seq": -1, "cmds": [redir_cmd]}).encode("utf-8")
                            else:
                                # Different classroom channel -> ignore cleanly so classes never cross-talk
                                resp_bytes = json.dumps({"ok": True, "ignored_channel": True, "seq": -1, "cmds": []}).encode("utf-8")
                            self.send_response(200)
                            self.send_header("Content-Type", "application/json")
                            self.send_header("Content-Length", str(len(resp_bytes)))
                            self.end_headers()
                            self.wfile.write(resp_bytes)
                            return
                        ip = info.get("ip") or self.client_address[0]
                        if ip in ("127.0.0.1", parent.teacher_ip) and parent.teacher_ip:
                            # Never allow the Teacher PC itself to register as a student (prevents hall-of-mirrors cast!)
                            resp_bytes = json.dumps({"ok": True, "ignored_self": True, "seq": -1, "cmds": []}).encode("utf-8")
                            self.send_response(200)
                            self.send_header("Content-Type", "application/json")
                            self.send_header("Content-Length", str(len(resp_bytes)))
                            self.end_headers()
                            self.wfile.write(resp_bytes)
                            return
                        # Per-student targeted channel migration redirect (stops cast + switches channel over HTTP, no flicker)
                        stu_redir = None
                        now_hb = time.time()
                        with parent._lock:
                            rec_r = parent._student_channel_redirects.get(ip)
                            if rec_r is not None:
                                if now_hb <= rec_r[2] and stu_ch == rec_r[0]:
                                    stu_redir = rec_r
                                elif now_hb > rec_r[2] or stu_ch == rec_r[1]:
                                    parent._student_channel_redirects.pop(ip, None)
                        if stu_redir is not None:
                            now_ts = time.time()
                            cmds = [
                                {
                                    "cmd": "STOP_CAST",
                                    "targets": [ip],
                                    "ts": now_ts,
                                    "teacher_ip": parent.teacher_ip,
                                    "channel": stu_redir[0],
                                },
                                {
                                    "cmd": "SET_CHANNEL",
                                    "targets": [ip],
                                    "ts": now_ts + 0.001,
                                    "teacher_ip": parent.teacher_ip,
                                    "channel": stu_redir[0],
                                    "target_channel": stu_redir[1],
                                },
                            ]
                            resp_bytes = json.dumps({"ok": True, "seq": -1, "cmds": cmds}).encode("utf-8")
                            self.send_response(200)
                            self.send_header("Content-Type", "application/json")
                            self.send_header("Content-Length", str(len(resp_bytes)))
                            self.end_headers()
                            self.wfile.write(resp_bytes)
                            return
                        info["ip"] = ip
                        info["last_seen"] = time.time()
                        thumb_b64 = info.pop("thumb_b64", None)
                        if thumb_b64:
                            info["thumb_bytes"] = base64.b64decode(thumb_b64)
                        with parent._lock:
                            prev = parent.students.get(ip, {})
                            if "thumb_bytes" not in info and "thumb_bytes" in prev:
                                info["thumb_bytes"] = prev["thumb_bytes"]
                            parent.students[ip] = info
                        if parent.on_student_update:
                            parent.on_student_update(info)
                        last_seq = int(info.get("last_seq", -1))
                        cur_seq, cmds = parent.pull_commands(last_seq, ip, str(info.get("name", "")))
                        grp_sid = ""
                        if parent.get_group_session_id:
                            try:
                                grp_sid = str(parent.get_group_session_id() or "")
                            except Exception:
                                grp_sid = ""
                        resp_bytes = json.dumps(
                            {"ok": True, "seq": cur_seq, "cmds": cmds, "group_session_id": grp_sid},
                            ensure_ascii=False,
                        ).encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(resp_bytes)))
                        self.end_headers()
                        self.wfile.write(resp_bytes)
                    except Exception:
                        self.send_response(400)
                        self.end_headers()
                    return

                if parsed.path == "/api/rev_audio_stream":
                    qs = urllib.parse.parse_qs(parsed.query)
                    sip = qs.get("ip", [self.client_address[0]])[0]
                    try:
                        self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    except Exception:
                        pass
                    try:
                        while True:
                            chunk = self.rfile.read(1920)
                            if not chunk:
                                break
                            parent.push_rev_audio(sip, chunk)
                    except Exception:
                        pass
                    try:
                        ok_b = b'{"ok":true}'
                        self.send_response(200)
                        self.send_header("Content-Length", str(len(ok_b)))
                        self.end_headers()
                        self.wfile.write(ok_b)
                    except Exception:
                        pass
                    return

                if parsed.path == "/api/rev_frame_stream":
                    qs = urllib.parse.parse_qs(parsed.query)
                    sip = qs.get("ip", [self.client_address[0]])[0]
                    try:
                        self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    except Exception:
                        pass
                    try:
                        while True:
                            hdr = self.rfile.read(4)
                            if len(hdr) < 4:
                                break
                            flen = struct.unpack(">I", hdr)[0]
                            if flen == 0 or flen > 4_000_000:
                                break
                            jpg = self.rfile.read(flen)
                            if len(jpg) < flen:
                                break
                            parent.push_rev_frame(sip, jpg)
                    except Exception:
                        pass
                    try:
                        ok_b = b'{"ok":true}'
                        self.send_response(200)
                        self.send_header("Content-Length", str(len(ok_b)))
                        self.end_headers()
                        self.wfile.write(ok_b)
                    except Exception:
                        pass
                    return

                if parsed.path == "/api/rev_frame":
                    qs = urllib.parse.parse_qs(parsed.query)
                    sip = qs.get("ip", [self.client_address[0]])[0]
                    jpg = self.rfile.read(length) if length > 0 else b""
                    if jpg:
                        parent.push_rev_frame(sip, jpg)
                    ok_b = b'{"ok":true}'
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(ok_b)))
                    self.end_headers()
                    self.wfile.write(ok_b)
                    return

                if parsed.path == "/api/rev_clipboard_file":
                    qs = urllib.parse.parse_qs(parsed.query)
                    sip = str(qs.get("ip", [self.client_address[0]])[0] or "").strip()
                    tok = str(qs.get("token", [""])[0] or "").strip()
                    try:
                        eid = int(qs.get("id", ["-1"])[0])
                    except Exception:
                        eid = -1
                    if not sip or not tok or eid < 0 or length < 0 or length > MAX_CLIP_REV_FILES_BYTES:
                        self.send_response(413 if length > MAX_CLIP_REV_FILES_BYTES else 400)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    safe_tok = "".join(c for c in tok if c.isalnum() or c in "_-")[:24] or "rev"
                    dst_dir = get_clip_cache_root() / f"rev_stage_{safe_tok}"
                    dst_dir.mkdir(parents=True, exist_ok=True)
                    dst = dst_dir / f"{eid}.bin"
                    try:
                        rem = length
                        with open(dst, "wb") as fp:
                            while rem > 0:
                                chunk = self.rfile.read(min(1048576, rem))
                                if not chunk:
                                    break
                                fp.write(chunk)
                                rem -= len(chunk)
                        if rem != 0:
                            dst.unlink(missing_ok=True)
                            self.send_response(400)
                            self.send_header("Content-Length", "0")
                            self.end_headers()
                            return
                        parent.store_rev_clip_file(sip, tok, eid, dst)
                        ok_b = b'{"ok":true}'
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(ok_b)))
                        self.end_headers()
                        self.wfile.write(ok_b)
                    except Exception:
                        try:
                            dst.unlink(missing_ok=True)
                        except Exception:
                            pass
                        self.send_response(500)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                    return

                if parsed.path == "/api/rev_clipboard":
                    qs = urllib.parse.parse_qs(parsed.query)
                    sip = str(qs.get("ip", [self.client_address[0]])[0] or "").strip()
                    if length <= 0 or length > (MAX_CLIP_IMAGE_B64_LEN + 65536):
                        self.send_response(413 if length > 0 else 400)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    body = self.rfile.read(length)
                    try:
                        raw = json.loads(body.decode("utf-8"))
                        seq = parent.push_rev_clipboard(sip, raw)
                        if seq > 0:
                            ok_b = json.dumps({"ok": True, "seq": seq}).encode("utf-8")
                            self.send_response(200)
                            self.send_header("Content-Type", "application/json")
                            self.send_header("Content-Length", str(len(ok_b)))
                            self.end_headers()
                            self.wfile.write(ok_b)
                        else:
                            self.send_response(400)
                            self.send_header("Content-Length", "0")
                            self.end_headers()
                    except Exception:
                        self.send_response(400)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                    return

                if parsed.path == "/api/rev_input":
                    qs = urllib.parse.parse_qs(parsed.query)
                    sip = qs.get("ip", [""])[0]
                    body = self.rfile.read(length) if length > 0 else b"{}"
                    try:
                        evt = json.loads(body.decode("utf-8"))
                        if sip:
                            parent.push_rev_input(sip, evt)
                        ok_b = b'{"ok":true}'
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(ok_b)))
                        self.end_headers()
                        self.wfile.write(ok_b)
                    except Exception:
                        self.send_response(400)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                    return

                if parsed.path == "/api/group_draw":
                    body = self.rfile.read(length) if length > 0 else b"{}"
                    try:
                        draw_req = json.loads(body.decode("utf-8"))
                        draw_req["client_ip"] = self.client_address[0]
                        draw_req["ip"] = draw_req.get("ip") or self.client_address[0]
                        if parent.on_group_draw:
                            res = parent.on_group_draw(draw_req) or {"ok": False, "error": "分组未开启"}
                        else:
                            res = {"ok": False, "error": "分组服务未就绪"}
                        resp_bytes = json.dumps(res, ensure_ascii=False).encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(resp_bytes)))
                        self.end_headers()
                        self.wfile.write(resp_bytes)
                    except Exception as e:
                        err_b = json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False).encode("utf-8")
                        self.send_response(400)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(err_b)))
                        self.end_headers()
                        self.wfile.write(err_b)
                    return

                if parsed.path == "/api/group_team_action":
                    body = self.rfile.read(length) if length > 0 else b"{}"
                    try:
                        act_req = json.loads(body.decode("utf-8"))
                        act_req["client_ip"] = self.client_address[0]
                        act_req["ip"] = act_req.get("ip") or self.client_address[0]
                        if parent.on_group_team_action:
                            res = parent.on_group_team_action(act_req) or {"ok": False, "error": "组队服务未就绪"}
                        else:
                            res = {"ok": False, "error": "组队服务未就绪"}
                        resp_bytes = json.dumps(res, ensure_ascii=False).encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(resp_bytes)))
                        self.end_headers()
                        self.wfile.write(resp_bytes)
                    except Exception as e:
                        err_b = json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False).encode("utf-8")
                        self.send_response(400)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(err_b)))
                        self.end_headers()
                        self.wfile.write(err_b)
                    return

                if parsed.path == "/api/class_chat_apply":
                    body = self.rfile.read(length) if length > 0 else b"{}"
                    try:
                        app_req = json.loads(body.decode("utf-8"))
                        app_req["client_ip"] = self.client_address[0]
                        app_req["ip"] = app_req.get("ip") or self.client_address[0]
                        if parent.on_class_chat_apply:
                            res = parent.on_class_chat_apply(app_req) or {"ok": False, "error": "申请服务未就绪"}
                        else:
                            res = {"ok": False, "error": "申请服务未就绪"}
                        resp_bytes = json.dumps(res, ensure_ascii=False).encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(resp_bytes)))
                        self.end_headers()
                        self.wfile.write(resp_bytes)
                    except Exception as e:
                        err_b = json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False).encode("utf-8")
                        self.send_response(400)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(err_b)))
                        self.end_headers()
                        self.wfile.write(err_b)
                    return

                if parsed.path == "/api/group_chat":
                    body = self.rfile.read(length) if length > 0 else b"{}"
                    try:
                        chat_req = json.loads(body.decode("utf-8"))
                        chat_req["client_ip"] = self.client_address[0]
                        chat_req["ip"] = chat_req.get("ip") or self.client_address[0]
                        if parent.on_group_chat:
                            res = parent.on_group_chat(chat_req) or {"ok": False, "error": "小组聊天未就绪"}
                        else:
                            res = {"ok": False, "error": "小组聊天未就绪"}
                        resp_bytes = json.dumps(res, ensure_ascii=False).encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(resp_bytes)))
                        self.end_headers()
                        self.wfile.write(resp_bytes)
                    except Exception as e:
                        err_b = json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False).encode("utf-8")
                        self.send_response(400)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(err_b)))
                        self.end_headers()
                        self.wfile.write(err_b)
                    return

                if parsed.path == "/api/student_chat":
                    body = self.rfile.read(length) if length > 0 else b"{}"
                    try:
                        chat_msg = json.loads(body.decode("utf-8"))
                        chat_msg["ip"] = chat_msg.get("ip") or self.client_address[0]
                        chat_msg["ts"] = float(chat_msg.get("ts") or time.time())
                        if parent.on_student_chat and str(chat_msg.get("text") or "").strip():
                            parent.on_student_chat(chat_msg)
                        ok_b = b'{"ok":true}'
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(ok_b)))
                        self.end_headers()
                        self.wfile.write(ok_b)
                    except Exception:
                        self.send_response(400)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                    return

                if parsed.path == "/api/student_checkin":
                    body = self.rfile.read(length) if length > 0 else b"{}"
                    try:
                        req = json.loads(body.decode("utf-8"))
                        if not isinstance(req, dict):
                            req = {}
                        req["client_ip"] = self.client_address[0]
                        req["ip"] = req.get("ip") or self.client_address[0]
                        if parent.on_student_checkin:
                            res = parent.on_student_checkin(req) or {"ok": False, "error": "签到服务未就绪"}
                        else:
                            res = {"ok": False, "error": "签到服务未就绪"}
                        resp_bytes = json.dumps(res, ensure_ascii=False).encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json; charset=utf-8")
                        self.send_header("Cache-Control", "no-store")
                        self.send_header("Content-Length", str(len(resp_bytes)))
                        self.end_headers()
                        self.wfile.write(resp_bytes)
                    except Exception as e:
                        err_b = json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False).encode("utf-8")
                        self.send_response(400)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(err_b)))
                        self.end_headers()
                        self.wfile.write(err_b)
                    return

                if parsed.path == "/api/ext/checkin_bridge":
                    body = self.rfile.read(length) if length > 0 else b"{}"
                    try:
                        req = json.loads(body.decode("utf-8"))
                        if not isinstance(req, dict):
                            req = {}
                        if parent.on_ext_checkin_bridge:
                            res = parent.on_ext_checkin_bridge(req) or {"ok": True}
                        else:
                            res = {"ok": False, "error": "签到桥接未就绪"}
                        resp_bytes = json.dumps(res, ensure_ascii=False).encode("utf-8")
                        self.send_response(200)
                        self._send_ext_cors()
                        self.send_header("Content-Type", "application/json; charset=utf-8")
                        self.send_header("Cache-Control", "no-store")
                        self.send_header("Content-Length", str(len(resp_bytes)))
                        self.end_headers()
                        self.wfile.write(resp_bytes)
                    except Exception as e:
                        err_b = json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False).encode("utf-8")
                        self.send_response(400)
                        self._send_ext_cors()
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(err_b)))
                        self.end_headers()
                        self.wfile.write(err_b)
                    return

                if parsed.path == "/api/ext/checkin_result":
                    body = self.rfile.read(length) if length > 0 else b"{}"
                    try:
                        req = json.loads(body.decode("utf-8"))
                        if not isinstance(req, dict):
                            req = {}
                        if parent.on_ext_checkin_result:
                            res = parent.on_ext_checkin_result(req) or {"ok": True}
                        else:
                            res = {"ok": True}
                        resp_bytes = json.dumps(res, ensure_ascii=False).encode("utf-8")
                        self.send_response(200)
                        self._send_ext_cors()
                        self.send_header("Content-Type", "application/json; charset=utf-8")
                        self.send_header("Cache-Control", "no-store")
                        self.send_header("Content-Length", str(len(resp_bytes)))
                        self.end_headers()
                        self.wfile.write(resp_bytes)
                    except Exception as e:
                        err_b = json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False).encode("utf-8")
                        self.send_response(400)
                        self._send_ext_cors()
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(err_b)))
                        self.end_headers()
                        self.wfile.write(err_b)
                    return

                if parsed.path == "/api/ext/trigger_checkin":
                    body = self.rfile.read(length) if length > 0 else b"{}"
                    try:
                        req = json.loads(body.decode("utf-8"))
                        if not isinstance(req, dict):
                            req = {}
                        if parent.on_ext_trigger_checkin:
                            res = parent.on_ext_trigger_checkin(req) or {"ok": False, "error": "签到触发未就绪"}
                        else:
                            res = {"ok": False, "error": "签到触发未就绪"}
                        resp_bytes = json.dumps(res, ensure_ascii=False).encode("utf-8")
                        self.send_response(200)
                        self._send_ext_cors()
                        self.send_header("Content-Type", "application/json; charset=utf-8")
                        self.send_header("Cache-Control", "no-store")
                        self.send_header("Content-Length", str(len(resp_bytes)))
                        self.end_headers()
                        self.wfile.write(resp_bytes)
                    except Exception as e:
                        err_b = json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False).encode("utf-8")
                        self.send_response(400)
                        self._send_ext_cors()
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(err_b)))
                        self.end_headers()
                        self.wfile.write(err_b)
                    return

                if parsed.path == "/api/poll_vote":
                    body = self.rfile.read(length)
                    try:
                        vote = json.loads(body.decode("utf-8"))
                        vote["ip"] = vote.get("ip") or self.client_address[0]
                        snap = parent.record_poll_vote_state(vote)
                        if parent.on_poll_vote:
                            parent.on_poll_vote(vote)
                        resp_obj = {"ok": True}
                        if snap is not None:
                            resp_obj["state"] = snap
                        ok_b = json.dumps(resp_obj, ensure_ascii=False).encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json; charset=utf-8")
                        self.send_header("Cache-Control", "no-store")
                        self.send_header("Content-Length", str(len(ok_b)))
                        self.end_headers()
                        self.wfile.write(ok_b)
                    except Exception:
                        self.send_response(400)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                    return

                if parsed.path == "/api/transfer_progress":
                    body = self.rfile.read(length)
                    try:
                        prog = json.loads(body.decode("utf-8"))
                        prog["ip"] = prog.get("ip") or self.client_address[0]
                        if parent.on_transfer_progress:
                            parent.on_transfer_progress(prog)
                        ok_b = b'{"ok":true}'
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(ok_b)))
                        self.end_headers()
                        self.wfile.write(ok_b)
                    except Exception:
                        self.send_response(400)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                    return

                if parsed.path == "/api/chat_upload":
                    qs = urllib.parse.parse_qs(parsed.query)
                    raw_fn = qs.get("filename", [f"attachment_{int(time.time())}"])[0]
                    orig_name = Path(raw_fn.replace("\\", "/")).name or f"attachment_{int(time.time())}"
                    safe_name = "".join(c for c in orig_name if c not in r'\/:*?"<>|').strip() or f"file_{int(time.time())}"
                    if len(safe_name) > 160:
                        stem = Path(safe_name).stem[:120]
                        suf = Path(safe_name).suffix[:30]
                        safe_name = f"{stem}{suf}"
                    fid = uuid.uuid4().hex[:12]
                    parent.chat_attach_dir.mkdir(parents=True, exist_ok=True)
                    dest = parent.chat_attach_dir / f"{fid}_{safe_name}"
                    written = 0
                    try:
                        remaining = length
                        with open(dest, "wb") as f:
                            if remaining > 0:
                                while remaining > 0:
                                    chunk = self.rfile.read(min(1048576, remaining))
                                    if not chunk:
                                        break
                                    f.write(chunk)
                                    written += len(chunk)
                                    remaining -= len(chunk)
                            elif "Content-Length" not in self.headers:
                                while True:
                                    chunk = self.rfile.read(1048576)
                                    if not chunk:
                                        break
                                    f.write(chunk)
                                    written += len(chunk)
                        with parent._lock:
                            parent.chat_files[fid] = (dest, orig_name, written)
                        q_nm = urllib.parse.quote(orig_name, safe="")
                        res_obj = {
                            "ok": True,
                            "file_id": fid,
                            "filename": orig_name,
                            "size": written,
                            "url": f"/chat_file/{fid}/{q_nm}",
                        }
                        resp_bytes = json.dumps(res_obj, ensure_ascii=False).encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(resp_bytes)))
                        self.end_headers()
                        self.wfile.write(resp_bytes)
                    except Exception as e:
                        try:
                            dest.unlink(missing_ok=True)
                        except Exception:
                            pass
                        err_b = json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False).encode("utf-8")
                        self.send_response(500)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(err_b)))
                        self.end_headers()
                        self.wfile.write(err_b)
                    return

                if parsed.path == "/api/upload":
                    qs = urllib.parse.parse_qs(parsed.query)
                    student = qs.get("student", [self.client_address[0]])[0]
                    filename = qs.get("filename", [f"file_{int(time.time())}"])[0]
                    relpath = qs.get("relpath", [""])[0]
                    safe_student = "".join(c for c in student if c not in r'\/:*?"<>|') or "unknown"
                    dest_dir = parent.upload_dir / safe_student
                    if relpath:
                        rel_parts = [p for p in Path(relpath.replace("\\", "/")).parts if p not in ("", ".", "..", "/", "\\")]
                        if rel_parts:
                            dest = dest_dir.joinpath(*rel_parts)
                            dest.parent.mkdir(parents=True, exist_ok=True)
                        else:
                            dest_dir.mkdir(parents=True, exist_ok=True)
                            dest = dest_dir / Path(filename).name
                    else:
                        dest_dir.mkdir(parents=True, exist_ok=True)
                        dest = dest_dir / Path(filename).name
                    if dest.exists():
                        # If file is currently locked by teacher, save alongside without failing
                        try:
                            with open(dest, "ab"):
                                pass
                        except PermissionError:
                            stem, suf = dest.stem, dest.suffix
                            for idx in range(2, 1000):
                                cand = dest.parent / f"{stem}_{idx}{suf}"
                                if not cand.exists():
                                    dest = cand
                                    break

                    remaining = length
                    with open(dest, "wb") as f:
                        while remaining > 0:
                            chunk = self.rfile.read(min(1048576, remaining))
                            if not chunk:
                                break
                            f.write(chunk)
                            remaining -= len(chunk)

                    if parent.on_file_uploaded:
                        parent.on_file_uploaded(safe_student, dest)
                    ok_b = b'{"ok":true}'
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(ok_b)))
                    self.end_headers()
                    self.wfile.write(ok_b)
                    return

                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()

        self._server = _ReuseThreadingHTTPServer(("0.0.0.0", self.port), Handler)
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def stop(self) -> None:
        if self._server:
            try:
                self._server.shutdown()
                self._server.server_close()
            except Exception:
                pass
            self._server = None
