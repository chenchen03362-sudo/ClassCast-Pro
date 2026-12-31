import atexit
import ctypes
import http.client
import json
import os
import queue
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

import numpy as np

# Never route local LAN/Wi-Fi connections through system HTTP proxies (e.g. Clash Verge)
urllib.request.install_opener(urllib.request.build_opener(urllib.request.ProxyHandler({})))

from PySide6.QtCore import QEvent, QRect, Qt, QTimer, Signal, QObject
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from common.clipboard_sync import (
    CLIP_LEASE_TTL_SEC,
    download_clip_files,
    format_clip_size,
    normalize_clip_payload,
    read_qt_clipboard_payload,
    write_qt_clipboard_payload,
)
from common.platform_utils import IS_WIN, WinWaveOutPlayer, find_mpv_bin
from common.protocol import get_app_root

WH_KEYBOARD_LL = 13
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105
LLKHF_EXTENDED = 0x0001
LLKHF_INJECTED = 0x0010
GA_ROOT = 2

_MOD_VKS = frozenset({0x10, 0x11, 0x12, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5, 0x5B, 0x5C})
_CTRL_VKS = frozenset({0x11, 0xA2, 0xA3})
_SHIFT_VKS = frozenset({0x10, 0xA0, 0xA1})
_ALT_VKS = frozenset({0x12, 0xA4, 0xA5})
_WIN_VKS = frozenset({0x5B, 0x5C})
_EXT_VKS = frozenset({0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x5B, 0x5C, 0x5D, 0xA3, 0xA5, 0x6F, 0x90})

user32 = None
kernel32 = None
if IS_WIN:
    import ctypes.wintypes as wt

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32

    class KBDLLHOOKSTRUCT(ctypes.Structure):
        _fields_ = [
            ("vkCode", wt.DWORD),
            ("scanCode", wt.DWORD),
            ("flags", wt.DWORD),
            ("time", wt.DWORD),
            ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
        ]

    HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_longlong, ctypes.c_int, wt.WPARAM, wt.LPARAM)

    user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wt.HINSTANCE, wt.DWORD]
    user32.SetWindowsHookExW.restype = wt.HHOOK
    user32.CallNextHookEx.argtypes = [wt.HHOOK, ctypes.c_int, wt.WPARAM, wt.LPARAM]
    user32.CallNextHookEx.restype = ctypes.c_longlong
    user32.UnhookWindowsHookEx.argtypes = [wt.HHOOK]
    user32.UnhookWindowsHookEx.restype = wt.BOOL
    user32.GetForegroundWindow.restype = wt.HWND
    user32.IsChild.argtypes = [wt.HWND, wt.HWND]
    user32.IsChild.restype = wt.BOOL
    user32.GetAncestor.argtypes = [wt.HWND, wt.UINT]
    user32.GetAncestor.restype = wt.HWND
    user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    user32.GetAsyncKeyState.restype = ctypes.c_short
    user32.MapVirtualKeyW.argtypes = [wt.UINT, wt.UINT]
    user32.MapVirtualKeyW.restype = wt.UINT
    kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wt.HMODULE


class _GlobalRemoteKbHook:
    """Process-lifetime immortal WH_KEYBOARD_LL dispatcher shared by all RemoteControlDialog windows.

    Allocates ONE module-level HOOKPROC trampoline for the entire process lifetime so closing,
    rejecting (Esc), re-installing, or GC-collecting RemoteControlDialog instances can NEVER leave
    Windows calling a freed libffi closure (eliminates 0xc0000005 / 0xc000041d crashes completely).
    """

    _handle = None
    _proc = None
    _dialogs: list = []

    @classmethod
    def _ensure_proc(cls):
        if cls._proc is None and IS_WIN and user32 is not None:
            def _dispatch(nCode, wParam, lParam):
                if nCode == 0 and cls._dialogs:
                    for dlg in tuple(reversed(cls._dialogs)):
                        try:
                            res = dlg._handle_ll_key(wParam, lParam)
                            if res is not None:
                                return res
                        except Exception:
                            pass
                try:
                    return user32.CallNextHookEx(None, nCode, wParam, lParam)
                except Exception:
                    return 0

            cls._proc = HOOKPROC(_dispatch)
        return cls._proc

    @classmethod
    def _install_os_hook(cls) -> None:
        if not IS_WIN or user32 is None:
            return
        proc = cls._ensure_proc()
        if proc is None:
            return
        try:
            hmod = kernel32.GetModuleHandleW(None) if kernel32 is not None else None
            cls._handle = user32.SetWindowsHookExW(WH_KEYBOARD_LL, proc, hmod, 0)
        except Exception:
            cls._handle = None

    @classmethod
    def register(cls, dlg) -> None:
        if not IS_WIN or user32 is None:
            return
        if dlg not in cls._dialogs:
            cls._dialogs.append(dlg)
        if not cls._handle:
            cls._install_os_hook()

    @classmethod
    def unregister(cls, dlg) -> None:
        try:
            cls._dialogs = [d for d in cls._dialogs if d is not dlg]
        except Exception:
            pass
        if not cls._dialogs and cls._handle and user32 is not None:
            h = cls._handle
            cls._handle = None
            try:
                user32.UnhookWindowsHookEx(h)
            except Exception:
                pass

    @classmethod
    def reinstall(cls, dlg) -> None:
        if not IS_WIN or user32 is None:
            return
        if dlg not in cls._dialogs:
            cls._dialogs.append(dlg)
        if cls._handle:
            h = cls._handle
            cls._handle = None
            try:
                user32.UnhookWindowsHookEx(h)
            except Exception:
                pass
        cls._install_os_hook()

    @classmethod
    def shutdown(cls) -> None:
        cls._dialogs.clear()
        if cls._handle and user32 is not None:
            h = cls._handle
            cls._handle = None
            try:
                user32.UnhookWindowsHookEx(h)
            except Exception:
                pass


if IS_WIN:
    atexit.register(_GlobalRemoteKbHook.shutdown)


def _qt_key_to_vk(key: int) -> int:
    """Translate Qt.Key values to Windows VK codes for cross-platform macOS -> Student keyboard control."""
    if 0x30 <= key <= 0x39 or 0x41 <= key <= 0x5A:
        return key
    mapping = {
        Qt.Key_Return: 0x0D, Qt.Key_Enter: 0x0D, Qt.Key_Escape: 0x1B, Qt.Key_Tab: 0x09,
        Qt.Key_Backspace: 0x08, Qt.Key_Space: 0x20, Qt.Key_Delete: 0x2E,
        Qt.Key_Left: 0x25, Qt.Key_Up: 0x26, Qt.Key_Right: 0x27, Qt.Key_Down: 0x28,
        Qt.Key_Home: 0x24, Qt.Key_End: 0x23, Qt.Key_PageUp: 0x21, Qt.Key_PageDown: 0x22,
        Qt.Key_Shift: 0x10, Qt.Key_Control: 0x11, Qt.Key_Alt: 0x12, Qt.Key_Meta: 0x5B,
        Qt.Key_CapsLock: 0x14, Qt.Key_Comma: 0xBC, Qt.Key_Period: 0xBE, Qt.Key_Slash: 0xBF,
        Qt.Key_Semicolon: 0xBA, Qt.Key_Apostrophe: 0xDE, Qt.Key_BracketLeft: 0xDB,
        Qt.Key_BracketRight: 0xDD, Qt.Key_Backslash: 0xDC, Qt.Key_Minus: 0xBD, Qt.Key_Equal: 0xBB,
        Qt.Key_QuoteLeft: 0xC0,
        Qt.Key_F1: 0x70, Qt.Key_F2: 0x71, Qt.Key_F3: 0x72, Qt.Key_F4: 0x73,
        Qt.Key_F5: 0x74, Qt.Key_F6: 0x75, Qt.Key_F7: 0x76, Qt.Key_F8: 0x77,
        Qt.Key_F9: 0x78, Qt.Key_F10: 0x79, Qt.Key_F11: 0x7A, Qt.Key_F12: 0x7B,
    }
    return mapping.get(key, 0)


def find_teacher_mpv() -> Path:
    found = find_mpv_bin(get_app_root())
    return found if found is not None else (get_app_root() / "mpv" / ("mpv.exe" if IS_WIN else "mpv"))


class DirectPcmAudioPlayer:
    """Low-latency, proxy-immune PCM player for Student /audio.pcm & /api/rev_audio.

    On Windows: uses WinWaveOutPlayer (winmm WAVE_MAPPER) to avoid PortAudio conflicts with
    Teacher's MediaEngine WASAPI capture, automatically follow Bluetooth/headphone switches,
    and let Windows Audio Engine resample 48kHz -> native speaker rate (e.g. 44.1kHz Bluetooth).
    Falls back to native-rate WASAPI pyaudiowpatch with np.interp resampling if waveOut fails.
    """

    def __init__(self, url: str):
        self.url = url
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._buf = bytearray()
        self._conn: http.client.HTTPConnection | None = None
        self._thread: threading.Thread | None = None
        self.active_backend: str = ""
        self.last_error: str = ""

    @staticmethod
    def resample_pcm(raw: bytes, in_rate: int, out_rate: int, ch: int) -> bytes:
        """Resample s16le PCM cleanly from in_rate to out_rate (preserving channel count)."""
        if not raw or in_rate == out_rate or in_rate <= 0 or out_rate <= 0:
            return raw
        ch_n = max(1, int(ch))
        arr = np.frombuffer(raw, dtype=np.int16)
        frames = len(arr) // ch_n
        if frames <= 1:
            return raw
        mat = arr[: frames * ch_n].reshape(frames, ch_n)
        n_out = max(1, int(round(frames * out_rate / float(in_rate))))
        x_old = np.linspace(0.0, 1.0, frames, endpoint=False)
        x_new = np.linspace(0.0, 1.0, n_out, endpoint=False)
        cols = [np.interp(x_new, x_old, mat[:, c].astype(np.float32)) for c in range(ch_n)]
        out = np.stack(cols, axis=1).clip(-32768, 32767).astype(np.int16)
        return out.tobytes()

    def start(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        conn = self._conn
        self._conn = None
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
        t = self._thread
        self._thread = None
        if t is not None and t.is_alive() and t is not threading.current_thread():
            try:
                t.join(timeout=0.35)
            except Exception:
                pass

    def _run(self) -> None:
        parsed = urllib.parse.urlparse(self.url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 12346
        path = parsed.path or "/audio.pcm"
        if parsed.query:
            path += f"?{parsed.query}"

        win_player: WinWaveOutPlayer | None = None
        pa_mod = None
        pa_inst = None
        sd_mod = None
        stream = None
        opened_spec: tuple[int, int] | None = None
        out_rate = 48000
        out_ch = 2
        fb = 4

        def _close_output():
            nonlocal win_player, stream, opened_spec
            if win_player is not None:
                try:
                    win_player.close()
                except Exception:
                    pass
                win_player = None
            if stream is not None:
                try:
                    if hasattr(stream, "stop_stream"):
                        stream.stop_stream()
                    else:
                        stream.stop()
                    stream.close()
                except Exception:
                    pass
                stream = None
            opened_spec = None

        def _ensure_output(sr: int, ch: int) -> bool:
            nonlocal win_player, pa_mod, pa_inst, sd_mod, stream, opened_spec, out_rate, out_ch, fb
            if opened_spec == (sr, ch) and (win_player is not None or stream is not None):
                return True
            _close_output()
            fb = max(2, ch * 2)
            out_rate = sr
            out_ch = ch

            if IS_WIN:
                # Primary Windows backend: native winmm WAVE_MAPPER (zero PortAudio conflict, auto Bluetooth/rate routing)
                wp = WinWaveOutPlayer(sample_rate=sr, channels=ch, slot_ms=20, num_slots=8)
                if wp.open():
                    win_player = wp
                    opened_spec = (sr, ch)
                    self.active_backend = "winmm_wave_mapper"
                    self.last_error = ""
                    return True

                # Secondary Windows fallback: WASAPI native-rate pyaudiowpatch with np.interp resampling
                try:
                    if pa_mod is None:
                        import pyaudiowpatch as _pa
                        pa_mod = _pa
                    if pa_inst is None:
                        pa_inst = pa_mod.PyAudio()
                    wasapi = pa_inst.get_host_api_info_by_type(pa_mod.paWASAPI)
                    def_idx = int(wasapi["defaultOutputDevice"])
                    dev_info = pa_inst.get_device_info_by_index(def_idx)
                    nat_rate = int(dev_info.get("defaultSampleRate") or sr)
                    nat_ch = 2 if int(dev_info.get("maxOutputChannels", ch)) >= 2 else 1
                    out_rate = nat_rate
                    out_ch = nat_ch
                    out_fb = nat_ch * 2
                    fb = out_fb
                    chunk_frames = max(128, nat_rate // 50)

                    def _cb(in_data, frame_count, time_info, status):
                        need = frame_count * out_fb
                        with self._lock:
                            avail = len(self._buf)
                            if avail >= need:
                                out = bytes(self._buf[:need])
                                del self._buf[:need]
                            elif avail > 0:
                                out = bytes(self._buf) + (b"\x00" * (need - avail))
                                self._buf.clear()
                            else:
                                out = b"\x00" * need
                        return (out, pa_mod.paContinue)

                    st = pa_inst.open(
                        format=pa_mod.paInt16,
                        channels=nat_ch,
                        rate=nat_rate,
                        output=True,
                        output_device_index=def_idx,
                        frames_per_buffer=chunk_frames,
                        stream_callback=_cb,
                    )
                    st.start_stream()
                    stream = st
                    opened_spec = (sr, ch)
                    self.active_backend = f"wasapi_{nat_rate}"
                    self.last_error = ""
                    return True
                except Exception as e:
                    self.last_error = str(e)
                    return False
            else:
                try:
                    if sd_mod is None:
                        import sounddevice as _sd
                        sd_mod = _sd
                    chunk_frames = max(120, sr // 100)
                    out_fb = fb

                    def _sd_cb(outdata, frames, time_info, status):
                        need = frames * out_fb
                        with self._lock:
                            avail = len(self._buf)
                            if avail >= need:
                                out = bytes(self._buf[:need])
                                del self._buf[:need]
                            elif avail > 0:
                                out = bytes(self._buf) + (b"\x00" * (need - avail))
                                self._buf.clear()
                            else:
                                out = b"\x00" * need
                        outdata[:] = out

                    st = sd_mod.RawOutputStream(
                        samplerate=sr,
                        channels=ch,
                        dtype="int16",
                        blocksize=chunk_frames,
                        callback=_sd_cb,
                    )
                    st.start()
                    stream = st
                    opened_spec = (sr, ch)
                    self.active_backend = "sounddevice"
                    self.last_error = ""
                    return True
                except Exception as e:
                    self.last_error = str(e)
                    return False

        try:
            while not self._stop.is_set():
                conn = None
                try:
                    conn = http.client.HTTPConnection(host, port, timeout=4.0)
                    self._conn = conn
                    conn.connect()
                    if conn.sock:
                        try:
                            conn.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                            conn.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 32768)
                        except Exception:
                            pass
                    conn.request("GET", path, headers={"Connection": "close"})
                    resp = conn.getresponse()
                    if resp.status != 200:
                        time.sleep(0.35)
                        continue
                    try:
                        sr = int(resp.getheader("X-Audio-Rate") or "48000")
                        ch = int(resp.getheader("X-Audio-Channels") or "2")
                    except Exception:
                        sr, ch = 48000, 2
                    sr = sr if 8000 <= sr <= 192000 else 48000
                    ch = 2 if ch >= 2 else 1
                    if not _ensure_output(sr, ch):
                        time.sleep(0.4)
                        continue

                    in_fb = ch * 2
                    chunk_bytes = max(960, (sr // 50) * in_fb)  # 20ms read chunks
                    max_bytes = (out_rate * fb * 150) // 1000
                    trim_bytes = (out_rate * fb * 50) // 1000
                    residual = b""
                    while not self._stop.is_set():
                        chunk = resp.read(chunk_bytes)
                        if not chunk:
                            break
                        if residual:
                            chunk = residual + chunk
                            residual = b""
                        rem = len(chunk) % in_fb
                        if rem:
                            residual = chunk[-rem:]
                            chunk = chunk[:-rem]
                        if not chunk:
                            continue

                        if win_player is not None:
                            if not win_player.write(chunk, stop_ev=self._stop):
                                # Device changed or Bluetooth disconnected -> reopen WAVE_MAPPER immediately
                                _close_output()
                                if not _ensure_output(sr, ch):
                                    break
                        else:
                            play_chunk = chunk
                            if out_ch != ch:
                                arr = np.frombuffer(play_chunk, dtype=np.int16)
                                if ch == 1 and out_ch == 2:
                                    play_chunk = np.repeat(arr[:, None], 2, axis=1).tobytes()
                                elif ch == 2 and out_ch == 1:
                                    frames = len(arr) // 2
                                    play_chunk = arr[: frames * 2].reshape(frames, 2).mean(axis=1).astype(np.int16).tobytes()
                            if out_rate != sr:
                                play_chunk = self.resample_pcm(play_chunk, sr, out_rate, out_ch)
                            with self._lock:
                                self._buf.extend(play_chunk)
                                if len(self._buf) > max_bytes:
                                    drop = ((len(self._buf) - trim_bytes) // fb) * fb
                                    if drop > 0:
                                        del self._buf[:drop]
                except Exception as e:
                    self.last_error = str(e)
                    if not self._stop.is_set():
                        time.sleep(0.3)
                finally:
                    if conn is not None:
                        try:
                            conn.close()
                        except Exception:
                            pass
                    if self._conn is conn:
                        self._conn = None
        except Exception:
            pass
        finally:
            _close_output()
            # Intentionally avoid calling pa_inst.terminate() if fallback was used so we never disrupt MediaEngine's shared PortAudio!


class _ViewerSignals(QObject):
    status_msg = Signal(str, str)
    frame_ready = Signal()
    restart_audio = Signal()
    remote_clip_received = Signal(dict, int)
    student_admin_state = Signal(bool)


class LiveScreenCanvas(QWidget):
    """Zero-buffer native Qt canvas that always paints the exact newest decoded QImage with <1ms overhead."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMouseTracking(True)
        self.setAttribute(Qt.WA_OpaquePaintEvent, True)
        self.setAttribute(Qt.WA_InputMethodEnabled, False)
        self._img_lock = threading.Lock()
        self._img: QImage | None = None
        self.draw_rect = QRect(0, 0, 1, 1)

    def set_frame(self, img: QImage):
        with self._img_lock:
            self._img = img

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), Qt.black)
        with self._img_lock:
            img = self._img
        if img is None or img.isNull():
            p.setPen(Qt.lightGray)
            p.drawText(self.rect(), Qt.AlignCenter, "正在连接学生桌面（极速零延迟模式）...")
            return

        bw = self.width()
        bh = self.height()
        iw = img.width()
        ih = img.height()
        if bw <= 0 or bh <= 0 or iw <= 0 or ih <= 0:
            return

        aspect = iw / float(ih)
        if bw / float(bh) > aspect:
            ph = bh
            pw = int(round(bh * aspect))
        else:
            pw = bw
            ph = int(round(bw / aspect))
        ox = (bw - pw) // 2
        oy = (bh - ph) // 2
        self.draw_rect = QRect(ox, oy, max(1, pw), max(1, ph))
        # High-quality smooth scaling so 1080p/2K text stays razor-sharp when viewed inside any window size!
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        p.drawImage(self.draw_rect, img)


class RemoteControlDialog(QDialog):
    """Zero-buffer native frame-by-frame remote control viewer (~30ms glass-to-glass) + decoupled audio + <1ms input."""

    def __init__(
        self,
        student_name: str,
        student_ip: str,
        port: int = 12346,
        parent=None,
        on_demo_toggle=None,
        on_quality_change=None,
        stream_url: str | None = None,
        snap_dir: Path | None = None,
        teacher_http_port: int = 12345,
        on_reverse_toggle=None,
        initial_mode: str = "shared",
        http_srv=None,
        teacher_ip: str = "",
        on_elevate_request=None,
        initial_student_admin: bool | None = None,
    ):
        super().__init__(parent)
        self.student_name = student_name
        self.student_ip = student_ip
        self.port = port
        self.teacher_http_port = teacher_http_port
        self.http_srv = http_srv
        self.teacher_ip = (teacher_ip or "").strip()
        self.on_demo_toggle = on_demo_toggle
        self.on_quality_change = on_quality_change
        self.on_reverse_toggle = on_reverse_toggle
        self.on_elevate_request = on_elevate_request
        self._student_is_admin: bool | None = (
            bool(initial_student_admin) if initial_student_admin is not None else None
        )
        self._reverse_mode = False
        self.base_url = f"http://{student_ip}:{port}"
        self._quality_key = "hd"
        self.snap_dir = snap_dir or (Path.home() / "Desktop" / "学生提交作业")
        self._vsig = _ViewerSignals()
        self._vsig.status_msg.connect(self._set_status_msg)
        self._vsig.restart_audio.connect(self._restart_audio_if_enabled)
        self._vsig.remote_clip_received.connect(self._apply_remote_clipboard_ui)
        self._vsig.student_admin_state.connect(self._on_student_admin_state)
        self.control_mode: str = initial_mode if initial_mode in ("view", "shared", "exclusive") else "shared"
        self.control_enabled = self.control_mode != "view"
        self.audio_enabled = True
        self.demo_casting = False
        self.remote_w = 1920
        self.remote_h = 1080
        self._stop = threading.Event()
        self._stream_gen = 0
        self._stream_conn: http.client.HTTPConnection | None = None
        self._stream_lock = threading.Lock()
        self._audio_player: DirectPcmAudioPlayer | None = None
        self._fps_frames = 0
        self._fps_t0 = time.perf_counter()
        self._live_fps = 0.0
        self._temp_status_until = 0.0
        self._last_postmsg_hint_ts = 0.0

        self.setWindowFlags(
            Qt.Window
            | Qt.WindowMinimizeButtonHint
            | Qt.WindowMaximizeButtonHint
            | Qt.WindowCloseButtonHint
        )
        self.setWindowTitle(f"远程控制 - {student_name} ({student_ip}) [零延迟直连]")
        self.setAttribute(Qt.WA_InputMethodEnabled, False)
        self.resize(1280, 760)
        self.setMinimumSize(640, 400)
        self.setStyleSheet("background-color: #0E0E10; color: #F5F5F7; font-family: 'Microsoft YaHei UI', sans-serif;")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # High-contrast full-bleed accent top bar so Teacher controls NEVER blend into dark or light student apps
        self.top_bar = QFrame()
        self.top_bar.setObjectName("RemoteTopBar")
        bar = QHBoxLayout(self.top_bar)
        bar.setContentsMargins(12, 8, 12, 8)
        bar.setSpacing(8)
        self.status_lbl = QLabel(f"[共同操作] 连接中 · {student_name} ({student_ip})")
        self.status_lbl.setStyleSheet("background: transparent; color: #FFFFFF; font-weight: 700; font-size: 13px;")
        self.status_lbl.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        bar.addWidget(self.status_lbl, 1)

        self.qual_cmb = QComboBox()
        self.qual_cmb.setFocusPolicy(Qt.NoFocus)
        self.qual_cmb.addItems(["极速零延迟 (720p)", "高清零延迟 (1080p)", "原画超清 (1080p)"])
        self.qual_cmb.setCurrentIndex(1)
        self.qual_cmb.setStyleSheet(
            "QComboBox { background: rgba(255, 255, 255, 0.16); color: #FFFFFF; border: 1px solid rgba(255, 255, 255, 0.30); border-radius: 7px; padding: 5px 10px; font-size: 12px; font-weight: 500; }"
            "QComboBox:hover { background: rgba(255, 255, 255, 0.24); }"
            "QComboBox::drop-down { border: none; width: 20px; }"
            "QComboBox QAbstractItemView { background: #1F2937; color: #F9FAFB; selection-background-color: #2563EB; border: 1px solid #374151; }"
        )
        self.qual_cmb.currentIndexChanged.connect(self._on_quality_changed)
        bar.addWidget(self.qual_cmb)

        _bar_btn_qss = (
            "QPushButton { background: rgba(255, 255, 255, 0.16); color: #FFFFFF; border: 1px solid rgba(255, 255, 255, 0.30); border-radius: 7px; padding: 6px 12px; font-size: 12px; font-weight: 500; }"
            "QPushButton:hover { background: rgba(255, 255, 255, 0.26); }"
            "QPushButton:pressed { background: rgba(255, 255, 255, 0.34); }"
        )

        self.demo_btn = QPushButton("投屏给全班看 (30FPS)")
        self.demo_btn.setCheckable(True)
        self.demo_btn.setChecked(False)
        self.demo_btn.setFocusPolicy(Qt.NoFocus)
        self.demo_btn.setStyleSheet(
            _bar_btn_qss
            + "QPushButton:checked { background: #FF9500; border: 1px solid rgba(255, 255, 255, 0.35); color: #FFFFFF; font-weight: 700; }"
        )
        self.demo_btn.toggled.connect(self._toggle_demo)
        bar.addWidget(self.demo_btn)

        self.snap_btn = QPushButton("截屏")
        self.snap_btn.setFocusPolicy(Qt.NoFocus)
        self.snap_btn.setToolTip("抓取该学生当前原画高清截屏并保存到作业目录")
        self.snap_btn.setStyleSheet(_bar_btn_qss)
        self.snap_btn.clicked.connect(self._take_snapshot)
        bar.addWidget(self.snap_btn)

        self.reset_input_btn = QPushButton("重置键鼠")
        self.reset_input_btn.setFocusPolicy(Qt.NoFocus)
        self.reset_input_btn.setToolTip("释放学生端所有卡住的鼠标/快捷键并重连控制通道")
        self.reset_input_btn.setStyleSheet(
            "QPushButton { background: rgba(255, 255, 255, 0.16); color: #FFFFFF; border: 1px solid rgba(255, 255, 255, 0.30); border-radius: 7px; padding: 6px 10px; font-size: 12px; font-weight: 500; }"
            "QPushButton:hover { background: rgba(255, 255, 255, 0.26); }"
            "QPushButton:pressed { background: rgba(255, 255, 255, 0.34); }"
        )
        self.reset_input_btn.clicked.connect(self._reset_remote_input)
        bar.addWidget(self.reset_input_btn)

        self.elevate_btn = QPushButton("提升高权限")
        self.elevate_btn.setFocusPolicy(Qt.NoFocus)
        self.elevate_btn.setVisible(self._student_is_admin is False)
        self.elevate_btn.setToolTip(
            "该学生端当前为标准权限，Windows 会拦截对软件安装界面的远程操作。\n"
            "点击后将在学生屏幕弹出一次管理员授权，请学生点击「是」，之后永久免弹窗并可直接操控安装界面！"
        )
        self.elevate_btn.setStyleSheet(
            "QPushButton { background: #F59E0B; color: #1C1917; border: 1px solid #FDE68A; border-radius: 7px; padding: 6px 11px; font-size: 12px; font-weight: 700; }"
            "QPushButton:hover { background: #D97706; color: #FFFFFF; }"
        )
        self.elevate_btn.clicked.connect(self._request_student_elevate)
        bar.addWidget(self.elevate_btn)

        self.audio_btn = QPushButton("学生声音：已开启")
        self.audio_btn.setCheckable(True)
        self.audio_btn.setChecked(True)
        self.audio_btn.setFocusPolicy(Qt.NoFocus)
        self.audio_btn.setStyleSheet(
            "QPushButton { background: #16A34A; color: #FFFFFF; border: 1px solid rgba(255, 255, 255, 0.32); border-radius: 7px; padding: 6px 12px; font-size: 12px; font-weight: 600; }"
            "QPushButton:hover { background: #15803D; }"
            "QPushButton:!checked { background: rgba(255, 255, 255, 0.14); color: rgba(255, 255, 255, 0.78); border: 1px solid rgba(255, 255, 255, 0.26); font-weight: 500; }"
        )
        self.audio_btn.toggled.connect(self._toggle_audio)
        bar.addWidget(self.audio_btn)

        self.mode_seg = QFrame()
        self.mode_seg.setObjectName("CtrlModeSeg")
        self.mode_seg.setStyleSheet(
            "QFrame#CtrlModeSeg { background: rgba(0, 0, 0, 0.26); border: 1px solid rgba(255, 255, 255, 0.26); border-radius: 8px; }"
        )
        seg_lay = QHBoxLayout(self.mode_seg)
        seg_lay.setContentsMargins(2, 2, 2, 2)
        seg_lay.setSpacing(2)

        self.btn_mode_view = QPushButton("观看模式")
        self.btn_mode_view.setFocusPolicy(Qt.NoFocus)
        self.btn_mode_view.setToolTip("仅观看学生画面，不发送键鼠操作，也不共享剪贴板")
        self.btn_mode_view.clicked.connect(lambda: self.set_control_mode("view"))
        seg_lay.addWidget(self.btn_mode_view)

        self.btn_mode_shared = QPushButton("共同操作")
        self.btn_mode_shared.setFocusPolicy(Qt.NoFocus)
        self.btn_mode_shared.setToolTip("老师与学生可同时键鼠操作，并自动双向共享剪贴板（文字 / 截图图片 / 文件）")
        self.btn_mode_shared.clicked.connect(lambda: self.set_control_mode("shared"))
        seg_lay.addWidget(self.btn_mode_shared)

        self.btn_mode_exclusive = QPushButton("全权控制")
        self.btn_mode_exclusive.setFocusPolicy(Qt.NoFocus)
        self.btn_mode_exclusive.setToolTip("老师独占操作并锁定学生键鼠，同时自动双向共享剪贴板（文字 / 截图图片 / 文件）")
        self.btn_mode_exclusive.clicked.connect(lambda: self.set_control_mode("exclusive"))
        seg_lay.addWidget(self.btn_mode_exclusive)
        bar.addWidget(self.mode_seg)

        bar_sep = QFrame()
        bar_sep.setFixedSize(1, 20)
        bar_sep.setStyleSheet("background: rgba(255, 255, 255, 0.30); border: none;")
        bar.addWidget(bar_sep)

        close_btn = QPushButton("关闭")
        close_btn.setFocusPolicy(Qt.NoFocus)
        close_btn.setStyleSheet(
            "QPushButton { background: #EF4444; color: #FFFFFF; border: 1px solid rgba(255, 255, 255, 0.32); border-radius: 7px; padding: 6px 14px; font-size: 12px; font-weight: 700; }"
            "QPushButton:hover { background: #DC2626; }"
        )
        close_btn.clicked.connect(self.close)
        bar.addWidget(close_btn)
        layout.addWidget(self.top_bar)

        self.video_box = LiveScreenCanvas(self)
        self.video_box.installEventFilter(self)
        self.installEventFilter(self)
        self._vsig.frame_ready.connect(self.video_box.update)
        layout.addWidget(self.video_box, 1)
        self.video_box.setFocus()

        self._last_move_ts = 0.0
        self._input_q: queue.Queue = queue.Queue(maxsize=512)
        self._reset_conn_ev = threading.Event()
        self._pressed_mouse_btns: set[str] = set()
        self._last_mapped_pos: tuple[float, float] = (0.5, 0.5)
        self._last_uipi_warn_ts: float = 0.0

        self._exclusive_keepalive_timer = QTimer(self)
        self._exclusive_keepalive_timer.setInterval(1500)
        self._exclusive_keepalive_timer.timeout.connect(self._send_exclusive_keepalive)

        # Controlled bidirectional clipboard sync state (STRICTLY active ONLY in shared/exclusive modes)
        self._clip_push_q: queue.Queue = queue.Queue(maxsize=4)
        self._clip_wake_ev = threading.Event()
        self._clip_session_gen: int = 0
        self._clip_need_baseline: bool = True
        self._last_local_clip_hash: str = ""
        self._last_remote_clip_hash: str = ""
        self._last_remote_clip_seq: int = -1
        self._last_remote_apply_ts: float = 0.0
        self._clip_suppress_echo: bool = False
        self._clip_last_lease_ts: float = 0.0
        self._clip_fast_poll_until: float = 0.0
        self._clip_remote_unsupported_until: float = 0.0
        self._clip_connected_signal: bool = False
        self._clip_sync_timer = QTimer(self)
        self._clip_sync_timer.setInterval(350)
        self._clip_sync_timer.timeout.connect(self._on_clip_sync_tick)
        try:
            cb_inst = QApplication.clipboard()
            if cb_inst is not None:
                cb_inst.dataChanged.connect(self._on_local_clipboard_changed)
                self._clip_connected_signal = True
        except Exception:
            pass

        self._my_hwnd: int = 0
        self._win_visible: bool = False
        self._closing: bool = False
        self._cleaned_up: bool = False
        self._held_mods: set[int] = set()
        self._last_hook_reinstall_ts: float = 0.0
        self._hook_last_ctrl_shift_ts: float = 0.0
        self._sync_window_handle()
        self._install_kb_hook()

        threading.Thread(target=self._fetch_screen_info, daemon=True).start()
        threading.Thread(target=self._input_worker, daemon=True).start()
        threading.Thread(target=self._mjpeg_worker, daemon=True).start()
        threading.Thread(target=self._clip_worker, daemon=True).start()

        self.set_control_mode(self.control_mode, notify_student=(self.control_mode == "exclusive"), _initial=True)

        if self.audio_enabled:
            QTimer.singleShot(80, self._start_audio_player)

    def _set_status_msg(self, text: str, color: str = "#FFFFFF"):
        # Ensure high-contrast legibility on vibrant accent top bar (avoid low-contrast green/cyan on blue/rust)
        mapped = {
            "#34C759": "#FFFFFF",
            "#38bdf8": "#E0F2FE",
            "#64D2FF": "#E0E7FF",
            "#FF9F0A": "#FEF3C7",
            "#fbbf24": "#FEF08A",
        }.get(str(color or ""), color or "#FFFFFF")
        self.status_lbl.setText(text)
        self.status_lbl.setStyleSheet(f"background: transparent; color: {mapped}; font-weight: 700; font-size: 13px;")

    def _mode_badge_info(self) -> tuple[str, str]:
        if self.control_mode == "exclusive":
            return "全权控制 · 学生已锁定 · 剪贴板共享", "#FFFBEB"
        if self.control_mode == "view":
            return "观看模式 · 仅查看", "#E0E7FF"
        return "共同操作 · 剪贴板共享", "#FFFFFF"

    def _default_status_text(self) -> str:
        fps_str = f"{self._live_fps:.0f}FPS" if self._live_fps > 0.5 else "连接中"
        mode_lbl, _ = self._mode_badge_info()
        prefix = f"Wi-Fi·{mode_lbl}" if self._reverse_mode else mode_lbl
        return f"[{prefix}] {fps_str} · {self.student_name} ({self.student_ip})"

    def _take_snapshot(self):
        self._temp_status_until = time.perf_counter() + 3.5

        def _worker():
            try:
                jpg = urllib.request.urlopen(f"{self.base_url}/screen.jpg", timeout=4.0).read()
                self.snap_dir.mkdir(parents=True, exist_ok=True)
                safe = "".join(c for c in self.student_name if c not in r'\/:*?"<>|') or self.student_ip
                out = self.snap_dir / f"{safe}_截屏_{datetime.now().strftime('%Y%m%d_%H%M%S')}.jpg"
                out.write_bytes(jpg)
                self._vsig.status_msg.emit(f"已保存高清截屏：{out.name}", "#38bdf8")
            except Exception as e:
                self._vsig.status_msg.emit(f"截屏失败：{e}", "#fbbf24")

        threading.Thread(target=_worker, daemon=True).start()

    def _on_student_admin_state(self, is_adm: bool):
        prev = self._student_is_admin
        self._student_is_admin = bool(is_adm)
        if hasattr(self, "elevate_btn") and self.elevate_btn is not None:
            self.elevate_btn.setVisible(not self._student_is_admin)
        if prev is False and self._student_is_admin is True:
            self._temp_status_until = time.perf_counter() + 4.5
            self._set_status_msg("学生端已升级为管理员高权限，现在可以直接操控软件安装界面！", "#FFFFFF")

    def _probe_student_admin_async(self):
        def _worker():
            if self._stop.is_set():
                return
            try:
                raw = urllib.request.urlopen(f"{self.base_url}/input_diag", timeout=2.0).read()
                info = json.loads(raw.decode("utf-8"))
                if isinstance(info, dict) and "self_admin" in info:
                    self._vsig.student_admin_state.emit(bool(info.get("self_admin")))
            except Exception:
                pass
        threading.Thread(target=_worker, daemon=True).start()

    def _request_student_elevate(self):
        self._temp_status_until = time.perf_counter() + 7.0
        self._set_status_msg("已发送管理员提权请求：请学生在屏幕 UAC 弹窗点「是」，约 2 秒后自动恢复高权限控制...", "#fbbf24")
        self._send_input({"type": "request_elevate"}, force=True)
        if callable(self.on_elevate_request):
            try:
                self.on_elevate_request(self.student_ip)
            except Exception:
                pass
        # Re-probe student admin privilege shortly after UAC approval & restart
        QTimer.singleShot(2500, self._probe_student_admin_async)
        QTimer.singleShot(5500, self._probe_student_admin_async)

    def _fetch_screen_info(self):
        try:
            data = urllib.request.urlopen(f"{self.base_url}/screen_info", timeout=2.0).read()
            info = json.loads(data.decode("utf-8"))
            self.remote_w = max(320, int(info.get("w", 1920)))
            self.remote_h = max(240, int(info.get("h", 1080)))
            self._vsig.status_msg.emit(self._default_status_text(), "#34C759")
        except Exception:
            pass
        try:
            raw_d = urllib.request.urlopen(f"{self.base_url}/input_diag", timeout=2.0).read()
            diag = json.loads(raw_d.decode("utf-8"))
            if isinstance(diag, dict) and "self_admin" in diag:
                self._vsig.student_admin_state.emit(bool(diag.get("self_admin")))
        except Exception:
            pass

    def _mjpeg_worker(self):
        """Reads direct MJPEG stream (~30ms) with automatic outbound reverse-tunnel fallback for Wi-Fi firewalled PCs."""
        direct_fails = 0
        ever_connected = False
        while not self._stop.is_set():
            with self._stream_lock:
                gen = self._stream_gen
                qual = self._quality_key
                use_rev = self._reverse_mode
            conn = None
            try:
                if use_rev:
                    conn = http.client.HTTPConnection("127.0.0.1", self.teacher_http_port, timeout=6.0)
                    req_path = f"/api/rev_stream?ip={urllib.parse.quote(self.student_ip)}"
                else:
                    conn = http.client.HTTPConnection(self.student_ip, self.port, timeout=2.0)
                    req_path = f"/stream.mjpeg?q={qual}"
                conn.connect()
                if conn.sock:
                    try:
                        conn.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    except Exception:
                        pass
                with self._stream_lock:
                    self._stream_conn = conn
                conn.request("GET", req_path)
                resp = conn.getresponse()
                if resp.status != 200:
                    time.sleep(0.3)
                    continue
                direct_fails = 0
                ever_connected = True
                rfile = resp.fp
                while not self._stop.is_set() and gen == self._stream_gen:
                    # Read multipart headers until blank line
                    clen = 0
                    while True:
                        line = rfile.readline()
                        if not line:
                            raise EOFError("stream closed")
                        low = line.lower()
                        if low.startswith(b"content-length:"):
                            try:
                                clen = int(line.split(b":", 1)[1].strip())
                            except Exception:
                                clen = 0
                        elif line in (b"\r\n", b"\n"):
                            if clen > 0:
                                break
                    if clen <= 0 or clen > 20_000_000:
                        continue
                    jpg = rfile.read(clen)
                    if len(jpg) != clen:
                        break
                    # Decode JPEG on background thread so Qt UI thread only blits (<1ms)
                    img = QImage.fromData(jpg, "JPG")
                    if not img.isNull():
                        self.video_box.set_frame(img)
                        self._vsig.frame_ready.emit()
                        self._fps_frames += 1
                        now = time.perf_counter()
                        if now - self._fps_t0 >= 1.0:
                            self._live_fps = self._fps_frames / (now - self._fps_t0)
                            self._fps_frames = 0
                            self._fps_t0 = now
                            if now >= self._temp_status_until:
                                _, mode_col = self._mode_badge_info()
                                self._vsig.status_msg.emit(self._default_status_text(), mode_col)
            except Exception:
                if not use_rev and not self._stop.is_set() and gen == self._stream_gen:
                    direct_fails += 1
                    # Require 3 consecutive fails once direct LAN already connected (2 before first frame)
                    # so a brief wired stutter NEVER permanently hijacks input onto reverse tunnel!
                    fail_threshold = 3 if ever_connected else 2
                    if direct_fails >= fail_threshold and self.on_reverse_toggle is not None:
                        self._reverse_mode = True
                        self._vsig.status_msg.emit(
                            f"[Wi-Fi穿透] 正在通过反向通道连接 {self.student_name} ({self.student_ip})...", "#fbbf24"
                        )
                        try:
                            self.on_reverse_toggle(self.student_ip, True, qual)
                        except Exception:
                            pass
                        self._vsig.restart_audio.emit()
                        continue
                if not self._stop.is_set() and gen == self._stream_gen:
                    time.sleep(0.25)
            finally:
                with self._stream_lock:
                    if self._stream_conn is conn:
                        self._stream_conn = None
                if conn:
                    try:
                        conn.close()
                    except Exception:
                        pass

    def _restart_audio_if_enabled(self):
        if self.audio_enabled and not self._stop.is_set():
            self._start_audio_player()

    def _start_audio_player(self):
        self._stop_audio_player()
        if self._stop.is_set():
            return
        if self._reverse_mode:
            url = f"http://127.0.0.1:{self.teacher_http_port}/api/rev_audio?ip={urllib.parse.quote(self.student_ip)}"
        else:
            url = f"{self.base_url}/audio.pcm"
        self._audio_player = DirectPcmAudioPlayer(url)
        self._audio_player.start()

    def _stop_audio_player(self):
        pl = self._audio_player
        self._audio_player = None
        if pl is not None:
            try:
                pl.stop()
            except Exception:
                pass

    def _sync_window_handle(self):
        if IS_WIN:
            try:
                self._my_hwnd = int(self.winId())
            except Exception:
                pass
            try:
                self._win_visible = bool(self.isVisible())
            except Exception:
                pass

    def _current_mods_state(self, qt_mods=None) -> dict:
        # On Windows, _ll_cb NEVER swallows Ctrl/Shift so GetAsyncKeyState is 100% live hardware truth
        # (impossible to get stuck!). Only Alt/Win are swallowed by _ll_cb and globally cleared on keyup.
        if IS_WIN and user32 is not None:
            try:
                ctrl = bool(user32.GetAsyncKeyState(0x11) & 0x8000)
                shift = bool(user32.GetAsyncKeyState(0x10) & 0x8000)
                alt = bool(self._held_mods & _ALT_VKS) or bool(user32.GetAsyncKeyState(0x12) & 0x8000)
                win = (
                    bool(self._held_mods & _WIN_VKS)
                    or bool(user32.GetAsyncKeyState(0x5B) & 0x8000)
                    or bool(user32.GetAsyncKeyState(0x5C) & 0x8000)
                )
            except Exception:
                ctrl = bool(self._held_mods & _CTRL_VKS)
                shift = bool(self._held_mods & _SHIFT_VKS)
                alt = bool(self._held_mods & _ALT_VKS)
                win = bool(self._held_mods & _WIN_VKS)
        else:
            ctrl = bool(self._held_mods & _CTRL_VKS)
            shift = bool(self._held_mods & _SHIFT_VKS)
            alt = bool(self._held_mods & _ALT_VKS)
            win = bool(self._held_mods & _WIN_VKS)
        if qt_mods is not None:
            ctrl = ctrl or bool(qt_mods & Qt.ControlModifier)
            shift = shift or bool(qt_mods & Qt.ShiftModifier)
            alt = alt or bool(qt_mods & Qt.AltModifier)
        return {"ctrl": ctrl, "shift": shift, "alt": alt, "win": win}

    def _handle_ll_key(self, wParam, lParam):
        """Pure-ctypes WH_KEYBOARD_LL handler (<5us, zero PySide6 calls). Returns 1 to swallow or None to pass through."""
        if self._closing or self._stop.is_set():
            return None
        kb = ctypes.cast(lParam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
        if kb.flags & LLKHF_INJECTED:
            return None
        vk = int(kb.vkCode)
        scan = int(kb.scanCode) & 0xFF
        ext = bool(kb.flags & LLKHF_EXTENDED) or (vk in _EXT_VKS)

        # GLOBAL modifier key-up tracking (even if focus left window!) so _held_mods can NEVER get stuck!
        if wParam in (WM_KEYUP, WM_SYSKEYUP) and vk in _MOD_VKS:
            was_held = vk in self._held_mods
            self._held_mods.discard(vk)
            if was_held and self.control_enabled:
                self._send_input({"type": "key_up", "vk": vk, "scan": scan, "ext": ext})
            # Never swallow Ctrl/Shift key-up (or any modifier that local OS thinks is down)
            if vk in (_CTRL_VKS | _SHIFT_VKS):
                self._hook_last_ctrl_shift_ts = time.perf_counter()
                return None
            hwnd_chk = self._my_hwnd
            fg_chk = user32.GetForegroundWindow() if (hwnd_chk and self._win_visible) else 0
            is_mine = bool(
                fg_chk
                and hwnd_chk
                and (
                    fg_chk == hwnd_chk
                    or user32.IsChild(hwnd_chk, fg_chk)
                    or user32.GetAncestor(fg_chk, GA_ROOT) == hwnd_chk
                )
            )
            if (not is_mine) or (not was_held) or bool(user32.GetAsyncKeyState(vk) & 0x8000):
                return None
            return 1

        if self.control_enabled and self._win_visible:
            hwnd = self._my_hwnd
            if hwnd:
                fg = user32.GetForegroundWindow()
                if fg and (fg == hwnd or user32.IsChild(hwnd, fg) or user32.GetAncestor(fg, GA_ROOT) == hwnd):
                    if wParam in (WM_KEYDOWN, WM_SYSKEYDOWN):
                        if vk in (_CTRL_VKS | _SHIFT_VKS):
                            # Forward Ctrl/Shift ONCE on initial press, and let local OS pass through
                            # so Windows GetAsyncKeyState & Qt event.modifiers() NEVER get out of sync!
                            self._hook_last_ctrl_shift_ts = time.perf_counter()
                            if vk not in self._held_mods:
                                self._held_mods.add(vk)
                                self._send_input({"type": "key_down", "vk": vk, "scan": scan, "ext": ext})
                            return None
                        if vk in (_ALT_VKS | _WIN_VKS):
                            if vk in self._held_mods:
                                return 1
                            self._held_mods.add(vk)
                            self._send_input({"type": "key_down", "vk": vk, "scan": scan, "ext": ext})
                            return 1
                        mods = self._current_mods_state()
                        self._send_input({"type": "key_down", "vk": vk, "scan": scan, "ext": ext, "mods": mods})
                        if mods.get("ctrl") and vk in (0x43, 0x58):
                            self._clip_fast_poll_until = time.perf_counter() + 1.2
                            self._clip_wake_ev.set()
                        return 1
                    elif wParam in (WM_KEYUP, WM_SYSKEYUP):
                        self._send_input({"type": "key_up", "vk": vk, "scan": scan, "ext": ext})
                        return 1
        return None

    def _install_kb_hook(self):
        if not IS_WIN or user32 is None or self._closing or self._stop.is_set():
            return
        _GlobalRemoteKbHook.register(self)

    def _reinstall_kb_hook(self):
        if not IS_WIN or self._closing or self._stop.is_set():
            return
        now = time.perf_counter()
        if now - self._last_hook_reinstall_ts < 2.0:
            return
        self._last_hook_reinstall_ts = now
        self._sync_window_handle()
        _GlobalRemoteKbHook.reinstall(self)

    def _uninstall_kb_hook(self, clear_mods: bool = True):
        _GlobalRemoteKbHook.unregister(self)
        if clear_mods:
            self._held_mods.clear()

    def _release_all_mouse_btns(self):
        if not self._pressed_mouse_btns:
            return
        lx, ly = self._last_mapped_pos
        for btn in list(self._pressed_mouse_btns):
            self._pressed_mouse_btns.discard(btn)
            self._send_input({"type": "up", "btn": btn, "x": lx, "y": ly}, force=True)

    def _reset_remote_input(self):
        """One-click failsafe: clears local held state, reconnects input socket, re-syncs hook & resets student mouse/mods."""
        self._held_mods.clear()
        self._pressed_mouse_btns.clear()
        self._reset_conn_ev.set()
        self._sync_window_handle()
        self._last_hook_reinstall_ts = 0.0
        self._reinstall_kb_hook()
        self._send_input({"type": "reset_all_input"}, force=True)
        self.video_box.setFocus()
        self._temp_status_until = time.perf_counter() + 2.5
        self._vsig.status_msg.emit("已重置学生端鼠标按键与快捷键状态", "#38bdf8")

    def _forward_qt_key(self, event, is_down: bool) -> bool:
        """Cross-platform Qt keyboard forwarder (macOS primary + Windows resilient fallback if WH_KEYBOARD_LL drops)."""
        if not self.control_enabled or self._stop.is_set():
            return False
        vk = 0
        scan = 0
        if IS_WIN:
            try:
                nvk = int(event.nativeVirtualKey())
                if 0 < nvk < 255:
                    vk = nvk
                scan = int(event.nativeScanCode()) & 0xFF
            except Exception:
                pass
        if not vk:
            vk = _qt_key_to_vk(event.key())
        if not (0 < vk < 255):
            return False
        if IS_WIN and scan == 0 and user32 is not None:
            try:
                scan = int(user32.MapVirtualKeyW(vk, 0)) & 0xFF
            except Exception:
                scan = 0
        ext = vk in _EXT_VKS
        if IS_WIN and vk in (_CTRL_VKS | _SHIFT_VKS) and (time.perf_counter() - self._hook_last_ctrl_shift_ts) < 0.08:
            # Already handled by WH_KEYBOARD_LL passthrough -> avoid duplicate event or hook reinstall
            return True
        if vk in _MOD_VKS:
            if is_down:
                if event.isAutoRepeat() or vk in self._held_mods:
                    return True
                self._held_mods.add(vk)
                self._send_input({"type": "key_down", "vk": vk, "scan": scan, "ext": ext})
            else:
                self._held_mods.discard(vk)
                self._send_input({"type": "key_up", "vk": vk, "scan": scan, "ext": ext})
        else:
            if is_down:
                mods = self._current_mods_state(qt_mods=event.modifiers())
                self._send_input({"type": "key_down", "vk": vk, "scan": scan, "ext": ext, "mods": mods})
                if mods.get("ctrl") and vk in (0x43, 0x58):
                    self._clip_fast_poll_until = time.perf_counter() + 1.2
                    self._clip_wake_ev.set()
            else:
                self._send_input({"type": "key_up", "vk": vk, "scan": scan, "ext": ext})
        # If a Windows key reached Qt while window is active, WH_KEYBOARD_LL was detached -> self-heal it!
        if IS_WIN and is_down and self.isActiveWindow():
            QTimer.singleShot(0, self._reinstall_kb_hook)
        return True

    def _on_quality_changed(self, idx: int):
        q_key = ["fast", "hd", "ultra"][idx] if 0 <= idx < 3 else "hd"
        with self._stream_lock:
            self._quality_key = q_key
            self._stream_gen += 1
            old_conn = self._stream_conn
            self._stream_conn = None
        if old_conn:
            try:
                old_conn.close()
            except Exception:
                pass
        if self._reverse_mode and self.on_reverse_toggle:
            try:
                self.on_reverse_toggle(self.student_ip, True, q_key)
            except Exception:
                pass

    def _toggle_demo(self, checked: bool):
        self.demo_casting = checked
        self.demo_btn.setText("停止全班演示" if checked else "投屏给全班看 (30FPS)")
        if self.on_demo_toggle:
            self.on_demo_toggle(self.student_ip, checked)

    def _send_exclusive_keepalive(self):
        if self.control_mode == "exclusive" and not self._stop.is_set():
            self._send_input({"type": "control_keepalive", "mode": "exclusive"}, force=True)

    def _drain_clip_push_queue(self):
        while True:
            try:
                self._clip_push_q.get_nowait()
            except queue.Empty:
                break

    def _enqueue_clip_push(self, payload: dict):
        if not self.control_enabled or self._closing or self._stop.is_set():
            return
        norm = normalize_clip_payload(payload)
        if norm is None:
            return
        self._drain_clip_push_queue()
        try:
            self._clip_push_q.put_nowait((self._clip_session_gen, norm))
        except queue.Full:
            pass
        self._clip_wake_ev.set()

    def _prepare_local_clipboard_payload(self, retries: int = 2) -> dict | None:
        payload, fmap = read_qt_clipboard_payload(retries=retries, return_file_map=True)
        if payload is None:
            return None
        if payload.get("kind") == "files":
            if self.http_srv is None or not self.teacher_ip or not fmap:
                return None
            self.http_srv.register_teacher_clip_transfer(self.student_ip, str(payload["token"]), fmap)
            payload = dict(payload)
            payload["download_base"] = f"http://{self.teacher_ip}:{self.teacher_http_port}/api/clip_file"
        return payload

    def _on_local_clipboard_changed(self):
        """Qt 主线程监听教师剪贴板变化；仅在共同操作/全权控制模式下同步给学生。"""
        if (not self.control_enabled) or self._closing or self._stop.is_set():
            return
        if self._clip_suppress_echo:
            return
        payload = self._prepare_local_clipboard_payload(retries=2)
        if payload is None:
            return
        h = str(payload.get("hash") or "")
        if not h:
            return
        if h == self._last_remote_clip_hash and (time.perf_counter() - self._last_remote_apply_ts) < 1.5:
            return
        self._last_local_clip_hash = h
        self._enqueue_clip_push(payload)

    def _on_clip_sync_tick(self):
        """仅在主动控屏模式下运行：定时续期学生端剪贴板租约并唤醒后台拉取。"""
        if (not self.control_enabled) or self._closing or self._stop.is_set():
            if self._clip_sync_timer.isActive():
                self._clip_sync_timer.stop()
            return
        now = time.perf_counter()
        if now - self._clip_last_lease_ts >= 1.5:
            self._clip_last_lease_ts = now
            self._send_input(
                {"type": "clipboard_lease", "enabled": True, "mode": self.control_mode, "ttl": CLIP_LEASE_TTL_SEC},
                force=True,
            )
        self._clip_wake_ev.set()

    def _apply_remote_clipboard_ui(self, payload: dict, gen: int):
        """Qt 主线程将学生剪贴板写入教师本机；若已切回观看模式或已关闭则直接丢弃。"""
        if (not self.control_enabled) or self._closing or self._stop.is_set():
            return
        if gen != self._clip_session_gen:
            return
        local_roots = None
        raw_pl = payload
        if isinstance(payload, dict) and payload.get("_bundle"):
            local_roots = payload.get("local_roots")
            raw_pl = payload.get("payload")
        norm = normalize_clip_payload(raw_pl)
        if norm is None:
            return
        self._clip_suppress_echo = True
        try:
            written_h = write_qt_clipboard_payload(norm, local_file_roots=local_roots)
        finally:
            self._clip_suppress_echo = False
        if not written_h:
            return
        self._last_remote_clip_hash = written_h
        self._last_local_clip_hash = written_h
        self._last_remote_apply_ts = time.perf_counter()
        now = time.perf_counter()
        if norm["kind"] == "files":
            n_roots = len(norm.get("roots") or [])
            sz_s = format_clip_size(int(norm.get("total_size", 0) or 0))
            self._temp_status_until = now + 3.5
            self._set_status_msg(f"已同步学生剪贴板文件（{n_roots}项，{sz_s}）· 可直接 Ctrl+V 粘贴", "#38bdf8")
        elif now >= self._temp_status_until:
            kind_cn = "图片/截图" if norm["kind"] == "image" else "文字"
            self._temp_status_until = now + 2.2
            self._set_status_msg(f"已同步学生剪贴板（{kind_cn}）· 可直接粘贴", "#38bdf8")

    def _clip_http_post_to_student(self, payload: dict, use_rev: bool) -> int:
        """Send Teacher -> Student clipboard payload via dedicated HTTP connection (never blocks mouse/keyboard socket)."""
        conn = None
        try:
            if use_rev:
                evt = dict(payload)
                evt["type"] = "clipboard_set"
                body = json.dumps(evt, ensure_ascii=False).encode("utf-8")
                conn = http.client.HTTPConnection("127.0.0.1", self.teacher_http_port, timeout=10.0)
                conn.request(
                    "POST",
                    f"/api/rev_input?ip={urllib.parse.quote(self.student_ip)}",
                    body=body,
                    headers={"Content-Type": "application/json", "Connection": "close"},
                )
            else:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                conn = http.client.HTTPConnection(self.student_ip, self.port, timeout=10.0)
                conn.request(
                    "POST",
                    "/clipboard",
                    body=body,
                    headers={"Content-Type": "application/json", "Connection": "close"},
                )
            resp = conn.getresponse()
            resp.read()
            return int(resp.status)
        except Exception:
            return 0
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    def _clip_http_get_from_student(self, use_rev: bool, since_h: str, since_seq: int) -> tuple[int, dict | None]:
        conn = None
        try:
            q_params = urllib.parse.urlencode({"since": since_h, "since_seq": since_seq})
            if use_rev:
                conn = http.client.HTTPConnection("127.0.0.1", self.teacher_http_port, timeout=8.0)
                path = f"/api/rev_clipboard?ip={urllib.parse.quote(self.student_ip)}&{q_params}"
            else:
                conn = http.client.HTTPConnection(self.student_ip, self.port, timeout=8.0)
                path = f"/clipboard?{q_params}"
            conn.request("GET", path, headers={"Connection": "close"})
            resp = conn.getresponse()
            raw = resp.read()
            status = int(resp.status)
            if status != 200 or not raw:
                return status, None
            data = json.loads(raw.decode("utf-8"))
            return status, data if isinstance(data, dict) else None
        except Exception:
            return 0, None
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    def _clip_download_student_files(self, manifest: dict, use_rev: bool, cur_gen: int) -> list[Path] | None:
        tok = str(manifest.get("token") or "").strip()
        if not tok:
            return None
        from_rev = bool(use_rev or manifest.get("via_rev"))

        def _is_ok() -> bool:
            return bool(self.control_enabled and not self._closing and not self._stop.is_set() and cur_gen == self._clip_session_gen)

        def _fetch_entry(entry_id: int, dst: Path) -> bool:
            if not _is_ok():
                return False
            conn = None
            try:
                if from_rev:
                    conn = http.client.HTTPConnection("127.0.0.1", self.teacher_http_port, timeout=20.0)
                    path = (
                        f"/api/rev_clipboard_file?ip={urllib.parse.quote(self.student_ip)}"
                        f"&token={urllib.parse.quote(tok)}&id={int(entry_id)}"
                    )
                else:
                    conn = http.client.HTTPConnection(self.student_ip, self.port, timeout=20.0)
                    path = f"/clipboard_file?token={urllib.parse.quote(tok)}&id={int(entry_id)}"
                conn.request("GET", path, headers={"Connection": "close"})
                resp = conn.getresponse()
                if resp.status != 200:
                    resp.read()
                    return False
                with open(dst, "wb") as fp:
                    while True:
                        if not _is_ok():
                            return False
                        chunk = resp.read(1048576)
                        if not chunk:
                            break
                        fp.write(chunk)
                return True
            except Exception:
                return False
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass

        n_roots = len(manifest.get("roots") or [])
        sz_s = format_clip_size(int(manifest.get("total_size", 0) or 0))
        self._temp_status_until = time.perf_counter() + 8.0
        self._vsig.status_msg.emit(f"正在接收学生剪贴板文件（{n_roots}项，{sz_s}）...", "#fbbf24")
        return download_clip_files(manifest, _fetch_entry, _is_ok, prefix="s2t")

    def _clip_worker(self):
        """Background clipboard sync worker; completely idle whenever control_enabled is False (view mode / closing)."""
        last_poll_ts = 0.0
        last_rev_flag = self._reverse_mode
        while not self._stop.is_set():
            if (not self.control_enabled) or self._closing:
                self._clip_wake_ev.wait(timeout=0.35)
                self._clip_wake_ev.clear()
                continue

            now = time.perf_counter()
            use_rev = bool(self._reverse_mode)
            if use_rev != last_rev_flag:
                last_rev_flag = use_rev
                self._clip_remote_unsupported_until = 0.0
                if self.control_enabled and not self._closing:
                    self._send_input(
                        {"type": "clipboard_lease", "enabled": True, "mode": self.control_mode, "ttl": CLIP_LEASE_TTL_SEC},
                        force=True,
                    )

            # 1) Push pending Teacher -> Student clipboard item first
            item = None
            try:
                item = self._clip_push_q.get_nowait()
            except queue.Empty:
                item = None

            if item is not None:
                item_gen, payload = item
                if (
                    self.control_enabled
                    and not self._closing
                    and item_gen == self._clip_session_gen
                    and now >= self._clip_remote_unsupported_until
                ):
                    for attempt in range(3):
                        if (not self.control_enabled) or self._closing or item_gen != self._clip_session_gen:
                            break
                        st = self._clip_http_post_to_student(payload, use_rev=bool(self._reverse_mode))
                        if st == 200:
                            k = payload.get("kind")
                            if k == "files":
                                n_r = len(payload.get("roots") or [])
                                sz_s = format_clip_size(int(payload.get("total_size", 0) or 0))
                                msg_s = f"已推送剪贴板文件到学生端（{n_r}项，{sz_s}）"
                            else:
                                msg_s = f"已同步剪贴板到学生端（{'图片/截图' if k == 'image' else '文字'}）"
                            t_now = time.perf_counter()
                            if t_now >= self._temp_status_until:
                                self._temp_status_until = t_now + 2.2
                                self._vsig.status_msg.emit(msg_s, "#34C759")
                            break
                        if st == 404:
                            self._clip_remote_unsupported_until = time.perf_counter() + 15.0
                            break
                        if st == 403 and self.control_enabled and not self._closing:
                            self._send_input(
                                {"type": "clipboard_lease", "enabled": True, "mode": self.control_mode, "ttl": CLIP_LEASE_TTL_SEC},
                                force=True,
                            )
                            time.sleep(0.12)
                            continue
                        break

            # 2) Poll Student -> Teacher clipboard when due (120ms burst right after Ctrl+C/X, 350ms steady)
            now = time.perf_counter()
            poll_interval = 0.12 if now < self._clip_fast_poll_until else 0.35
            if (
                self.control_enabled
                and not self._closing
                and now >= self._clip_remote_unsupported_until
                and (now - last_poll_ts) >= poll_interval
            ):
                last_poll_ts = now
                cur_gen = self._clip_session_gen
                st, data = self._clip_http_get_from_student(
                    use_rev=bool(self._reverse_mode),
                    since_h=self._last_remote_clip_hash,
                    since_seq=self._last_remote_clip_seq,
                )
                if st == 404:
                    self._clip_remote_unsupported_until = time.perf_counter() + 15.0
                elif st == 403 and self.control_enabled and not self._closing:
                    self._send_input(
                        {"type": "clipboard_lease", "enabled": True, "mode": self.control_mode, "ttl": CLIP_LEASE_TTL_SEC},
                        force=True,
                    )
                elif st == 200 and isinstance(data, dict) and cur_gen == self._clip_session_gen and self.control_enabled:
                    seq_val = int(data.get("seq", self._last_remote_clip_seq))
                    if data.get("changed"):
                        h_val = str(data.get("hash") or "")
                        self._last_remote_clip_seq = seq_val
                        if self._clip_need_baseline:
                            # First poll on entering control mode records Student's pre-existing clipboard
                            # as baseline so we never overwrite Teacher's clipboard with stale student data!
                            self._last_remote_clip_hash = h_val
                            self._clip_need_baseline = False
                        elif h_val and h_val != self._last_local_clip_hash:
                            self._last_remote_clip_hash = h_val
                            if data.get("kind") == "files":
                                roots = self._clip_download_student_files(data, use_rev=bool(self._reverse_mode), cur_gen=cur_gen)
                                if roots and cur_gen == self._clip_session_gen and self.control_enabled and not self._closing:
                                    self._vsig.remote_clip_received.emit(
                                        {"_bundle": True, "payload": data, "local_roots": [str(p) for p in roots]},
                                        cur_gen,
                                    )
                            else:
                                self._vsig.remote_clip_received.emit(data, cur_gen)
                        else:
                            self._last_remote_clip_hash = h_val
                    else:
                        if self._clip_need_baseline:
                            self._last_remote_clip_seq = seq_val
                            h_val = str(data.get("hash") or "")
                            if h_val:
                                self._last_remote_clip_hash = h_val
                            self._clip_need_baseline = False

            wait_s = 0.08 if time.perf_counter() < self._clip_fast_poll_until else 0.18
            self._clip_wake_ev.wait(timeout=wait_s)
            self._clip_wake_ev.clear()

    def set_control_mode(self, mode: str, notify_student: bool = True, _initial: bool = False):
        if mode not in ("view", "shared", "exclusive"):
            mode = "shared"
        prev_enabled = bool(self.control_enabled)
        self.control_mode = mode
        self.control_enabled = mode != "view"

        # Mode-synced vivid accent top bar (distinct from both dark student apps like JianyingPro/PS and light apps)
        topbar_palettes = {
            "shared": ("#174EA6", "#60A5FA", "#174EA6"),
            "exclusive": ("#9A3412", "#FDBA74", "#9A3412"),
            "view": ("#3730A3", "#A5B4FC", "#3730A3"),
        }
        bg_hex, border_hex, seg_fg = topbar_palettes[mode]
        self.top_bar.setStyleSheet(
            f"QFrame#RemoteTopBar {{ background-color: {bg_hex}; border-bottom: 2px solid {border_hex}; }}"
        )

        idle_qss = (
            "QPushButton { background: transparent; color: rgba(255, 255, 255, 0.80); border: none; border-radius: 6px; "
            "padding: 4px 10px; font-size: 12px; font-weight: 500; }"
            "QPushButton:hover { background: rgba(255, 255, 255, 0.14); color: #FFFFFF; }"
        )
        active_qss = (
            f"QPushButton {{ background: #FFFFFF; color: {seg_fg}; border: none; border-radius: 6px; "
            "padding: 4px 10px; font-size: 12px; font-weight: 700; }"
        )
        self.btn_mode_view.setStyleSheet(active_qss if mode == "view" else idle_qss)
        self.btn_mode_shared.setStyleSheet(active_qss if mode == "shared" else idle_qss)
        self.btn_mode_exclusive.setStyleSheet(active_qss if mode == "exclusive" else idle_qss)

        mode_lbl, mode_col = self._mode_badge_info()
        self.setWindowTitle(f"远程控制 - {self.student_name} ({self.student_ip}) [{mode_lbl}]")
        self._set_status_msg(self._default_status_text(), mode_col)

        if mode == "exclusive":
            if not self._exclusive_keepalive_timer.isActive():
                self._exclusive_keepalive_timer.start()
        else:
            if self._exclusive_keepalive_timer.isActive():
                self._exclusive_keepalive_timer.stop()

        if mode == "view":
            self._clip_session_gen += 1
            if self._clip_sync_timer.isActive():
                self._clip_sync_timer.stop()
            self._drain_clip_push_queue()
            if self.http_srv is not None:
                try:
                    self.http_srv.clear_teacher_clip_transfers(self.student_ip)
                except Exception:
                    pass
            self._clip_need_baseline = True
            self._last_remote_clip_hash = ""
            self._last_remote_clip_seq = -1
            if notify_student or _initial:
                self._send_input({"type": "clipboard_lease", "enabled": False, "mode": "view"}, force=True)
        else:
            entering_control = _initial or (not prev_enabled)
            if entering_control:
                self._clip_session_gen += 1
                self._drain_clip_push_queue()
                self._clip_need_baseline = True
                self._last_remote_clip_hash = ""
                self._last_remote_clip_seq = -1
            self._clip_last_lease_ts = time.perf_counter()
            self._send_input(
                {"type": "clipboard_lease", "enabled": True, "mode": mode, "ttl": CLIP_LEASE_TTL_SEC},
                force=True,
            )
            if _initial:
                # On opening remote control directly in shared/exclusive mode, sync Teacher's current
                # clipboard so Teacher can immediately paste what they copied before clicking Remote Control.
                cur_local = self._prepare_local_clipboard_payload(retries=1)
                if cur_local is not None:
                    self._last_local_clip_hash = str(cur_local.get("hash") or "")
                    self._enqueue_clip_push(cur_local)
            elif not prev_enabled:
                # Returning from view -> control mode: record baseline without leaking anything copied in view mode!
                cur_local = read_qt_clipboard_payload(retries=1)
                self._last_local_clip_hash = str(cur_local.get("hash") or "") if cur_local is not None else ""
            if not self._clip_sync_timer.isActive():
                self._clip_sync_timer.start()
            self._clip_wake_ev.set()

        if notify_student:
            if mode == "view":
                self._release_all_mouse_btns()
                self._held_mods.clear()
                self._send_input({"type": "release_all_mods"}, force=True)
            self._send_input(
                {"type": "control_mode", "mode": mode, "clip_sync": (mode != "view")},
                force=True,
            )
        if mode != "view":
            self.video_box.setFocus()

    def _toggle_ctrl(self, checked: bool):
        self.set_control_mode("shared" if checked else "view")

    def _toggle_audio(self, checked: bool):
        self.audio_enabled = checked
        self.audio_btn.setText("学生声音：已开启" if checked else "学生声音：已静音")
        if checked:
            self._start_audio_player()
        else:
            self._stop_audio_player()

    def _map_pos(self, pos, clamp: bool = False, edge_tol: float = 0.0) -> tuple[float, float] | None:
        r = self.video_box.draw_rect
        if r.width() <= 10 or r.height() <= 10:
            return self._last_mapped_pos if clamp else None
        rx = (pos.x() - r.x()) / float(r.width())
        ry = (pos.y() - r.y()) / float(r.height())
        if clamp:
            rx = max(0.0, min(1.0, rx))
            ry = max(0.0, min(1.0, ry))
            self._last_mapped_pos = (rx, ry)
            return rx, ry
        if -edge_tol <= rx <= 1.0 + edge_tol and -edge_tol <= ry <= 1.0 + edge_tol:
            rx = max(0.0, min(1.0, rx))
            ry = max(0.0, min(1.0, ry))
            self._last_mapped_pos = (rx, ry)
            return rx, ry
        return None

    def _send_input(self, payload: dict, force: bool = False):
        if not self.control_enabled and not force:
            return
        try:
            self._input_q.put_nowait(payload)
        except queue.Full:
            # Never drop critical button-up / key-up / mode events: shed move events first!
            if payload.get("type") == "move":
                return
            dropped = False
            kept = []
            try:
                while True:
                    item = self._input_q.get_nowait()
                    if (not dropped) and item.get("type") == "move":
                        dropped = True
                        continue
                    kept.append(item)
            except queue.Empty:
                pass
            if not dropped and kept:
                kept.pop(0)
            for item in kept:
                try:
                    self._input_q.put_nowait(item)
                except queue.Full:
                    break
            try:
                self._input_q.put_nowait(payload)
            except queue.Full:
                pass

    def _input_worker(self):
        conn: http.client.HTTPConnection | None = None
        conn_rev: bool = False
        pending_next: dict | None = None
        while not self._stop.is_set():
            if pending_next is not None:
                payload = pending_next
                pending_next = None
            else:
                try:
                    payload = self._input_q.get(timeout=0.3)
                except queue.Empty:
                    continue
            if payload.get("type") == "move":
                while True:
                    try:
                        nxt = self._input_q.get_nowait()
                    except queue.Empty:
                        break
                    if nxt.get("type") == "move":
                        payload = nxt
                    else:
                        pending_next = nxt
                        break
            body = json.dumps(payload).encode("utf-8")
            for _ in range(2):
                want_rev = self._reverse_mode
                if self._reset_conn_ev.is_set():
                    self._reset_conn_ev.clear()
                    if conn is not None:
                        try:
                            conn.close()
                        except Exception:
                            pass
                        conn = None
                if conn is not None and conn_rev != want_rev:
                    try:
                        conn.close()
                    except Exception:
                        pass
                    conn = None
                try:
                    if conn is None:
                        if want_rev:
                            conn = http.client.HTTPConnection("127.0.0.1", self.teacher_http_port, timeout=1.5)
                        else:
                            conn = http.client.HTTPConnection(self.student_ip, self.port, timeout=0.6)
                        conn_rev = want_rev
                        conn.connect()
                        if conn.sock:
                            conn.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    path = f"/api/rev_input?ip={urllib.parse.quote(self.student_ip)}" if want_rev else "/input"
                    conn.request(
                        "POST",
                        path,
                        body=body,
                        headers={"Content-Type": "application/json", "Connection": "keep-alive"},
                    )
                    r = conn.getresponse()
                    r.read()
                    if r.status != 200:
                        try:
                            conn.close()
                        except Exception:
                            pass
                        conn = None
                        continue
                    stage_hdr = (r.getheader("X-SendInput-Stage") or "").strip().lower()
                    if stage_hdr == "postmsg" and payload.get("type") in ("down", "key_down"):
                        now_p = time.perf_counter()
                        if now_p - self._last_postmsg_hint_ts > 30.0:
                            self._last_postmsg_hint_ts = now_p
                            self._temp_status_until = now_p + 5.0
                            fg_exe = urllib.parse.unquote((r.getheader("X-Fg-Exe") or "").strip())
                            self._vsig.status_msg.emit(
                                f"兼容操控：{fg_exe or '系统窗口'} 底层模拟受安全软件限制，已自动切换窗口消息模式（将学生端加入360白名单可恢复原生操控）",
                                "#38bdf8",
                            )
                    elif r.getheader("X-SendInput") == "0" and payload.get("type") in ("down", "key_down"):
                        # Recycle keep-alive socket so next input gets a fresh student worker thread
                        try:
                            conn.close()
                        except Exception:
                            pass
                        conn = None
                        now_u = time.perf_counter()
                        if now_u - self._last_uipi_warn_ts > 4.0:
                            self._last_uipi_warn_ts = now_u
                            self._temp_status_until = now_u + 6.0
                            err_s = (r.getheader("X-SendInput-Err") or "").strip()
                            fg_exe = urllib.parse.unquote((r.getheader("X-Fg-Exe") or "").strip())
                            fg_il = (r.getheader("X-Fg-IL") or "").strip()
                            self_il = (r.getheader("X-Self-IL") or "").strip()
                            self_adm_hdr = (r.getheader("X-Self-Admin") or "").strip()
                            desk = urllib.parse.unquote((r.getheader("X-Desk") or "").strip())
                            if self_adm_hdr == "0":
                                self._vsig.student_admin_state.emit(False)
                            if stage_hdr == "uipi_secure_desktop":
                                msg = f"当前为 Windows 安全桌面/UAC 确认框（{fg_exe or 'UAC'}），系统禁止远程越权，请让学生手动点确认"
                            elif stage_hdr == "uipi_il_mismatch" and self_adm_hdr == "0":
                                msg = f"无法操控安装/高权界面（{fg_exe or '安装程序'}）：学生端当前为标准权限，请点上方「提升高权限」让学生点一次「是」"
                            elif stage_hdr == "uipi_il_mismatch":
                                msg = f"前台程序（{fg_exe or '?'} [{fg_il or '?'}]）权限高于学生端 [{self_il or '?'}]，需学生本地点击确认"
                            elif fg_exe or err_s or fg_il:
                                msg = f"提示：学生端输入受限（前台:{fg_exe or '?'} [{fg_il or '?'}]，学生端[{self_il or '?'}]，err={err_s or '0'}）"
                            else:
                                msg = "提示：学生端当前前台窗口权限较高（UIPI拦截），请确认学生端以管理员运行"
                            try:
                                sys.stderr.write(
                                    f"[RemoteControl] SendInput=0 ip={self.student_ip} evt={payload.get('type')} "
                                    f"stage={stage_hdr} fg={fg_exe} fg_il={fg_il} self_il={self_il} err={err_s} desk={desk}\n"
                                )
                            except Exception:
                                pass
                            self._vsig.status_msg.emit(msg, "#fbbf24")
                    break
                except Exception:
                    if conn:
                        try:
                            conn.close()
                        except Exception:
                            pass
                        conn = None
        if conn:
            try:
                conn.close()
            except Exception:
                pass

    def eventFilter(self, obj, event):
        if self.control_enabled:
            etype = event.type()
            if obj is self.video_box:
                if etype == QEvent.Type.MouseMove:
                    dragging = bool(event.buttons() != Qt.NoButton) or bool(self._pressed_mouse_btns)
                    now = time.perf_counter()
                    min_dt = 0.006 if dragging else 0.008
                    if now - self._last_move_ts > min_dt:
                        p = self._map_pos(event.position(), clamp=dragging)
                        if p:
                            self._last_move_ts = now
                            self._send_input({"type": "move", "x": p[0], "y": p[1]})
                elif etype in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick):
                    if not self.video_box.hasFocus():
                        self.video_box.setFocus()
                    if not self._my_hwnd or not self._win_visible:
                        self._win_visible = True
                        self._sync_window_handle()
                    p = self._map_pos(event.position(), clamp=False, edge_tol=0.015)
                    if p:
                        btn = "right" if event.button() == Qt.RightButton else ("middle" if event.button() == Qt.MiddleButton else "left")
                        self._pressed_mouse_btns.add(btn)
                        mods = self._current_mods_state(qt_mods=event.modifiers())
                        self._send_input({"type": "down", "btn": btn, "x": p[0], "y": p[1], "mods": mods})
                elif etype == QEvent.Type.MouseButtonRelease:
                    btn = "right" if event.button() == Qt.RightButton else ("middle" if event.button() == Qt.MiddleButton else "left")
                    was_pressed = btn in self._pressed_mouse_btns
                    self._pressed_mouse_btns.discard(btn)
                    # Always clamp release position so dragging onto letterbox/window edge NEVER leaves student mouse stuck down!
                    p = self._map_pos(event.position(), clamp=True)
                    if p and (was_pressed or self._map_pos(event.position(), clamp=False) is not None):
                        self._send_input({"type": "up", "btn": btn, "x": p[0], "y": p[1]})
                elif etype == QEvent.Type.Wheel:
                    dy = int(event.angleDelta().y())
                    dx = int(event.angleDelta().x())
                    if dy != 0 or dx != 0:
                        mods = self._current_mods_state(qt_mods=event.modifiers())
                        self._send_input({"type": "wheel", "delta": dy, "hdelta": dx, "mods": mods})
            if obj in (self, self.video_box):
                if etype == QEvent.Type.ShortcutOverride:
                    # Prevent QDialog/Qt from consuming Esc, Tab, Space, Enter, Ctrl+B/Z/C/V locally
                    event.accept()
                    return True
                elif etype == QEvent.Type.KeyPress:
                    if self._forward_qt_key(event, True):
                        event.accept()
                        return True
                elif etype == QEvent.Type.KeyRelease:
                    if self._forward_qt_key(event, False):
                        event.accept()
                        return True
        return super().eventFilter(obj, event)

    def keyPressEvent(self, event):
        if self.control_enabled:
            if self._forward_qt_key(event, True):
                event.accept()
                return
            if event.key() == Qt.Key_Escape:
                # Never accidentally close remote control dialog when pressing Esc for JianyingPro/editors!
                event.accept()
                return
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event):
        if self.control_enabled:
            if self._forward_qt_key(event, False):
                event.accept()
                return
        super().keyReleaseEvent(event)

    def showEvent(self, event):
        super().showEvent(event)
        self._win_visible = True
        self._sync_window_handle()
        self._install_kb_hook()
        self.video_box.setFocus()

    def hideEvent(self, event):
        self._win_visible = False
        self._held_mods.clear()
        self._release_all_mouse_btns()
        super().hideEvent(event)

    def changeEvent(self, event):
        if event.type() == QEvent.Type.ActivationChange:
            if self.isActiveWindow():
                self._sync_window_handle()
                self._install_kb_hook()
                self.video_box.setFocus()
            else:
                self._held_mods.clear()
                self._release_all_mouse_btns()
                if self.control_enabled:
                    self._send_input({"type": "release_all_mods"}, force=True)
        super().changeEvent(event)

    def _cleanup_resources(self):
        """Idempotent teardown called from closeEvent, done, reject, and accept (prevents leaked hooks/threads)."""
        if self._cleaned_up:
            return
        self._cleaned_up = True
        self._closing = True
        self._win_visible = False
        self.control_enabled = False
        self._clip_session_gen += 1
        if getattr(self, "_clip_connected_signal", False):
            self._clip_connected_signal = False
            try:
                cb_inst = QApplication.clipboard()
                if cb_inst is not None:
                    cb_inst.dataChanged.disconnect(self._on_local_clipboard_changed)
            except Exception:
                pass
        if hasattr(self, "_clip_sync_timer"):
            self._clip_sync_timer.stop()
        if hasattr(self, "_clip_push_q"):
            self._drain_clip_push_queue()
        if getattr(self, "http_srv", None) is not None:
            try:
                self.http_srv.clear_teacher_clip_transfers(self.student_ip)
            except Exception:
                pass
        if hasattr(self, "_clip_wake_ev"):
            self._clip_wake_ev.set()
        self._uninstall_kb_hook()
        if hasattr(self, "_exclusive_keepalive_timer"):
            self._exclusive_keepalive_timer.stop()
        if self.demo_casting and self.on_demo_toggle:
            self.demo_casting = False
            self.on_demo_toggle(self.student_ip, False)
        self._release_all_mouse_btns()
        self._send_input({"type": "clipboard_lease", "enabled": False, "mode": "none"}, force=True)
        self._send_input({"type": "release_all_mods"}, force=True)
        self._send_input({"type": "control_mode", "mode": "shared", "clip_sync": False}, force=True)
        # Allow up to 220ms for the unlock/release commands to flush over the active input socket before closing
        t_flush = time.perf_counter() + 0.22
        while not self._input_q.empty() and time.perf_counter() < t_flush:
            time.sleep(0.01)
        if self._reverse_mode and self.on_reverse_toggle:
            try:
                self.on_reverse_toggle(self.student_ip, False, "")
            except Exception:
                pass
        self._stop.set()
        if hasattr(self, "_clip_wake_ev"):
            self._clip_wake_ev.set()
        with self._stream_lock:
            old_conn = self._stream_conn
            self._stream_conn = None
        if old_conn:
            try:
                old_conn.close()
            except Exception:
                pass
        self._stop_audio_player()

    def done(self, result: int):
        self._cleanup_resources()
        super().done(result)

    def closeEvent(self, event):
        self._cleanup_resources()
        super().closeEvent(event)
