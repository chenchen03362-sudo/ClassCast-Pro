"""ClassCast Pro 课堂限时签到与智麻考勤联动状态机 (v7.43)

职责：
1. 管理课堂限时签到会话（默认 60 秒 / 1 分钟，支持 15~600 秒自定义）
2. 将学生机签到记录（教师备注 / 学生自备注 / 已保存映射 / 学生主动选名）精准匹配至智麻考勤名单
3. 与浏览器插件「智麻一键签到 v2.0」通过本机 HTTP 桥接同步实时名单、回填状态与自动确认提交
4. 严格保留系统锁定的「请假」与已提交只读行；未签到学生默认标记「迟到」（教师端可随时改选）
"""
from __future__ import annotations

import re
import threading
import time
import uuid
from typing import Callable, Optional

from common.protocol import APP_VERSION

ZHIMA_ATTENDANCE_URL = "http://cg.wangshijiaoyujituan.cn/"
VALID_ATTENDANCE_STATUSES = ("已到", "请假", "迟到", "早退", "旷课")
UNSIGNED_STATUS_OPTIONS = ("迟到", "旷课", "早退", "")
DEFAULT_CHECKIN_DURATION_SEC = 60
DEFAULT_UNSIGNED_STATUS = "迟到"
ZHIMA_CONNECT_TIMEOUT_SEC = 7.5
CHECKIN_GRACE_SEC = 2.5

_NORM_RE = re.compile(r"[\s\-_.,·•()（）\[\]【】<>《》:：/\\|]+")


def normalize_person_name(raw: str) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    return _NORM_RE.sub("", s).lower()


def match_student_to_roster(candidates: list[str], roster_names: list[str]) -> str:
    """将候选姓名列表按优先级匹配至智麻考勤名单中的精确姓名。"""
    if not roster_names:
        return ""
    norm_to_exact: dict[str, str] = {}
    roster_pairs: list[tuple[str, str]] = []
    for rname in roster_names:
        exact = str(rname or "").strip()
        nr = normalize_person_name(exact)
        if not exact or not nr:
            continue
        norm_to_exact.setdefault(nr, exact)
        roster_pairs.append((nr, exact))

    # 第 1 轮：按优先级精确匹配
    for cand in candidates:
        nc = normalize_person_name(cand)
        if not nc:
            continue
        if nc in norm_to_exact:
            return norm_to_exact[nc]

    # 第 2 轮：唯一子串匹配（如教师备注为 "01-薛子豪" 或 "薛子豪(组长)"）
    for cand in candidates:
        nc = normalize_person_name(cand)
        if len(nc) < 2:
            continue
        hits = [exact for nr, exact in roster_pairs if len(nr) >= 2 and (nr in nc or nc in nr)]
        uniq = list(dict.fromkeys(hits))
        if len(uniq) == 1:
            return uniq[0]
    return ""


def make_student_oid(mac: str = "", ip: str = "", name: str = "") -> str:
    m = str(mac or "").strip().upper()
    if m:
        return f"MAC:{m}"
    ip_s = str(ip or "").strip()
    if ip_s:
        return f"IP:{ip_s}"
    return f"NAME:{str(name or '').strip()}"


class CheckInManager:
    """线程安全的课堂签到与智麻浏览器插件联动引擎。"""

    def __init__(
        self,
        name_map: Optional[dict[str, str]] = None,
        on_persist_name_map: Optional[Callable[[dict[str, str]], None]] = None,
    ):
        self._lock = threading.RLock()
        self.name_map: dict[str, str] = {
            str(k): str(v).strip()
            for k, v in (name_map or {}).items()
            if str(k).strip() and str(v).strip()
        }
        self._on_persist_name_map = on_persist_name_map

        # 智麻插件实时桥接状态
        self.zhima_last_seen: float = 0.0
        self.zhima_url: str = ""
        self.zhima_class_name: str = ""
        self.zhima_period: str = ""
        self.zhima_on_page: bool = False
        self.zhima_page_submitted: bool = False
        self.zhima_roster: list[dict] = []
        self.zhima_ext_version: str = ""
        self.zhima_last_result: dict = {}

        # 签到会话状态
        self.session_id: str = ""
        self.title: str = "课堂签到"
        self.active: bool = False
        self.finished: bool = False
        self.duration_sec: int = DEFAULT_CHECKIN_DURATION_SEC
        self.started_at: float = 0.0
        self.deadline_at: float = 0.0
        self.unsigned_status: str = DEFAULT_UNSIGNED_STATUS
        self.auto_sync: bool = True
        self.auto_submit: bool = True
        self.signed_by_oid: dict[str, dict] = {}
        self.signed_roster_names: dict[str, dict] = {}
        self.manual_overrides: dict[str, str] = {}
        self.last_sync_note: str = ""

        # 待发给浏览器插件的幂等指令
        self._cmd_seq: int = 0
        self._pending_cmd: Optional[dict] = None
        self._handled_cmd_ids: set[str] = set()

    def _persist_map_unlocked(self) -> None:
        if callable(self._on_persist_name_map):
            try:
                self._on_persist_name_map(dict(self.name_map))
            except Exception:
                pass

    def is_zhima_connected(self, now: Optional[float] = None) -> bool:
        t = time.time() if now is None else float(now)
        with self._lock:
            return bool(self.zhima_on_page and (t - self.zhima_last_seen) <= ZHIMA_CONNECT_TIMEOUT_SEC)

    def get_roster_names(self) -> list[str]:
        with self._lock:
            return [str(r.get("name") or "").strip() for r in self.zhima_roster if str(r.get("name") or "").strip()]

    def start_session(
        self,
        duration_sec: int = DEFAULT_CHECKIN_DURATION_SEC,
        unsigned_status: str = DEFAULT_UNSIGNED_STATUS,
        auto_sync: bool = True,
        auto_submit: bool = True,
        title: str = "",
        now: Optional[float] = None,
    ) -> dict:
        t = time.time() if now is None else float(now)
        dur = max(10, min(600, int(duration_sec or DEFAULT_CHECKIN_DURATION_SEC)))
        unst = str(unsigned_status or "").strip()
        if unst not in UNSIGNED_STATUS_OPTIONS:
            unst = DEFAULT_UNSIGNED_STATUS
        with self._lock:
            self.session_id = uuid.uuid4().hex[:10]
            if title and str(title).strip():
                self.title = str(title).strip()[:48]
            elif self.zhima_period:
                self.title = f"课堂签到 · {self.zhima_period}"
            else:
                self.title = "课堂签到"
            self.active = True
            self.finished = False
            self.duration_sec = dur
            self.started_at = t
            self.deadline_at = t + dur
            self.unsigned_status = unst
            self.auto_sync = bool(auto_sync)
            self.auto_submit = bool(auto_submit)
            self.signed_by_oid.clear()
            self.signed_roster_names.clear()
            self.manual_overrides.clear()
            self.zhima_last_result = {}
            self.last_sync_note = ""
            self._pending_cmd = None
            return self.get_state_snapshot(now=t)

    def update_options(
        self,
        unsigned_status: Optional[str] = None,
        auto_sync: Optional[bool] = None,
        auto_submit: Optional[bool] = None,
    ) -> None:
        with self._lock:
            if unsigned_status is not None:
                u = str(unsigned_status).strip()
                if u in UNSIGNED_STATUS_OPTIONS:
                    self.unsigned_status = u
            if auto_sync is not None:
                self.auto_sync = bool(auto_sync)
            if auto_submit is not None:
                self.auto_submit = bool(auto_submit)

    def remaining_sec(self, now: Optional[float] = None) -> int:
        t = time.time() if now is None else float(now)
        with self._lock:
            if not self.active:
                return 0
            return max(0, int(round(self.deadline_at - t)))

    def _rematch_signed_records_unlocked(self) -> None:
        roster_names = [str(r.get("name") or "").strip() for r in self.zhima_roster if str(r.get("name") or "").strip()]
        if not roster_names:
            return
        self.signed_roster_names.clear()
        for oid, rec in self.signed_by_oid.items():
            cands = [
                rec.get("chosen_name", ""),
                self.name_map.get(oid, ""),
                rec.get("teacher_remark", ""),
                rec.get("student_note", ""),
                rec.get("pc_name", ""),
            ]
            matched = match_student_to_roster(cands, roster_names)
            rec["matched_name"] = matched
            if matched:
                self.signed_roster_names[matched] = rec

    def _enqueue_cmd_unlocked(self, statuses: dict[str, str], auto_submit: bool, reason: str = "") -> dict:
        self._cmd_seq += 1
        cmd = {
            "command_id": f"cc_{self._cmd_seq}_{uuid.uuid4().hex[:6]}",
            "session_id": self.session_id,
            "action": "apply",
            "auto_submit": bool(auto_submit),
            "preserve_leave": True,
            "statuses": dict(statuses),
            "reason": reason,
            "created_at": time.time(),
        }
        self._pending_cmd = cmd
        return dict(cmd)

    def record_student_checkin(
        self,
        req: dict,
        known_student_info: Optional[dict] = None,
        now: Optional[float] = None,
    ) -> dict:
        t = time.time() if now is None else float(now)
        with self._lock:
            if not self.session_id:
                return {"ok": False, "error": "当前未发起签到"}
            req_sid = str(req.get("session_id") or "").strip()
            if req_sid and req_sid != self.session_id:
                return {"ok": False, "error": "本次签到已过期"}
            if (not self.active) and (t > self.deadline_at + CHECKIN_GRACE_SEC):
                return {"ok": False, "error": "签到时间已结束"}

            info = known_student_info or {}
            ip = str(req.get("ip") or req.get("client_ip") or info.get("ip") or "").strip()
            mac = str(req.get("mac") or info.get("mac") or "").strip().upper()
            pc_name = str(req.get("name") or info.get("name") or ip or "学生机").strip()
            teacher_remark = str(info.get("teacher_remark") or "").strip()
            student_note = str(req.get("student_note") or info.get("student_note") or "").strip()
            chosen_name = str(req.get("chosen_name") or "").strip()[:32]
            oid = make_student_oid(mac=mac, ip=ip, name=pc_name)

            roster_names = [str(r.get("name") or "").strip() for r in self.zhima_roster if str(r.get("name") or "").strip()]
            cands = [chosen_name, self.name_map.get(oid, ""), teacher_remark, student_note, pc_name]
            matched_name = match_student_to_roster(cands, roster_names)

            if chosen_name:
                target_bind = matched_name or chosen_name
                if self.name_map.get(oid) != target_bind:
                    self.name_map[oid] = target_bind
                    self._persist_map_unlocked()
            elif matched_name and self.name_map.get(oid) != matched_name:
                self.name_map[oid] = matched_name
                self._persist_map_unlocked()

            display_name = matched_name or chosen_name or teacher_remark or student_note or pc_name
            already = oid in self.signed_by_oid
            if already:
                rec = self.signed_by_oid[oid]
                if chosen_name:
                    rec["chosen_name"] = chosen_name
                if matched_name:
                    rec["matched_name"] = matched_name
                    rec["display_name"] = display_name
                    self.signed_roster_names[matched_name] = rec
            else:
                elapsed = max(0.0, t - self.started_at)
                rec = {
                    "oid": oid,
                    "ip": ip,
                    "mac": mac,
                    "pc_name": pc_name,
                    "teacher_remark": teacher_remark,
                    "student_note": student_note,
                    "chosen_name": chosen_name,
                    "display_name": display_name,
                    "matched_name": matched_name,
                    "signed_at": t,
                    "elapsed_sec": round(elapsed, 1),
                }
                self.signed_by_oid[oid] = rec
                if matched_name:
                    self.signed_roster_names[matched_name] = rec

            # 实时增量回填（仅勾选已签到者为“已到”，绝不提前提交）
            if self.active and self.auto_sync and matched_name and self.is_zhima_connected(now=t):
                live_statuses, _ = self.compute_zhima_status_map(include_unsigned=False)
                if live_statuses:
                    self._enqueue_cmd_unlocked(live_statuses, auto_submit=False, reason="live_checkin")

            return {
                "ok": True,
                "already_signed": already,
                "session_id": self.session_id,
                "oid": oid,
                "matched_name": matched_name,
                "display_name": rec["display_name"],
                "elapsed_sec": rec["elapsed_sec"],
                "total_signed": len(self.signed_by_oid),
            }

    def set_manual_override(self, roster_name: str, status: str) -> None:
        rn = str(roster_name or "").strip()
        st = str(status or "").strip()
        if not rn:
            return
        with self._lock:
            if st == "__AUTO__":
                self.manual_overrides.pop(rn, None)
            elif st in ("", *VALID_ATTENDANCE_STATUSES):
                self.manual_overrides[rn] = st

    def compute_zhima_status_map(self, include_unsigned: bool = True) -> tuple[dict[str, str], dict]:
        with self._lock:
            statuses: dict[str, str] = {}
            stats = {
                "total": len(self.zhima_roster),
                "arrived": 0,
                "late": 0,
                "absent": 0,
                "early_leave": 0,
                "leave": 0,
                "locked": 0,
                "blank": 0,
            }
            for row in self.zhima_roster:
                name = str(row.get("name") or "").strip()
                if not name:
                    continue
                if row.get("leave"):
                    stats["leave"] += 1
                    continue
                if row.get("locked"):
                    stats["locked"] += 1
                    continue

                if name in self.manual_overrides:
                    desired = self.manual_overrides[name]
                elif name in self.signed_roster_names:
                    desired = "已到"
                elif include_unsigned and self.unsigned_status in VALID_ATTENDANCE_STATUSES:
                    desired = self.unsigned_status
                else:
                    desired = ""

                if desired:
                    statuses[name] = desired
                    if desired == "已到":
                        stats["arrived"] += 1
                    elif desired == "迟到":
                        stats["late"] += 1
                    elif desired == "旷课":
                        stats["absent"] += 1
                    elif desired == "早退":
                        stats["early_leave"] += 1
                else:
                    stats["blank"] += 1
            return statuses, stats

    def queue_zhima_sync(
        self,
        auto_submit: bool = False,
        include_unsigned: bool = True,
        force_submit: bool = False,
        reason: str = "manual_sync",
    ) -> dict:
        with self._lock:
            statuses, stats = self.compute_zhima_status_map(include_unsigned=include_unsigned)
            actual_submit = bool(auto_submit)
            note = ""
            if actual_submit and (not force_submit) and stats["blank"] > 0:
                actual_submit = False
                note = f"尚有 {stats['blank']} 名未签学生设为留空，已先填充已到状态，请核对后手动提交。"
            if not statuses and not actual_submit:
                self.last_sync_note = note or "暂无可同步到智麻的考勤记录。"
                return {"ok": False, "command": None, "stats": stats, "note": self.last_sync_note}
            cmd = self._enqueue_cmd_unlocked(statuses, auto_submit=actual_submit, reason=reason)
            self.last_sync_note = note or (
                "已发送同步与自动提交指令至智麻插件，等待网页执行完成..."
                if actual_submit
                else "已发送考勤填充指令至智麻插件（未自动提交），请在网页核对。"
            )
            return {"ok": True, "command": cmd, "stats": stats, "note": self.last_sync_note}

    def finish_session(
        self,
        trigger_sync: bool = True,
        force_submit: Optional[bool] = None,
        now: Optional[float] = None,
    ) -> dict:
        t = time.time() if now is None else float(now)
        with self._lock:
            self.active = False
            self.finished = True
            cmd = None
            sync_info = None
            if trigger_sync and (self.auto_sync or force_submit is not None):
                want_submit = self.auto_submit if force_submit is None else bool(force_submit)
                if self.zhima_roster:
                    sync_info = self.queue_zhima_sync(
                        auto_submit=want_submit,
                        include_unsigned=True,
                        force_submit=(force_submit is True),
                        reason="session_finished",
                    )
                    cmd = sync_info.get("command")
                else:
                    self.last_sync_note = "签到已结束（未检测到已打开的智麻考勤页面，已保留本地签到记录）。"
            return {
                "snapshot": self.get_state_snapshot(now=t),
                "command": cmd,
                "sync": sync_info,
            }

    def handle_extension_bridge(self, req: dict, now: Optional[float] = None) -> dict:
        t = time.time() if now is None else float(now)
        with self._lock:
            self.zhima_last_seen = t
            self.zhima_ext_version = str(req.get("ext_version") or "2.0.0")[:24]
            self.zhima_url = str(req.get("url") or "")[:300]
            self.zhima_on_page = bool(req.get("on_attendance_page", True))
            self.zhima_class_name = str(req.get("class_name") or "").strip()[:120]
            self.zhima_period = str(req.get("period") or "").strip()[:32]
            self.zhima_page_submitted = bool(req.get("page_submitted", False))

            raw_roster = req.get("roster")
            if isinstance(raw_roster, list):
                cleaned: list[dict] = []
                for item in raw_roster:
                    if not isinstance(item, dict):
                        continue
                    nm = str(item.get("name") or "").strip()
                    if not nm:
                        continue
                    cleaned.append(
                        {
                            "name": nm,
                            "status": str(item.get("status") or "").strip(),
                            "locked": bool(item.get("locked", False)),
                            "leave": bool(item.get("leave", False)),
                        }
                    )
                self.zhima_roster = cleaned
                self._rematch_signed_records_unlocked()

            last_handled = str(req.get("last_handled_command_id") or "").strip()
            if last_handled:
                self._handled_cmd_ids.add(last_handled)
                if self._pending_cmd and self._pending_cmd.get("command_id") == last_handled:
                    self._pending_cmd = None

            cmd_out = None
            if self._pending_cmd and self._pending_cmd.get("command_id") not in self._handled_cmd_ids:
                cmd_out = dict(self._pending_cmd)

            return {
                "ok": True,
                "teacher_version": APP_VERSION,
                "session": self.get_state_snapshot(now=t),
                "command": cmd_out,
            }

    def handle_extension_result(self, req: dict, now: Optional[float] = None) -> dict:
        t = time.time() if now is None else float(now)
        with self._lock:
            cid = str(req.get("command_id") or "").strip()
            if cid:
                self._handled_cmd_ids.add(cid)
                if self._pending_cmd and self._pending_cmd.get("command_id") == cid:
                    self._pending_cmd = None
            res = {
                "command_id": cid,
                "ok": bool(req.get("ok", False)),
                "submitted": bool(req.get("submitted", False)),
                "filled": int(req.get("filled", 0) or 0),
                "arrived": int(req.get("arrived", 0) or 0),
                "late": int(req.get("late", 0) or 0),
                "absent": int(req.get("absent", 0) or 0),
                "early_leave": int(req.get("early_leave", 0) or 0),
                "leave_preserved": int(req.get("leave_preserved", 0) or 0),
                "locked_skipped": int(req.get("locked_skipped", 0) or 0),
                "failed": int(req.get("failed", 0) or 0),
                "message": str(req.get("message") or "").strip(),
                "ts": t,
            }
            self.zhima_last_result = res
            if res["message"]:
                self.last_sync_note = res["message"]
            return {"ok": True, "result": res}

    def get_student_poll_state(self, now: Optional[float] = None) -> dict:
        t = time.time() if now is None else float(now)
        with self._lock:
            rem = max(0, int(round(self.deadline_at - t))) if self.active else 0
            return {
                "ok": True,
                "active": bool(self.active and rem > 0),
                "session_id": self.session_id,
                "title": self.title,
                "duration_sec": self.duration_sec,
                "remaining_sec": rem,
                "deadline_at": self.deadline_at,
                "roster_names": self.get_roster_names(),
                "signed_oids": sorted(self.signed_by_oid.keys()),
            }

    def get_state_snapshot(self, now: Optional[float] = None) -> dict:
        t = time.time() if now is None else float(now)
        with self._lock:
            rem = max(0, int(round(self.deadline_at - t))) if self.active else 0
            _, stats = self.compute_zhima_status_map(include_unsigned=(not self.active))
            return {
                "session_id": self.session_id,
                "title": self.title,
                "active": bool(self.active),
                "finished": bool(self.finished),
                "duration_sec": self.duration_sec,
                "remaining_sec": rem,
                "started_at": self.started_at,
                "deadline_at": self.deadline_at,
                "unsigned_status": self.unsigned_status,
                "auto_sync": self.auto_sync,
                "auto_submit": self.auto_submit,
                "signed_count": len(self.signed_by_oid),
                "roster_total": len(self.zhima_roster),
                "roster_names": self.get_roster_names(),
                "zhima_connected": self.is_zhima_connected(now=t),
                "zhima_class_name": self.zhima_class_name,
                "zhima_period": self.zhima_period,
                "zhima_page_submitted": self.zhima_page_submitted,
                "zhima_last_result": dict(self.zhima_last_result),
                "last_sync_note": self.last_sync_note,
                "stats": stats,
            }

    def build_table_rows(self, online_students: Optional[list[dict]] = None) -> list[dict]:
        """构建教师端签到列表行（若已连接智麻则按智麻名单完整对齐，否则展示当前在线学生）。"""
        students = list(online_students or [])
        with self._lock:
            rows: list[dict] = []
            if self.zhima_roster:
                roster_names = [str(r.get("name") or "").strip() for r in self.zhima_roster if str(r.get("name") or "").strip()]
                # 预匹配在线学生机 -> 智麻姓名，便于显示每名同学对应哪台电脑
                pc_by_roster: dict[str, dict] = {}
                for s in students:
                    oid = make_student_oid(s.get("mac", ""), s.get("ip", ""), s.get("name", ""))
                    cands = [
                        self.name_map.get(oid, ""),
                        s.get("teacher_remark", ""),
                        s.get("student_note", ""),
                        s.get("name", ""),
                    ]
                    m = match_student_to_roster(cands, roster_names)
                    if m and m not in pc_by_roster:
                        pc_by_roster[m] = s

                matched_oids: set[str] = set()
                for item in self.zhima_roster:
                    rname = str(item.get("name") or "").strip()
                    if not rname:
                        continue
                    signed_rec = self.signed_roster_names.get(rname)
                    if signed_rec:
                        matched_oids.add(signed_rec["oid"])
                    pc = pc_by_roster.get(rname)
                    pc_label = ""
                    if signed_rec:
                        pc_label = f"{signed_rec.get('pc_name', '')} ({signed_rec.get('ip', '')})"
                    elif pc:
                        pc_label = f"{pc.get('name', '')} ({pc.get('ip', '')})"
                    else:
                        pc_label = "未在线/未匹配"

                    if item.get("leave"):
                        target_status = "请假"
                    elif item.get("locked"):
                        target_status = item.get("status") or "已锁定"
                    elif rname in self.manual_overrides:
                        target_status = self.manual_overrides[rname]
                    elif signed_rec is not None:
                        target_status = "已到"
                    else:
                        target_status = self.unsigned_status if not self.active else ""

                    rows.append(
                        {
                            "roster_name": rname,
                            "pc_label": pc_label,
                            "signed": signed_rec is not None,
                            "elapsed_sec": signed_rec.get("elapsed_sec") if signed_rec else None,
                            "leave": bool(item.get("leave", False)),
                            "locked": bool(item.get("locked", False)),
                            "zhima_current": str(item.get("status") or ""),
                            "target_status": target_status,
                            "overridden": rname in self.manual_overrides,
                            "unmatched_extra": False,
                        }
                    )

                # 已签到但尚未匹配进智麻名单的学生机也附在表尾，方便老师一眼发现
                for oid, rec in self.signed_by_oid.items():
                    if oid in matched_oids:
                        continue
                    rows.append(
                        {
                            "roster_name": f"{rec.get('display_name', oid)}（未在智麻名单）",
                            "pc_label": f"{rec.get('pc_name', '')} ({rec.get('ip', '')})",
                            "signed": True,
                            "elapsed_sec": rec.get("elapsed_sec"),
                            "leave": False,
                            "locked": True,
                            "zhima_current": "",
                            "target_status": "已到",
                            "overridden": False,
                            "unmatched_extra": True,
                        }
                    )
                return rows

            # 无智麻名单时：独立课堂签到模式，展示所有在线/已签学生
            seen_oids: set[str] = set()
            for s in students:
                oid = make_student_oid(s.get("mac", ""), s.get("ip", ""), s.get("name", ""))
                seen_oids.add(oid)
                signed_rec = self.signed_by_oid.get(oid)
                disp = (
                    (signed_rec or {}).get("display_name")
                    or self.name_map.get(oid)
                    or s.get("teacher_remark")
                    or s.get("student_note")
                    or s.get("name")
                    or s.get("ip")
                    or oid
                )
                rows.append(
                    {
                        "roster_name": disp,
                        "pc_label": f"{s.get('name', '')} ({s.get('ip', '')})",
                        "signed": signed_rec is not None,
                        "elapsed_sec": signed_rec.get("elapsed_sec") if signed_rec else None,
                        "leave": False,
                        "locked": False,
                        "zhima_current": "",
                        "target_status": "已到" if signed_rec else (self.unsigned_status if not self.active else ""),
                        "overridden": False,
                        "unmatched_extra": False,
                    }
                )
            for oid, rec in self.signed_by_oid.items():
                if oid in seen_oids:
                    continue
                rows.append(
                    {
                        "roster_name": rec.get("display_name", oid),
                        "pc_label": f"{rec.get('pc_name', '')} ({rec.get('ip', '')})",
                        "signed": True,
                        "elapsed_sec": rec.get("elapsed_sec"),
                        "leave": False,
                        "locked": False,
                        "zhima_current": "",
                        "target_status": "已到",
                        "overridden": False,
                        "unmatched_extra": False,
                    }
                )
            return rows
