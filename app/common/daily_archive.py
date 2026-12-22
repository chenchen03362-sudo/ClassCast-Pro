"""Permanent per-day classroom archive for ClassCast Pro (messages, files, URLs, polls, homework, recordings).

Unlike the 24-hour rolling UI chat cache, this append-only JSONL archive never expires and also
retroactively merges legacy runtime logs, active chat stores, and filesystem recordings/homework
so AI agents (via MCP) can inspect ANY class date immediately.
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import re
import struct
import threading
import time
import uuid
from pathlib import Path
from typing import Optional

from common.protocol import get_config_path, load_config

_ARCHIVE_LOCK = threading.Lock()
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_REC_DATE_YMD_RE = re.compile(r"(20\d{2})[-_]?(\d{2})[-_]?(\d{2})")
_REC_DIR_MD_RE = re.compile(r"^(\d{1,2})[.\-_](\d{1,2})$")
_LOG_LINE_RE = re.compile(r"^\[(\d{4}-\d{2}-\d{2})\s+(\d{2}:\d{2}:\d{2})\]\s+(.*)$")


def get_data_dir(cfg_path: Optional[Path] = None) -> Path:
    return (cfg_path or get_config_path()).parent


def get_archive_dir(data_dir: Optional[Path] = None) -> Path:
    d = (data_dir or get_data_dir()) / "daily_archive"
    d.mkdir(parents=True, exist_ok=True)
    return d


def resolve_date_str(date_str: Optional[str] = None, now: Optional[_dt.datetime] = None) -> str:
    """Normalize date strings: '', 'today' -> today; 'yesterday' -> yesterday; '20261222' -> '2026-12-22'."""
    dt_now = now or _dt.datetime.now()
    raw = str(date_str or "").strip().lower()
    if not raw or raw in ("today", "今天", "今日"):
        return dt_now.strftime("%Y-%m-%d")
    if raw in ("yesterday", "昨天", "昨日"):
        return (dt_now - _dt.timedelta(days=1)).strftime("%Y-%m-%d")
    if _DATE_RE.match(raw):
        return raw
    m = re.match(r"^(20\d{2})[/._-]?(\d{1,2})[/._-]?(\d{1,2})$", raw)
    if m:
        return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    m_md = re.match(r"^(\d{1,2})[/._-](\d{1,2})$", raw)
    if m_md:
        return f"{dt_now.year:04d}-{int(m_md.group(1)):02d}-{int(m_md.group(2)):02d}"
    return dt_now.strftime("%Y-%m-%d")


def read_mp4_duration_seconds(path: Path) -> float:
    """Fast (<0.5ms) pure-Python MP4 duration parser via moov/mvhd box; returns 0.0 if unreadable."""
    try:
        fsize = path.stat().st_size
        if fsize < 32:
            return 0.0

        def _parse_mvhd(buf: bytes) -> float:
            if len(buf) < 20:
                return 0.0
            ver = buf[0]
            if ver == 1 and len(buf) >= 32:
                timescale = struct.unpack(">I", buf[20:24])[0]
                duration = struct.unpack(">Q", buf[24:32])[0]
            elif ver == 0 and len(buf) >= 20:
                timescale = struct.unpack(">I", buf[12:16])[0]
                duration = struct.unpack(">I", buf[16:20])[0]
            else:
                return 0.0
            if timescale > 0 and duration > 0:
                return float(duration) / float(timescale)
            return 0.0

        def _scan_moov(fh, start: int, end: int) -> float:
            pos = start
            while pos + 8 <= end:
                fh.seek(pos)
                hdr = fh.read(8)
                if len(hdr) < 8:
                    break
                sz, btype = struct.unpack(">I4s", hdr)
                hdr_len = 8
                if sz == 1:
                    ext = fh.read(8)
                    if len(ext) < 8:
                        break
                    sz = struct.unpack(">Q", ext)[0]
                    hdr_len = 16
                elif sz == 0:
                    sz = end - pos
                if sz < hdr_len or pos + sz > end:
                    break
                if btype == b"mvhd":
                    body = fh.read(min(64, sz - hdr_len))
                    return _parse_mvhd(body)
                pos += sz
            return 0.0

        with open(path, "rb") as fh:
            pos = 0
            while pos + 8 <= fsize:
                fh.seek(pos)
                hdr = fh.read(8)
                if len(hdr) < 8:
                    break
                sz, btype = struct.unpack(">I4s", hdr)
                hdr_len = 8
                if sz == 1:
                    ext = fh.read(8)
                    if len(ext) < 8:
                        break
                    sz = struct.unpack(">Q", ext)[0]
                    hdr_len = 16
                elif sz == 0:
                    sz = fsize - pos
                if sz < hdr_len:
                    break
                box_end = min(fsize, pos + sz)
                if btype == b"moov":
                    dur = _scan_moov(fh, pos + hdr_len, box_end)
                    if dur > 0:
                        return dur
                pos = box_end
    except Exception:
        pass
    return 0.0


def format_duration(sec: float) -> str:
    s = max(0, int(round(sec)))
    h, rem = divmod(s, 3600)
    m, sec_i = divmod(rem, 60)
    if h > 0:
        return f"{h:02d}:{m:02d}:{sec_i:02d}"
    return f"{m:02d}:{sec_i:02d}"


def format_size_short(nbytes: int) -> str:
    b = max(0, int(nbytes or 0))
    if b >= 1024 * 1024 * 1024:
        return f"{b / (1024 ** 3):.2f}GB"
    if b >= 1024 * 1024:
        return f"{b / (1024 ** 2):.1f}MB"
    if b >= 1024:
        return f"{b / 1024:.0f}KB"
    return f"{b}B"


def get_configured_record_dirs(cfg: dict) -> list[Path]:
    """Return existing recording directories (primary configured dir + sibling 录屏归档 if present)."""
    dirs: list[Path] = []
    rec_raw = str(cfg.get("record_dir") or "").strip()
    if rec_raw:
        p = Path(rec_raw)
        if p.exists() and p.is_dir():
            dirs.append(p)
        sib = p.parent / "录屏归档"
        if sib.exists() and sib.is_dir() and sib != p:
            dirs.append(sib)
    else:
        default_dir = Path.home() / "Videos" / "ClassCastPro_录屏"
        if default_dir.exists() and default_dir.is_dir():
            dirs.append(default_dir)
    # Deduplicate preserving order
    seen: set[str] = set()
    uniq: list[Path] = []
    for d in dirs:
        k = str(d.resolve()).lower()
        if k not in seen:
            seen.add(k)
            uniq.append(d)
    return uniq


def get_default_notes_dir(cfg: dict) -> Path:
    custom = str(cfg.get("mcp_notes_dir") or "").strip()
    if custom:
        return Path(custom)
    rec_raw = str(cfg.get("record_dir") or "").strip()
    if rec_raw:
        rec_p = Path(rec_raw)
        if rec_p.parent.exists():
            return rec_p.parent / "课堂笔记"
    return Path.home() / "Desktop" / "ClassCast_课堂笔记"


class DailyClassroomArchive:
    """Thread-safe permanent per-day JSONL classroom event store."""

    def __init__(self, data_dir: Optional[Path] = None):
        self.data_dir = Path(data_dir) if data_dir is not None else get_data_dir()
        self.archive_dir = self.data_dir / "daily_archive"

    def _file_for_date(self, date_str: str) -> Path:
        return self.archive_dir / f"{date_str}.jsonl"

    def record(self, event_type: str, data: dict, ts: Optional[float] = None, event_id: str = "") -> dict:
        t = time.time() if ts is None else float(ts)
        dt = _dt.datetime.fromtimestamp(t)
        date_str = dt.strftime("%Y-%m-%d")
        entry = {
            "id": str(event_id or uuid.uuid4().hex[:12]),
            "ts": round(t, 3),
            "time": dt.strftime("%H:%M:%S"),
            "type": str(event_type),
            **dict(data or {}),
        }
        line = json.dumps(entry, ensure_ascii=False)
        fpath = self._file_for_date(date_str)
        with _ARCHIVE_LOCK:
            try:
                self.archive_dir.mkdir(parents=True, exist_ok=True)
                with open(fpath, "a", encoding="utf-8") as fh:
                    fh.write(line + "\n")
            except Exception:
                pass
        return entry

    def read_raw_events(self, date_str: str) -> list[dict]:
        fpath = self._file_for_date(date_str)
        if not fpath.exists():
            return []
        out: list[dict] = []
        try:
            with open(fpath, "r", encoding="utf-8", errors="ignore") as fh:
                for line in fh:
                    s = line.strip()
                    if not s:
                        continue
                    try:
                        obj = json.loads(s)
                        if isinstance(obj, dict) and obj.get("type"):
                            out.append(obj)
                    except Exception:
                        continue
        except Exception:
            pass
        return out

    @staticmethod
    def _infer_recording_date(path: Path) -> str:
        """Infer YYYY-MM-DD from filename (e.g. 课堂录屏_20261222_103055.mp4), parent folder (12.21), or mtime."""
        m = _REC_DATE_YMD_RE.search(path.name)
        if m:
            y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
            if 1 <= mo <= 12 and 1 <= d <= 31:
                return f"{y:04d}-{mo:02d}-{d:02d}"
        try:
            mtime_dt = _dt.datetime.fromtimestamp(path.stat().st_mtime)
        except Exception:
            mtime_dt = _dt.datetime.now()
        pm = _REC_DIR_MD_RE.match(path.parent.name.strip())
        if pm:
            mo, d = int(pm.group(1)), int(pm.group(2))
            if 1 <= mo <= 12 and 1 <= d <= 31:
                return f"{mtime_dt.year:04d}-{mo:02d}-{d:02d}"
        return mtime_dt.strftime("%Y-%m-%d")

    def _scan_recordings_for_date(self, date_str: str, cfg: dict) -> list[dict]:
        found: dict[str, dict] = {}
        video_exts = {".mp4", ".mkv", ".mov", ".ts"}
        for root in get_configured_record_dirs(cfg):
            try:
                # Scan root + 1 level of subdirectories (e.g., E:\AI班级\录屏\12.21\*.mp4)
                candidates: list[Path] = []
                for p in root.iterdir():
                    if p.is_file() and p.suffix.lower() in video_exts:
                        candidates.append(p)
                    elif p.is_dir():
                        try:
                            for sub in p.iterdir():
                                if sub.is_file() and sub.suffix.lower() in video_exts:
                                    candidates.append(sub)
                        except Exception:
                            pass
                for vp in candidates:
                    if self._infer_recording_date(vp) != date_str:
                        continue
                    key = str(vp.resolve()).lower()
                    if key in found:
                        continue
                    try:
                        st = vp.stat()
                        size_b = int(st.st_size)
                        mtime = float(st.st_mtime)
                    except Exception:
                        continue
                    dur = read_mp4_duration_seconds(vp)
                    # Extract start time from filename if present, else mtime
                    tm = re.search(r"20\d{6}_(\d{2})(\d{2})(\d{2})", vp.name)
                    if tm:
                        time_str = f"{tm.group(1)}:{tm.group(2)}:{tm.group(3)}"
                    else:
                        start_ts = max(0.0, mtime - dur) if dur > 0 else mtime
                        time_str = _dt.datetime.fromtimestamp(start_ts).strftime("%H:%M:%S")
                    found[key] = {
                        "path": str(vp.resolve()),
                        "filename": vp.name,
                        "size_bytes": size_b,
                        "duration_sec": round(dur, 1),
                        "time": time_str,
                        "mtime": mtime,
                    }
            except Exception:
                pass
        recs = list(found.values())
        recs.sort(key=lambda r: (r["time"], r["filename"]))
        return recs

    def _scan_chat_histories_for_date(self, date_str: str, seen_ids: set[str]) -> tuple[list[dict], list[dict]]:
        """Read 24h rolling teacher chat JSON files as fallback for events prior to permanent archive."""
        class_msgs: list[dict] = []
        dm_msgs: list[dict] = []

        # 1) Class chat
        cc_path = self.data_dir / "teacher_class_chat_history.json"
        if cc_path.exists():
            try:
                raw = json.loads(cc_path.read_text(encoding="utf-8"))
                for peer, items in (raw.items() if isinstance(raw, dict) else []):
                    for m in (items if isinstance(items, list) else []):
                        ts = float(m.get("ts") or 0.0)
                        if ts <= 0 or _dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d") != date_str:
                            continue
                        mid = str(m.get("msg_id") or m.get("id") or "")
                        if mid and mid in seen_ids:
                            continue
                        if mid:
                            seen_ids.add(mid)
                        att = m.get("attachment") if isinstance(m.get("attachment"), dict) else None
                        file_path = ""
                        if att and att.get("file_id"):
                            cand = self._resolve_chat_attachment(str(att["file_id"]))
                            if cand:
                                file_path = str(cand)
                        class_msgs.append({
                            "id": mid,
                            "ts": ts,
                            "time": _dt.datetime.fromtimestamp(ts).strftime("%H:%M:%S"),
                            "type": "class_chat",
                            "role": "teacher" if str(m.get("sender") or "").upper() == "TEACHER" else "student",
                            "sender": str(m.get("sender_name") or m.get("sender") or ""),
                            "text": str(m.get("text") or ""),
                            "filename": str(att.get("filename") or "") if att else "",
                            "size": int(att.get("size") or 0) if att else 0,
                            "path": file_path,
                        })
            except Exception:
                pass

        # 2) 1-on-1 teacher-student chats
        dm_path = self.data_dir / "teacher_chat_history.json"
        if dm_path.exists():
            try:
                raw = json.loads(dm_path.read_text(encoding="utf-8"))
                for peer, items in (raw.items() if isinstance(raw, dict) else []):
                    for m in (items if isinstance(items, list) else []):
                        ts = float(m.get("ts") or 0.0)
                        if ts <= 0 or _dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d") != date_str:
                            continue
                        mid = str(m.get("msg_id") or m.get("id") or "")
                        if mid and mid in seen_ids:
                            continue
                        if mid:
                            seen_ids.add(mid)
                        role = "teacher" if str(m.get("sender") or "").lower() == "teacher" else "student"
                        dm_msgs.append({
                            "id": mid,
                            "ts": ts,
                            "time": _dt.datetime.fromtimestamp(ts).strftime("%H:%M:%S"),
                            "type": "student_dm",
                            "role": role,
                            "sender": str(m.get("sender_name") or ("老师" if role == "teacher" else peer)),
                            "peer": str(peer),
                            "text": str(m.get("text") or ""),
                        })
            except Exception:
                pass
        return class_msgs, dm_msgs

    def _resolve_chat_attachment(self, file_id: str) -> Optional[Path]:
        att_dir = self.data_dir / "chat_attachments"
        if not att_dir.exists() or not file_id:
            return None
        try:
            for p in att_dir.glob(f"{file_id}_*"):
                if p.is_file():
                    return p
        except Exception:
            pass
        return None

    def _parse_runtime_log_for_date(self, date_str: str) -> list[dict]:
        """Retroactively mine teacher_runtime.log for historical dates before permanent archive existed."""
        events: list[dict] = []
        for name in ("teacher_runtime.log.bak", "teacher_runtime.log"):
            lp = self.data_dir / name
            if not lp.exists():
                continue
            try:
                with open(lp, "r", encoding="utf-8", errors="ignore") as fh:
                    for line in fh:
                        m = _LOG_LINE_RE.match(line.strip())
                        if not m or m.group(1) != date_str:
                            continue
                        tstr, body = m.group(2), m.group(3)
                        if body.startswith("已发消息给【"):
                            mm = re.match(r"^已发消息给【(.+?)】：(.*)$", body)
                            if mm:
                                events.append({"time": tstr, "type": "broadcast_msg", "scope": mm.group(1), "text": mm.group(2), "_legacy": True})
                        elif body.startswith("[学生消息] "):
                            mm = re.match(r"^\[学生消息\]\s+(.+?)：(.*)$", body)
                            if mm:
                                events.append({"time": tstr, "type": "student_dm", "role": "student", "sender": mm.group(1), "text": mm.group(2), "_legacy": True})
                        elif body.startswith("[回复学生] -> "):
                            mm = re.match(r"^\[回复学生\] -> (.+?)：(.*)$", body)
                            if mm:
                                events.append({"time": tstr, "type": "student_dm", "role": "teacher", "sender": "老师", "peer": mm.group(1), "text": mm.group(2), "_legacy": True})
                        elif body.startswith("已为【") and "打开网页：" in body:
                            mm = re.match(r"^已为【(.+?)】打开网页：(.*)$", body)
                            if mm:
                                events.append({"time": tstr, "type": "open_target", "mode": "url", "scope": mm.group(1), "value": mm.group(2), "_legacy": True})
                        elif body.startswith("已推送网址："):
                            events.append({"time": tstr, "type": "open_target", "mode": "url", "scope": "全班", "value": body[len("已推送网址："):], "_legacy": True})
                        elif body.startswith("已为【") and "打开文件夹：" in body:
                            mm = re.match(r"^已为【(.+?)】打开文件夹：(.*)$", body)
                            if mm:
                                events.append({"time": tstr, "type": "open_target", "mode": "folder", "scope": mm.group(1), "value": mm.group(2), "_legacy": True})
                        elif body.startswith("开始分发："):
                            mm = re.match(r"^开始分发：(.+?)（(\d+)\s*个文件，(.+?)）\s*->\s*(.*)$", body)
                            if mm:
                                events.append({
                                    "time": tstr,
                                    "type": "distribute_files",
                                    "title": mm.group(1),
                                    "total_files": int(mm.group(2)),
                                    "size_text": mm.group(3),
                                    "scope": mm.group(4),
                                    "files": [],
                                    "_legacy": True,
                                })
                        elif body.startswith("已向") and "发起投票：" in body:
                            mm = re.match(r"^已向(.+?)发起投票：(.*)$", body)
                            if mm:
                                events.append({"time": tstr, "type": "poll", "scope": mm.group(1), "question": mm.group(2), "_legacy": True})
                        elif body.startswith("收到作业 ["):
                            mm = re.match(r"^收到作业 \[(.+?)\]：(.+?)（目录：(.+?)）$", body)
                            if mm:
                                events.append({"time": tstr, "type": "homework_upload", "student": mm.group(1), "filename": mm.group(2), "dir": mm.group(3), "_legacy": True})
            except Exception:
                pass
        return events

    def _scan_homework_for_date(self, date_str: str, cfg: dict) -> list[dict]:
        hw_raw = str(cfg.get("homework_dir") or "").strip()
        if not hw_raw:
            return []
        hw_dir = Path(hw_raw)
        if not hw_dir.exists() or not hw_dir.is_dir():
            return []
        items: list[dict] = []
        try:
            for p in hw_dir.rglob("*"):
                if not p.is_file():
                    continue
                try:
                    st = p.stat()
                    if _dt.datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d") != date_str:
                        continue
                    rel = p.relative_to(hw_dir)
                    student = rel.parts[0] if len(rel.parts) > 1 else ""
                    items.append({
                        "student": student,
                        "filename": p.name,
                        "rel": rel.as_posix(),
                        "path": str(p.resolve()),
                        "size": int(st.st_size),
                        "time": _dt.datetime.fromtimestamp(st.st_mtime).strftime("%H:%M:%S"),
                    })
                except Exception:
                    continue
        except Exception:
            pass
        items.sort(key=lambda x: (x["time"], x["student"], x["filename"]))
        return items

    def list_available_dates(self, cfg: Optional[dict] = None, limit: int = 30) -> list[dict]:
        """List recent dates that have recordings, archived messages/files, or runtime logs."""
        c = cfg if cfg is not None else load_config(self.data_dir / "classcast_config.json")
        stats: dict[str, dict] = {}

        def _slot(d: str) -> dict:
            return stats.setdefault(d, {"date": d, "events": 0, "recordings": 0})

        if self.archive_dir.exists():
            for p in self.archive_dir.glob("*.jsonl"):
                if _DATE_RE.match(p.stem):
                    try:
                        n = sum(1 for ln in p.read_text(encoding="utf-8", errors="ignore").splitlines() if ln.strip())
                    except Exception:
                        n = 0
                    _slot(p.stem)["events"] += n

        video_exts = {".mp4", ".mkv", ".mov", ".ts"}
        for root in get_configured_record_dirs(c):
            try:
                for p in root.iterdir():
                    files = [p] if (p.is_file() and p.suffix.lower() in video_exts) else (
                        [sub for sub in p.iterdir() if sub.is_file() and sub.suffix.lower() in video_exts] if p.is_dir() else []
                    )
                    for vp in files:
                        try:
                            if vp.stat().st_size < 5 * 1024 * 1024:
                                continue
                        except Exception:
                            continue
                        d = self._infer_recording_date(vp)
                        _slot(d)["recordings"] += 1
            except Exception:
                pass

        for name in ("teacher_runtime.log",):
            lp = self.data_dir / name
            if lp.exists():
                try:
                    for line in lp.read_text(encoding="utf-8", errors="ignore").splitlines():
                        m = _LOG_LINE_RE.match(line.strip())
                        if m and not any(k in m.group(3) for k in ("学生上线", "学生离线", "学生重新上线", "学生已上线")):
                            _slot(m.group(1))["events"] += 1
                except Exception:
                    pass

        ordered = sorted(stats.values(), key=lambda x: x["date"], reverse=True)
        return ordered[: max(1, int(limit))]

    def collect_day(
        self,
        date_str: Optional[str] = None,
        cfg: Optional[dict] = None,
        include_short_recordings: bool = False,
    ) -> dict:
        """Collect deduplicated messages, sent files, URLs, polls, homework, and recordings for a date."""
        d_str = resolve_date_str(date_str)
        c = cfg if cfg is not None else load_config(self.data_dir / "classcast_config.json")

        raw_events = self.read_raw_events(d_str)
        seen_ids: set[str] = {str(e.get("id")) for e in raw_events if e.get("id")}
        seen_sigs: set[tuple] = set()

        messages: list[dict] = []
        sent_files: list[dict] = []
        urls_targets: list[dict] = []
        polls: list[dict] = []
        homework: list[dict] = []
        seen_file_paths: set[str] = set()

        def _add_sent_file(item: dict) -> None:
            p_key = str(item.get("path") or "").strip().lower()
            fn_key = str(item.get("filename") or item.get("title") or "").strip().lower()
            dedup_k = p_key if p_key else f"{item.get('time','')}|{fn_key}"
            if dedup_k and dedup_k in seen_file_paths:
                return
            if dedup_k:
                seen_file_paths.add(dedup_k)
            sent_files.append(item)

        def _ingest(e: dict) -> None:
            etype = str(e.get("type") or "")
            tstr = str(e.get("time") or "")
            if etype == "broadcast_msg":
                txt = str(e.get("text") or "").strip()
                sig = ("broadcast_msg", tstr[:5], txt[:30])
                if not txt or sig in seen_sigs:
                    return
                seen_sigs.add(sig)
                messages.append({"time": tstr, "channel": "广播通知", "sender": "老师", "scope": str(e.get("scope") or "全班"), "text": txt})
            elif etype == "class_chat":
                txt = str(e.get("text") or "").strip()
                fn = str(e.get("filename") or "").strip()
                sender = str(e.get("sender") or ("老师" if e.get("role") == "teacher" else "学生"))
                sig = ("class_chat", tstr[:5], sender, txt[:40], fn)
                if sig in seen_sigs:
                    return
                seen_sigs.add(sig)
                if txt:
                    messages.append({"time": tstr, "channel": "班级聊天", "sender": sender, "text": txt})
                if fn:
                    fp = str(e.get("src_path") or e.get("path") or "")
                    if fp and not Path(fp).exists() and e.get("cached_path") and Path(str(e["cached_path"])).exists():
                        fp = str(e["cached_path"])
                    if not fp and e.get("file_id"):
                        cand = self._resolve_chat_attachment(str(e["file_id"]))
                        if cand:
                            fp = str(cand)
                    _add_sent_file({
                        "time": tstr,
                        "source": f"班级聊天({sender})",
                        "filename": fn,
                        "path": fp,
                        "size": int(e.get("size") or 0),
                    })
            elif etype == "student_dm":
                txt = str(e.get("text") or "").strip()
                sender = str(e.get("sender") or "")
                peer = str(e.get("peer") or "")
                sig = ("student_dm", tstr[:5], sender, txt[:40])
                if not txt or sig in seen_sigs:
                    return
                seen_sigs.add(sig)
                label = f"私聊({sender}->{peer})" if (e.get("role") == "teacher" and peer) else f"学生私信({sender})"
                messages.append({"time": tstr, "channel": label, "sender": sender, "text": txt})
            elif etype == "distribute_files":
                title = str(e.get("title") or "").strip()
                scope = str(e.get("scope") or "全班")
                files_list = e.get("files") if isinstance(e.get("files"), list) else []
                sig = ("distribute_files", tstr[:5], title)
                if sig in seen_sigs:
                    return
                seen_sigs.add(sig)
                if files_list:
                    for fi in files_list:
                        if not isinstance(fi, dict):
                            continue
                        _add_sent_file({
                            "time": tstr,
                            "source": f"文件分发({scope})",
                            "title": title,
                            "filename": str(fi.get("rel") or fi.get("filename") or Path(str(fi.get("path") or "")).name),
                            "path": str(fi.get("path") or ""),
                            "size": int(fi.get("size") or 0),
                        })
                elif title:
                    _add_sent_file({
                        "time": tstr,
                        "source": f"文件分发({scope})",
                        "title": title,
                        "filename": title,
                        "path": "",
                        "size": int(e.get("total_bytes") or 0),
                        "size_text": str(e.get("size_text") or ""),
                        "total_files": int(e.get("total_files") or 0),
                    })
            elif etype == "open_target":
                val = str(e.get("value") or "").strip()
                mode = str(e.get("mode") or "url")
                sig = ("open_target", tstr[:5], mode, val)
                if not val or sig in seen_sigs:
                    return
                seen_sigs.add(sig)
                urls_targets.append({"time": tstr, "mode": mode, "scope": str(e.get("scope") or "全班"), "value": val})
            elif etype == "poll":
                q = str(e.get("question") or "").strip()
                pid = str(e.get("poll_id") or "")
                # If closing event arrives for same poll_id, update existing poll with results!
                if pid:
                    for existing in polls:
                        if existing.get("poll_id") == pid:
                            if e.get("results"):
                                existing["results"] = e["results"]
                            if e.get("total_votes") is not None:
                                existing["total_votes"] = e["total_votes"]
                            return
                sig = ("poll", tstr[:5], q)
                if not q or sig in seen_sigs:
                    return
                seen_sigs.add(sig)
                polls.append({
                    "time": tstr,
                    "poll_id": pid,
                    "question": q,
                    "options": list(e.get("options") or []),
                    "results": e.get("results") or {},
                    "total_votes": e.get("total_votes"),
                })
            elif etype == "homework_upload":
                fn = str(e.get("filename") or "")
                stu = str(e.get("student") or "")
                sig = ("hw", stu, fn)
                if sig in seen_sigs:
                    return
                seen_sigs.add(sig)
                homework.append({
                    "time": tstr,
                    "student": stu,
                    "filename": fn,
                    "path": str(e.get("path") or ""),
                    "size": int(e.get("size") or 0),
                })

        # 1) Structured permanent archive (highest fidelity)
        for ev in raw_events:
            _ingest(ev)

        # 2) Rolling 24h chat JSONs
        cc_fb, dm_fb = self._scan_chat_histories_for_date(d_str, seen_ids)
        for ev in cc_fb + dm_fb:
            _ingest(ev)

        # 3) Legacy runtime log fallback
        for ev in self._parse_runtime_log_for_date(d_str):
            _ingest(ev)

        # 4) Homework directory scan
        for hw in self._scan_homework_for_date(d_str, c):
            sig = ("hw", hw["student"], hw["filename"])
            if sig not in seen_sigs:
                seen_sigs.add(sig)
                homework.append(hw)

        # 5) Recordings scan + archive merge
        all_recs = self._scan_recordings_for_date(d_str, c)
        rec_paths_lower = {r["path"].lower() for r in all_recs}
        for ev in raw_events:
            if ev.get("type") == "recording" and ev.get("path"):
                rp = Path(str(ev["path"]))
                if rp.exists() and str(rp.resolve()).lower() not in rec_paths_lower:
                    st = rp.stat()
                    dur = float(ev.get("duration_sec") or 0.0) or read_mp4_duration_seconds(rp)
                    all_recs.append({
                        "path": str(rp.resolve()),
                        "filename": rp.name,
                        "size_bytes": int(st.st_size),
                        "duration_sec": round(dur, 1),
                        "time": str(ev.get("time") or ""),
                        "mtime": float(st.st_mtime),
                    })
                    rec_paths_lower.add(str(rp.resolve()).lower())
        all_recs.sort(key=lambda r: (r["time"], r["filename"]))

        filtered_short_count = 0
        kept_recs: list[dict] = []
        for r in all_recs:
            is_short = (r["duration_sec"] > 0 and r["duration_sec"] < 20.0) or (r["duration_sec"] == 0 and r["size_bytes"] < 5 * 1024 * 1024)
            if is_short and not include_short_recordings:
                filtered_short_count += 1
                continue
            kept_recs.append(r)

        for idx, r in enumerate(kept_recs, 1):
            r["id"] = f"R{idx}"

        messages.sort(key=lambda x: x.get("time") or "")
        sent_files.sort(key=lambda x: x.get("time") or "")
        urls_targets.sort(key=lambda x: x.get("time") or "")

        return {
            "date": d_str,
            "messages": messages,
            "sent_files": sent_files,
            "urls_targets": urls_targets,
            "polls": polls,
            "homework": homework,
            "recordings": kept_recs,
            "filtered_short_recordings": filtered_short_count,
            "notes_dir": str(get_default_notes_dir(c)),
        }
