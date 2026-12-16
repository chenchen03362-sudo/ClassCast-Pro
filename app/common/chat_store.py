"""Thread-safe 24-hour rolling chat history store shared by ClassCast Pro Teacher and Student."""
from __future__ import annotations

import json
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Optional

from common.protocol import get_config_path

CHAT_TTL_SECONDS = 24 * 3600  # 24 hours
MAX_MESSAGES_PER_PEER = 400


class ChatHistoryStore:
    """Persists per-peer chat messages on disk and automatically expires entries older than 24 hours."""

    def __init__(self, filename: str = "chat_history.json", path: Optional[Path] = None, ttl_seconds: float = CHAT_TTL_SECONDS):
        self.path: Path = path if path is not None else (get_config_path().parent / filename)
        self.ttl_seconds: float = float(ttl_seconds)
        self._lock = threading.Lock()
        self._data: dict[str, list[dict]] = {}
        self._load()

    def _load(self) -> None:
        with self._lock:
            if not self.path.exists():
                self._data = {}
                return
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    cleaned: dict[str, list[dict]] = {}
                    for k, v in raw.items():
                        if isinstance(v, list):
                            cleaned[str(k)] = [
                                m for m in v
                                if isinstance(m, dict) and "ts" in m and ("text" in m or "attachment" in m)
                            ]
                    self._data = cleaned
                else:
                    self._data = {}
            except Exception:
                self._data = {}
            self._prune_unlocked(time.time())

    def _save_unlocked(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(json.dumps(self._data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)
        except Exception:
            pass

    def _prune_unlocked(self, now: float) -> bool:
        cutoff = now - self.ttl_seconds
        changed = False
        for peer in list(self._data.keys()):
            msgs = self._data[peer]
            kept = [m for m in msgs if float(m.get("ts", 0.0)) >= cutoff]
            if len(kept) > MAX_MESSAGES_PER_PEER:
                kept = kept[-MAX_MESSAGES_PER_PEER:]
            if len(kept) != len(msgs):
                changed = True
            if kept:
                self._data[peer] = kept
            else:
                self._data.pop(peer, None)
                changed = True
        if changed:
            self._save_unlocked()
        return changed

    def prune(self, now: Optional[float] = None) -> bool:
        t = time.time() if now is None else float(now)
        with self._lock:
            return self._prune_unlocked(t)

    def append(
        self,
        peer_key: str,
        sender: str,
        text: str,
        ts: Optional[float] = None,
        sender_name: str = "",
        msg_id: str = "",
        attachment: Optional[dict] = None,
    ) -> dict:
        t = time.time() if ts is None else float(ts)
        mid = str(msg_id or uuid.uuid4().hex[:10])
        entry = {
            "id": mid,
            "msg_id": mid,
            "sender": str(sender),
            "sender_name": str(sender_name or ""),
            "text": str(text or ""),
            "ts": t,
        }
        if isinstance(attachment, dict) and attachment.get("file_id"):
            entry["attachment"] = dict(attachment)
        with self._lock:
            self._prune_unlocked(max(t, time.time()))
            bucket = self._data.setdefault(str(peer_key), [])
            # Avoid accidental duplicate inserts for repeated UDP+HTTP messages with identical msg_id
            if msg_id and any((m.get("id") == msg_id or m.get("msg_id") == msg_id) for m in bucket[-30:]):
                return entry
            bucket.append(entry)
            if len(bucket) > MAX_MESSAGES_PER_PEER:
                del bucket[: len(bucket) - MAX_MESSAGES_PER_PEER]
            self._save_unlocked()
        return entry

    def get_messages(self, peer_key: str, now: Optional[float] = None) -> list[dict]:
        t = time.time() if now is None else float(now)
        with self._lock:
            self._prune_unlocked(t)
            msgs = list(self._data.get(str(peer_key), []))
        msgs.sort(key=lambda m: float(m.get("ts", 0.0)))
        return msgs

    def migrate_peer(self, old_key: str, new_key: str) -> None:
        """Merge chat history if a student's stable key upgrades (e.g. IP -> MAC)."""
        if not old_key or not new_key or old_key == new_key:
            return
        with self._lock:
            old_msgs = self._data.pop(str(old_key), None)
            if not old_msgs:
                return
            dst = self._data.setdefault(str(new_key), [])
            existing_ids = {m.get("id") for m in dst}
            for m in old_msgs:
                if m.get("id") not in existing_ids:
                    dst.append(m)
            dst.sort(key=lambda m: float(m.get("ts", 0.0)))
            self._prune_unlocked(time.time())
            self._save_unlocked()

    def all_peers(self, now: Optional[float] = None) -> list[str]:
        t = time.time() if now is None else float(now)
        with self._lock:
            self._prune_unlocked(t)
            return list(self._data.keys())
