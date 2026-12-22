"""Cross-platform OS helpers enabling ClassCast Pro to run natively on Windows & macOS."""

import ctypes
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Optional

IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"

SUBPROCESS_FLAGS = subprocess.CREATE_NO_WINDOW if IS_WIN else 0


def open_path_in_os(path: str | Path) -> None:
    """Open a local folder, file, or URL using the OS default handler."""
    target = str(path)
    if IS_WIN:
        os.startfile(target)  # type: ignore[attr-defined]
    elif IS_MAC:
        subprocess.Popen(["open", target])
    else:
        subprocess.Popen(["xdg-open", target])


def find_ffmpeg_bin(app_root: Optional[Path] = None) -> Optional[Path]:
    """Locate ffmpeg binary across Windows & macOS (bundled app, Homebrew arm64/x64, or PATH)."""
    roots = [app_root] if app_root is not None else []
    cands: list[Path] = []
    if IS_WIN:
        for r in roots:
            cands += [
                r / "bin" / "ffmpeg.exe",
                r.parent / "bin" / "ffmpeg.exe",
            ]
    else:
        for r in roots:
            cands += [
                r / "bin" / "ffmpeg",
                r.parent / "Resources" / "bin" / "ffmpeg",
                r.parent / "bin" / "ffmpeg",
            ]
        cands += [
            Path("/opt/homebrew/bin/ffmpeg"),
            Path("/usr/local/bin/ffmpeg"),
        ]
    for c in cands:
        if c.exists():
            return c
    w = shutil.which("ffmpeg")
    return Path(w) if w else None


def find_mpv_bin(app_root: Optional[Path] = None) -> Optional[Path]:
    """Locate mpv binary across Windows & macOS (bundled app, Homebrew arm64/x64, or PATH)."""
    roots = [app_root] if app_root is not None else []
    cands: list[Path] = []
    if IS_WIN:
        for r in roots:
            cands += [
                r / "mpv" / "mpv.exe",
                r / "student" / "mpv" / "mpv.exe",
                r.parent / "student" / "mpv" / "mpv.exe",
                r.parent / "mpv" / "mpv.exe",
            ]
    else:
        for r in roots:
            cands += [
                r / "mpv" / "mpv",
                r / "student" / "mpv" / "mpv",
                r / "bin" / "mpv",
                r.parent / "Resources" / "mpv" / "mpv",
                r.parent / "Resources" / "bin" / "mpv",
            ]
        cands += [
            Path("/opt/homebrew/bin/mpv"),
            Path("/usr/local/bin/mpv"),
            Path("/Applications/mpv.app/Contents/MacOS/mpv"),
        ]
    for c in cands:
        if c.exists():
            return c
    w = shutil.which("mpv")
    return Path(w) if w else None


def get_os_config_dir() -> Path:
    if IS_WIN:
        base = Path(os.environ.get("APPDATA", str(Path.home()))) / "ClassCastPro"
    elif IS_MAC:
        base = Path.home() / "Library" / "Application Support" / "ClassCastPro"
    else:
        base = Path.home() / ".config" / "ClassCastPro"
    base.mkdir(parents=True, exist_ok=True)
    return base


def detect_is_wifi_os(ip: str) -> bool:
    """Detect whether the active interface holding `ip` is Wi-Fi (802.11)."""
    if not ip or ip.startswith(("127.", "169.254.")):
        return False
    if IS_WIN:
        try:
            ps = (
                f"$a = Get-NetIPAddress -IPAddress '{ip}' -AddressFamily IPv4 -ErrorAction SilentlyContinue | Select-Object -First 1; "
                "if ($a) { $n = Get-NetAdapter -InterfaceIndex $a.InterfaceIndex -ErrorAction SilentlyContinue; "
                "if ($n) { Write-Output ($n.PhysicalMediaType + '|' + $n.InterfaceDescription + '|' + $n.MediaType) } }"
            )
            out = subprocess.check_output(
                ["powershell", "-NoProfile", "-Command", ps],
                creationflags=SUBPROCESS_FLAGS,
                timeout=3.0,
            ).decode("utf-8", "ignore").lower()
            return any(k in out for k in ("802.11", "wireless", "wi-fi", "wifi", "wlan"))
        except Exception:
            return False
    if IS_MAC:
        try:
            ports = subprocess.check_output(
                ["networksetup", "-listallhardwareports"], timeout=3.0
            ).decode("utf-8", "ignore")
            cur_port = ""
            for line in ports.splitlines():
                line = line.strip()
                if line.startswith("Hardware Port:"):
                    cur_port = line.split(":", 1)[1].strip().lower()
                elif line.startswith("Device:"):
                    dev = line.split(":", 1)[1].strip()
                    if any(k in cur_port for k in ("wi-fi", "airport", "wireless")):
                        try:
                            dev_ip = subprocess.check_output(
                                ["ipconfig", "getifaddr", dev], timeout=1.5
                            ).decode("utf-8", "ignore").strip()
                            if dev_ip == ip:
                                return True
                        except Exception:
                            pass
        except Exception:
            pass
    return False


def detect_is_laptop_os() -> bool:
    """Detect whether the current machine is a laptop (has an internal system battery).
    Desktop PCs have BatteryFlag & 128 (No system battery) on Windows and no InternalBattery on macOS.
    """
    if IS_WIN:
        try:
            import ctypes

            class _SYSTEM_POWER_STATUS(ctypes.Structure):
                _fields_ = [
                    ("ACLineStatus", ctypes.c_byte),
                    ("BatteryFlag", ctypes.c_byte),
                    ("BatteryLifePercent", ctypes.c_byte),
                    ("SystemStatusFlag", ctypes.c_byte),
                    ("BatteryLifeTime", ctypes.c_ulong),
                    ("BatteryFullLifeTime", ctypes.c_ulong),
                ]

            st = _SYSTEM_POWER_STATUS()
            if ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(st)):
                flag = int(st.BatteryFlag) & 0xFF
                # 128 (0x80) = No system battery; 255 (0xFF) = Unknown status
                if flag == 255 or (flag & 128):
                    return False
                return True
        except Exception:
            return False
    if IS_MAC:
        try:
            out = subprocess.check_output(
                ["pmset", "-g", "batt"], timeout=2.0
            ).decode("utf-8", "ignore")
            return "InternalBattery" in out
        except Exception:
            return False
    return False


def is_wired_desktop_os(ip: str) -> bool:
    """True ONLY when this machine is NOT a laptop AND its active LAN IP is wired Ethernet (not Wi-Fi)."""
    if detect_is_laptop_os():
        return False
    if detect_is_wifi_os(ip):
        return False
    return True


def acquire_single_instance(name: str):
    """Acquire an OS single-instance lock. Returns handle/file if acquired, None if already running."""
    if IS_WIN:
        import ctypes
        k32 = ctypes.windll.kernel32
        mutex = k32.CreateMutexW(None, False, f"Local\\{name}")
        if k32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
            return None
        return mutex
    try:
        import fcntl
        lock_path = Path(tempfile.gettempdir()) / f"{name}.lock"
        fp = open(lock_path, "w")
        fcntl.flock(fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        fp.write(str(os.getpid()))
        fp.flush()
        return fp
    except OSError:
        return None
    except Exception:
        return True


def list_avfoundation_screens(ffmpeg_bin: str) -> list[tuple[int, str]]:
    """Enumerate macOS AVFoundation Capture screen device indices via ffmpeg."""
    screens: list[tuple[int, str]] = []
    if not IS_MAC:
        return screens
    try:
        r = subprocess.run(
            [ffmpeg_bin, "-hide_banner", "-f", "avfoundation", "-list_devices", "true", "-i", ""],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=4.0,
        )
        in_video = False
        for line in (r.stderr or "").splitlines():
            if "AVFoundation video devices:" in line:
                in_video = True
                continue
            if "AVFoundation audio devices:" in line:
                break
            if in_video:
                m = re.search(r"\[(\d+)\]\s+(.+)", line)
                if m:
                    idx = int(m.group(1))
                    name = m.group(2).strip()
                    if "Capture screen" in name or "screen" in name.lower():
                        screens.append((idx, name))
    except Exception:
        pass
    return screens


def list_mac_audio_devices() -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """Enumerate macOS CoreAudio loopback (BlackHole/Soundflower/Loopback) and microphone inputs."""
    loopbacks: list[tuple[str, str]] = [("", "自动检测系统内录（需安装 BlackHole 2ch）")]
    mics: list[tuple[str, str]] = [("", "自动跟随系统默认麦克风")]
    try:
        import sounddevice as sd
        for dev in sd.query_devices():
            if int(dev.get("max_input_channels", 0)) <= 0:
                continue
            name = str(dev.get("name", "")).strip()
            low = name.lower()
            if any(k in low for k in ("blackhole", "soundflower", "loopback", "vb-cable", "virtual")):
                loopbacks.append((name, f"{name} (系统内录)"))
            else:
                mics.append((name, name))
    except Exception:
        pass
    return loopbacks, mics


# Windows VK -> macOS Quartz virtual keycode mapping for cross-platform remote control
_WIN_VK_TO_MAC_KEYCODE: dict[int, int] = {
    0x41: 0x00, 0x53: 0x01, 0x44: 0x02, 0x46: 0x03, 0x48: 0x04, 0x47: 0x05, 0x5A: 0x06,
    0x58: 0x07, 0x43: 0x08, 0x56: 0x09, 0x42: 0x0B, 0x51: 0x0C, 0x57: 0x0D, 0x45: 0x0E,
    0x52: 0x0F, 0x59: 0x10, 0x54: 0x11, 0x31: 0x12, 0x32: 0x13, 0x33: 0x14, 0x34: 0x15,
    0x36: 0x16, 0x35: 0x17, 0xBB: 0x18, 0x39: 0x19, 0x37: 0x1A, 0xBD: 0x1B, 0x38: 0x1C,
    0x30: 0x1D, 0xDD: 0x1E, 0x4F: 0x1F, 0x55: 0x20, 0xDB: 0x21, 0x49: 0x22, 0x50: 0x23,
    0x0D: 0x24, 0x4C: 0x25, 0x4A: 0x26, 0xDE: 0x27, 0x4B: 0x28, 0xBA: 0x29, 0xDC: 0x2A,
    0xBC: 0x2B, 0xBF: 0x2C, 0x4E: 0x2D, 0x4D: 0x2E, 0xBE: 0x2F, 0x09: 0x30, 0x20: 0x31,
    0xC0: 0x32, 0x08: 0x33, 0x1B: 0x35,
    0x5B: 0x37, 0x5C: 0x36,  # LWin/RWin -> Command
    0x10: 0x38, 0xA0: 0x38, 0xA1: 0x3C,  # Shift
    0x14: 0x39,  # CapsLock
    0x12: 0x3A, 0xA4: 0x3A, 0xA5: 0x3D,  # Alt -> Option
    0x11: 0x3B, 0xA2: 0x3B, 0xA3: 0x3E,  # Ctrl -> Control
    0x70: 0x7A, 0x71: 0x78, 0x72: 0x63, 0x73: 0x76, 0x74: 0x60, 0x75: 0x61,
    0x76: 0x62, 0x77: 0x64, 0x78: 0x65, 0x79: 0x6D, 0x7A: 0x67, 0x7B: 0x6F,
    0x2E: 0x75, 0x24: 0x73, 0x23: 0x77, 0x21: 0x74, 0x22: 0x79,
    0x25: 0x7B, 0x27: 0x7C, 0x28: 0x7D, 0x26: 0x7E,
}

_MAC_ACTIVE_MODS: set[int] = set()


def _mac_mod_flags() -> int:
    try:
        import Quartz
        flags = 0
        if any(k in _MAC_ACTIVE_MODS for k in (0x10, 0xA0, 0xA1)):
            flags |= Quartz.kCGEventFlagMaskShift
        if any(k in _MAC_ACTIVE_MODS for k in (0x11, 0xA2, 0xA3)):
            flags |= Quartz.kCGEventFlagMaskControl
        if any(k in _MAC_ACTIVE_MODS for k in (0x12, 0xA4, 0xA5)):
            flags |= Quartz.kCGEventFlagMaskAlternate
        if any(k in _MAC_ACTIVE_MODS for k in (0x5B, 0x5C)):
            flags |= Quartz.kCGEventFlagMaskCommand
        return flags
    except Exception:
        return 0


def get_mac_screen_size() -> tuple[int, int]:
    try:
        import Quartz
        d = Quartz.CGMainDisplayID()
        return max(320, int(Quartz.CGDisplayPixelsWide(d))), max(240, int(Quartz.CGDisplayPixelsHigh(d)))
    except Exception:
        return 1920, 1080


def exec_input_event_mac(evt: dict) -> None:
    """Inject normalized remote mouse/keyboard events natively on macOS via Quartz CoreGraphics."""
    try:
        import Quartz
    except Exception:
        return
    sw, sh = get_mac_screen_size()
    t = evt.get("type")
    if t in ("move", "down", "up"):
        x = max(0.0, min(float(sw - 1), float(evt.get("x", 0)) * (sw - 1)))
        y = max(0.0, min(float(sh - 1), float(evt.get("y", 0)) * (sh - 1)))
        pt = (x, y)
        btn = evt.get("btn", "left")
        if t == "move":
            ev = Quartz.CGEventCreateMouseEvent(None, Quartz.kCGEventMouseMoved, pt, Quartz.kCGMouseButtonLeft)
        elif t == "down":
            if btn == "right":
                ev = Quartz.CGEventCreateMouseEvent(None, Quartz.kCGEventRightMouseDown, pt, Quartz.kCGMouseButtonRight)
            elif btn == "middle":
                ev = Quartz.CGEventCreateMouseEvent(None, Quartz.kCGEventOtherMouseDown, pt, Quartz.kCGMouseButtonCenter)
            else:
                ev = Quartz.CGEventCreateMouseEvent(None, Quartz.kCGEventLeftMouseDown, pt, Quartz.kCGMouseButtonLeft)
        else:
            if btn == "right":
                ev = Quartz.CGEventCreateMouseEvent(None, Quartz.kCGEventRightMouseUp, pt, Quartz.kCGMouseButtonRight)
            elif btn == "middle":
                ev = Quartz.CGEventCreateMouseEvent(None, Quartz.kCGEventOtherMouseUp, pt, Quartz.kCGMouseButtonCenter)
            else:
                ev = Quartz.CGEventCreateMouseEvent(None, Quartz.kCGEventLeftMouseUp, pt, Quartz.kCGMouseButtonLeft)
        if ev is not None:
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)
    elif t == "wheel":
        delta = int(evt.get("delta", 0))
        lines = int(round(delta / 40.0)) or (1 if delta > 0 else -1)
        ev = Quartz.CGEventCreateScrollWheelEvent(None, Quartz.kCGScrollEventUnitLine, 1, lines)
        if ev is not None:
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)
    elif t in ("key_down", "key_up", "key"):
        vk = int(evt.get("vk", 0))
        mac_kc = _WIN_VK_TO_MAC_KEYCODE.get(vk)
        if mac_kc is None:
            return
        if t == "key_down":
            if vk in (0x10, 0x11, 0x12, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5, 0x5B, 0x5C):
                _MAC_ACTIVE_MODS.add(vk)
            ev = Quartz.CGEventCreateKeyboardEvent(None, mac_kc, True)
            if ev is not None:
                Quartz.CGEventSetFlags(ev, _mac_mod_flags())
                Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)
        elif t == "key_up":
            _MAC_ACTIVE_MODS.discard(vk)
            ev = Quartz.CGEventCreateKeyboardEvent(None, mac_kc, False)
            if ev is not None:
                Quartz.CGEventSetFlags(ev, _mac_mod_flags())
                Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)
        else:
            for down in (True, False):
                ev = Quartz.CGEventCreateKeyboardEvent(None, mac_kc, down)
                if ev is not None:
                    Quartz.CGEventSetFlags(ev, _mac_mod_flags())
                    Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)
    elif t == "release_all_mods":
        for mv in list(_MAC_ACTIVE_MODS):
            mac_kc = _WIN_VK_TO_MAC_KEYCODE.get(mv)
            if mac_kc is not None:
                ev = Quartz.CGEventCreateKeyboardEvent(None, mac_kc, False)
                if ev is not None:
                    Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)
        _MAC_ACTIVE_MODS.clear()


class WinWaveOutPlayer:
    """Zero-PortAudio Windows PCM player via winmm.waveOutOpen(WAVE_MAPPER).

    Benefits on Windows 10/11:
    - Never touches PortAudio (Pa_Initialize/Pa_Terminate), so it cannot interfere with
      concurrent pyaudiowpatch WASAPI loopback/mic capture streams in the same process.
    - Routes through WAVE_MAPPER (0xFFFFFFFF), which Windows Audio Engine (AudioSrv)
      automatically follows across Bluetooth/headphone/speaker switches and hardware-resamples
      (e.g. 48kHz stereo PCM -> 44.1kHz Bluetooth SRS-XB22) without invalid-sample-rate errors.
    """

    WAVE_MAPPER = 0xFFFFFFFF
    WAVE_FORMAT_PCM = 1
    WHDR_DONE = 0x00000001
    CALLBACK_NULL = 0

    def __init__(self, sample_rate: int = 48000, channels: int = 2, slot_ms: int = 20, num_slots: int = 12, prebuf_slots: int = 3):
        self.sample_rate = max(8000, int(sample_rate))
        self.channels = 2 if int(channels) >= 2 else 1
        self.frame_bytes = self.channels * 2
        self.slot_ms = max(10, int(slot_ms))
        self.num_slots = max(6, int(num_slots))
        self._prebuf_slots = max(1, min(self.num_slots - 2, int(prebuf_slots)))
        self._slot_bytes = max(
            self.frame_bytes * 64,
            ((self.sample_rate * self.slot_ms) // 1000) * self.frame_bytes,
        )
        self._max_pending = self._slot_bytes * max(5, self.num_slots - 2)
        self._trim_pending = self._slot_bytes * max(2, self._prebuf_slots)
        self._pending = bytearray()
        self._winmm = None
        self._hwo = None
        self._bufs: list = []
        self._hdrs: list = []
        self._submitted: list[bool] = []
        self._next_slot = 0
        self._priming = True
        self._timer_set = False
        self._stall_since = 0.0
        self._hdr_size = 0

    @property
    def is_open(self) -> bool:
        return self._hwo is not None

    def open(self) -> bool:
        if not IS_WIN:
            return False
        self.close()
        try:
            import ctypes.wintypes as wt

            class _WAVEFORMATEX(ctypes.Structure):
                _fields_ = [
                    ("wFormatTag", wt.WORD),
                    ("nChannels", wt.WORD),
                    ("nSamplesPerSec", wt.DWORD),
                    ("nAvgBytesPerSec", wt.DWORD),
                    ("nBlockAlign", wt.WORD),
                    ("wBitsPerSample", wt.WORD),
                    ("cbSize", wt.WORD),
                ]

            class _WAVEHDR(ctypes.Structure):
                _fields_ = [
                    ("lpData", ctypes.c_char_p),
                    ("dwBufferLength", wt.DWORD),
                    ("dwBytesRecorded", wt.DWORD),
                    ("dwUser", ctypes.c_size_t),
                    ("dwFlags", wt.DWORD),
                    ("dwLoops", wt.DWORD),
                    ("lpNext", ctypes.c_void_p),
                    ("reserved", ctypes.c_size_t),
                ]

            winmm = ctypes.windll.winmm
            winmm.waveOutOpen.argtypes = [
                ctypes.POINTER(ctypes.c_void_p),
                wt.UINT,
                ctypes.POINTER(_WAVEFORMATEX),
                ctypes.c_size_t,
                ctypes.c_size_t,
                wt.DWORD,
            ]
            winmm.waveOutOpen.restype = wt.UINT
            winmm.waveOutPrepareHeader.argtypes = [ctypes.c_void_p, ctypes.POINTER(_WAVEHDR), wt.UINT]
            winmm.waveOutPrepareHeader.restype = wt.UINT
            winmm.waveOutUnprepareHeader.argtypes = [ctypes.c_void_p, ctypes.POINTER(_WAVEHDR), wt.UINT]
            winmm.waveOutUnprepareHeader.restype = wt.UINT
            winmm.waveOutWrite.argtypes = [ctypes.c_void_p, ctypes.POINTER(_WAVEHDR), wt.UINT]
            winmm.waveOutWrite.restype = wt.UINT
            winmm.waveOutReset.argtypes = [ctypes.c_void_p]
            winmm.waveOutReset.restype = wt.UINT
            winmm.waveOutClose.argtypes = [ctypes.c_void_p]
            winmm.waveOutClose.restype = wt.UINT

            wfx = _WAVEFORMATEX(
                self.WAVE_FORMAT_PCM,
                self.channels,
                self.sample_rate,
                self.sample_rate * self.frame_bytes,
                self.frame_bytes,
                16,
                0,
            )
            hwo = ctypes.c_void_p()
            rc = winmm.waveOutOpen(
                ctypes.byref(hwo),
                self.WAVE_MAPPER,
                ctypes.byref(wfx),
                0,
                0,
                self.CALLBACK_NULL,
            )
            if rc != 0 or not hwo.value:
                return False

            hdr_size = ctypes.sizeof(_WAVEHDR)
            bufs = []
            hdrs = []
            for _ in range(self.num_slots):
                b = ctypes.create_string_buffer(self._slot_bytes)
                h = _WAVEHDR()
                h.lpData = ctypes.cast(b, ctypes.c_char_p)
                h.dwBufferLength = self._slot_bytes
                if winmm.waveOutPrepareHeader(hwo, ctypes.byref(h), hdr_size) != 0:
                    for ph in hdrs:
                        try:
                            winmm.waveOutUnprepareHeader(hwo, ctypes.byref(ph), hdr_size)
                        except Exception:
                            pass
                    try:
                        winmm.waveOutClose(hwo)
                    except Exception:
                        pass
                    return False
                bufs.append(b)
                hdrs.append(h)

            self._winmm = winmm
            self._hwo = hwo
            self._bufs = bufs
            self._hdrs = hdrs
            self._submitted = [False] * self.num_slots
            self._next_slot = 0
            self._priming = True
            self._hdr_size = hdr_size
            self._pending.clear()
            self._stall_since = 0.0
            try:
                winmm.timeBeginPeriod(1)
                self._timer_set = True
            except Exception:
                self._timer_set = False
            return True
        except Exception:
            self.close()
            return False

    def _in_flight_count(self) -> int:
        cnt = 0
        for sub, hdr in zip(self._submitted, self._hdrs):
            if sub and not bool(hdr.dwFlags & self.WHDR_DONE):
                cnt += 1
        return cnt

    def _find_free_slot(self) -> int:
        # Strict FIFO ring order so hardware playback buffers never recycle out-of-order
        for off in range(self.num_slots):
            i = (self._next_slot + off) % self.num_slots
            if (not self._submitted[i]) or bool(self._hdrs[i].dwFlags & self.WHDR_DONE):
                return i
        return -1

    def write(self, pcm: bytes, stop_ev=None) -> bool:
        if not self._hwo or self._winmm is None:
            return False
        if not pcm:
            return True
        self._pending.extend(pcm)
        if len(self._pending) > self._max_pending:
            excess = len(self._pending) - self._trim_pending
            drop = (excess // self.frame_bytes) * self.frame_bytes
            if drop > 0:
                del self._pending[:drop]
                # Apply a 2ms linear fade-in at the splice edge so latency catch-up never clicks/pops
                fade_frames = min(96, len(self._pending) // self.frame_bytes)
                if fade_frames > 2:
                    try:
                        import numpy as _np
                        n_bytes = fade_frames * self.frame_bytes
                        seg = _np.frombuffer(self._pending[:n_bytes], dtype=_np.int16).reshape(fade_frames, self.channels).astype(_np.float32)
                        ramp = _np.linspace(0.0, 1.0, fade_frames, dtype=_np.float32)[:, None]
                        self._pending[:n_bytes] = (seg * ramp).astype(_np.int16).tobytes()
                    except Exception:
                        pass

        # Jitter pre-buffer: on startup or after a hardware underrun (0 slots in flight), accumulate
        # prebuf_slots (e.g. 60ms LAN / 80ms Wi-Fi) BEFORE submitting so TCP/video jitter never causes buzz/crackle!
        if not self._priming and self._in_flight_count() == 0 and any(self._submitted):
            self._priming = True
        if self._priming:
            if len(self._pending) < self._slot_bytes * self._prebuf_slots:
                return True
            self._priming = False

        while len(self._pending) >= self._slot_bytes:
            if stop_ev is not None and stop_ev.is_set():
                return True
            idx = self._find_free_slot()
            if idx < 0:
                # Wait briefly for a queued hardware buffer to finish draining
                for _ in range(3):
                    if stop_ev is not None and stop_ev.is_set():
                        return True
                    time.sleep(0.005)
                    idx = self._find_free_slot()
                    if idx >= 0:
                        break
            if idx < 0:
                now = time.perf_counter()
                if self._stall_since <= 0.0:
                    self._stall_since = now
                elif now - self._stall_since > 0.75:
                    # Audio output device stalled/disconnected -> signal caller to reopen WAVE_MAPPER
                    return False
                break

            self._stall_since = 0.0
            chunk = bytes(self._pending[: self._slot_bytes])
            del self._pending[: self._slot_bytes]
            ctypes.memmove(self._bufs[idx], chunk, self._slot_bytes)
            hdr = self._hdrs[idx]
            hdr.dwBufferLength = self._slot_bytes
            hdr.dwFlags &= ~self.WHDR_DONE
            rc = self._winmm.waveOutWrite(self._hwo, ctypes.byref(hdr), self._hdr_size)
            if rc != 0:
                return False
            self._submitted[idx] = True
            self._next_slot = (idx + 1) % self.num_slots
        return True

    def close(self) -> None:
        winmm = self._winmm
        hwo = self._hwo
        self._hwo = None
        if hwo is not None and winmm is not None:
            try:
                winmm.waveOutReset(hwo)
            except Exception:
                pass
            deadline = time.perf_counter() + 0.06
            while time.perf_counter() < deadline:
                if all((not sub) or bool(h.dwFlags & self.WHDR_DONE) for sub, h in zip(self._submitted, self._hdrs)):
                    break
                time.sleep(0.004)
            for h in self._hdrs:
                try:
                    winmm.waveOutUnprepareHeader(hwo, ctypes.byref(h), self._hdr_size)
                except Exception:
                    pass
            try:
                winmm.waveOutClose(hwo)
            except Exception:
                pass
        if self._timer_set and winmm is not None:
            try:
                winmm.timeEndPeriod(1)
            except Exception:
                pass
        self._timer_set = False
        self._bufs = []
        self._hdrs = []
        self._submitted = []
        self._pending.clear()
        self._stall_since = 0.0
