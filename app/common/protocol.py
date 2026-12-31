import base64
import collections
import ctypes
import json
import os
import re
import socket
import struct
import sys
import threading
import time
from pathlib import Path
from typing import Callable, Optional

APP_VERSION = "v7.53"

GROUP_PALETTE = [
    "#007AFF",  # Apple Blue
    "#34C759",  # Apple Green
    "#FF9500",  # Apple Orange
    "#AF52DE",  # Apple Purple
    "#FF2D55",  # Apple Pink
    "#00B4D8",  # Cyan
    "#5856D6",  # Indigo
    "#FF5E3A",  # Coral
    "#10B981",  # Emerald
    "#EAB308",  # Amber
    "#0EA5E9",  # Sky
    "#EC4899",  # Rose
]

DEFAULT_POLL_PRESETS = [
    {
        "title": "课堂听懂情况",
        "question": "大家对刚才讲解的内容掌握程度如何？",
        "multi": False,
        "options": ["完全听懂，可以自己做", "基本听懂，还需练习", "不太懂，需要老师再讲一遍"],
    },
    {
        "title": "作业进度自查",
        "question": "大家当前作业/案例的完成进度如何？",
        "multi": False,
        "options": ["已完成，跟得上", "正在做，还需要几分钟", "刚开始", "遇到问题，需要老师演示"],
    },
    {
        "title": "快速表决",
        "question": "是否同意当前方案？",
        "multi": False,
        "options": ["同意", "反对", "弃权"],
    },
    {
        "title": "下阶段练习意愿",
        "question": "接下来希望老师重点带练哪些环节？（可多选）",
        "multi": True,
        "options": ["案例实操演示", "核心技巧拆解", "学生作品点评", "自由创作答疑"],
    },
]

DEFAULT_OPEN_TARGET_PRESETS = [
    {
        "title": "王氏教育官网",
        "mode": "url",
        "value": "https://cg.wangshijiaoyujituan.cn/",
        "shell": "auto",
        "show_window": False,
    },
    {
        "title": r"共享盘 \\jj",
        "mode": "folder",
        "value": r"\\jj",
        "shell": "auto",
        "show_window": False,
    },
    {
        "title": "教师分发文件",
        "mode": "folder",
        "value": r"Desktop\教师分发文件",
        "shell": "auto",
        "show_window": False,
    },
    {
        "title": "学生桌面",
        "mode": "folder",
        "value": "Desktop",
        "shell": "auto",
        "show_window": False,
    },
    {
        "title": "王氏教育快捷方式",
        "mode": "cmd",
        "value": (
            "$s=(New-Object -ComObject WScript.Shell).CreateShortcut("
            "([Environment]::GetFolderPath('Desktop') + '\\王氏教育.url')); "
            "$s.TargetPath='https://cg.wangshijiaoyujituan.cn/'; $s.Save()"
        ),
        "shell": "powershell",
        "show_window": False,
    },
    {
        "title": "打开 CMD 窗口",
        "mode": "cmd",
        "value": "start cmd.exe",
        "shell": "cmd",
        "show_window": True,
    },
]

_PS_CMD_RE = re.compile(
    r"(?:^|\s|;)\$[A-Za-z_]\w*\s*="
    r"|\[(?:Environment|System|IO|Net|Convert|Text)\b[^\]]*\]::"
    r"|\b(?:New-Object|Get-Item|Set-Item|New-Item|Copy-Item|Move-Item|Remove-Item|"
    r"Get-ChildItem|Get-Process|Stop-Process|Start-Process|Test-Path|Invoke-WebRequest|"
    r"Invoke-RestMethod|Invoke-Expression|Write-Host|Write-Output|Out-File|Add-Content|"
    r"Set-Content|Get-Content|ForEach-Object|Where-Object|Select-Object|Clear-RecycleBin|"
    r"Set-ExecutionPolicy|New-Shortcut)\b"
    r"|\s-(?:ComObject|ErrorAction|ExecutionPolicy|WindowStyle|NoProfile)\b",
    re.IGNORECASE,
)


def detect_command_shell(raw_cmd: str) -> str:
    """Detect whether a Windows command string is PowerShell, a bare UNC share, or standard CMD."""
    s = str(raw_cmd or "").strip()
    if not s:
        return "cmd"
    low = s.lower()
    if low.startswith(("powershell", "pwsh", "cmd ", "cmd.exe")):
        return "cmd"
    if re.match(r"^\\\\[^\\\s]+(?:\\[^\r\n]*)?$", s):
        return "explorer"
    if _PS_CMD_RE.search(s):
        return "powershell"
    return "cmd"


def prepare_student_command(
    raw_cmd: str,
    shell_mode: str = "auto",
    show_window: bool = False,
) -> tuple[str, str]:
    """Prepare a student-side Windows command line that runs reliably with Unicode, quotes & PowerShell syntax.

    Returns (executable_cmdline, resolved_shell) where resolved_shell is 'powershell' | 'cmd' | 'explorer'.
    PowerShell commands are encoded as UTF-16LE Base64 (-EncodedCommand) so they execute cleanly
    through both cmd.exe (even on older student builds!) and native PowerShell without quote or CJK corruption.
    """
    s = str(raw_cmd or "").strip()
    if not s:
        return "", "cmd"
    mode = str(shell_mode or "auto").strip().lower()
    if mode not in ("auto", "powershell", "cmd"):
        mode = "auto"

    low = s.lower()
    if low.startswith(("powershell ", "powershell.exe ", "pwsh ", "pwsh.exe ")):
        return s, "powershell"

    resolved = detect_command_shell(s) if mode == "auto" else mode

    if resolved == "explorer":
        safe_unc = s.replace('"', "")
        return f'explorer.exe "{safe_unc}"', "explorer"

    if resolved == "powershell":
        b64 = base64.b64encode(s.encode("utf-16le")).decode("ascii")
        if show_window:
            return f"powershell.exe -NoProfile -ExecutionPolicy Bypass -NoExit -EncodedCommand {b64}", "powershell"
        return f"powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -EncodedCommand {b64}", "powershell"

    # Standard CMD: join multi-line scripts safely with ' & '
    lines = [ln.strip() for ln in s.splitlines() if ln.strip()]
    cmd_joined = " & ".join(lines) if len(lines) > 1 else s
    if show_window and not cmd_joined.lower().startswith(("start ", "cmd ", "cmd.exe ")):
        return f'start "" cmd.exe /k {cmd_joined}', "cmd"
    return cmd_joined, "cmd"


def parse_version_tuple(ver: str) -> tuple[int, ...]:
    """Parse version string like 'v7.5.2' or 'v10.0' into a comparable int tuple."""
    nums = [int(x) for x in re.findall(r"\d+", str(ver or ""))]
    return tuple(nums) if nums else (0,)


def channel_to_multicast_ip(channel: int) -> str:
    ch = max(1, min(32, int(channel or 1)))
    if ch == 1:
        return "239.255.10.10"
    if ch == 10:
        return "239.255.10.110"
    return f"239.255.10.{ch}"


def known_student_channel(rec: dict | None) -> int:
    """Return the channel (1..32) a known_students entry belongs to (legacy untagged records default to Channel 1)."""
    if isinstance(rec, dict):
        raw = rec.get("channel")
        if raw is not None:
            try:
                return max(1, min(32, int(raw)))
            except Exception:
                pass
    return 1


def known_student_matches_channel(rec: dict | None, channel: int) -> bool:
    """Return True iff a known_students record belongs to `channel` (strictly isolates classrooms across restarts)."""
    target = max(1, min(32, int(channel or 1)))
    return known_student_channel(rec) == target


DEFAULT_CONFIG = {
    "channel": 1,
    "multicast_ip": "239.255.10.10",
    "video_port": 12340,
    "ctrl_port": 12341,
    "http_port": 12345,
    "remote_ctrl_port": 12346,
    "teacher_ip": "192.168.1.0",
    "ttl": 4,
    "monitor_index": 0,
    "fps": 60,
    "codec": "h264_videotoolbox" if sys.platform == "darwin" else "h264_nvenc",
    "bitrate": "16M",
    "maxrate": "18M",
    "bufsize": "1M",
    "gop_seconds": 1,
    "preset": "p2",
    "audio_mode": "loopback",  # none | loopback | mic | both
    "force_fullscreen": True,
    "sync_record": False,
    "keep_record_on_cast_stop": True,
    "record_monitor_index": -1,
    "cast_quality_idx": 2,
    "unlock_password": "admin",
    "record_dir": "",
    "record_name_mode": "prefix_datetime",
    "record_prefix": "课堂录屏",
    "record_custom_pattern": "{前缀}_{日期}_{时间}",
    "record_quality": "1080p_hd",
    "record_fps": 60,
    "record_max_mb": 700,
    "record_min_seconds": 15,
    "record_audio_mode": "both",
    "loopback_device": "",
    "mic_device": "",
    "mic_denoise_boost": True,
    "mcp_enabled": True,
    "mcp_notes_dir": "",
    "mcp_whisper_model": "small",
    "student_aliases": {},
    "known_students": {},
    "student_order": [],
    "canvas_zoom": 1.0,
    "sidebar_visible": True,
    "subbar_visible": True,
    "student_dock_enabled": True,
    "student_dock_auto_hide": True,
    "student_dock_pos": "top",
    "student_dock_x": -1,
    "student_dock_y": -1,
    "student_dock_collapsed": False,
    "poll_presets": [],
    "default_poll_preset_idx": 0,
    "open_target_presets": [],
    "open_target_last_tab": 0,
    "active_grouping": {"active": False},
    "active_group_info": {},
    "checkin_duration_sec": 60,
    "checkin_unsigned_status": "迟到",
    "checkin_auto_sync": True,
    "checkin_auto_submit": True,
    "checkin_name_map": {},
}


def get_app_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent.parent


def get_config_path() -> Path:
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support" / "ClassCastPro"
    elif os.name == "nt":
        base = Path(os.environ.get("APPDATA", str(Path.home()))) / "ClassCastPro"
    else:
        base = Path.home() / ".config" / "ClassCastPro"
    try:
        base.mkdir(parents=True, exist_ok=True)
        return base / "classcast_config.json"
    except Exception:
        return get_app_root() / "classcast_config.json"


_CONFIG_IO_LOCK = threading.Lock()


def load_config(path: Optional[Path] = None) -> dict:
    cfg = dict(DEFAULT_CONFIG)
    cfg_path = path or get_config_path()
    legacy_path = get_app_root() / "classcast_config.json"
    src = cfg_path if cfg_path.exists() else (legacy_path if legacy_path.exists() else None)
    if src is not None:
        with _CONFIG_IO_LOCK:
            try:
                with open(src, "r", encoding="utf-8") as f:
                    cfg.update(json.load(f))
            except Exception:
                pass
    return cfg


def save_config(cfg: dict, path: Optional[Path] = None) -> None:
    cfg_path = path or get_config_path()
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(cfg, ensure_ascii=False, indent=2)
    with _CONFIG_IO_LOCK:
        tmp_path = cfg_path.with_suffix(cfg_path.suffix + f".{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            with open(tmp_path, "w", encoding="utf-8") as f:
                f.write(payload)
            for attempt in range(4):
                try:
                    os.replace(tmp_path, cfg_path)
                    return
                except PermissionError:
                    if attempt == 3:
                        raise
                    time.sleep(0.03 * (attempt + 1))
        except Exception:
            try:
                with open(cfg_path, "w", encoding="utf-8") as f:
                    f.write(payload)
            finally:
                try:
                    if tmp_path.exists():
                        tmp_path.unlink()
                except Exception:
                    pass


def detect_lan_ip(preferred_prefix: str = "192.168.") -> str:
    try:
        hostname = socket.gethostname()
        _, _, ips = socket.gethostbyname_ex(hostname)
        for ip in ips:
            if ip.startswith(preferred_prefix):
                return ip
        for ip in ips:
            if not ip.startswith("127.") and not ip.startswith("169.254."):
                return ip
    except Exception:
        pass
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("192.168.1.1", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def normalize_mac(mac: str) -> str:
    """Normalize a MAC address string to AA:BB:CC:DD:EE:FF, or return '' if invalid."""
    if not mac:
        return ""
    hex_only = re.sub(r"[^0-9A-Fa-f]", "", str(mac))
    if len(hex_only) != 12 or hex_only == "000000000000" or hex_only.upper() == "FFFFFFFFFFFF":
        return ""
    return ":".join(hex_only[i : i + 2].upper() for i in range(0, 12, 2))


def resolve_mac_via_arp(ip: str) -> str:
    """Resolve an IPv4 address on the LAN (or local NIC) to its MAC address on Windows or macOS."""
    if not ip or ip.startswith("127."):
        return ""
    if os.name == "nt":
        try:
            dest_ip = struct.unpack("<I", socket.inet_aton(ip))[0]
            mac_buf = (ctypes.c_ubyte * 6)()
            mac_len = ctypes.c_ulong(6)
            iphlpapi = ctypes.windll.iphlpapi
            res = iphlpapi.SendARP(ctypes.c_ulong(dest_ip), ctypes.c_ulong(0), ctypes.byref(mac_buf), ctypes.byref(mac_len))
            if res == 0 and mac_len.value == 6:
                return ":".join(f"{b:02X}" for b in mac_buf)
        except Exception:
            pass
        return ""
    # macOS / POSIX: arp -n <ip> (and ifconfig for local IP)
    try:
        import subprocess
        out = subprocess.check_output(["arp", "-n", ip], timeout=2.0).decode("utf-8", "ignore")
        m = re.search(r"([0-9a-fA-F]{1,2}(?::[0-9a-fA-F]{1,2}){5})", out)
        if m:
            parts = [p.zfill(2).upper() for p in m.group(1).split(":")]
            return normalize_mac(":".join(parts))
        out_if = subprocess.check_output(["ifconfig"], timeout=2.0).decode("utf-8", "ignore")
        cur_mac = ""
        for line in out_if.splitlines():
            if not line.startswith(("\t", " ")):
                cur_mac = ""
            m_eth = re.search(r"ether\s+([0-9a-fA-F:]{11,17})", line)
            if m_eth:
                cur_mac = m_eth.group(1)
            if f"inet {ip} " in line and cur_mac:
                parts = [p.zfill(2).upper() for p in cur_mac.split(":")]
                return normalize_mac(":".join(parts))
    except Exception:
        pass
    return ""


def send_wol_magic_packet(mac: str, local_ip: str = "", extra_broadcasts: Optional[list[str]] = None) -> bool:
    """Send Wake-on-LAN (WOL) Magic Packets to wake up a powered-off / sleeping LAN PC."""
    norm = normalize_mac(mac)
    if not norm:
        return False
    mac_bytes = bytes.fromhex(norm.replace(":", ""))
    payload = b"\xff" * 6 + mac_bytes * 16

    targets: list[str] = ["255.255.255.255"]
    if local_ip and local_ip.count(".") == 3 and not local_ip.startswith("127."):
        parts = local_ip.split(".")
        # Support both /24 and /22 campus subnets (e.g. 192.168.0.0/22 -> 192.168.3.255)
        targets.append(f"{parts[0]}.{parts[1]}.{parts[2]}.255")
        try:
            third = int(parts[2])
            bcast_22 = (third | 3)
            targets.append(f"{parts[0]}.{parts[1]}.{bcast_22}.255")
        except Exception:
            pass
    if extra_broadcasts:
        for b in extra_broadcasts:
            if b:
                targets.append(b)
    # Deduplicate preserving order
    seen = set()
    uniq_targets = []
    for t in targets:
        if t not in seen:
            seen.add(t)
            uniq_targets.append(t)

    sent_any = False
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        if local_ip and not local_ip.startswith("127."):
            try:
                sock.bind((local_ip, 0))
            except Exception:
                pass
        for _ in range(3):
            for dst in uniq_targets:
                for port in (9, 7):
                    try:
                        sock.sendto(payload, (dst, port))
                        sent_any = True
                    except Exception:
                        pass
            time.sleep(0.03)
    finally:
        sock.close()
    return sent_any


class MulticastControlSender:
    """Sends lightweight JSON control commands from Teacher to Student PCs."""

    def __init__(
        self,
        group: str,
        port: int,
        local_ip: str = "",
        ttl: int = 4,
        on_send: Optional[Callable[[dict], None]] = None,
        channel: int = 1,
    ):
        self.channel = max(1, min(32, int(channel or 1)))
        self.group = group or channel_to_multicast_ip(self.channel)
        self.port = port
        self.local_ip = local_ip or detect_lan_ip()
        self.ttl = ttl
        self.on_send = on_send
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        self._sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, struct.pack("b", ttl))
        if self.local_ip:
            try:
                self._sock.setsockopt(
                    socket.IPPROTO_IP,
                    socket.IP_MULTICAST_IF,
                    socket.inet_aton(self.local_ip),
                )
            except OSError:
                pass

    def set_channel(self, channel: int) -> None:
        self.channel = max(1, min(32, int(channel or 1)))
        self.group = channel_to_multicast_ip(self.channel)

    def send(self, cmd: str, targets: Optional[list[str]] = None, repeat: int = 2, **payload) -> None:
        msg = {
            **payload,
            "cmd": cmd,
            "targets": targets or ["ALL"],
            "ts": time.time(),
            "teacher_ip": self.local_ip,
            "channel": self.channel,
        }
        raw = json.dumps(msg, ensure_ascii=False).encode("utf-8")
        if self.on_send and cmd != "TEACHER_HELLO":
            try:
                self.on_send(msg)
            except Exception:
                pass
        for i in range(max(1, repeat)):
            try:
                self._sock.sendto(raw, (self.group, self.port))
            except OSError:
                pass
            if i + 1 < repeat:
                time.sleep(0.03)

    def close(self) -> None:
        try:
            self._sock.close()
        except Exception:
            pass


class MulticastControlListener:
    """Listens on Student PC for JSON control commands from Teacher."""

    def __init__(self, group: str, port: int, local_ip: str, callback: Callable[[dict], None], channel: int = 1):
        self.channel = max(1, min(32, int(channel or 1)))
        self.group = group or channel_to_multicast_ip(self.channel)
        self.port = port
        self.local_ip = local_ip or detect_lan_ip()
        self.callback = callback
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._sock: Optional[socket.socket] = None

    def switch_channel(self, new_channel: int) -> None:
        ch = max(1, min(32, int(new_channel or 1)))
        new_group = channel_to_multicast_ip(ch)
        self.channel = ch
        if new_group == self.group:
            return
        self.stop()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        self.group = new_group
        self.start()

    def update_local_ip(self, new_ip: str) -> None:
        """Rebind multicast group membership when Ethernet/Wi-Fi DHCP IP arrives after boot."""
        clean = str(new_ip or "").strip()
        if not clean or clean == self.local_ip:
            return
        self.stop()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        self.local_ip = clean
        self.start()

    def start(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._sock:
            try:
                self._sock.close()
            except Exception:
                pass

    def _run(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("", self.port))
        use_any = (not self.local_ip) or self.local_ip.startswith(("127.", "169.254."))
        iface = struct.pack("=I", socket.INADDR_ANY) if use_any else socket.inet_aton(self.local_ip)
        mreq = socket.inet_aton(self.group) + iface
        try:
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
        except OSError:
            try:
                mreq_any = socket.inet_aton(self.group) + struct.pack("=I", socket.INADDR_ANY)
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq_any)
            except OSError:
                pass
        sock.settimeout(1.0)
        self._sock = sock

        seen_order: collections.deque[float] = collections.deque(maxlen=200)
        seen_ts: set[float] = set()
        while not self._stop.is_set():
            try:
                data, _ = sock.recvfrom(65535)
                msg = json.loads(data.decode("utf-8"))
                ts = msg.get("ts")
                if ts in seen_ts:
                    continue
                if len(seen_order) == seen_order.maxlen:
                    seen_ts.discard(seen_order[0])
                seen_order.append(ts)
                seen_ts.add(ts)

                msg_ch = msg.get("channel")
                if msg_ch is not None and int(msg_ch) != self.channel:
                    continue
                targets = msg.get("targets", ["ALL"])
                exclude_ips = msg.get("exclude_ips") or []
                if self.local_ip and self.local_ip in exclude_ips:
                    if msg.get("cmd") != "START_CAST":
                        continue
                if "ALL" in targets or self.local_ip in targets or os.environ.get("COMPUTERNAME") in targets:
                    self.callback(msg)
            except socket.timeout:
                continue
            except Exception:
                if self._stop.is_set():
                    break
                time.sleep(0.2)
