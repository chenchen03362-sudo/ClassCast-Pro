import base64
import collections
import ctypes
import http.client
import io
import json
import math
import os
import queue
import random
import re
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
import zlib
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import mss
import numpy as np
from PIL import Image, ImageDraw, ImageGrab
from PySide6.QtCore import QAbstractNativeEventFilter, QEasingCurve, QPoint, QPointF, QPropertyAnimation, QRect, QRectF, QSize, Qt, QThread, QTimer, Signal, QObject

# Bypass Windows system proxy (e.g. Clash Verge) for all LAN HTTP traffic!
urllib.request.install_opener(urllib.request.build_opener(urllib.request.ProxyHandler({})))
from PySide6.QtGui import QAction, QColor, QCursor, QFont, QGuiApplication, QIcon, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap, QPolygonF, QTransform
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGraphicsDropShadowEffect,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLayout,
    QLineEdit,
    QListWidget,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QSystemTrayIcon,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from common.chat_store import ChatHistoryStore
from common.clipboard_sync import (
    CLIP_LEASE_TTL_SEC,
    MAX_CLIP_IMAGE_B64_LEN,
    MAX_CLIP_REV_FILES_BYTES,
    download_clip_files,
    normalize_clip_payload,
    read_qt_clipboard_payload,
    write_qt_clipboard_payload,
)
from common.flip_card import FlipCardWidget
from common.platform_utils import (
    IS_MAC,
    IS_WIN,
    SUBPROCESS_FLAGS,
    WinWaveOutPlayer,
    acquire_single_instance,
    detect_is_laptop_os,
    detect_is_wifi_os,
    exec_input_event_mac,
    find_ffmpeg_bin,
    find_mpv_bin,
    get_mac_screen_size,
    get_os_config_dir,
    list_avfoundation_screens,
    open_path_in_os,
)
from common.protocol import (
    APP_VERSION,
    GROUP_PALETTE,
    MulticastControlListener,
    channel_to_multicast_ip,
    detect_lan_ip,
    get_app_root,
    load_config,
    normalize_mac,
    resolve_mac_via_arp,
    save_config,
)
from common.win_integration import (
    STUDENT_BOOT_TASK_NAME,
    STUDENT_TASK_NAME,
    get_app_icon_path,
    is_admin,
    is_autostart_registered,
    is_student_interactive_alive,
    is_student_maintenance_active,
    load_student_boot_config,
    register_autostart_task,
    register_desktop_boot_task,
    relaunch_as_admin,
    remove_legacy_run_key,
    save_student_boot_config,
    sync_student_power_tasks,
    touch_student_interactive_alive,
    write_student_maintenance_flag,
)

WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14
WM_KEYDOWN = 0x0100
WM_SYSKEYDOWN = 0x0104
LLKHF_ALTDOWN = 0x0020
LLKHF_INJECTED = 0x0010
LLKHF_LOWER_IL_INJECTED = 0x00000002
LLMHF_INJECTED = 0x00000001
LLMHF_LOWER_IL_INJECTED = 0x00000002
HWND_TOPMOST = -1
HWND_NOTOPMOST = -2
SWP_NOMOVE = 0x0002
SWP_NOSIZE = 0x0001
SWP_SHOWWINDOW = 0x0040
SWP_NOACTIVATE = 0x0010

user32 = None
kernel32 = None
advapi32 = None
if IS_WIN:
    import ctypes.wintypes as wt

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)

    class _SID_AND_ATTRIBUTES(ctypes.Structure):
        _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", wt.DWORD)]

    class _TOKEN_MANDATORY_LABEL(ctypes.Structure):
        _fields_ = [("Label", _SID_AND_ATTRIBUTES)]

    class _GUITHREADINFO(ctypes.Structure):
        _fields_ = [
            ("cbSize", wt.DWORD),
            ("flags", wt.DWORD),
            ("hwndActive", wt.HWND),
            ("hwndFocus", wt.HWND),
            ("hwndCapture", wt.HWND),
            ("hwndMenuOwner", wt.HWND),
            ("hwndMoveSize", wt.HWND),
            ("hwndCaret", wt.HWND),
            ("rcCaret", wt.RECT),
        ]

    class _KBDLLHOOKSTRUCT(ctypes.Structure):
        _fields_ = [
            ("vkCode", wt.DWORD),
            ("scanCode", wt.DWORD),
            ("flags", wt.DWORD),
            ("time", wt.DWORD),
            ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
        ]

    class _MSLLHOOKSTRUCT(ctypes.Structure):
        _fields_ = [
            ("pt", wt.POINT),
            ("mouseData", wt.DWORD),
            ("flags", wt.DWORD),
            ("time", wt.DWORD),
            ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
        ]

    class _MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", wt.LONG),
            ("dy", wt.LONG),
            ("mouseData", wt.DWORD),
            ("dwFlags", wt.DWORD),
            ("time", wt.DWORD),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

    class _KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wt.WORD),
            ("wScan", wt.WORD),
            ("dwFlags", wt.DWORD),
            ("time", wt.DWORD),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

    class _HARDWAREINPUT(ctypes.Structure):
        _fields_ = [
            ("uMsg", wt.DWORD),
            ("wParamL", wt.WORD),
            ("wParamH", wt.WORD),
        ]

    class _INPUT_UNION(ctypes.Union):
        _fields_ = [
            ("mi", _MOUSEINPUT),
            ("ki", _KEYBDINPUT),
            ("hi", _HARDWAREINPUT),
        ]

    class _INPUT(ctypes.Structure):
        _fields_ = [
            ("type", wt.DWORD),
            ("ii", _INPUT_UNION),
        ]

    _HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_longlong, ctypes.c_int, wt.WPARAM, wt.LPARAM)
    _WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

    user32.SetWindowsHookExW.argtypes = [ctypes.c_int, _HOOKPROC, wt.HINSTANCE, wt.DWORD]
    user32.SetWindowsHookExW.restype = wt.HHOOK
    user32.CallNextHookEx.argtypes = [wt.HHOOK, ctypes.c_int, wt.WPARAM, wt.LPARAM]
    user32.CallNextHookEx.restype = ctypes.c_longlong
    user32.UnhookWindowsHookEx.argtypes = [wt.HHOOK]
    user32.UnhookWindowsHookEx.restype = wt.BOOL
    user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    user32.GetAsyncKeyState.restype = ctypes.c_short
    user32.GetKeyState.argtypes = [ctypes.c_int]
    user32.GetKeyState.restype = ctypes.c_short
    user32.SendInput.argtypes = [wt.UINT, ctypes.POINTER(_INPUT), ctypes.c_int]
    user32.SendInput.restype = wt.UINT
    user32.MapVirtualKeyW.argtypes = [wt.UINT, wt.UINT]
    user32.MapVirtualKeyW.restype = wt.UINT
    user32.MapVirtualKeyExW.argtypes = [wt.UINT, wt.UINT, wt.HKL]
    user32.MapVirtualKeyExW.restype = wt.UINT
    user32.GetKeyboardLayout.argtypes = [wt.DWORD]
    user32.GetKeyboardLayout.restype = wt.HKL
    user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
    user32.SetCursorPos.restype = wt.BOOL
    user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    user32.GetSystemMetrics.restype = ctypes.c_int
    user32.GetForegroundWindow.restype = wt.HWND
    user32.SetForegroundWindow.argtypes = [wt.HWND]
    user32.SetForegroundWindow.restype = wt.BOOL
    user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wt.BOOL
    user32.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint]
    user32.SetWindowPos.restype = wt.BOOL
    user32.IsIconic.argtypes = [wt.HWND]
    user32.IsIconic.restype = wt.BOOL
    user32.IsWindowVisible.argtypes = [wt.HWND]
    user32.IsWindowVisible.restype = wt.BOOL
    user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
    user32.GetWindowThreadProcessId.restype = wt.DWORD
    user32.AttachThreadInput.argtypes = [wt.DWORD, wt.DWORD, wt.BOOL]
    user32.AttachThreadInput.restype = wt.BOOL
    user32.BringWindowToTop.argtypes = [wt.HWND]
    user32.BringWindowToTop.restype = wt.BOOL
    kernel32.GetCurrentThreadId.restype = wt.DWORD
    try:
        user32.OpenInputDesktop.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
        user32.OpenInputDesktop.restype = wt.HANDLE
        user32.GetThreadDesktop.argtypes = [wt.DWORD]
        user32.GetThreadDesktop.restype = wt.HANDLE
        user32.SetThreadDesktop.argtypes = [wt.HANDLE]
        user32.SetThreadDesktop.restype = wt.BOOL
        user32.CloseDesktop.argtypes = [wt.HANDLE]
        user32.CloseDesktop.restype = wt.BOOL
        user32.GetUserObjectInformationW.argtypes = [wt.HANDLE, ctypes.c_int, ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD)]
        user32.GetUserObjectInformationW.restype = wt.BOOL
        user32.WindowFromPoint.argtypes = [wt.POINT]
        user32.WindowFromPoint.restype = wt.HWND
        user32.GetAncestor.argtypes = [wt.HWND, wt.UINT]
        user32.GetAncestor.restype = wt.HWND
        user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int
        user32.AllowSetForegroundWindow.argtypes = [wt.DWORD]
        user32.AllowSetForegroundWindow.restype = wt.BOOL
        user32.SwitchToThisWindow.argtypes = [wt.HWND, wt.BOOL]
        user32.SwitchToThisWindow.restype = None
        user32.mouse_event.argtypes = [wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, ctypes.c_size_t]
        user32.mouse_event.restype = None
        user32.keybd_event.argtypes = [ctypes.c_ubyte, ctypes.c_ubyte, wt.DWORD, ctypes.c_size_t]
        user32.keybd_event.restype = None
        user32.BlockInput.argtypes = [wt.BOOL]
        user32.BlockInput.restype = wt.BOOL
        user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
        user32.PostMessageW.restype = wt.BOOL
        user32.SendMessageTimeoutW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM, wt.UINT, wt.UINT, ctypes.POINTER(ctypes.c_size_t)]
        user32.SendMessageTimeoutW.restype = ctypes.c_size_t
        user32.ScreenToClient.argtypes = [wt.HWND, ctypes.POINTER(wt.POINT)]
        user32.ScreenToClient.restype = wt.BOOL
        user32.ChildWindowFromPointEx.argtypes = [wt.HWND, wt.POINT, wt.UINT]
        user32.ChildWindowFromPointEx.restype = wt.HWND
        user32.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
        user32.GetClassNameW.restype = ctypes.c_int
        user32.IsZoomed.argtypes = [wt.HWND]
        user32.IsZoomed.restype = wt.BOOL
        user32.GetDoubleClickTime.argtypes = []
        user32.GetDoubleClickTime.restype = wt.UINT
        user32.GetCursorPos.argtypes = [ctypes.POINTER(wt.POINT)]
        user32.GetCursorPos.restype = wt.BOOL
        user32.GetGUIThreadInfo.argtypes = [wt.DWORD, ctypes.POINTER(_GUITHREADINFO)]
        user32.GetGUIThreadInfo.restype = wt.BOOL
        kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
        kernel32.OpenProcess.restype = wt.HANDLE
        kernel32.CloseHandle.argtypes = [wt.HANDLE]
        kernel32.CloseHandle.restype = wt.BOOL
        kernel32.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
        kernel32.QueryFullProcessImageNameW.restype = wt.BOOL
        kernel32.ProcessIdToSessionId.argtypes = [wt.DWORD, ctypes.POINTER(wt.DWORD)]
        kernel32.ProcessIdToSessionId.restype = wt.BOOL
        advapi32.OpenProcessToken.argtypes = [wt.HANDLE, wt.DWORD, ctypes.POINTER(wt.HANDLE)]
        advapi32.OpenProcessToken.restype = wt.BOOL
        advapi32.GetTokenInformation.argtypes = [wt.HANDLE, ctypes.c_int, ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD)]
        advapi32.GetTokenInformation.restype = wt.BOOL
        advapi32.GetSidSubAuthorityCount.argtypes = [ctypes.c_void_p]
        advapi32.GetSidSubAuthorityCount.restype = ctypes.POINTER(ctypes.c_ubyte)
        advapi32.GetSidSubAuthority.argtypes = [ctypes.c_void_p, wt.DWORD]
        advapi32.GetSidSubAuthority.restype = ctypes.POINTER(wt.DWORD)
    except Exception:
        pass


def _bring_dialog_to_front(widget: QWidget) -> None:
    """Reliably surface & focus a student popup above all windows WITHOUT leaving it permanently topmost
    (permanent WS_EX_TOPMOST traps native Windows QFileDialog/QMessageBox behind the parent dialog!).
    """
    widget.showNormal()
    widget.show()
    widget.raise_()
    widget.activateWindow()
    if IS_WIN and user32 is not None:
        try:
            hwnd = int(widget.winId())
            fg = user32.GetForegroundWindow()
            cur_tid = kernel32.GetCurrentThreadId()
            fg_tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
            attached = False
            if fg_tid and fg_tid != cur_tid:
                attached = bool(user32.AttachThreadInput(fg_tid, cur_tid, True))
            try:
                user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW)
                user32.SetWindowPos(hwnd, HWND_NOTOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW)
                user32.BringWindowToTop(hwnd)
                user32.SetForegroundWindow(hwnd)
            finally:
                if attached:
                    user32.AttachThreadInput(fg_tid, cur_tid, False)
        except Exception:
            pass


def _find_window_by_pid(pid: int) -> int:
    if not IS_WIN or user32 is None:
        return 0
    found = [0]

    def _cb(hwnd, _lp):
        if user32.IsWindowVisible(hwnd):
            wpid = wt.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(wpid))
            if wpid.value == pid:
                found[0] = int(hwnd)
                return False
        return True

    try:
        user32.EnumWindows(_WNDENUMPROC(_cb), 0)
    except Exception:
        pass
    return found[0]


def _get_mpv_conf_root() -> Path:
    try:
        return get_os_config_dir()
    except Exception:
        return get_app_root()


def find_mpv() -> Path:
    found = find_mpv_bin(get_app_root())
    if found is not None:
        return found
    return get_app_root() / "mpv" / ("mpv.exe" if IS_WIN else "mpv")


def find_ffmpeg() -> Path:
    found = find_ffmpeg_bin(get_app_root())
    if found is not None:
        return found
    return get_app_root() / "bin" / ("ffmpeg.exe" if IS_WIN else "ffmpeg")


class StudentNvencStreamer:
    """Ultra-low-latency 60FPS H.264 (+ optional AAC) streamer with multi-clarity presets & GPU/CPU auto-fallback."""

    PRESETS = {
        "fast":  {"scale": "1280:720", "fps": 60, "bv": "5M",  "maxr": "6M",  "buf": "500k"},
        "hd":    {"scale": "",         "fps": 60, "bv": "10M", "maxr": "12M", "buf": "800k"},
        "ultra": {"scale": "",         "fps": 60, "bv": "16M", "maxr": "18M", "buf": "1200k"},
    }

    def __init__(self, include_audio: bool = True):
        self.include_audio = include_audio
        self._lock = threading.Lock()
        self._clients: set = set()
        self._proc: subprocess.Popen | None = None
        self._audio_stop = threading.Event()
        self._idle_timer: threading.Timer | None = None
        self.detected_profile: str | None = None
        self.current_quality: str = "hd"
        self._cached_audio: tuple[bool, int, int, int, int] | None = None
        # Pre-warm encoder + WASAPI detection at boot so double-click remote control opens in <0.5s!
        if include_audio:
            threading.Thread(target=self._prewarm, daemon=True).start()

    def _prewarm(self):
        try:
            ff = find_ffmpeg()
            if ff.exists():
                self._detect_profile(ff)
            # Do NOT call _detect_audio() (PyAudio.terminate()) at boot: Pa_Terminate() is process-global
            # and would kill any concurrent StudentPcmHub WASAPI stream!
        except Exception:
            pass

    def _detect_audio(self) -> tuple[bool, int, int, int, int]:
        if self._cached_audio is not None:
            return self._cached_audio
        rate, ch, out_ch, lb_idx = 48000, 2, 2, -1
        has_audio = False
        try:
            import pyaudiowpatch as pyaudio
            p = pyaudio.PyAudio()
            wasapi = p.get_host_api_info_by_type(pyaudio.paWASAPI)
            default_spk = p.get_device_info_by_index(wasapi["defaultOutputDevice"])
            lb = None
            for dev in p.get_loopback_device_info_generator():
                if default_spk["name"] in dev["name"]:
                    lb = dev
                    break
            if lb is None:
                for dev in p.get_loopback_device_info_generator():
                    lb = dev
                    break
            if lb is not None:
                rate = int(lb["defaultSampleRate"])
                ch = int(lb["maxInputChannels"])
                out_ch = 2 if ch >= 2 else 1
                lb_idx = int(lb["index"])
                has_audio = True
            p.terminate()
        except Exception:
            has_audio = False
        self._cached_audio = (has_audio, rate, ch, out_ch, lb_idx)
        return self._cached_audio

    def add_client(self, q, quality: str = "hd") -> bool:
        qual = quality if quality in self.PRESETS else "hd"
        with self._lock:
            if self._idle_timer:
                self._idle_timer.cancel()
                self._idle_timer = None
            need_restart = (qual != self.current_quality) and (self._proc is not None and self._proc.poll() is None)
            self.current_quality = qual
            self._clients.add(q)
            if need_restart:
                self._stop_locked()
            if self._proc is None or self._proc.poll() is not None:
                return self._start_locked(qual)
            return True

    def remove_client(self, q) -> None:
        with self._lock:
            self._clients.discard(q)
            if not self._clients and self._idle_timer is None:
                self._idle_timer = threading.Timer(2.0, self._stop_if_idle)
                self._idle_timer.daemon = True
                self._idle_timer.start()

    def _stop_if_idle(self) -> None:
        with self._lock:
            if not self._clients:
                self._stop_locked()

    def _detect_profile(self, ff: Path) -> str:
        if self.detected_profile:
            return self.detected_profile
        cf = SUBPROCESS_FLAGS
        if IS_MAC:
            screens = list_avfoundation_screens(str(ff))
            avf_idx = screens[0][0] if screens else 0
            mac_tests = [
                ("avf_vt", [str(ff), "-hide_banner", "-loglevel", "error", "-t", "0.2", "-f", "avfoundation", "-framerate", "30", "-pixel_format", "uyvy422", "-i", f"{avf_idx}:none", "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2,format=yuv420p", "-c:v", "h264_videotoolbox", "-allow_sw", "1", "-f", "null", "-"]),
            ]
            for name, cmd in mac_tests:
                try:
                    r = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=4.0, creationflags=cf)
                    if r.returncode == 0:
                        self.detected_profile = name
                        return name
                except Exception:
                    continue
            self.detected_profile = "avf_x264"
            return self.detected_profile
        tests = [
            ("dda_nvenc", [str(ff), "-hide_banner", "-loglevel", "error", "-t", "0.2", "-filter_complex", "ddagrab=output_idx=0:framerate=30", "-c:v", "h264_nvenc", "-preset", "p1", "-tune", "ull", "-zerolatency", "1", "-f", "null", "-"]),
            ("dda_nvenc_nv12", [str(ff), "-hide_banner", "-loglevel", "error", "-t", "0.2", "-filter_complex", "ddagrab=output_idx=0:framerate=30,hwdownload,format=bgra,format=nv12", "-c:v", "h264_nvenc", "-preset", "p1", "-tune", "ull", "-zerolatency", "1", "-f", "null", "-"]),
            ("dda_amf", [str(ff), "-hide_banner", "-loglevel", "error", "-t", "0.2", "-filter_complex", "ddagrab=output_idx=0:framerate=30,hwdownload,format=bgra,format=nv12", "-c:v", "h264_amf", "-f", "null", "-"]),
            ("dda_qsv", [str(ff), "-hide_banner", "-loglevel", "error", "-t", "0.2", "-filter_complex", "ddagrab=output_idx=0:framerate=30,hwdownload,format=bgra,format=nv12", "-c:v", "h264_qsv", "-f", "null", "-"]),
            ("dda_x264", [str(ff), "-hide_banner", "-loglevel", "error", "-t", "0.2", "-filter_complex", "ddagrab=output_idx=0:framerate=30,hwdownload,format=bgra,format=yuv420p", "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency", "-f", "null", "-"]),
        ]
        for name, cmd in tests:
            try:
                r = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=4.0, creationflags=cf)
                if r.returncode == 0:
                    self.detected_profile = name
                    return name
            except Exception:
                continue
        self.detected_profile = "gdi_x264"
        return self.detected_profile

    def _start_locked(self, quality: str = "hd") -> bool:
        ff = find_ffmpeg()
        if not ff.exists():
            return False
        self._audio_stop.clear()
        p_cfg = self.PRESETS.get(quality, self.PRESETS["hd"])
        scale_f = f",scale={p_cfg['scale']}:flags=fast_bilinear" if p_cfg["scale"] else ""
        fps_s = str(p_cfg["fps"])
        bv, maxr, buf = p_cfg["bv"], p_cfg["maxr"], p_cfg["buf"]

        if self.include_audio:
            has_audio, rate, ch, out_ch, lb_idx = self._detect_audio()
        else:
            has_audio, rate, ch, out_ch, lb_idx = False, 48000, 2, 2, -1

        prof = self._detect_profile(ff)
        cmd = [str(ff), "-hide_banner", "-loglevel", "error", "-fflags", "+nobuffer", "-flags", "+low_delay"]
        if has_audio:
            cmd += ["-f", "s16le", "-ar", str(rate), "-ac", str(out_ch), "-i", "pipe:0"]

        if prof in ("avf_vt", "avf_x264"):
            screens = list_avfoundation_screens(str(ff))
            avf_idx = screens[0][0] if screens else 0
            cmd += ["-f", "avfoundation", "-capture_cursor", "1", "-framerate", fps_s, "-pixel_format", "uyvy422", "-i", f"{avf_idx}:none"]
            v_in = "1:v" if has_audio else "0:v"
            s_expr = f"scale={p_cfg['scale']}:flags=fast_bilinear" if p_cfg["scale"] else "scale=trunc(iw/2)*2:trunc(ih/2)*2:flags=fast_bilinear"
            cmd += ["-filter_complex", f"[{v_in}]{s_expr},format=yuv420p[vout]", "-map", "[vout]"]
            if has_audio:
                cmd += ["-map", "0:a"]
            if prof == "avf_vt":
                cmd += [
                    "-fps_mode", "cfr", "-r", fps_s,
                    "-c:v", "h264_videotoolbox", "-realtime", "1", "-allow_sw", "1",
                    "-b:v", bv, "-maxrate", maxr, "-bufsize", buf, "-g", "30", "-bf", "0", "-profile:v", "baseline",
                ]
            else:
                cmd += [
                    "-fps_mode", "cfr", "-r", fps_s,
                    "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency",
                    "-x264-params", "sliced-threads=1:ref=1:repeat-headers=1:annexb=1:keyint=15:min-keyint=15:scenecut=0:rc-lookahead=0:sync-lookahead=0:bframes=0",
                    "-b:v", bv, "-maxrate", maxr, "-bufsize", buf, "-g", "15", "-bf", "0", "-threads", "4",
                ]
        elif prof in ("dda_nvenc", "dda_nvenc_nv12"):
            vf = f"ddagrab=output_idx=0:framerate={fps_s}:draw_mouse=1"
            if prof == "dda_nvenc_nv12" or p_cfg["scale"]:
                vf += f",hwdownload,format=bgra{scale_f},format=nv12"
            cmd += ["-filter_complex", f"{vf}[vout]", "-map", "[vout]"]
            if has_audio:
                cmd += ["-map", "0:a"]
            cmd += [
                "-fps_mode", "cfr", "-r", fps_s,
                "-c:v", "h264_nvenc", "-preset", "p1", "-tune", "ull", "-zerolatency", "1",
                "-rc-lookahead", "0", "-spatial-aq", "0", "-temporal-aq", "0",
                "-rc", "cbr", "-b:v", bv, "-maxrate", maxr, "-bufsize", buf,
                "-g", "30", "-bf", "0", "-forced-idr", "1", "-profile:v", "baseline",
            ]
        elif prof == "dda_amf":
            cmd += [
                "-filter_complex", f"ddagrab=output_idx=0:framerate={fps_s}:draw_mouse=1,hwdownload,format=bgra{scale_f},format=nv12[vout]",
                "-map", "[vout]",
            ]
            if has_audio:
                cmd += ["-map", "0:a"]
            cmd += [
                "-fps_mode", "cfr", "-r", fps_s,
                "-c:v", "h264_amf", "-usage", "ultralowlatency", "-quality", "speed",
                "-rc", "cbr", "-b:v", bv, "-maxrate", maxr, "-bufsize", buf, "-g", "30",
            ]
        elif prof == "dda_qsv":
            cmd += [
                "-filter_complex", f"ddagrab=output_idx=0:framerate={fps_s}:draw_mouse=1,hwdownload,format=bgra{scale_f},format=nv12[vout]",
                "-map", "[vout]",
            ]
            if has_audio:
                cmd += ["-map", "0:a"]
            cmd += [
                "-fps_mode", "cfr", "-r", fps_s,
                "-c:v", "h264_qsv", "-preset", "veryfast", "-b:v", bv, "-maxrate", maxr, "-bufsize", buf, "-g", "30", "-bf", "0",
            ]
        elif prof == "dda_x264":
            cmd += [
                "-filter_complex", f"ddagrab=output_idx=0:framerate={fps_s}:draw_mouse=1,hwdownload,format=bgra{scale_f},format=yuv420p[vout]",
                "-map", "[vout]",
            ]
            if has_audio:
                cmd += ["-map", "0:a"]
            cmd += [
                "-fps_mode", "cfr", "-r", fps_s,
                "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency",
                "-x264-params", "sliced-threads=1:ref=1:repeat-headers=1:annexb=1:keyint=15:min-keyint=15:scenecut=0:rc-lookahead=0:sync-lookahead=0:bframes=0",
                "-b:v", bv, "-maxrate", maxr, "-bufsize", buf, "-g", "15", "-bf", "0", "-threads", "4",
            ]
        else:
            cmd += ["-f", "gdigrab", "-framerate", "45", "-draw_mouse", "1", "-i", "desktop"]
            v_in = "1:v" if has_audio else "0:v"
            if p_cfg["scale"]:
                cmd += ["-filter_complex", f"[{v_in}]scale={p_cfg['scale']}:flags=fast_bilinear,format=yuv420p[vout]", "-map", "[vout]"]
            else:
                cmd += ["-map", v_in, "-pix_fmt", "yuv420p"]
            if has_audio:
                cmd += ["-map", "0:a"]
            cmd += [
                "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency",
                "-x264-params", "sliced-threads=1:ref=1:repeat-headers=1:annexb=1:keyint=15:min-keyint=15:scenecut=0:rc-lookahead=0:sync-lookahead=0:bframes=0",
                "-b:v", bv, "-maxrate", maxr, "-bufsize", buf, "-g", "15", "-bf", "0", "-threads", "4",
            ]

        if has_audio:
            cmd += ["-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-ac", "2"]

        cmd += [
            "-max_interleave_delta", "0",
            "-flush_packets", "1",
            "-f", "mpegts",
            "-mpegts_flags", "+resend_headers",
            "-muxdelay", "0",
            "-muxpreload", "0",
            "pipe:1",
        ]

        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE if has_audio else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            bufsize=0,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        self._proc = proc

        if has_audio and proc.stdin:
            threading.Thread(
                target=self._audio_feeder,
                args=(proc.stdin, lb_idx, rate, ch, out_ch),
                daemon=True,
            ).start()
        threading.Thread(target=self._pump_stdout, args=(proc,), daemon=True).start()
        return True

    def _audio_feeder(self, pipe, lb_idx: int, rate: int, ch: int, out_ch: int):
        import queue as _q
        import pyaudiowpatch as pyaudio

        chunk = 480  # 10ms @ 48kHz for minimal muxer audio/video interleave latency
        silence = b"\x00" * (chunk * out_ch * 2)
        try:
            pipe.write(silence)
        except Exception:
            try:
                pipe.close()
            except Exception:
                pass
            return

        p = pyaudio.PyAudio()
        stream = None
        try:
            pcm_q: _q.Queue[bytes] = _q.Queue(maxsize=32)

            def _cb(in_data, frame_count, time_info, status):
                try:
                    data = in_data
                    if ch > 2:
                        import array
                        src = array.array("h", in_data)
                        dst = array.array("h")
                        for i in range(0, len(src), ch):
                            dst.append(src[i])
                            dst.append(src[i + 1])
                        data = dst.tobytes()
                    if pcm_q.full():
                        pcm_q.get_nowait()
                    pcm_q.put_nowait(data)
                except Exception:
                    pass
                return (None, pyaudio.paContinue)

            stream = p.open(
                format=pyaudio.paInt16,
                channels=ch,
                rate=rate,
                input=True,
                input_device_index=lb_idx,
                frames_per_buffer=chunk,
                stream_callback=_cb,
            )
            stream.start_stream()

            chunk_sec = chunk / float(rate)
            next_t = time.perf_counter()
            while not self._audio_stop.is_set():
                try:
                    data = pcm_q.get_nowait()
                    next_t = max(next_t, time.perf_counter())
                except _q.Empty:
                    now = time.perf_counter()
                    if now < next_t:
                        if next_t - now > 0.016:
                            time.sleep(0.001)
                        else:
                            time.sleep(0)
                        continue
                    try:
                        data = pcm_q.get_nowait()
                    except _q.Empty:
                        data = silence
                    next_t += chunk_sec
                try:
                    pipe.write(data)
                except (BrokenPipeError, OSError, ValueError):
                    break
        except Exception:
            pass
        finally:
            # Close pipe FIRST so FFmpeg gets instant EOF without waiting on WASAPI stop_stream
            try:
                pipe.close()
            except Exception:
                pass
            if stream:
                try:
                    stream.stop_stream()
                    stream.close()
                except Exception:
                    pass
            try:
                p.terminate()
            except Exception:
                pass

    def _pump_stdout(self, proc: subprocess.Popen):
        import queue as _q
        try:
            while proc.stdout:
                chunk = proc.stdout.read(4096)
                if not chunk:
                    break
                with self._lock:
                    if self._proc is not proc:
                        break
                    qs = list(self._clients)
                dead = []
                for q in qs:
                    try:
                        q.put_nowait(chunk)
                    except _q.Full:
                        dead.append(q)
                if dead:
                    with self._lock:
                        for q in dead:
                            self._clients.discard(q)
                    for q in dead:
                        try:
                            while not q.empty():
                                q.get_nowait()
                            q.put_nowait(None)
                        except Exception:
                            pass
        except Exception:
            pass
        finally:
            dead_qs = []
            with self._lock:
                if self._proc is proc:
                    self._proc = None
                    self._audio_stop.set()
                    dead_qs = list(self._clients)
            for q in dead_qs:
                try:
                    q.put_nowait(None)
                except Exception:
                    pass

    def _stop_locked(self):
        self._audio_stop.set()
        proc = self._proc
        self._proc = None
        if proc and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=1.5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass


class StudentAudioStreamer:
    """Dedicated low-latency WASAPI loopback -> AAC MPEG-TS audio streamer (decoupled from video)."""

    def __init__(self, parent_streamer: StudentNvencStreamer):
        self._parent = parent_streamer
        self._lock = threading.Lock()
        self._clients: set = set()
        self._proc: subprocess.Popen | None = None
        self._audio_stop = threading.Event()
        self._idle_timer: threading.Timer | None = None

    def add_client(self, q) -> bool:
        with self._lock:
            if self._idle_timer:
                self._idle_timer.cancel()
                self._idle_timer = None
            self._clients.add(q)
            if self._proc is None or self._proc.poll() is not None:
                return self._start_locked()
            return True

    def remove_client(self, q) -> None:
        with self._lock:
            self._clients.discard(q)
            if not self._clients and self._idle_timer is None:
                self._idle_timer = threading.Timer(1.5, self._stop_if_idle)
                self._idle_timer.daemon = True
                self._idle_timer.start()

    def _stop_if_idle(self) -> None:
        with self._lock:
            if not self._clients:
                self._stop_locked()

    def _start_locked(self) -> bool:
        ff = find_ffmpeg()
        if not ff.exists():
            return False
        has_audio, rate, ch, out_ch, lb_idx = self._parent._detect_audio()
        if not has_audio:
            return False
        self._audio_stop.clear()
        cmd = [
            str(ff), "-hide_banner", "-loglevel", "error",
            "-fflags", "+nobuffer", "-flags", "+low_delay",
            "-f", "s16le", "-ar", str(rate), "-ac", str(out_ch), "-i", "pipe:0",
            "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2",
            "-flush_packets", "1", "-f", "mpegts", "-muxdelay", "0", "-muxpreload", "0", "pipe:1",
        ]
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            bufsize=0,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        self._proc = proc
        if proc.stdin:
            threading.Thread(
                target=self._feed_audio,
                args=(proc.stdin, lb_idx, rate, ch, out_ch),
                daemon=True,
            ).start()
        threading.Thread(target=self._pump_stdout, args=(proc,), daemon=True).start()
        return True

    def _feed_audio(self, pipe, lb_idx: int, rate: int, ch: int, out_ch: int):
        # Reuse the battle-tested WASAPI feeder logic with our own stop event
        orig_ev = self._parent._audio_stop
        try:
            self._run_wasapi_feed(pipe, lb_idx, rate, ch, out_ch)
        except Exception:
            pass

    def _run_wasapi_feed(self, pipe, lb_idx: int, rate: int, ch: int, out_ch: int):
        import queue as _q
        import pyaudiowpatch as pyaudio

        chunk = 480
        silence = b"\x00" * (chunk * out_ch * 2)
        try:
            pipe.write(silence)
        except Exception:
            try:
                pipe.close()
            except Exception:
                pass
            return

        p = pyaudio.PyAudio()
        stream = None
        try:
            pcm_q: _q.Queue[bytes] = _q.Queue(maxsize=32)

            def _cb(in_data, frame_count, time_info, status):
                try:
                    data = in_data
                    if ch > 2:
                        import array
                        src = array.array("h", in_data)
                        dst = array.array("h")
                        for i in range(0, len(src), ch):
                            dst.append(src[i])
                            dst.append(src[i + 1])
                        data = dst.tobytes()
                    if pcm_q.full():
                        pcm_q.get_nowait()
                    pcm_q.put_nowait(data)
                except Exception:
                    pass
                return (None, pyaudio.paContinue)

            stream = p.open(
                format=pyaudio.paInt16,
                channels=ch,
                rate=rate,
                input=True,
                input_device_index=lb_idx,
                frames_per_buffer=chunk,
                stream_callback=_cb,
            )
            stream.start_stream()

            chunk_sec = chunk / float(rate)
            next_t = time.perf_counter()
            while not self._audio_stop.is_set():
                try:
                    data = pcm_q.get_nowait()
                    next_t = max(next_t, time.perf_counter())
                except _q.Empty:
                    now = time.perf_counter()
                    if now < next_t:
                        time.sleep(0.001 if next_t - now > 0.016 else 0)
                        continue
                    try:
                        data = pcm_q.get_nowait()
                    except _q.Empty:
                        data = silence
                    next_t += chunk_sec
                try:
                    pipe.write(data)
                except (BrokenPipeError, OSError, ValueError):
                    break
        except Exception:
            pass
        finally:
            try:
                pipe.close()
            except Exception:
                pass
            if stream:
                try:
                    stream.stop_stream()
                    stream.close()
                except Exception:
                    pass
            try:
                p.terminate()
            except Exception:
                pass

    def _pump_stdout(self, proc: subprocess.Popen):
        import queue as _q
        try:
            while proc.stdout:
                chunk = proc.stdout.read(2048)
                if not chunk:
                    break
                with self._lock:
                    if self._proc is not proc:
                        break
                    qs = list(self._clients)
                dead = []
                for q in qs:
                    try:
                        q.put_nowait(chunk)
                    except _q.Full:
                        dead.append(q)
                if dead:
                    with self._lock:
                        for q in dead:
                            self._clients.discard(q)
                    for q in dead:
                        try:
                            q.put_nowait(None)
                        except Exception:
                            pass
        except Exception:
            pass
        finally:
            dead_qs = []
            with self._lock:
                if self._proc is proc:
                    self._proc = None
                    self._audio_stop.set()
                    dead_qs = list(self._clients)
            for q in dead_qs:
                try:
                    q.put_nowait(None)
                except Exception:
                    pass

    def _stop_locked(self):
        self._audio_stop.set()
        proc = self._proc
        self._proc = None
        if proc and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=1.2)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass


def _make_placeholder_image(msg: str = "Screen Locked / Display Off") -> Image.Image:
    img = Image.new("RGB", (640, 360), (28, 28, 30))
    try:
        draw = ImageDraw.Draw(img)
        draw.rectangle([20, 20, 620, 340], outline=(72, 72, 74), width=2)
        draw.text((190, 168), msg, fill=(174, 174, 178))
    except Exception:
        pass
    return img


def capture_screen_pil(sct=None) -> Image.Image:
    """3-tier resilient Windows screen capture: mss -> PIL.ImageGrab -> lock-screen placeholder."""
    try:
        if sct is not None:
            mon = sct.monitors[1]
            raw = sct.grab(mon)
            return Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
        with mss.mss() as local_sct:
            mon = local_sct.monitors[1]
            raw = local_sct.grab(mon)
            return Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
    except Exception:
        pass
    try:
        img = ImageGrab.grab(all_screens=False)
        if img is not None:
            return img.convert("RGB")
    except Exception:
        pass
    return _make_placeholder_image("Desktop Locked / Display Asleep")


def capture_jpeg(max_width: int = 0, quality: int = 60, sct=None) -> bytes:
    img = capture_screen_pil(sct=sct)
    if max_width and img.width > max_width:
        h = int(img.height * (max_width / float(img.width)))
        img = img.resize((max_width, h), Image.Resampling.BILINEAR)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality, subsampling=2)
    return buf.getvalue()


_REMOTE_CTRL_MODE_CB = None
_CLIP_SYNC_CB = None
_INPUT_LOCK = threading.Lock()
_INPUT_MOUSE = 0
_INPUT_KEYBOARD = 1
_KEYEVENTF_EXTENDEDKEY = 0x0001
_KEYEVENTF_KEYUP = 0x0002
_MODIFIER_VKS = frozenset({0x10, 0x11, 0x12, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5, 0x5B, 0x5C})
_EXTENDED_VKS = frozenset({0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x5B, 0x5C, 0x5D, 0xA3, 0xA5, 0x6F, 0x90})
_FALLBACK_SCAN_CODES = {
    0x10: 0x2A, 0xA0: 0x2A, 0xA1: 0x36,
    0x11: 0x1D, 0xA2: 0x1D, 0xA3: 0x1D,
    0x12: 0x38, 0xA4: 0x38, 0xA5: 0x38,
    0x1B: 0x01, 0x08: 0x0E, 0x09: 0x0F, 0x0D: 0x1C, 0x20: 0x39,
    0x2E: 0x53, 0x2D: 0x52, 0x24: 0x47, 0x23: 0x4F, 0x21: 0x49, 0x22: 0x51,
    0x25: 0x4B, 0x26: 0x48, 0x27: 0x4D, 0x28: 0x50,
}


def set_remote_control_mode_callback(cb) -> None:
    global _REMOTE_CTRL_MODE_CB
    _REMOTE_CTRL_MODE_CB = cb


def set_clipboard_sync_callback(cb) -> None:
    global _CLIP_SYNC_CB
    _CLIP_SYNC_CB = cb


def _normalize_win_vk(vk: int) -> int:
    if vk == 0x11:
        return 0xA2  # VK_CONTROL -> VK_LCONTROL (updates both VK_LCONTROL & VK_CONTROL cleanly)
    if vk == 0x10:
        return 0xA0  # VK_SHIFT -> VK_LSHIFT
    if vk == 0x12:
        return 0xA4  # VK_MENU -> VK_LMENU
    return vk


def _resolve_win_scan_ext(vk: int, scan: int = 0, ext_hint: bool = False) -> tuple[int, bool]:
    sc = int(scan) & 0xFF
    is_ext = bool(ext_hint) or (vk in _EXTENDED_VKS)
    if IS_WIN and user32 is not None:
        hkl = None
        try:
            fg = user32.GetForegroundWindow()
            tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
            hkl = user32.GetKeyboardLayout(tid)
        except Exception:
            hkl = None
        try:
            vsc_ex = int(user32.MapVirtualKeyExW(vk, 4, hkl)) if hkl else int(user32.MapVirtualKeyW(vk, 4))
            if (vsc_ex & 0xFF00) == 0xE000:
                is_ext = True
            if sc == 0 and (vsc_ex & 0xFF):
                sc = vsc_ex & 0xFF
        except Exception:
            pass
        if sc == 0:
            try:
                sc = (int(user32.MapVirtualKeyExW(vk, 0, hkl)) if hkl else int(user32.MapVirtualKeyW(vk, 0))) & 0xFF
            except Exception:
                sc = 0
    if sc == 0:
        sc = _FALLBACK_SCAN_CODES.get(vk, 0)
    return sc, is_ext


def _build_win_kb_input(vk: int, scan: int = 0, ext: bool = False, keyup: bool = False):
    nvk = _normalize_win_vk(vk)
    sc, is_ext = _resolve_win_scan_ext(nvk, scan, ext)
    flags = (_KEYEVENTF_EXTENDEDKEY if is_ext else 0) | (_KEYEVENTF_KEYUP if keyup else 0)
    return _INPUT(
        type=_INPUT_KEYBOARD,
        ii=_INPUT_UNION(
            ki=_KEYBDINPUT(
                wVk=nvk & 0xFFFF,
                wScan=sc & 0xFFFF,
                dwFlags=flags,
                time=0,
                dwExtraInfo=0,
            )
        ),
    )


def _send_win_inputs(items: list) -> int:
    if not items or not IS_WIN or user32 is None:
        return 0
    arr = (_INPUT * len(items))(*items)
    ctypes.set_last_error(0)
    return int(user32.SendInput(len(items), arr, ctypes.sizeof(_INPUT)))


_INPUT_THREAD_TLS = threading.local()
_LAST_MOVE_REBIND_TS = 0.0
_RECENT_ZERO_LOG: collections.deque = collections.deque(maxlen=12)
_LAST_INPUT_DIAG: dict = {
    "last_ret": -1,
    "last_err": 0,
    "last_evt": "",
    "last_ts": 0.0,
    "last_stage": "init",
    "fg_exe": "",
    "fg_title": "",
    "fg_il": -1,
    "fg_uia": -1,
    "self_il": -1,
    "self_uia": -1,
    "cur_desk": "",
    "in_desk": "",
    "zero_count": 0,
    "rebind_recoveries": 0,
    "fresh_thread_recoveries": 0,
    "unbundle_recoveries": 0,
    "focus_recoveries": 0,
    "postmsg_recoveries": 0,
    "legacy_fallbacks": 0,
}
_LAST_POST_CLICK = {"ts": 0.0, "hwnd": 0, "btn": "", "x": 0, "y": 0}


def _get_desktop_name(hdesk) -> str:
    if not hdesk or not IS_WIN or user32 is None:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(256)
        needed = wt.DWORD(0)
        if user32.GetUserObjectInformationW(hdesk, 2, buf, ctypes.sizeof(buf), ctypes.byref(needed)):
            return str(buf.value or "")
    except Exception:
        pass
    return ""


def _ensure_input_desktop() -> tuple[bool, str, str]:
    """Attach current background worker thread to the active interactive input desktop.
    Prevents stale HDESK handles after UAC/lock/screensaver from causing SendInput() == 0 forever.
    Never touches the Qt main GUI thread (which owns windows/hooks).
    """
    if not IS_WIN or user32 is None or kernel32 is None:
        return False, "", ""
    if threading.current_thread() is threading.main_thread():
        return False, "", ""
    cur_name = ""
    in_name = ""
    try:
        tid = int(kernel32.GetCurrentThreadId())
        cur_h = user32.GetThreadDesktop(tid)
        cur_name = _get_desktop_name(cur_h)
        in_h = user32.OpenInputDesktop(0, False, 0x01FF)
        if not in_h:
            in_h = user32.OpenInputDesktop(0, False, 0x0103)
        if not in_h:
            return False, cur_name, ""
        try:
            in_name = _get_desktop_name(in_h)
            ok = bool(user32.SetThreadDesktop(in_h))
            return ok, cur_name, in_name
        finally:
            try:
                user32.CloseDesktop(in_h)
            except Exception:
                pass
    except Exception:
        return False, cur_name, in_name


def _inspect_pid_security(pid: int) -> tuple[int, int, str]:
    """Return (integrity_level, ui_access, exe_basename) for a Windows PID; (-1, -1, '') on failure."""
    if not IS_WIN or not pid or kernel32 is None or advapi32 is None:
        return -1, -1, ""
    hp = None
    try:
        hp = kernel32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not hp:
            return -1, -1, ""
        exe_name = ""
        try:
            nbuf = ctypes.create_unicode_buffer(512)
            nlen = wt.DWORD(512)
            if kernel32.QueryFullProcessImageNameW(hp, 0, nbuf, ctypes.byref(nlen)):
                exe_name = os.path.basename(nbuf.value)
        except Exception:
            pass
        il = -1
        uia = -1
        ht = wt.HANDLE()
        if advapi32.OpenProcessToken(hp, 0x0008, ctypes.byref(ht)):  # TOKEN_QUERY
            try:
                buf = (ctypes.c_ubyte * 256)()
                ret = wt.DWORD(0)
                if advapi32.GetTokenInformation(ht, 25, buf, 256, ctypes.byref(ret)):  # TokenIntegrityLevel
                    tml = ctypes.cast(buf, ctypes.POINTER(_TOKEN_MANDATORY_LABEL)).contents
                    cnt = advapi32.GetSidSubAuthorityCount(tml.Label.Sid).contents.value
                    if cnt > 0:
                        il = int(advapi32.GetSidSubAuthority(tml.Label.Sid, cnt - 1).contents.value)
                u_val = wt.DWORD(0)
                ret2 = wt.DWORD(0)
                if advapi32.GetTokenInformation(ht, 26, ctypes.byref(u_val), 4, ctypes.byref(ret2)):  # TokenUIAccess
                    uia = int(u_val.value)
            finally:
                kernel32.CloseHandle(ht)
        return il, uia, exe_name
    except Exception:
        return -1, -1, ""
    finally:
        if hp:
            try:
                kernel32.CloseHandle(hp)
            except Exception:
                pass


def _format_il_pair(il: int, uia: int) -> str:
    il_s = hex(il) if il >= 0 else "?"
    uia_s = str(uia) if uia >= 0 else "?"
    return f"{il_s}/{uia_s}"


def _collect_foreground_context() -> dict:
    ctx = {
        "fg_hwnd": 0,
        "fg_pid": 0,
        "fg_exe": "",
        "fg_title": "",
        "fg_il": -1,
        "fg_uia": -1,
        "self_pid": os.getpid(),
        "self_il": -1,
        "self_uia": -1,
        "cur_desk": "",
        "in_desk": "",
        "session_id": -1,
    }
    if not IS_WIN or user32 is None or kernel32 is None:
        return ctx
    try:
        self_il, self_uia, _ = _inspect_pid_security(os.getpid())
        ctx["self_il"] = self_il
        ctx["self_uia"] = self_uia
        sess = wt.DWORD(0)
        if kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(sess)):
            ctx["session_id"] = int(sess.value)
    except Exception:
        pass
    try:
        tid = int(kernel32.GetCurrentThreadId())
        ctx["cur_desk"] = _get_desktop_name(user32.GetThreadDesktop(tid))
        in_h = user32.OpenInputDesktop(0, False, 0x0001)  # DESKTOP_READOBJECTS
        if in_h:
            try:
                ctx["in_desk"] = _get_desktop_name(in_h)
            finally:
                user32.CloseDesktop(in_h)
    except Exception:
        pass
    try:
        fg = user32.GetForegroundWindow()
        ctx["fg_hwnd"] = int(fg or 0)
        if fg:
            pid = wt.DWORD(0)
            user32.GetWindowThreadProcessId(fg, ctypes.byref(pid))
            ctx["fg_pid"] = int(pid.value)
            tbuf = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(fg, tbuf, 256)
            ctx["fg_title"] = str(tbuf.value or "")[:80]
            fg_il, fg_uia, fg_exe = _inspect_pid_security(int(pid.value))
            ctx["fg_il"] = fg_il
            ctx["fg_uia"] = fg_uia
            ctx["fg_exe"] = fg_exe
    except Exception:
        pass
    return ctx


_SELF_IL_CACHE: tuple[int, int] | None = None


def _get_self_il_cached() -> tuple[int, int]:
    global _SELF_IL_CACHE
    if _SELF_IL_CACHE is not None and _SELF_IL_CACHE[0] > 0:
        return _SELF_IL_CACHE
    il, uia, _ = _inspect_pid_security(os.getpid())
    if il > 0:
        _SELF_IL_CACHE = (il, uia)
    return il, uia


def _detect_silent_uipi_mismatch(evt: dict) -> dict | None:
    """Detect when Windows kernel UIPI silently drops SendInput (even though SendInput returns 1!).
    Occurs whenever a Medium-IL (0x2000) Student clicks/types into an elevated High-IL (0x3000) installer
    window (e.g. ChromeSetup.exe, Clash Verge setup.exe, 360/Jianying installer), or when a High-IL
    Student hits a SYSTEM (0x4000) / UAC Secure Desktop (Winlogon) prompt.
    """
    if not IS_WIN or user32 is None or kernel32 is None:
        return None
    t = str(evt.get("type") or "")
    if t not in ("down", "key_down", "wheel"):
        return None
    self_il, self_uia = _get_self_il_cached()
    if self_il <= 0:
        return None
    self_adm = bool(is_admin())

    # 1) Check UAC Secure Desktop mismatch (e.g. Default vs Winlogon)
    cur_desk = ""
    in_desk = ""
    try:
        tid = int(kernel32.GetCurrentThreadId())
        cur_desk = _get_desktop_name(user32.GetThreadDesktop(tid))
        in_h = user32.OpenInputDesktop(0, False, 0x0001)
        if in_h:
            try:
                in_desk = _get_desktop_name(in_h)
            finally:
                user32.CloseDesktop(in_h)
    except Exception:
        pass
    if cur_desk and in_desk and cur_desk.lower() != in_desk.lower():
        return {
            "stage": "uipi_secure_desktop",
            "fg_exe": "consent.exe" if in_desk.lower() == "winlogon" else in_desk,
            "fg_title": "Windows 安全桌面 (UAC)",
            "fg_il": 0x4000,
            "fg_uia": 0,
            "self_il": self_il,
            "self_uia": self_uia,
            "self_admin": self_adm,
            "cur_desk": cur_desk,
            "in_desk": in_desk,
        }

    # 2) Inspect target window under cursor (for mouse click/wheel) AND active foreground window
    cand_hwnds: list[int] = []
    if t in ("down", "wheel") and "x" in evt and "y" in evt:
        try:
            sw = max(1, int(user32.GetSystemMetrics(0)))
            sh = max(1, int(user32.GetSystemMetrics(1)))
            px = max(0, min(sw - 1, int(round(max(0.0, min(1.0, float(evt.get("x", 0.0)))) * (sw - 1)))))
            py = max(0, min(sh - 1, int(round(max(0.0, min(1.0, float(evt.get("y", 0.0)))) * (sh - 1)))))
            h_deep, h_root = _deepest_window_at(px, py)
            if h_root:
                cand_hwnds.append(int(h_root))
            elif h_deep:
                cand_hwnds.append(int(h_deep))
        except Exception:
            pass
    try:
        fg = int(user32.GetForegroundWindow() or 0)
        if fg and fg not in cand_hwnds:
            cand_hwnds.append(fg)
    except Exception:
        pass

    for h in cand_hwnds:
        try:
            pid = wt.DWORD(0)
            user32.GetWindowThreadProcessId(h, ctypes.byref(pid))
            pid_v = int(pid.value)
            if not pid_v or pid_v == os.getpid():
                continue
            t_il, t_uia, t_exe = _inspect_pid_security(pid_v)
            # If OpenProcessToken failed (t_il == -1) while non-admin on a valid foreign PID, treat as elevated
            blocked = (t_il > self_il) or (t_il < 0 and not self_adm)
            if blocked:
                t_title = ""
                try:
                    tbuf = ctypes.create_unicode_buffer(256)
                    user32.GetWindowTextW(h, tbuf, 256)
                    t_title = str(tbuf.value or "")[:80]
                except Exception:
                    pass
                return {
                    "stage": "uipi_il_mismatch",
                    "fg_exe": t_exe or f"PID:{pid_v}",
                    "fg_title": t_title,
                    "fg_il": t_il if t_il > 0 else 0x3000,
                    "fg_uia": t_uia if t_uia >= 0 else 0,
                    "self_il": self_il,
                    "self_uia": self_uia,
                    "self_admin": self_adm,
                    "cur_desk": cur_desk or "Default",
                    "in_desk": in_desk or "Default",
                }
        except Exception:
            pass
    return None


def _collect_input_diag(extra: dict | None = None) -> dict:
    ctx = _collect_foreground_context()
    with _INPUT_LOCK:
        stats = dict(_LAST_INPUT_DIAG)
        zeros = list(_RECENT_ZERO_LOG)
    out = {
        "ver": APP_VERSION,
        "self_admin": bool(is_admin()),
        **ctx,
        "self_il_fmt": _format_il_pair(ctx["self_il"], ctx["self_uia"]),
        "fg_il_fmt": _format_il_pair(ctx["fg_il"], ctx["fg_uia"]),
        "stats": stats,
        "recent_zeros": zeros,
    }
    if isinstance(extra, dict):
        out.update(extra)
    return out


def _send_win_inputs_on_fresh_thread(items: list) -> tuple[int, int]:
    """Run SendInput on a brand-new Win32 thread attached to the active input desktop (<1ms).
    Eliminates stale per-thread THREADINFO / desktop / message-queue state on long-lived HTTP keep-alive threads!
    """
    res = [0, 0]

    def _run():
        _ensure_input_desktop()
        sent = _send_win_inputs(items)
        res[0] = int(sent)
        res[1] = int(ctypes.get_last_error()) if sent == 0 else 0

    t = threading.Thread(target=_run, daemon=True)
    t.start()
    t.join(timeout=0.18)
    return res[0], res[1]


def _make_lparam_xy(x: int, y: int) -> int:
    return ((int(y) & 0xFFFF) << 16) | (int(x) & 0xFFFF)


def _deepest_window_at(px: int, py: int) -> tuple[int, int]:
    """Return (deepest_child_hwnd, top_level_root_hwnd) at screen coordinates (px, py)."""
    if not IS_WIN or user32 is None:
        return 0, 0
    try:
        hwnd = int(user32.WindowFromPoint(wt.POINT(int(px), int(py))) or 0)
        if not hwnd:
            return 0, 0
        cur = hwnd
        for _ in range(10):
            pt = wt.POINT(int(px), int(py))
            if not user32.ScreenToClient(cur, ctypes.byref(pt)):
                break
            nxt = int(user32.ChildWindowFromPointEx(cur, pt, 0x0001 | 0x0004) or 0)  # SKIPINVISIBLE | SKIPTRANSPARENT
            if not nxt or nxt == cur:
                break
            cur = nxt
        root = int(user32.GetAncestor(cur, 2) or cur)  # GA_ROOT = 2
        return cur, root
    except Exception:
        return 0, 0


def _post_win_mouse_fallback(evt_type: str, btn: str, px: int, py: int) -> bool:
    """Standard documented Win32 PostMessageW fallback when SendInput is blocked on same-IL windows
    (e.g. explorer.exe Taskbar / File Explorer / Desktop under 360AntiHijack kernel filter).
    Supports client clicks, rapid double-clicks (WM_LBUTTONDBLCLK), right-clicks, and Close/Min/Max (WM_SYSCOMMAND).
    """
    if not IS_WIN or user32 is None or evt_type not in ("down", "up"):
        return False
    try:
        user32.SetCursorPos(int(px), int(py))
        hwnd, root = _deepest_window_at(px, py)
        if not hwnd:
            return False

        lparam_scr = _make_lparam_xy(px, py)
        ht_val = ctypes.c_size_t(1)  # default HTCLIENT
        try:
            if user32.SendMessageTimeoutW(hwnd, 0x0084, 0, lparam_scr, 0x0002, 50, ctypes.byref(ht_val)):
                ht = int(ht_val.value)
            else:
                ht = 1
        except Exception:
            ht = 1

        # Handle non-client window frame buttons cleanly via WM_SYSCOMMAND (avoids modal NC loops!)
        if ht in (20, 8, 9):  # HTCLOSE, HTMINBUTTON, HTMAXBUTTON
            if btn == "left" and evt_type == "up":
                if ht == 20:
                    sc_cmd = 0xF060  # SC_CLOSE
                elif ht == 8:
                    sc_cmd = 0xF020  # SC_MINIMIZE
                else:
                    sc_cmd = 0xF120 if user32.IsZoomed(root) else 0xF030  # SC_RESTORE / SC_MAXIMIZE
                return bool(user32.PostMessageW(root, 0x0112, sc_cmd, 0))
            return True

        if ht == 2:  # HTCAPTION (title bar)
            if btn == "left" and evt_type == "down":
                try:
                    user32.SetForegroundWindow(root)
                except Exception:
                    pass
                now_m = time.monotonic()
                dbl_sec = max(0.25, min(0.8, int(user32.GetDoubleClickTime() or 500) / 1000.0))
                if (
                    _LAST_POST_CLICK["hwnd"] == root
                    and _LAST_POST_CLICK["btn"] == "caption"
                    and (now_m - _LAST_POST_CLICK["ts"]) <= dbl_sec
                    and abs(px - _LAST_POST_CLICK["x"]) <= 6
                    and abs(py - _LAST_POST_CLICK["y"]) <= 6
                ):
                    _LAST_POST_CLICK["ts"] = 0.0
                    sc_cmd = 0xF120 if user32.IsZoomed(root) else 0xF030
                    return bool(user32.PostMessageW(root, 0x0112, sc_cmd, 0))
                _LAST_POST_CLICK.update({"ts": now_m, "hwnd": root, "btn": "caption", "x": px, "y": py})
                return True
            return True

        # Client area click (Taskbar MSTaskListWClass, Start, File Explorer DirectUIHWND/SysTreeView32, Desktop SysListView32)
        pt_cli = wt.POINT(int(px), int(py))
        if not user32.ScreenToClient(hwnd, ctypes.byref(pt_cli)):
            return False
        lparam_cli = _make_lparam_xy(pt_cli.x, pt_cli.y)
        mods_mk = (0x0008 if _win_is_vk_down(0x11) else 0) | (0x0004 if _win_is_vk_down(0x10) else 0)

        if evt_type == "down":
            try:
                cls_buf = ctypes.create_unicode_buffer(64)
                user32.GetClassNameW(root, cls_buf, 64)
                if cls_buf.value not in ("Shell_TrayWnd", "Shell_SecondaryTrayWnd"):
                    if int(user32.GetForegroundWindow() or 0) != root:
                        user32.SetForegroundWindow(root)
            except Exception:
                pass
            # Send WM_MOUSEMOVE first so Taskbar / DirectUI updates hover target at (cx, cy)
            user32.PostMessageW(hwnd, 0x0200, mods_mk, lparam_cli)
            now_m = time.monotonic()
            try:
                dbl_sec = max(0.25, min(0.8, int(user32.GetDoubleClickTime() or 500) / 1000.0))
            except Exception:
                dbl_sec = 0.5
            is_dbl = (
                _LAST_POST_CLICK["hwnd"] == hwnd
                and _LAST_POST_CLICK["btn"] == btn
                and (now_m - _LAST_POST_CLICK["ts"]) <= dbl_sec
                and abs(px - _LAST_POST_CLICK["x"]) <= 6
                and abs(py - _LAST_POST_CLICK["y"]) <= 6
            )
            if btn == "right":
                msg_id = 0x0206 if is_dbl else 0x0204
                wparam = 0x0002 | mods_mk
            elif btn == "middle":
                msg_id = 0x0209 if is_dbl else 0x0207
                wparam = 0x0010 | mods_mk
            else:
                msg_id = 0x0203 if is_dbl else 0x0201
                wparam = 0x0001 | mods_mk
            if is_dbl:
                _LAST_POST_CLICK["ts"] = 0.0
            else:
                _LAST_POST_CLICK.update({"ts": now_m, "hwnd": hwnd, "btn": btn, "x": px, "y": py})
            return bool(user32.PostMessageW(hwnd, msg_id, wparam, lparam_cli))
        else:  # up
            if btn == "right":
                msg_id = 0x0205
            elif btn == "middle":
                msg_id = 0x0208
            else:
                msg_id = 0x0202
            return bool(user32.PostMessageW(hwnd, msg_id, mods_mk, lparam_cli))
    except Exception:
        return False


def _post_win_wheel_fallback(delta: int, hdelta: int) -> bool:
    if not IS_WIN or user32 is None:
        return False
    try:
        pt = wt.POINT()
        if not user32.GetCursorPos(ctypes.byref(pt)):
            return False
        hwnd, _ = _deepest_window_at(pt.x, pt.y)
        if not hwnd:
            return False
        lparam = _make_lparam_xy(pt.x, pt.y)
        mods_mk = (0x0008 if _win_is_vk_down(0x11) else 0) | (0x0004 if _win_is_vk_down(0x10) else 0)
        ok = False
        if delta != 0:
            wparam = ((int(delta) & 0xFFFF) << 16) | mods_mk
            ok = bool(user32.PostMessageW(hwnd, 0x020A, wparam, lparam)) or ok
        if hdelta != 0:
            wparam = ((int(hdelta) & 0xFFFF) << 16) | mods_mk
            ok = bool(user32.PostMessageW(hwnd, 0x020E, wparam, lparam)) or ok
        return ok
    except Exception:
        return False


def _post_win_key_fallback(nvk: int, sc: int, is_ext: bool, is_up: bool) -> bool:
    if not IS_WIN or user32 is None or not nvk:
        return False
    try:
        fg = int(user32.GetForegroundWindow() or 0)
        if not fg:
            return False
        target = fg
        try:
            tid = int(user32.GetWindowThreadProcessId(fg, None) or 0)
            if tid:
                gti = _GUITHREADINFO()
                gti.cbSize = ctypes.sizeof(_GUITHREADINFO)
                if user32.GetGUIThreadInfo(tid, ctypes.byref(gti)) and gti.hwndFocus:
                    target = int(gti.hwndFocus)
        except Exception:
            pass
        lparam = 1 | ((int(sc) & 0xFF) << 16) | ((1 << 24) if is_ext else 0) | (0xC0000000 if is_up else 0)
        msg_id = 0x0101 if is_up else 0x0100
        return bool(user32.PostMessageW(target, msg_id, int(nvk) & 0xFFFF, lparam))
    except Exception:
        return False


def _send_win_inputs_resilient(
    items: list,
    *,
    evt_type: str = "",
    btn: str = "left",
    px: int | None = None,
    py: int | None = None,
    mouse_flag: int = 0,
    mouse_data: int = 0,
    wheel_deltas: tuple[int, int] | None = None,
    kb_fallback: tuple[int, int, int] | None = None,
    allow_heavy: bool = True,
) -> int:
    """Multi-stage resilient Win32 input injector:
    0) Direct SendInput (cInputs==1 for mouse clicks/wheels avoids 360AntiHijack batch rejections!)
    1) Drop blocked foreground focus (e.g. explorer.exe -> Chrome/JianyingPro) when clicking a different window
    2) Rebind thread to active input desktop (OpenInputDesktop + SetThreadDesktop) + BlockInput(False) clear
    3) Fresh clean Win32 thread retry + multi-item unbundle (splits keyboard/mouse batches into cInputs==1)
    4) Direct Win32 PostMessageW window-message fallback (rescues Taskbar / File Explorer / Desktop when NtUserSendInput is filtered!)
    5) One-shot legacy mouse_event/keybd_event fallback + full forensic diagnostics
    """
    global _LAST_MOVE_REBIND_TS
    if not items or not IS_WIN or user32 is None:
        return 0

    # Ensure each long-lived worker thread attaches to the active input desktop lazily (once on start, refresh every 5s)
    now_m = time.monotonic()
    last_sync = getattr(_INPUT_THREAD_TLS, "desk_sync_ts", 0.0)
    if now_m - last_sync >= 5.0:
        _INPUT_THREAD_TLS.desk_sync_ts = now_m
        _ensure_input_desktop()

    # Stage 0: fast path
    sent = _send_win_inputs(items)
    if sent > 0:
        _LAST_INPUT_DIAG["last_ret"] = sent
        _LAST_INPUT_DIAG["last_err"] = 0
        _LAST_INPUT_DIAG["last_evt"] = evt_type
        _LAST_INPUT_DIAG["last_ts"] = time.time()
        _LAST_INPUT_DIAG["last_stage"] = "direct"
        return sent

    err0 = int(ctypes.get_last_error())

    # Lightweight path for high-frequency mouse moves
    if not allow_heavy:
        if now_m - _LAST_MOVE_REBIND_TS >= 1.0:
            _LAST_MOVE_REBIND_TS = now_m
            _ensure_input_desktop()
            sent = _send_win_inputs(items)
            if sent > 0:
                _LAST_INPUT_DIAG["rebind_recoveries"] += 1
                _LAST_INPUT_DIAG["last_ret"] = sent
                _LAST_INPUT_DIAG["last_err"] = 0
                _LAST_INPUT_DIAG["last_evt"] = evt_type
                _LAST_INPUT_DIAG["last_ts"] = time.time()
                _LAST_INPUT_DIAG["last_stage"] = "move_rebind"
                return sent
        if px is not None and py is not None:
            try:
                user32.SetCursorPos(px, py)
            except Exception:
                pass
        return 0

    # Stage 1: If clicking a different window while current foreground window blocks SendInput (e.g. explorer.exe / ChsIME),
    # switch foreground to target_hwnd first so native SendInput immediately succeeds on target app!
    if evt_type == "down" and px is not None and py is not None:
        try:
            _, target_root = _deepest_window_at(px, py)
            fg_hwnd = int(user32.GetForegroundWindow() or 0)
            if target_root and target_root != fg_hwnd:
                try:
                    user32.AllowSetForegroundWindow(0xFFFFFFFF)
                except Exception:
                    pass
                if not user32.SetForegroundWindow(target_root):
                    try:
                        user32.SwitchToThisWindow(target_root, True)
                        user32.BringWindowToTop(target_root)
                    except Exception:
                        pass
                user32.SetCursorPos(px, py)
                tail = [items[-1]]
                sent = _send_win_inputs(tail)
                if sent > 0:
                    _LAST_INPUT_DIAG["focus_recoveries"] += 1
                    _LAST_INPUT_DIAG["last_ret"] = sent
                    _LAST_INPUT_DIAG["last_err"] = 0
                    _LAST_INPUT_DIAG["last_evt"] = evt_type
                    _LAST_INPUT_DIAG["last_ts"] = time.time()
                    _LAST_INPUT_DIAG["last_stage"] = "focus_switch"
                    return sent
        except Exception:
            pass

    # Stage 2: Rebind active input desktop + clear any stray BlockInput(TRUE)
    _ensure_input_desktop()
    try:
        user32.BlockInput(False)
    except Exception:
        pass
    sent = _send_win_inputs(items)
    if sent > 0:
        _LAST_INPUT_DIAG["rebind_recoveries"] += 1
        _LAST_INPUT_DIAG["last_ret"] = sent
        _LAST_INPUT_DIAG["last_err"] = 0
        _LAST_INPUT_DIAG["last_evt"] = evt_type
        _LAST_INPUT_DIAG["last_ts"] = time.time()
        _LAST_INPUT_DIAG["last_stage"] = "rebind"
        return sent

    # Stage 3: Unbundle multi-item batch (cInputs==1 per item) + brand-new clean Win32 thread retry
    if len(items) > 1:
        if px is not None and py is not None:
            try:
                user32.SetCursorPos(px, py)
            except Exception:
                pass
            tail = [items[-1]]
            sent = _send_win_inputs(tail)
            if sent == 0:
                sent, _ = _send_win_inputs_on_fresh_thread(tail)
            if sent > 0:
                _LAST_INPUT_DIAG["unbundle_recoveries"] += 1
                _LAST_INPUT_DIAG["last_ret"] = sent
                _LAST_INPUT_DIAG["last_err"] = 0
                _LAST_INPUT_DIAG["last_evt"] = evt_type
                _LAST_INPUT_DIAG["last_ts"] = time.time()
                _LAST_INPUT_DIAG["last_stage"] = "unbundle_mouse"
                return sent
        elif evt_type in ("key_down", "key_up", "key", "wheel", "release_all_mods", "reset_all_input"):
            ok_cnt = 0
            for single in items:
                s1 = _send_win_inputs([single])
                if s1 > 0:
                    ok_cnt += s1
            if ok_cnt > 0:
                _LAST_INPUT_DIAG["unbundle_recoveries"] += 1
                _LAST_INPUT_DIAG["last_ret"] = ok_cnt
                _LAST_INPUT_DIAG["last_err"] = 0
                _LAST_INPUT_DIAG["last_evt"] = evt_type
                _LAST_INPUT_DIAG["last_ts"] = time.time()
                _LAST_INPUT_DIAG["last_stage"] = "unbundle_single"
                return ok_cnt

    sent_ft, err_ft = _send_win_inputs_on_fresh_thread(items)
    if sent_ft > 0:
        _LAST_INPUT_DIAG["fresh_thread_recoveries"] += 1
        _LAST_INPUT_DIAG["last_ret"] = sent_ft
        _LAST_INPUT_DIAG["last_err"] = 0
        _LAST_INPUT_DIAG["last_evt"] = evt_type
        _LAST_INPUT_DIAG["last_ts"] = time.time()
        _LAST_INPUT_DIAG["last_stage"] = "fresh_thread"
        return sent_ft

    # Stage 4: Direct Win32 PostMessageW window-message fallback (rescues explorer.exe Taskbar/File Explorer/Desktop!)
    pm_ok = False
    if evt_type in ("down", "up") and px is not None and py is not None:
        pm_ok = _post_win_mouse_fallback(evt_type, btn, px, py)
    elif evt_type == "wheel" and wheel_deltas is not None:
        pm_ok = _post_win_wheel_fallback(wheel_deltas[0], wheel_deltas[1])
    elif evt_type in ("key_down", "key_up") and kb_fallback is not None:
        nvk, sc, fl = kb_fallback
        pm_ok = _post_win_key_fallback(nvk, sc, bool(fl & _KEYEVENTF_EXTENDEDKEY), bool(fl & _KEYEVENTF_KEYUP))
    if pm_ok:
        ctx_pm = _collect_foreground_context()
        _LAST_INPUT_DIAG.update(
            {
                "last_ret": 1,
                "last_err": 0,
                "last_evt": evt_type,
                "last_ts": time.time(),
                "last_stage": "postmsg",
                "fg_exe": ctx_pm["fg_exe"],
                "fg_title": ctx_pm["fg_title"],
                "fg_il": ctx_pm["fg_il"],
                "fg_uia": ctx_pm["fg_uia"],
                "self_il": ctx_pm["self_il"],
                "self_uia": ctx_pm["self_uia"],
                "cur_desk": ctx_pm["cur_desk"],
                "in_desk": ctx_pm["in_desk"],
                "postmsg_recoveries": int(_LAST_INPUT_DIAG.get("postmsg_recoveries", 0)) + 1,
            }
        )
        return 1

    # Stage 5: Record exact forensic diagnostics + one-shot legacy mouse_event/keybd_event fallback
    ctx = _collect_foreground_context()
    final_err = err_ft or err0
    _LAST_INPUT_DIAG.update(
        {
            "last_ret": 0,
            "last_err": final_err,
            "last_evt": evt_type,
            "last_ts": time.time(),
            "last_stage": "blocked",
            "fg_exe": ctx["fg_exe"],
            "fg_title": ctx["fg_title"],
            "fg_il": ctx["fg_il"],
            "fg_uia": ctx["fg_uia"],
            "self_il": ctx["self_il"],
            "self_uia": ctx["self_uia"],
            "cur_desk": ctx["cur_desk"],
            "in_desk": ctx["in_desk"],
            "zero_count": int(_LAST_INPUT_DIAG.get("zero_count", 0)) + 1,
        }
    )
    _RECENT_ZERO_LOG.append(
        {
            "ts": round(time.time(), 2),
            "evt": evt_type,
            "err": final_err,
            "fg_exe": ctx["fg_exe"],
            "fg_title": ctx["fg_title"],
            "fg_il": _format_il_pair(ctx["fg_il"], ctx["fg_uia"]),
            "self_il": _format_il_pair(ctx["self_il"], ctx["self_uia"]),
            "desk": f"{ctx['cur_desk']}/{ctx['in_desk']}",
        }
    )
    try:
        if mouse_flag:
            if px is not None and py is not None:
                user32.SetCursorPos(px, py)
            user32.mouse_event(int(mouse_flag), 0, 0, int(mouse_data) & 0xFFFFFFFF, 0)
            _LAST_INPUT_DIAG["legacy_fallbacks"] += 1
        elif kb_fallback is not None:
            nvk, sc, fl = kb_fallback
            user32.keybd_event(int(nvk) & 0xFF, int(sc) & 0xFF, int(fl), 0)
            _LAST_INPUT_DIAG["legacy_fallbacks"] += 1
    except Exception:
        pass
    return 0


def _win_is_vk_down(vk: int) -> bool:
    if not IS_WIN or user32 is None:
        return False
    try:
        return bool(user32.GetAsyncKeyState(vk) & 0x8000)
    except Exception:
        return False


def _append_win_mod_sync(mods: dict, batch: list) -> None:
    """Append atomic modifier keydown/keyup SendInput items so Ctrl/Shift/Alt/Win match Teacher's exact state."""
    if not isinstance(mods, dict):
        return
    for mod_key, left_vk, right_vk, gen_vk in (
        ("ctrl", 0xA2, 0xA3, 0x11),
        ("shift", 0xA0, 0xA1, 0x10),
        ("alt", 0xA4, 0xA5, 0x12),
        ("win", 0x5B, 0x5C, 0x5B),
    ):
        if mod_key not in mods:
            continue
        want = bool(mods.get(mod_key))
        l_down = _win_is_vk_down(left_vk)
        r_down = _win_is_vk_down(right_vk)
        g_down = l_down or r_down or _win_is_vk_down(gen_vk)
        if want and not g_down:
            batch.append(_build_win_kb_input(left_vk, keyup=False))
        elif (not want) and g_down:
            if l_down:
                batch.append(_build_win_kb_input(left_vk, keyup=True))
            if r_down and right_vk != left_vk:
                batch.append(_build_win_kb_input(right_vk, keyup=True))
            if (not l_down) and (not r_down):
                batch.append(_build_win_kb_input(left_vk, keyup=True))


_ELEVATE_REQ_CB = None


def set_elevate_request_callback(cb):
    global _ELEVATE_REQ_CB
    _ELEVATE_REQ_CB = cb


def exec_input_event(evt: dict) -> int:
    """Execute a normalized mouse/keyboard input event on the local desktop (Win32 64-bit SendInput / macOS Quartz).
    Returns number of injected Win32 input events (0 indicates UIPI/OS rejection; -1 for non-input/control events).
    """
    t = evt.get("type")
    if t == "request_elevate":
        cb_el = _ELEVATE_REQ_CB
        if callable(cb_el):
            try:
                cb_el()
            except Exception:
                pass
        return -1
    if t == "clipboard_lease":
        cb_clip = _CLIP_SYNC_CB
        if cb_clip is not None:
            try:
                cb_clip(
                    "lease",
                    {
                        "enabled": bool(evt.get("enabled")),
                        "mode": str(evt.get("mode") or "").strip().lower(),
                        "ttl": float(evt.get("ttl") or CLIP_LEASE_TTL_SEC),
                    },
                )
            except Exception:
                pass
        return -1
    if t == "clipboard_set":
        cb_clip = _CLIP_SYNC_CB
        if cb_clip is not None:
            try:
                cb_clip("write", evt)
            except Exception:
                pass
        return -1
    if t in ("control_mode", "control_keepalive"):
        mode = str(evt.get("mode") or "shared").strip().lower()
        cb = _REMOTE_CTRL_MODE_CB
        if cb is not None:
            try:
                cb(mode)
            except Exception:
                pass
        cb_clip = _CLIP_SYNC_CB
        if cb_clip is not None:
            try:
                if mode in ("view", "none"):
                    cb_clip("lease", {"enabled": False, "mode": mode})
                elif "clip_sync" in evt:
                    cb_clip(
                        "lease",
                        {
                            "enabled": bool(evt.get("clip_sync")) and mode in ("shared", "exclusive"),
                            "mode": mode,
                        },
                    )
            except Exception:
                pass
        return -1
    if IS_MAC:
        exec_input_event_mac(evt)
        return -1
    if not IS_WIN or user32 is None:
        return -1
    with _INPUT_LOCK:
        if t in ("move", "down", "up"):
            rx = max(0.0, min(1.0, float(evt.get("x", 0.0))))
            ry = max(0.0, min(1.0, float(evt.get("y", 0.0))))
            sw = max(1, int(user32.GetSystemMetrics(0)))
            sh = max(1, int(user32.GetSystemMetrics(1)))
            px = max(0, min(sw - 1, int(round(rx * (sw - 1)))))
            py = max(0, min(sh - 1, int(round(ry * (sh - 1)))))
            ax = int(round(rx * 65535.0))
            ay = int(round(ry * 65535.0))
            btn = evt.get("btn", "left")
            batch: list = []
            if t == "move":
                batch.append(_INPUT(type=_INPUT_MOUSE, ii=_INPUT_UNION(mi=_MOUSEINPUT(ax, ay, 0, 0x8001, 0, 0))))
                return _send_win_inputs_resilient(batch, evt_type="move", px=px, py=py, allow_heavy=False)
            elif t == "down":
                # Sync modifiers & release stuck mouse buttons as individual cInputs==1 SendInput calls
                # (avoids 360AntiHijack kernel driver dropping cInputs>=2 mouse batches!)
                mods_in = evt.get("mods")
                if isinstance(mods_in, dict):
                    m_sync = dict(mods_in)
                    m_sync.setdefault("win", False)
                else:
                    m_sync = {"win": False}
                pre_items: list = []
                _append_win_mod_sync(m_sync, pre_items)
                if btn == "left":
                    if _win_is_vk_down(0x01):
                        pre_items.append(_INPUT(type=_INPUT_MOUSE, ii=_INPUT_UNION(mi=_MOUSEINPUT(0, 0, 0, 0x0004, 0, 0))))
                    if _win_is_vk_down(0x02):
                        pre_items.append(_INPUT(type=_INPUT_MOUSE, ii=_INPUT_UNION(mi=_MOUSEINPUT(0, 0, 0, 0x0010, 0, 0))))
                    if _win_is_vk_down(0x04):
                        pre_items.append(_INPUT(type=_INPUT_MOUSE, ii=_INPUT_UNION(mi=_MOUSEINPUT(0, 0, 0, 0x0040, 0, 0))))
                elif btn == "right" and _win_is_vk_down(0x02):
                    pre_items.append(_INPUT(type=_INPUT_MOUSE, ii=_INPUT_UNION(mi=_MOUSEINPUT(0, 0, 0, 0x0010, 0, 0))))
                elif btn == "middle" and _win_is_vk_down(0x04):
                    pre_items.append(_INPUT(type=_INPUT_MOUSE, ii=_INPUT_UNION(mi=_MOUSEINPUT(0, 0, 0, 0x0040, 0, 0))))
                for pi in pre_items:
                    _send_win_inputs([pi])
                # Position pixel-accurately via SetCursorPos then inject pure single-item cInputs==1 BUTTON_DOWN!
                try:
                    user32.SetCursorPos(px, py)
                except Exception:
                    pass
                flag = 0x0008 if btn == "right" else (0x0020 if btn == "middle" else 0x0002)
                batch.append(_INPUT(type=_INPUT_MOUSE, ii=_INPUT_UNION(mi=_MOUSEINPUT(0, 0, 0, flag, 0, 0))))
                return _send_win_inputs_resilient(batch, evt_type="down", btn=btn, px=px, py=py, mouse_flag=flag)
            else:  # up
                try:
                    user32.SetCursorPos(px, py)
                except Exception:
                    pass
                flag = 0x0010 if btn == "right" else (0x0040 if btn == "middle" else 0x0004)
                batch.append(_INPUT(type=_INPUT_MOUSE, ii=_INPUT_UNION(mi=_MOUSEINPUT(0, 0, 0, flag, 0, 0))))
                return _send_win_inputs_resilient(batch, evt_type="up", btn=btn, px=px, py=py, mouse_flag=flag)
        elif t == "wheel":
            delta = int(evt.get("delta", 0))
            hdelta = int(evt.get("hdelta", 0))
            pre_mods: list = []
            _append_win_mod_sync(evt.get("mods"), pre_mods)
            for pm in pre_mods:
                _send_win_inputs([pm])
            sent_total = 0
            if delta != 0:
                s_v = _send_win_inputs_resilient(
                    [_INPUT(type=_INPUT_MOUSE, ii=_INPUT_UNION(mi=_MOUSEINPUT(0, 0, delta & 0xFFFFFFFF, 0x0800, 0, 0)))],
                    evt_type="wheel",
                    mouse_flag=0x0800,
                    mouse_data=delta,
                    wheel_deltas=(delta, 0),
                )
                sent_total += s_v
            if hdelta != 0:
                s_h = _send_win_inputs_resilient(
                    [_INPUT(type=_INPUT_MOUSE, ii=_INPUT_UNION(mi=_MOUSEINPUT(0, 0, hdelta & 0xFFFFFFFF, 0x1000, 0, 0)))],
                    evt_type="wheel",
                    mouse_flag=0x1000,
                    mouse_data=hdelta,
                    wheel_deltas=(0, hdelta),
                )
                sent_total += s_h
            return sent_total if (delta != 0 or hdelta != 0) else -1
        elif t in ("key_down", "key_up", "key"):
            vk = int(evt.get("vk", 0))
            scan = int(evt.get("scan", 0)) & 0xFF
            ext = bool(evt.get("ext", False))
            if 0 < vk < 255:
                batch = []
                # Atomic modifier synchronization before any non-modifier key_down so Qt6/JianyingPro shortcuts
                # (Ctrl+B, Ctrl+Z, Ctrl+Shift+Z, B, V, Space, Delete) never fail due to missed or stuck modifiers!
                if t in ("key_down", "key") and vk not in _MODIFIER_VKS:
                    _append_win_mod_sync(evt.get("mods"), batch)

                nvk = _normalize_win_vk(vk)
                sc, is_ext = _resolve_win_scan_ext(nvk, scan, ext)
                if t == "key_down":
                    batch.append(_build_win_kb_input(vk, scan=scan, ext=ext, keyup=False))
                    kb_fb = (nvk, sc, _KEYEVENTF_EXTENDEDKEY if is_ext else 0)
                elif t == "key_up":
                    batch.append(_build_win_kb_input(vk, scan=scan, ext=ext, keyup=True))
                    kb_fb = (nvk, sc, (_KEYEVENTF_EXTENDEDKEY if is_ext else 0) | _KEYEVENTF_KEYUP)
                else:
                    batch.append(_build_win_kb_input(vk, scan=scan, ext=ext, keyup=False))
                    batch.append(_build_win_kb_input(vk, scan=scan, ext=ext, keyup=True))
                    kb_fb = None
                return _send_win_inputs_resilient(batch, evt_type=t, kb_fallback=kb_fb)
            return -1
        elif t == "release_all_mods":
            # Only send KEYUP for modifiers currently pressed (avoids stray Alt KEYUP focusing window menu bars!)
            rel: list = []
            for mv in (0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5, 0x5B, 0x5C):
                if _win_is_vk_down(mv):
                    rel.append(_build_win_kb_input(mv, keyup=True))
            return _send_win_inputs_resilient(rel, evt_type="release_all_mods") if rel else -1
        elif t == "reset_all_input":
            # Full emergency release of ALL pressed mouse buttons + ALL modifier keys in one atomic SendInput!
            rel = []
            if _win_is_vk_down(0x01):
                rel.append(_INPUT(type=_INPUT_MOUSE, ii=_INPUT_UNION(mi=_MOUSEINPUT(0, 0, 0, 0x0004, 0, 0))))
            if _win_is_vk_down(0x02):
                rel.append(_INPUT(type=_INPUT_MOUSE, ii=_INPUT_UNION(mi=_MOUSEINPUT(0, 0, 0, 0x0010, 0, 0))))
            if _win_is_vk_down(0x04):
                rel.append(_INPUT(type=_INPUT_MOUSE, ii=_INPUT_UNION(mi=_MOUSEINPUT(0, 0, 0, 0x0040, 0, 0))))
            for mv in (0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5, 0x5B, 0x5C):
                if _win_is_vk_down(mv):
                    rel.append(_build_win_kb_input(mv, keyup=True))
            return _send_win_inputs_resilient(rel, evt_type="reset_all_input") if rel else -1
        return -1


class _ReuseThreadingHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class StudentPcmHub:
    """Shared multi-client 48kHz stereo s16le WASAPI loopback broadcaster on Student PC.
    - Opens ALL active wideband WASAPI loopback endpoints simultaneously (idle endpoints fire 0 callbacks = 0% CPU),
      so audio from JianyingPro / browsers / apps outputting to headphones, HDMI monitor, OR default speaker is ALWAYS captured!
    - Supports both paInt16 and paFloat32 fallback, resampling any native rate (44.1/48/96kHz, mono/stereo/5.1/7.1) to 48kHz stereo.
    - Detects hot-plugged headphones/speakers via winmm.waveOutGetNumDevs() and self-heals dead streams automatically.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._clients: set = set()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._idle_timer: threading.Timer | None = None

    @staticmethod
    def _to_stereo_48k(raw: bytes, in_ch: int, in_rate: int, target_rate: int = 48000, is_float32: bool = False):
        if is_float32:
            arr_f = np.frombuffer(raw, dtype=np.float32)
            if in_ch <= 1:
                if len(arr_f) <= 0:
                    return np.empty((0, 2), dtype=np.int16)
                stereo_f = np.repeat(arr_f[:, None], 2, axis=1)
            else:
                frames = len(arr_f) // in_ch
                if frames <= 0:
                    return np.empty((0, 2), dtype=np.int16)
                stereo_f = arr_f[: frames * in_ch].reshape(frames, in_ch)[:, :2]
            stereo = np.clip(stereo_f * 32767.0, -32768.0, 32767.0).astype(np.int16)
        else:
            arr = np.frombuffer(raw, dtype=np.int16)
            if in_ch <= 1:
                if len(arr) <= 0:
                    return np.empty((0, 2), dtype=np.int16)
                stereo = np.repeat(arr[:, None], 2, axis=1)
            else:
                frames = len(arr) // in_ch
                if frames <= 0:
                    return np.empty((0, 2), dtype=np.int16)
                stereo = arr[: frames * in_ch].reshape(frames, in_ch)[:, :2]
        if in_rate != target_rate and len(stereo) > 1:
            n_out = max(1, int(round(len(stereo) * target_rate / float(in_rate))))
            x_old = np.linspace(0.0, 1.0, len(stereo), endpoint=False)
            x_new = np.linspace(0.0, 1.0, n_out, endpoint=False)
            left = np.interp(x_new, x_old, stereo[:, 0].astype(np.float32))
            right = np.interp(x_new, x_old, stereo[:, 1].astype(np.float32))
            stereo = np.stack([left, right], axis=1).clip(-32768, 32767).astype(np.int16)
        return stereo

    @staticmethod
    def _mix_chunks(chunks: list, n: int) -> bytes:
        """Mix 0..K stereo int16 arrays into an exact (n, 2) s16le byte buffer without clipping."""
        if not chunks:
            return b"\x00" * (n * 4)
        padded = []
        for c in chunks:
            if len(c) == 0:
                continue
            if len(c) < n:
                pad = np.zeros((n - len(c), 2), dtype=np.int16)
                padded.append(np.concatenate([c, pad], axis=0))
            elif len(c) > n:
                padded.append(c[:n])
            else:
                padded.append(c)
        if not padded:
            return b"\x00" * (n * 4)
        if len(padded) == 1:
            return padded[0].tobytes()
        acc = np.zeros((n, 2), dtype=np.int32)
        for c in padded:
            acc += c.astype(np.int32)
        return np.clip(acc, -32768, 32767).astype(np.int16).tobytes()

    def add_client(self, q) -> bool:
        with self._lock:
            if self._idle_timer is not None:
                self._idle_timer.cancel()
                self._idle_timer = None
            self._clients.add(q)
            if self._thread is None or not self._thread.is_alive():
                self._stop.clear()
                self._thread = threading.Thread(target=self._run, daemon=True)
                self._thread.start()
        return True

    def remove_client(self, q) -> None:
        with self._lock:
            self._clients.discard(q)
            if not self._clients and self._idle_timer is None:
                self._idle_timer = threading.Timer(1.5, self._stop_if_idle)
                self._idle_timer.daemon = True
                self._idle_timer.start()

    def _stop_if_idle(self) -> None:
        with self._lock:
            if not self._clients:
                self._stop.set()

    def stop(self) -> None:
        with self._lock:
            self._stop.set()
            qs = list(self._clients)
            self._clients.clear()
        for q in qs:
            try:
                q.put_nowait(None)
            except Exception:
                pass

    def _broadcast(self, chunk: bytes) -> None:
        import queue as _q
        with self._lock:
            qs = list(self._clients)
        for q in qs:
            try:
                q.put_nowait(chunk)
            except _q.Full:
                try:
                    q.get_nowait()
                except _q.Empty:
                    pass
                try:
                    q.put_nowait(chunk)
                except _q.Full:
                    pass

    def _run(self) -> None:
        p = None
        streams: list = []
        _winmm = None
        try:
            target_rate = 48000
            tick_frames = 480  # 10ms @ 48kHz
            max_buf_frames = target_rate // 10  # ~100ms per-device cap

            ring_lock = threading.Lock()
            # List of (ring_deque, ring_len_list, stream_obj)
            active_slots: list[tuple[collections.deque, list[int], object]] = []
            silence = b"\x00" * (tick_frames * 2 * 2)

            def _pull(n: int) -> bytes:
                pulled = []
                with ring_lock:
                    for ring, rlen, _st in active_slots:
                        if rlen[0] <= 0:
                            continue
                        parts = []
                        need = n
                        while need > 0 and ring:
                            head = ring[0]
                            if len(head) <= need:
                                parts.append(ring.popleft())
                                rlen[0] -= len(head)
                                need -= len(head)
                            else:
                                parts.append(head[:need])
                                ring[0] = head[need:]
                                rlen[0] -= need
                                need = 0
                        if parts:
                            pulled.append(np.concatenate(parts, axis=0) if len(parts) > 1 else parts[0])
                if not pulled:
                    return silence
                return self._mix_chunks(pulled, n)

            def _close_win_pa():
                nonlocal p, streams
                with ring_lock:
                    active_slots.clear()
                for st in streams:
                    try:
                        if hasattr(st, "stop_stream"):
                            st.stop_stream()
                        else:
                            st.stop()
                        st.close()
                    except Exception:
                        pass
                streams = []
                if p is not None:
                    try:
                        p.terminate()
                    except Exception:
                        pass
                    p = None

            def _open_win_loopbacks():
                nonlocal p, streams
                import pyaudiowpatch as pyaudio

                _close_win_pa()
                p = pyaudio.PyAudio()
                def_lb = None
                try:
                    def_lb = p.get_default_wasapi_loopback()
                except Exception:
                    try:
                        wasapi = p.get_host_api_info_by_type(pyaudio.paWASAPI)
                        default_spk = p.get_device_info_by_index(wasapi["defaultOutputDevice"])
                        def_name = str(default_spk.get("name", ""))
                        for d in p.get_loopback_device_info_generator():
                            if def_name and def_name in str(d.get("name", "")):
                                def_lb = d
                                break
                    except Exception:
                        def_lb = None

                all_lbs = list(p.get_loopback_device_info_generator())
                # Prefer wideband (>=16kHz) stereo endpoints; skip 8kHz Bluetooth Hands-Free AG unless nothing else exists
                wideband = [
                    d for d in all_lbs
                    if int(d.get("defaultSampleRate", 0)) >= 16000
                    and "hands-free" not in str(d.get("name", "")).lower()
                ]
                pool = wideband if wideband else all_lbs

                ordered_lbs = []
                seen_idx: set[int] = set()
                # ALWAYS include the actual Windows default speaker loopback first (even if Bluetooth Hands-Free!)
                if def_lb is not None:
                    di = int(def_lb.get("index", -1))
                    if di >= 0:
                        ordered_lbs.append(def_lb)
                        seen_idx.add(di)
                for d in pool:
                    di = int(d.get("index", -1))
                    if di >= 0 and di not in seen_idx:
                        ordered_lbs.append(d)
                        seen_idx.add(di)

                # Open up to 6 simultaneous active WASAPI loopback endpoints (idle endpoints fire 0 callbacks)
                for cand in ordered_lbs[:6]:
                    c_rate = int(cand.get("defaultSampleRate") or 48000)
                    c_ch = max(1, int(cand.get("maxInputChannels") or 2))
                    dev_ring: collections.deque = collections.deque()
                    dev_len = [0]

                    opened_st = None
                    for fmt, is_f32 in ((pyaudio.paInt16, False), (pyaudio.paFloat32, True)):
                        try:
                            def _make_cb(ch_v=c_ch, rate_v=c_rate, f32_v=is_f32, r_obj=dev_ring, l_obj=dev_len):
                                def _cb(in_data, frame_count, time_info, status):
                                    try:
                                        st = self._to_stereo_48k(in_data, ch_v, rate_v, target_rate, is_float32=f32_v)
                                        if len(st) > 0:
                                            with ring_lock:
                                                r_obj.append(st)
                                                l_obj[0] += len(st)
                                                while l_obj[0] > max_buf_frames and len(r_obj) > 1:
                                                    dropped = r_obj.popleft()
                                                    l_obj[0] -= len(dropped)
                                    except Exception:
                                        pass
                                    return (None, pyaudio.paContinue)
                                return _cb

                            st_try = p.open(
                                format=fmt,
                                channels=c_ch,
                                rate=c_rate,
                                input=True,
                                input_device_index=int(cand["index"]),
                                frames_per_buffer=max(128, int(c_rate * 0.01)),
                                stream_callback=_make_cb(),
                            )
                            st_try.start_stream()
                            opened_st = st_try
                            break
                        except Exception:
                            continue
                    if opened_st is not None:
                        streams.append(opened_st)
                        with ring_lock:
                            active_slots.append((dev_ring, dev_len, opened_st))

            init_num_devs = -1
            if IS_WIN:
                try:
                    _winmm = ctypes.windll.winmm
                    _winmm.timeBeginPeriod(1)
                    init_num_devs = int(_winmm.waveOutGetNumDevs())
                except Exception:
                    _winmm = None
                _open_win_loopbacks()
            else:
                # macOS / POSIX CoreAudio input via sounddevice (prefers BlackHole/Loopback virtual device)
                import sounddevice as sd

                devs = sd.query_devices()
                chosen = None
                chosen_idx = None
                for i, d in enumerate(devs):
                    if int(d.get("max_input_channels", 0)) > 0:
                        nm = str(d.get("name", "")).lower()
                        if any(k in nm for k in ("blackhole", "loopback", "soundflower", "vb-cable", "virtual", "aggregate")):
                            chosen = d
                            chosen_idx = i
                            break
                if chosen is None:
                    try:
                        di = sd.default.device[0]
                        if di is not None and di >= 0 and int(devs[di].get("max_input_channels", 0)) > 0:
                            chosen = devs[di]
                            chosen_idx = di
                    except Exception:
                        pass
                if chosen is None:
                    return

                in_rate = int(chosen.get("default_samplerate", 48000))
                in_ch = min(2, max(1, int(chosen.get("max_input_channels", 2))))
                dev_ring = collections.deque()
                dev_len = [0]

                def _sd_cb(indata, frames, time_info, status):
                    try:
                        st = self._to_stereo_48k(bytes(indata), in_ch, in_rate, target_rate)
                        if len(st) > 0:
                            with ring_lock:
                                dev_ring.append(st)
                                dev_len[0] += len(st)
                                while dev_len[0] > max_buf_frames and len(dev_ring) > 1:
                                    dropped = dev_ring.popleft()
                                    dev_len[0] -= len(dropped)
                    except Exception:
                        pass

                st_sd = sd.RawInputStream(
                    samplerate=in_rate,
                    channels=in_ch,
                    dtype="int16",
                    device=chosen_idx,
                    blocksize=max(128, int(in_rate * 0.01)),
                    callback=_sd_cb,
                )
                st_sd.start()
                streams.append(st_sd)
                with ring_lock:
                    active_slots.append((dev_ring, dev_len, st_sd))

            tick_sec = tick_frames / float(target_rate)
            next_t = time.perf_counter()
            tick_count = 0
            while not self._stop.is_set():
                now = time.perf_counter()
                if now < next_t:
                    rem = next_t - now
                    time.sleep(rem - 0.001 if rem > 0.002 else 0.0005)
                    continue
                next_t += tick_sec
                if now - next_t > 0.2:
                    next_t = now
                self._broadcast(_pull(tick_frames))
                tick_count += 1
                # Periodically (~2.5s) detect headphone plug/unplug or dead WASAPI streams and self-heal
                if IS_WIN and (tick_count % 250 == 0):
                    need_reopen = False
                    if _winmm is not None:
                        try:
                            cur_devs = int(_winmm.waveOutGetNumDevs())
                            if cur_devs != init_num_devs:
                                init_num_devs = cur_devs
                                need_reopen = True
                        except Exception:
                            pass
                    if not need_reopen:
                        if not streams:
                            need_reopen = True
                        else:
                            try:
                                if not all(bool(s.is_active()) for s in streams):
                                    need_reopen = True
                            except Exception:
                                need_reopen = True
                    if need_reopen:
                        try:
                            _open_win_loopbacks()
                        except Exception:
                            pass
        except Exception:
            pass
        finally:
            if _winmm is not None:
                try:
                    _winmm.timeEndPeriod(1)
                except Exception:
                    pass
            for st in streams:
                try:
                    if hasattr(st, "stop_stream"):
                        st.stop_stream()
                    else:
                        st.stop()
                    st.close()
                except Exception:
                    pass
            if p is not None:
                try:
                    p.terminate()
                except Exception:
                    pass


class RemoteControlServer:
    """Lightweight HTTP server on Student PC allowing Teacher to view screen & send mouse/keyboard input."""

    def __init__(self, port: int, allowed_teacher_ip: str, diag_provider=None, clipboard_handler=None):
        self.port = port
        self.allowed_teacher_ip = allowed_teacher_ip
        self.diag_provider = diag_provider
        self.clipboard_handler = clipboard_handler
        self.nvenc_streamer = StudentNvencStreamer(include_audio=True)
        self.video_streamer = StudentNvencStreamer(include_audio=False)
        self.audio_streamer = StudentAudioStreamer(self.nvenc_streamer)
        self.pcm_hub = StudentPcmHub()
        self._server = None

    def start(self):
        parent = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def setup(self):
                try:
                    self.connection.settimeout(30.0)
                except Exception:
                    pass
                super().setup()

            def log_message(self, format, *args):
                pass

            def _is_allowed(self) -> bool:
                ip = self.client_address[0]
                return ip in (parent.allowed_teacher_ip, "127.0.0.1")

            def do_GET(self):
                if not self._is_allowed():
                    self.send_response(403)
                    self.send_header("Content-Length", "0")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    return
                if self.path == "/version":
                    prof = parent.nvenc_streamer.detected_profile or "auto"
                    priv = "admin" if is_admin() else "user"
                    body = f"{APP_VERSION} ({prof}, {priv})".encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                if self.path == "/input_diag":
                    extra = None
                    if callable(parent.diag_provider):
                        try:
                            extra = parent.diag_provider()
                        except Exception:
                            extra = None
                    body = json.dumps(_collect_input_diag(extra=extra), ensure_ascii=False).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                if self.path.startswith("/clipboard_file?"):
                    handler = parent.clipboard_handler
                    if not callable(handler) or not handler("allowed", None):
                        body = b'{"ok":false,"error":"clipboard_sync_disabled"}'
                        self.send_response(403)
                        self.send_header("Content-Type", "application/json; charset=utf-8")
                        self.send_header("Cache-Control", "no-store")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                    qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                    tok = str(qs.get("token", [""])[0] or "").strip()
                    try:
                        eid = int(qs.get("id", ["-1"])[0])
                    except Exception:
                        eid = -1
                    fpath = handler("get_file", {"token": tok, "id": eid})
                    if fpath is None or not Path(fpath).is_file():
                        self.send_response(404)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    try:
                        fsize = int(Path(fpath).stat().st_size)
                        self.send_response(200)
                        self.send_header("Content-Type", "application/octet-stream")
                        self.send_header("Cache-Control", "no-store")
                        self.send_header("Content-Length", str(fsize))
                        self.end_headers()
                        with open(fpath, "rb") as fp:
                            while True:
                                if not handler("allowed", None):
                                    break
                                chunk = fp.read(1048576)
                                if not chunk:
                                    break
                                self.wfile.write(chunk)
                    except Exception:
                        pass
                    return

                if self.path == "/clipboard" or self.path.startswith("/clipboard?"):
                    handler = parent.clipboard_handler
                    if not callable(handler) or not handler("allowed", None):
                        body = b'{"ok":false,"error":"clipboard_sync_disabled"}'
                        self.send_response(403)
                        self.send_header("Content-Type", "application/json; charset=utf-8")
                        self.send_header("Cache-Control", "no-store")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                    qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                    since_h = str(qs.get("since", [""])[0] or "").strip()
                    try:
                        since_seq = int(qs.get("since_seq", ["-1"])[0])
                    except Exception:
                        since_seq = -1
                    try:
                        res = handler("read", {"since": since_h, "since_seq": since_seq})
                        if not isinstance(res, dict):
                            body = b'{"ok":false,"error":"clipboard_sync_disabled"}'
                            self.send_response(403)
                            self.send_header("Content-Type", "application/json; charset=utf-8")
                            self.send_header("Cache-Control", "no-store")
                            self.send_header("Content-Length", str(len(body)))
                            self.end_headers()
                            self.wfile.write(body)
                            return
                        body = json.dumps(res, ensure_ascii=False).encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json; charset=utf-8")
                        self.send_header("Cache-Control", "no-store")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                    except Exception:
                        self.send_response(500)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                    return

                if self.path == "/screen_info":
                    if IS_WIN and user32 is not None:
                        sw, sh = int(user32.GetSystemMetrics(0)), int(user32.GetSystemMetrics(1))
                    else:
                        sw, sh = get_mac_screen_size()
                    info = json.dumps({"w": sw, "h": sh}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(info)))
                    self.end_headers()
                    self.wfile.write(info)
                    return

                if self.path.startswith("/video.ts"):
                    import queue as _q
                    qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                    qual = qs.get("q", ["hd"])[0]
                    # Share pre-detected encoder profile so zero-audio stream starts instantaneously!
                    if parent.nvenc_streamer.detected_profile and not parent.video_streamer.detected_profile:
                        parent.video_streamer.detected_profile = parent.nvenc_streamer.detected_profile
                    try:
                        self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    except Exception:
                        pass
                    q: _q.Queue = _q.Queue(maxsize=256)
                    if not parent.video_streamer.add_client(q, quality=qual):
                        self.send_response(503)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    self.send_response(200)
                    self.send_header("Content-Type", "video/mp2t")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    try:
                        while True:
                            chunk = q.get(timeout=5.0)
                            if chunk is None:
                                break
                            self.wfile.write(chunk)
                            self.wfile.flush()
                    except Exception:
                        pass
                    finally:
                        parent.video_streamer.remove_client(q)
                    return

                if self.path.startswith("/audio.ts"):
                    import queue as _q
                    try:
                        self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    except Exception:
                        pass
                    q: _q.Queue = _q.Queue(maxsize=128)
                    if not parent.audio_streamer.add_client(q):
                        self.send_response(503)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    self.send_response(200)
                    self.send_header("Content-Type", "video/mp2t")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    try:
                        while True:
                            chunk = q.get(timeout=5.0)
                            if chunk is None:
                                break
                            self.wfile.write(chunk)
                            self.wfile.flush()
                    except Exception:
                        pass
                    finally:
                        parent.audio_streamer.remove_client(q)
                    return

                if self.path.startswith("/live.ts"):
                    import queue as _q
                    qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                    qual = qs.get("q", ["hd"])[0]
                    try:
                        self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    except Exception:
                        pass
                    q: _q.Queue = _q.Queue(maxsize=2048)
                    if not parent.nvenc_streamer.add_client(q, quality=qual):
                        self.send_response(503)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    self.send_response(200)
                    self.send_header("Content-Type", "video/mp2t")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    try:
                        while True:
                            chunk = q.get(timeout=5.0)
                            if chunk is None:
                                break
                            self.wfile.write(chunk)
                            self.wfile.flush()
                    except Exception:
                        pass
                    finally:
                        parent.nvenc_streamer.remove_client(q)
                    return

                if self.path.startswith("/screen.jpg"):
                    try:
                        # Native full-resolution crisp JPEG (Q88) for remote control
                        jpg = capture_jpeg(max_width=0, quality=88)
                        self.send_response(200)
                        self.send_header("Content-Type", "image/jpeg")
                        self.send_header("Content-Length", str(len(jpg)))
                        self.end_headers()
                        self.wfile.write(jpg)
                    except Exception:
                        self.send_response(500)
                        self.end_headers()
                    return

                if self.path.startswith("/stream.mjpeg"):
                    self._stream_mjpeg()
                    return

                if self.path.startswith("/audio.pcm"):
                    self._stream_student_audio()
                    return
                self.send_response(404)
                self.end_headers()

            def _stream_mjpeg(self):
                """Zero-buffer low-latency MJPEG stream of student's desktop (~25-35ms glass-to-glass)."""
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                qual = qs.get("q", ["hd"])[0]
                if qual == "fast":
                    max_w, jpeg_q, sub = 1280, 74, 1
                elif qual == "ultra":
                    max_w, jpeg_q, sub = 0, 92, 0
                else:
                    max_w, jpeg_q, sub = 0, 84, 0
                try:
                    self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                except Exception:
                    pass
                self.send_response(200)
                self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.end_headers()
                try:
                    sct = None
                    try:
                        sct = mss.mss()
                    except Exception:
                        sct = None
                    try:
                        while True:
                            t0 = time.perf_counter()
                            img = capture_screen_pil(sct=sct)
                            if max_w and img.width > max_w:
                                nh = int(img.height * (max_w / float(img.width)))
                                img = img.resize((max_w, nh), Image.Resampling.BILINEAR)
                            buf = io.BytesIO()
                            img.save(buf, format="JPEG", quality=jpeg_q, subsampling=sub)
                            jpg = buf.getvalue()
                            packet = (
                                b"--frame\r\n"
                                b"Content-Type: image/jpeg\r\n"
                                + f"Content-Length: {len(jpg)}\r\n\r\n".encode("ascii")
                                + jpg
                                + b"\r\n"
                            )
                            self.wfile.write(packet)
                            self.wfile.flush()
                            elapsed = time.perf_counter() - t0
                            if elapsed < 0.015:
                                time.sleep(0.015 - elapsed)
                    finally:
                        if sct is not None:
                            try:
                                sct.close()
                            except Exception:
                                pass
                except Exception:
                    pass

            def _stream_student_audio(self):
                """Clean 48kHz stereo s16le WASAPI loopback PCM streamer via shared StudentPcmHub."""
                import queue as _q
                try:
                    self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 32768)
                except Exception:
                    pass
                q: _q.Queue = _q.Queue(maxsize=16)
                parent.pcm_hub.add_client(q)
                self.send_response(200)
                self.send_header("Content-Type", "audio/L16; rate=48000; channels=2")
                self.send_header("X-Audio-Rate", "48000")
                self.send_header("X-Audio-Channels", "2")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.end_headers()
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
                    parent.pcm_hub.remove_client(q)

            def do_POST(self):
                if not self._is_allowed():
                    self.send_response(403)
                    self.send_header("Content-Length", "0")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    return
                if self.path.startswith("/clipboard_file?"):
                    handler = parent.clipboard_handler
                    if not callable(handler) or not handler("allowed", None):
                        body = b'{"ok":false,"error":"clipboard_sync_disabled"}'
                        self.send_response(403)
                        self.send_header("Content-Type", "application/json; charset=utf-8")
                        self.send_header("Cache-Control", "no-store")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                    qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                    tok = str(qs.get("token", [""])[0] or "").strip()
                    try:
                        eid = int(qs.get("id", ["-1"])[0])
                    except Exception:
                        eid = -1
                    fpath = handler("get_file", {"token": tok, "id": eid})
                    if fpath is None or not Path(fpath).is_file():
                        self.send_response(404)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    try:
                        fsize = int(Path(fpath).stat().st_size)
                        self.send_response(200)
                        self.send_header("Content-Type", "application/octet-stream")
                        self.send_header("Cache-Control", "no-store")
                        self.send_header("Content-Length", str(fsize))
                        self.end_headers()
                        with open(fpath, "rb") as fp:
                            while True:
                                if not handler("allowed", None):
                                    break
                                chunk = fp.read(1048576)
                                if not chunk:
                                    break
                                self.wfile.write(chunk)
                    except Exception:
                        pass
                    return

                if self.path == "/clipboard" or self.path.startswith("/clipboard?"):
                    handler = parent.clipboard_handler
                    if not callable(handler) or not handler("allowed", None):
                        body = b'{"ok":false,"error":"clipboard_sync_disabled"}'
                        self.send_response(403)
                        self.send_header("Content-Type", "application/json; charset=utf-8")
                        self.send_header("Cache-Control", "no-store")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                    length = int(self.headers.get("Content-Length", "0"))
                    if length <= 0 or length > (MAX_CLIP_IMAGE_B64_LEN + 65536):
                        self.send_response(413 if length > 0 else 400)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    try:
                        raw = json.loads(self.rfile.read(length).decode("utf-8"))
                        norm = normalize_clip_payload(raw)
                        if norm is None:
                            self.send_response(400)
                            self.send_header("Content-Length", "0")
                            self.end_headers()
                            return
                        res = handler("write", norm)
                        if isinstance(res, dict) and res.get("ok"):
                            body = json.dumps(res, ensure_ascii=False).encode("utf-8")
                            self.send_response(200)
                            self.send_header("Content-Type", "application/json; charset=utf-8")
                            self.send_header("Cache-Control", "no-store")
                            self.send_header("Content-Length", str(len(body)))
                            self.end_headers()
                            self.wfile.write(body)
                        elif isinstance(res, dict) and res.get("error") == "clipboard_sync_disabled":
                            body = b'{"ok":false,"error":"clipboard_sync_disabled"}'
                            self.send_response(403)
                            self.send_header("Content-Type", "application/json; charset=utf-8")
                            self.send_header("Content-Length", str(len(body)))
                            self.end_headers()
                            self.wfile.write(body)
                        else:
                            self.send_response(500)
                            self.send_header("Content-Length", "0")
                            self.end_headers()
                    except Exception:
                        self.send_response(400)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                    return
                if self.path == "/input":
                    length = int(self.headers.get("Content-Length", "0"))
                    try:
                        evt = json.loads(self.rfile.read(length).decode("utf-8"))
                        sent = self._exec_input(evt)
                        evt_t = evt.get("type")
                        is_ctrl_evt = evt_t in ("control_mode", "control_keepalive", "clipboard_lease", "clipboard_set", "request_elevate")
                        d: dict = {}
                        stage_s = ""
                        if not is_ctrl_evt:
                            with _INPUT_LOCK:
                                d = dict(_LAST_INPUT_DIAG)
                            stage_s = str(d.get("last_stage", ""))
                            # Catch Windows kernel silent UIPI drop (SendInput returns 1 even though 0x2000 -> 0x3000 was discarded!)
                            if sent > 0 and stage_s == "direct" and evt_t in ("down", "key_down", "wheel"):
                                uipi = _detect_silent_uipi_mismatch(evt)
                                if uipi is not None:
                                    sent = 0
                                    stage_s = uipi["stage"]
                                    d.update(
                                        {
                                            "last_ret": 0,
                                            "last_err": 5,
                                            "last_evt": str(evt_t),
                                            "last_ts": time.time(),
                                            "last_stage": stage_s,
                                            "fg_exe": uipi["fg_exe"],
                                            "fg_title": uipi["fg_title"],
                                            "fg_il": uipi["fg_il"],
                                            "fg_uia": uipi["fg_uia"],
                                            "self_il": uipi["self_il"],
                                            "self_uia": uipi["self_uia"],
                                            "cur_desk": uipi["cur_desk"],
                                            "in_desk": uipi["in_desk"],
                                        }
                                    )
                                    with _INPUT_LOCK:
                                        _LAST_INPUT_DIAG.update(d)
                                        _LAST_INPUT_DIAG["zero_count"] = int(_LAST_INPUT_DIAG.get("zero_count", 0)) + 1
                        self.send_response(200)
                        self.send_header("X-SendInput", str(sent))
                        if not is_ctrl_evt:
                            if stage_s == "postmsg":
                                self.send_header("X-SendInput-Stage", "postmsg")
                                self.send_header("X-Fg-Exe", urllib.parse.quote(str(d.get("fg_exe", "")), safe=".-_"))
                            elif sent == 0:
                                self.send_header("X-SendInput-Stage", stage_s or "blocked")
                                self.send_header("X-SendInput-Err", str(d.get("last_err", 0)))
                                self.send_header("X-Self-Admin", "1" if is_admin() else "0")
                                fg_exe_q = urllib.parse.quote(str(d.get("fg_exe", "")), safe=".-_")
                                self.send_header("X-Fg-Exe", fg_exe_q)
                                self.send_header("X-Fg-IL", _format_il_pair(int(d.get("fg_il", -1)), int(d.get("fg_uia", -1))))
                                self.send_header("X-Self-IL", _format_il_pair(int(d.get("self_il", -1)), int(d.get("self_uia", -1))))
                                desk_q = urllib.parse.quote(f"{d.get('cur_desk', '')}/{d.get('in_desk', '')}", safe="/.-_")
                                self.send_header("X-Desk", desk_q)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                    except Exception:
                        self.send_response(400)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                    return
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def _exec_input(self, evt: dict) -> int:
                return exec_input_event(evt)

        try:
            self._server = _ReuseThreadingHTTPServer(("0.0.0.0", self.port), Handler)
            threading.Thread(target=self._server.serve_forever, daemon=True).start()
        except Exception:
            pass

    def stop(self):
        if self._server:
            try:
                self._server.shutdown()
                self._server.server_close()
            except Exception:
                pass
            self._server = None


class BlackScreenOverlay(QWidget):
    def __init__(self):
        super().__init__()
        self.unlock_password = "admin"
        self._unlocking = False
        self.setWindowFlags(Qt.WindowStaysOnTopHint | Qt.FramelessWindowHint | Qt.Tool)
        self.setStyleSheet("background-color: #000000;")
        lay = QVBoxLayout(self)
        self.lbl = QLabel("老师已开启黑屏安静，请专注听讲")
        self.lbl.setAlignment(Qt.AlignCenter)
        self.lbl.setStyleSheet("color: #ffffff; font-size: 36px; font-weight: bold; font-family: 'Microsoft YaHei UI';")
        lay.addWidget(self.lbl)

    def show_lock(self, text: str, password: str = "admin"):
        self.unlock_password = password
        self.lbl.setText(text or "请专注听讲")
        screens = QGuiApplication.screens()
        if len(screens) > 1:
            virt = screens[0].geometry()
            for sc in screens[1:]:
                virt = virt.united(sc.geometry())
            self.setGeometry(virt)
            self.show()
        else:
            self.showFullScreen()
        self.raise_()
        self.activateWindow()

    def keyPressEvent(self, event):
        if (
            event.modifiers() == (Qt.ControlModifier | Qt.AltModifier | Qt.ShiftModifier)
            and event.key() == Qt.Key_U
        ):
            self._unlocking = True
            try:
                pwd, ok = QInputDialog.getText(self, "教师紧急解锁", "输入解锁密码：", echo=QInputDialog.Password)
                if ok and pwd == self.unlock_password:
                    self.hide()
                    return
            finally:
                self._unlocking = False
        event.ignore()

    def closeEvent(self, event):
        event.ignore()


class ExclusiveControlBanner(QWidget):
    """Non-intrusive, click-through Apple-style pill shown at top-center while Teacher has Exclusive Control."""

    SHADOW_PAD = 10

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowStaysOnTopHint
            | Qt.FramelessWindowHint
            | Qt.Tool
            | Qt.WindowTransparentForInput
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAutoFillBackground(False)

        lay = QHBoxLayout(self)
        pad = self.SHADOW_PAD
        lay.setContentsMargins(pad + 14, pad + 7, pad + 16, pad + 7)
        lay.setSpacing(8)

        dot = QFrame(self)
        dot.setFixedSize(8, 8)
        dot.setStyleSheet("background: #FF453A; border-radius: 4px; border: none;")
        lay.addWidget(dot)

        lbl = QLabel("老师正在全权控制中（本地键鼠已暂时锁定）", self)
        lbl.setStyleSheet(
            "background: transparent; color: #F5F5F7; font-family: 'Microsoft YaHei UI'; "
            "font-size: 12px; font-weight: 600;"
        )
        lay.addWidget(lbl)
        self.adjustSize()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        pad = float(self.SHADOW_PAD)
        rect = QRectF(pad, pad, max(20.0, self.width() - pad * 2.0), max(20.0, self.height() - pad * 2.0))
        r = rect.height() / 2.0
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, 26))
        p.drawRoundedRect(rect.adjusted(-2.0, 1.0, 2.0, 4.0), r + 2.0, r + 2.0)
        p.setBrush(QColor(28, 28, 30, 232))
        p.setPen(QPen(QColor(255, 69, 58, 170), 1.1))
        p.drawRoundedRect(rect, r, r)

    def show_top_center(self):
        self.adjustSize()
        sc = QGuiApplication.primaryScreen()
        if sc is not None:
            g = sc.availableGeometry()
            x = g.left() + (g.width() - self.width()) // 2
            y = g.top() + 8
            self.move(x, y)
        self.show()
        self.raise_()


class HomeworkSubmitDialog(QDialog):
    progress_changed = Signal(int, str)
    upload_finished = Signal(int, list)

    def __init__(self, upload_url: str, student_name: str):
        super().__init__()
        self.upload_url = upload_url
        self.student_name = student_name
        # One group of (rel_path, full_path) entries per QListWidget row so removing a folder removes ALL its files!
        self.item_groups: list[list[tuple[str, str]]] = []
        self._uploading = False
        self._cancel_event = threading.Event()
        self.setWindowTitle("提交作业给老师")
        self.resize(520, 400)
        # Explicit standard window chrome with Close & Minimize buttons, NO permanent topmost trap!
        self.setWindowFlags(
            Qt.Window
            | Qt.WindowTitleHint
            | Qt.WindowSystemMenuHint
            | Qt.WindowCloseButtonHint
            | Qt.WindowMinimizeButtonHint
        )
        self.setAcceptDrops(True)
        self.setStyleSheet(
            "QDialog { background: #0f172a; color: #f8fafc; font-family: 'PingFang SC', 'Microsoft YaHei UI', sans-serif; }"
            "QLabel { color: #e2e8f0; }"
            "QListWidget { background: #1e293b; color: #f8fafc; border: 1px solid #334155; border-radius: 6px; padding: 4px; }"
            "QPushButton { background: #334155; color: #ffffff; border: 1px solid #475569; padding: 8px 12px; border-radius: 6px; font-weight: 600; }"
            "QPushButton:hover { background: #475569; }"
            "QPushButton:pressed { background: #1e293b; }"
            "QPushButton:disabled { background: #1e293b; color: #64748b; }"
        )

        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("请选择或直接拖入要提交的作业文件/文件夹（支持多选及大视频流式上传）："))
        self.lst = QListWidget()
        lay.addWidget(self.lst, 1)

        row = QHBoxLayout()
        self.btn_add = QPushButton("添加文件...")
        self.btn_add.setCursor(Qt.PointingHandCursor)
        self.btn_add.clicked.connect(self._pick_files)
        row.addWidget(self.btn_add, 1)

        self.btn_add_dir = QPushButton("添加文件夹...")
        self.btn_add_dir.setCursor(Qt.PointingHandCursor)
        self.btn_add_dir.clicked.connect(self._pick_folder)
        row.addWidget(self.btn_add_dir, 1)

        self.btn_rm = QPushButton("移除选中")
        self.btn_rm.setCursor(Qt.PointingHandCursor)
        self.btn_rm.clicked.connect(self._remove_selected)
        row.addWidget(self.btn_rm)
        lay.addLayout(row)

        self.lbl_prog = QLabel("就绪（可直接点击「添加文件」或将文件/文件夹拖进窗口）")
        self.lbl_prog.setStyleSheet("color: #94a3b8; font-size: 12px;")
        lay.addWidget(self.lbl_prog)

        self.prog = QProgressBar()
        self.prog.setRange(0, 100)
        self.prog.setValue(0)
        self.prog.setStyleSheet(
            "QProgressBar { background: #1e293b; border: 1px solid #334155; border-radius: 4px; text-align: center; height: 18px; color: #ffffff; }"
            "QProgressBar::chunk { background: #2563eb; border-radius: 3px; }"
        )
        lay.addWidget(self.prog)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)
        self.btn_close = QPushButton("关闭")
        self.btn_close.setCursor(Qt.PointingHandCursor)
        self.btn_close.setStyleSheet(
            "QPushButton { background: #334155; color: #e2e8f0; border: 1px solid #475569; font-weight: 600; padding: 10px 20px; border-radius: 6px; font-size: 13px; }"
            "QPushButton:hover { background: #475569; color: #ffffff; }"
            "QPushButton:pressed { background: #1e293b; }"
        )
        self.btn_close.clicked.connect(self.close)
        btn_row.addWidget(self.btn_close)

        self.btn_send = QPushButton("一键提交给老师")
        self.btn_send.setCursor(Qt.PointingHandCursor)
        self.btn_send.setStyleSheet(
            "QPushButton { background: #2563eb; color: #ffffff; border: none; font-weight: bold; padding: 10px; border-radius: 6px; font-size: 14px; }"
            "QPushButton:hover { background: #1d4ed8; }"
            "QPushButton:pressed { background: #1e40af; }"
            "QPushButton:disabled { background: #334155; color: #94a3b8; }"
        )
        self.btn_send.clicked.connect(self._upload_all)
        btn_row.addWidget(self.btn_send, 1)
        lay.addLayout(btn_row)

        self.progress_changed.connect(self._on_progress)
        self.upload_finished.connect(self._on_finished)

    def closeEvent(self, event):
        if self._uploading:
            ans = QMessageBox.question(
                self,
                "取消上传并关闭",
                "作业正在上传中，确定要取消上传并关闭窗口吗？",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if ans != QMessageBox.Yes:
                event.ignore()
                return
            self._cancel_event.set()
            self._uploading = False
        event.accept()

    def dragEnterEvent(self, event):
        if not self._uploading and event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event):
        if self._uploading or not event.mimeData().hasUrls():
            return
        paths = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
        self._add_local_paths(paths)
        event.acceptProposedAction()

    def _add_local_paths(self, paths: list[str]) -> None:
        seen = self._existing_entries()
        for raw in paths:
            if not raw:
                continue
            p = Path(raw)
            if p.is_file():
                entry = (p.name, str(p))
                if entry not in seen:
                    seen.add(entry)
                    self.item_groups.append([entry])
                    sz_mb = p.stat().st_size / (1024 * 1024)
                    self.lst.addItem(f"[文件] {p.name}  ({sz_mb:.1f} MB)")
            elif p.is_dir():
                group: list[tuple[str, str]] = []
                for dirpath, _dirnames, filenames in os.walk(p):
                    dp = Path(dirpath)
                    rel_dir = dp.relative_to(p).as_posix()
                    prefix = p.name if rel_dir == "." else f"{p.name}/{rel_dir}"
                    for fn in filenames:
                        fp = dp / fn
                        entry = (f"{prefix}/{fn}", str(fp))
                        if entry not in seen:
                            seen.add(entry)
                            group.append(entry)
                if group:
                    self.item_groups.append(group)
                    self.lst.addItem(f"[文件夹] {p.name}  (已展开 {len(group)} 个文件)")

    @property
    def files(self) -> list[tuple[str, str]]:
        flat: list[tuple[str, str]] = []
        for grp in self.item_groups:
            flat.extend(grp)
        return flat

    def _existing_entries(self) -> set[tuple[str, str]]:
        return {entry for grp in self.item_groups for entry in grp}

    def _pick_files(self):
        if self._uploading:
            return
        fs, _ = QFileDialog.getOpenFileNames(self, "选择作业文件（支持大文件与多选）")
        seen = self._existing_entries()
        for f in fs:
            entry = (Path(f).name, f)
            if entry not in seen:
                seen.add(entry)
                self.item_groups.append([entry])
                sz_mb = Path(f).stat().st_size / (1024 * 1024)
                self.lst.addItem(f"[文件] {Path(f).name}  ({sz_mb:.1f} MB)")

    def _pick_folder(self):
        if self._uploading:
            return
        d = QFileDialog.getExistingDirectory(self, "选择要提交的作业文件夹")
        if not d:
            return
        root_p = Path(d)
        seen = self._existing_entries()
        group: list[tuple[str, str]] = []
        for dirpath, _dirnames, filenames in os.walk(root_p):
            dp = Path(dirpath)
            rel_dir = dp.relative_to(root_p).as_posix()
            prefix = root_p.name if rel_dir == "." else f"{root_p.name}/{rel_dir}"
            for fn in filenames:
                fp = dp / fn
                entry = (f"{prefix}/{fn}", str(fp))
                if entry not in seen:
                    seen.add(entry)
                    group.append(entry)
        if group:
            self.item_groups.append(group)
            self.lst.addItem(f"[文件夹] {root_p.name}  (已展开 {len(group)} 个文件)")

    def _remove_selected(self):
        if self._uploading:
            return
        row = self.lst.currentRow()
        if 0 <= row < len(self.item_groups):
            self.item_groups.pop(row)
            self.lst.takeItem(row)

    def _on_progress(self, pct: int, text: str):
        self.prog.setValue(pct)
        self.lbl_prog.setText(text)

    def _on_finished(self, ok_cnt: int, errs: list):
        self._uploading = False
        if self._cancel_event.is_set() or not self.isVisible():
            return
        self.btn_add.setEnabled(True)
        self.btn_add_dir.setEnabled(True)
        self.btn_rm.setEnabled(True)
        self.btn_send.setEnabled(True)
        if errs:
            QMessageBox.warning(self, "部分文件上传失败", "\n".join(errs[:5]))
        if ok_cnt > 0:
            QMessageBox.information(self, "提交完成", f"已成功提交 {ok_cnt} 个文件！")
            self.accept()

    def _upload_all(self):
        if self._uploading:
            return
        if not self.files:
            QMessageBox.information(self, "提示", "请先选择文件或文件夹。")
            return
        self._cancel_event.clear()
        self._uploading = True
        self.btn_add.setEnabled(False)
        self.btn_add_dir.setEnabled(False)
        self.btn_rm.setEnabled(False)
        self.btn_send.setEnabled(False)
        files_copy = list(self.files)
        threading.Thread(target=self._upload_worker, args=(files_copy,), daemon=True).start()

    def _upload_worker(self, files: list):
        ok_cnt = 0
        errs = []
        total_bytes = sum(max(1, Path(f[1]).stat().st_size) for f in files if Path(f[1]).exists())
        sent_total = 0
        t_start = time.perf_counter()
        parsed = urllib.parse.urlparse(self.upload_url)
        host = parsed.hostname or "192.168.1.0"
        port = parsed.port or 12345
        base_path = parsed.path or "/api/upload"

        for idx, (rel_path, f) in enumerate(files, 1):
            if self._cancel_event.is_set():
                break
            p = Path(f)
            if not p.exists():
                errs.append(f"{rel_path}: 文件不存在")
                continue
            fsize = p.stat().st_size
            conn = None
            try:
                qs = urllib.parse.urlencode({"student": self.student_name, "filename": p.name, "relpath": rel_path})
                conn = http.client.HTTPConnection(host, port, timeout=600)
                conn.putrequest("POST", f"{base_path}?{qs}")
                conn.putheader("Content-Length", str(fsize))
                conn.putheader("Content-Type", "application/octet-stream")
                conn.endheaders()
                with open(p, "rb") as fp:
                    while not self._cancel_event.is_set():
                        chunk = fp.read(1048576)
                        if not chunk:
                            break
                        conn.send(chunk)
                        sent_total += len(chunk)
                        elapsed = max(0.05, time.perf_counter() - t_start)
                        spd = (sent_total / (1024 * 1024)) / elapsed
                        pct = min(99, int(sent_total * 100 / max(1, total_bytes)))
                        self.progress_changed.emit(pct, f"正在上传 ({idx}/{len(files)}) {p.name} - {pct}% ({spd:.1f} MB/s)")
                if self._cancel_event.is_set():
                    break
                resp = conn.getresponse()
                resp.read()
                if resp.status == 200:
                    ok_cnt += 1
                else:
                    errs.append(f"{rel_path}: HTTP {resp.status}")
            except Exception as e:
                errs.append(f"{rel_path}: {e}")
            finally:
                if conn:
                    try:
                        conn.close()
                    except Exception:
                        pass
        self.progress_changed.emit(100, f"上传完成（成功 {ok_cnt}/{len(files)}）")
        self.upload_finished.emit(ok_cnt, errs)


def _fmt_bytes(n: int) -> str:
    val = float(max(0, int(n)))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if val < 1024.0 or unit == "TB":
            return f"{val:.2f} {unit}" if unit in ("GB", "TB") else (f"{val:.1f} {unit}" if unit != "B" else f"{int(val)} B")
        val /= 1024.0
    return f"{n} B"


class StudentReceiveProgressDialog(QDialog):
    """Real-time progress window on Student PC for receiving large files and entire folders from Teacher."""

    prog_updated = Signal(int, str, str)
    transfer_done = Signal(bool, str, str)

    def __init__(self, tid: str, title: str, total_files: int, total_bytes: int, base_url: str, student_name: str, student_ip: str):
        super().__init__()
        self.tid = tid
        self.title = title
        self.total_files = total_files
        self.total_bytes = total_bytes
        self.base_url = base_url.rstrip("/")
        self.student_name = student_name
        self.student_ip = student_ip
        self.dest_root = Path.home() / "Desktop" / "教师分发文件"

        self.setWindowTitle(f"接收老师分发文件 - {title}")
        self.resize(500, 210)
        self.setWindowFlags(self.windowFlags() | Qt.WindowStaysOnTopHint)
        self.setStyleSheet(
            "QDialog { background: #0f172a; color: #f8fafc; font-family: 'Microsoft YaHei UI'; }"
            "QLabel { color: #cbd5e1; font-size: 13px; }"
            "QProgressBar { background: #1e293b; border: 1px solid #334155; border-radius: 5px; text-align: center; height: 22px; color: #ffffff; font-weight: bold; }"
            "QProgressBar::chunk { background: #2563eb; border-radius: 4px; }"
            "QPushButton { background: #334155; color: #ffffff; border: 1px solid #475569; border-radius: 5px; padding: 7px 16px; font-weight: bold; }"
            "QPushButton:hover { background: #475569; }"
            "QPushButton#PrimaryBtn { background: #2563eb; border-color: #3b82f6; }"
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(8)

        self.lbl_title = QLabel(f"<b>正在接收：</b>{title}（共 {total_files} 个文件，{_fmt_bytes(total_bytes)}）")
        self.lbl_title.setWordWrap(True)
        root.addWidget(self.lbl_title)

        self.lbl_file = QLabel("正在连接教师端获取文件清单...")
        self.lbl_file.setStyleSheet("color: #94a3b8; font-size: 12px;")
        root.addWidget(self.lbl_file)

        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        self.bar.setValue(0)
        self.bar.setFormat("0%")
        root.addWidget(self.bar)

        self.lbl_speed = QLabel("速度：准备中...")
        self.lbl_speed.setStyleSheet("color: #38bdf8; font-size: 12px;")
        root.addWidget(self.lbl_speed)

        row = QHBoxLayout()
        row.addStretch()
        self.btn_open = QPushButton("打开保存目录")
        self.btn_open.setObjectName("PrimaryBtn")
        self.btn_open.setEnabled(False)
        self.btn_open.clicked.connect(self._open_dest)
        self.btn_close = QPushButton("隐藏")
        self.btn_close.clicked.connect(self.hide)
        row.addWidget(self.btn_open)
        row.addWidget(self.btn_close)
        root.addLayout(row)

        self.prog_updated.connect(self._on_prog)
        self.transfer_done.connect(self._on_done)

        threading.Thread(target=self._download_worker, daemon=True).start()

    def _open_dest(self):
        try:
            self.dest_root.mkdir(parents=True, exist_ok=True)
            open_path_in_os(self.dest_root)
        except Exception:
            pass

    def _on_prog(self, pct: int, file_txt: str, speed_txt: str):
        self.bar.setValue(pct)
        self.bar.setFormat(f"{pct}%")
        self.lbl_file.setText(file_txt)
        self.lbl_speed.setText(speed_txt)

    def _on_done(self, ok: bool, summary: str, detail: str):
        self.btn_open.setEnabled(True)
        self.btn_close.setText("关闭")
        if ok:
            self.bar.setValue(100)
            self.bar.setFormat("100% - 接收完成")
            self.lbl_file.setText(summary)
            self.lbl_speed.setText(detail)
            self.lbl_speed.setStyleSheet("color: #4ade80; font-size: 12px; font-weight: bold;")
        else:
            self.bar.setFormat("接收失败")
            self.lbl_file.setText(summary)
            self.lbl_speed.setText(detail)
            self.lbl_speed.setStyleSheet("color: #f87171; font-size: 12px;")

    def _report_progress(self, done_b: int, tot_b: int, done_f: int, tot_f: int, speed_mbps: float, status: str, err: str = ""):
        def _send():
            try:
                body = json.dumps({
                    "tid": self.tid,
                    "ip": self.student_ip,
                    "name": self.student_name,
                    "done_bytes": done_b,
                    "total_bytes": tot_b,
                    "done_files": done_f,
                    "total_files": tot_f,
                    "speed_mbps": round(speed_mbps, 2),
                    "status": status,
                    "error": err,
                }).encode("utf-8")
                req = urllib.request.Request(
                    f"{self.base_url}/api/transfer_progress",
                    data=body,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                urllib.request.urlopen(req, timeout=2.5).read()
            except Exception:
                pass
        threading.Thread(target=_send, daemon=True).start()

    def _download_worker(self):
        done_bytes = 0
        done_files = 0
        tot_bytes = max(1, self.total_bytes)
        tot_files = max(1, self.total_files)
        t0 = time.perf_counter()
        last_rep = 0.0
        conn = None
        try:
            self.dest_root.mkdir(parents=True, exist_ok=True)
            manifest_raw = urllib.request.urlopen(f"{self.base_url}/transfer/{self.tid}/manifest", timeout=15.0).read()
            manifest = json.loads(manifest_raw.decode("utf-8"))
            files = manifest.get("files") or []
            empty_dirs = manifest.get("empty_dirs") or []
            tot_bytes = max(1, int(manifest.get("total_bytes", tot_bytes)))
            tot_files = max(1, len(files))

            for ed in empty_dirs:
                parts = [p for p in Path(ed.replace("\\", "/")).parts if p not in ("", ".", "..", "/", "\\")]
                if parts:
                    self.dest_root.joinpath(*parts).mkdir(parents=True, exist_ok=True)

            parsed = urllib.parse.urlparse(self.base_url)
            host = parsed.hostname or "192.168.1.0"
            port = parsed.port or 12345

            def _ensure_conn():
                nonlocal conn
                if conn is None:
                    conn = http.client.HTTPConnection(host, port, timeout=300)
                    conn.connect()
                    if conn.sock:
                        try:
                            conn.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                        except Exception:
                            pass
                return conn

            for item in files:
                idx = int(item["idx"])
                rel = str(item["rel"])
                parts = [p for p in Path(rel.replace("\\", "/")).parts if p not in ("", ".", "..", "/", "\\")]
                if not parts:
                    continue
                dest = self.dest_root.joinpath(*parts)
                dest.parent.mkdir(parents=True, exist_ok=True)
                if dest.exists():
                    try:
                        with open(dest, "ab"):
                            pass
                    except PermissionError:
                        stem, suf = dest.stem, dest.suffix
                        for k in range(2, 1000):
                            cand = dest.parent / f"{stem} ({k}){suf}"
                            if not cand.exists():
                                dest = cand
                                break

                # Retry once on keep-alive reconnect
                resp = None
                for attempt in range(2):
                    try:
                        c = _ensure_conn()
                        c.request("GET", f"/transfer/{self.tid}/{idx}", headers={"Connection": "keep-alive"})
                        resp = c.getresponse()
                        break
                    except Exception:
                        if conn:
                            try:
                                conn.close()
                            except Exception:
                                pass
                            conn = None
                        if attempt == 1:
                            raise
                if resp is None or resp.status != 200:
                    raise RuntimeError(f"HTTP {resp.status if resp else 'ERR'} ({rel})")

                with open(dest, "wb") as fp:
                    while True:
                        chunk = resp.read(1048576)  # 1 MB streaming chunks
                        if not chunk:
                            break
                        fp.write(chunk)
                        done_bytes += len(chunk)
                        now = time.perf_counter()
                        if now - last_rep >= 0.35:
                            last_rep = now
                            elapsed = max(0.05, now - t0)
                            spd = (done_bytes / (1024 * 1024)) / elapsed
                            pct = min(99, int(done_bytes * 100 / tot_bytes))
                            rem_sec = int((tot_bytes - done_bytes) / max(1.0, done_bytes / elapsed))
                            self.prog_updated.emit(
                                pct,
                                f"正在接收 ({done_files + 1}/{tot_files})：{rel}",
                                f"已接收 {_fmt_bytes(done_bytes)} / {_fmt_bytes(tot_bytes)}  |  {spd:.1f} MB/s  |  预计剩余 {rem_sec} 秒",
                            )
                            self._report_progress(done_bytes, tot_bytes, done_files, tot_files, spd, "downloading")
                done_files += 1

            elapsed = max(0.05, time.perf_counter() - t0)
            avg_spd = (done_bytes / (1024 * 1024)) / elapsed
            self._report_progress(done_bytes, tot_bytes, done_files, tot_files, avg_spd, "done")
            self.transfer_done.emit(
                True,
                f"已全部保存到：桌面\\教师分发文件（共 {done_files} 个文件）",
                f"总大小 {_fmt_bytes(done_bytes)}  |  平均速度 {avg_spd:.1f} MB/s  |  耗时 {elapsed:.1f} 秒",
            )
        except Exception as e:
            elapsed = max(0.05, time.perf_counter() - t0)
            spd = (done_bytes / (1024 * 1024)) / elapsed
            self._report_progress(done_bytes, tot_bytes, done_files, tot_files, spd, "error", str(e))
            self.transfer_done.emit(False, "文件接收失败", str(e))
        finally:
            if conn:
                try:
                    conn.close()
                except Exception:
                    pass


class MessagePopupDialog(QDialog):
    """Top-most notification popup for messages sent by the Teacher."""

    def __init__(self, text: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("💬 老师发来消息")
        self.resize(440, 220)
        self.setWindowFlags(self.windowFlags() | Qt.WindowStaysOnTopHint)
        self.setStyleSheet(
            "QDialog { background: #0f172a; color: #f8fafc; font-family: 'Microsoft YaHei UI'; }"
            "QFrame#Box { background: #1e293b; border: 1px solid #3b82f6; border-radius: 8px; }"
            "QPushButton { background: #2563eb; color: #ffffff; border: none; border-radius: 6px; padding: 8px 24px; font-size: 13px; font-weight: bold; }"
            "QPushButton:hover { background: #1d4ed8; }"
        )
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(12)

        box = QFrame()
        box.setObjectName("Box")
        bl = QVBoxLayout(box)
        bl.setContentsMargins(14, 12, 14, 12)
        lbl = QLabel(text)
        lbl.setWordWrap(True)
        lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lbl.setStyleSheet("color: #f8fafc; font-size: 15px; line-height: 1.5;")
        bl.addWidget(lbl)
        root.addWidget(box, 1)

        row = QHBoxLayout()
        row.addStretch()
        btn = QPushButton("✅ 收到")
        btn.clicked.connect(self.accept)
        row.addWidget(btn)
        root.addLayout(row)


class PollVoteDialog(QDialog):
    """Apple-minimalist always-on-top classroom poll dialog with real-time live results (v7.49)."""

    vote_done = Signal(bool, str, object)
    live_results_ready = Signal(dict)

    SHADOW_PAD = 12

    def __init__(
        self,
        poll_id: str,
        question: str,
        options: list[str],
        multi: bool,
        vote_url: str,
        student_name: str,
        student_ip: str,
        parent=None,
        results_url: str = "",
        initial_state: dict | None = None,
    ):
        super().__init__(parent)
        self.poll_id = str(poll_id or "")
        self.question = str(question or "")
        self.options_list = [str(o) for o in (options or [])]
        self.vote_url = str(vote_url or "")
        self.results_url = str(results_url or "")
        if not self.results_url and self.vote_url and "/api/poll_vote" in self.vote_url:
            base = self.vote_url.rsplit("/api/poll_vote", 1)[0]
            self.results_url = f"{base}/api/poll_state?poll_id={urllib.parse.quote(self.poll_id)}"
        self.student_name = str(student_name or "")
        self.student_ip = str(student_ip or "")
        self.multi = bool(multi)
        self.choice_widgets: list = []
        self._opt_cards: list[QFrame] = []
        self._opt_bars: list[QProgressBar] = []
        self._opt_cnt_labels: list[QLabel] = []
        self._voted: bool = False
        self._voted_choices: set[int] = set()
        self._poll_closed: bool = False
        self._dialog_closed: bool = False
        self._last_rev: int = -1
        self._live_counts: list[int] = [0] * len(self.options_list)
        self._live_total_votes: int = 0
        self._live_total_students: int = 0
        self._polling_inflight: bool = False
        self._drag_pos: QPoint | None = None

        self.setWindowTitle("课堂投票")
        self.setWindowFlags(Qt.WindowStaysOnTopHint | Qt.FramelessWindowHint | Qt.Dialog)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setFixedWidth(480)

        outer = QVBoxLayout(self)
        p = self.SHADOW_PAD
        outer.setContentsMargins(p + 20, p + 18, p + 20, p + 18)
        outer.setSpacing(10)

        # Header row: Title + Single/Multi tag + Live status badge + Close button
        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        lbl_t = QLabel("课堂投票")
        lbl_t.setStyleSheet(
            "font-size: 16px; font-weight: 700; color: #1D1D1F; font-family: 'Microsoft YaHei UI'; background: transparent;"
        )
        hdr.addWidget(lbl_t)

        tag_lbl = QLabel("多选" if self.multi else "单选")
        tag_lbl.setStyleSheet(
            "font-size: 11px; font-weight: 700; color: #475569; background: #F1F5F9; "
            "border-radius: 6px; padding: 2px 7px; font-family: 'Microsoft YaHei UI';"
        )
        hdr.addWidget(tag_lbl)

        self.lbl_state_badge = QLabel("进行中 · 实时结果")
        self.lbl_state_badge.setStyleSheet(
            "font-size: 11px; font-weight: 700; color: #007AFF; background: #EFF6FF; "
            "border-radius: 8px; padding: 3px 8px; font-family: 'Microsoft YaHei UI';"
        )
        hdr.addWidget(self.lbl_state_badge)
        hdr.addStretch()

        btn_x = QPushButton("×")
        btn_x.setFixedSize(26, 26)
        btn_x.setCursor(Qt.PointingHandCursor)
        btn_x.setToolTip("关闭窗口")
        btn_x.setStyleSheet(
            "QPushButton { background: transparent; color: #8E8E93; border: none; border-radius: 13px; font-size: 17px; font-weight: 600; }"
            "QPushButton:hover { background: #F2F2F7; color: #1D1D1F; }"
        )
        btn_x.clicked.connect(self.close)
        hdr.addWidget(btn_x)
        outer.addLayout(hdr)

        # Question text
        self.lbl_question = QLabel(self.question)
        self.lbl_question.setWordWrap(True)
        self.lbl_question.setStyleSheet(
            "font-size: 15px; font-weight: 700; color: #1D1D1F; font-family: 'Microsoft YaHei UI'; background: transparent;"
        )
        outer.addWidget(self.lbl_question)

        # Live participation counter bar
        self.lbl_live_summary = QLabel("实时统计：已参与 0 人")
        self.lbl_live_summary.setStyleSheet(
            "font-size: 12px; font-weight: 600; color: #6E6E73; font-family: 'Microsoft YaHei UI'; background: transparent;"
        )
        outer.addWidget(self.lbl_live_summary)

        # Scrollable options with embedded live real-time progress bars
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setStyleSheet(
            "QScrollArea { background: transparent; border: none; }"
            "QScrollBar:vertical { width: 6px; background: transparent; }"
            "QScrollBar::handle:vertical { background: #D1D5DB; border-radius: 3px; min-height: 24px; }"
            "QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }"
        )
        opt_host = QWidget()
        opt_host.setStyleSheet("background: transparent;")
        opt_lay = QVBoxLayout(opt_host)
        opt_lay.setContentsMargins(0, 2, 2, 2)
        opt_lay.setSpacing(8)

        self._btn_group = QButtonGroup(self) if not self.multi else None
        for i, opt in enumerate(self.options_list):
            card = QFrame()
            card.setObjectName("PollOptCard")
            clay = QVBoxLayout(card)
            clay.setContentsMargins(11, 9, 11, 9)
            clay.setSpacing(6)

            top_r = QHBoxLayout()
            top_r.setSpacing(8)
            label = f"{chr(65 + i)}. {opt}"
            if self.multi:
                w = QCheckBox(label)
            else:
                w = QRadioButton(label)
                self._btn_group.addButton(w, i)
            w.setCursor(Qt.PointingHandCursor)
            w.setStyleSheet(
                "QRadioButton, QCheckBox { color: #1D1D1F; font-size: 13.5px; font-weight: 600; "
                "font-family: 'Microsoft YaHei UI'; spacing: 8px; background: transparent; }"
                "QRadioButton:disabled, QCheckBox:disabled { color: #374151; }"
            )
            w.toggled.connect(self._refresh_option_card_styles)
            top_r.addWidget(w, 1)

            lbl_cnt = QLabel("0 票 · 0%")
            lbl_cnt.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            lbl_cnt.setStyleSheet(
                "font-size: 12px; font-weight: 700; color: #475569; font-family: 'Microsoft YaHei UI'; background: transparent;"
            )
            top_r.addWidget(lbl_cnt)
            clay.addLayout(top_r)

            bar = QProgressBar()
            bar.setRange(0, 100)
            bar.setValue(0)
            bar.setTextVisible(False)
            bar.setFixedHeight(6)
            bar.setStyleSheet(
                "QProgressBar { background: #E5E7EB; border: none; border-radius: 3px; }"
                "QProgressBar::chunk { background: #007AFF; border-radius: 3px; }"
            )
            clay.addWidget(bar)

            self.choice_widgets.append(w)
            self._opt_cards.append(card)
            self._opt_bars.append(bar)
            self._opt_cnt_labels.append(lbl_cnt)
            opt_lay.addWidget(card)

        opt_lay.addStretch()
        scroll.setWidget(opt_host)
        est_h = min(330, max(126, len(self.options_list) * 62 + 8))
        scroll.setMinimumHeight(min(est_h, 240))
        scroll.setMaximumHeight(340)
        outer.addWidget(scroll, 1)

        self.lbl_status = QLabel("选择选项后点击提交，投票结果实时同步展示")
        self.lbl_status.setWordWrap(True)
        self.lbl_status.setStyleSheet(
            "font-size: 12px; color: #6E6E73; font-family: 'Microsoft YaHei UI'; background: transparent;"
        )
        outer.addWidget(self.lbl_status)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self.btn_submit = QPushButton("提交投票")
        self.btn_submit.setDefault(True)
        self.btn_submit.setCursor(Qt.PointingHandCursor)
        self.btn_submit.setFixedHeight(40)
        self.btn_submit.setStyleSheet(
            "QPushButton { background: #007AFF; color: #FFFFFF; border: none; border-radius: 10px; "
            "font-size: 14px; font-weight: 700; font-family: 'Microsoft YaHei UI'; padding: 0 18px; }"
            "QPushButton:hover { background: #0062CC; }"
            "QPushButton:disabled { background: #E5E7EB; color: #6B7280; }"
        )
        self.btn_submit.clicked.connect(self._submit)
        btn_row.addWidget(self.btn_submit, 1)

        self.btn_close = QPushButton("关闭")
        self.btn_close.setCursor(Qt.PointingHandCursor)
        self.btn_close.setFixedHeight(40)
        self.btn_close.setFixedWidth(84)
        self.btn_close.setStyleSheet(
            "QPushButton { background: #F2F2F7; color: #1D1D1F; border: 1px solid #D2D2D7; border-radius: 10px; "
            "font-size: 13px; font-weight: 600; font-family: 'Microsoft YaHei UI'; }"
            "QPushButton:hover { background: #E5E5EA; }"
        )
        self.btn_close.clicked.connect(self.close)
        btn_row.addWidget(self.btn_close)
        outer.addLayout(btn_row)

        self.vote_done.connect(self._on_vote_done)
        self.live_results_ready.connect(self.apply_live_results)

        self._refresh_option_card_styles()
        if isinstance(initial_state, dict):
            self.apply_live_results(initial_state)

        # Fallback HTTP live poll (1.5s) so Wi-Fi laptops & UDP-loss PCs stay 100% real-time
        self._live_timer = QTimer(self)
        self._live_timer.setInterval(1500)
        self._live_timer.timeout.connect(self._poll_live_state_async)
        if self.results_url and not self._poll_closed:
            self._live_timer.start()
            QTimer.singleShot(150, self._poll_live_state_async)
        self.adjustSize()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        pad = float(self.SHADOW_PAD)
        rect = QRectF(pad, pad, max(20.0, self.width() - pad * 2.0), max(20.0, self.height() - pad * 2.0))
        radius = 16.0
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(15, 23, 42, 12))
        p.drawRoundedRect(rect.adjusted(-3.0, 2.0, 3.0, 6.0), radius + 3.0, radius + 3.0)
        p.setBrush(QColor(15, 23, 42, 20))
        p.drawRoundedRect(rect.adjusted(-1.0, 0.5, 1.0, 3.0), radius + 1.0, radius + 1.0)
        p.setBrush(QColor(255, 255, 255, 252))
        if self._poll_closed:
            border_col = QColor(148, 163, 184, 185)
        elif self._voted:
            border_col = QColor(52, 199, 89, 190)
        else:
            border_col = QColor(0, 122, 255, 150)
        p.setPen(QPen(border_col, 1.4))
        p.drawRoundedRect(rect, radius, radius)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag_pos is not None and (event.buttons() & Qt.LeftButton):
            self.move(event.globalPosition().toPoint() - self._drag_pos)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._drag_pos = None
        super().mouseReleaseEvent(event)

    def closeEvent(self, event):
        self._dialog_closed = True
        try:
            self._live_timer.stop()
        except Exception:
            pass
        super().closeEvent(event)

    def _refresh_option_card_styles(self, *_args):
        for i, card in enumerate(self._opt_cards):
            sel = bool(self.choice_widgets[i].isChecked()) or (i in self._voted_choices)
            if sel and self._voted:
                card.setStyleSheet(
                    "QFrame#PollOptCard { background: #F0FDF4; border: 1.5px solid #22C55E; border-radius: 10px; }"
                )
            elif sel:
                card.setStyleSheet(
                    "QFrame#PollOptCard { background: #EFF6FF; border: 1.5px solid #007AFF; border-radius: 10px; }"
                )
            else:
                card.setStyleSheet(
                    "QFrame#PollOptCard { background: #F8FAFC; border: 1px solid #E5E7EB; border-radius: 10px; }"
                )

    def _poll_live_state_async(self):
        if self._dialog_closed or self._poll_closed or not self.results_url or self._polling_inflight:
            return
        self._polling_inflight = True
        url = self.results_url

        def _worker():
            try:
                raw = urllib.request.urlopen(url, timeout=2.5).read()
                data = json.loads(raw.decode("utf-8")) if raw else {}
                if isinstance(data, dict) and data.get("active"):
                    self.live_results_ready.emit(data)
            except Exception:
                pass
            finally:
                self._polling_inflight = False

        threading.Thread(target=_worker, daemon=True).start()

    def apply_live_results(self, state: dict):
        if not isinstance(state, dict):
            return
        pid = str(state.get("poll_id") or "")
        if pid and self.poll_id and pid != self.poll_id:
            return
        incoming_closed = bool(state.get("closed", False))
        incoming_rev = int(state.get("rev", -1) or -1)
        if incoming_rev >= 0 and incoming_rev < self._last_rev and not (incoming_closed and not self._poll_closed):
            return
        if incoming_rev >= 0:
            self._last_rev = incoming_rev

        raw_counts = state.get("counts")
        n_opts = len(self.options_list)
        if isinstance(raw_counts, list) and len(raw_counts) >= n_opts:
            self._live_counts = [max(0, int(raw_counts[i] or 0)) for i in range(n_opts)]
        if "total_votes" in state:
            self._live_total_votes = max(0, int(state.get("total_votes") or 0))
        if "total_students" in state:
            self._live_total_students = max(0, int(state.get("total_students") or 0))

        total_v = self._live_total_votes
        total_s = self._live_total_students
        max_c = max(self._live_counts) if self._live_counts else 0
        if total_s > 0:
            self.lbl_live_summary.setText(f"实时统计：已参与 {total_v} / {total_s} 人")
        else:
            self.lbl_live_summary.setText(f"实时统计：已参与 {total_v} 人")

        for i in range(n_opts):
            cnt = self._live_counts[i] if i < len(self._live_counts) else 0
            pct = int(round(cnt * 100.0 / max(1, total_v))) if total_v > 0 else 0
            self._opt_bars[i].setValue(pct)
            self._opt_cnt_labels[i].setText(f"{cnt} 票 · {pct}%")
            if i in self._voted_choices:
                chunk_col = "#16A34A"
                txt_col = "#15803D"
            elif max_c > 0 and cnt == max_c:
                chunk_col = "#007AFF"
                txt_col = "#007AFF"
            else:
                chunk_col = "#93C5FD"
                txt_col = "#475569"
            self._opt_bars[i].setStyleSheet(
                f"QProgressBar {{ background: #E5E7EB; border: none; border-radius: 3px; }}"
                f"QProgressBar::chunk {{ background: {chunk_col}; border-radius: 3px; }}"
            )
            self._opt_cnt_labels[i].setStyleSheet(
                f"font-size: 12px; font-weight: 700; color: {txt_col}; font-family: 'Microsoft YaHei UI'; background: transparent;"
            )

        if incoming_closed and not self._poll_closed:
            self.mark_closed(None)

    def mark_closed(self, final_state: dict | None = None):
        if isinstance(final_state, dict):
            # Apply final counts first without recursing
            st_copy = dict(final_state)
            st_copy["closed"] = False
            self.apply_live_results(st_copy)
        self._poll_closed = True
        try:
            self._live_timer.stop()
        except Exception:
            pass
        for w in self.choice_widgets:
            w.setEnabled(False)
        self.btn_submit.setEnabled(False)
        self.btn_submit.setText("已投票 · 投票结束" if self._voted else "投票已结束")
        self.lbl_state_badge.setText("已结束 · 最终结果")
        self.lbl_state_badge.setStyleSheet(
            "font-size: 11px; font-weight: 700; color: #475569; background: #F1F5F9; "
            "border-radius: 8px; padding: 3px 8px; font-family: 'Microsoft YaHei UI';"
        )
        self.lbl_status.setStyleSheet(
            "font-size: 12px; font-weight: 600; color: #475569; font-family: 'Microsoft YaHei UI'; background: transparent;"
        )
        self.lbl_status.setText(f"本次投票已结束（共 {self._live_total_votes} 人参与），查看最终结果后可关闭窗口。")
        self.btn_close.setStyleSheet(
            "QPushButton { background: #007AFF; color: #FFFFFF; border: none; border-radius: 10px; "
            "font-size: 13px; font-weight: 700; font-family: 'Microsoft YaHei UI'; }"
            "QPushButton:hover { background: #0062CC; }"
        )
        self._refresh_option_card_styles()
        self.update()

    def _submit(self):
        if self._voted or self._poll_closed:
            return
        choices = [i for i, w in enumerate(self.choice_widgets) if w.isChecked()]
        if not choices:
            self.lbl_status.setStyleSheet(
                "font-size: 12px; font-weight: 600; color: #DC2626; font-family: 'Microsoft YaHei UI'; background: transparent;"
            )
            self.lbl_status.setText("请至少选择一项再提交。")
            return
        self.btn_submit.setEnabled(False)
        self.btn_submit.setText("正在提交...")
        self.lbl_status.setStyleSheet(
            "font-size: 12px; color: #6E6E73; font-family: 'Microsoft YaHei UI'; background: transparent;"
        )
        self.lbl_status.setText("正在提交投票...")

        def _worker():
            try:
                body = json.dumps({
                    "poll_id": self.poll_id,
                    "ip": self.student_ip,
                    "name": self.student_name,
                    "choices": choices,
                }).encode("utf-8")
                req = urllib.request.Request(
                    self.vote_url,
                    data=body,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                raw = urllib.request.urlopen(req, timeout=5.0).read()
                resp = json.loads(raw.decode("utf-8")) if raw else {}
                st = resp.get("state") if isinstance(resp, dict) else None
                self.vote_done.emit(True, "投票已提交，正在实时同步全班结果。", st)
            except Exception as e:
                self.vote_done.emit(False, f"提交失败：{e}", None)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_vote_done(self, ok: bool, msg: str, state_obj):
        if ok:
            self._voted = True
            self._voted_choices = {i for i, w in enumerate(self.choice_widgets) if w.isChecked()}
            for w in self.choice_widgets:
                w.setEnabled(False)
            self.btn_submit.setEnabled(False)
            self.btn_submit.setText("已提交投票")
            self.btn_submit.setStyleSheet(
                "QPushButton { background: #DCFCE7; color: #15803D; border: 1px solid #86EFAC; border-radius: 10px; "
                "font-size: 14px; font-weight: 700; font-family: 'Microsoft YaHei UI'; padding: 0 18px; }"
            )
            if not self._poll_closed:
                self.lbl_state_badge.setText("已投票 · 实时同步")
                self.lbl_state_badge.setStyleSheet(
                    "font-size: 11px; font-weight: 700; color: #15803D; background: #DCFCE7; "
                    "border-radius: 8px; padding: 3px 8px; font-family: 'Microsoft YaHei UI';"
                )
            self.lbl_status.setStyleSheet(
                "font-size: 12px; font-weight: 600; color: #15803D; font-family: 'Microsoft YaHei UI'; background: transparent;"
            )
            picked = "、".join(chr(65 + i) for i in sorted(self._voted_choices))
            self.lbl_status.setText(f"已投 {picked}，全班投票结果实时更新中（可随时关闭）。")
            self._refresh_option_card_styles()
            if isinstance(state_obj, dict):
                self.apply_live_results(state_obj)
            self.update()
        else:
            if not self._poll_closed:
                self.btn_submit.setEnabled(True)
                self.btn_submit.setText("提交投票")
            self.lbl_status.setStyleSheet(
                "font-size: 12px; font-weight: 600; color: #DC2626; font-family: 'Microsoft YaHei UI'; background: transparent;"
            )
            self.lbl_status.setText(msg)


class StudentCheckInDialog(QDialog):
    """Apple minimalist always-on-top classroom timed check-in popup on Student PC (v7.43)."""

    checkin_done = Signal(bool, str, str)

    SHADOW_PAD = 12

    def __init__(
        self,
        session_id: str,
        title: str,
        duration_sec: int,
        deadline_at: float,
        checkin_url: str,
        student_name: str,
        student_ip: str,
        student_mac: str,
        student_note: str = "",
        roster_names: list[str] | None = None,
        on_name_confirmed=None,
        parent=None,
    ):
        super().__init__(parent)
        self.session_id = str(session_id or "")
        self.duration_sec = max(10, int(duration_sec or 60))
        self.deadline_at = float(deadline_at or (time.time() + self.duration_sec))
        self.checkin_url = str(checkin_url or "")
        self.student_name = str(student_name or "")
        self.student_ip = str(student_ip or "")
        self.student_mac = str(student_mac or "")
        self.student_note = str(student_note or "").strip()
        self.roster_names = [str(x).strip() for x in (roster_names or []) if str(x).strip()]
        self._on_name_confirmed = on_name_confirmed
        self._signed = False
        self._expired = False
        self._drag_pos: QPoint | None = None

        self.setWindowTitle(title or "课堂签到")
        self.setWindowFlags(Qt.WindowStaysOnTopHint | Qt.FramelessWindowHint | Qt.Dialog)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setFixedWidth(440)

        outer = QVBoxLayout(self)
        p = self.SHADOW_PAD
        outer.setContentsMargins(p + 20, p + 18, p + 20, p + 18)
        outer.setSpacing(12)

        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        self.lbl_title = QLabel(title or "课堂签到")
        self.lbl_title.setStyleSheet(
            "font-size: 17px; font-weight: 700; color: #1D1D1F; font-family: 'Microsoft YaHei UI'; background: transparent;"
        )
        hdr.addWidget(self.lbl_title, 1)

        self.lbl_timer = QLabel("01:00")
        self.lbl_timer.setStyleSheet(
            "font-size: 17px; font-weight: 700; color: #007AFF; background: #EFF6FF; border-radius: 10px; padding: 3px 10px; font-family: 'Microsoft YaHei UI';"
        )
        hdr.addWidget(self.lbl_timer)

        btn_x = QPushButton("×")
        btn_x.setFixedSize(26, 26)
        btn_x.setCursor(Qt.PointingHandCursor)
        btn_x.setToolTip("关闭窗口")
        btn_x.setStyleSheet(
            "QPushButton { background: transparent; color: #8E8E93; border: none; border-radius: 13px; font-size: 17px; font-weight: 600; }"
            "QPushButton:hover { background: #F2F2F7; color: #1D1D1F; }"
        )
        btn_x.clicked.connect(self.close)
        hdr.addWidget(btn_x)
        outer.addLayout(hdr)

        self.prog = QProgressBar()
        self.prog.setFixedHeight(6)
        self.prog.setTextVisible(False)
        self.prog.setRange(0, 100)
        self.prog.setValue(100)
        self.prog.setStyleSheet(
            "QProgressBar { background: #E5E7EB; border: none; border-radius: 3px; }"
            "QProgressBar::chunk { background: #007AFF; border-radius: 3px; }"
        )
        outer.addWidget(self.prog)

        self.lbl_hint = QLabel("请在倒计时结束前点击下方按钮完成本节课签到")
        self.lbl_hint.setWordWrap(True)
        self.lbl_hint.setStyleSheet("font-size: 12.5px; color: #6E6E73; font-family: 'Microsoft YaHei UI'; background: transparent;")
        outer.addWidget(self.lbl_hint)

        # Smart name display / selector (1-click if note already matches; dropdown/input if unnamed PC)
        name_row = QHBoxLayout()
        name_row.setSpacing(8)
        lbl_nm = QLabel("签到姓名")
        lbl_nm.setStyleSheet("font-size: 12.5px; font-weight: 600; color: #3A3A3C; font-family: 'Microsoft YaHei UI'; background: transparent;")
        name_row.addWidget(lbl_nm)

        self.cmb_name = QComboBox()
        self.cmb_name.setEditable(True)
        self.cmb_name.setInsertPolicy(QComboBox.NoInsert)
        self.cmb_name.setFixedHeight(32)
        self.cmb_name.setStyleSheet(
            "QComboBox { background: #F8FAFC; color: #1D1D1F; border: 1px solid #D1D5DB; border-radius: 8px; padding: 2px 10px; font-size: 13px; font-family: 'Microsoft YaHei UI'; }"
            "QComboBox:focus { border-color: #007AFF; background: #FFFFFF; }"
        )
        if self.roster_names:
            self.cmb_name.addItem("")
            for rn in self.roster_names:
                self.cmb_name.addItem(rn)
        if self.student_note:
            idx = self.cmb_name.findText(self.student_note)
            if idx >= 0:
                self.cmb_name.setCurrentIndex(idx)
            else:
                self.cmb_name.setEditText(self.student_note)
        elif self.cmb_name.lineEdit() is not None:
            self.cmb_name.lineEdit().setPlaceholderText(
                "可选填真实姓名（已在名单可直接点签到）" if not self.roster_names else "请选择或输入你的真实姓名（选填）"
            )
        name_row.addWidget(self.cmb_name, 1)
        outer.addLayout(name_row)

        self.lbl_status = QLabel("")
        self.lbl_status.setWordWrap(True)
        self.lbl_status.setStyleSheet("font-size: 12.5px; font-weight: 600; color: #007AFF; font-family: 'Microsoft YaHei UI'; background: transparent;")
        outer.addWidget(self.lbl_status)

        self.btn_checkin = QPushButton("立即签到")
        self.btn_checkin.setDefault(True)
        self.btn_checkin.setCursor(Qt.PointingHandCursor)
        self.btn_checkin.setFixedHeight(44)
        self.btn_checkin.setStyleSheet(
            "QPushButton { background: #007AFF; color: #FFFFFF; border: none; border-radius: 11px; font-size: 15px; font-weight: 700; font-family: 'Microsoft YaHei UI'; }"
            "QPushButton:hover { background: #0062CC; }"
            "QPushButton:disabled { background: #D1D5DB; color: #6B7280; }"
        )
        self.btn_checkin.clicked.connect(self._submit_checkin)
        outer.addWidget(self.btn_checkin)

        self.checkin_done.connect(self._on_checkin_done)
        self._tick_timer = QTimer(self)
        self._tick_timer.setInterval(250)
        self._tick_timer.timeout.connect(self._on_tick)
        self._tick_timer.start()
        self._on_tick()
        self.adjustSize()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        pad = float(self.SHADOW_PAD)
        rect = QRectF(pad, pad, max(20.0, self.width() - pad * 2.0), max(20.0, self.height() - pad * 2.0))
        radius = 16.0
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(15, 23, 42, 12))
        p.drawRoundedRect(rect.adjusted(-3.0, 2.0, 3.0, 6.0), radius + 3.0, radius + 3.0)
        p.setBrush(QColor(15, 23, 42, 20))
        p.drawRoundedRect(rect.adjusted(-1.0, 0.5, 1.0, 3.0), radius + 1.0, radius + 1.0)
        p.setBrush(QColor(255, 255, 255, 252))
        border_col = QColor(52, 199, 89, 190) if self._signed else (QColor(255, 59, 48, 170) if self._expired else QColor(0, 122, 255, 150))
        p.setPen(QPen(border_col, 1.4))
        p.drawRoundedRect(rect, radius, radius)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag_pos is not None and (event.buttons() & Qt.LeftButton):
            self.move(event.globalPosition().toPoint() - self._drag_pos)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._drag_pos = None
        super().mouseReleaseEvent(event)

    def _on_tick(self):
        if self._signed:
            self._tick_timer.stop()
            return
        rem = max(0.0, self.deadline_at - time.time())
        rem_i = int(math.ceil(rem))
        self.lbl_timer.setText(f"{rem_i // 60:02d}:{rem_i % 60:02d}")
        pct = max(0, min(100, int(round(rem * 100.0 / max(1, self.duration_sec)))))
        self.prog.setValue(pct)
        if rem <= 5.0:
            col, bg = "#FF3B30", "#FEF2F2"
        elif rem <= 15.0:
            col, bg = "#D97706", "#FFFBEB"
        else:
            col, bg = "#007AFF", "#EFF6FF"
        self.lbl_timer.setStyleSheet(
            f"font-size: 17px; font-weight: 700; color: {col}; background: {bg}; border-radius: 10px; padding: 3px 10px; font-family: 'Microsoft YaHei UI';"
        )
        self.prog.setStyleSheet(
            f"QProgressBar {{ background: #E5E7EB; border: none; border-radius: 3px; }}"
            f"QProgressBar::chunk {{ background: {col}; border-radius: 3px; }}"
        )
        if rem <= 0.0 and not self._expired:
            self.mark_expired()

    def mark_expired(self):
        if self._signed:
            return
        self._expired = True
        self._tick_timer.stop()
        self.lbl_timer.setText("00:00")
        self.prog.setValue(0)
        self.btn_checkin.setEnabled(False)
        self.btn_checkin.setText("签到已结束")
        self.lbl_status.setStyleSheet("font-size: 12.5px; font-weight: 600; color: #DC2626; font-family: 'Microsoft YaHei UI'; background: transparent;")
        self.lbl_status.setText("本次课堂签到倒计时已结束，如需补签请联系老师。")
        self.update()

    def _submit_checkin(self):
        if self._signed or self._expired:
            return
        chosen = self.cmb_name.currentText().strip()[:32]
        self.btn_checkin.setEnabled(False)
        self.btn_checkin.setText("正在签到…")
        self.lbl_status.setText("正在向教师端提交签到...")

        def _worker():
            try:
                body = json.dumps(
                    {
                        "session_id": self.session_id,
                        "ip": self.student_ip,
                        "mac": self.student_mac,
                        "name": self.student_name,
                        "student_note": self.student_note,
                        "chosen_name": chosen,
                    },
                    ensure_ascii=False,
                ).encode("utf-8")
                req = urllib.request.Request(
                    self.checkin_url,
                    data=body,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                raw = urllib.request.urlopen(req, timeout=5.0).read()
                res = json.loads(raw.decode("utf-8")) if raw else {}
                if isinstance(res, dict) and res.get("ok"):
                    disp = str(res.get("matched_name") or res.get("display_name") or chosen or self.student_name)
                    el = res.get("elapsed_sec")
                    t_s = f" · 用时 {float(el):.1f} 秒" if isinstance(el, (int, float)) else ""
                    self.checkin_done.emit(True, f"签到成功（已到：{disp}{t_s}）", chosen)
                else:
                    err = str((res or {}).get("error") or "签到未成功")
                    self.checkin_done.emit(False, err, "")
            except Exception as e:
                self.checkin_done.emit(False, f"提交失败：{e}", "")

        threading.Thread(target=_worker, daemon=True).start()

    def _on_checkin_done(self, ok: bool, msg: str, chosen: str):
        if ok:
            self._signed = True
            self._tick_timer.stop()
            self.btn_checkin.setEnabled(False)
            self.btn_checkin.setText("已完成签到")
            self.btn_checkin.setStyleSheet(
                "QPushButton { background: #34C759; color: #FFFFFF; border: none; border-radius: 11px; font-size: 15px; font-weight: 700; font-family: 'Microsoft YaHei UI'; }"
            )
            self.lbl_status.setStyleSheet("font-size: 13px; font-weight: 700; color: #15803D; font-family: 'Microsoft YaHei UI'; background: transparent;")
            self.lbl_status.setText(msg)
            self.cmb_name.setEnabled(False)
            if chosen and callable(self._on_name_confirmed):
                try:
                    self._on_name_confirmed(chosen)
                except Exception:
                    pass
            self.update()
            QTimer.singleShot(2200, self.accept)
        else:
            if not self._expired:
                self.btn_checkin.setEnabled(True)
                self.btn_checkin.setText("立即签到")
            self.lbl_status.setStyleSheet("font-size: 12.5px; font-weight: 600; color: #DC2626; font-family: 'Microsoft YaHei UI'; background: transparent;")
            self.lbl_status.setText(msg)


class _GlobalHotkeyFilter(QAbstractNativeEventFilter):
    """Captures Win32 WM_HOTKEY events (e.g. Ctrl+Alt+H raise hand, Ctrl+Alt+M chat with teacher)."""

    def __init__(self, callbacks: dict[int, object]):
        super().__init__()
        self.callbacks = dict(callbacks)

    def nativeEventFilter(self, eventType, message):
        try:
            if eventType in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
                class _MSG(ctypes.Structure):
                    _fields_ = [
                        ("hwnd", ctypes.c_void_p),
                        ("message", ctypes.c_uint),
                        ("wParam", ctypes.c_size_t),
                        ("lParam", ctypes.c_ssize_t),
                        ("time", ctypes.c_uint),
                        ("pt_x", ctypes.c_long),
                        ("pt_y", ctypes.c_long),
                    ]
                msg = _MSG.from_address(int(message))
                if msg.message == 0x0312 and int(msg.wParam) in self.callbacks:
                    cb = self.callbacks[int(msg.wParam)]
                    if callable(cb):
                        cb()
                    return True, 0
        except Exception:
            pass
        return False, 0


def _fmt_student_chat_time(ts: float) -> str:
    try:
        dt = datetime.fromtimestamp(float(ts))
        now = datetime.now()
        if dt.date() == now.date():
            return dt.strftime("%H:%M:%S")
        return dt.strftime("%m-%d %H:%M")
    except Exception:
        return ""


class StudentChatDialog(QDialog):
    """Student-side 24-hour bidirectional messaging dialog with Teacher."""

    send_result = Signal(bool, str, dict)

    def __init__(
        self,
        get_teacher_http,
        student_name: str,
        student_ip: str,
        student_mac: str,
        chat_store: ChatHistoryStore,
        get_student_note=None,
        parent=None,
    ):
        super().__init__(parent)
        self.get_teacher_http = get_teacher_http
        self.student_name = student_name
        self.student_ip = student_ip
        self.student_mac = student_mac
        self.chat_store = chat_store
        self.get_student_note = get_student_note

        self.setWindowTitle("给老师发消息（保留 24 小时记录）")
        self.resize(450, 520)
        self.setStyleSheet(
            "QDialog { background: #F5F5F7; color: #1D1D1F; font-family: 'Microsoft YaHei UI'; }"
            "QLabel { color: #1D1D1F; background: transparent; }"
            "QLineEdit {"
            "  background: #FFFFFF; color: #1D1D1F; border: 1px solid #D2D2D7;"
            "  border-radius: 8px; padding: 8px 10px; font-size: 13px;"
            "}"
            "QLineEdit:focus { border: 1.5px solid #007AFF; }"
            "QPushButton {"
            "  background: #007AFF; color: #FFFFFF; border: none; border-radius: 8px;"
            "  padding: 8px 16px; font-size: 13px; font-weight: 600;"
            "}"
            "QPushButton:hover { background: #0066D6; }"
            "QPushButton:disabled { background: #AEAEB2; }"
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        hdr = QHBoxLayout()
        lbl_t = QLabel("<b>与老师的消息会话</b>")
        lbl_t.setStyleSheet("font-size: 14px;")
        hdr.addWidget(lbl_t, 1)
        lbl_ttl = QLabel("消息自动记忆 24 小时")
        lbl_ttl.setStyleSheet(
            "background: #EAF3FF; color: #007AFF; border-radius: 9px; padding: 3px 9px; font-size: 11px; font-weight: 600;"
        )
        hdr.addWidget(lbl_ttl)
        root.addLayout(hdr)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setStyleSheet(
            "QScrollArea { background: #FFFFFF; border: 1px solid #E5E5EA; border-radius: 10px; }"
        )
        self.msg_host = QWidget()
        self.msg_host.setStyleSheet("background: #FFFFFF;")
        self.msg_lay = QVBoxLayout(self.msg_host)
        self.msg_lay.setContentsMargins(12, 12, 12, 12)
        self.msg_lay.setSpacing(10)
        self.msg_lay.addStretch()
        self.scroll.setWidget(self.msg_host)
        root.addWidget(self.scroll, 1)

        self._empty_lbl = QLabel("最近 24 小时暂无消息，可在下方直接向老师提问或留言。")
        self._empty_lbl.setAlignment(Qt.AlignCenter)
        self._empty_lbl.setStyleSheet("color: #86868B; font-size: 12px; padding: 20px;")
        self.msg_lay.insertWidget(0, self._empty_lbl)

        self.lbl_status = QLabel("")
        self.lbl_status.setStyleSheet("color: #86868B; font-size: 11px;")
        self.lbl_status.setVisible(False)
        root.addWidget(self.lbl_status)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.ed_input = QLineEdit()
        self.ed_input.setPlaceholderText("输入想发给老师的消息（按 Enter 发送）...")
        self.ed_input.returnPressed.connect(self._on_send)
        row.addWidget(self.ed_input, 1)

        self.btn_send = QPushButton("发送")
        self.btn_send.setAutoDefault(False)
        self.btn_send.setDefault(False)
        self.btn_send.clicked.connect(self._on_send)
        row.addWidget(self.btn_send)
        root.addLayout(row)

        self.send_result.connect(self._on_send_result)
        self.reload_messages()

    def reload_messages(self):
        while self.msg_lay.count() > 1:
            item = self.msg_lay.takeAt(0)
            w = item.widget()
            if w is not None and w is not self._empty_lbl:
                w.deleteLater()
        msgs = self.chat_store.get_messages("teacher")
        if not msgs:
            self._empty_lbl.setVisible(True)
            if self.msg_lay.indexOf(self._empty_lbl) < 0:
                self.msg_lay.insertWidget(0, self._empty_lbl)
            return
        self._empty_lbl.setVisible(False)
        for m in msgs:
            self._insert_bubble(m)
        QTimer.singleShot(20, self._scroll_bottom)

    def append_message(self, entry: dict):
        self._empty_lbl.setVisible(False)
        self._insert_bubble(entry)
        QTimer.singleShot(20, self._scroll_bottom)

    def _insert_bubble(self, entry: dict):
        is_me = str(entry.get("sender")) == "student"
        txt = str(entry.get("text") or "")
        t_str = _fmt_student_chat_time(float(entry.get("ts") or time.time()))
        who = "我" if is_me else (str(entry.get("sender_name") or "") or "老师")

        row_w = QWidget()
        row_w.setStyleSheet("background: transparent;")
        rl = QHBoxLayout(row_w)
        rl.setContentsMargins(0, 0, 0, 0)

        bubble = QFrame()
        bubble.setMaximumWidth(310)
        bl = QVBoxLayout(bubble)
        bl.setContentsMargins(11, 8, 11, 8)
        bl.setSpacing(3)

        meta = QLabel(f"{who} · {t_str}")
        body = QLabel(txt)
        body.setWordWrap(True)
        body.setTextInteractionFlags(Qt.TextSelectableByMouse)

        if is_me:
            bubble.setStyleSheet("QFrame { background: #007AFF; border-radius: 12px; }")
            meta.setStyleSheet("color: #D6EAFF; font-size: 10px; background: transparent;")
            body.setStyleSheet("color: #FFFFFF; font-size: 13px; background: transparent;")
            rl.addStretch()
            rl.addWidget(bubble)
        else:
            bubble.setStyleSheet("QFrame { background: #E9E9EE; border-radius: 12px; }")
            meta.setStyleSheet("color: #6E6E73; font-size: 10px; background: transparent;")
            body.setStyleSheet("color: #1D1D1F; font-size: 13px; background: transparent;")
            rl.addWidget(bubble)
            rl.addStretch()

        bl.addWidget(meta)
        bl.addWidget(body)
        self.msg_lay.insertWidget(max(0, self.msg_lay.count() - 1), row_w)

    def _scroll_bottom(self):
        bar = self.scroll.verticalScrollBar()
        if bar is not None:
            bar.setValue(bar.maximum())

    def _on_send(self):
        txt = self.ed_input.text().strip()
        if not txt:
            return
        self.ed_input.clear()
        self.btn_send.setEnabled(False)
        self.lbl_status.setText("正在发送给老师...")
        self.lbl_status.setStyleSheet("color: #86868B; font-size: 11px;")
        self.lbl_status.setVisible(True)
        now_ts = time.time()
        base_url = str(self.get_teacher_http() or "").rstrip("/")

        cur_note = str(self.get_student_note() or "").strip() if callable(self.get_student_note) else ""

        def _worker():
            try:
                body = json.dumps({
                    "ip": self.student_ip,
                    "mac": self.student_mac,
                    "name": self.student_name,
                    "student_note": cur_note,
                    "text": txt,
                    "ts": now_ts,
                }).encode("utf-8")
                req = urllib.request.Request(
                    f"{base_url}/api/student_chat",
                    data=body,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                urllib.request.urlopen(req, timeout=4.0).read()
                entry = self.chat_store.append("teacher", "student", txt, ts=now_ts, sender_name=(cur_note or self.student_name))
                self.send_result.emit(True, "", entry)
            except Exception as e:
                self.send_result.emit(False, f"发送失败（请确认教师端在线）：{e}", {"text": txt})

        threading.Thread(target=_worker, daemon=True).start()

    def _on_send_result(self, ok: bool, err: str, entry: dict):
        self.btn_send.setEnabled(True)
        if ok:
            self.lbl_status.setVisible(False)
            self.append_message(entry)
            self.ed_input.setFocus()
        else:
            self.lbl_status.setText(err)
            self.lbl_status.setStyleSheet("color: #D70015; font-size: 11px;")
            self.lbl_status.setVisible(True)
            if not self.ed_input.text():
                self.ed_input.setText(str(entry.get("text") or ""))


class StudentGroupDrawDialog(QDialog):
    """Minimalist 21st.dev FlipCard random grouping popup for Student PC (interactive card pick & auto-assign reveal)."""

    draw_response = Signal(bool, dict, str)

    def __init__(
        self,
        session_id: str,
        group_names: list[str],
        group_colors: list[str],
        interactive: bool,
        draw_url: str = "",
        student_name: str = "",
        student_ip: str = "",
        student_mac: str = "",
        student_note: str = "",
        preassigned: dict | None = None,
        on_assigned=None,
        parent=None,
    ):
        super().__init__(parent)
        self.session_id = session_id
        self.group_names = list(group_names) or ["第 1 组", "第 2 组", "第 3 组", "第 4 组"]
        self.group_colors = list(group_colors) or [GROUP_PALETTE[i % len(GROUP_PALETTE)] for i in range(len(self.group_names))]
        self.interactive = bool(interactive)
        self.draw_url = draw_url
        self.student_name = student_name
        self.student_ip = student_ip
        self.student_mac = student_mac
        self.student_note = str(student_note or "").strip()
        self.on_assigned = on_assigned
        self._pending_result: dict | None = preassigned
        self._picked_card_idx: int = -1
        self._busy = False
        self._has_drawn = False
        self.cards: list[FlipCardWidget] = []

        self.setWindowTitle("随机分组" if interactive else "分组结果")
        self.setStyleSheet(
            "QDialog { background: #FAFAFA; color: #18181B; font-family: 'Microsoft YaHei UI'; }"
            "QLabel { color: #18181B; background: transparent; }"
            "QPushButton { background: #18181B; color: #FAFAFA; border: none; border-radius: 10px; padding: 9px 26px; font-size: 13px; font-weight: 600; }"
            "QPushButton:hover { background: #27272A; }"
            "QPushButton:disabled { background: #A1A1AA; }"
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(12)

        self.lbl_title = QLabel("点击任意一张卡片抽取小组" if interactive else "已分配小组")
        self.lbl_title.setAlignment(Qt.AlignCenter)
        self.lbl_title.setStyleSheet("font-size: 15px; font-weight: 600; color: #18181B;")
        root.addWidget(self.lbl_title)

        card_grid = QGridLayout()
        card_grid.setSpacing(2)
        card_grid.setAlignment(Qt.AlignCenter)

        if interactive:
            n = len(self.group_names)
            compact = n > 4
            cw, ch = (168, 232) if compact else (196, 270)
            cols = min(4, n) if n <= 4 else (3 if n <= 6 else 4)
            for i in range(n):
                c = FlipCardWidget(
                    card_index=i,
                    card_number=i + 1,
                    card_w=cw,
                    card_h=ch,
                    can_flip=True,
                    parent=self,
                )
                c.clicked.connect(self._on_card_clicked)
                c.flip_finished.connect(self._on_flip_finished)
                self.cards.append(c)
                card_grid.addWidget(c, i // cols, i % cols)
        else:
            gi = int((preassigned or {}).get("group_index", 0))
            gname = str((preassigned or {}).get("group_name") or (self.group_names[gi] if 0 <= gi < len(self.group_names) else f"第 {gi + 1} 组"))
            mems = list((preassigned or {}).get("members") or [])
            content = " · ".join(mems) if mems else "临时作业分组"
            c = FlipCardWidget(
                card_index=0,
                card_number=gi + 1,
                back_title=gname,
                back_content=content,
                back_badge_num=f"{gi + 1:02d}",
                card_w=220,
                card_h=300,
                can_flip=False,
                parent=self,
            )
            c.flip_finished.connect(self._on_flip_finished)
            self.cards.append(c)
            card_grid.addWidget(c, 0, 0)

        root.addLayout(card_grid)

        self.lbl_result = QLabel("")
        self.lbl_result.setAlignment(Qt.AlignCenter)
        self.lbl_result.setStyleSheet("font-size: 12px; color: #71717A;")
        self.lbl_result.setVisible(False)
        root.addWidget(self.lbl_result)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        self.btn_action = QPushButton("确定")
        self.btn_action.setVisible(False)
        self.btn_action.clicked.connect(self.accept)
        btn_row.addWidget(self.btn_action)
        btn_row.addStretch()
        root.addLayout(btn_row)

        self.draw_response.connect(self._on_draw_response)
        self.adjustSize()

        if not interactive and preassigned is not None:
            self._picked_card_idx = 0
            QTimer.singleShot(340, lambda: self.cards[0].flip_to(True, duration_sec=0.72))

    def _on_card_clicked(self, card_idx: int):
        if self._busy or self._has_drawn or not (0 <= card_idx < len(self.cards)):
            return
        self._busy = True
        self._picked_card_idx = card_idx
        for i, c in enumerate(self.cards):
            c.set_can_flip(False)
            if i != card_idx:
                c.set_dimmed(True)
        self.lbl_result.setVisible(False)

        def _worker():
            try:
                body = json.dumps({
                    "session_id": self.session_id,
                    "ip": self.student_ip,
                    "mac": self.student_mac,
                    "name": self.student_name,
                    "student_note": self.student_note,
                }).encode("utf-8")
                req = urllib.request.Request(
                    self.draw_url,
                    data=body,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                raw = urllib.request.urlopen(req, timeout=5.0).read()
                data = json.loads(raw.decode("utf-8"))
                if data.get("ok"):
                    self.draw_response.emit(True, data, "")
                else:
                    self.draw_response.emit(False, {}, str(data.get("error") or "抽组失败"))
            except Exception as e:
                self.draw_response.emit(False, {}, f"连接老师端失败：{e}")

        threading.Thread(target=_worker, daemon=True).start()

    def _on_draw_response(self, ok: bool, data: dict, err: str):
        if not ok:
            self._busy = False
            for c in self.cards:
                c.set_can_flip(True)
                c.set_dimmed(False)
            self.lbl_result.setText(err)
            self.lbl_result.setStyleSheet("font-size: 12px; color: #DC2626;")
            self.lbl_result.setVisible(True)
            return
        self._pending_result = data
        gi = int(data.get("group_index", 0))
        gname = str(data.get("group_name") or (self.group_names[gi] if 0 <= gi < len(self.group_names) else f"第 {gi + 1} 组"))
        mems = list(data.get("members") or [])
        content = " · ".join(mems) if mems else "临时作业分组"
        card = self.cards[self._picked_card_idx]
        card.set_back_data(title=gname, content=content, badge_num=f"{gi + 1:02d}")
        card.flip_to(True, duration_sec=0.68)

    def _on_flip_finished(self, card_idx: int, is_flipped: bool):
        if not is_flipped:
            return
        self._has_drawn = True
        self._busy = False
        info = self._pending_result or {}
        gi = int(info.get("group_index", 0))
        gname = str(info.get("group_name") or (self.group_names[gi] if 0 <= gi < len(self.group_names) else f"第 {gi + 1} 组"))
        self.lbl_title.setText(f"你已进入 {gname}")
        self.btn_action.setVisible(True)
        if callable(self.on_assigned):
            self.on_assigned(info)


class TeamInvitePopup(QWidget):
    """Translucent Apple-style floating team-up invitation toast on Student desktop (zero black corners)."""

    responded = Signal(str, bool)  # invite_id, accept
    open_hub_requested = Signal()
    dismissed = Signal(str)  # invite_id

    SHADOW_PAD = 12

    def __init__(self, invite_id: str, from_name: str, from_group_name: str = "", parent=None):
        super().__init__(parent)
        self.invite_id = invite_id
        self.from_name = from_name
        self.from_group_name = from_group_name
        self.setWindowFlags(Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setAutoFillBackground(False)
        self.setFixedWidth(346 + self.SHADOW_PAD * 2)

        self.setStyleSheet(
            "TeamInvitePopup QLabel { background: transparent; color: #18181B; font-family: 'Microsoft YaHei UI'; }"
            "TeamInvitePopup QPushButton { background: #F4F4F5; color: #18181B; border: 1px solid #E4E4E7; border-radius: 8px; padding: 6px 14px; font-size: 12px; font-weight: 600; min-height: 20px; }"
            "TeamInvitePopup QPushButton:hover { background: #E4E4E7; }"
            "TeamInvitePopup QPushButton#AcceptBtn { background: #007AFF; color: #FFFFFF; border: none; }"
            "TeamInvitePopup QPushButton#AcceptBtn:hover { background: #0066D6; }"
            "TeamInvitePopup QPushButton#CloseBtn { background: transparent; color: #71717A; border: none; font-size: 13px; padding: 0px; min-height: 18px; }"
            "TeamInvitePopup QPushButton#CloseBtn:hover { background: #F4F4F5; color: #18181B; }"
        )

        pad = self.SHADOW_PAD
        root = QVBoxLayout(self)
        root.setContentsMargins(pad + 14, pad + 12, pad + 14, pad + 12)
        root.setSpacing(8)

        hdr = QHBoxLayout()
        hdr.setSpacing(6)
        dot = QFrame()
        dot.setFixedSize(8, 8)
        dot.setStyleSheet("background: #18181B; border-radius: 4px; border: none;")
        hdr.addWidget(dot)
        lbl_t = QLabel("收到组队申请")
        lbl_t.setStyleSheet("font-size: 12px; font-weight: 700; color: #71717A;")
        hdr.addWidget(lbl_t, 1)
        btn_x = QPushButton("x")
        btn_x.setObjectName("CloseBtn")
        btn_x.setFixedSize(20, 20)
        btn_x.clicked.connect(self._on_dismiss)
        hdr.addWidget(btn_x)
        root.addLayout(hdr)

        body_txt = (
            f"{from_name} 邀请你加入【{from_group_name}】"
            if from_group_name
            else f"{from_name} 申请与你自由组队"
        )
        lbl_body = QLabel(body_txt)
        lbl_body.setWordWrap(True)
        lbl_body.setStyleSheet("font-size: 14px; font-weight: 600; color: #18181B;")
        lbl_body.setCursor(Qt.PointingHandCursor)
        lbl_body.mousePressEvent = lambda ev: self.open_hub_requested.emit() if ev.button() == Qt.LeftButton else None
        root.addWidget(lbl_body)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self.btn_accept = QPushButton("同意组队")
        self.btn_accept.setObjectName("AcceptBtn")
        self.btn_accept.setFixedHeight(32)
        self.btn_accept.setCursor(Qt.PointingHandCursor)
        self.btn_accept.clicked.connect(lambda: self._emit_response(True))
        btn_row.addWidget(self.btn_accept, 1)

        self.btn_decline = QPushButton("婉拒")
        self.btn_decline.setFixedHeight(32)
        self.btn_decline.setCursor(Qt.PointingHandCursor)
        self.btn_decline.clicked.connect(lambda: self._emit_response(False))
        btn_row.addWidget(self.btn_decline)
        root.addLayout(btn_row)
        self.adjustSize()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        pad = float(self.SHADOW_PAD)
        rect = QRectF(pad, pad, max(20.0, self.width() - pad * 2.0), max(20.0, self.height() - pad * 2.0))
        r = 14.0
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(15, 23, 42, 10))
        p.drawRoundedRect(rect.adjusted(-3.0, 1.5, 3.0, 6.0), r + 3.0, r + 3.0)
        p.setBrush(QColor(15, 23, 42, 18))
        p.drawRoundedRect(rect.adjusted(-1.0, 0.5, 1.0, 3.0), r + 1.0, r + 1.0)
        p.setBrush(QColor(255, 255, 255, 252))
        p.setPen(QPen(QColor(228, 228, 231, 240), 1.0))
        p.drawRoundedRect(rect, r, r)

    def _emit_response(self, accept: bool):
        self.btn_accept.setEnabled(False)
        self.btn_decline.setEnabled(False)
        self.responded.emit(self.invite_id, accept)
        self._on_dismiss()

    def _on_dismiss(self):
        self.hide()
        self.dismissed.emit(self.invite_id)


CHAT_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".ico", ".tif", ".tiff"}
CHAT_VIDEO_EXTS = {".mp4", ".mkv", ".mov", ".avi", ".webm", ".flv", ".wmv", ".m4v", ".ts", ".mpg", ".mpeg"}
CHAT_TEXT_EXTS = {
    ".txt", ".md", ".markdown", ".json", ".csv", ".py", ".js", ".jsx", ".ts", ".tsx",
    ".html", ".htm", ".css", ".xml", ".yaml", ".yml", ".ini", ".cfg", ".conf", ".log",
    ".srt", ".ass", ".bat", ".ps1", ".sh", ".c", ".cpp", ".h", ".hpp", ".java", ".cs",
    ".go", ".rs", ".sql", ".vue",
}


def _classify_attachment(filename: str) -> str:
    suf = Path(str(filename or "")).suffix.lower()
    if suf in CHAT_IMAGE_EXTS:
        return "image"
    if suf in CHAT_VIDEO_EXTS:
        return "video"
    if suf in CHAT_TEXT_EXTS:
        return "text"
    return "other"


def _is_dir_writable(target: Path) -> bool:
    try:
        target.mkdir(parents=True, exist_ok=True)
        probe = target / f".cc_write_probe_{os.getpid()}"
        probe.write_bytes(b"ok")
        probe.unlink(missing_ok=True)
        return True
    except Exception:
        return False


def select_default_chat_files_dir(
    custom_dir: str = "",
    drives_override: list[tuple[str, int]] | None = None,
    fallback_dir: Path | None = None,
) -> Path:
    """Select the default local auto-receive directory for student chat attachments:
    - If student set a valid custom_dir, use it.
    - Otherwise on Windows, prefer a writable non-C fixed local drive (largest free space first),
      storing files in '<Drive>:\\ClassCast小组文件'.
    - If the PC only has C: (or no writable non-C drive exists), cleanly fall back to C: user folder.
    """
    if custom_dir and str(custom_dir).strip():
        cand = Path(str(custom_dir).strip())
        if _is_dir_writable(cand):
            return cand

    fb = fallback_dir if fallback_dir is not None else (Path.home() / "ClassCast小组文件")

    if drives_override is not None:
        ordered = sorted(drives_override, key=lambda x: int(x[1]), reverse=True)
        for root_s, _free in ordered:
            cand = Path(root_s) / "ClassCast小组文件"
            if _is_dir_writable(cand):
                return cand
        fb.mkdir(parents=True, exist_ok=True)
        return fb

    if IS_WIN:
        candidates: list[tuple[str, int]] = []
        try:
            get_drive_type = ctypes.windll.kernel32.GetDriveTypeW
            for letter in "DEFGHIJKLMNOPQRSTUVWXYZ":
                root_s = f"{letter}:\\"
                try:
                    # DRIVE_FIXED == 3 (skip CD-ROM, network drives, unmounted removable drives)
                    if int(get_drive_type(root_s)) == 3 and os.path.exists(root_s):
                        usage = shutil.disk_usage(root_s)
                        candidates.append((root_s, int(usage.free)))
                except Exception:
                    continue
        except Exception:
            pass
        candidates.sort(key=lambda x: x[1], reverse=True)
        for root_s, _free in candidates:
            cand = Path(root_s) / "ClassCast小组文件"
            if _is_dir_writable(cand):
                return cand

    try:
        fb.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    return fb


def reveal_in_file_manager(path: Path) -> None:
    """Open the containing folder and highlight the exact file in Windows Explorer / macOS Finder."""
    try:
        if IS_WIN and path.exists():
            subprocess.Popen(["explorer", f"/select,{str(path)}"], creationflags=SUBPROCESS_FLAGS)
            return
        if IS_MAC and path.exists():
            subprocess.Popen(["open", "-R", str(path)])
            return
    except Exception:
        pass
    open_path_in_os(path.parent if path.parent.exists() else path)


def _read_text_preview(path: Path, max_bytes: int = 2_000_000) -> tuple[str, bool]:
    """Read local text file with UTF-8 / UTF-8-SIG / GB18030 fallback; returns (text, truncated)."""
    truncated = False
    try:
        sz = int(path.stat().st_size)
        truncated = sz > max_bytes
        with open(path, "rb") as fp:
            raw = fp.read(max_bytes)
    except Exception as e:
        return f"无法读取文件内容：{e}", False
    for enc in ("utf-8-sig", "utf-8", "gb18030", "gbk", "utf-16"):
        try:
            return raw.decode(enc), truncated
        except Exception:
            continue
    return raw.decode("utf-8", errors="replace"), truncated


def _open_video_preview(video_path: Path, title: str = "") -> None:
    """Preview a local video immediately via bundled mpv (hardware-decoded with timeline & controls),
    falling back seamlessly to the local system player if mpv is unavailable.
    """
    if not video_path.exists():
        return
    mpv_bin = find_mpv_bin()
    if mpv_bin:
        try:
            win_title = f"视频预览 - {title or video_path.name}"
            cmd = [
                str(mpv_bin),
                f"--title={win_title}",
                "--force-window=yes",
                "--osc=yes",
                "--keep-open=yes",
                "--autofit=960x540",
                "--hwdec=auto-safe",
                str(video_path),
            ]
            subprocess.Popen(cmd, creationflags=SUBPROCESS_FLAGS if IS_WIN else 0)
            return
        except Exception:
            pass
    open_path_in_os(video_path)


def _paint_rounded_image_pixmap(img_path: Path, max_w: int = 248, max_h: int = 168) -> QPixmap | None:
    pix = QPixmap(str(img_path))
    if pix.isNull():
        return None
    scaled = pix.scaled(max_w, max_h, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    out = QPixmap(scaled.size())
    out.fill(Qt.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setRenderHint(QPainter.SmoothPixmapTransform, True)
    clip = QPainterPath()
    clip.addRoundedRect(QRectF(0, 0, scaled.width(), scaled.height()), 8.0, 8.0)
    p.setClipPath(clip)
    p.drawPixmap(0, 0, scaled)
    p.end()
    return out


def _paint_video_poster_pixmap(thumb_path: Path | None, duration_str: str = "", width: int = 248, height: int = 138) -> QPixmap:
    out = QPixmap(width, height)
    out.fill(Qt.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setRenderHint(QPainter.SmoothPixmapTransform, True)
    clip = QPainterPath()
    clip.addRoundedRect(QRectF(0, 0, width, height), 8.0, 8.0)
    p.setClipPath(clip)

    loaded = False
    if thumb_path is not None and thumb_path.exists():
        raw = QPixmap(str(thumb_path))
        if not raw.isNull():
            sc = raw.scaled(width, height, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
            x0 = (width - sc.width()) // 2
            y0 = (height - sc.height()) // 2
            p.drawPixmap(x0, y0, sc)
            p.fillRect(0, 0, width, height, QColor(0, 0, 0, 52))
            loaded = True
    if not loaded:
        grad = QLinearGradient(0, 0, width, height)
        grad.setColorAt(0.0, QColor("#1F2937"))
        grad.setColorAt(1.0, QColor("#09090B"))
        p.fillRect(0, 0, width, height, grad)

    # Translucent Apple circular play button in center
    cx, cy = width / 2.0, height / 2.0
    r = 21.0
    p.setPen(QPen(QColor(255, 255, 255, 190), 1.5))
    p.setBrush(QColor(0, 0, 0, 150))
    p.drawEllipse(QPointF(cx, cy), r, r)
    tri = QPolygonF([
        QPointF(cx - 5.5, cy - 8.5),
        QPointF(cx - 5.5, cy + 8.5),
        QPointF(cx + 9.5, cy),
    ])
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(255, 255, 255, 245))
    p.drawPolygon(tri)

    # Bottom-right duration pill if known
    if duration_str:
        f = QFont("Microsoft YaHei UI", 8)
        f.setBold(True)
        p.setFont(f)
        fm = p.fontMetrics()
        tw = fm.horizontalAdvance(duration_str) + 12
        th = 18
        rx = width - tw - 7
        ry = height - th - 7
        p.setBrush(QColor(0, 0, 0, 178))
        p.setPen(Qt.NoPen)
        p.drawRoundedRect(QRectF(rx, ry, tw, th), 5.0, 5.0)
        p.setPen(QColor(255, 255, 255))
        p.drawText(QRectF(rx, ry, tw, th), Qt.AlignCenter, duration_str)
    p.end()
    return out


class ChatAttachmentManager(QObject):
    """Automatically receives incoming student chat attachments to a local non-C drive (falling back to C:),
    maintains a persistent file_id -> local_path index, and generates cached video poster thumbnails via ffmpeg.
    """

    file_ready = Signal(str, str)  # file_id, local_path
    file_progress = Signal(str, int)  # file_id, pct (0..100)
    file_failed = Signal(str, str)  # file_id, error
    video_thumb_ready = Signal(str, str, str)  # file_id, thumb_jpg_path, duration_str

    def __init__(self, root_dir: Path, parent=None):
        super().__init__(parent)
        self._lock = threading.Lock()
        self.root_dir: Path = Path(root_dir)
        self.root_dir.mkdir(parents=True, exist_ok=True)
        self._thumb_dir: Path = self.root_dir / ".thumbs"
        self._thumb_dir.mkdir(parents=True, exist_ok=True)
        self._index_path: Path = self.root_dir / ".file_index.json"
        self._index: dict[str, dict] = {}
        self._inflight: set[str] = set()
        self._thumb_inflight: set[str] = set()
        self._seq = 0
        self._dl_q: queue.PriorityQueue = queue.PriorityQueue()
        self._load_index()
        # 2 concurrent priority workers: tiny images/texts finish in milliseconds even during a multi-GB video download
        for _ in range(2):
            threading.Thread(target=self._download_worker_loop, daemon=True).start()

    def set_root_dir(self, new_dir: Path) -> None:
        new_p = Path(new_dir)
        new_p.mkdir(parents=True, exist_ok=True)
        with self._lock:
            self.root_dir = new_p
            self._thumb_dir = new_p / ".thumbs"
            self._thumb_dir.mkdir(parents=True, exist_ok=True)
            self._index_path = new_p / ".file_index.json"
        self._load_index()

    def _load_index(self) -> None:
        with self._lock:
            if not self._index_path.exists():
                self._index = {}
                return
            try:
                raw = json.loads(self._index_path.read_text(encoding="utf-8"))
                self._index = raw if isinstance(raw, dict) else {}
            except Exception:
                self._index = {}

    def _save_index_unlocked(self) -> None:
        try:
            self.root_dir.mkdir(parents=True, exist_ok=True)
            tmp = self._index_path.with_name(self._index_path.name + ".tmp")
            tmp.write_text(json.dumps(self._index, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self._index_path)
        except Exception:
            pass

    def get_local_path(self, file_id: str, expected_size: int = 0) -> Path | None:
        fid = str(file_id or "").strip()
        if not fid:
            return None
        with self._lock:
            rec = self._index.get(fid)
        if not isinstance(rec, dict):
            return None
        p_str = str(rec.get("path") or "").strip()
        if not p_str:
            return None
        p = Path(p_str)
        try:
            if p.exists() and p.is_file():
                if expected_size > 0 and p.stat().st_size != expected_size:
                    return None
                return p
        except Exception:
            pass
        return None

    def register_local_file(self, file_id: str, local_path: Path, filename: str = "", size: int = 0) -> None:
        fid = str(file_id or "").strip()
        if not fid:
            return
        with self._lock:
            self._index[fid] = {
                "path": str(local_path),
                "filename": str(filename or local_path.name),
                "size": int(size or (local_path.stat().st_size if local_path.exists() else 0)),
                "ts": time.time(),
            }
            self._save_index_unlocked()

    def _alloc_dest_path_unlocked(self, fid: str, orig_filename: str) -> Path:
        self.root_dir.mkdir(parents=True, exist_ok=True)
        safe_fn = "".join(c for c in Path(orig_filename or "attachment").name if c not in r'\/:*?"<>|').strip() or f"file_{fid}"
        cand = self.root_dir / safe_fn
        # Check if another file_id already owns cand or if cand already exists on disk
        claimed = {str(v.get("path") or "").lower() for k, v in self._index.items() if k != fid and isinstance(v, dict)}
        if not cand.exists() and str(cand).lower() not in claimed:
            return cand
        stem, suf = cand.stem, cand.suffix
        for i in range(2, 10000):
            alt = self.root_dir / f"{stem}_{i}{suf}"
            if not alt.exists() and str(alt).lower() not in claimed:
                return alt
        return self.root_dir / f"{fid}_{safe_fn}"

    def ensure_received(self, att: dict, get_teacher_http) -> Path | None:
        if not isinstance(att, dict):
            return None
        fid = str(att.get("file_id") or "").strip()
        if not fid:
            return None
        fsize = int(att.get("size") or 0)
        fname = str(att.get("filename") or "附件文件").strip() or "附件文件"
        existing = self.get_local_path(fid, expected_size=fsize)
        if existing is not None:
            if _classify_attachment(fname) == "video":
                self.ensure_video_thumb(fid, existing)
            return existing

        furl = str(att.get("url") or f"/chat_file/{fid}").strip()
        try:
            base = str(get_teacher_http() or "").strip()
        except Exception:
            base = ""
        if not base and not furl.startswith("http"):
            return None
        full_url = furl if furl.startswith("http") else f"{base}{furl}"

        with self._lock:
            if fid in self._inflight:
                return None
            self._inflight.add(fid)
            self._seq += 1
            prio = (fsize if fsize > 0 else 10_000_000, self._seq)
        self._dl_q.put((prio[0], prio[1], fid, fname, fsize, full_url))
        return None

    def _download_worker_loop(self) -> None:
        while True:
            _sz_prio, _seq, fid, fname, fsize, full_url = self._dl_q.get()
            part_path: Path | None = None
            try:
                with self._lock:
                    dest = self._alloc_dest_path_unlocked(fid, fname)
                part_path = dest.with_name(dest.name + f".{fid[:6]}.part")
                req = urllib.request.Request(full_url, method="GET")
                with urllib.request.urlopen(req, timeout=600) as resp:
                    tot = int(resp.headers.get("Content-Length") or fsize or 0)
                    done = 0
                    last_pct = -1
                    with open(part_path, "wb") as fp:
                        while True:
                            chunk = resp.read(1048576)  # 1 MB streaming chunks
                            if not chunk:
                                break
                            fp.write(chunk)
                            done += len(chunk)
                            pct = int(done * 100 / tot) if tot > 0 else 100
                            if pct != last_pct:
                                last_pct = pct
                                self.file_progress.emit(fid, pct)
                os.replace(part_path, dest)
                part_path = None
                self.register_local_file(fid, dest, filename=fname, size=done)
                self.file_ready.emit(fid, str(dest))
                if _classify_attachment(fname) == "video":
                    self.ensure_video_thumb(fid, dest)
            except Exception as e:
                if part_path is not None:
                    try:
                        part_path.unlink(missing_ok=True)
                    except Exception:
                        pass
                self.file_failed.emit(fid, str(e))
            finally:
                with self._lock:
                    self._inflight.discard(fid)

    def get_cached_video_thumb(self, file_id: str) -> tuple[Path | None, str]:
        fid = str(file_id or "").strip()
        if not fid:
            return None, ""
        jpg = self._thumb_dir / f"{fid}.jpg"
        dur_p = self._thumb_dir / f"{fid}.dur"
        dur_s = ""
        if dur_p.exists():
            try:
                dur_s = dur_p.read_text(encoding="utf-8").strip()
            except Exception:
                dur_s = ""
        return (jpg if jpg.exists() and jpg.stat().st_size > 200 else None), dur_s

    def ensure_video_thumb(self, file_id: str, video_path: Path) -> None:
        fid = str(file_id or "").strip()
        if not fid or not video_path.exists():
            return
        cached_jpg, cached_dur = self.get_cached_video_thumb(fid)
        if cached_jpg is not None:
            self.video_thumb_ready.emit(fid, str(cached_jpg), cached_dur)
            return
        with self._lock:
            if fid in self._thumb_inflight:
                return
            self._thumb_inflight.add(fid)

        def _worker():
            try:
                self._thumb_dir.mkdir(parents=True, exist_ok=True)
                ff = find_ffmpeg_bin()
                if not ff:
                    return
                out_jpg = self._thumb_dir / f"{fid}.jpg"
                tmp_jpg = self._thumb_dir / f"{fid}.tmp.jpg"
                dur_p = self._thumb_dir / f"{fid}.dur"
                dur_str = ""
                for ss_val in ("0.5", "0"):
                    cmd = [
                        str(ff), "-hide_banner", "-y",
                        "-ss", ss_val,
                        "-i", str(video_path),
                        "-vframes", "1",
                        "-vf", "scale=320:-2",
                        "-q:v", "4",
                        str(tmp_jpg),
                    ]
                    cp = subprocess.run(
                        cmd,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.PIPE,
                        timeout=12,
                        creationflags=SUBPROCESS_FLAGS if IS_WIN else 0,
                    )
                    if not dur_str and cp.stderr:
                        err_txt = cp.stderr.decode("utf-8", errors="ignore")
                        m = re.search(r"Duration:\s*(\d+):(\d+):(\d+)", err_txt)
                        if m:
                            hh, mm, ss = int(m.group(1)), int(m.group(2)), int(m.group(3))
                            dur_str = f"{hh}:{mm:02d}:{ss:02d}" if hh > 0 else f"{mm:02d}:{ss:02d}"
                    if tmp_jpg.exists() and tmp_jpg.stat().st_size > 200:
                        break
                if dur_str:
                    try:
                        dur_p.write_text(dur_str, encoding="utf-8")
                    except Exception:
                        pass
                if tmp_jpg.exists() and tmp_jpg.stat().st_size > 200:
                    os.replace(tmp_jpg, out_jpg)
                    self.video_thumb_ready.emit(fid, str(out_jpg), dur_str)
            except Exception:
                pass
            finally:
                with self._lock:
                    self._thumb_inflight.discard(fid)

        threading.Thread(target=_worker, daemon=True).start()


class ChatPreviewDialog(QDialog):
    """Apple minimalist built-in preview dialog for local images and text files (with system open, folder reveal & Save As)."""

    def __init__(self, local_path: Path, filename: str, kind: str, parent=None):
        super().__init__(parent)
        self.local_path = Path(local_path)
        self.filename = str(filename or self.local_path.name)
        self.kind = kind
        self._orig_pix: QPixmap | None = None
        self._zoom: float = 1.0

        self.setWindowTitle(f"预览 - {self.filename}")
        self.resize(860, 620)
        self.setWindowFlags(
            Qt.Window
            | Qt.WindowTitleHint
            | Qt.WindowSystemMenuHint
            | Qt.WindowCloseButtonHint
            | Qt.WindowMaximizeButtonHint
        )
        self.setStyleSheet(
            "QDialog { background: #F5F5F7; color: #18181B; font-family: 'Microsoft YaHei UI'; }"
            "QFrame#PreviewSurface { background: #FFFFFF; border: 1px solid #E4E4E7; border-radius: 12px; }"
            "QLabel { color: #18181B; background: transparent; border: none; }"
            "QPlainTextEdit { background: #FFFFFF; color: #18181B; border: none; font-family: 'Consolas', 'Microsoft YaHei UI'; font-size: 13px; padding: 10px; }"
            "QPushButton { background: #F4F4F5; color: #18181B; border: 1px solid #D4D4D8; border-radius: 8px; padding: 6px 14px; font-size: 12px; font-weight: 600; }"
            "QPushButton:hover { background: #E4E4E7; }"
            "QPushButton#PrimaryBtn { background: #18181B; color: #FFFFFF; border: none; }"
            "QPushButton#PrimaryBtn:hover { background: #27272A; }"
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        lbl_t = QLabel(self.filename)
        lbl_t.setStyleSheet("font-size: 15px; font-weight: 700; color: #18181B;")
        hdr.addWidget(lbl_t, 1)
        sz = int(self.local_path.stat().st_size) if self.local_path.exists() else 0
        lbl_meta = QLabel(f"{_fmt_bytes(sz)} · 已保存至本地")
        lbl_meta.setStyleSheet("font-size: 12px; color: #71717A;")
        hdr.addWidget(lbl_meta)
        root.addLayout(hdr)

        surface = QFrame()
        surface.setObjectName("PreviewSurface")
        slay = QVBoxLayout(surface)
        slay.setContentsMargins(6, 6, 6, 6)

        if self.kind == "image":
            self._scroll = QScrollArea()
            self._scroll.setWidgetResizable(True)
            self._scroll.setAlignment(Qt.AlignCenter)
            self._scroll.setStyleSheet("QScrollArea { background: #FAFAFA; border: none; border-radius: 8px; }")
            self._img_lbl = QLabel()
            self._img_lbl.setAlignment(Qt.AlignCenter)
            self._orig_pix = QPixmap(str(self.local_path))
            if self._orig_pix.isNull():
                self._img_lbl.setText("无法直接解码此图片，请点击下方「用系统打开」查看。")
            else:
                self._update_image_zoom(fit=True)
            self._scroll.setWidget(self._img_lbl)
            slay.addWidget(self._scroll, 1)
        else:
            txt, truncated = _read_text_preview(self.local_path)
            if truncated:
                note = QLabel("文件超过 2 MB，此处展示前 2 MB 内容预览，可点击下方「用系统打开」查看完整文件。")
                note.setStyleSheet("background: #FEF3C7; color: #92400E; padding: 6px 10px; border-radius: 6px; font-size: 11px;")
                slay.addWidget(note)
            self._text_edit = QPlainTextEdit()
            self._text_edit.setReadOnly(True)
            self._text_edit.setPlainText(txt)
            slay.addWidget(self._text_edit, 1)

        root.addWidget(surface, 1)

        # Bottom action bar
        foot = QHBoxLayout()
        foot.setSpacing(8)
        lbl_path = QLabel(f"本地路径：{self.local_path}")
        lbl_path.setStyleSheet("font-size: 11px; color: #71717A;")
        lbl_path.setTextInteractionFlags(Qt.TextSelectableByMouse)
        foot.addWidget(lbl_path, 1)

        if self.kind == "image" and self._orig_pix and not self._orig_pix.isNull():
            b_zin = QPushButton("放大")
            b_zin.clicked.connect(lambda: self._step_zoom(1.25))
            b_zout = QPushButton("缩小")
            b_zout.clicked.connect(lambda: self._step_zoom(0.8))
            b_zfit = QPushButton("适应窗口")
            b_zfit.clicked.connect(lambda: self._update_image_zoom(fit=True))
            for b in (b_zin, b_zout, b_zfit):
                b.setAutoDefault(False)
                b.setDefault(False)
                b.setCursor(Qt.PointingHandCursor)
                foot.addWidget(b)
        elif self.kind == "text":
            b_copy = QPushButton("复制全文")
            b_copy.setAutoDefault(False)
            b_copy.setDefault(False)
            b_copy.setCursor(Qt.PointingHandCursor)
            b_copy.clicked.connect(lambda: QApplication.clipboard().setText(self._text_edit.toPlainText()))
            foot.addWidget(b_copy)

        b_open = QPushButton("用系统打开")
        b_open.setObjectName("PrimaryBtn")
        b_open.clicked.connect(lambda: open_path_in_os(self.local_path))

        b_dir = QPushButton("打开目录")
        b_dir.clicked.connect(lambda: reveal_in_file_manager(self.local_path))

        b_save = QPushButton("另存为...")
        b_save.clicked.connect(self._save_as)

        b_close = QPushButton("关闭")
        b_close.clicked.connect(self.accept)

        for b in (b_open, b_dir, b_save, b_close):
            b.setAutoDefault(False)
            b.setDefault(False)
            b.setCursor(Qt.PointingHandCursor)
            foot.addWidget(b)
        root.addLayout(foot)

    def _step_zoom(self, factor: float):
        if self._orig_pix is None or self._orig_pix.isNull():
            return
        self._zoom = max(0.15, min(6.0, self._zoom * factor))
        w = max(40, int(self._orig_pix.width() * self._zoom))
        h = max(40, int(self._orig_pix.height() * self._zoom))
        self._img_lbl.setPixmap(self._orig_pix.scaled(w, h, Qt.KeepAspectRatio, Qt.SmoothTransformation))

    def _update_image_zoom(self, fit: bool = True):
        if self._orig_pix is None or self._orig_pix.isNull():
            return
        max_w = max(320, self.width() - 72)
        max_h = max(240, self.height() - 150)
        if fit:
            sc = self._orig_pix.scaled(max_w, max_h, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            self._zoom = sc.width() / max(1, self._orig_pix.width())
            self._img_lbl.setPixmap(sc)

    def _save_as(self):
        default_dst = str((Path.home() / "Desktop" / self.filename))
        dst, _ = QFileDialog.getSaveFileName(self, "另存文件到", default_dst)
        if dst:
            try:
                shutil.copy2(self.local_path, dst)
                QMessageBox.information(self, "保存成功", f"已另存为：\n{dst}")
            except Exception as e:
                QMessageBox.warning(self, "保存失败", str(e))


class _ClickablePreviewLabel(QLabel):
    clicked = Signal()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)


class ChatAttachmentCard(QFrame):
    """Rich interactive attachment card inside a chat bubble:
    - Images: direct inline rounded thumbnail + click-to-lightbox preview + Open + Save As
    - Videos: direct inline ffmpeg poster with play button & duration + click-to-mpv preview + System Open + Save As
    - Texts: direct inline 4-line text snippet preview + click-to-reader preview + Open + Save As
    - Other files: crisp extension badge + auto-received local status + Open + Folder + Save As
    """

    def __init__(
        self,
        att: dict,
        is_me: bool,
        attach_mgr: ChatAttachmentManager,
        get_teacher_http,
        on_save_as,
        parent=None,
    ):
        super().__init__(parent)
        self.att = dict(att)
        self.file_id = str(att.get("file_id") or "")
        self.filename = str(att.get("filename") or "附件文件").strip() or "附件文件"
        self.file_size = int(att.get("size") or 0)
        self.kind = _classify_attachment(self.filename)
        self.is_me = is_me
        self.attach_mgr = attach_mgr
        self.get_teacher_http = get_teacher_http
        self.on_save_as = on_save_as
        self.local_path: Path | None = attach_mgr.get_local_path(self.file_id, expected_size=self.file_size)

        self.setObjectName("AttachCardMe" if is_me else "AttachCardOther")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(9, 8, 9, 8)
        lay.setSpacing(6)

        # 1. Inline preview surface (Image / Video / Text snippet)
        self.preview_lbl: _ClickablePreviewLabel | None = None
        if self.kind in ("image", "video", "text"):
            self.preview_lbl = _ClickablePreviewLabel()
            self.preview_lbl.setCursor(Qt.PointingHandCursor)
            self.preview_lbl.clicked.connect(self.open_preview)
            if self.kind == "text":
                self.preview_lbl.setWordWrap(True)
                self.preview_lbl.setObjectName("TextSnippetMe" if is_me else "TextSnippetOther")
                self.preview_lbl.setMaximumHeight(96)
                self.preview_lbl.setText("正在自动接收文本预览...")
            elif self.kind == "video":
                self.preview_lbl.setAlignment(Qt.AlignCenter)
                self.preview_lbl.setPixmap(_paint_video_poster_pixmap(None, ""))
            else:
                self.preview_lbl.setAlignment(Qt.AlignCenter)
                self.preview_lbl.setMinimumHeight(88)
                self.preview_lbl.setText("正在自动接收图片预览...")
                self.preview_lbl.setStyleSheet(
                    "font-size: 11px; color: rgba(255,255,255,0.75); background: rgba(255,255,255,0.08); border-radius: 8px; padding: 12px;"
                    if is_me else
                    "font-size: 11px; color: #71717A; background: #F4F4F5; border-radius: 8px; padding: 12px;"
                )
            lay.addWidget(self.preview_lbl)

        # 2. File header (extension badge + filename + size/local receive status)
        top_row = QHBoxLayout()
        top_row.setSpacing(8)
        if self.kind == "other":
            ext_txt = (Path(self.filename).suffix.lstrip(".").upper() or "FILE")[:5]
            badge = QLabel(ext_txt)
            badge.setFixedSize(40, 32)
            badge.setAlignment(Qt.AlignCenter)
            badge.setStyleSheet(
                "background: rgba(255,255,255,0.20); color: #FFFFFF; border-radius: 7px; font-size: 10px; font-weight: 700;"
                if is_me else
                "background: #EEF2FF; color: #1D4ED8; border-radius: 7px; font-size: 10px; font-weight: 700;"
            )
            top_row.addWidget(badge)

        info_v = QVBoxLayout()
        info_v.setSpacing(1)
        fn_lbl = QLabel(self.filename)
        fn_lbl.setWordWrap(True)
        fn_lbl.setStyleSheet(
            "font-size: 12px; font-weight: 700; color: #FFFFFF;" if is_me else "font-size: 12px; font-weight: 700; color: #18181B;"
        )
        info_v.addWidget(fn_lbl)

        self.status_lbl = QLabel(self._fmt_status_text())
        self.status_lbl.setStyleSheet(
            "font-size: 10px; color: rgba(255,255,255,0.75);" if is_me else "font-size: 10px; color: #71717A;"
        )
        info_v.addWidget(self.status_lbl)
        top_row.addLayout(info_v, 1)
        lay.addLayout(top_row)

        # 3. Action buttons row
        act_row = QHBoxLayout()
        act_row.setSpacing(6)
        btn_pri_name = "AttachBtnMe" if is_me else "AttachBtnOther"
        btn_sec_name = "AttachSecBtnMe" if is_me else "AttachSecBtnOther"

        if self.kind in ("image", "video", "text"):
            p_lbl = "预览播放" if self.kind == "video" else "预览"
            b_prev = QPushButton(p_lbl)
            b_prev.setObjectName(btn_pri_name)
            b_prev.clicked.connect(self.open_preview)
            act_row.addWidget(b_prev)

            b_open = QPushButton("系统打开" if self.kind == "video" else "打开")
            b_open.setObjectName(btn_sec_name)
            b_open.clicked.connect(self.open_with_system)
            act_row.addWidget(b_open)
        else:
            b_open = QPushButton("打开")
            b_open.setObjectName(btn_pri_name)
            b_open.clicked.connect(self.open_with_system)
            act_row.addWidget(b_open)

            b_dir = QPushButton("所在目录")
            b_dir.setObjectName(btn_sec_name)
            b_dir.clicked.connect(self.open_folder)
            act_row.addWidget(b_dir)

        b_save = QPushButton("下载/另存")
        b_save.setObjectName(btn_sec_name)
        b_save.clicked.connect(lambda: self.on_save_as(self.att, self.local_path))
        act_row.addWidget(b_save)
        act_row.addStretch()

        for b in self.findChildren(QPushButton):
            b.setAutoDefault(False)
            b.setDefault(False)
            b.setFixedHeight(25)
            b.setCursor(Qt.PointingHandCursor)
        lay.addLayout(act_row)

        if self.local_path is not None:
            self.on_file_ready(self.local_path)

    def _fmt_status_text(self, pct: int | None = None, err: str = "") -> str:
        sz = _fmt_bytes(self.file_size)
        if err:
            return f"{sz} · 接收失败，点「下载/另存」重试"
        if self.local_path is not None and self.local_path.exists():
            drv = self.local_path.drive or str(self.local_path.parent)
            return f"{sz} · 已自动接收至 {drv}"
        if pct is not None:
            return f"{sz} · 自动接收中 {pct}%..."
        return f"{sz} · 正在自动接收至本地..."

    def on_progress(self, pct: int):
        self.status_lbl.setText(self._fmt_status_text(pct=pct))

    def on_failed(self, err: str):
        self.status_lbl.setText(self._fmt_status_text(err=err))

    def on_file_ready(self, local_path: Path):
        self.local_path = Path(local_path)
        self.status_lbl.setText(self._fmt_status_text())
        if self.preview_lbl is None or not self.local_path.exists():
            return
        if self.kind == "image":
            pix = _paint_rounded_image_pixmap(self.local_path, max_w=248, max_h=168)
            if pix is not None:
                self.preview_lbl.setStyleSheet("background: transparent; border: none; padding: 0px;")
                self.preview_lbl.setMinimumHeight(0)
                self.preview_lbl.setPixmap(pix)
            else:
                self.preview_lbl.setText("图片已就绪，点击「打开」查看")
        elif self.kind == "text":
            txt, _trunc = _read_text_preview(self.local_path, max_bytes=4096)
            lines = [ln.rstrip() for ln in txt.splitlines()][:4]
            snippet = "\n".join(lines).strip()
            if len(snippet) > 180:
                snippet = snippet[:180] + "…"
            self.preview_lbl.setText(snippet or "(空文本文件)")
        elif self.kind == "video":
            jpg, dur = self.attach_mgr.get_cached_video_thumb(self.file_id)
            self.preview_lbl.setPixmap(_paint_video_poster_pixmap(jpg, dur))
            if jpg is None:
                self.attach_mgr.ensure_video_thumb(self.file_id, self.local_path)

    def on_video_thumb_ready(self, thumb_path: Path, dur_str: str):
        if self.kind == "video" and self.preview_lbl is not None:
            self.preview_lbl.setPixmap(_paint_video_poster_pixmap(thumb_path, dur_str))

    def _ensure_local_or_notify(self) -> Path | None:
        if self.local_path is not None and self.local_path.exists():
            return self.local_path
        p = self.attach_mgr.get_local_path(self.file_id, expected_size=self.file_size)
        if p is not None:
            self.on_file_ready(p)
            return p
        self.attach_mgr.ensure_received(self.att, self.get_teacher_http)
        QMessageBox.information(self, "正在接收文件", f"「{self.filename}」正在自动接收到本地硬盘，请稍候片刻再打开。")
        return None

    def open_preview(self):
        p = self._ensure_local_or_notify()
        if p is None:
            return
        if self.kind == "video":
            _open_video_preview(p, self.filename)
        elif self.kind in ("image", "text"):
            dlg = ChatPreviewDialog(p, self.filename, self.kind, parent=self.window())
            dlg.exec()
        else:
            open_path_in_os(p)

    def open_with_system(self):
        p = self._ensure_local_or_notify()
        if p is not None:
            open_path_in_os(p)

    def open_folder(self):
        p = self._ensure_local_or_notify()
        if p is not None:
            reveal_in_file_manager(p)


class StudentGroupHubDialog(QDialog):
    """Apple minimalist unified Student Group Hub:
    - Tab 0: Group Chat + 1-on-1 Private DM Chat (with unlimited streaming file attachments & drag-and-drop)
    - Tab 1: Class Grouping Overview & Free Teaming (view all groups, invite classmates, accept/decline invites, leave team)
    """

    state_loaded = Signal(dict)
    action_finished = Signal(dict)
    chat_sent = Signal(dict)
    class_apply_done = Signal(dict)
    xfer_progress = Signal(int, str)  # pct (0..100, -1 to hide), status text
    xfer_done = Signal(bool, str, str)  # ok, message, saved_path (empty for upload)

    def __init__(
        self,
        get_teacher_http,
        student_name: str,
        student_ip: str,
        student_mac: str,
        on_group_synced=None,
        initial_tab: int = 0,
        get_student_note=None,
        on_edit_note=None,
        attach_mgr: ChatAttachmentManager | None = None,
        initial_conv: str = "group",
        parent=None,
    ):
        super().__init__(parent)
        self.get_teacher_http = get_teacher_http
        self.student_name = student_name
        self.student_ip = student_ip
        self.student_mac = student_mac
        self.on_group_synced = on_group_synced
        self.get_student_note = get_student_note
        self.on_edit_note = on_edit_note
        self.attach_mgr: ChatAttachmentManager = (
            attach_mgr if attach_mgr is not None else ChatAttachmentManager(select_default_chat_files_dir(), self)
        )
        self._state: dict = {}
        self._active_conv_key: str = str(initial_conv or "group")  # "class" | "group" | "dm:<peer_oid>"
        self._class_quota: dict = {"limit": 2, "window_sec": 60, "used_in_window": 0, "bonus": 0, "remaining": 2, "wait_seconds": 0, "pending_apply": False}
        self._conv_messages: dict[str, list[dict]] = {}
        self._conv_seen_ids: dict[str, set[str]] = {}
        self._conv_unread: dict[str, int] = {}
        self._rendered_msg_ids: set[str] = set()
        self._att_cards: dict[str, list[ChatAttachmentCard]] = {}
        self._peer_names: dict[str, str] = {}
        self._busy_action = False
        self._busy_upload = False
        self._busy_apply = False
        self._initial_sync_done = False
        self._last_groups_fp: str = ""
        self._last_conv_fp: str = ""
        self._search_text: str = ""

        self.setWindowTitle("班级聊天与小组互动")
        self.resize(820, 640)
        self.setAcceptDrops(True)
        self.setWindowFlags(
            Qt.Window
            | Qt.WindowTitleHint
            | Qt.WindowSystemMenuHint
            | Qt.WindowCloseButtonHint
            | Qt.WindowMinimizeButtonHint
        )
        self.setStyleSheet(
            "QDialog { background: #F5F5F7; color: #18181B; font-family: 'Microsoft YaHei UI'; }"
            "QWidget#GrpHost { background: transparent; }"
            "QWidget#ChatHost { background: #FFFFFF; }"
            "QWidget#ChatRow { background: transparent; }"
            "QWidget#ConvHost { background: #FFFFFF; }"
            "QFrame#HeaderCard, QFrame#SectionCard, QFrame#ConvPane, QFrame#ChatTopBar { background: #FFFFFF; border: 1px solid #E4E4E7; border-radius: 12px; }"
            "QFrame#InviteCard { background: #F0F7FF; border: 1.5px solid #007AFF; border-radius: 12px; }"
            "QFrame#PeerRow { background: #FAFAFA; border: 1px solid #E4E4E7; border-radius: 10px; }"
            "QFrame#PeerRow:hover { background: #F4F4F5; border-color: #D4D4D8; }"
            "QFrame#GroupItemCard { background: #FAFAFA; border: 1px solid #E4E4E7; border-radius: 10px; }"
            "QFrame#GroupItemCardMine { background: #F4F4F5; border: 1.5px solid #18181B; border-radius: 10px; }"
            "QFrame#AttachCardMe { background: rgba(255,255,255,0.12); border: 1px solid rgba(255,255,255,0.22); border-radius: 9px; }"
            "QFrame#AttachCardOther { background: #FFFFFF; border: 1px solid #D4D4D8; border-radius: 9px; }"
            "QFrame#BubbleMe { background: #18181B; border: none; border-radius: 12px; }"
            "QFrame#BubbleOther { background: #F4F4F5; border: 1px solid #E4E4E7; border-radius: 12px; }"
            "QLabel { color: #18181B; background: transparent; border: none; }"
            "QTabWidget::pane { border: none; background: transparent; }"
            "QTabBar::tab { background: #E9E9EE; color: #52525B; border: none; border-radius: 9px; "
            "  padding: 8px 18px; margin-right: 6px; font-size: 12px; font-weight: 600; }"
            "QTabBar::tab:selected { background: #18181B; color: #FFFFFF; }"
            "QLineEdit { background: #FFFFFF; color: #18181B; border: 1px solid #D4D4D8; border-radius: 9px; padding: 7px 12px; font-size: 13px; }"
            "QLineEdit:focus { border: 1.5px solid #18181B; }"
            "QProgressBar { background: #E4E4E7; border: none; border-radius: 4px; height: 6px; text-align: center; }"
            "QProgressBar::chunk { background: #007AFF; border-radius: 4px; }"
            "QScrollBar:vertical { background: transparent; width: 7px; margin: 2px 0px; }"
            "QScrollBar::handle:vertical { background: #D4D4D8; border-radius: 3px; min-height: 28px; }"
            "QScrollBar::handle:vertical:hover { background: #A1A1AA; }"
            "QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }"
            "QPushButton { background: #F4F4F5; color: #18181B; border: 1px solid #D4D4D8; border-radius: 8px; padding: 5px 14px; font-size: 12px; font-weight: 600; }"
            "QPushButton:hover { background: #E4E4E7; }"
            "QPushButton:disabled { color: #71717A; background: #F4F4F5; border-color: #E4E4E7; }"
            "QPushButton#PrimaryBtn { background: #18181B; color: #FFFFFF; border: none; }"
            "QPushButton#PrimaryBtn:hover { background: #27272A; }"
            "QPushButton#PrimaryBtn:disabled { background: #A1A1AA; color: #FFFFFF; }"
            "QPushButton#BlueBtn { background: #007AFF; color: #FFFFFF; border: none; }"
            "QPushButton#BlueBtn:hover { background: #0066D6; }"
            "QPushButton#BlueBtn:disabled { background: #93C5FD; color: #FFFFFF; }"
            "QPushButton#DangerBtn { background: #FFFFFF; color: #DC2626; border: 1px solid #FECACA; }"
            "QPushButton#DangerBtn:hover { background: #FEF2F2; }"
            "QPushButton#ConvBtn { background: transparent; color: #18181B; border: 1px solid transparent; border-radius: 9px; "
            "  padding: 7px 10px; text-align: left; font-size: 12px; font-weight: 600; }"
            "QPushButton#ConvBtn:hover { background: #F4F4F5; }"
            "QPushButton#ConvBtnActive { background: #18181B; color: #FFFFFF; border: none; border-radius: 9px; "
            "  padding: 7px 10px; text-align: left; font-size: 12px; font-weight: 700; }"
            "QPushButton#AttachBtnMe { background: #FFFFFF; color: #18181B; border: none; border-radius: 6px; padding: 3px 10px; font-size: 11px; font-weight: 700; }"
            "QPushButton#AttachBtnMe:hover { background: #E4E4E7; }"
            "QPushButton#AttachBtnOther { background: #007AFF; color: #FFFFFF; border: none; border-radius: 6px; padding: 3px 10px; font-size: 11px; font-weight: 700; }"
            "QPushButton#AttachBtnOther:hover { background: #0066D6; }"
            "QPushButton#AttachSecBtnMe { background: rgba(255,255,255,0.16); color: #FFFFFF; border: 1px solid rgba(255,255,255,0.22); border-radius: 6px; padding: 3px 9px; font-size: 11px; font-weight: 600; }"
            "QPushButton#AttachSecBtnMe:hover { background: rgba(255,255,255,0.26); }"
            "QPushButton#AttachSecBtnOther { background: #F4F4F5; color: #18181B; border: 1px solid #D4D4D8; border-radius: 6px; padding: 3px 9px; font-size: 11px; font-weight: 600; }"
            "QPushButton#AttachSecBtnOther:hover { background: #E4E4E7; }"
            "QLabel#TextSnippetMe { background: rgba(255,255,255,0.10); color: rgba(255,255,255,0.92); border-radius: 7px; padding: 7px 9px; font-family: 'Consolas', 'Microsoft YaHei UI'; font-size: 11px; }"
            "QLabel#TextSnippetOther { background: #F8FAFC; color: #334155; border: 1px solid #E2E8F0; border-radius: 7px; padding: 7px 9px; font-family: 'Consolas', 'Microsoft YaHei UI'; font-size: 11px; }"
            "QPushButton#RecvDirPill { background: #F4F4F5; color: #52525B; border: 1px solid #E4E4E7; border-radius: 7px; padding: 3px 9px; font-size: 11px; font-weight: 600; }"
            "QPushButton#RecvDirPill:hover { background: #E4E4E7; color: #18181B; }"
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        # Minimalist header strip
        hdr = QFrame()
        hdr.setObjectName("HeaderCard")
        hlay = QHBoxLayout(hdr)
        hlay.setContentsMargins(14, 10, 14, 10)
        hlay.setSpacing(10)

        self.lbl_my_group = QLabel("正在同步分组状态...")
        self.lbl_my_group.setStyleSheet("font-size: 15px; font-weight: 700; color: #18181B;")
        hlay.addWidget(self.lbl_my_group)

        self.lbl_rule = QLabel("")
        self.lbl_rule.setStyleSheet("font-size: 12px; color: #71717A;")
        hlay.addWidget(self.lbl_rule, 1)

        if callable(self.on_edit_note):
            cur_n = str(self.get_student_note() or "").strip() if callable(self.get_student_note) else ""
            self.btn_edit_note = QPushButton(f"备注: {cur_n}" if cur_n else "设置我的备注")
            self.btn_edit_note.setAutoDefault(False)
            self.btn_edit_note.setDefault(False)
            self.btn_edit_note.setCursor(Qt.PointingHandCursor)
            self.btn_edit_note.setToolTip("设置自己的设备备注，让老师和同学知道你是谁")
            self.btn_edit_note.clicked.connect(self._on_edit_note_clicked)
            hlay.addWidget(self.btn_edit_note)
        else:
            self.btn_edit_note = None

        self.btn_refresh = QPushButton("刷新")
        self.btn_refresh.setAutoDefault(False)
        self.btn_refresh.setDefault(False)
        self.btn_refresh.setCursor(Qt.PointingHandCursor)
        self.btn_refresh.clicked.connect(self.refresh_async)
        hlay.addWidget(self.btn_refresh)
        root.addWidget(hdr)

        self.tabs = QTabWidget()
        # ---- Tab 0: Split-Pane Group Chat & 1-on-1 Private DM + Unlimited File Attachments ----
        tab_chat = QWidget()
        tcl = QHBoxLayout(tab_chat)
        tcl.setContentsMargins(0, 8, 0, 0)
        tcl.setSpacing(10)

        # Left sidebar: Group Chat + Teammate / Classmate 1-on-1 DM switcher
        conv_pane = QFrame()
        conv_pane.setObjectName("ConvPane")
        conv_pane.setFixedWidth(200)
        cp_lay = QVBoxLayout(conv_pane)
        cp_lay.setContentsMargins(8, 10, 8, 8)
        cp_lay.setSpacing(6)

        lbl_ch = QLabel("会话列表（群聊 / 单聊）")
        lbl_ch.setStyleSheet("font-size: 11px; font-weight: 700; color: #71717A; padding: 0px 4px;")
        cp_lay.addWidget(lbl_ch)

        self.conv_scroll = QScrollArea()
        self.conv_scroll.setWidgetResizable(True)
        self.conv_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.conv_scroll.setStyleSheet("QScrollArea { background: #FFFFFF; border: none; }")
        self.conv_host = QWidget()
        self.conv_host.setObjectName("ConvHost")
        self.conv_lay = QVBoxLayout(self.conv_host)
        self.conv_lay.setSizeConstraint(QLayout.SetMinimumSize)
        self.conv_lay.setContentsMargins(0, 0, 2, 4)
        self.conv_lay.setSpacing(4)
        self.conv_lay.addStretch()
        self.conv_scroll.setWidget(self.conv_host)
        cp_lay.addWidget(self.conv_scroll, 1)
        tcl.addWidget(conv_pane)

        # Right panel: Active conversation header + message list + progress + input/attachment bar
        right_col = QVBoxLayout()
        right_col.setContentsMargins(0, 0, 0, 0)
        right_col.setSpacing(8)

        chat_top = QFrame()
        chat_top.setObjectName("ChatTopBar")
        ctl_outer = QHBoxLayout(chat_top)
        ctl_outer.setContentsMargins(12, 8, 10, 8)
        ctl_outer.setSpacing(8)
        ctl = QVBoxLayout()
        ctl.setContentsMargins(0, 0, 0, 0)
        ctl.setSpacing(2)
        self.lbl_conv_title = QLabel("小组群聊")
        self.lbl_conv_title.setStyleSheet("font-size: 13px; font-weight: 700; color: #18181B;")
        ctl.addWidget(self.lbl_conv_title)
        self.lbl_teammates = QLabel("我的队友：暂未加入小组")
        self.lbl_teammates.setWordWrap(True)
        self.lbl_teammates.setStyleSheet("font-size: 11px; color: #71717A;")
        ctl.addWidget(self.lbl_teammates)
        ctl_outer.addLayout(ctl, 1)

        self.btn_apply_quota = QPushButton("申请继续发送")
        self.btn_apply_quota.setObjectName("BlueBtn")
        self.btn_apply_quota.setAutoDefault(False)
        self.btn_apply_quota.setDefault(False)
        self.btn_apply_quota.setFixedHeight(26)
        self.btn_apply_quota.setCursor(Qt.PointingHandCursor)
        self.btn_apply_quota.setVisible(False)
        self.btn_apply_quota.clicked.connect(self._request_class_chat_quota)
        ctl_outer.addWidget(self.btn_apply_quota)

        self.btn_recv_dir = QPushButton(self._fmt_recv_dir_text())
        self.btn_recv_dir.setObjectName("RecvDirPill")
        self.btn_recv_dir.setAutoDefault(False)
        self.btn_recv_dir.setDefault(False)
        self.btn_recv_dir.setCursor(Qt.PointingHandCursor)
        self.btn_recv_dir.setToolTip(f"同学发送的文件会自动保存到：{self.attach_mgr.root_dir}（优先非 C 盘），点击打开文件夹")
        self.btn_recv_dir.clicked.connect(lambda: open_path_in_os(self.attach_mgr.root_dir))
        ctl_outer.addWidget(self.btn_recv_dir)
        right_col.addWidget(chat_top)

        self.chat_scroll = QScrollArea()
        self.chat_scroll.setWidgetResizable(True)
        self.chat_scroll.setStyleSheet("QScrollArea { background: #FFFFFF; border: 1px solid #E4E4E7; border-radius: 12px; }")
        self.chat_host = QWidget()
        self.chat_host.setObjectName("ChatHost")
        self.chat_lay = QVBoxLayout(self.chat_host)
        self.chat_lay.setContentsMargins(12, 12, 12, 12)
        self.chat_lay.setSpacing(8)
        self.chat_lay.addStretch()
        self.chat_scroll.setWidget(self.chat_host)
        right_col.addWidget(self.chat_scroll, 1)

        # Inline transfer progress strip (hidden when idle)
        self.xfer_bar = QFrame()
        self.xfer_bar.setVisible(False)
        self.xfer_bar.setStyleSheet("QFrame { background: #FFFFFF; border: 1px solid #E4E4E7; border-radius: 8px; }")
        xbl = QVBoxLayout(self.xfer_bar)
        xbl.setContentsMargins(10, 6, 10, 6)
        xbl.setSpacing(4)
        self.lbl_xfer_status = QLabel("")
        self.lbl_xfer_status.setStyleSheet("font-size: 11px; color: #52525B;")
        xbl.addWidget(self.lbl_xfer_status)
        self.chat_prog = QProgressBar()
        self.chat_prog.setRange(0, 100)
        self.chat_prog.setTextVisible(False)
        self.chat_prog.setFixedHeight(6)
        xbl.addWidget(self.chat_prog)
        right_col.addWidget(self.xfer_bar)

        inp_row = QHBoxLayout()
        inp_row.setSpacing(8)

        self.btn_attach = QPushButton("发文件")
        self.btn_attach.setAutoDefault(False)
        self.btn_attach.setDefault(False)
        self.btn_attach.setFixedHeight(34)
        self.btn_attach.setCursor(Qt.PointingHandCursor)
        self.btn_attach.setToolTip("发送任意类型和大小的附件文件（支持多选，也可直接拖拽文件到窗口内）")
        self.btn_attach.clicked.connect(self._on_pick_attachment)
        inp_row.addWidget(self.btn_attach)

        self.ed_chat = QLineEdit()
        self.ed_chat.setPlaceholderText("发消息 (Enter 发送，可直接拖入任意文件)...")
        self.ed_chat.returnPressed.connect(self._send_chat)
        inp_row.addWidget(self.ed_chat, 1)

        self.btn_send_chat = QPushButton("发送")
        self.btn_send_chat.setObjectName("PrimaryBtn")
        self.btn_send_chat.setAutoDefault(False)
        self.btn_send_chat.setDefault(False)
        self.btn_send_chat.setFixedHeight(34)
        self.btn_send_chat.setCursor(Qt.PointingHandCursor)
        self.btn_send_chat.clicked.connect(self._send_chat)
        inp_row.addWidget(self.btn_send_chat)
        right_col.addLayout(inp_row)

        tcl.addLayout(right_col, 1)
        self.tabs.addTab(tab_chat, "聊天互动")

        # ---- Tab 1: Class Grouping & Free Teaming ----
        tab_grp = QWidget()
        tgl = QVBoxLayout(tab_grp)
        tgl.setContentsMargins(0, 8, 0, 0)
        tgl.setSpacing(8)

        self.lbl_action_msg = QLabel("")
        self.lbl_action_msg.setVisible(False)
        self.lbl_action_msg.setWordWrap(True)
        self.lbl_action_msg.setStyleSheet(
            "background: #FFFFFF; color: #18181B; border: 1px solid #D4D4D8; border-radius: 9px; padding: 7px 12px; font-size: 12px; font-weight: 600;"
        )
        tgl.addWidget(self.lbl_action_msg)

        # Quick search bar to instantly find a classmate by remark or computer name
        self.ed_search = QLineEdit()
        self.ed_search.setPlaceholderText("搜索同学备注或设备名，快速发起组队...")
        self.ed_search.setClearButtonEnabled(True)
        self.ed_search.textChanged.connect(self._on_search_changed)
        tgl.addWidget(self.ed_search)

        self.grp_scroll = QScrollArea()
        self.grp_scroll.setWidgetResizable(True)
        self.grp_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.grp_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self.grp_host = QWidget()
        self.grp_host.setObjectName("GrpHost")
        self.grp_lay = QVBoxLayout(self.grp_host)
        self.grp_lay.setSizeConstraint(QLayout.SetMinimumSize)
        self.grp_lay.setContentsMargins(0, 0, 6, 8)
        self.grp_lay.setSpacing(10)
        self.grp_lay.addStretch()
        self.grp_scroll.setWidget(self.grp_host)
        tgl.addWidget(self.grp_scroll, 1)

        self.tabs.addTab(tab_grp, "全班分组与自由组队")
        self.tabs.setCurrentIndex(max(0, min(1, int(initial_tab))))
        root.addWidget(self.tabs, 1)

        self.state_loaded.connect(self._apply_state)
        self.action_finished.connect(self._on_action_finished)
        self.chat_sent.connect(self._on_chat_sent)
        self.class_apply_done.connect(self._on_class_apply_done)
        self.xfer_progress.connect(self._on_xfer_progress)
        self.xfer_done.connect(self._on_xfer_done)
        self.attach_mgr.file_ready.connect(self._on_attach_file_ready)
        self.attach_mgr.file_progress.connect(self._on_attach_file_progress)
        self.attach_mgr.file_failed.connect(self._on_attach_file_failed)
        self.attach_mgr.video_thumb_ready.connect(self._on_attach_video_thumb_ready)

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(2500)
        self._poll_timer.timeout.connect(self.refresh_async)
        self._poll_timer.start()
        self.refresh_async()

    def keyPressEvent(self, event):
        # Prevent QDialog from ever forwarding bare Enter/Return to btn_edit_note or any default QPushButton!
        if event.key() in (Qt.Key_Return, Qt.Key_Enter):
            event.accept()
            return
        super().keyPressEvent(event)

    def dragEnterEvent(self, event):
        if event.mimeData() and event.mimeData().hasUrls():
            for u in event.mimeData().urls():
                if u.isLocalFile() and os.path.isfile(u.toLocalFile()):
                    event.acceptProposedAction()
                    return
        event.ignore()

    def dropEvent(self, event):
        if not (event.mimeData() and event.mimeData().hasUrls()):
            return
        files = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile() and os.path.isfile(u.toLocalFile())]
        if files:
            event.acceptProposedAction()
            self.tabs.setCurrentIndex(0)
            self._upload_and_send_files(files)

    @staticmethod
    def _entry_mid(entry: dict) -> str:
        mid = str(entry.get("msg_id") or entry.get("id") or "").strip()
        if mid:
            return mid
        sender = str(entry.get("sender_oid") or entry.get("sender") or "")
        ts_v = float(entry.get("ts") or 0.0)
        txt = str(entry.get("text") or "")[:40]
        att = entry.get("attachment") if isinstance(entry.get("attachment"), dict) else {}
        att_id = str(att.get("file_id") or "")
        return f"fb:{sender}:{ts_v:.3f}:{txt}:{att_id}"

    def _on_search_changed(self, text: str):
        self._search_text = str(text or "").strip().lower()
        if self._state:
            self._last_groups_fp = ""
            self._rebuild_groups_view(self._state)

    def closeEvent(self, event):
        self._poll_timer.stop()
        for sig, slot in (
            (self.attach_mgr.file_ready, self._on_attach_file_ready),
            (self.attach_mgr.file_progress, self._on_attach_file_progress),
            (self.attach_mgr.file_failed, self._on_attach_file_failed),
            (self.attach_mgr.video_thumb_ready, self._on_attach_video_thumb_ready),
        ):
            try:
                sig.disconnect(slot)
            except Exception:
                pass
        super().closeEvent(event)

    def _fmt_recv_dir_text(self) -> str:
        p = self.attach_mgr.root_dir
        s = str(p)
        if len(s) <= 24:
            return f"接收目录: {s}"
        drv = p.drive or ""
        return f"接收目录: {drv}\\…\\{p.name}" if drv else f"接收目录: …/{p.name}"

    def sync_recv_dir_label(self):
        if hasattr(self, "btn_recv_dir"):
            self.btn_recv_dir.setText(self._fmt_recv_dir_text())
            self.btn_recv_dir.setToolTip(f"同学发送的文件会自动保存到：{self.attach_mgr.root_dir}（优先非 C 盘），点击打开文件夹")

    def _on_attach_file_ready(self, fid: str, local_path: str):
        p = Path(local_path)
        for card in list(self._att_cards.get(fid) or []):
            try:
                card.on_file_ready(p)
            except Exception:
                pass

    def _on_attach_file_progress(self, fid: str, pct: int):
        for card in list(self._att_cards.get(fid) or []):
            try:
                card.on_progress(pct)
            except Exception:
                pass

    def _on_attach_file_failed(self, fid: str, err: str):
        for card in list(self._att_cards.get(fid) or []):
            try:
                card.on_failed(err)
            except Exception:
                pass

    def _on_attach_video_thumb_ready(self, fid: str, thumb_path: str, dur_str: str):
        p = Path(thumb_path)
        for card in list(self._att_cards.get(fid) or []):
            try:
                card.on_video_thumb_ready(p, dur_str)
            except Exception:
                pass

    def _on_edit_note_clicked(self):
        if callable(self.on_edit_note):
            self.on_edit_note()
            self.sync_note_button()
            QTimer.singleShot(250, self.refresh_async)

    def sync_note_button(self):
        if self.btn_edit_note is not None and callable(self.get_student_note):
            cur_n = str(self.get_student_note() or "").strip()
            self.btn_edit_note.setText(f"备注: {cur_n}" if cur_n else "设置我的备注")

    def _current_note(self) -> str:
        return str(self.get_student_note() or "").strip() if callable(self.get_student_note) else ""

    def _active_chat_params(self) -> tuple[str, str]:
        if self._active_conv_key == "class":
            return "class", ""
        if self._active_conv_key.startswith("dm:"):
            return "dm", self._active_conv_key[3:]
        return "group", ""

    def _can_send_in_active_conv(self) -> tuple[bool, str]:
        ctype, toid = self._active_chat_params()
        if ctype == "class":
            return True, ""
        if not bool(self._state.get("active")):
            return False, "老师当前尚未开启课堂分组，请切换到左侧「全班聊天室」自由聊天。"
        if ctype == "group":
            if int(self._state.get("my_group_index", -1)) < 0:
                return False, "请先加入小组后再使用小组群聊，或在左侧切换到「全班聊天室」或同学单聊。"
            return True, ""
        if not toid:
            return False, "请先在左侧选择一位同学。"
        return True, ""

    def select_conversation(self, conv_key: str):
        conv_key = str(conv_key or "class")
        if conv_key != self._active_conv_key:
            self._active_conv_key = conv_key
            self._conv_unread[conv_key] = 0
            self._render_active_conversation(full_rebuild=True)
        else:
            self._conv_unread[conv_key] = 0
        self._update_active_conv_header()
        self._last_conv_fp = ""
        self._rebuild_conv_sidebar()

    def _update_active_conv_header(self):
        active = bool(self._state.get("active"))
        my_gi = int(self._state.get("my_group_index", -1))
        my_gn = str(self._state.get("my_group_name") or "")
        my_mems = list(self._state.get("my_members") or [])
        ctype, toid = self._active_chat_params()

        if ctype == "class":
            q = self._class_quota or {}
            lim = int(q.get("limit", 2))
            rem = int(q.get("remaining", lim))
            bonus = int(q.get("bonus", 0))
            wait_s = int(q.get("wait_seconds", 0))
            pending = bool(q.get("pending_apply", False))
            self.lbl_conv_title.setText("全班聊天室（班级公共聊）")
            if rem > 0:
                extra_s = f"（含老师放行 +{bonus} 次）" if bonus > 0 else ""
                self.lbl_teammates.setText(f"1 分钟内限发 {lim} 条消息/文件 · 当前剩余 {rem} 次{extra_s}")
                self.btn_apply_quota.setVisible(False)
            else:
                if pending:
                    self.lbl_teammates.setText(f"已达每分钟 {lim} 条上限 · 已向老师提交申请，等待审批（或等待 {wait_s} 秒）")
                    self.btn_apply_quota.setText("等待老师审批...")
                    self.btn_apply_quota.setEnabled(False)
                    self.btn_apply_quota.setVisible(True)
                else:
                    self.lbl_teammates.setText(f"已达每分钟 {lim} 条上限（约 {wait_s} 秒后恢复），超额可向老师申请继续发送")
                    self.btn_apply_quota.setText("向老师申请继续发送")
                    self.btn_apply_quota.setEnabled(not self._busy_apply)
                    self.btn_apply_quota.setVisible(True)
            self.ed_chat.setPlaceholderText("在全班聊天室发言 (Enter 发送，支持拖入任意文件)...")
        elif ctype == "group":
            self.btn_apply_quota.setVisible(False)
            if active and my_gi >= 0 and my_gn:
                self.lbl_conv_title.setText(f"{my_gn} · 小组群聊（{len(my_mems)}人）")
                self.lbl_teammates.setText("成员：" + (" · ".join(my_mems) if my_mems else "暂无"))
                self.ed_chat.setPlaceholderText(f"在【{my_gn}】群聊中发言 (Enter 发送，支持拖入任意文件)...")
            else:
                self.lbl_conv_title.setText("小组群聊（尚未入组）")
                self.lbl_teammates.setText("加入小组后可群聊，或在左侧切换到「全班聊天室」或同学单聊。")
                self.ed_chat.setPlaceholderText("请先加入小组或在左侧切换到全班聊天室...")
        else:
            self.btn_apply_quota.setVisible(False)
            pname = self._peer_names.get(toid) or toid
            is_tm = any(str(m.get("oid") or "") == toid for m in (self._state.get("my_teammates") or []))
            role_tag = "同组队友 · 1对1 单聊" if is_tm else "同学 · 1对1 单聊"
            self.lbl_conv_title.setText(f"单聊 · {pname}")
            self.lbl_teammates.setText(f"{role_tag} · 仅你与 {pname} 可见，支持发送任意类型附件")
            self.ed_chat.setPlaceholderText(f"给 {pname} 发私信 (Enter 发送，支持拖入任意文件)...")

        can_send, _ = self._can_send_in_active_conv()
        self.ed_chat.setEnabled(can_send)
        self.btn_send_chat.setEnabled(can_send)
        self.btn_attach.setEnabled(can_send and not self._busy_upload)

    def _rebuild_conv_sidebar(self):
        active = bool(self._state.get("active"))
        my_gi = int(self._state.get("my_group_index", -1))
        my_gn = str(self._state.get("my_group_name") or "")
        my_mems = list(self._state.get("my_members") or [])
        teammates = list(self._state.get("my_teammates") or [])
        all_online = list(self._state.get("all_online") or [])
        tm_oids = {str(m.get("oid") or "") for m in teammates}
        others = [u for u in all_online if str(u.get("oid") or "") not in tm_oids]

        # Also include any DM peer that already has messages even if currently offline
        known_oids = tm_oids | {str(u.get("oid") or "") for u in others}
        extra_dm_peers: list[dict] = []
        for ck in self._conv_messages.keys():
            if ck.startswith("dm:"):
                poid = ck[3:]
                if poid and poid not in known_oids:
                    extra_dm_peers.append({"oid": poid, "name": self._peer_names.get(poid) or poid, "online": False})

        fp_obj = {
            "act": active,
            "my_gi": my_gi,
            "my_gn": my_gn,
            "mems": len(my_mems),
            "sel": self._active_conv_key,
            "tm": teammates,
            "oth": others,
            "ext": extra_dm_peers,
            "unread": {k: v for k, v in self._conv_unread.items() if v > 0},
        }
        fp = json.dumps(fp_obj, ensure_ascii=False, sort_keys=True)
        if fp == self._last_conv_fp:
            return
        self._last_conv_fp = fp

        while self.conv_lay.count() > 1:
            item = self.conv_lay.takeAt(0)
            w_old = item.widget()
            if w_old is not None:
                w_old.hide()
                w_old.setParent(None)
                w_old.deleteLater()

        pos = 0

        def _add_conv_btn(ckey: str, label: str, enabled: bool = True):
            nonlocal pos
            u_cnt = int(self._conv_unread.get(ckey, 0))
            disp = f"{label} ({u_cnt})" if u_cnt > 0 else label
            b = QPushButton(disp)
            b.setObjectName("ConvBtnActive" if self._active_conv_key == ckey else "ConvBtn")
            b.setAutoDefault(False)
            b.setDefault(False)
            b.setEnabled(enabled)
            b.setFixedHeight(34)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, k=ckey: self.select_conversation(k))
            self.conv_lay.insertWidget(pos, b)
            pos += 1

        def _add_sec_lbl(txt: str):
            nonlocal pos
            l = QLabel(txt)
            l.setStyleSheet("font-size: 10px; font-weight: 700; color: #A1A1AA; padding: 6px 4px 2px 4px;")
            self.conv_lay.insertWidget(pos, l)
            pos += 1

        _add_conv_btn("class", "全班聊天室", enabled=True)

        if active or my_gi >= 0:
            grp_lbl = f"{my_gn} · 群聊" if (my_gi >= 0 and my_gn) else "小组群聊 (未入组)"
            _add_conv_btn("group", grp_lbl, enabled=True)

        if teammates:
            _add_sec_lbl(f"本组队友 · 单聊 ({len(teammates)})")
            for m in teammates:
                oid = str(m.get("oid") or "")
                nm = str(m.get("name") or oid)
                self._peer_names[oid] = nm
                dot = "● " if m.get("online", True) else "○ "
                _add_conv_btn(f"dm:{oid}", f"{dot}{nm}")

        other_list = others + extra_dm_peers
        if other_list:
            _add_sec_lbl(f"其他同学 · 单聊 ({len(other_list)})")
            for u in other_list:
                oid = str(u.get("oid") or "")
                nm = str(u.get("name") or oid)
                self._peer_names[oid] = nm
                dot = "● " if u.get("online", True) else "○ "
                _add_conv_btn(f"dm:{oid}", f"{dot}{nm}")

        self.conv_lay.activate()
        self.conv_host.adjustSize()

    def refresh_async(self):
        base = self.get_teacher_http()
        qs = urllib.parse.urlencode({
            "ip": self.student_ip,
            "mac": self.student_mac,
            "name": self.student_name,
            "student_note": self._current_note(),
        })
        url = f"{base}/api/group_state?{qs}"

        def _worker():
            try:
                req = urllib.request.Request(url, method="GET")
                with urllib.request.urlopen(req, timeout=4.0) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                if isinstance(data, dict):
                    self.state_loaded.emit(data)
            except Exception as e:
                self.state_loaded.emit({"_net_error": str(e)})

        threading.Thread(target=_worker, daemon=True).start()

    def _post_team_action(self, payload: dict, trigger_btn: QPushButton | None = None):
        if self._busy_action:
            return
        self._busy_action = True
        if trigger_btn is not None:
            try:
                trigger_btn.setEnabled(False)
                trigger_btn.setText("处理中...")
            except Exception:
                pass
        base = self.get_teacher_http()
        url = f"{base}/api/group_team_action"
        body = {
            "ip": self.student_ip,
            "mac": self.student_mac,
            "name": self.student_name,
            "student_note": self._current_note(),
            **payload,
        }

        def _worker():
            try:
                raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
                req = urllib.request.Request(url, data=raw, headers={"Content-Type": "application/json"}, method="POST")
                with urllib.request.urlopen(req, timeout=5.0) as resp:
                    res = json.loads(resp.read().decode("utf-8"))
                self.action_finished.emit(res if isinstance(res, dict) else {"ok": False, "error": "响应异常"})
            except Exception as e:
                self.action_finished.emit({"ok": False, "error": f"网络异常：{e}"})

        threading.Thread(target=_worker, daemon=True).start()

    def _on_action_finished(self, res: dict):
        self._busy_action = False
        self._last_groups_fp = ""  # Force fresh UI rebuild after any user action
        if res.get("ok"):
            msg = str(res.get("message") or "").strip()
            if msg:
                self.lbl_action_msg.setText(msg)
                self.lbl_action_msg.setStyleSheet(
                    "background: #F4F4F5; color: #18181B; border: 1px solid #E4E4E7; border-radius: 8px; padding: 6px 10px; font-size: 12px;"
                )
                self.lbl_action_msg.setVisible(True)
            if isinstance(res.get("state"), dict):
                self._apply_state(res["state"])
            else:
                self.refresh_async()
        else:
            err = str(res.get("error") or "操作失败")
            self.lbl_action_msg.setText(err)
            self.lbl_action_msg.setStyleSheet(
                "background: #FEF2F2; color: #DC2626; border: 1px solid #FECACA; border-radius: 8px; padding: 6px 10px; font-size: 12px;"
            )
            self.lbl_action_msg.setVisible(True)

    def _send_chat(self):
        txt = self.ed_chat.text().strip()
        if not txt:
            return
        ok, err_msg = self._can_send_in_active_conv()
        if not ok:
            QMessageBox.information(self, "无法发送", err_msg)
            if self._active_conv_key == "group":
                self.tabs.setCurrentIndex(1)
            return
        self.ed_chat.clear()
        ctype, toid = self._active_chat_params()
        conv_key = self._active_conv_key
        base = self.get_teacher_http()
        url = f"{base}/api/group_chat"
        msg_id = f"gc_{int(time.time() * 1000)}_{os.getpid()}_{random.randint(100, 999)}"
        payload = {
            "ip": self.student_ip,
            "mac": self.student_mac,
            "name": self.student_name,
            "student_note": self._current_note(),
            "chat_type": ctype,
            "target_oid": toid,
            "text": txt,
            "ts": time.time(),
            "msg_id": msg_id,
        }

        def _worker():
            try:
                raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                req = urllib.request.Request(url, data=raw, headers={"Content-Type": "application/json"}, method="POST")
                with urllib.request.urlopen(req, timeout=5.0) as resp:
                    res = json.loads(resp.read().decode("utf-8"))
                if isinstance(res, dict):
                    res.setdefault("_conv_key", conv_key)
                self.chat_sent.emit(res if isinstance(res, dict) else {"ok": False})
            except Exception as e:
                self.chat_sent.emit({"ok": False, "error": str(e)})

        threading.Thread(target=_worker, daemon=True).start()

    def _on_pick_attachment(self):
        ok, err_msg = self._can_send_in_active_conv()
        if not ok:
            QMessageBox.information(self, "无法发送附件", err_msg)
            return
        if self._busy_upload:
            return
        files, _ = QFileDialog.getOpenFileNames(self, "选择要发送的附件文件（不限类型和大小）")
        if files:
            self._upload_and_send_files(files)

    def _request_class_chat_quota(self):
        if self._busy_apply:
            return
        self._busy_apply = True
        self.btn_apply_quota.setEnabled(False)
        self.btn_apply_quota.setText("正在申请...")
        base = self.get_teacher_http()
        url = f"{base}/api/class_chat_apply"
        body = {
            "ip": self.student_ip,
            "mac": self.student_mac,
            "name": self.student_name,
            "student_note": self._current_note(),
        }

        def _worker():
            try:
                raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
                req = urllib.request.Request(url, data=raw, headers={"Content-Type": "application/json"}, method="POST")
                with urllib.request.urlopen(req, timeout=5.0) as resp:
                    res = json.loads(resp.read().decode("utf-8"))
                self.class_apply_done.emit(res if isinstance(res, dict) else {"ok": False})
            except Exception as e:
                self.class_apply_done.emit({"ok": False, "error": str(e)})

        threading.Thread(target=_worker, daemon=True).start()

    def _on_class_apply_done(self, res: dict):
        self._busy_apply = False
        if res.get("ok"):
            if isinstance(res.get("quota"), dict):
                self._class_quota = dict(res["quota"])
            else:
                self._class_quota["pending_apply"] = True
            self._update_active_conv_header()
            QMessageBox.information(self, "申请已发送", "已向老师提交继续发言/传文件申请，老师同意后将立即恢复发送额度。")
        else:
            self._update_active_conv_header()
            QMessageBox.warning(self, "申请失败", str(res.get("error") or "无法连接教师端"))

    def _prompt_apply_if_rate_limited(self, err_text: str):
        box = QMessageBox(self)
        box.setWindowTitle("发言频率受限")
        box.setText(err_text or "1 分钟内最多发送 2 条消息或文件，超过数量需要向老师申请。")
        btn_apply = box.addButton("向老师申请继续发送", QMessageBox.AcceptRole)
        box.addButton("稍等再发", QMessageBox.RejectRole)
        box.exec()
        if box.clickedButton() is btn_apply:
            self._request_class_chat_quota()

    def _upload_and_send_files(self, files: list[str]):
        ok, err_msg = self._can_send_in_active_conv()
        if not ok:
            QMessageBox.information(self, "无法发送附件", err_msg)
            return
        if self._active_conv_key == "class" and int(self._class_quota.get("remaining", 2)) <= 0:
            ws = int(self._class_quota.get("wait_seconds") or 1)
            self._prompt_apply_if_rate_limited(
                f"全班聊天室 1 分钟内最多发送 2 条消息或文件（约 {ws} 秒后恢复），是否立即向老师申请继续发送？"
            )
            return
        if self._busy_upload:
            QMessageBox.information(self, "正在发送", "上一个附件正在上传中，请稍候。")
            return
        valid_paths = [Path(p) for p in files if p and os.path.isfile(p)]
        if not valid_paths:
            return
        self._busy_upload = True
        self.btn_attach.setEnabled(False)
        ctype, toid = self._active_chat_params()
        conv_key = self._active_conv_key
        base = self.get_teacher_http()
        parsed_base = urllib.parse.urlparse(base)
        host = parsed_base.hostname or "127.0.0.1"
        port = parsed_base.port or 12345
        note_now = self._current_note()

        def _worker():
            total_files = len(valid_paths)
            try:
                for idx, fpath in enumerate(valid_paths, 1):
                    fname = fpath.name
                    fsize = int(fpath.stat().st_size)
                    self.xfer_progress.emit(0, f"正在上传 ({idx}/{total_files})：{fname} ({_fmt_bytes(fsize)})")
                    q_fn = urllib.parse.quote(fname, safe="")
                    conn = http.client.HTTPConnection(host, port, timeout=600)
                    try:
                        conn.putrequest("POST", f"/api/chat_upload?filename={q_fn}")
                        conn.putheader("Content-Type", "application/octet-stream")
                        conn.putheader("Content-Length", str(fsize))
                        conn.endheaders()
                        sent = 0
                        last_pct = -1
                        with open(fpath, "rb") as fp:
                            while True:
                                chunk = fp.read(1048576)  # 1 MB streaming chunks (no size limit)
                                if not chunk:
                                    break
                                conn.send(chunk)
                                sent += len(chunk)
                                pct = int(sent * 100 / fsize) if fsize > 0 else 100
                                if pct != last_pct:
                                    last_pct = pct
                                    self.xfer_progress.emit(
                                        pct,
                                        f"正在上传 ({idx}/{total_files})：{fname} · {_fmt_bytes(sent)} / {_fmt_bytes(fsize)} ({pct}%)",
                                    )
                        resp = conn.getresponse()
                        raw_resp = resp.read().decode("utf-8", errors="ignore")
                        up_res = json.loads(raw_resp) if raw_resp else {}
                        if resp.status != 200 or not up_res.get("ok"):
                            raise RuntimeError(str(up_res.get("error") or f"HTTP {resp.status}"))
                    finally:
                        try:
                            conn.close()
                        except Exception:
                            pass

                    # Register sender's own local file immediately for 0ms instant preview!
                    self.attach_mgr.register_local_file(
                        up_res["file_id"],
                        fpath,
                        filename=up_res["filename"],
                        size=int(up_res.get("size", fsize)),
                    )
                    # Broadcast attachment message into the active group or DM conversation
                    msg_id = f"gca_{int(time.time() * 1000)}_{os.getpid()}_{random.randint(100, 999)}"
                    chat_payload = {
                        "ip": self.student_ip,
                        "mac": self.student_mac,
                        "name": self.student_name,
                        "student_note": note_now,
                        "chat_type": ctype,
                        "target_oid": toid,
                        "text": "",
                        "attachment": {
                            "file_id": up_res["file_id"],
                            "filename": up_res["filename"],
                            "size": int(up_res.get("size", fsize)),
                            "url": up_res["url"],
                        },
                        "ts": time.time(),
                        "msg_id": msg_id,
                    }
                    raw_c = json.dumps(chat_payload, ensure_ascii=False).encode("utf-8")
                    req_c = urllib.request.Request(
                        f"{base}/api/group_chat",
                        data=raw_c,
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urllib.request.urlopen(req_c, timeout=10.0) as r_c:
                        c_res = json.loads(r_c.read().decode("utf-8"))
                    if isinstance(c_res, dict):
                        c_res.setdefault("_conv_key", conv_key)
                        self.chat_sent.emit(c_res)
                        if not c_res.get("ok"):
                            break
                self.xfer_progress.emit(-1, "")
                self.xfer_done.emit(True, f"已发送附件文件", "")
            except Exception as e:
                self.xfer_progress.emit(-1, "")
                self.xfer_done.emit(False, f"附件发送失败：{e}", "")

        threading.Thread(target=_worker, daemon=True).start()

    def _save_attachment_as(self, att: dict, local_path: Path | None = None):
        fname = str(att.get("filename") or "附件文件").strip() or "附件文件"
        safe_fn = "".join(c for c in Path(fname).name if c not in r'\/:*?"<>|').strip() or "attachment"
        default_dst = str(Path.home() / "Desktop" / safe_fn)
        dst_str, _ = QFileDialog.getSaveFileName(self, "下载 / 另存附件到", default_dst)
        if not dst_str:
            return
        dest = Path(dst_str)

        # Fast-path: already auto-received locally -> copy directly from local disk!
        fid = str(att.get("file_id") or "")
        fsize = int(att.get("size") or 0)
        src = local_path if (local_path and local_path.exists()) else self.attach_mgr.get_local_path(fid, expected_size=fsize)
        if src is not None and src.exists():
            def _copy_worker():
                try:
                    self.xfer_progress.emit(50, f"正在另存：{fname}")
                    shutil.copy2(src, dest)
                    self.xfer_progress.emit(-1, "")
                    self.xfer_done.emit(True, f"已保存到：{dest}", str(dest))
                except Exception as e:
                    self.xfer_progress.emit(-1, "")
                    self.xfer_done.emit(False, f"保存失败：{e}", "")
            threading.Thread(target=_copy_worker, daemon=True).start()
            return

        # Fallback: stream directly from Teacher HTTP server
        furl = str(att.get("url") or "").strip()
        if not furl:
            return
        base = self.get_teacher_http()
        full_url = furl if furl.startswith("http") else f"{base}{furl}"

        def _worker():
            try:
                self.xfer_progress.emit(0, f"正在下载：{fname}")
                req = urllib.request.Request(full_url, method="GET")
                with urllib.request.urlopen(req, timeout=600) as resp:
                    tot = int(resp.headers.get("Content-Length") or fsize or 0)
                    done = 0
                    last_pct = -1
                    with open(dest, "wb") as fp:
                        while True:
                            chunk = resp.read(1048576)
                            if not chunk:
                                break
                            fp.write(chunk)
                            done += len(chunk)
                            pct = int(done * 100 / tot) if tot > 0 else 100
                            if pct != last_pct:
                                last_pct = pct
                                self.xfer_progress.emit(
                                    pct,
                                    f"正在下载：{fname} · {_fmt_bytes(done)}" + (f" / {_fmt_bytes(tot)} ({pct}%)" if tot > 0 else ""),
                                )
                self.xfer_progress.emit(-1, "")
                self.xfer_done.emit(True, f"已保存到：{dest}", str(dest))
            except Exception as e:
                try:
                    dest.unlink(missing_ok=True)
                except Exception:
                    pass
                self.xfer_progress.emit(-1, "")
                self.xfer_done.emit(False, f"下载失败：{e}", "")

        threading.Thread(target=_worker, daemon=True).start()

    def _on_xfer_progress(self, pct: int, text: str):
        if pct < 0:
            self.xfer_bar.setVisible(False)
        else:
            self.xfer_bar.setVisible(True)
            self.chat_prog.setValue(max(0, min(100, int(pct))))
            self.lbl_xfer_status.setText(text)

    def _on_xfer_done(self, ok: bool, msg: str, saved_path: str):
        self._busy_upload = False
        can_send, _ = self._can_send_in_active_conv()
        self.btn_attach.setEnabled(can_send)
        if not ok:
            QMessageBox.warning(self, "文件传输失败", msg)
        elif saved_path:
            open_path_in_os(Path(saved_path))

    def _on_chat_sent(self, res: dict):
        if isinstance(res.get("quota"), dict):
            self._class_quota = dict(res["quota"])
            self._update_active_conv_header()
        if res.get("ok") and isinstance(res.get("message"), dict):
            ctype = str(res.get("chat_type") or "group")
            toid = str(res.get("target_oid") or "")
            if ctype == "class":
                conv_key = "class"
            else:
                conv_key = str(res.get("_conv_key") or (f"dm:{toid}" if ctype == "dm" and toid else "group"))
            self._ingest_message(conv_key, res["message"], mark_unread=False)
        elif res.get("rate_limited"):
            self._prompt_apply_if_rate_limited(str(res.get("error") or ""))
        elif not res.get("ok") and res.get("error"):
            QMessageBox.warning(self, "发送失败", str(res.get("error")))

    def on_incoming_chat_message(self, entry: dict):
        """Route a real-time GROUP_CHAT_MSG push (class, group OR 1-on-1 DM) to its exact conversation."""
        ctype = str(entry.get("chat_type") or "group").strip().lower()
        my_oid = str(self._state.get("my_oid") or "")
        sender_oid = str(entry.get("sender_oid") or entry.get("sender") or "")
        sender_name = str(entry.get("sender_name") or "")
        if ctype == "class":
            conv_key = "class"
        elif ctype == "dm":
            peer_oid = str(entry.get("peer_oid") or "")
            target_oid = str(entry.get("target_oid") or "")
            if not peer_oid or (my_oid and peer_oid == my_oid):
                peer_oid = target_oid if (target_oid and target_oid != my_oid) else sender_oid
            if not peer_oid:
                return
            if sender_name and peer_oid == sender_oid:
                self._peer_names[peer_oid] = sender_name
            conv_key = f"dm:{peer_oid}"
        else:
            conv_key = "group"
        self._ingest_message(conv_key, entry, mark_unread=(conv_key != self._active_conv_key))

    def _ingest_message(self, conv_key: str, entry: dict, mark_unread: bool = False) -> bool:
        mid = self._entry_mid(entry)
        seen = self._conv_seen_ids.setdefault(conv_key, set())
        if mid in seen:
            return False
        seen.add(mid)
        bucket = self._conv_messages.setdefault(conv_key, [])
        bucket.append(entry)
        bucket.sort(key=lambda m: float(m.get("ts") or 0.0))
        # Auto-receive any incoming attachment to local non-C drive in the background!
        att = entry.get("attachment")
        if isinstance(att, dict) and att.get("file_id"):
            self.attach_mgr.ensure_received(att, self.get_teacher_http)
        if conv_key == self._active_conv_key:
            self._insert_chat_bubble(entry)
        elif mark_unread:
            self._conv_unread[conv_key] = int(self._conv_unread.get(conv_key, 0)) + 1
            self._last_conv_fp = ""
            self._rebuild_conv_sidebar()
        return True

    def append_chat_message(self, entry: dict):
        """Backwards-compatible entry point: routes to group or DM conversation with strict deduplication."""
        self.on_incoming_chat_message(entry)

    def _render_active_conversation(self, full_rebuild: bool = True):
        if full_rebuild:
            self._clear_chat_ui()
        msgs = list(self._conv_messages.get(self._active_conv_key) or [])
        for m in msgs:
            self._insert_chat_bubble(m)

    def _insert_chat_bubble(self, entry: dict):
        mid = self._entry_mid(entry)
        if mid in self._rendered_msg_ids:
            return
        self._rendered_msg_ids.add(mid)

        my_oid = str(self._state.get("my_oid") or "")
        sender_oid = str(entry.get("sender_oid") or entry.get("sender") or "")
        sender_name = str(entry.get("sender_name") or sender_oid or "队友")
        is_me = bool(my_oid and sender_oid == my_oid) or (not my_oid and sender_name == self.student_name)
        ts_val = float(entry.get("ts") or time.time())
        t_str = datetime.fromtimestamp(ts_val).strftime("%H:%M")

        row_w = QWidget()
        row_w.setObjectName("ChatRow")
        rlay = QHBoxLayout(row_w)
        rlay.setContentsMargins(0, 0, 0, 0)

        bubble = QFrame()
        blay = QVBoxLayout(bubble)
        blay.setContentsMargins(11, 7, 11, 7)
        blay.setSpacing(5)

        is_teacher = (sender_oid == "TEACHER")
        meta_txt = f"{'我' if is_me else ('老师' if is_teacher else sender_name)} · {t_str}"
        meta_lbl = QLabel(meta_txt)
        meta_lbl.setStyleSheet(
            "font-size: 10px; color: rgba(255,255,255,0.68);"
            if is_me else
            ("font-size: 10px; font-weight: 700; color: #007AFF;" if is_teacher else "font-size: 10px; color: #71717A;")
        )
        blay.addWidget(meta_lbl)

        txt = str(entry.get("text") or "").strip()
        if txt:
            txt_lbl = QLabel(txt)
            txt_lbl.setWordWrap(True)
            txt_lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
            txt_lbl.setStyleSheet("font-size: 13px; color: #FFFFFF;" if is_me else "font-size: 13px; color: #18181B;")
            blay.addWidget(txt_lbl)

        att = entry.get("attachment")
        if isinstance(att, dict) and att.get("file_id"):
            fid = str(att.get("file_id") or "")
            att_card = ChatAttachmentCard(
                att=att,
                is_me=is_me,
                attach_mgr=self.attach_mgr,
                get_teacher_http=self.get_teacher_http,
                on_save_as=self._save_attachment_as,
            )
            self._att_cards.setdefault(fid, []).append(att_card)
            blay.addWidget(att_card)
            self.attach_mgr.ensure_received(att, self.get_teacher_http)

        if is_me:
            bubble.setObjectName("BubbleMe")
            rlay.addStretch()
            rlay.addWidget(bubble)
        else:
            bubble.setObjectName("BubbleOther")
            rlay.addWidget(bubble)
            rlay.addStretch()
        bubble.setMaximumWidth(390)

        idx = max(0, self.chat_lay.count() - 1)
        self.chat_lay.insertWidget(idx, row_w)
        QTimer.singleShot(25, lambda: self.chat_scroll.verticalScrollBar().setValue(self.chat_scroll.verticalScrollBar().maximum()))

    def _clear_chat_ui(self):
        self._rendered_msg_ids.clear()
        self._att_cards.clear()
        while self.chat_lay.count() > 1:
            item = self.chat_lay.takeAt(0)
            w_old = item.widget()
            if w_old is not None:
                w_old.hide()
                w_old.setParent(None)
                w_old.deleteLater()

    def _apply_state(self, data: dict):
        if data and data.get("_net_error"):
            if not self._state:
                self.lbl_my_group.setText("连接教师端中...")
                self.lbl_rule.setText(f"暂未连上教师端，请点「刷新」重试（{data['_net_error']}）")
            return
        if data and data.get("ok") is False and self._state:
            return
        prev_gi = int(self._state.get("my_group_index", -1)) if self._state else -1
        self._state = dict(data or {})
        if isinstance(data.get("class_chat_quota"), dict):
            self._class_quota = dict(data["class_chat_quota"])

        # Always sync Class-Wide Public Chat messages (works even when grouping is NOT active!)
        my_oid_now = str(data.get("my_oid") or "")
        for m in list(data.get("class_chat_messages") or []):
            soid = str(m.get("sender_oid") or m.get("sender") or "")
            self._ingest_message(
                "class",
                m,
                mark_unread=(self._initial_sync_done and bool(soid) and soid != my_oid_now and self._active_conv_key != "class"),
            )

        active = bool(data.get("active"))
        if not active:
            self.lbl_my_group.setText("全班聊天室（当前未分组）")
            self.lbl_rule.setText("随时可在「全班聊天室」自由聊天与收发文件")
            if self._active_conv_key == "group":
                self._active_conv_key = "class"
                self._render_active_conversation(full_rebuild=True)
            self._initial_sync_done = True
            self._update_active_conv_header()
            self._rebuild_conv_sidebar()
            self._rebuild_groups_view(data)
            return

        mode = str(data.get("mode") or "teacher_auto")
        t_mode = str(data.get("team_size_mode") or "fixed")
        t_min = int(data.get("team_min_size", 2))
        t_max = int(data.get("team_max_size", 0))
        my_gi = int(data.get("my_group_index", -1))
        my_gn = str(data.get("my_group_name") or "")
        my_mems = list(data.get("my_members") or [])

        # Update peer display name cache
        for item in list(data.get("my_teammates") or []) + list(data.get("all_online") or []):
            oid = str(item.get("oid") or "")
            nm = str(item.get("name") or "")
            if oid and nm:
                self._peer_names[oid] = nm

        if mode == "free_team":
            rule_txt = (
                f"自由组队 · 固定每组 {t_max} 人"
                if t_mode == "fixed"
                else (f"自由组队 · 每组 {t_min}~{t_max} 人" if t_max > 0 else f"自由组队 · 至少 {t_min} 人（不限上限）")
            )
        elif mode == "student_draw":
            rule_txt = "翻牌抽组"
        else:
            rule_txt = "课堂随机分组"
        self.lbl_rule.setText(rule_txt)

        if my_gi >= 0 and my_gn:
            cap_str = f"/{t_max}人" if (mode == "free_team" and t_max > 0) else "人"
            self.lbl_my_group.setText(f"{my_gn}（{len(my_mems)}{cap_str}）")
            if callable(self.on_group_synced):
                self.on_group_synced({
                    "session_id": str(data.get("session_id") or ""),
                    "group_index": my_gi,
                    "group_name": my_gn,
                    "group_color": "#18181B",
                    "members": my_mems,
                    "mode": mode,
                })
        else:
            self.lbl_my_group.setText("尚未入组")
            if callable(self.on_group_synced) and mode == "free_team":
                self.on_group_synced({
                    "session_id": str(data.get("session_id") or ""),
                    "group_index": -1,
                    "group_name": "",
                    "group_color": "#18181B",
                    "members": [],
                    "mode": "free_team",
                })

        # Sync group chat history incrementally (strictly deduplicated by id/msg_id!)
        my_oid_now = str(data.get("my_oid") or "")
        if my_gi < 0:
            self._conv_messages["group"] = []
            self._conv_seen_ids["group"] = set()
            if self._active_conv_key == "group":
                self._clear_chat_ui()
        else:
            if prev_gi != my_gi and prev_gi >= 0:
                self._conv_messages["group"] = []
                self._conv_seen_ids["group"] = set()
                if self._active_conv_key == "group":
                    self._clear_chat_ui()
            for m in list(data.get("chat_messages") or []):
                soid = str(m.get("sender_oid") or m.get("sender") or "")
                self._ingest_message(
                    "group",
                    m,
                    mark_unread=(self._initial_sync_done and bool(soid) and soid != my_oid_now and self._active_conv_key != "group"),
                )

        # Sync all 1-on-1 DM threads incrementally
        dm_threads = data.get("dm_threads") or {}
        if isinstance(dm_threads, dict):
            for p_oid, d_msgs in dm_threads.items():
                ckey = f"dm:{p_oid}"
                for m in list(d_msgs or []):
                    soid = str(m.get("sender_oid") or m.get("sender") or "")
                    self._ingest_message(
                        ckey,
                        m,
                        mark_unread=(self._initial_sync_done and bool(soid) and soid != my_oid_now and self._active_conv_key != ckey),
                    )
        self._initial_sync_done = True

        self._update_active_conv_header()
        self._rebuild_conv_sidebar()

        inc_cnt = len(data.get("incoming_invites") or [])
        self.tabs.setTabText(1, f"全班分组与自由组队 ({inc_cnt}条申请)" if inc_cnt > 0 else "全班分组与自由组队")
        self._rebuild_groups_view(data)

    def _rebuild_groups_view(self, data: dict):
        fp_obj = {
            "active": bool(data.get("active")),
            "mode": str(data.get("mode") or ""),
            "t_max": int(data.get("team_max_size", 0)),
            "my_oid": str(data.get("my_oid") or ""),
            "my_gi": int(data.get("my_group_index", -1)),
            "groups": data.get("groups") or [],
            "ungrouped": data.get("ungrouped") or [],
            "inc": data.get("incoming_invites") or [],
            "out": data.get("outgoing_invites") or [],
            "q": self._search_text,
        }
        fp = json.dumps(fp_obj, ensure_ascii=False, sort_keys=True)
        if fp == self._last_groups_fp:
            return
        self._last_groups_fp = fp

        while self.grp_lay.count() > 1:
            item = self.grp_lay.takeAt(0)
            w_old = item.widget()
            if w_old is not None:
                w_old.hide()
                w_old.setParent(None)
                w_old.deleteLater()

        if not data.get("active"):
            empty = QLabel("老师当前尚未开启课堂分组。")
            empty.setAlignment(Qt.AlignCenter)
            empty.setStyleSheet("color: #71717A; padding: 36px; font-size: 13px;")
            self.grp_lay.insertWidget(0, empty)
            return

        mode = str(data.get("mode") or "teacher_auto")
        t_max = int(data.get("team_max_size", 0))
        my_oid = str(data.get("my_oid") or "")
        my_gi = int(data.get("my_group_index", -1))
        groups = list(data.get("groups") or [])
        ungrouped = list(data.get("ungrouped") or [])
        inc_invs = list(data.get("incoming_invites") or [])
        out_invs = list(data.get("outgoing_invites") or [])
        out_by_to = {str(x.get("to_oid") or ""): str(x.get("invite_id") or "") for x in out_invs}
        inc_by_from = {str(x.get("from_oid") or ""): str(x.get("invite_id") or "") for x in inc_invs}

        my_group_size = 0
        for g in groups:
            if int(g.get("index", -1)) == my_gi:
                my_group_size = len(g.get("members") or [])
                break
        my_group_full = (my_gi >= 0 and t_max > 0 and my_group_size >= t_max)

        pos = 0
        # 1. Incoming Free-Team Invites (Highlighted Apple Blue banner)
        if mode == "free_team" and inc_invs:
            card = QFrame()
            card.setObjectName("InviteCard")
            cl = QVBoxLayout(card)
            cl.setSizeConstraint(QLayout.SetMinimumSize)
            cl.setContentsMargins(14, 12, 14, 12)
            cl.setSpacing(8)
            hdr = QLabel(f"收到的组队申请（{len(inc_invs)}）")
            hdr.setStyleSheet("font-size: 13px; font-weight: 700; color: #0066D6;")
            cl.addWidget(hdr)
            for inv in inc_invs:
                row_f = QFrame()
                row_f.setObjectName("PeerRow")
                row_f.setFixedHeight(44)
                row = QHBoxLayout(row_f)
                row.setContentsMargins(12, 4, 10, 4)
                row.setSpacing(8)
                fn = str(inv.get("from_name") or "同学")
                fgn = str(inv.get("from_group_name") or "")
                txt = f"{fn} 邀请你加入【{fgn}】" if fgn else f"{fn} 申请与你自由组队"
                lbl_t = QLabel(txt)
                lbl_t.setStyleSheet("font-size: 13px; font-weight: 600; color: #18181B;")
                row.addWidget(lbl_t, 1)
                iid = str(inv.get("invite_id") or "")
                b_ok = QPushButton("同意组队")
                b_ok.setObjectName("BlueBtn")
                b_ok.setFixedHeight(30)
                b_ok.setMinimumWidth(84)
                b_ok.setCursor(Qt.PointingHandCursor)
                b_ok.clicked.connect(lambda _=False, x=iid, b=b_ok: self._post_team_action({"action": "respond", "invite_id": x, "accept": True}, trigger_btn=b))
                row.addWidget(b_ok)
                b_no = QPushButton("婉拒")
                b_no.setFixedHeight(30)
                b_no.setMinimumWidth(62)
                b_no.setCursor(Qt.PointingHandCursor)
                b_no.clicked.connect(lambda _=False, x=iid, b=b_no: self._post_team_action({"action": "respond", "invite_id": x, "accept": False}, trigger_btn=b))
                row.addWidget(b_no)
                cl.addWidget(row_f)
            self.grp_lay.insertWidget(pos, card)
            pos += 1

        # 2. All Formed Groups in Class
        g_card = QFrame()
        g_card.setObjectName("SectionCard")
        gl = QVBoxLayout(g_card)
        gl.setSizeConstraint(QLayout.SetMinimumSize)
        gl.setContentsMargins(14, 12, 14, 12)
        gl.setSpacing(8)
        gl.addWidget(QLabel(f"<b>全班当前分组情况（{len(groups)} 组）</b>"))
        if not groups:
            lbl_e = QLabel("目前还没有成立的小组，点击下方同学右侧的「申请组队」即可发起组队。" if mode == "free_team" else "等待分配中...")
            lbl_e.setWordWrap(True)
            lbl_e.setStyleSheet("color: #71717A; font-size: 12px;")
            gl.addWidget(lbl_e)
        else:
            for g in groups:
                gi = int(g.get("index", 0))
                gn = str(g.get("name") or f"第 {gi + 1} 组")
                mems = list(g.get("members") or [])
                is_mine = (gi == my_gi)
                cap_s = f"/{t_max}人" if (mode == "free_team" and t_max > 0) else "人"
                item_box = QFrame()
                item_box.setObjectName("GroupItemCardMine" if is_mine else "GroupItemCard")
                item_box.setMinimumHeight(56)
                il = QHBoxLayout(item_box)
                il.setSizeConstraint(QLayout.SetMinimumSize)
                il.setContentsMargins(12, 9, 10, 9)
                il.setSpacing(8)

                left_v = QVBoxLayout()
                left_v.setSpacing(3)
                tag = " · 我的小组" if is_mine else ""
                l1 = QLabel(f"{gn}（{len(mems)}{cap_s}{tag}）")
                l1.setStyleSheet("font-size: 13px; font-weight: 700; color: #18181B;")
                left_v.addWidget(l1)
                mem_names = [f"{m['name']}{'' if m.get('online', True) else '(离线)'}" for m in mems]
                l2 = QLabel(" · ".join(mem_names) if mem_names else "暂无成员")
                l2.setWordWrap(True)
                l2.setStyleSheet("font-size: 12px; color: #52525B;")
                left_v.addWidget(l2)
                il.addLayout(left_v, 1)

                if mode == "free_team":
                    if is_mine:
                        b_chat = QPushButton("队友聊天")
                        b_chat.setObjectName("PrimaryBtn")
                        b_chat.setFixedHeight(30)
                        b_chat.setMinimumWidth(78)
                        b_chat.setCursor(Qt.PointingHandCursor)
                        b_chat.clicked.connect(lambda _=False: self.tabs.setCurrentIndex(0))
                        il.addWidget(b_chat)
                        b_lv = QPushButton("退出本组")
                        b_lv.setObjectName("DangerBtn")
                        b_lv.setFixedHeight(30)
                        b_lv.setMinimumWidth(74)
                        b_lv.setCursor(Qt.PointingHandCursor)
                        b_lv.clicked.connect(lambda _=False, b=b_lv: self._post_team_action({"action": "leave"}, trigger_btn=b))
                        il.addWidget(b_lv)
                    elif my_gi < 0 and (t_max <= 0 or len(mems) < t_max):
                        target_m = next((m for m in mems if m.get("online", True) and m.get("oid") != my_oid), None)
                        if target_m is not None:
                            toid = str(target_m["oid"])
                            already = toid in out_by_to
                            b_join = QPushButton("等待同意" if already else "申请加入")
                            if not already:
                                b_join.setObjectName("PrimaryBtn")
                            b_join.setEnabled(not already)
                            b_join.setFixedHeight(30)
                            b_join.setMinimumWidth(84)
                            b_join.setCursor(Qt.PointingHandCursor)
                            b_join.clicked.connect(lambda _=False, x=toid, b=b_join: self._post_team_action({"action": "invite", "target_oid": x}, trigger_btn=b))
                            il.addWidget(b_join)
                gl.addWidget(item_box)
        self.grp_lay.insertWidget(pos, g_card)
        pos += 1

        # 3. Ungrouped Classmates (Crisp bordered rows with high-contrast fixed-height buttons -> smooth scrolling!)
        u_card = QFrame()
        u_card.setObjectName("SectionCard")
        ul = QVBoxLayout(u_card)
        ul.setSizeConstraint(QLayout.SetMinimumSize)
        ul.setContentsMargins(14, 12, 14, 12)
        ul.setSpacing(7)
        q = self._search_text
        filtered_ung = [u for u in ungrouped if (not q or q in str(u.get("name") or "").lower())]
        # Put classmates who invited me first, then other classmates, then myself
        def _ung_sort_key(u: dict):
            uoid = str(u.get("oid") or "")
            if uoid in inc_by_from:
                return (0, str(u.get("name") or ""))
            if uoid == my_oid:
                return (2, str(u.get("name") or ""))
            return (1, str(u.get("name") or ""))

        filtered_ung.sort(key=_ung_sort_key)
        hdr_txt = f"<b>未分组在线同学（{len(ungrouped)} 人）</b>" if not q else f"<b>未分组在线同学（匹配 {len(filtered_ung)} / {len(ungrouped)} 人）</b>"
        ul.addWidget(QLabel(hdr_txt))
        if not filtered_ung:
            lu = QLabel("没有匹配的未分组同学。" if q else "全班在线同学均已完成分组。")
            lu.setStyleSheet("color: #71717A; font-size: 12px; padding: 6px 0px;")
            ul.addWidget(lu)
        else:
            for u in filtered_ung:
                uoid = str(u.get("oid") or "")
                uname = str(u.get("name") or uoid)
                row_f = QFrame()
                row_f.setObjectName("PeerRow")
                row_f.setFixedHeight(44)
                row = QHBoxLayout(row_f)
                row.setContentsMargins(12, 4, 10, 4)
                row.setSpacing(8)

                dot = QFrame()
                dot.setFixedSize(8, 8)
                dot.setStyleSheet("background: #34C759; border-radius: 4px; border: none;")
                row.addWidget(dot)

                suffix = "（我）" if uoid == my_oid else ""
                lbl_nm = QLabel(f"{uname}{suffix}")
                lbl_nm.setStyleSheet("font-size: 13px; font-weight: 600; color: #18181B;")
                row.addWidget(lbl_nm, 1)

                if mode == "free_team" and uoid != my_oid:
                    if uoid in inc_by_from and not my_group_full:
                        iid = inc_by_from[uoid]
                        b_inv = QPushButton("同意组队")
                        b_inv.setObjectName("BlueBtn")
                        b_inv.setFixedHeight(30)
                        b_inv.setMinimumWidth(86)
                        b_inv.setCursor(Qt.PointingHandCursor)
                        b_inv.clicked.connect(lambda _=False, x=iid, b=b_inv: self._post_team_action({"action": "respond", "invite_id": x, "accept": True}, trigger_btn=b))
                        row.addWidget(b_inv)
                        b_rej = QPushButton("婉拒")
                        b_rej.setFixedHeight(30)
                        b_rej.setMinimumWidth(56)
                        b_rej.setCursor(Qt.PointingHandCursor)
                        b_rej.clicked.connect(lambda _=False, x=iid, b=b_rej: self._post_team_action({"action": "respond", "invite_id": x, "accept": False}, trigger_btn=b))
                        row.addWidget(b_rej)
                    elif my_group_full:
                        b_inv = QPushButton("本组已满")
                        b_inv.setFixedHeight(30)
                        b_inv.setMinimumWidth(86)
                        b_inv.setEnabled(False)
                        row.addWidget(b_inv)
                    elif uoid in out_by_to:
                        b_wait = QPushButton("等待同意")
                        b_wait.setFixedHeight(30)
                        b_wait.setMinimumWidth(78)
                        b_wait.setEnabled(False)
                        row.addWidget(b_wait)
                        b_cancel = QPushButton("撤回")
                        b_cancel.setFixedHeight(30)
                        b_cancel.setMinimumWidth(54)
                        b_cancel.setCursor(Qt.PointingHandCursor)
                        b_cancel.clicked.connect(lambda _=False, x=uoid, b=b_cancel: self._post_team_action({"action": "cancel_invite", "target_oid": x}, trigger_btn=b))
                        row.addWidget(b_cancel)
                    else:
                        b_inv = QPushButton("申请组队")
                        b_inv.setObjectName("PrimaryBtn")
                        b_inv.setFixedHeight(30)
                        b_inv.setMinimumWidth(86)
                        b_inv.setCursor(Qt.PointingHandCursor)
                        b_inv.clicked.connect(lambda _=False, x=uoid, b=b_inv: self._post_team_action({"action": "invite", "target_oid": x}, trigger_btn=b))
                        row.addWidget(b_inv)
                ul.addWidget(row_f)
        self.grp_lay.insertWidget(pos, u_card)
        for _b in self.grp_host.findChildren(QPushButton):
            _b.setAutoDefault(False)
            _b.setDefault(False)
        self.grp_lay.activate()
        self.grp_host.adjustSize()


def _make_dock_vector_icon(kind: str, color_hex: str = "#1D1D1F", size: int = 16, badge_dot: bool = False) -> QIcon:
    """Render crisp 2x HiDPI Apple-style minimalist monochrome line icons via QPainter."""
    dpr = 2
    px = size * dpr
    pm = QPixmap(px, px)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.scale(dpr, dpr)

    pen = QPen(QColor(color_hex), 1.45, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)

    s = float(size)
    if kind == "hand":
        # Open raised hand minimal outline
        p.drawLine(QPointF(s * 0.30, s * 0.56), QPointF(s * 0.30, s * 0.30))
        p.drawLine(QPointF(s * 0.44, s * 0.52), QPointF(s * 0.44, s * 0.18))
        p.drawLine(QPointF(s * 0.58, s * 0.52), QPointF(s * 0.58, s * 0.21))
        p.drawLine(QPointF(s * 0.72, s * 0.56), QPointF(s * 0.72, s * 0.32))
        path = QPainterPath()
        path.moveTo(s * 0.18, s * 0.54)
        path.lineTo(s * 0.30, s * 0.66)
        path.quadTo(s * 0.34, s * 0.86, s * 0.52, s * 0.86)
        path.quadTo(s * 0.74, s * 0.86, s * 0.74, s * 0.62)
        path.lineTo(s * 0.74, s * 0.34)
        p.drawPath(path)
    elif kind == "chat":
        # Minimal speech bubble
        path = QPainterPath()
        path.moveTo(s * 0.16, s * 0.30)
        path.quadTo(s * 0.16, s * 0.18, s * 0.28, s * 0.18)
        path.lineTo(s * 0.72, s * 0.18)
        path.quadTo(s * 0.84, s * 0.18, s * 0.84, s * 0.30)
        path.lineTo(s * 0.84, s * 0.58)
        path.quadTo(s * 0.84, s * 0.70, s * 0.72, s * 0.70)
        path.lineTo(s * 0.42, s * 0.70)
        path.lineTo(s * 0.22, s * 0.84)
        path.lineTo(s * 0.24, s * 0.70)
        path.quadTo(s * 0.16, s * 0.70, s * 0.16, s * 0.58)
        path.closeSubpath()
        p.drawPath(path)
        if badge_dot:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#FF3B30"))
            p.drawEllipse(QRectF(s * 0.68, s * 0.06, s * 0.28, s * 0.28))
    elif kind == "upload":
        # Minimal document with upward upload arrow
        path = QPainterPath()
        path.moveTo(s * 0.24, s * 0.14)
        path.lineTo(s * 0.58, s * 0.14)
        path.lineTo(s * 0.78, s * 0.34)
        path.lineTo(s * 0.78, s * 0.84)
        path.lineTo(s * 0.24, s * 0.84)
        path.closeSubpath()
        p.drawPath(path)
        p.drawLine(QPointF(s * 0.58, s * 0.14), QPointF(s * 0.58, s * 0.34))
        p.drawLine(QPointF(s * 0.58, s * 0.34), QPointF(s * 0.78, s * 0.34))
        p.drawLine(QPointF(s * 0.50, s * 0.72), QPointF(s * 0.50, s * 0.44))
        p.drawLine(QPointF(s * 0.38, s * 0.55), QPointF(s * 0.50, s * 0.43))
        p.drawLine(QPointF(s * 0.62, s * 0.55), QPointF(s * 0.50, s * 0.43))
    elif kind == "group":
        # Minimal two-person team icon
        p.drawEllipse(QRectF(s * 0.22, s * 0.18, s * 0.26, s * 0.26))
        arc1 = QPainterPath()
        arc1.moveTo(s * 0.12, s * 0.80)
        arc1.quadTo(s * 0.35, s * 0.50, s * 0.58, s * 0.80)
        p.drawPath(arc1)
        p.drawEllipse(QRectF(s * 0.56, s * 0.22, s * 0.22, s * 0.22))
        arc2 = QPainterPath()
        arc2.moveTo(s * 0.58, s * 0.56)
        arc2.quadTo(s * 0.74, s * 0.56, s * 0.88, s * 0.78)
        p.drawPath(arc2)
        if badge_dot:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#FF3B30"))
            p.drawEllipse(QRectF(s * 0.68, s * 0.06, s * 0.28, s * 0.28))
    elif kind == "cast":
        # Minimal monitor with play triangle (broadcast view toggle)
        p.drawRoundedRect(QRectF(s * 0.12, s * 0.16, s * 0.76, s * 0.52), 2.5, 2.5)
        p.drawLine(QPointF(s * 0.36, s * 0.82), QPointF(s * 0.64, s * 0.82))
        p.drawLine(QPointF(s * 0.50, s * 0.68), QPointF(s * 0.50, s * 0.82))
        tri = QPolygonF([
            QPointF(s * 0.43, s * 0.31),
            QPointF(s * 0.43, s * 0.53),
            QPointF(s * 0.61, s * 0.42),
        ])
        p.setBrush(QColor(color_hex))
        p.drawPolygon(tri)
    elif kind == "dock":
        # Minimal rounded window with top header bar
        p.drawRoundedRect(QRectF(s * 0.16, s * 0.18, s * 0.68, s * 0.64), 3.0, 3.0)
        p.drawLine(QPointF(s * 0.16, s * 0.40), QPointF(s * 0.84, s * 0.40))
    elif kind == "chevron_up":
        p.drawLine(QPointF(s * 0.26, s * 0.62), QPointF(s * 0.50, s * 0.36))
        p.drawLine(QPointF(s * 0.50, s * 0.36), QPointF(s * 0.74, s * 0.62))
    elif kind == "chevron_left":
        p.drawLine(QPointF(s * 0.62, s * 0.26), QPointF(s * 0.36, s * 0.50))
        p.drawLine(QPointF(s * 0.36, s * 0.50), QPointF(s * 0.62, s * 0.74))
    elif kind == "chevron_right":
        p.drawLine(QPointF(s * 0.38, s * 0.26), QPointF(s * 0.64, s * 0.50))
        p.drawLine(QPointF(s * 0.64, s * 0.50), QPointF(s * 0.38, s * 0.74))
    p.end()
    pm.setDevicePixelRatio(dpr)
    return QIcon(pm)


class _GripHandle(QWidget):
    """Subtle 6-dot drag grip handle matching Apple minimalist floating toolbar."""

    def __init__(self, horizontal: bool = True, parent=None):
        super().__init__(parent)
        self.horizontal = horizontal
        self.setCursor(Qt.OpenHandCursor)
        if horizontal:
            self.setFixedSize(16, 22)
        else:
            self.setFixedSize(26, 14)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, 56))
        cx, cy = self.width() / 2.0, self.height() / 2.0
        if self.horizontal:
            for dx in (-2.4, 2.4):
                for dy in (-4.4, 0.0, 4.4):
                    p.drawEllipse(QPointF(cx + dx, cy + dy), 1.15, 1.15)
        else:
            for dy in (-2.4, 2.4):
                for dx in (-4.4, 0.0, 4.4):
                    p.drawEllipse(QPointF(cx + dx, cy + dy), 1.15, 1.15)


class _DragFriendlyButton(QPushButton):
    """QPushButton that forwards long drags (>8px) to parent floating dock so the entire bar drags effortlessly."""

    def __init__(self, text: str = "", parent=None, dock_owner=None):
        super().__init__(text, parent)
        self._dock_owner = dock_owner
        self._press_global: QPoint | None = None
        self._forwarded_drag = False

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and self._dock_owner is not None:
            self._press_global = event.globalPosition().toPoint()
            self._forwarded_drag = False
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if (event.buttons() & Qt.LeftButton) and self._press_global is not None and self._dock_owner is not None:
            gp = event.globalPosition().toPoint()
            if not self._forwarded_drag and (gp - self._press_global).manhattanLength() >= max(8, QApplication.startDragDistance()):
                self._forwarded_drag = True
                self.setDown(False)
                self._dock_owner._begin_drag(self._press_global)
            if self._forwarded_drag:
                self._dock_owner._continue_drag(gp)
                event.accept()
                return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._forwarded_drag and self._dock_owner is not None:
            self._forwarded_drag = False
            self._press_global = None
            self._dock_owner._finish_drag()
            event.accept()
            return
        self._press_global = None
        super().mouseReleaseEvent(event)


class StudentSettingsDialog(QDialog):
    """Apple-minimalist settings window for Student PC: self-remark, floating dock, edge auto-hide, snap position & channel."""

    def __init__(self, cfg: dict, on_apply, on_note_changed=None, on_chat_dir_changed=None, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self.on_apply = on_apply
        self.on_note_changed = on_note_changed
        self.on_chat_dir_changed = on_chat_dir_changed
        self.student_note: str = str(cfg.get("student_note") or "").strip()
        self.chat_files_dir: str = str(cfg.get("chat_files_dir") or "").strip()
        self.setWindowTitle("ClassCast Pro 学生端设置")
        self.resize(450, 540)
        self.setStyleSheet(
            "QDialog { background: #F5F5F7; color: #1D1D1F; font-family: 'Microsoft YaHei UI'; }"
            "QFrame#Card { background: #FFFFFF; border: 1px solid #E5E5EA; border-radius: 14px; }"
            "QLabel { color: #1D1D1F; background: transparent; }"
            "QCheckBox { color: #1D1D1F; font-size: 13px; spacing: 8px; padding: 3px 0px; }"
            "QLineEdit { background: #F2F2F7; color: #1D1D1F; border: 1px solid #D2D2D7; border-radius: 8px; padding: 7px 10px; font-size: 13px; }"
            "QLineEdit:focus { border: 1.5px solid #1D1D1F; background: #FFFFFF; }"
            "QSpinBox { background: #F2F2F7; color: #1D1D1F; border: 1px solid #D2D2D7; border-radius: 8px; padding: 5px 10px; font-size: 13px; }"
            "QPushButton { background: #F2F2F7; color: #1D1D1F; border: none; border-radius: 9px; padding: 7px 14px; font-size: 12px; font-weight: 600; }"
            "QPushButton:hover { background: #E5E5EA; }"
            "QPushButton#PrimaryBtn { background: #1D1D1F; color: #FFFFFF; }"
            "QPushButton#PrimaryBtn:hover { background: #000000; }"
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(12)

        card_note = QFrame()
        card_note.setObjectName("Card")
        nl = QVBoxLayout(card_note)
        nl.setContentsMargins(16, 12, 16, 12)
        nl.setSpacing(6)
        lbl_n = QLabel("我的设备备注")
        lbl_n.setStyleSheet("font-size: 14px; font-weight: 700;")
        nl.addWidget(lbl_n)
        lbl_nh = QLabel("老师和同学都会看到你设置的备注，方便自由组队和发消息识别（留空则显示原计算机名）")
        lbl_nh.setWordWrap(True)
        lbl_nh.setStyleSheet("font-size: 11px; color: #6E6E73;")
        nl.addWidget(lbl_nh)
        self.ed_note = QLineEdit(self.student_note)
        self.ed_note.setMaxLength(32)
        self.ed_note.setPlaceholderText("例如：张三 / 3排2座-小明")
        nl.addWidget(self.ed_note)
        root.addWidget(card_note)

        card_dock = QFrame()
        card_dock.setObjectName("Card")
        dl = QVBoxLayout(card_dock)
        dl.setContentsMargins(16, 14, 16, 14)
        dl.setSpacing(10)

        lbl_d = QLabel("桌面悬浮快捷栏")
        lbl_d.setStyleSheet("font-size: 14px; font-weight: 700;")
        dl.addWidget(lbl_d)

        self.chk_enabled = QCheckBox("开启桌面悬浮快捷栏（可自由拖动）")
        self.chk_enabled.setChecked(bool(cfg.get("student_dock_enabled", True)) and cfg.get("student_dock_pos") != "hidden")
        dl.addWidget(self.chk_enabled)

        self.chk_autohide = QCheckBox("贴近屏幕边缘时自动收起，鼠标移过去自动弹出")
        self.chk_autohide.setChecked(bool(cfg.get("student_dock_auto_hide", True)))
        dl.addWidget(self.chk_autohide)

        pos_row = QHBoxLayout()
        pos_row.setSpacing(6)
        self._chosen_pos = str(cfg.get("student_dock_pos") or "top")
        if self._chosen_pos == "hidden":
            self._chosen_pos = "top"
        self._pos_btns: dict[str, QPushButton] = {}
        for key, label in (("top", "吸附顶部"), ("left", "吸附左侧"), ("right", "吸附右侧"), ("float", "居中悬浮")):
            b = QPushButton(label)
            b.clicked.connect(lambda _=False, k=key: self._pick_pos(k))
            pos_row.addWidget(b)
            self._pos_btns[key] = b
        dl.addLayout(pos_row)
        self._refresh_pos_btns()
        root.addWidget(card_dock)

        card_ch = QFrame()
        card_ch.setObjectName("Card")
        cl = QHBoxLayout(card_ch)
        cl.setContentsMargins(16, 12, 16, 12)
        cl.addWidget(QLabel("<b>班级频道（1 ~ 32）</b>"))
        cl.addStretch()
        self.spn_ch = QSpinBox()
        self.spn_ch.setRange(1, 32)
        self.spn_ch.setValue(max(1, min(32, int(cfg.get("channel", 1)))))
        self.spn_ch.setPrefix("频道 ")
        cl.addWidget(self.spn_ch)
        root.addWidget(card_ch)

        card_dir = QFrame()
        card_dir.setObjectName("Card")
        fl = QVBoxLayout(card_dir)
        fl.setContentsMargins(16, 12, 16, 12)
        fl.setSpacing(6)
        lbl_f = QLabel("小组聊天文件自动接收目录")
        lbl_f.setStyleSheet("font-size: 14px; font-weight: 700;")
        fl.addWidget(lbl_f)
        lbl_fh = QLabel("默认自动选择非 C 盘（仅 C 盘时落盘至 C 盘），便于秒开图片 / 视频 / 文本预览")
        lbl_fh.setWordWrap(True)
        lbl_fh.setStyleSheet("font-size: 11px; color: #6E6E73;")
        fl.addWidget(lbl_fh)
        self.lbl_chat_dir = QLabel("")
        self.lbl_chat_dir.setWordWrap(True)
        self.lbl_chat_dir.setStyleSheet("font-size: 12px; color: #1D1D1F; background: #F2F2F7; border-radius: 7px; padding: 6px 9px;")
        fl.addWidget(self.lbl_chat_dir)
        d_btns = QHBoxLayout()
        d_btns.setSpacing(6)
        b_pick_d = QPushButton("更改目录")
        b_pick_d.clicked.connect(self._pick_chat_dir)
        b_auto_d = QPushButton("恢复自动(非C盘)")
        b_auto_d.clicked.connect(self._reset_chat_dir_auto)
        b_open_d = QPushButton("打开目录")
        b_open_d.clicked.connect(lambda: open_path_in_os(select_default_chat_files_dir(self.chat_files_dir)))
        d_btns.addWidget(b_pick_d)
        d_btns.addWidget(b_auto_d)
        d_btns.addWidget(b_open_d)
        d_btns.addStretch()
        fl.addLayout(d_btns)
        self._refresh_chat_dir_label()
        root.addWidget(card_dir)

        root.addStretch()
        btns = QHBoxLayout()
        btns.addStretch()
        btn_cancel = QPushButton("取消")
        btn_cancel.clicked.connect(self.reject)
        btn_ok = QPushButton("保存设置")
        btn_ok.setObjectName("PrimaryBtn")
        btn_ok.clicked.connect(self._save)
        btns.addWidget(btn_cancel)
        btns.addWidget(btn_ok)
        root.addLayout(btns)

    def _pick_pos(self, key: str):
        self._chosen_pos = key
        self._refresh_pos_btns()

    def _refresh_pos_btns(self):
        for key, b in self._pos_btns.items():
            if key == self._chosen_pos:
                b.setStyleSheet("QPushButton { background: #1D1D1F; color: #FFFFFF; border-radius: 9px; padding: 7px 10px; font-size: 12px; font-weight: 600; }")
            else:
                b.setStyleSheet("")

    def _refresh_chat_dir_label(self):
        resolved = select_default_chat_files_dir(self.chat_files_dir)
        tag = "自定义" if self.chat_files_dir else "自动优选非C盘"
        self.lbl_chat_dir.setText(f"{resolved}  （{tag}）")

    def _pick_chat_dir(self):
        cur = str(select_default_chat_files_dir(self.chat_files_dir))
        d = QFileDialog.getExistingDirectory(self, "选择小组聊天文件自动接收目录", cur)
        if d:
            self.chat_files_dir = d.strip()
            self._refresh_chat_dir_label()

    def _reset_chat_dir_auto(self):
        self.chat_files_dir = ""
        self._refresh_chat_dir_label()

    def _save(self):
        self.student_note = self.ed_note.text().strip()[:32]
        if callable(self.on_note_changed):
            self.on_note_changed(self.student_note)
        if callable(self.on_chat_dir_changed):
            self.on_chat_dir_changed(self.chat_files_dir)
        self.on_apply(
            enabled=self.chk_enabled.isChecked(),
            auto_hide=self.chk_autohide.isChecked(),
            pos=self._chosen_pos,
            channel=int(self.spn_ch.value()),
        )
        self.accept()


class StudentEdgeDockBar(QWidget):
    """Apple-minimalist translucent frosted-white floating pill dock:
    - Free drag anywhere on screen (persisted across restarts)
    - Automatically snaps & tucks into top/left/right screen edges when dragged near a border,
      leaving a sleek thin hover handle; smoothly slides back out on mouse hover!
    - Can be enabled/disabled anytime from Student Settings or Tray menu.
    """

    hand_clicked = Signal()
    chat_clicked = Signal()
    class_chat_clicked = Signal()
    homework_clicked = Signal()
    group_clicked = Signal()
    cast_toggle_clicked = Signal()
    note_clicked = Signal()
    settings_clicked = Signal()
    position_changed = Signal(str)  # top | left | right | float | hidden
    collapsed_changed = Signal(bool)
    auto_hide_changed = Signal(bool)
    geometry_saved = Signal(str, int, int)  # dock_pos, x, y
    channel_clicked = Signal()

    EDGE_SNAP_PX = 28
    SHADOW_PAD = 10

    def __init__(
        self,
        position: str = "top",
        collapsed: bool = False,
        enabled: bool = True,
        auto_hide: bool = True,
        saved_x: int = -1,
        saved_y: int = -1,
    ):
        super().__init__()
        self.enabled_by_user: bool = bool(enabled) and (position != "hidden")
        self.auto_hide_edge: bool = bool(auto_hide)
        self.dock_pos: str = position if position in ("top", "left", "right", "float") else "top"
        if position == "hidden":
            self.enabled_by_user = False
        self.collapsed: bool = bool(collapsed)
        self.suppressed: bool = False
        self._edge_hidden: bool = False
        self._hand_raised: bool = False
        self._unread_count: int = 0
        self._class_unread_count: int = 0
        self._group_unread_count: int = 0
        self._group_name: str = ""
        self._group_color: str = "#1D1D1F"
        self._free_team_active: bool = False
        self._cast_available: bool = False
        self._cast_viewing: bool = False
        self._saved_x: int = int(saved_x)
        self._saved_y: int = int(saved_y)
        # Immutable anchor center along the docked border (ONLY updated on init or user drag -> ZERO tuck/reveal drift!)
        self._anchor_cx: int = -1
        self._anchor_cy: int = -1
        self._target_w: int = 0
        self._target_h: int = 0

        # Drag & hover animation state
        self._dragging: bool = False
        self._drag_offset: QPoint = QPoint(0, 0)
        self._menu_open: bool = False
        self._hover_active: bool = False
        self._slide_anim: QPropertyAnimation | None = None

        self.setWindowFlags(Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setMouseTracking(True)

        self._root_lay = QVBoxLayout(self)
        self._root_lay.setContentsMargins(self.SHADOW_PAD, self.SHADOW_PAD, self.SHADOW_PAD, self.SHADOW_PAD)
        self._root_lay.setSpacing(0)

        self._container: QWidget | None = None
        self.btn_cast_toggle: QPushButton | None = None
        self.btn_group: QPushButton | None = None
        self.btn_hand: QPushButton | None = None
        self.btn_class_chat: QPushButton | None = None
        self.btn_chat: QPushButton | None = None
        self.btn_hw: QPushButton | None = None
        self.btn_pos: QPushButton | None = None
        self.btn_fold: QPushButton | None = None

        # Graceful leave timer -> auto-tuck into screen edge after 480ms
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.setInterval(480)
        self._hide_timer.timeout.connect(self._try_auto_hide_to_edge)

        # Lightweight cursor proximity watcher when tucked into edge (ensures instant reveal on screen border touch!)
        self._peek_timer = QTimer(self)
        self._peek_timer.setInterval(120)
        self._peek_timer.timeout.connect(self._poll_edge_hover)

        self._rebuild_contents()
        self._apply_visibility_and_geometry(initial=True)

    @property
    def is_edge_docked(self) -> bool:
        return self.dock_pos in ("top", "left", "right")

    @property
    def is_tucked(self) -> bool:
        return self._edge_hidden

    def _is_horizontal(self) -> bool:
        return self.dock_pos in ("top", "float")

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        pad = float(self.SHADOW_PAD)
        rect = QRectF(pad, pad, max(8.0, self.width() - pad * 2.0), max(8.0, self.height() - pad * 2.0))

        if self._edge_hidden:
            # Sleek thin Apple Home-Bar style translucent edge peek indicator
            r = min(rect.width(), rect.height()) / 2.0
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(0, 0, 0, 18))
            p.drawRoundedRect(rect.adjusted(-1, 1, 1, 2), r + 1, r + 1)
            p.setBrush(QColor(250, 251, 254, 232))
            p.setPen(QPen(QColor(0, 0, 0, 28), 1.0))
            p.drawRoundedRect(rect, r, r)
            # Subtle inner grip line
            p.setPen(Qt.NoPen)
            if (self._unread_count + self._class_unread_count + self._group_unread_count) > 0:
                p.setBrush(QColor("#FF3B30"))
            elif self._cast_available and not self._cast_viewing:
                p.setBrush(QColor("#007AFF"))
            elif self._hand_raised:
                p.setBrush(QColor("#1D1D1F"))
            else:
                p.setBrush(QColor(0, 0, 0, 72))
            if self.dock_pos == "top":
                p.drawRoundedRect(QRectF(rect.center().x() - 16, rect.center().y() - 1.5, 32, 3.0), 1.5, 1.5)
            else:
                p.drawRoundedRect(QRectF(rect.center().x() - 1.5, rect.center().y() - 16, 3.0, 32), 1.5, 1.5)
            return

        # Full Apple frosted-white pill silhouette with soft multi-layer ambient shadow
        radius = min(19.0, min(rect.width(), rect.height()) / 2.0) if self._is_horizontal() else 16.0
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(15, 23, 42, 11))
        p.drawRoundedRect(rect.adjusted(-2.5, 1.0, 2.5, 5.0), radius + 2.5, radius + 2.5)
        p.setBrush(QColor(15, 23, 42, 18))
        p.drawRoundedRect(rect.adjusted(-0.5, 0.5, 0.5, 2.5), radius + 0.5, radius + 0.5)

        p.setBrush(QColor(250, 251, 254, 242))
        p.setPen(QPen(QColor(0, 0, 0, 24), 1.0))
        p.drawRoundedRect(rect, radius, radius)

    def _btn_qss(self, active: bool = False, icon_only: bool = False) -> str:
        if icon_only:
            return (
                "QPushButton { background: transparent; color: #6E6E73; border: none; "
                "border-radius: 13px; padding: 5px; }"
                "QPushButton:hover { background: rgba(0, 0, 0, 0.06); color: #1D1D1F; }"
            )
        if active:
            return (
                "QPushButton { background: #1D1D1F; color: #FFFFFF; border: none; "
                "border-radius: 14px; padding: 6px 12px; font-family: 'Microsoft YaHei UI'; "
                "font-size: 12px; font-weight: 600; }"
                "QPushButton:hover { background: #000000; }"
            )
        return (
            "QPushButton { background: transparent; color: #1D1D1F; border: none; "
            "border-radius: 14px; padding: 6px 11px; font-family: 'Microsoft YaHei UI'; "
            "font-size: 12px; font-weight: 500; }"
            "QPushButton:hover { background: rgba(0, 0, 0, 0.055); }"
            "QPushButton:pressed { background: rgba(0, 0, 0, 0.09); }"
        )

    def _rebuild_contents(self):
        if self._container is not None:
            old = self._container
            self._container = None
            self._root_lay.removeWidget(old)
            old.hide()
            old.setParent(None)
            old.deleteLater()

        w = QWidget(self)
        w.setStyleSheet("background: transparent;")

        if self._edge_hidden:
            # Ultra-compact hover pull-strip tucked against top/left/right edge
            if self.dock_pos == "top":
                w.setFixedSize(76, 10)
            else:
                w.setFixedSize(10, 76)
            w.setCursor(Qt.PointingHandCursor)
            self.btn_cast_toggle = None
            self.btn_group = None
            self.btn_hand = None
            self.btn_class_chat = None
            self.btn_chat = None
            self.btn_hw = None
            self.btn_pos = None
            self.btn_fold = None
            self._container = w
            self._root_lay.addWidget(w)
            w.show()
            self._root_lay.invalidate()
            self._root_lay.activate()
            sz = self._root_lay.sizeHint()
            if sz.isValid():
                self._target_w, self._target_h = sz.width(), sz.height()
                self.setFixedSize(sz)
            else:
                self.adjustSize()
                self._target_w, self._target_h = self.width(), self.height()
            self.update()
            return

        is_horiz = self._is_horizontal()
        lay = QHBoxLayout(w) if is_horiz else QVBoxLayout(w)
        lay.setContentsMargins(7, 4, 7, 4) if is_horiz else lay.setContentsMargins(5, 7, 5, 7)
        lay.setSpacing(3)

        if self.collapsed:
            lbl = self._group_name or ("去组队" if self._free_team_active else ("已举手" if self._hand_raised else ("展开" if is_horiz else "展\n开")))
            btn_exp = _DragFriendlyButton(lbl, w, dock_owner=self)
            btn_exp.setStyleSheet(self._btn_qss(active=self._hand_raised))
            if (self._unread_count + self._class_unread_count + self._group_unread_count) > 0:
                btn_exp.setIcon(_make_dock_vector_icon("chat", "#FFFFFF" if self._hand_raised else "#1D1D1F", 15, badge_dot=True))
                btn_exp.setIconSize(QSize(15, 15))
            btn_exp.setToolTip("展开学生悬浮快捷栏（可自由拖动）")
            btn_exp.clicked.connect(lambda: self.set_collapsed(False))
            lay.addWidget(btn_exp)
            self.btn_cast_toggle = None
            self.btn_group = None
            self.btn_hand = None
            self.btn_class_chat = None
            self.btn_chat = None
            self.btn_hw = None
            self.btn_pos = None
            self.btn_fold = btn_exp
        else:
            # 6-dot minimalist drag handle
            grip = _GripHandle(horizontal=is_horiz, parent=w)
            grip.setToolTip("按住自由拖动位置，拖到屏幕边缘自动吸附收起")
            lay.addWidget(grip, 0, Qt.AlignCenter)

            # 0. Teacher Cast Toggle pill (shown whenever Teacher is broadcasting in non-locked mode!)
            if self._cast_available:
                if self._cast_viewing:
                    self.btn_cast_toggle = _DragFriendlyButton("关闭投屏", w, dock_owner=self)
                    self.btn_cast_toggle.setIcon(_make_dock_vector_icon("cast", "#1D1D1F", 15))
                    self.btn_cast_toggle.setStyleSheet(
                        "QPushButton { background: rgba(0, 0, 0, 0.075); color: #1D1D1F; border: none; "
                        "border-radius: 13px; padding: 3px 11px; font-family: 'Microsoft YaHei UI'; "
                        "font-size: 12px; font-weight: 600; }"
                        "QPushButton:hover { background: rgba(0, 0, 0, 0.125); }"
                    )
                    self.btn_cast_toggle.setToolTip("暂时关闭老师投屏画面，随时可点击重新开启")
                else:
                    self.btn_cast_toggle = _DragFriendlyButton("开启投屏", w, dock_owner=self)
                    self.btn_cast_toggle.setIcon(_make_dock_vector_icon("cast", "#FFFFFF", 15))
                    self.btn_cast_toggle.setStyleSheet(
                        "QPushButton { background: #007AFF; color: #FFFFFF; border: none; "
                        "border-radius: 13px; padding: 3px 12px; font-family: 'Microsoft YaHei UI'; "
                        "font-size: 12px; font-weight: 700; }"
                        "QPushButton:hover { background: #0066D6; }"
                    )
                    self.btn_cast_toggle.setToolTip("老师正在投屏，点击重新开启投屏画面")
                self.btn_cast_toggle.setFixedHeight(28)
                self.btn_cast_toggle.setIconSize(QSize(15, 15))
                self.btn_cast_toggle.clicked.connect(self.cast_toggle_clicked.emit)
                lay.addWidget(self.btn_cast_toggle)
            else:
                self.btn_cast_toggle = None

            # Group & Teammate Chat / Free Teaming pill (shown whenever grouped OR free teaming is active)
            if self._group_name or self._free_team_active:
                base_lbl = self._group_name if self._group_name else "去组队"
                grp_txt = f"{base_lbl}({self._group_unread_count})" if self._group_unread_count > 0 else base_lbl
                self.btn_group = _DragFriendlyButton(grp_txt, w, dock_owner=self)
                self.btn_group.setIcon(
                    _make_dock_vector_icon("group", "#1D1D1F", 15, badge_dot=(self._group_unread_count > 0))
                )
                self.btn_group.setFixedHeight(28)
                self.btn_group.setIconSize(QSize(15, 15))
                self.btn_group.setStyleSheet(
                    "QPushButton { background: rgba(0, 0, 0, 0.055); color: #1D1D1F; border: none; "
                    "border-radius: 13px; padding: 3px 11px; font-family: 'Microsoft YaHei UI'; "
                    "font-size: 12px; font-weight: 600; }"
                    "QPushButton:hover { background: rgba(0, 0, 0, 0.095); }"
                )
                self.btn_group.setToolTip(
                    f"小组与队友互动（{base_lbl} · 点击查看全班分组、自由组队或与队友聊天）"
                )
                self.btn_group.clicked.connect(self.group_clicked.emit)
                lay.addWidget(self.btn_group)
            else:
                self.btn_group = None

            # 1. Raise Hand
            self.btn_hand = _DragFriendlyButton("已举手" if self._hand_raised else "举手", w, dock_owner=self)
            self.btn_hand.setIcon(_make_dock_vector_icon("hand", "#FFFFFF" if self._hand_raised else "#1D1D1F", 15))
            self.btn_hand.setIconSize(QSize(15, 15))
            self.btn_hand.setStyleSheet(self._btn_qss(active=self._hand_raised))
            self.btn_hand.setToolTip("举手提问 / 取消举手 (Ctrl+Alt+H)")
            self.btn_hand.clicked.connect(self.hand_clicked.emit)
            lay.addWidget(self.btn_hand)

            # 2. Class-Wide Public Chatroom (always accessible, even without grouping!)
            cc_txt = f"班级聊({self._class_unread_count})" if self._class_unread_count > 0 else "班级聊"
            self.btn_class_chat = _DragFriendlyButton(cc_txt, w, dock_owner=self)
            self.btn_class_chat.setIcon(_make_dock_vector_icon("group", "#1D1D1F", 15, badge_dot=(self._class_unread_count > 0)))
            self.btn_class_chat.setIconSize(QSize(15, 15))
            self.btn_class_chat.setStyleSheet(self._btn_qss(active=False))
            self.btn_class_chat.setToolTip("打开全班聊天室与小组互动（支持发消息、发文件与直接预览）")
            self.btn_class_chat.clicked.connect(self.class_chat_clicked.emit)
            lay.addWidget(self.btn_class_chat)

            # 3. Message Teacher (crisp red dot on icon when unread!)
            chat_txt = f"发消息({self._unread_count})" if self._unread_count > 0 else "发消息"
            self.btn_chat = _DragFriendlyButton(chat_txt, w, dock_owner=self)
            self.btn_chat.setIcon(_make_dock_vector_icon("chat", "#1D1D1F", 15, badge_dot=(self._unread_count > 0)))
            self.btn_chat.setIconSize(QSize(15, 15))
            self.btn_chat.setStyleSheet(self._btn_qss(active=False))
            self.btn_chat.setToolTip("给老师发消息 / 查看 24 小时记录 (Ctrl+Alt+M)")
            self.btn_chat.clicked.connect(self.chat_clicked.emit)
            lay.addWidget(self.btn_chat)

            # 3. Submit Homework
            self.btn_hw = _DragFriendlyButton("交作业", w, dock_owner=self)
            self.btn_hw.setIcon(_make_dock_vector_icon("upload", "#1D1D1F", 15))
            self.btn_hw.setIconSize(QSize(15, 15))
            self.btn_hw.setStyleSheet(self._btn_qss(active=False))
            self.btn_hw.setToolTip("打开作业提交窗口")
            self.btn_hw.clicked.connect(self.homework_clicked.emit)
            lay.addWidget(self.btn_hw)

            # Hairline Apple separator
            sep = QFrame(w)
            sep.setStyleSheet("background: rgba(0, 0, 0, 0.11); border: none;")
            if is_horiz:
                sep.setFixedSize(1, 16)
            else:
                sep.setFixedSize(22, 1)
            lay.addWidget(sep, 0, Qt.AlignCenter)

            # 4. Dock / Settings button
            self.btn_pos = _DragFriendlyButton("", w, dock_owner=self)
            self.btn_pos.setIcon(_make_dock_vector_icon("dock", "#6E6E73", 15))
            self.btn_pos.setIconSize(QSize(15, 15))
            self.btn_pos.setFixedSize(28, 28)
            self.btn_pos.setStyleSheet(self._btn_qss(icon_only=True))
            self.btn_pos.setToolTip("停靠位置与学生端设置")
            self.btn_pos.clicked.connect(self._open_pos_menu)
            lay.addWidget(self.btn_pos, 0, Qt.AlignCenter)

            # 5. Fold / Tuck button
            chev_kind = "chevron_left" if self.dock_pos == "left" else ("chevron_right" if self.dock_pos == "right" else "chevron_up")
            self.btn_fold = _DragFriendlyButton("", w, dock_owner=self)
            self.btn_fold.setIcon(_make_dock_vector_icon(chev_kind, "#6E6E73", 14))
            self.btn_fold.setIconSize(QSize(14, 14))
            self.btn_fold.setFixedSize(28, 28)
            self.btn_fold.setStyleSheet(self._btn_qss(icon_only=True))
            self.btn_fold.setToolTip("收起悬浮栏")
            self.btn_fold.clicked.connect(self._on_fold_clicked)
            lay.addWidget(self.btn_fold, 0, Qt.AlignCenter)

        self._container = w
        self._root_lay.addWidget(w)
        w.show()
        if w.layout() is not None:
            w.layout().activate()
        self._root_lay.invalidate()
        self._root_lay.activate()
        sz = self._root_lay.sizeHint()
        if sz.isValid():
            self._target_w, self._target_h = sz.width(), sz.height()
            self.setFixedSize(sz)
        else:
            self.adjustSize()
            self._target_w, self._target_h = self.width(), self.height()
        self.update()

    def _on_fold_clicked(self):
        if self.is_edge_docked and self.auto_hide_edge:
            self._tuck_to_edge(animate=True)
        else:
            self.set_collapsed(True)

    # ---- Free Drag & Edge Proximity Auto-Hide ----
    def _begin_drag(self, global_pt: QPoint):
        self._dragging = True
        self._hide_timer.stop()
        self._peek_timer.stop()
        if self._slide_anim is not None:
            self._slide_anim.stop()
        self._drag_offset = global_pt - self.pos()
        self.setCursor(Qt.ClosedHandCursor)

    def _continue_drag(self, global_pt: QPoint):
        if not self._dragging:
            return
        nx = global_pt.x() - self._drag_offset.x()
        ny = global_pt.y() - self._drag_offset.y()
        screen = QGuiApplication.screenAt(global_pt) or QGuiApplication.primaryScreen()
        if screen:
            avail = screen.availableGeometry()
            min_x = avail.left() - self.SHADOW_PAD
            max_x = avail.right() - self.width() + self.SHADOW_PAD
            min_y = avail.top() - self.SHADOW_PAD
            max_y = avail.bottom() - self.height() + self.SHADOW_PAD
            nx = max(min_x, min(max_x, nx))
            ny = max(min_y, min(max_y, ny))
        self.move(nx, ny)

    def _finish_drag(self):
        if not self._dragging:
            return
        self._dragging = False
        self.setCursor(Qt.ArrowCursor)
        self.snap_from_current_geometry(emit_signals=True)

    def snap_from_current_geometry(self, emit_signals: bool = True):
        """Check proximity to screen borders: snap & enable edge auto-hide if within EDGE_SNAP_PX, else float freely."""
        screen = QGuiApplication.screenAt(self.geometry().center()) or QGuiApplication.primaryScreen()
        if not screen:
            return
        avail = screen.availableGeometry()
        pad = self.SHADOW_PAD
        pill_left = self.x() + pad
        pill_top = self.y() + pad
        pill_right = self.x() + self.width() - pad

        d_top = pill_top - avail.top()
        d_left = pill_left - avail.left()
        d_right = avail.right() - pill_right

        old_pos = self.dock_pos
        new_pos = "float"
        candidates = [(d_top, "top"), (d_left, "left"), (d_right, "right")]
        min_d, min_edge = min(candidates, key=lambda item: item[0])
        if min_d <= self.EDGE_SNAP_PX:
            new_pos = min_edge

        self.dock_pos = new_pos
        self._edge_hidden = False
        if new_pos != old_pos:
            self._rebuild_contents()

        # Align smoothly to snapped border while preserving user's chosen position along that border!
        w = self._target_w if self._target_w > 0 else self.width()
        h = self._target_h if self._target_h > 0 else self.height()
        if new_pos == "top":
            tx = max(avail.left() - pad + 4, min(avail.right() - w + pad - 4, self.x()))
            ty = avail.top() - pad + 4
        elif new_pos == "left":
            tx = avail.left() - pad + 4
            ty = max(avail.top() - pad + 4, min(avail.bottom() - h + pad - 4, self.y()))
        elif new_pos == "right":
            tx = avail.right() - w + pad - 4
            ty = max(avail.top() - pad + 4, min(avail.bottom() - h + pad - 4, self.y()))
        else:
            tx = max(avail.left() - pad + 4, min(avail.right() - w + pad - 4, self.x()))
            ty = max(avail.top() - pad + 4, min(avail.bottom() - h + pad - 4, self.y()))

        self._saved_x = tx
        self._saved_y = ty
        self._anchor_cx = tx + w // 2
        self._anchor_cy = ty + h // 2
        self._animate_move(QPoint(tx, ty), 180)

        if self.is_edge_docked and self.auto_hide_edge:
            self._hide_timer.start()
        else:
            self._hide_timer.stop()
            self._peek_timer.stop()

        if emit_signals:
            if new_pos != old_pos:
                self.position_changed.emit(new_pos)
            self.geometry_saved.emit(new_pos, tx, ty)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            if self._edge_hidden:
                self._reveal_from_edge(animate=True)
                event.accept()
                return
            self._begin_drag(event.globalPosition().toPoint())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._dragging and (event.buttons() & Qt.LeftButton):
            self._continue_drag(event.globalPosition().toPoint())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self._dragging:
            self._finish_drag()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def enterEvent(self, event):
        self._hover_active = True
        self._hide_timer.stop()
        if self._edge_hidden:
            self._reveal_from_edge(animate=True)
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hover_active = False
        if self.is_edge_docked and self.auto_hide_edge and not self._dragging and not self._menu_open and not self._edge_hidden:
            self._hide_timer.start()
        super().leaveEvent(event)

    def _poll_edge_hover(self):
        if not self._edge_hidden or not self.isVisible() or self.suppressed:
            self._peek_timer.stop()
            return
        gp = QCursor.pos()
        # Expand trigger hit-zone slightly around the tucked edge handle so mouse flicks feel effortless
        hit = self.frameGeometry().adjusted(-8, -8, 8, 8)
        if hit.contains(gp):
            self._reveal_from_edge(animate=True)

    def _try_auto_hide_to_edge(self):
        if not (self.is_edge_docked and self.auto_hide_edge and self.enabled_by_user and not self.suppressed):
            return
        if self._dragging or self._menu_open or self._hover_active:
            return
        # Double-check actual cursor position before tucking
        if self.frameGeometry().adjusted(-4, -4, 4, 4).contains(QCursor.pos()):
            return
        self._tuck_to_edge(animate=True)

    def _animate_move(self, target: QPoint, ms: int = 220):
        if self._slide_anim is not None:
            self._slide_anim.stop()
        if not self.isVisible() or ms <= 0:
            self.move(target)
            return
        anim = QPropertyAnimation(self, b"pos", self)
        anim.setDuration(ms)
        anim.setStartValue(self.pos())
        anim.setEndValue(target)
        anim.setEasingCurve(QEasingCurve.OutCubic)
        self._slide_anim = anim
        anim.start()

    def _resolve_anchor_screen(self):
        if self._anchor_cx >= 0 and self._anchor_cy >= 0:
            scr = QGuiApplication.screenAt(QPoint(self._anchor_cx, self._anchor_cy))
            if scr is not None:
                return scr
        return QGuiApplication.screenAt(self.geometry().center()) or QGuiApplication.primaryScreen()

    def _compute_anchored_pos(self, tucked: bool) -> tuple[int, int, QRect]:
        screen = self._resolve_anchor_screen()
        avail = screen.availableGeometry() if screen else QRect(0, 0, 1920, 1080)
        pad = self.SHADOW_PAD
        w = self._target_w if self._target_w > 0 else self.width()
        h = self._target_h if self._target_h > 0 else self.height()
        cx = self._anchor_cx if self._anchor_cx >= 0 else (avail.left() + avail.width() // 2)
        cy = self._anchor_cy if self._anchor_cy >= 0 else (avail.top() + avail.height() // 2)
        margin = 12 if tucked else 4
        if self.dock_pos == "top":
            tx = max(avail.left() - pad + margin, min(avail.right() - w + pad - margin, cx - w // 2))
            ty = (avail.top() - pad + 1) if tucked else (avail.top() - pad + 4)
        elif self.dock_pos == "left":
            tx = (avail.left() - pad + 1) if tucked else (avail.left() - pad + 4)
            ty = max(avail.top() - pad + margin, min(avail.bottom() - h + pad - margin, cy - h // 2))
        elif self.dock_pos == "right":
            tx = (avail.right() - w + pad - 1) if tucked else (avail.right() - w + pad - 4)
            ty = max(avail.top() - pad + margin, min(avail.bottom() - h + pad - margin, cy - h // 2))
        else:  # float
            tx = max(avail.left() - pad + 4, min(avail.right() - w + pad - 4, cx - w // 2))
            ty = max(avail.top() - pad + 4, min(avail.bottom() - h + pad - 4, cy - h // 2))
        return tx, ty, avail

    def _tuck_to_edge(self, animate: bool = True):
        if not self.is_edge_docked or self._edge_hidden:
            return
        if self._slide_anim is not None:
            self._slide_anim.stop()
        if self._anchor_cx < 0 or self._anchor_cy < 0:
            self._anchor_cx = self.x() + self.width() // 2
            self._anchor_cy = self.y() + self.height() // 2
        self._edge_hidden = True
        self._rebuild_contents()
        tx, ty, _avail = self._compute_anchored_pos(tucked=True)
        if self.dock_pos == "top":
            start_pt = QPoint(tx, ty + 14)
        elif self.dock_pos == "left":
            start_pt = QPoint(tx + 14, ty)
        else:
            start_pt = QPoint(tx - 14, ty)
        if animate and self.isVisible():
            self.move(start_pt)
            self._animate_move(QPoint(tx, ty), 180)
        else:
            self.move(tx, ty)
        self._peek_timer.start()

    def _reveal_from_edge(self, animate: bool = True):
        if not self._edge_hidden:
            return
        if self._slide_anim is not None:
            self._slide_anim.stop()
        self._peek_timer.stop()
        self._edge_hidden = False
        self._rebuild_contents()
        tx, ty, avail = self._compute_anchored_pos(tucked=False)
        pad = self.SHADOW_PAD
        w = self._target_w if self._target_w > 0 else self.width()
        h = self._target_h if self._target_h > 0 else self.height()
        if self.dock_pos == "top":
            start_pt = QPoint(tx, avail.top() - h + pad)
        elif self.dock_pos == "left":
            start_pt = QPoint(avail.left() - w + pad, ty)
        else:
            start_pt = QPoint(avail.right() - pad, ty)
        # Never mutate _anchor_cx/_anchor_cy during tuck/reveal -> ZERO cumulative drift!
        self._saved_x = tx
        self._saved_y = ty
        if animate and self.isVisible():
            self.move(start_pt)
            self._animate_move(QPoint(tx, ty), 200)
        else:
            self.move(tx, ty)

    def _open_pos_menu(self):
        self._menu_open = True
        self._hide_timer.stop()
        menu = QMenu(self)
        menu.setStyleSheet(
            "QMenu { background: #FFFFFF; color: #1D1D1F; border: 1px solid #E5E5EA; border-radius: 10px; padding: 5px; font-family: 'Microsoft YaHei UI'; font-size: 12px; }"
            "QMenu::item { padding: 6px 16px; border-radius: 6px; }"
            "QMenu::item:selected { background: #F2F2F7; color: #1D1D1F; }"
        )
        act_top = menu.addAction("吸附到屏幕顶部")
        act_left = menu.addAction("吸附到屏幕左侧")
        act_right = menu.addAction("吸附到屏幕右侧")
        act_float = menu.addAction("自由居中悬浮")
        for a, key in ((act_top, "top"), (act_left, "left"), (act_right, "right"), (act_float, "float")):
            a.setCheckable(True)
            a.setChecked(self.dock_pos == key)
        menu.addSeparator()
        act_auto = menu.addAction("临近边框自动收起")
        act_auto.setCheckable(True)
        act_auto.setChecked(self.auto_hide_edge)
        act_note = menu.addAction("设置我的设备备注...")
        act_settings = menu.addAction("学生端设置...")
        act_close = menu.addAction("关闭悬浮快捷栏")

        chosen = menu.exec(self.mapToGlobal(self.rect().bottomLeft()))
        self._menu_open = False
        if chosen == act_top:
            self.set_dock_position("top", reset_xy=True)
        elif chosen == act_left:
            self.set_dock_position("left", reset_xy=True)
        elif chosen == act_right:
            self.set_dock_position("right", reset_xy=True)
        elif chosen == act_float:
            self.set_dock_position("float", reset_xy=True)
        elif chosen == act_auto:
            self.set_auto_hide(not self.auto_hide_edge)
        elif chosen == act_note:
            self.note_clicked.emit()
        elif chosen == act_settings:
            self.settings_clicked.emit()
        elif chosen == act_close:
            self.set_enabled_by_user(False)
            self.position_changed.emit("hidden")
        elif self.is_edge_docked and self.auto_hide_edge:
            self._hide_timer.start()

    def contextMenuEvent(self, event):
        self._open_pos_menu()
        event.accept()

    def set_enabled_by_user(self, enabled: bool):
        self.enabled_by_user = bool(enabled)
        if not self.enabled_by_user:
            self._hide_timer.stop()
            self._peek_timer.stop()
            self.hide()
        else:
            self._edge_hidden = False
            self._rebuild_contents()
            self._apply_visibility_and_geometry(initial=False)

    def set_auto_hide(self, auto_hide: bool, emit_signal: bool = True):
        val = bool(auto_hide)
        changed = (val != self.auto_hide_edge)
        self.auto_hide_edge = val
        if not self.auto_hide_edge and self._edge_hidden:
            self._reveal_from_edge(animate=True)
        elif self.auto_hide_edge and self.is_edge_docked and self.isVisible():
            self._hide_timer.start()
        if changed and emit_signal:
            self.auto_hide_changed.emit(val)

    def set_dock_position(self, pos: str, emit_signal: bool = True, reset_xy: bool = False):
        if pos == "hidden":
            self.enabled_by_user = False
            self._hide_timer.stop()
            self._peek_timer.stop()
            self.hide()
            if emit_signal:
                self.position_changed.emit("hidden")
            return
        clean = pos if pos in ("top", "left", "right", "float") else "top"
        changed = (clean != self.dock_pos) or (not self.enabled_by_user)
        self.enabled_by_user = True
        self.dock_pos = clean
        self._edge_hidden = False
        if reset_xy:
            self._saved_x = -1
            self._saved_y = -1
            self._anchor_cx = -1
            self._anchor_cy = -1
        self._rebuild_contents()
        self._apply_visibility_and_geometry(initial=False)
        if emit_signal:
            if changed:
                self.position_changed.emit(clean)
            self.geometry_saved.emit(clean, self.x(), self.y())

    def set_collapsed(self, collapsed: bool, emit_signal: bool = True):
        val = bool(collapsed)
        if val == self.collapsed:
            return
        self.collapsed = val
        self._edge_hidden = False
        self._rebuild_contents()
        self._apply_visibility_and_geometry(initial=False)
        if emit_signal:
            self.collapsed_changed.emit(val)

    def set_suppressed(self, suppressed: bool):
        self.suppressed = bool(suppressed)
        if self.suppressed:
            self._hide_timer.stop()
            self._peek_timer.stop()
        self._apply_visibility_and_geometry(initial=False)

    def _realign_to_anchor_if_visible(self):
        if not self.isVisible() or self._dragging:
            return
        if self._anchor_cx >= 0 and self._anchor_cy >= 0:
            tx, ty, _avail = self._compute_anchored_pos(tucked=self._edge_hidden)
            self.move(tx, ty)
        self.update()

    def set_hand_state(self, raised: bool):
        self._hand_raised = bool(raised)
        self._rebuild_contents()
        self._realign_to_anchor_if_visible()

    def set_unread_count(self, count: int):
        self._unread_count = max(0, int(count))
        self._rebuild_contents()
        self._realign_to_anchor_if_visible()

    def set_group_unread_count(self, count: int):
        self._group_unread_count = max(0, int(count))
        self._rebuild_contents()
        self._realign_to_anchor_if_visible()

    def set_class_unread_count(self, count: int):
        self._class_unread_count = max(0, int(count))
        self._rebuild_contents()
        self._realign_to_anchor_if_visible()

    def set_group_info(self, group_name: str, group_color: str = "#1D1D1F", free_team_active: bool = False):
        self._group_name = str(group_name or "").strip()
        self._group_color = str(group_color or "#1D1D1F")
        self._free_team_active = bool(free_team_active)
        self._rebuild_contents()
        self._realign_to_anchor_if_visible()

    def set_cast_toggle_state(self, available: bool, viewing: bool):
        avail_b = bool(available)
        view_b = bool(viewing)
        if avail_b == self._cast_available and view_b == self._cast_viewing:
            return
        self._cast_available = avail_b
        self._cast_viewing = view_b
        self._rebuild_contents()
        self._realign_to_anchor_if_visible()

    def _apply_visibility_and_geometry(self, initial: bool = False):
        if self.suppressed or not self.enabled_by_user:
            self.hide()
            return
        self._root_lay.activate()
        sz = self._root_lay.sizeHint()
        if sz.isValid():
            self._target_w, self._target_h = sz.width(), sz.height()
            self.setFixedSize(sz)
        else:
            self.adjustSize()
            self._target_w, self._target_h = self.width(), self.height()
        screen = QGuiApplication.primaryScreen()
        if screen:
            avail = screen.availableGeometry()
            pad = self.SHADOW_PAD
            w, h = self._target_w, self._target_h
            has_saved = (
                not (self._saved_x == -1 and self._saved_y == -1)
                and self._saved_x >= avail.left() - pad
                and self._saved_y >= avail.top() - pad
            )
            if self.dock_pos == "top":
                x = self._saved_x if has_saved else (avail.left() + max(0, (avail.width() - w) // 2))
                x = max(avail.left() - pad + 4, min(avail.right() - w + pad - 4, x))
                y = avail.top() - pad + 4
            elif self.dock_pos == "left":
                x = avail.left() - pad + 4
                y = self._saved_y if has_saved else (avail.top() + max(0, (avail.height() - h) // 2))
                y = max(avail.top() - pad + 4, min(avail.bottom() - h + pad - 4, y))
            elif self.dock_pos == "right":
                x = avail.right() - w + pad - 4
                y = self._saved_y if has_saved else (avail.top() + max(0, (avail.height() - h) // 2))
                y = max(avail.top() - pad + 4, min(avail.bottom() - h + pad - 4, y))
            else:  # float
                x = self._saved_x if has_saved else (avail.left() + max(0, (avail.width() - w) // 2))
                y = self._saved_y if has_saved else (avail.top() + 64)
                x = max(avail.left() - pad + 4, min(avail.right() - w + pad - 4, x))
                y = max(avail.top() - pad + 4, min(avail.bottom() - h + pad - 4, y))
            self._anchor_cx = x + w // 2
            self._anchor_cy = y + h // 2
            self.move(x, y)
        self.show()
        if self.is_edge_docked and self.auto_hide_edge and not self._dragging and not self._hover_active:
            if initial:
                # Show briefly for 1.8s on startup so student sees where it is, then gently tuck into edge!
                QTimer.singleShot(1800, self._try_auto_hide_to_edge)
            else:
                self._hide_timer.start()


class _CmdBridge(QObject):
    cmd_received = Signal(dict)
    notify = Signal(str, str)
    team_action_result = Signal(dict)
    remote_ctrl_mode = Signal(str)
    clip_op = Signal(object)
    update_badge_changed = Signal(bool, str)


def _make_student_tray_icon(base_icon: QIcon, show_red_dot: bool = False) -> QIcon:
    """Return the Student taskbar tray icon, optionally overlaid with a crisp top-right red dot while updating."""
    if not show_red_dot:
        return base_icon
    out = QIcon()
    for sz in (16, 24, 32, 48, 64):
        src = base_icon.pixmap(sz, sz)
        if src.isNull():
            src = QPixmap(sz, sz)
            src.fill(Qt.transparent)
        canvas = QPixmap(sz, sz)
        canvas.fill(Qt.transparent)
        p = QPainter(canvas)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        p.drawPixmap(0, 0, sz, sz, src)
        # Crisp Apple-style red dot with thin white halo at top-right corner so it pops on dark & light taskbars
        r = max(2.8, sz * 0.21)
        halo_w = max(1.0, sz * 0.065)
        cx = sz - r - halo_w * 0.85
        cy = r + halo_w * 0.85
        p.setPen(QPen(QColor("#FFFFFF"), halo_w))
        p.setBrush(QColor("#FF3B30"))
        p.drawEllipse(QPointF(cx, cy), r, r)
        p.end()
        out.addPixmap(canvas)
    return out


class PcmAudioPlayer:
    """Zero-latency (~25ms) PCM HTTP receiver using non-blocking WASAPI callback (supports 48k stereo & 24k mono Wi-Fi)."""

    def __init__(self, url: str, sample_rate: int = 48000, channels: int = 2, max_ms: int = 60, trim_ms: int = 20):
        self.url = url
        self.sample_rate = int(sample_rate)
        self.channels = int(channels)
        self.frame_bytes = self.channels * 2
        self.max_ms = int(max_ms)
        self.trim_ms = int(trim_ms)
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._buf = bytearray()
        self._conn: http.client.HTTPConnection | None = None
        self._thread: threading.Thread | None = None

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
                t.join(timeout=0.3)
            except Exception:
                pass

    def _run(self) -> None:
        parsed = urllib.parse.urlparse(self.url)
        host = parsed.hostname or "192.168.1.0"
        port = parsed.port or 12345
        path = parsed.path or "/live_audio.pcm"
        if parsed.query:
            path += f"?{parsed.query}"

        win_player: WinWaveOutPlayer | None = None
        stream = None
        fb = self.frame_bytes
        sr = self.sample_rate
        ch = self.channels
        chunk_frames = max(120, sr // 50)  # 20ms
        chunk_bytes = chunk_frames * fb
        max_bytes = (sr * fb * self.max_ms // 1000)
        trim_bytes = (sr * fb * self.trim_ms // 1000)

        def _pop_bytes(need: int) -> bytes:
            with self._lock:
                avail = len(self._buf)
                if avail >= need:
                    out = bytes(self._buf[:need])
                    del self._buf[:need]
                    return out
                if avail > 0:
                    out = bytes(self._buf) + (b"\x00" * (need - avail))
                    self._buf.clear()
                    return out
            return b"\x00" * need

        try:
            if IS_WIN:
                # Use native winmm WAVE_MAPPER (zero PortAudio usage!) with jitter pre-buffer
                # (60ms LAN / 80ms Wi-Fi) so concurrent 60FPS video bursts never cause audio underrun crackle/buzz!
                prebuf = 4 if sr <= 24000 else 3
                wp = WinWaveOutPlayer(sample_rate=sr, channels=ch, slot_ms=20, num_slots=12, prebuf_slots=prebuf)
                if wp.open():
                    win_player = wp
            else:
                import sounddevice as sd

                def _sd_cb(outdata, frames, time_info, status):
                    outdata[:] = _pop_bytes(frames * fb)

                stream = sd.RawOutputStream(
                    samplerate=sr,
                    channels=ch,
                    dtype="int16",
                    blocksize=max(120, sr // 100),
                    latency="low",
                    callback=_sd_cb,
                )
                stream.start()

            while not self._stop.is_set():
                conn = None
                try:
                    if IS_WIN and (win_player is None or not win_player.is_open):
                        prebuf = 4 if sr <= 24000 else 3
                        wp = WinWaveOutPlayer(sample_rate=sr, channels=ch, slot_ms=20, num_slots=12, prebuf_slots=prebuf)
                        if wp.open():
                            win_player = wp
                        else:
                            time.sleep(0.35)
                            continue
                    conn = http.client.HTTPConnection(host, port, timeout=5.0)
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
                        time.sleep(0.25)
                        continue
                    residual = b""
                    while not self._stop.is_set():
                        chunk = resp.read(chunk_bytes)
                        if not chunk:
                            break
                        if win_player is not None:
                            if residual:
                                chunk = residual + chunk
                                residual = b""
                            rem = len(chunk) % fb
                            if rem:
                                residual = chunk[-rem:]
                                chunk = chunk[:-rem]
                            if chunk and not win_player.write(chunk, stop_ev=self._stop):
                                win_player.close()
                                win_player = None
                                break
                        else:
                            with self._lock:
                                self._buf.extend(chunk)
                                if len(self._buf) > max_bytes:
                                    drop = ((len(self._buf) - trim_bytes) // fb) * fb
                                    if drop > 0:
                                        del self._buf[:drop]
                except Exception:
                    if not self._stop.is_set():
                        time.sleep(0.25)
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
            if win_player is not None:
                try:
                    win_player.close()
                except Exception:
                    pass
            if stream is not None:
                try:
                    stream.stop()
                    stream.close()
                except Exception:
                    pass


def _detect_is_wifi(ip: str) -> bool:
    """Detect whether the active NIC holding `ip` is a Wi-Fi (802.11) wireless adapter (Windows & macOS)."""
    return detect_is_wifi_os(ip)


def _mpv_vo_args_for_stage(stage: int, use_wifi_mode: bool, is_mac: bool = IS_MAC) -> list[str]:
    """Return progressive mpv decoder/VO fallback flags (Stage 0..4).

    Windows 5-stage ladder ensures playback succeeds on every PC (even with broken GPU drivers
    or Microsoft Basic Display Adapter):
      0: default D3D11 GPU VO + HW decode (d3d11va wired / auto-safe Wi-Fi)
      1: D3D11 GPU VO + software decode (--hwdec=no)
      2: OpenGL GPU VO + software decode (--vo=gpu --gpu-api=opengl)
      3: Legacy Direct3D9 VO + software decode (--vo=direct3d)
      4: Windows built-in WARP software D3D11 (--d3d11-adapter=Microsoft Basic Render Driver)
    """
    st = max(0, min(4, int(stage or 0)))
    if is_mac:
        if st == 0:
            return ["--hwdec=videotoolbox"] if use_wifi_mode else []
        return ["--hwdec=no", "--vo=gpu"]
    if st == 0:
        return ["--hwdec=auto-safe"] if use_wifi_mode else []
    if st == 1:
        return ["--hwdec=no"]
    if st == 2:
        return ["--hwdec=no", "--vo=gpu", "--gpu-api=opengl"]
    if st == 3:
        return ["--hwdec=no", "--vo=direct3d"]
    return [
        "--hwdec=no",
        "--vo=gpu",
        "--gpu-api=d3d11",
        "--d3d11-adapter=Microsoft Basic Render Driver",
    ]


class StudentAgent:
    def __init__(self, app: QApplication):
        self.app = app
        self.cfg = load_config()
        self.channel = max(1, min(32, int(self.cfg.get("channel", 1))))
        self.cfg["channel"] = self.channel
        self.cfg["multicast_ip"] = channel_to_multicast_ip(self.channel)
        self.my_ip = detect_lan_ip()
        self.mac_addr = resolve_mac_via_arp(self.my_ip)
        self.computer_name = os.environ.get("COMPUTERNAME") or socket.gethostname()
        self.student_note: str = str(self.cfg.get("student_note") or "").strip()[:32]
        self.teacher_http = f"http://{self.cfg['teacher_ip']}:{self.cfg['http_port']}"
        save_student_boot_config(self.cfg)
        touch_student_interactive_alive()

        self.casting = False
        self.teacher_casting = False
        self.cast_hidden_by_student = False
        self.cast_locked = False
        self.cast_params: dict = {}
        self.mpv_proc: subprocess.Popen | None = None
        self.pcm_player: PcmAudioPlayer | None = None
        self._guard_proc: subprocess.Popen | None = None
        self.is_laptop: bool = detect_is_laptop_os()
        self.is_wifi: bool = False
        self._power_sched_ver: str = str(self.cfg.get("power_schedules_ver") or "")
        self._local_power_schedules: list[dict] = (
            list(self.cfg.get("local_power_schedules"))
            if isinstance(self.cfg.get("local_power_schedules"), list)
            else []
        )
        self._power_sync_lock = threading.Lock()
        self._force_wifi_stream: bool = False
        self._mpv_safe_mode: bool = False
        self._mpv_fallback_stage: int = 0
        self._mpv_last_err: str = ""
        self._mpv_launch_mono: float = 0.0
        self._mpv_fail_times: collections.deque = collections.deque(maxlen=8)
        self._hb_tick: int = 0
        self._mac_focus_tick: int = 0
        self._mac_power_cancel = threading.Event()
        self._lock_hook_handle = None
        self._lock_hook_proc = None
        self._exclusive_ctrl_active: bool = False
        self._exclusive_ctrl_until: float = 0.0
        self._clip_state_lock = threading.Lock()
        self._clip_sync_active: bool = False
        self._clip_sync_until: float = 0.0
        self._clip_local_seq: int = 0
        self._clip_last_teacher_hash: str = ""
        self._clip_last_teacher_write_ts: float = 0.0
        self._clip_suppress_echo: bool = False
        self._clip_served_files: dict[str, dict[int, Path]] = {}
        self._clip_dl_gen: int = 0
        self._excl_kb_hook_handle = None
        self._excl_kb_hook_proc = None
        self._excl_mouse_hook_handle = None
        self._excl_mouse_hook_proc = None
        self._unlock_dialog_open = False
        self._rev_rc_stop: threading.Event | None = None
        self._submit_dlg: HomeworkSubmitDialog | None = None
        self._poll_dlg: PollVoteDialog | None = None
        self._checkin_dlg: StudentCheckInDialog | None = None
        self._chat_dlg: StudentChatDialog | None = None
        self._group_dlg: StudentGroupDrawDialog | None = None
        self._group_hub_dlg: StudentGroupHubDialog | None = None
        self._team_invite_popups: dict[str, TeamInvitePopup] = {}
        self._settings_dlg: StudentSettingsDialog | None = None
        self._msg_dlgs: list[MessagePopupDialog] = []
        self._recv_dlgs: dict[str, StudentReceiveProgressDialog] = {}
        self.chat_store = ChatHistoryStore("student_chat_history.json")
        self.chat_attach_mgr = ChatAttachmentManager(
            select_default_chat_files_dir(str(self.cfg.get("chat_files_dir") or ""))
        )
        self._unread_chat_count: int = 0
        self._class_unread_count: int = 0
        self._group_unread_count: int = 0
        raw_grp = self.cfg.get("active_group_info")
        self.active_group_info: dict = (
            dict(raw_grp)
            if isinstance(raw_grp, dict) and (raw_grp.get("group_name") or raw_grp.get("mode") == "free_team")
            else {}
        )
        self.hand_raised = False
        self.hand_msg = ""
        self.state_text = "在线"
        self._hb_fail_count = 0
        self._last_cmd_seq = -1
        self._seen_cmd_order: collections.deque = collections.deque(maxlen=256)
        self._seen_cmd_ts: set = set()
        self._cmd_dedup_lock = threading.Lock()
        self._update_in_progress = False
        self._updating_active = False
        self._updating_detail = ""
        self._base_tray_icon: QIcon | None = None

        self.overlay = BlackScreenOverlay()
        self._excl_banner = ExclusiveControlBanner()
        self.bridge = _CmdBridge()
        self.bridge.cmd_received.connect(self._handle_cmd_ui)
        self.bridge.notify.connect(self._show_toast)
        self.bridge.team_action_result.connect(self._on_popup_team_action_result)
        self.bridge.remote_ctrl_mode.connect(self._on_remote_ctrl_mode)
        self.bridge.clip_op.connect(self._handle_clip_op_ui)
        self.bridge.update_badge_changed.connect(self._set_tray_update_badge)
        set_remote_control_mode_callback(lambda m: self.bridge.remote_ctrl_mode.emit(m))
        set_clipboard_sync_callback(self._on_clip_sync_event)
        set_elevate_request_callback(self._trigger_elevate_async)
        self._last_elevate_req_ts: float = 0.0
        try:
            cb_inst = QApplication.clipboard()
            if cb_inst is not None:
                cb_inst.dataChanged.connect(self._on_student_clipboard_changed)
        except Exception:
            pass

        self._ensure_mpv_configs()
        self._build_dock_bar()
        self._build_tray()

        self.remote_srv = RemoteControlServer(
            int(self.cfg.get("remote_ctrl_port", 12346)),
            self.cfg.get("teacher_ip", "192.168.1.0"),
            diag_provider=lambda: {
                "excl_active": bool(self._exclusive_ctrl_active),
                "excl_kb_hook": bool(self._excl_kb_hook_handle),
                "excl_mouse_hook": bool(self._excl_mouse_hook_handle),
                "lock_kb_hook": bool(self._lock_hook_handle),
                "clip_sync_active": bool(self.is_clipboard_sync_allowed()),
                "casting": bool(self.casting),
                "teacher_casting": bool(self.teacher_casting),
                "cast_locked": bool(self.cast_locked),
                "mpv_pid": int(self.mpv_proc.pid) if (self.mpv_proc and self.mpv_proc.poll() is None) else 0,
                "mpv_fallback_stage": int(self._mpv_fallback_stage),
                "mpv_last_err": str(self._mpv_last_err),
            },
            clipboard_handler=self._handle_remote_clipboard_http,
        )
        self.remote_srv.start()

        self.listener = MulticastControlListener(
            self.cfg["multicast_ip"],
            int(self.cfg["ctrl_port"]),
            self.my_ip,
            self._dispatch_cmd,
            channel=self.channel,
        )
        self.listener.start()

        # Global hotkeys: Ctrl+Alt+H (raise hand) & Ctrl+Alt+M (message teacher)
        self._hotkey_filter = None
        if os.name == "nt":
            try:
                hk_map: dict[int, object] = {}
                if user32.RegisterHotKey(None, 1001, 0x0003, 0x48):
                    hk_map[1001] = self._toggle_raise_hand
                if user32.RegisterHotKey(None, 1002, 0x0003, 0x4D):
                    hk_map[1002] = self._open_chat_dialog
                if hk_map:
                    self._hotkey_filter = _GlobalHotkeyFilter(hk_map)
                    self.app.installNativeEventFilter(self._hotkey_filter)
            except Exception:
                pass

        # Heartbeat + thumbnail thread + async Wi-Fi NIC detection
        self._stop = threading.Event()
        threading.Thread(target=self._refresh_wifi_flag, daemon=True).start()
        threading.Thread(target=self._heartbeat_loop, daemon=True).start()
        if getattr(sys, "frozen", False):
            threading.Thread(target=self._ensure_clean_autostart, daemon=True).start()
            self._spawn_or_check_guard()
            self._guard_timer = QTimer()
            self._guard_timer.timeout.connect(self._spawn_or_check_guard)
            self._guard_timer.start(3000)

        # Watchdog for forced fullscreen casting (300ms active foreground + anti-switch enforcement)
        self._wd_timer = QTimer()
        self._wd_timer.timeout.connect(self._cast_watchdog)
        self._wd_timer.start(300)

    def _dispatch_cmd(self, msg: dict):
        ts = msg.get("ts")
        if ts is not None:
            with self._cmd_dedup_lock:
                if ts in self._seen_cmd_ts:
                    return
                if len(self._seen_cmd_order) == self._seen_cmd_order.maxlen:
                    self._seen_cmd_ts.discard(self._seen_cmd_order[0])
                self._seen_cmd_order.append(ts)
                self._seen_cmd_ts.add(ts)
        self.bridge.cmd_received.emit(msg)

    def _ensure_clean_autostart(self):
        try:
            # Always ensure Student logon scheduled task is installed with PT1M repeating watchdog & RestartOnFailure!
            if is_admin():
                register_autostart_task(STUDENT_TASK_NAME, Path(sys.executable), highest=True)
                # On Desktop PCs ONLY (laptops exempt), also register OS-boot SYSTEM pre-logon silent service
                # so the PC connects & shows its live screen to Teacher immediately on power-on!
                register_desktop_boot_task(Path(sys.executable), is_laptop=self.is_laptop)
            else:
                reg, _ = is_autostart_registered(STUDENT_TASK_NAME)
                if not reg:
                    register_autostart_task(STUDENT_TASK_NAME, Path(sys.executable), highest=False)
            remove_legacy_run_key("ClassCastStudent")
        except Exception:
            pass

    def _spawn_or_check_guard(self):
        """Maintain lightweight companion --guard process so killing Student in Task Manager auto-restarts in ~1.2s."""
        if not getattr(sys, "frozen", False) or is_student_maintenance_active():
            return
        try:
            if self._guard_proc is not None and self._guard_proc.poll() is None:
                return
            cf = (subprocess.CREATE_NO_WINDOW | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)) if IS_WIN else 0
            self._guard_proc = subprocess.Popen(
                [sys.executable, "--guard", str(os.getpid())],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=cf,
            )
        except Exception:
            pass

    def _ensure_mpv_configs(self):
        base = _get_mpv_conf_root()
        (base / "mpv_free" / "scripts").mkdir(parents=True, exist_ok=True)
        (base / "mpv_locked" / "scripts").mkdir(parents=True, exist_ok=True)

        if IS_MAC:
            hw_block = (
                "hwdec=videotoolbox\n"
                "vo=gpu\n"
                "gpu-api=auto\n"
                "macos-fs-animation-duration=0\n"
            )
        else:
            hw_block = (
                "hwdec=d3d11va\n"
                "vo=gpu\n"
                "gpu-api=d3d11\n"
                "d3d11-sync-interval=0\n"
                "swapchain-depth=1\n"
            )
        common_conf = (
            "profile=low-latency\n"
            "untimed=yes\n"
            "cache=no\n"
            "cache-pause=no\n"
            "stream-buffer-size=16KiB\n"
            "demuxer-lavf-o=probesize=16384,analyzeduration=0,fflags=+nobuffer+discardcorrupt,flags=+low_delay,max_delay=0\n"
            "demuxer-max-bytes=256KiB\n"
            "demuxer-max-back-bytes=0\n"
            "demuxer-readahead-secs=0\n"
            "audio-buffer=0.02\n"
            "vd-lavc-threads=1\n"
            "vd-lavc-fast=yes\n"
            "vd-lavc-o=flags=+low_delay\n"
            + hw_block
            + "video-sync=desync\n"
            + "framedrop=vo\n"
            + "osc=no\n"
            + "osd-level=1\n"
            + "keep-open=no\n"
        )
        # Anti-drift live-edge catch-up Lua script: works on non-seekable HTTP-TS streams by monitoring
        # BOTH demuxer-cache-duration AND demuxer-cache-state.fw-bytes, preventing 59.94Hz vs 60Hz clock drift!
        catchup_lua = (
            "local last_speed = 1.0\n"
            "local high_ticks = 0\n"
            "local function set_spd(s)\n"
            "    if last_speed ~= s then\n"
            "        mp.set_property_number('speed', s)\n"
            "        last_speed = s\n"
            "    end\n"
            "end\n"
            "mp.add_periodic_timer(0.15, function()\n"
            "    local dur = mp.get_property_number('demuxer-cache-duration') or 0\n"
            "    local st = mp.get_property_native('demuxer-cache-state')\n"
            "    local fw = (st and st['fw-bytes']) or 0\n"
            "    -- Severe lag (>0.9s or >350KB backed up for >1.2s): instant live-edge reconnect!\n"
            "    if dur > 0.90 or fw > 360000 then\n"
            "        high_ticks = high_ticks + 1\n"
            "        if high_ticks >= 8 then\n"
            "            high_ticks = 0\n"
            "            set_spd(1.0)\n"
            "            local path = mp.get_property('path')\n"
            "            if path and path ~= '' then\n"
            "                mp.commandv('loadfile', path, 'replace')\n"
            "            end\n"
            "            return\n"
            "        end\n"
            "        set_spd(1.35)\n"
            "    elseif dur > 0.20 or fw > 130000 then\n"
            "        high_ticks = 0\n"
            "        set_spd(1.20)\n"
            "    elseif dur > 0.08 or fw > 55000 then\n"
            "        high_ticks = 0\n"
            "        set_spd(1.06)\n"
            "    else\n"
            "        high_ticks = 0\n"
            "        set_spd(1.0)\n"
            "    end\n"
            "end)\n"
        )
        (base / "mpv_free" / "scripts" / "live_catchup.lua").write_text(catchup_lua, encoding="utf-8")
        (base / "mpv_locked" / "scripts" / "live_catchup.lua").write_text(catchup_lua, encoding="utf-8")
        # Small/free window config: opens as a clean resizable 960x540 floating window, NOT fullscreen!
        (base / "mpv_free" / "mpv.conf").write_text(
            common_conf
            + "title=教师高清投屏 (小窗模式 · 可自由拖动缩放 · 双击全屏)\n"
            + "fs=no\n"
            + "border=yes\n"
            + "ontop=yes\n"
            + "autofit=55%x55%\n"
            + "geometry=95%:90%\n"
            + "cursor-autohide=no\n",
            encoding="utf-8",
        )
        (base / "mpv_free" / "input.conf").write_text(
            "ESC set fullscreen no\n"
            "MBTN_LEFT_DBL cycle fullscreen\n"
            "f cycle fullscreen\n"
            "t cycle ontop\n"
            "m cycle mute\n"
            "SPACE ignore\n"
            "p ignore\n"
            "q ignore\n"
            "Q ignore\n",
            encoding="utf-8",
        )

        # Locked config: true forced fullscreen, borderless, disables ALL mpv user controls
        (base / "mpv_locked" / "mpv.conf").write_text(
            common_conf
            + "title=教师高清投屏 (强制全屏防切屏模式)\n"
            + "fs=yes\n"
            + "ontop=yes\n"
            + "border=no\n"
            + "no-input-default-bindings=yes\n"
            + "cursor-autohide=1000\n",
            encoding="utf-8",
        )
        (base / "mpv_locked" / "input.conf").write_text(
            "ESC ignore\n"
            "q ignore\n"
            "Q ignore\n"
            "Ctrl+q ignore\n"
            "Alt+F4 ignore\n"
            "f ignore\n"
            "SPACE ignore\n"
            "MBTN_LEFT_DBL ignore\n",
            encoding="utf-8",
        )

    def _build_dock_bar(self):
        dock_enabled = bool(self.cfg.get("student_dock_enabled", True))
        dock_auto_hide = bool(self.cfg.get("student_dock_auto_hide", True))
        dock_pos = str(self.cfg.get("student_dock_pos") or "top")
        if dock_pos == "hidden":
            dock_enabled = False
            dock_pos = "top"
        collapsed = bool(self.cfg.get("student_dock_collapsed", False))
        sx = int(self.cfg.get("student_dock_x", -1))
        sy = int(self.cfg.get("student_dock_y", -1))
        self.dock_bar = StudentEdgeDockBar(
            position=dock_pos,
            collapsed=collapsed,
            enabled=dock_enabled,
            auto_hide=dock_auto_hide,
            saved_x=sx,
            saved_y=sy,
        )
        self.dock_bar.hand_clicked.connect(self._toggle_raise_hand)
        self.dock_bar.class_chat_clicked.connect(lambda: self._show_my_group_info(initial_tab=0, initial_conv="class"))
        self.dock_bar.chat_clicked.connect(self._open_chat_dialog)
        self.dock_bar.homework_clicked.connect(self._open_submit_box_manual)
        self.dock_bar.group_clicked.connect(self._show_my_group_info)
        self.dock_bar.cast_toggle_clicked.connect(self._toggle_student_cast_view)
        self.dock_bar.note_clicked.connect(self._prompt_student_note)
        self.dock_bar.settings_clicked.connect(self._open_student_settings)
        self.dock_bar.position_changed.connect(self._on_dock_pos_changed)
        self.dock_bar.collapsed_changed.connect(self._on_dock_collapsed_changed)
        self.dock_bar.auto_hide_changed.connect(self._on_dock_auto_hide_changed)
        self.dock_bar.geometry_saved.connect(self._on_dock_geometry_saved)
        self.dock_bar.channel_clicked.connect(self._switch_channel_ui)
        if self.active_group_info.get("group_name") or self.active_group_info.get("mode") == "free_team":
            self.dock_bar.set_group_info(
                str(self.active_group_info.get("group_name", "")),
                str(self.active_group_info.get("group_color", "#1D1D1F")),
                free_team_active=(self.active_group_info.get("mode") == "free_team"),
            )

    def _save_student_group_info(self, info: dict):
        if info and (info.get("group_name") or info.get("mode") == "free_team"):
            self.active_group_info = {
                "session_id": str(info.get("session_id") or self.active_group_info.get("session_id") or ""),
                "group_index": int(info.get("group_index", -1)),
                "group_name": str(info.get("group_name") or ""),
                "group_color": str(info.get("group_color") or "#18181B"),
                "members": list(info.get("members") or []),
                "mode": str(info.get("mode") or self.active_group_info.get("mode") or "teacher_auto"),
            }
            self.cfg["active_group_info"] = dict(self.active_group_info)
            save_config(self.cfg)
            if getattr(self, "dock_bar", None) is not None:
                self.dock_bar.set_group_info(
                    self.active_group_info["group_name"],
                    self.active_group_info["group_color"],
                    free_team_active=(self.active_group_info.get("mode") == "free_team"),
                )
        else:
            self.active_group_info = {}
            self._group_unread_count = 0
            self.cfg["active_group_info"] = {}
            save_config(self.cfg)
            if getattr(self, "dock_bar", None) is not None:
                self.dock_bar.set_group_unread_count(0)
                self.dock_bar.set_group_info("", "", free_team_active=False)

    def _show_my_group_info(self, initial_tab: int | None = None, initial_conv: str | None = None):
        self._demote_mpv_topmost()
        self._group_unread_count = 0
        self._class_unread_count = 0
        if getattr(self, "dock_bar", None) is not None:
            self.dock_bar.set_group_unread_count(0)
            self.dock_bar.set_class_unread_count(0)
        if initial_conv == "class":
            tab_idx = 0
            conv = "class"
        else:
            tab_idx = initial_tab if initial_tab is not None else (0 if self.active_group_info.get("group_name") else 1)
            conv = initial_conv or ("group" if self.active_group_info.get("group_name") else "class")
        if self._group_hub_dlg is not None and self._group_hub_dlg.isVisible():
            if initial_tab is not None or initial_conv == "class":
                self._group_hub_dlg.tabs.setCurrentIndex(tab_idx)
            if initial_conv:
                self._group_hub_dlg.select_conversation(conv)
            self._group_hub_dlg.refresh_async()
            _bring_dialog_to_front(self._group_hub_dlg)
            return
        dlg = StudentGroupHubDialog(
            get_teacher_http=lambda: self.teacher_http,
            student_name=self.computer_name,
            student_ip=self.my_ip,
            student_mac=self.mac_addr,
            on_group_synced=self._save_student_group_info,
            initial_tab=tab_idx,
            get_student_note=lambda: self.student_note,
            on_edit_note=self._prompt_student_note,
            attach_mgr=self.chat_attach_mgr,
            initial_conv=conv,
        )
        self._group_hub_dlg = dlg
        dlg.finished.connect(lambda _res, _d=dlg: setattr(self, "_group_hub_dlg", None) if self._group_hub_dlg is _d else None)
        _bring_dialog_to_front(dlg)

    def _show_team_invite_popup(self, invite_id: str, from_name: str, from_group_name: str = ""):
        if not invite_id or invite_id in self._team_invite_popups:
            return
        pop = TeamInvitePopup(invite_id, from_name, from_group_name)
        pop.responded.connect(self._respond_team_invite_from_popup)
        pop.open_hub_requested.connect(lambda: self._show_my_group_info(initial_tab=1))
        pop.dismissed.connect(lambda iid: self._team_invite_popups.pop(iid, None))
        self._team_invite_popups[invite_id] = pop
        screen = QGuiApplication.primaryScreen()
        if screen:
            avail = screen.availableGeometry()
            idx = max(0, len(self._team_invite_popups) - 1)
            x = avail.right() - pop.width() - 10
            y = avail.bottom() - pop.height() - 10 - idx * (pop.height() + 6)
            pop.move(max(avail.left() + 8, x), max(avail.top() + 8, y))
        pop.show()
        pop.raise_()

    def _respond_team_invite_from_popup(self, invite_id: str, accept: bool):
        url = f"{self.teacher_http}/api/group_team_action"
        payload = {
            "ip": self.my_ip,
            "mac": self.mac_addr,
            "name": self.computer_name,
            "student_note": self.student_note,
            "action": "respond",
            "invite_id": invite_id,
            "accept": bool(accept),
        }

        def _worker():
            try:
                raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                req = urllib.request.Request(url, data=raw, headers={"Content-Type": "application/json"}, method="POST")
                with urllib.request.urlopen(req, timeout=5.0) as resp:
                    res = json.loads(resp.read().decode("utf-8"))
                if isinstance(res, dict):
                    self.bridge.team_action_result.emit(res)
                if res.get("ok") and accept:
                    gn = str(res.get("group_name") or "")
                    self.bridge.notify.emit("组队成功", f"你已成功加入【{gn}】，可在顶部快捷栏与队友聊天！")
                elif not res.get("ok") and res.get("error"):
                    self.bridge.notify.emit("组队提示", str(res.get("error")))
            except Exception:
                pass

        threading.Thread(target=_worker, daemon=True).start()

    def _on_popup_team_action_result(self, res: dict):
        st = res.get("state")
        if isinstance(st, dict) and st.get("active"):
            my_gi = int(st.get("my_group_index", -1))
            if my_gi >= 0 and st.get("my_group_name"):
                self._save_student_group_info({
                    "session_id": str(st.get("session_id") or ""),
                    "group_index": my_gi,
                    "group_name": str(st.get("my_group_name") or ""),
                    "group_color": "#18181B",
                    "members": list(st.get("my_members") or []),
                    "mode": str(st.get("mode") or "free_team"),
                })
            if self._group_hub_dlg is not None and self._group_hub_dlg.isVisible():
                self._group_hub_dlg._last_groups_fp = ""
                self._group_hub_dlg._apply_state(st)

    def _on_dock_pos_changed(self, pos: str):
        if pos == "hidden":
            self.cfg["student_dock_enabled"] = False
        else:
            self.cfg["student_dock_enabled"] = True
            self.cfg["student_dock_pos"] = pos
        save_config(self.cfg)
        self._refresh_dock_tray_checks()

    def _on_dock_geometry_saved(self, pos: str, x: int, y: int):
        self.cfg["student_dock_pos"] = pos
        self.cfg["student_dock_x"] = int(x)
        self.cfg["student_dock_y"] = int(y)
        save_config(self.cfg)
        self._refresh_dock_tray_checks()

    def _on_dock_collapsed_changed(self, collapsed: bool):
        self.cfg["student_dock_collapsed"] = bool(collapsed)
        save_config(self.cfg)

    def _on_dock_auto_hide_changed(self, auto_hide: bool):
        self.cfg["student_dock_auto_hide"] = bool(auto_hide)
        save_config(self.cfg)

    def _toggle_dock_from_tray(self, checked: bool):
        self.cfg["student_dock_enabled"] = bool(checked)
        save_config(self.cfg)
        self.dock_bar.set_enabled_by_user(bool(checked))
        self._refresh_dock_tray_checks()

    def _set_dock_pos_from_tray(self, pos: str):
        if pos == "hidden":
            self._toggle_dock_from_tray(False)
            return
        self.cfg["student_dock_enabled"] = True
        self.cfg["student_dock_pos"] = pos
        self.cfg["student_dock_x"] = -1
        self.cfg["student_dock_y"] = -1
        save_config(self.cfg)
        self.dock_bar.set_dock_position(pos, emit_signal=False, reset_xy=True)
        self._refresh_dock_tray_checks()

    def _apply_student_note(self, note: str):
        clean = str(note or "").strip()[:32]
        if clean == self.student_note:
            return
        self.student_note = clean
        self.cfg["student_note"] = clean
        save_config(self.cfg)
        save_student_boot_config(self.cfg)
        self._refresh_tray_labels()
        if self._group_hub_dlg is not None and self._group_hub_dlg.isVisible():
            self._group_hub_dlg.sync_note_button()
            QTimer.singleShot(250, self._group_hub_dlg.refresh_async)
        threading.Thread(target=self._push_heartbeat_soon, args=(0.05,), daemon=True).start()

    def _prompt_student_note(self):
        self._demote_mpv_topmost()
        new_note, ok = QInputDialog.getText(
            None,
            "设置我的设备备注",
            f"当前设备名：{self.computer_name}\n设置你的姓名或设备备注（老师和同学们都能看到，方便组队与发消息；留空恢复原设备名）：",
            text=self.student_note,
        )
        if not ok:
            return
        clean = new_note.strip()[:32]
        self._apply_student_note(clean)
        if clean:
            self._show_toast("设备备注已更新", f"你的设备备注已设为「{clean}」，已同步给老师和同学。")
        else:
            self._show_toast("设备备注已清空", f"已恢复使用默认计算机名：{self.computer_name}")

    def _apply_chat_files_dir(self, custom_dir: str):
        clean = str(custom_dir or "").strip()
        self.cfg["chat_files_dir"] = clean
        save_config(self.cfg)
        resolved = select_default_chat_files_dir(clean)
        self.chat_attach_mgr.set_root_dir(resolved)
        if self._group_hub_dlg is not None and self._group_hub_dlg.isVisible():
            self._group_hub_dlg.sync_recv_dir_label()

    def _open_student_settings(self):
        self._demote_mpv_topmost()

        def _apply(enabled: bool, auto_hide: bool, pos: str, channel: int):
            pos_changed = (pos != str(self.cfg.get("student_dock_pos") or "top"))
            self.cfg["student_dock_enabled"] = bool(enabled)
            self.cfg["student_dock_auto_hide"] = bool(auto_hide)
            self.cfg["student_dock_pos"] = pos
            if pos_changed:
                self.cfg["student_dock_x"] = -1
                self.cfg["student_dock_y"] = -1
            save_config(self.cfg)
            self.dock_bar.set_auto_hide(bool(auto_hide), emit_signal=False)
            if enabled:
                self.dock_bar.set_dock_position(pos, emit_signal=False, reset_xy=pos_changed)
            else:
                self.dock_bar.set_enabled_by_user(False)
            if channel != self.channel:
                self._apply_channel(channel)
            self._refresh_dock_tray_checks()

        dlg = StudentSettingsDialog(
            self.cfg,
            _apply,
            on_note_changed=self._apply_student_note,
            on_chat_dir_changed=self._apply_chat_files_dir,
        )
        self._settings_dlg = dlg
        dlg.finished.connect(lambda _res, _d=dlg: setattr(self, "_settings_dlg", None) if self._settings_dlg is _d else None)
        _bring_dialog_to_front(dlg)
        dlg.exec()

    def _refresh_dock_tray_checks(self):
        enabled = bool(self.cfg.get("student_dock_enabled", True)) and self.cfg.get("student_dock_pos") != "hidden"
        cur = str(self.cfg.get("student_dock_pos") or "top")
        if hasattr(self, "act_dock_toggle"):
            self.act_dock_toggle.blockSignals(True)
            self.act_dock_toggle.setChecked(enabled)
            self.act_dock_toggle.blockSignals(False)
        for key, act in getattr(self, "_dock_pos_actions", {}).items():
            act.setChecked((key == "hidden" and not enabled) or (enabled and key == cur))

    def _open_submit_box_manual(self):
        upload_url = f"{self.teacher_http}/api/upload"
        self._demote_mpv_topmost()
        if self._submit_dlg is not None and self._submit_dlg.isVisible():
            self._submit_dlg.upload_url = upload_url
            _bring_dialog_to_front(self._submit_dlg)
            return
        dlg = HomeworkSubmitDialog(upload_url, self.student_note or self.computer_name)
        self._submit_dlg = dlg
        dlg.finished.connect(lambda _res, _d=dlg: setattr(self, "_submit_dlg", None) if self._submit_dlg is _d else None)
        _bring_dialog_to_front(dlg)

    def _open_chat_dialog(self):
        self._demote_mpv_topmost()
        self._unread_chat_count = 0
        if hasattr(self, "dock_bar") and self.dock_bar is not None:
            self.dock_bar.set_unread_count(0)
        if self._chat_dlg is not None and self._chat_dlg.isVisible():
            self._chat_dlg.reload_messages()
            _bring_dialog_to_front(self._chat_dlg)
            self._chat_dlg.ed_input.setFocus()
            return
        dlg = StudentChatDialog(
            lambda: self.teacher_http,
            self.computer_name,
            self.my_ip,
            self.mac_addr,
            self.chat_store,
            get_student_note=lambda: self.student_note,
        )
        self._chat_dlg = dlg
        dlg.finished.connect(lambda _res, _d=dlg: setattr(self, "_chat_dlg", None) if self._chat_dlg is _d else None)
        _bring_dialog_to_front(dlg)
        dlg.ed_input.setFocus()

    def _build_tray(self):
        self.tray = QSystemTrayIcon(self.app)
        ico_path = get_app_icon_path("student.ico")
        icon = QIcon(str(ico_path)) if ico_path.exists() else self.app.style().standardIcon(self.app.style().StandardPixmap.SP_DesktopIcon)
        self._base_tray_icon = icon
        self.tray.setIcon(_make_student_tray_icon(icon, show_red_dot=bool(getattr(self, "_updating_active", False))))
        priv_txt = "管理员高权限" if is_admin() else "标准权限"
        self.tray.setToolTip(
            f"ClassCast Pro 学生端 {APP_VERSION} [频道 {self.channel}]\n"
            f"{self.computer_name} ({self.my_ip} · {priv_txt})\n双击图标或按 Ctrl+Alt+H 举手 / Ctrl+Alt+M 发消息"
        )
        menu = QMenu()
        self.act_cast_toggle = QAction("关闭老师投屏", self.app)
        self.act_cast_toggle.setVisible(False)
        self.act_cast_toggle.triggered.connect(self._toggle_student_cast_view)
        menu.addAction(self.act_cast_toggle)

        self.act_hand = QAction("✋ 举手提问 (Ctrl+Alt+H)", self.app)
        self.act_hand.triggered.connect(self._toggle_raise_hand)
        menu.addAction(self.act_hand)

        self.act_chat = QAction("💬 给老师发消息 (Ctrl+Alt+M)", self.app)
        self.act_chat.triggered.connect(self._open_chat_dialog)
        menu.addAction(self.act_chat)

        self.act_hw = QAction("📤 提交作业...", self.app)
        self.act_hw.triggered.connect(self._open_submit_box_manual)
        menu.addAction(self.act_hw)

        self.act_group = QAction("👥 班级聊天与小组互动...", self.app)
        self.act_group.triggered.connect(lambda: self._show_my_group_info(initial_tab=0, initial_conv="class"))
        menu.addAction(self.act_group)

        self.act_note = QAction("🏷️ 设置我的设备备注...", self.app)
        self.act_note.triggered.connect(self._prompt_student_note)
        menu.addAction(self.act_note)

        self.act_dock_toggle = QAction("显示桌面悬浮快捷栏", self.app)
        self.act_dock_toggle.setCheckable(True)
        self.act_dock_toggle.triggered.connect(self._toggle_dock_from_tray)
        menu.addAction(self.act_dock_toggle)

        dock_menu = menu.addMenu("悬浮快捷栏位置")
        self._dock_pos_actions: dict[str, QAction] = {}
        for key, lbl in (
            ("top", "吸附顶部"),
            ("left", "吸附左侧"),
            ("right", "吸附右侧"),
            ("float", "自由居中悬浮"),
            ("hidden", "关闭悬浮栏（仅托盘）"),
        ):
            act = QAction(lbl, self.app)
            act.setCheckable(True)
            act.triggered.connect(lambda _=False, p=key: self._set_dock_pos_from_tray(p))
            dock_menu.addAction(act)
            self._dock_pos_actions[key] = act
        self._refresh_dock_tray_checks()

        self.act_settings = QAction("学生端设置...", self.app)
        self.act_settings.triggered.connect(self._open_student_settings)
        menu.addAction(self.act_settings)

        self.act_channel = QAction(f"切换班级频道 (当前：频道 {self.channel})", self.app)
        self.act_channel.triggered.connect(self._switch_channel_ui)
        menu.addAction(self.act_channel)

        if IS_WIN and not is_admin():
            self.act_elevate = QAction("以管理员权限运行 (支持远程控制安装界面)", self.app)
            self.act_elevate.triggered.connect(self._trigger_elevate_async)
            menu.addAction(self.act_elevate)

        menu.addSeparator()
        act_info = QAction(f"本机: {self.computer_name} ({self.my_ip})", self.app)
        act_info.setEnabled(False)
        act_ver = QAction(f"版本: {APP_VERSION} ({priv_txt})", self.app)
        act_ver.setEnabled(False)
        menu.addAction(act_info)
        menu.addAction(act_ver)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(
            lambda r: self._toggle_raise_hand() if r == QSystemTrayIcon.DoubleClick else None
        )
        self.tray.show()

    def _set_tray_update_badge(self, active: bool, detail: str = ""):
        """Show/hide a small red dot on the bottom-right taskbar tray icon during silent updates (zero popups)."""
        self._updating_active = bool(active)
        self._updating_detail = str(detail or "").strip()
        if hasattr(self, "tray") and self.tray is not None:
            base = getattr(self, "_base_tray_icon", None)
            if base is None:
                base = self.tray.icon()
                self._base_tray_icon = base
            self.tray.setIcon(_make_student_tray_icon(base, show_red_dot=self._updating_active))
        if hasattr(self, "act_hand") and hasattr(self, "act_channel"):
            try:
                self._refresh_tray_labels()
            except Exception:
                pass

    def _refresh_tray_labels(self):
        priv_txt = "管理员高权限" if is_admin() else "标准权限"
        hand_tag = " [✋ 已举手]" if self.hand_raised else ""
        upd_line = f"\n{self._updating_detail}" if (getattr(self, "_updating_active", False) and getattr(self, "_updating_detail", "")) else ""
        self.act_hand.setText("✋ 取消举手（已举手）" if self.hand_raised else "✋ 举手提问 (Ctrl+Alt+H)")
        self.act_channel.setText(f"📡 切换班级频道 (当前：频道 {self.channel})")
        note_tag = f"（备注：{self.student_note}）" if self.student_note else ""
        self.tray.setToolTip(
            f"ClassCast Pro 学生端 {APP_VERSION} [频道 {self.channel}]{hand_tag}\n"
            f"{self.computer_name}{note_tag} ({self.my_ip} · {priv_txt}){upd_line}\n双击图标或按 Ctrl+Alt+H 举手 / Ctrl+Alt+M 发消息"
        )
        if hasattr(self, "act_cast_toggle"):
            can_toggle = bool(self.teacher_casting and not self.cast_locked)
            self.act_cast_toggle.setVisible(can_toggle)
            self.act_cast_toggle.setText("关闭老师投屏" if self.casting else "重新开启老师投屏")
        if hasattr(self, "dock_bar") and self.dock_bar is not None:
            self.dock_bar.set_hand_state(self.hand_raised)
            self.dock_bar.set_cast_toggle_state(
                available=bool(self.teacher_casting and not self.cast_locked),
                viewing=bool(self.casting),
            )

    def _toggle_student_cast_view(self):
        """Allow student to close or re-open Teacher's live broadcast window anytime (when not forced-fullscreen locked)."""
        if not self.teacher_casting or self.cast_locked:
            return
        if self.casting:
            self.cast_hidden_by_student = True
            self.casting = False
            self._kill_mpv()
            self.state_text = "在线(已关投屏)"
            self._refresh_tray_labels()
            threading.Thread(target=self._push_heartbeat_soon, args=(0.1,), daemon=True).start()
        else:
            self.cast_hidden_by_student = False
            self.casting = True
            self._mpv_fail_times.clear()
            self.state_text = "收看投屏(小窗)"
            self._launch_mpv()
            self._refresh_tray_labels()
            threading.Thread(target=self._push_heartbeat_soon, args=(0.2,), daemon=True).start()

    def _toggle_raise_hand(self):
        if self.hand_raised:
            self.hand_raised = False
            self.hand_msg = ""
            self._refresh_tray_labels()
            threading.Thread(target=self._push_heartbeat_soon, args=(0.05,), daemon=True).start()
            self._show_toast("已取消举手", "您的举手状态已取消。")
            return
        text, ok = QInputDialog.getText(
            None,
            "✋ 举手提问",
            "向老师举手求助！可简短输入您的问题（也可直接留空点确定）：",
        )
        if not ok:
            return
        self.hand_raised = True
        self.hand_msg = text.strip()
        self._refresh_tray_labels()
        threading.Thread(target=self._push_heartbeat_soon, args=(0.05,), daemon=True).start()
        self._show_toast("✋ 已举手通知老师", "老师端已置顶高亮提示您的举手，请稍候。")

    def _switch_channel_ui(self):
        ch, ok = QInputDialog.getInt(
            None,
            "📡 切换班级频道",
            "请选择本教室频道编号（1 ~ 32，需与教师端频道一致）：",
            self.channel,
            1,
            32,
            1,
        )
        if ok and ch != self.channel:
            self._apply_channel(ch)
            self._show_toast("频道已切换", f"已切换至【频道 {ch}】。")

    def _apply_channel(self, new_ch: int):
        new_ch = max(1, min(32, int(new_ch)))
        if new_ch == self.channel:
            return
        # Cleanly exit any active cast or black-screen lock from the old channel before switching
        self.teacher_casting = False
        self.cast_hidden_by_student = False
        self.casting = False
        self.cast_locked = False
        try:
            self._uninstall_cast_lock_hook()
        except Exception:
            pass
        try:
            self._kill_mpv()
        except Exception:
            pass
        if getattr(self, "overlay", None) is not None:
            try:
                self.overlay.hide()
            except Exception:
                pass
        if getattr(self, "dock_bar", None) is not None:
            try:
                self.dock_bar.set_suppressed(False)
                self.dock_bar.set_cast_toggle_state(False, False)
            except Exception:
                pass
        self.state_text = "在线"
        self.channel = new_ch
        self.cfg["channel"] = new_ch
        self.cfg["multicast_ip"] = channel_to_multicast_ip(new_ch)
        save_config(self.cfg)
        save_student_boot_config(self.cfg)
        self._last_cmd_seq = -1
        self.listener.switch_channel(new_ch)
        self._refresh_tray_labels()
        threading.Thread(target=self._push_heartbeat_soon, args=(0.2,), daemon=True).start()

    def _show_toast(self, title: str, msg: str):
        self.tray.showMessage(title, msg, QSystemTrayIcon.Information, 3000)

    def _has_interactive_dialog(self) -> bool:
        """Return True while any student-interactive popup (homework submit, poll, chat, message, file recv) is open."""
        if self._submit_dlg is not None and self._submit_dlg.isVisible():
            return True
        if self._poll_dlg is not None and self._poll_dlg.isVisible():
            return True
        if getattr(self, "_checkin_dlg", None) is not None and self._checkin_dlg.isVisible():
            return True
        if getattr(self, "_chat_dlg", None) is not None and self._chat_dlg.isVisible():
            return True
        if getattr(self, "_group_dlg", None) is not None and self._group_dlg.isVisible():
            return True
        if getattr(self, "_group_hub_dlg", None) is not None and self._group_hub_dlg.isVisible():
            return True
        if getattr(self, "_settings_dlg", None) is not None and self._settings_dlg.isVisible():
            return True
        if any(d.isVisible() for d in self._msg_dlgs):
            return True
        if any(d.isVisible() for d in self._recv_dlgs.values()):
            return True
        return False

    def _demote_mpv_topmost(self) -> None:
        """Temporarily drop mpv's HWND_TOPMOST flag so student popups & native QFileDialog stay 100% clickable."""
        if IS_WIN and user32 is not None and self.mpv_proc and self.mpv_proc.poll() is None:
            try:
                hwnd = _find_window_by_pid(self.mpv_proc.pid)
                if hwnd:
                    user32.SetWindowPos(hwnd, HWND_NOTOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
            except Exception:
                pass

    def _install_cast_lock_hook(self):
        if os.name != "nt" or self._lock_hook_handle is not None:
            return
        try:
            def _cb(nCode, wParam, lParam):
                if (
                    nCode == 0
                    and self.casting
                    and self.cast_locked
                    and not self._unlock_dialog_open
                    and not self._has_interactive_dialog()
                ):
                    try:
                        kb = ctypes.cast(lParam, ctypes.POINTER(_KBDLLHOOKSTRUCT)).contents
                        vk = int(kb.vkCode)
                        alt_down = bool(kb.flags & LLKHF_ALTDOWN)
                        ctrl_down = bool(user32.GetAsyncKeyState(0x11) & 0x8000)
                        shift_down = bool(user32.GetAsyncKeyState(0x10) & 0x8000)

                        # Teacher emergency unlock combo: Ctrl+Alt+Shift+U
                        if wParam in (WM_KEYDOWN, WM_SYSKEYDOWN) and vk == 0x55 and ctrl_down and alt_down and shift_down:
                            QTimer.singleShot(0, self._prompt_emergency_unlock)
                            return 1

                        # Block Win keys, Alt+Tab, Alt+Esc, Alt+F4, Ctrl+Esc, F11/Escape while locked!
                        if vk in (0x5B, 0x5C):  # LWin / RWin
                            return 1
                        if alt_down and vk in (0x09, 0x1B, 0x73, 0x20):  # Alt+Tab, Alt+Esc, Alt+F4, Alt+Space
                            return 1
                        if ctrl_down and vk == 0x1B:  # Ctrl+Esc (Start menu)
                            return 1
                    except Exception:
                        pass
                return user32.CallNextHookEx(None, nCode, wParam, lParam)

            if self._lock_hook_proc is None:
                self._lock_hook_proc = _HOOKPROC(_cb)
            self._lock_hook_handle = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._lock_hook_proc, None, 0)
        except Exception:
            self._lock_hook_handle = None

    def _uninstall_cast_lock_hook(self):
        if self._lock_hook_handle:
            h = self._lock_hook_handle
            self._lock_hook_handle = None
            try:
                user32.UnhookWindowsHookEx(h)
            except Exception:
                pass
            # Retain self._lock_hook_proc forever (never GC a ctypes HOOKPROC once handed to Windows!)

    def _on_remote_ctrl_mode(self, mode: str):
        m = str(mode or "shared").strip().lower()
        if m == "exclusive":
            self._exclusive_ctrl_until = time.monotonic() + 5.5
            if not self._exclusive_ctrl_active:
                self._set_exclusive_control(True)
        else:
            if self._exclusive_ctrl_active:
                self._set_exclusive_control(False)
            if m in ("view", "none"):
                self._set_clipboard_lease(False, m)

    def is_clipboard_sync_allowed(self) -> bool:
        """仅在教师处于主动控屏（共同操作 / 全权控制）且未过期租约期内返回 True。"""
        lock = getattr(self, "_clip_state_lock", None)
        if lock is None:
            return False
        with lock:
            if not getattr(self, "_clip_sync_active", False):
                return False
            if time.monotonic() > getattr(self, "_clip_sync_until", 0.0):
                self._clip_sync_active = False
                self._clip_sync_until = 0.0
                return False
            return True

    def _set_clipboard_lease(self, enabled: bool, mode: str = "", ttl: float = CLIP_LEASE_TTL_SEC) -> None:
        lock = getattr(self, "_clip_state_lock", None)
        if lock is None:
            return
        m = str(mode or "").strip().lower()
        try:
            ttl_s = max(1.0, min(float(ttl or CLIP_LEASE_TTL_SEC), CLIP_LEASE_TTL_SEC))
        except Exception:
            ttl_s = CLIP_LEASE_TTL_SEC
        with lock:
            if enabled and m in ("shared", "exclusive"):
                self._clip_sync_active = True
                self._clip_sync_until = time.monotonic() + ttl_s
            else:
                self._clip_sync_active = False
                self._clip_sync_until = 0.0
                if hasattr(self, "_clip_served_files"):
                    self._clip_served_files.clear()
                self._clip_dl_gen = int(getattr(self, "_clip_dl_gen", 0)) + 1

    def _receive_teacher_clip_files_async(self, norm: dict) -> None:
        dl_base = str(norm.get("download_base") or "").strip()
        tok = str(norm.get("token") or "").strip()
        if not dl_base or not tok or not self.is_clipboard_sync_allowed():
            return
        with self._clip_state_lock:
            self._clip_dl_gen = int(getattr(self, "_clip_dl_gen", 0)) + 1
            my_gen = self._clip_dl_gen

        def _is_ok() -> bool:
            return self.is_clipboard_sync_allowed() and int(getattr(self, "_clip_dl_gen", 0)) == my_gen

        def _fetch_entry(entry_id: int, dst: Path) -> bool:
            if not _is_ok():
                return False
            sep = "&" if "?" in dl_base else "?"
            url = f"{dl_base}{sep}token={urllib.parse.quote(tok)}&id={int(entry_id)}"
            try:
                with urllib.request.urlopen(url, timeout=15.0) as resp, open(dst, "wb") as fp:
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

        def _worker():
            roots = download_clip_files(norm, _fetch_entry, _is_ok, prefix="t2s")
            if roots and _is_ok():
                self._run_clip_op_on_ui(
                    "write",
                    payload={"_bundle": True, "payload": norm, "local_file_roots": roots},
                    wait=False,
                )

        threading.Thread(target=_worker, daemon=True).start()

    def _on_clip_sync_event(self, action: str, data: dict) -> None:
        if action == "lease":
            self._set_clipboard_lease(
                bool((data or {}).get("enabled")),
                str((data or {}).get("mode") or ""),
                float((data or {}).get("ttl") or CLIP_LEASE_TTL_SEC),
            )
            return
        if action == "write":
            if not self.is_clipboard_sync_allowed():
                return
            norm = normalize_clip_payload(data)
            if norm is None:
                return
            if norm["kind"] == "files":
                self._receive_teacher_clip_files_async(norm)
            else:
                self._run_clip_op_on_ui("write", payload=norm, wait=False)

    def _on_student_clipboard_changed(self) -> None:
        """Qt 主线程监听学生剪贴板变化；仅在控屏租约生效时更新序号，其余时段零读取。"""
        if not self.is_clipboard_sync_allowed():
            return
        if getattr(self, "_clip_suppress_echo", False):
            return
        if (time.monotonic() - getattr(self, "_clip_last_teacher_write_ts", 0.0)) < 0.45:
            p = read_qt_clipboard_payload(retries=1)
            if p and p.get("hash") == getattr(self, "_clip_last_teacher_hash", ""):
                return
        self._clip_local_seq = int(getattr(self, "_clip_local_seq", 0)) + 1
        self._clip_last_teacher_hash = ""

    def _run_clip_op_on_ui(self, op: str, payload=None, wait: bool = True):
        ev = threading.Event() if wait else None
        req = {"op": op, "payload": payload, "ev": ev, "result": None}
        app_inst = getattr(self, "app", None) or QApplication.instance()
        on_ui_thread = app_inst is not None and QThread.currentThread() == app_inst.thread()
        if on_ui_thread:
            self._handle_clip_op_ui(req)
            return req["result"]
        bridge = getattr(self, "bridge", None)
        if bridge is None:
            return None
        bridge.clip_op.emit(req)
        if ev is not None:
            ev.wait(timeout=1.5)
        return req["result"]

    def _handle_clip_op_ui(self, req: dict) -> None:
        try:
            op = req.get("op")
            if op == "read":
                if not self.is_clipboard_sync_allowed():
                    req["result"] = None
                else:
                    p, fmap = read_qt_clipboard_payload(return_file_map=True)
                    if isinstance(p, dict) and p.get("kind") == "files" and fmap:
                        tok = str(p.get("token") or "")
                        if tok:
                            with self._clip_state_lock:
                                served = getattr(self, "_clip_served_files", None)
                                if served is None:
                                    served = {}
                                    self._clip_served_files = served
                                if tok not in served and len(served) >= 2:
                                    for old_k in list(served.keys())[:-1]:
                                        served.pop(old_k, None)
                                served[tok] = dict(fmap)
                    req["result"] = {
                        "payload": p,
                        "seq": int(getattr(self, "_clip_local_seq", 0)),
                        "last_teacher_hash": str(getattr(self, "_clip_last_teacher_hash", "") or ""),
                    }
            elif op == "write":
                if not self.is_clipboard_sync_allowed():
                    req["result"] = None
                else:
                    raw_pl = req.get("payload")
                    local_roots = None
                    if isinstance(raw_pl, dict) and raw_pl.get("_bundle"):
                        local_roots = raw_pl.get("local_file_roots")
                        raw_pl = raw_pl.get("payload")
                    norm = normalize_clip_payload(raw_pl)
                    if norm is not None:
                        self._clip_suppress_echo = True
                        try:
                            written_h = write_qt_clipboard_payload(norm, local_file_roots=local_roots)
                        finally:
                            self._clip_suppress_echo = False
                        if written_h:
                            self._clip_last_teacher_hash = written_h
                            self._clip_last_teacher_write_ts = time.monotonic()
                        req["result"] = written_h
        except Exception:
            req["result"] = None
        finally:
            ev = req.get("ev")
            if ev is not None:
                ev.set()

    def _handle_remote_clipboard_http(self, action: str, arg=None):
        if action == "allowed":
            return self.is_clipboard_sync_allowed()
        if action == "get_file":
            if not self.is_clipboard_sync_allowed():
                return None
            tok = str((arg or {}).get("token") or "").strip()
            try:
                eid = int((arg or {}).get("id", -1))
            except Exception:
                return None
            with self._clip_state_lock:
                p = getattr(self, "_clip_served_files", {}).get(tok, {}).get(eid)
            return p if (p is not None and Path(p).is_file()) else None
        if action == "read":
            if not self.is_clipboard_sync_allowed():
                return None
            since_h = str((arg or {}).get("since") or "").strip()
            try:
                since_seq = int((arg or {}).get("since_seq", -1))
            except Exception:
                since_seq = -1
            snap = self._run_clip_op_on_ui("read", wait=True)
            if not isinstance(snap, dict):
                return None
            cur_seq = int(snap.get("seq", 0))
            p = snap.get("payload")
            if not isinstance(p, dict):
                return {"ok": True, "changed": False, "seq": cur_seq, "hash": ""}
            cur_h = str(p.get("hash") or "")
            last_th = str(snap.get("last_teacher_hash") or "")
            if last_th and cur_h == last_th:
                return {"ok": True, "changed": False, "seq": cur_seq, "hash": cur_h}
            if since_h and cur_h == since_h and (since_seq < 0 or cur_seq == since_seq):
                return {"ok": True, "changed": False, "seq": cur_seq, "hash": cur_h}
            out = dict(p)
            out["ok"] = True
            out["changed"] = True
            out["seq"] = cur_seq
            return out
        if action == "write":
            if not self.is_clipboard_sync_allowed():
                return {"ok": False, "error": "clipboard_sync_disabled"}
            norm = normalize_clip_payload(arg)
            if norm is None:
                return {"ok": False, "error": "invalid_payload"}
            if norm["kind"] == "files":
                self._receive_teacher_clip_files_async(norm)
                return {"ok": True, "hash": norm["hash"], "async": True}
            written_h = self._run_clip_op_on_ui("write", payload=norm, wait=True)
            if written_h:
                return {"ok": True, "hash": written_h}
            return {"ok": False, "error": "write_failed"}
        return None

    def _set_exclusive_control(self, enabled: bool):
        if enabled:
            self._exclusive_ctrl_active = True
            self._exclusive_ctrl_until = max(self._exclusive_ctrl_until, time.monotonic() + 5.5)
            self._install_exclusive_input_hooks()
            if getattr(self, "_excl_banner", None) is not None:
                try:
                    self._excl_banner.show_top_center()
                except Exception:
                    pass
        else:
            self._exclusive_ctrl_active = False
            self._exclusive_ctrl_until = 0.0
            self._uninstall_exclusive_input_hooks()
            if getattr(self, "_excl_banner", None) is not None:
                try:
                    self._excl_banner.hide()
                except Exception:
                    pass

    def _install_exclusive_input_hooks(self):
        """Block physical student keyboard & mouse while passing through Teacher's injected SendInput/keybd/mouse events."""
        if not IS_WIN or user32 is None:
            return
        if self._excl_kb_hook_handle is None:
            try:
                def _kb_cb(nCode, wParam, lParam):
                    if nCode == 0 and self._exclusive_ctrl_active:
                        try:
                            kb = ctypes.cast(lParam, ctypes.POINTER(_KBDLLHOOKSTRUCT)).contents
                            # Pass through ALL injected Teacher remote keyboard events
                            if kb.flags & (LLKHF_INJECTED | LLKHF_LOWER_IL_INJECTED):
                                return user32.CallNextHookEx(None, nCode, wParam, lParam)
                            # Safety emergency escape: Ctrl+Alt+Shift+U releases exclusive lock immediately
                            vk = int(kb.vkCode)
                            if (
                                wParam in (WM_KEYDOWN, WM_SYSKEYDOWN)
                                and vk == 0x55
                                and (kb.flags & LLKHF_ALTDOWN)
                                and (user32.GetAsyncKeyState(0x11) & 0x8000)
                                and (user32.GetAsyncKeyState(0x10) & 0x8000)
                            ):
                                QTimer.singleShot(0, lambda: self._set_exclusive_control(False))
                                return 1
                            return 1
                        except Exception:
                            pass
                    return user32.CallNextHookEx(None, nCode, wParam, lParam)

                if self._excl_kb_hook_proc is None:
                    self._excl_kb_hook_proc = _HOOKPROC(_kb_cb)
                self._excl_kb_hook_handle = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._excl_kb_hook_proc, None, 0)
            except Exception:
                self._excl_kb_hook_handle = None

        if self._excl_mouse_hook_handle is None:
            try:
                def _ms_cb(nCode, wParam, lParam):
                    if nCode == 0 and self._exclusive_ctrl_active:
                        try:
                            ms = ctypes.cast(lParam, ctypes.POINTER(_MSLLHOOKSTRUCT)).contents
                            # Pass through ALL injected Teacher remote mouse events (SetCursorPos bypasses hook; mouse_event sets LLMHF_INJECTED)
                            if ms.flags & (LLMHF_INJECTED | LLMHF_LOWER_IL_INJECTED):
                                return user32.CallNextHookEx(None, nCode, wParam, lParam)
                            return 1
                        except Exception:
                            pass
                    return user32.CallNextHookEx(None, nCode, wParam, lParam)

                if self._excl_mouse_hook_proc is None:
                    self._excl_mouse_hook_proc = _HOOKPROC(_ms_cb)
                self._excl_mouse_hook_handle = user32.SetWindowsHookExW(WH_MOUSE_LL, self._excl_mouse_hook_proc, None, 0)
            except Exception:
                self._excl_mouse_hook_handle = None

    def _uninstall_exclusive_input_hooks(self):
        if self._excl_kb_hook_handle and user32 is not None:
            h = self._excl_kb_hook_handle
            self._excl_kb_hook_handle = None
            try:
                user32.UnhookWindowsHookEx(h)
            except Exception:
                pass
        if self._excl_mouse_hook_handle and user32 is not None:
            h = self._excl_mouse_hook_handle
            self._excl_mouse_hook_handle = None
            try:
                user32.UnhookWindowsHookEx(h)
            except Exception:
                pass
        # Keep _excl_*_hook_proc alive forever so Windows can never jump into a GC-freed libffi closure!

    def _prompt_emergency_unlock(self):
        if self._unlock_dialog_open:
            return
        self._unlock_dialog_open = True
        try:
            pwd, ok = QInputDialog.getText(None, "教师紧急解锁", "输入解锁密码以退出强制全屏：", echo=QInputDialog.Password)
            expected = str(self.cast_params.get("unlock_password", "admin"))
            if ok and pwd == expected:
                self.casting = False
                self.cast_locked = False
                self._uninstall_cast_lock_hook()
                self._kill_mpv()
                self.state_text = "在线"
                if getattr(self, "dock_bar", None) is not None:
                    self.dock_bar.set_suppressed(False)
                threading.Thread(target=self._push_heartbeat_soon, args=(0.2,), daemon=True).start()
        finally:
            self._unlock_dialog_open = False

    def _refresh_wifi_flag(self):
        try:
            self.is_wifi = _detect_is_wifi(self.my_ip)
        except Exception:
            self.is_wifi = False
        # Re-evaluate local scheduled power tasks whenever network type (wired vs Wi-Fi) is confirmed
        self._apply_local_power_schedules_sync()

    def _schedule_matches_me(self, sched: dict) -> bool:
        if not isinstance(sched, dict) or not sched.get("enabled", True):
            return False
        scope = str(sched.get("scope") or "ALL").upper()
        if scope == "ALL":
            return True
        keys = [str(k) for k in (sched.get("target_keys") or [])]
        my_mac = normalize_mac(self.mac_addr)
        for k in keys:
            if k.startswith("MAC:"):
                if my_mac and normalize_mac(k[4:]) == my_mac:
                    return True
            elif k == self.my_ip:
                return True
        return False

    def _apply_local_power_schedules_sync(self):
        """Sync Student-side OS scheduled tasks silently (ZERO UI/toast).
        Laptops and Wi-Fi devices are STRICTLY exempt and have any local power tasks purged immediately.
        """
        with self._power_sync_lock:
            eligible = (not self.is_laptop) and (not self.is_wifi)
            matched = [s for s in self._local_power_schedules if self._schedule_matches_me(s)] if eligible else []
            try:
                sync_student_power_tasks(
                    matched,
                    Path(sys.executable),
                    eligible_wired_desktop=eligible,
                )
            except Exception:
                pass

    def _handle_sync_power_schedules(self, schedules: list, ver: str):
        clean_list = [dict(s) for s in (schedules or []) if isinstance(s, dict)]
        self._local_power_schedules = clean_list
        self._power_sched_ver = str(ver or "")
        self.cfg["local_power_schedules"] = clean_list
        self.cfg["power_schedules_ver"] = self._power_sched_ver
        try:
            save_config(self.cfg)
        except Exception:
            pass
        threading.Thread(target=self._apply_local_power_schedules_sync, daemon=True).start()

    def _release_cast_on_launch_error(self, err_msg: str):
        self._mpv_last_err = str(err_msg)
        self.teacher_casting = False
        self.cast_hidden_by_student = False
        self.casting = False
        self.cast_locked = False
        try:
            self._uninstall_cast_lock_hook()
        except Exception:
            pass
        try:
            self._kill_mpv()
        except Exception:
            pass
        self.state_text = "在线(投屏异常)"
        if getattr(self, "dock_bar", None) is not None:
            try:
                self.dock_bar.set_suppressed(False)
                self.dock_bar.set_cast_toggle_state(False, False)
            except Exception:
                pass
        if hasattr(self, "act_cast_toggle"):
            try:
                self.act_cast_toggle.setVisible(False)
            except Exception:
                pass
        try:
            self._show_toast("投屏播放器启动失败", f"{err_msg}，请通知老师推送更新学生端。")
        except Exception:
            pass
        try:
            threading.Thread(target=self._push_heartbeat_soon, args=(0.2,), daemon=True).start()
        except Exception:
            pass

    def _launch_mpv(self):
        mpv_exe = find_mpv()
        if not mpv_exe.exists():
            self._release_cast_on_launch_error(f"未找到播放器文件 ({mpv_exe.name})")
            return
        self._kill_mpv()
        self._ensure_mpv_configs()

        base = _get_mpv_conf_root()
        locked = bool(self.cast_params.get("force_fullscreen", True))
        with_audio = bool(self.cast_params.get("with_audio", True))
        use_wifi_mode = bool(self.is_wifi or self._force_wifi_stream)

        wifi_stream = str(self.cast_params.get("wifi_stream_url") or "").strip()
        wired_stream = str(self.cast_params.get("stream_url", f"udp://{self.cfg['multicast_ip']}:{self.cfg['video_port']}")).strip()
        base_url = wifi_stream if (use_wifi_mode and wifi_stream) else wired_stream

        wifi_audio = str(self.cast_params.get("wifi_audio_url") or "").strip()
        wired_audio = str(self.cast_params.get("audio_url") or "").strip()
        audio_url = wifi_audio if (use_wifi_mode and wifi_audio) else wired_audio
        use_decoupled_pcm = bool(with_audio and audio_url)

        if base_url.startswith("http"):
            full_url = base_url
        else:
            full_url = f"{base_url}?localaddr={self.my_ip}&buffer_size=4194304&fifo_size=1000000&overrun_nonfatal=1"
        conf_dir = str(base / ("mpv_locked" if locked else "mpv_free"))

        # When decoupled PCM audio is active, pass --audio=no to mpv so --untimed=yes
        # runs at TRUE zero-buffer speed with zero audio-clock hold!
        mpv_audio_flag = "--audio=no" if (use_decoupled_pcm or not with_audio) else "--audio=auto"

        stage = getattr(self, "_mpv_fallback_stage", 0)
        if not isinstance(stage, int):
            stage = 0
        if self._mpv_safe_mode and stage < 1:
            stage = 1

        args = [
            str(mpv_exe),
            f"--config-dir={conf_dir}",
            mpv_audio_flag,
            "--http-proxy=",
            "--stream-lavf-o=reconnect=1,reconnect_streamed=1,reconnect_delay_max=2",
        ]
        if use_wifi_mode:
            # Laptop / Wi-Fi mode: laptop-safe GPU decode + larger jitter tolerance + 15s network timeout
            args += [
                "--network-timeout=15",
                "--stream-buffer-size=16KiB",
                "--demuxer-max-bytes=256KiB",
                "--demuxer-lavf-o=probesize=32768,analyzeduration=20000,fflags=+nobuffer+discardcorrupt,flags=+low_delay",
            ]
        else:
            args += ["--network-timeout=6"]
        args += _mpv_vo_args_for_stage(stage, use_wifi_mode, is_mac=IS_MAC)

        if locked:
            args += ["--fs", "--ontop", "--no-border", "--no-input-default-bindings"]
            self._install_cast_lock_hook()
        else:
            self._uninstall_cast_lock_hook()
            args += ["--no-fs", "--border", "--ontop", "--autofit=55%x55%", "--geometry=95%:90%"]
        args.append(full_url)

        # Strip system proxy env vars (e.g. Clash Verge) so mpv connects directly over LAN/Wi-Fi!
        clean_env = dict(os.environ)
        for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
            clean_env.pop(k, None)
        clean_env["NO_PROXY"] = "*"
        clean_env["no_proxy"] = "*"

        if IS_WIN:
            try:
                # Inherited by child mpv.exe: suppress blocking OS modal DLL/crash dialogs!
                ctypes.windll.kernel32.SetErrorMode(0x0001 | 0x0002)
            except Exception:
                pass

        try:
            self.mpv_proc = subprocess.Popen(
                args,
                env=clean_env,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
            self._mpv_launch_mono = time.monotonic()
            self._mpv_last_err = ""
        except Exception as e:
            self.mpv_proc = None
            self._release_cast_on_launch_error(f"启动失败({type(e).__name__}: {e})")
            return

        if use_decoupled_pcm:
            if use_wifi_mode and wifi_audio:
                self.pcm_player = PcmAudioPlayer(audio_url, sample_rate=24000, channels=1, max_ms=140, trim_ms=40)
            else:
                self.pcm_player = PcmAudioPlayer(audio_url, sample_rate=48000, channels=2, max_ms=60, trim_ms=20)
            self.pcm_player.start()

    def _kill_mpv(self):
        if self.pcm_player is not None:
            try:
                self.pcm_player.stop()
            except Exception:
                pass
            self.pcm_player = None
        if self.mpv_proc and self.mpv_proc.poll() is None:
            try:
                self.mpv_proc.terminate()
                self.mpv_proc.wait(timeout=1.2)
            except Exception:
                try:
                    self.mpv_proc.kill()
                except Exception:
                    pass
        self.mpv_proc = None

    def _cast_watchdog(self):
        # Dead-man's switch for Teacher Exclusive Control: auto-unlock student input if Teacher closes/disconnects (>5.5s without keepalive)
        if getattr(self, "_exclusive_ctrl_active", False) and time.monotonic() > getattr(self, "_exclusive_ctrl_until", 0.0):
            self._set_exclusive_control(False)

        # Dead-man's switch for remote clipboard sync lease (auto-revokes within <= 6s if Teacher disconnects)
        if getattr(self, "_clip_sync_active", False):
            self.is_clipboard_sync_allowed()

        # Safety net: if teacher PC crashed/went offline for >18 heartbeats (~20s), release cast state cleanly
        if (self.casting or getattr(self, "teacher_casting", False)) and self._hb_fail_count >= 18:
            self.teacher_casting = False
            self.cast_hidden_by_student = False
            self.casting = False
            self.cast_locked = False
            self._uninstall_cast_lock_hook()
            self._kill_mpv()
            self.state_text = "在线"
            if getattr(self, "dock_bar", None) is not None:
                self.dock_bar.set_suppressed(False)
                self.dock_bar.set_cast_toggle_state(False, False)
            if hasattr(self, "act_cast_toggle"):
                self.act_cast_toggle.setVisible(False)
            return

        if self.casting:
            if self.mpv_proc is None or self.mpv_proc.poll() is not None:
                # If Teacher is casting in free-window mode (not locked) and student clicked the window 'X' button
                # (mpv exits cleanly with returncode == 0), RESPECT student's choice instead of forcing reopen!
                if self.mpv_proc is not None and (not self.cast_locked) and self.mpv_proc.returncode == 0:
                    self.cast_hidden_by_student = True
                    self.casting = False
                    self._kill_mpv()
                    self.state_text = "在线(已关投屏)"
                    self._refresh_tray_labels()
                    self._show_toast("已关闭投屏画面", "老师仍在投屏中，随时点击悬浮栏「开启投屏」可重新观看。")
                    threading.Thread(target=self._push_heartbeat_soon, args=(0.15,), daemon=True).start()
                    return
                # Auto self-heal across progressive 5-stage VO fallback ladder (Stage 0 -> 1 -> 2 -> 3 -> 4 WARP)
                # & safety release if stream/mpv repeatedly dies:
                # - Each rapid exit advances fallback stage (d3d11va -> sw-dec -> opengl -> direct3d -> D3D11 WARP)
                # - 2 rapid exits in 15s -> also switch to Wi-Fi 1.8M + safe mode
                # - 5 rapid exits in 20s -> release cast & fullscreen lock so student is NEVER trapped!
                if self.mpv_proc is not None:
                    rc = self.mpv_proc.returncode
                    if isinstance(rc, int) and rc != 0:
                        u_rc = rc & 0xFFFFFFFF
                        if u_rc == 0xC0000135:
                            self._mpv_last_err = "mpv缺系统DLL(0xC0000135)"
                        elif u_rc >= 0xC0000000:
                            self._mpv_last_err = f"mpv异常退出(0x{u_rc:08X})"
                        else:
                            self._mpv_last_err = f"mpv退出(code={rc})"
                    now_t = time.monotonic()
                    self._mpv_fail_times.append(now_t)
                    recent_20 = [t for t in self._mpv_fail_times if now_t - t <= 20.0]
                    if len(recent_20) >= 5:
                        self.teacher_casting = False
                        self.cast_hidden_by_student = False
                        self.casting = False
                        self.cast_locked = False
                        self._mpv_fallback_stage = 0
                        self._uninstall_cast_lock_hook()
                        self._kill_mpv()
                        self.state_text = "在线"
                        self._mpv_fail_times.clear()
                        if getattr(self, "dock_bar", None) is not None:
                            self.dock_bar.set_suppressed(False)
                            self.dock_bar.set_cast_toggle_state(False, False)
                        if hasattr(self, "act_cast_toggle"):
                            self.act_cast_toggle.setVisible(False)
                        threading.Thread(target=self._push_heartbeat_soon, args=(0.2,), daemon=True).start()
                        return
                    cur_stage = getattr(self, "_mpv_fallback_stage", 0)
                    if not isinstance(cur_stage, int):
                        cur_stage = 0
                    self._mpv_fallback_stage = min(4, cur_stage + 1)
                    recent_15 = [t for t in recent_20 if now_t - t <= 15.0]
                    if len(recent_15) >= 2:
                        self._force_wifi_stream = True
                        self._mpv_safe_mode = True
                self._launch_mpv()
            elif self.cast_locked and not self._unlock_dialog_open and not self._has_interactive_dialog():
                if IS_WIN and user32 is not None:
                    hwnd = _find_window_by_pid(self.mpv_proc.pid)
                    if hwnd:
                        if user32.IsIconic(hwnd):
                            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                        fg = int(user32.GetForegroundWindow() or 0)
                        if fg != hwnd:
                            user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW)
                            user32.SetForegroundWindow(hwnd)
                elif IS_MAC:
                    self._mac_focus_tick += 1
                    if self._mac_focus_tick % 4 == 0:  # every ~1.2s keep mpv frontmost when locked
                        pid = self.mpv_proc.pid
                        threading.Thread(
                            target=lambda: subprocess.run(
                                ["osascript", "-e", f'tell application "System Events" to set frontmost of first process whose unix id is {pid} to true'],
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL,
                                timeout=1.5,
                            ),
                            daemon=True,
                        ).start()
        elif self.overlay.isVisible() and not self.overlay._unlocking and not self._has_interactive_dialog():
            self.overlay.raise_()

    def _handle_cmd_ui(self, msg: dict):
        cmd = msg.get("cmd")
        if msg.get("teacher_ip"):
            self.remote_srv.allowed_teacher_ip = msg["teacher_ip"]
        elif msg.get("http_url"):
            try:
                _hp = urllib.parse.urlparse(str(msg["http_url"]))
                if _hp.hostname:
                    self.remote_srv.allowed_teacher_ip = _hp.hostname
            except Exception:
                pass

        if cmd == "TEACHER_HELLO":
            new_url = str(msg.get("http_url") or "").strip()
            if new_url and new_url != self.teacher_http:
                self.teacher_http = new_url
                try:
                    parsed = urllib.parse.urlparse(new_url)
                    if parsed.hostname:
                        self.cfg["teacher_ip"] = parsed.hostname
                        if parsed.port:
                            self.cfg["http_port"] = int(parsed.port)
                        if hasattr(self, "remote_srv") and self.remote_srv is not None:
                            self.remote_srv.allowed_teacher_ip = parsed.hostname
                        save_config(self.cfg)
                        save_student_boot_config(self.cfg)
                except Exception:
                    pass
                threading.Thread(target=self._push_heartbeat_soon, args=(0.1,), daemon=True).start()
            return

        if cmd == "START_CAST":
            # Hard anti-mirror guard: if THIS student is the demo source or currently under Teacher remote control,
            # NEVER open mpv (and immediately close any existing mpv!) to prevent infinite mirror recursion!
            ex_ips = set(str(x) for x in (msg.get("exclude_ips") or []) if x)
            demo_ip = str(msg.get("demo_student_ip") or "").strip()
            if demo_ip:
                ex_ips.add(demo_ip)
            ex_macs = {normalize_mac(m) for m in (msg.get("exclude_macs") or []) if m}
            my_ip_s = str(getattr(self, "my_ip", "") or "")
            my_mac_n = normalize_mac(getattr(self, "mac_addr", "") or "")
            if (my_ip_s and my_ip_s in ex_ips) or (my_mac_n and my_mac_n in ex_macs):
                if self.casting or self.teacher_casting or self.mpv_proc is not None:
                    self.teacher_casting = False
                    self.cast_hidden_by_student = False
                    self.casting = False
                    self.cast_locked = False
                    self._uninstall_cast_lock_hook()
                    self._kill_mpv()
                    self.state_text = "在线"
                    if getattr(self, "dock_bar", None) is not None:
                        self.dock_bar.set_suppressed(False)
                    self._refresh_tray_labels()
                    threading.Thread(target=self._push_heartbeat_soon, args=(0.2,), daemon=True).start()
                return

            self.overlay.hide()
            self._mpv_fail_times.clear()
            was_teacher_casting = self.teacher_casting
            old_locked = self.cast_locked
            old_params = dict(self.cast_params) if isinstance(self.cast_params, dict) else {}
            new_locked = bool(msg.get("force_fullscreen", True))
            self.teacher_casting = True
            self.cast_locked = new_locked
            self.cast_params = msg
            if new_locked or (not was_teacher_casting) or (not self.cast_hidden_by_student):
                self.cast_hidden_by_student = False
                self.casting = True
                self.state_text = "收看投屏(锁屏)" if self.cast_locked else "收看投屏(小窗)"
                if getattr(self, "dock_bar", None) is not None:
                    self.dock_bar.set_suppressed(self.cast_locked)
                # Glitch-free audio-only hot toggle: if mpv is already playing the exact same video stream
                # and lock mode didn't change, only start/stop PcmAudioPlayer without blinking video!
                same_video = (
                    was_teacher_casting
                    and self.mpv_proc is not None
                    and self.mpv_proc.poll() is None
                    and old_locked == new_locked
                    and str(old_params.get("stream_url") or "") == str(msg.get("stream_url") or "")
                    and str(old_params.get("wifi_stream_url") or "") == str(msg.get("wifi_stream_url") or "")
                )
                if same_video:
                    want_aud = bool(msg.get("with_audio", True))
                    use_wifi_m = bool(self.is_wifi or self._force_wifi_stream)
                    w_aud = str(msg.get("wifi_audio_url") or "").strip()
                    l_aud = str(msg.get("audio_url") or "").strip()
                    aud_url = w_aud if (use_wifi_m and w_aud) else l_aud
                    if not want_aud:
                        if self.pcm_player is not None:
                            try:
                                self.pcm_player.stop()
                            except Exception:
                                pass
                            self.pcm_player = None
                    elif aud_url:
                        if self.pcm_player is None or getattr(self.pcm_player, "url", "") != aud_url:
                            if self.pcm_player is not None:
                                try:
                                    self.pcm_player.stop()
                                except Exception:
                                    pass
                            if use_wifi_m and w_aud:
                                self.pcm_player = PcmAudioPlayer(aud_url, sample_rate=24000, channels=1, max_ms=140, trim_ms=40)
                            else:
                                self.pcm_player = PcmAudioPlayer(aud_url, sample_rate=48000, channels=2, max_ms=60, trim_ms=20)
                            self.pcm_player.start()
                else:
                    self._launch_mpv()
            else:
                self.casting = False
                self.state_text = "在线(已关投屏)"
                if getattr(self, "dock_bar", None) is not None:
                    self.dock_bar.set_suppressed(False)
            self._refresh_tray_labels()
            threading.Thread(target=self._push_heartbeat_soon, args=(0.8,), daemon=True).start()
            return

        if cmd == "STOP_CAST":
            self.teacher_casting = False
            self.cast_hidden_by_student = False
            self.casting = False
            self.cast_locked = False
            self._uninstall_cast_lock_hook()
            self._kill_mpv()
            self.state_text = "在线"
            if getattr(self, "dock_bar", None) is not None:
                self.dock_bar.set_suppressed(False)
            self._refresh_tray_labels()
            threading.Thread(target=self._push_heartbeat_soon, args=(0.3,), daemon=True).start()
            return

        if cmd == "LOCK_SCREEN":
            self.teacher_casting = False
            self.cast_hidden_by_student = False
            self.casting = False
            self.cast_locked = False
            self._uninstall_cast_lock_hook()
            self._kill_mpv()
            self.state_text = "黑屏安静"
            if getattr(self, "dock_bar", None) is not None:
                self.dock_bar.set_suppressed(True)
                self.dock_bar.set_cast_toggle_state(False, False)
            if hasattr(self, "act_cast_toggle"):
                self.act_cast_toggle.setVisible(False)
            self.overlay.show_lock(msg.get("text", "请专注听讲"), msg.get("unlock_password", "admin"))
            threading.Thread(target=self._push_heartbeat_soon, args=(0.3,), daemon=True).start()
            return

        if cmd == "UNLOCK_SCREEN":
            self.overlay.hide()
            self.state_text = "在线"
            if getattr(self, "dock_bar", None) is not None:
                self.dock_bar.set_suppressed(False)
            threading.Thread(target=self._push_heartbeat_soon, args=(0.3,), daemon=True).start()
            return

        if cmd == "DISTRIBUTE_BATCH":
            tid = str(msg.get("tid") or "")
            title = str(msg.get("title") or "教师分发文件")
            total_files = int(msg.get("total_files", 1))
            total_bytes = int(msg.get("total_bytes", 0))
            base_url = str(msg.get("base_url") or self.teacher_http)
            if tid and tid not in self._recv_dlgs:
                dlg = StudentReceiveProgressDialog(
                    tid, title, total_files, total_bytes, base_url, self.computer_name, self.my_ip
                )
                self._recv_dlgs[tid] = dlg
                dlg.show()
                dlg.raise_()
                dlg.activateWindow()
            return

        if cmd == "DISTRIBUTE_FILE":
            url = msg.get("url")
            fname = msg.get("filename", "teacher_file")
            if url:
                threading.Thread(target=self._download_file, args=(url, fname), daemon=True).start()
            return

        if cmd == "OPEN_SUBMIT_BOX":
            upload_url = msg.get("upload_url") or f"{self.teacher_http}/api/upload"
            if self.overlay.isVisible():
                self.overlay.hide()
            self._demote_mpv_topmost()
            if self._submit_dlg is not None and self._submit_dlg.isVisible():
                self._submit_dlg.upload_url = upload_url
                _bring_dialog_to_front(self._submit_dlg)
                return
            dlg = HomeworkSubmitDialog(upload_url, self.student_note or self.computer_name)
            self._submit_dlg = dlg
            dlg.finished.connect(lambda _res, _d=dlg: setattr(self, "_submit_dlg", None) if self._submit_dlg is _d else None)
            _bring_dialog_to_front(dlg)
            return

        if cmd == "CLEAR_HAND":
            if self.hand_raised:
                self.hand_raised = False
                self.hand_msg = ""
                self._refresh_tray_labels()
                threading.Thread(target=self._push_heartbeat_soon, args=(0.05,), daemon=True).start()
                self._show_toast("✅ 老师已应答", "老师已看到并处理您的举手。")
            return

        if cmd == "SET_CHANNEL":
            new_ch = int(msg.get("target_channel") or msg.get("channel", self.channel))
            if new_ch != self.channel:
                self._apply_channel(new_ch)
                self._show_toast("📡 班级频道已同步", f"老师已将本教室切换至【频道 {new_ch}】。")
            return

        if cmd == "GROUP_DRAW_OPEN":
            sid = str(msg.get("session_id") or "")
            gnames = list(msg.get("group_names") or [])
            gcolors = list(msg.get("group_colors") or [])
            draw_url = str(msg.get("draw_url") or f"{self.teacher_http}/api/group_draw")
            if sid and gnames:
                # Skip re-opening if student already finished drawing for this exact session!
                if self.active_group_info.get("session_id") == sid and self.active_group_info.get("group_name"):
                    return
                if self._group_dlg is not None and self._group_dlg.isVisible() and self._group_dlg.session_id == sid:
                    _bring_dialog_to_front(self._group_dlg)
                    return
                self._demote_mpv_topmost()
                if self._group_dlg is not None:
                    try:
                        self._group_dlg.close()
                    except Exception:
                        pass
                dlg = StudentGroupDrawDialog(
                    session_id=sid,
                    group_names=gnames,
                    group_colors=gcolors,
                    interactive=True,
                    draw_url=draw_url,
                    student_name=self.computer_name,
                    student_ip=self.my_ip,
                    student_mac=self.mac_addr,
                    student_note=self.student_note,
                    on_assigned=self._save_student_group_info,
                )
                self._group_dlg = dlg
                dlg.finished.connect(lambda _res, _d=dlg: setattr(self, "_group_dlg", None) if self._group_dlg is _d else None)
                _bring_dialog_to_front(dlg)
            return

        if cmd == "GROUP_ASSIGNED":
            sid = str(msg.get("session_id") or "")
            gnames = list(msg.get("group_names") or [])
            gcolors = list(msg.get("group_colors") or [])
            info = {
                "session_id": sid,
                "group_index": int(msg.get("group_index", 0)),
                "group_name": str(msg.get("group_name") or ""),
                "group_color": str(msg.get("group_color") or "#007AFF"),
                "members": list(msg.get("members") or []),
            }
            self._save_student_group_info(info)
            if bool(msg.get("animate", True)) and gnames:
                self._demote_mpv_topmost()
                if self._group_dlg is not None:
                    try:
                        self._group_dlg.close()
                    except Exception:
                        pass
                dlg = StudentGroupDrawDialog(
                    session_id=sid,
                    group_names=gnames,
                    group_colors=gcolors,
                    interactive=False,
                    preassigned=info,
                    on_assigned=self._save_student_group_info,
                )
                self._group_dlg = dlg
                dlg.finished.connect(lambda _res, _d=dlg: setattr(self, "_group_dlg", None) if self._group_dlg is _d else None)
                _bring_dialog_to_front(dlg)
            return

        if cmd == "GROUP_FREE_TEAM_OPEN":
            sid = str(msg.get("session_id") or "")
            s_url = str(msg.get("state_url") or "")
            if s_url.startswith("http://"):
                try:
                    pu = urllib.parse.urlparse(s_url)
                    if pu.hostname and pu.port:
                        self.teacher_http = f"http://{pu.hostname}:{pu.port}"
                except Exception:
                    pass
            if sid:
                prev_same = (self.active_group_info.get("session_id") == sid)
                info = {
                    "session_id": sid,
                    "group_index": int(self.active_group_info.get("group_index", -1)) if prev_same else -1,
                    "group_name": str(self.active_group_info.get("group_name") or "") if prev_same else "",
                    "group_color": "#18181B",
                    "members": list(self.active_group_info.get("members") or []) if prev_same else [],
                    "mode": "free_team",
                }
                self._save_student_group_info(info)
                if bool(msg.get("auto_popup", True)):
                    self._show_my_group_info(initial_tab=1)
                elif self._group_hub_dlg is not None and self._group_hub_dlg.isVisible():
                    self._group_hub_dlg._last_groups_fp = ""
                    self._group_hub_dlg.refresh_async()
            return

        if cmd == "GROUP_TEAM_INVITE":
            iid = str(msg.get("invite_id") or "")
            fn = str(msg.get("from_name") or "同学")
            fgn = str(msg.get("from_group_name") or "")
            if self._group_hub_dlg is not None and self._group_hub_dlg.isVisible():
                self._group_hub_dlg.refresh_async()
            else:
                self._group_unread_count += 1
                if getattr(self, "dock_bar", None) is not None:
                    self.dock_bar.set_group_unread_count(self._group_unread_count)
            self._show_team_invite_popup(iid, fn, fgn)
            return

        if cmd == "GROUP_TEAM_NOTICE":
            ntxt = str(msg.get("text") or "").strip()
            if ntxt:
                self._show_toast("自由组队通知", ntxt)
            if self._group_hub_dlg is not None and self._group_hub_dlg.isVisible():
                self._group_hub_dlg.refresh_async()
            return

        if cmd == "GROUP_STATE_CHANGED":
            if self._group_hub_dlg is not None and self._group_hub_dlg.isVisible():
                self._group_hub_dlg.refresh_async()
            return

        if cmd == "CLASS_CHAT_QUOTA":
            approved = bool(msg.get("approved", False))
            added = int(msg.get("added", 0))
            if self._group_hub_dlg is not None and self._group_hub_dlg.isVisible():
                if isinstance(msg.get("quota"), dict):
                    self._group_hub_dlg._class_quota = dict(msg["quota"])
                    self._group_hub_dlg._update_active_conv_header()
                self._group_hub_dlg.refresh_async()
            if not (self.casting and self.cast_locked):
                if approved:
                    self._show_toast("老师已同意申请", f"你在全班聊天室额外获得了 +{added} 次发言/发文件额度！")
                else:
                    self._show_toast("班级聊天通知", "老师暂未批准此次额外发言申请，请稍后再试。")
            return

        if cmd == "GROUP_CHAT_MSG":
            att = msg.get("attachment") if isinstance(msg.get("attachment"), dict) else None
            chat_type = str(msg.get("chat_type") or "group").strip().lower()
            entry = {
                "msg_id": str(msg.get("msg_id") or ""),
                "chat_type": chat_type,
                "peer_oid": str(msg.get("peer_oid") or ""),
                "target_oid": str(msg.get("target_oid") or ""),
                "sender_oid": str(msg.get("sender_oid") or ""),
                "sender_name": str(msg.get("sender_name") or "队友"),
                "text": str(msg.get("text") or ""),
                "ts": float(msg.get("ts") or time.time()),
            }
            if att is not None:
                entry["attachment"] = att
                # Auto-receive incoming attachment in background to local non-C drive even if Hub is closed!
                if att.get("file_id"):
                    self.chat_attach_mgr.ensure_received(att, lambda: self.teacher_http)
            has_content = bool(entry["text"] or (att and att.get("file_id")))
            if has_content:
                if self._group_hub_dlg is not None and self._group_hub_dlg.isVisible():
                    self._group_hub_dlg.on_incoming_chat_message(entry)
                else:
                    if chat_type == "class":
                        self._class_unread_count += 1
                        if getattr(self, "dock_bar", None) is not None:
                            self.dock_bar.set_class_unread_count(self._class_unread_count)
                    else:
                        self._group_unread_count += 1
                        if getattr(self, "dock_bar", None) is not None:
                            self.dock_bar.set_group_unread_count(self._group_unread_count)
                    if not (self.casting and self.cast_locked):
                        if att and att.get("filename"):
                            short = f"[附件] {att['filename']}"
                        else:
                            short = entry["text"][:40] + ("…" if len(entry["text"]) > 40 else "")
                        title_tag = "全班聊天室" if chat_type == "class" else ("私聊消息" if chat_type == "dm" else "小组群聊")
                        self._show_toast(f"{title_tag} - {entry['sender_name']}", short)
            return

        if cmd == "GROUP_SYNC":
            info = {
                "session_id": str(msg.get("session_id") or ""),
                "group_index": int(msg.get("group_index", -1)),
                "group_name": str(msg.get("group_name") or ""),
                "group_color": str(msg.get("group_color") or "#18181B"),
                "members": list(msg.get("members") or []),
                "mode": str(msg.get("mode") or self.active_group_info.get("mode") or "teacher_auto"),
            }
            self._save_student_group_info(info)
            if self._group_hub_dlg is not None and self._group_hub_dlg.isVisible():
                self._group_hub_dlg.refresh_async()
            return

        if cmd == "GROUP_DISBAND":
            had_group = bool(self.active_group_info.get("group_name") or self.active_group_info.get("mode") == "free_team")
            self._save_student_group_info({})
            for pop in list(self._team_invite_popups.values()):
                try:
                    pop.close()
                except Exception:
                    pass
            self._team_invite_popups.clear()
            if self._group_dlg is not None:
                try:
                    self._group_dlg.close()
                except Exception:
                    pass
                self._group_dlg = None
            if self._group_hub_dlg is not None:
                try:
                    self._group_hub_dlg.close()
                except Exception:
                    pass
                self._group_hub_dlg = None
            if had_group and msg.get("reason") != "session_mismatch":
                self._show_toast("临时分组已解除", "老师已解除本次课堂临时分组。")
            return

        if cmd == "TEACHER_CHAT":
            txt = str(msg.get("text", "") or "").strip()
            sender_name = str(msg.get("sender_name") or "老师")
            msg_id = str(msg.get("msg_id") or "")
            ts_val = float(msg.get("ts") or time.time())
            if txt:
                entry = self.chat_store.append("teacher", "teacher", txt, ts=ts_val, sender_name=sender_name, msg_id=msg_id)
                if self._chat_dlg is not None and self._chat_dlg.isVisible():
                    self._chat_dlg.append_message(entry)
                    self._chat_dlg.raise_()
                else:
                    self._unread_chat_count += 1
                    if getattr(self, "dock_bar", None) is not None:
                        self.dock_bar.set_unread_count(self._unread_chat_count)
                    self._show_toast("老师回复了您的消息", f"{txt[:80]}\n（点击边栏「发消息」或按 Ctrl+Alt+M 回复）")
            return

        if cmd == "SHOW_MSG":
            txt = str(msg.get("text", "") or "").strip()
            if txt:
                self.chat_store.append("teacher", "teacher", txt, ts=float(msg.get("ts") or time.time()), sender_name="老师通知")
                self._demote_mpv_topmost()
                dlg = MessagePopupDialog(txt)
                self._msg_dlgs = [d for d in self._msg_dlgs if d.isVisible()]
                self._msg_dlgs.append(dlg)
                _bring_dialog_to_front(dlg)
            return

        if cmd == "START_CHECKIN":
            sid = str(msg.get("session_id") or "")
            title = str(msg.get("title") or "课堂签到")
            dur = max(10, int(msg.get("duration_sec") or 60))
            # Use relative remaining_sec so Student PC clock skew NEVER breaks the countdown!
            rem_s = int(msg.get("remaining_sec") or 0)
            if rem_s <= 0:
                rem_s = dur
            dl = time.time() + max(1, min(dur, rem_s))
            checkin_url = str(msg.get("checkin_url") or f"{self.teacher_http}/api/student_checkin")
            roster_names = list(msg.get("roster_names") or [])
            if sid and rem_s > 0:
                if self._checkin_dlg is not None and self._checkin_dlg.session_id == sid:
                    _bring_dialog_to_front(self._checkin_dlg)
                    return
                self._demote_mpv_topmost()
                if self._checkin_dlg is not None:
                    try:
                        self._checkin_dlg.close()
                    except Exception:
                        pass

                def _save_chosen_name(nm: str):
                    clean = str(nm or "").strip()[:32]
                    if clean and clean != self.student_note:
                        self.student_note = clean
                        self.cfg["student_note"] = clean
                        save_config(self.cfg)
                        threading.Thread(target=self._push_heartbeat_soon, args=(0.15,), daemon=True).start()

                dlg = StudentCheckInDialog(
                    session_id=sid,
                    title=title,
                    duration_sec=dur,
                    deadline_at=dl,
                    checkin_url=checkin_url,
                    student_name=self.computer_name,
                    student_ip=self.my_ip,
                    student_mac=self.mac_addr,
                    student_note=self.student_note,
                    roster_names=roster_names,
                    on_name_confirmed=_save_chosen_name,
                )
                self._checkin_dlg = dlg
                _bring_dialog_to_front(dlg)
            return

        if cmd == "STOP_CHECKIN":
            sid = str(msg.get("session_id") or "")
            if self._checkin_dlg is not None and (not sid or self._checkin_dlg.session_id == sid):
                try:
                    if not self._checkin_dlg._signed:
                        self._checkin_dlg.mark_expired()
                except Exception:
                    pass
            return

        if cmd == "START_POLL":
            poll_id = str(msg.get("poll_id", ""))
            question = str(msg.get("question", ""))
            options = list(msg.get("options") or [])
            multi = bool(msg.get("multi", False))
            vote_url = str(msg.get("vote_url") or f"{self.teacher_http}/api/poll_vote")
            results_url = str(
                msg.get("results_url")
                or (f"{self.teacher_http}/api/poll_state?poll_id={urllib.parse.quote(poll_id)}" if self.teacher_http else "")
            )
            poll_state = msg.get("poll_state") if isinstance(msg.get("poll_state"), dict) else None
            if poll_id and question and options:
                self._demote_mpv_topmost()
                if self._poll_dlg is not None:
                    try:
                        self._poll_dlg.close()
                    except Exception:
                        pass
                dlg = PollVoteDialog(
                    poll_id,
                    question,
                    options,
                    multi,
                    vote_url,
                    self.computer_name,
                    self.my_ip,
                    results_url=results_url,
                    initial_state=poll_state,
                )
                self._poll_dlg = dlg
                _bring_dialog_to_front(dlg)
            return

        if cmd == "POLL_UPDATE":
            poll_id = str(msg.get("poll_id", ""))
            poll_state = msg.get("poll_state") if isinstance(msg.get("poll_state"), dict) else msg
            if self._poll_dlg is not None and (not poll_id or self._poll_dlg.poll_id == poll_id):
                try:
                    self._poll_dlg.apply_live_results(poll_state)
                except Exception:
                    pass
            return

        if cmd == "CLOSE_POLL":
            poll_id = str(msg.get("poll_id", ""))
            poll_state = msg.get("poll_state") if isinstance(msg.get("poll_state"), dict) else None
            if self._poll_dlg is not None and (not poll_id or self._poll_dlg.poll_id == poll_id):
                try:
                    self._poll_dlg.mark_closed(poll_state)
                except Exception:
                    pass
            return

        if cmd == "OPEN_URL":
            url = msg.get("url")
            if url:
                webbrowser.open(url)
            return

        if cmd == "OPEN_PATH":
            raw_p = str(msg.get("path", "") or "").strip()
            if raw_p:
                try:
                    low = raw_p.lower()
                    if IS_WIN and raw_p.startswith("\\\\"):
                        # Launch explorer.exe directly for UNC server/share roots (e.g. \\jj) so it never blocks Qt UI or fails os.startfile
                        subprocess.Popen(["explorer.exe", raw_p])
                    elif low == "desktop":
                        open_path_in_os(Path.home() / "Desktop")
                    elif low.startswith(("desktop\\", "desktop/")):
                        target = Path.home() / "Desktop" / raw_p[8:]
                        if "教师分发文件" in raw_p:
                            target.mkdir(parents=True, exist_ok=True)
                        open_path_in_os(target)
                    else:
                        target = Path(os.path.expandvars(raw_p))
                        open_path_in_os(target)
                except Exception as e:
                    self._show_toast("打开目录失败", f"{raw_p}\n{e}")
            return

        if cmd == "START_REVERSE_RC":
            base_url = str(msg.get("base_url") or self.teacher_http).rstrip("/")
            qual = str(msg.get("quality") or "fast")
            self._start_reverse_rc(base_url, qual)
            return

        if cmd == "STOP_REVERSE_RC":
            self._stop_reverse_rc()
            return

        if cmd == "SELF_UPDATE":
            url = str(msg.get("url") or "").strip()
            ver = str(msg.get("version") or "").strip()
            if url:
                threading.Thread(target=self._run_self_update, args=(url, ver), daemon=True).start()
            return

        if cmd == "ELEVATE_STUDENT":
            self._trigger_elevate_async()
            return

        if cmd == "RUN_CMD":
            c = str(msg.get("cmdline") or msg.get("command") or "").strip()
            if c:
                try:
                    sh_mode = str(msg.get("shell") or "auto").strip().lower()
                    show_win = bool(msg.get("show_window", False))
                    if IS_WIN:
                        from common.protocol import prepare_student_command
                        c, _ = prepare_student_command(c, shell_mode=sh_mode, show_window=show_win)
                        cf = 0 if show_win else subprocess.CREATE_NO_WINDOW
                    else:
                        cf = 0
                    subprocess.Popen(c, shell=True, creationflags=cf)
                except Exception as e:
                    self._show_toast("执行命令失败", f"{e}")
            return

        if cmd == "SYNC_POWER_SCHEDULES":
            scheds = msg.get("schedules") if isinstance(msg.get("schedules"), list) else []
            ver = str(msg.get("ver") or "")
            self._handle_sync_power_schedules(scheds, ver)
            return

        if cmd == "POWER":
            act = str(msg.get("action") or "")
            silent = bool(msg.get("silent", False))
            threading.Thread(target=self._exec_power_action, args=(act, silent), daemon=True).start()
            return

    def _exec_power_action(self, act: str, silent: bool = False):
        if IS_MAC:
            if act == "abort":
                self._mac_power_cancel.set()
                if not silent:
                    self.bridge.notify.emit("电源控制", "教师端已取消倒计时关机/重启。")
                return
            self._mac_power_cancel.clear()
            if act == "shutdown":
                if silent:
                    act = "shutdown_now"
                else:
                    self.bridge.notify.emit("10秒倒计时关机", "教师端已下发关机指令，Mac 将在 10 秒后自动关机。")
                    if self._mac_power_cancel.wait(10.0):
                        return
                    act = "shutdown_now"
            elif act == "reboot":
                if silent:
                    act = "reboot_now"
                else:
                    self.bridge.notify.emit("10秒倒计时重启", "教师端已下发重启指令，Mac 将在 10 秒后自动重启。")
                    if self._mac_power_cancel.wait(10.0):
                        return
                    act = "reboot_now"
            try:
                if act == "shutdown_now":
                    subprocess.run(["osascript", "-e", 'tell app "System Events" to shut down'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
                elif act == "reboot_now":
                    subprocess.run(["osascript", "-e", 'tell app "System Events" to restart'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
            except Exception:
                pass
            return

        cf = SUBPROCESS_FLAGS
        sysroot = os.environ.get("SystemRoot", r"C:\Windows")
        sd_exe = os.path.join(sysroot, "System32", "shutdown.exe")
        if not os.path.exists(sd_exe):
            sd_exe = "shutdown.exe"

        if act == "abort":
            try:
                subprocess.run([sd_exe, "/a"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=4, creationflags=cf)
            except Exception:
                pass
            if not silent:
                self.bridge.notify.emit("电源控制", "教师端已取消倒计时关机/重启。")
            return

        # Clear any previously scheduled countdown first so Windows never rejects with error 1190
        try:
            subprocess.run([sd_exe, "/a"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3, creationflags=cf)
        except Exception:
            pass

        cmd_args = None
        if act == "shutdown_now" or (silent and act == "shutdown"):
            cmd_args = [sd_exe, "/s", "/f", "/t", "0"]
        elif act == "reboot_now" or (silent and act == "reboot"):
            cmd_args = [sd_exe, "/r", "/f", "/t", "0"]
        elif act == "shutdown":
            self.bridge.notify.emit("10秒倒计时关机", "教师端已下发关机指令，电脑将在 10 秒后自动关机。")
            cmd_args = [sd_exe, "/s", "/f", "/t", "10", "/c", "ClassCast: 10秒后自动关机"]
        elif act == "reboot":
            self.bridge.notify.emit("10秒倒计时重启", "教师端已下发重启指令，电脑将在 10 秒后自动重启。")
            cmd_args = [sd_exe, "/r", "/f", "/t", "10", "/c", "ClassCast: 10秒后自动重启"]

        if cmd_args:
            try:
                r = subprocess.run(cmd_args, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=6, creationflags=cf)
                if r.returncode != 0:
                    # Fallback without /c in case of locale/policy restriction
                    simple = [a for i, a in enumerate(cmd_args) if a != "/c" and (i == 0 or cmd_args[i - 1] != "/c")]
                    subprocess.run(simple, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=6, creationflags=cf)
            except Exception:
                pass

    def _stop_reverse_rc(self):
        ev = self._rev_rc_stop
        self._rev_rc_stop = None
        if ev is not None:
            ev.set()
        self._set_clipboard_lease(False, "none")

    def _start_reverse_rc(self, base_url: str, quality: str = "fast"):
        self._stop_reverse_rc()
        ev = threading.Event()
        self._rev_rc_stop = ev
        threading.Thread(target=self._rev_frame_pusher, args=(base_url, quality, ev), daemon=True).start()
        threading.Thread(target=self._rev_input_poller, args=(base_url, ev), daemon=True).start()
        threading.Thread(target=self._rev_audio_pusher, args=(base_url, ev), daemon=True).start()
        threading.Thread(target=self._rev_clip_pusher, args=(base_url, ev), daemon=True).start()

    def _rev_clip_pusher(self, base_url: str, ev: threading.Event):
        """Outbound Student -> Teacher clipboard relay for Wi-Fi firewalled laptops (strictly gated by active control lease)."""
        parsed = urllib.parse.urlparse(base_url)
        host = parsed.hostname or self.cfg.get("teacher_ip", "192.168.1.0")
        port = parsed.port or 12345
        last_pushed_h = ""
        last_pushed_seq = -1
        while not ev.is_set() and not self._stop.is_set():
            if not self.is_clipboard_sync_allowed():
                last_pushed_h = ""
                last_pushed_seq = -1
                ev.wait(0.35)
                continue
            try:
                res = self._handle_remote_clipboard_http(
                    "read",
                    {"since": last_pushed_h, "since_seq": last_pushed_seq},
                )
                if isinstance(res, dict) and res.get("changed"):
                    kind = res.get("kind")
                    payload = {"kind": kind, "hash": res.get("hash")}
                    upload_ok = True
                    if kind == "text":
                        payload["text"] = res.get("text")
                    elif kind == "image":
                        payload["image_b64"] = res.get("image_b64")
                    elif kind == "files":
                        if int(res.get("total_size", 0) or 0) > MAX_CLIP_REV_FILES_BYTES:
                            upload_ok = False
                        else:
                            tok = str(res.get("token") or "")
                            payload.update(
                                {
                                    "token": tok,
                                    "roots": res.get("roots"),
                                    "entries": res.get("entries"),
                                    "total_size": res.get("total_size"),
                                    "file_count": res.get("file_count"),
                                    "via_rev": True,
                                }
                            )
                            for entry in (res.get("entries") or []):
                                if entry.get("is_dir"):
                                    continue
                                if not self.is_clipboard_sync_allowed() or ev.is_set():
                                    upload_ok = False
                                    break
                                eid = int(entry.get("id", -1))
                                fpath = self._handle_remote_clipboard_http("get_file", {"token": tok, "id": eid})
                                if fpath is None or not Path(fpath).is_file():
                                    upload_ok = False
                                    break
                                u_conn = http.client.HTTPConnection(host, port, timeout=20.0)
                                try:
                                    fsize = int(Path(fpath).stat().st_size)
                                    u_path = (
                                        f"/api/rev_clipboard_file?ip={urllib.parse.quote(self.my_ip)}"
                                        f"&token={urllib.parse.quote(tok)}&id={eid}"
                                    )
                                    u_conn.putrequest("POST", u_path)
                                    u_conn.putheader("Content-Type", "application/octet-stream")
                                    u_conn.putheader("Content-Length", str(fsize))
                                    u_conn.putheader("Connection", "close")
                                    u_conn.endheaders()
                                    with open(fpath, "rb") as fp:
                                        while True:
                                            if not self.is_clipboard_sync_allowed() or ev.is_set():
                                                upload_ok = False
                                                break
                                            chunk = fp.read(1048576)
                                            if not chunk:
                                                break
                                            u_conn.send(chunk)
                                    if not upload_ok:
                                        break
                                    ur = u_conn.getresponse()
                                    ur.read()
                                    if ur.status != 200:
                                        upload_ok = False
                                        break
                                except Exception:
                                    upload_ok = False
                                    break
                                finally:
                                    try:
                                        u_conn.close()
                                    except Exception:
                                        pass
                    else:
                        upload_ok = False

                    if upload_ok and self.is_clipboard_sync_allowed():
                        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                        conn = http.client.HTTPConnection(host, port, timeout=10.0)
                        try:
                            conn.request(
                                "POST",
                                f"/api/rev_clipboard?ip={urllib.parse.quote(self.my_ip)}",
                                body=body,
                                headers={"Content-Type": "application/json", "Connection": "close"},
                            )
                            r = conn.getresponse()
                            r.read()
                            if r.status == 200:
                                last_pushed_h = str(res.get("hash") or "")
                                last_pushed_seq = int(res.get("seq", -1))
                        finally:
                            try:
                                conn.close()
                            except Exception:
                                pass
            except Exception:
                pass
            ev.wait(0.35)

    def _rev_audio_pusher(self, base_url: str, ev: threading.Event):
        """Outbound 48kHz stereo PCM audio tunnel for Wi-Fi firewalled laptops."""
        import queue as _q
        parsed = urllib.parse.urlparse(base_url)
        host = parsed.hostname or self.cfg.get("teacher_ip", "192.168.1.0")
        port = parsed.port or 12345
        q: _q.Queue = _q.Queue(maxsize=16)
        self.remote_srv.pcm_hub.add_client(q)
        sock = None
        try:
            while not ev.is_set() and not self._stop.is_set():
                try:
                    if sock is None:
                        sock = socket.create_connection((host, port), timeout=3.5)
                        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                        sock.settimeout(4.0)
                        req_hdr = (
                            f"POST /api/rev_audio_stream?ip={urllib.parse.quote(self.my_ip)} HTTP/1.1\r\n"
                            f"Host: {host}:{port}\r\n"
                            f"Content-Type: audio/L16; rate=48000; channels=2\r\n"
                            f"Connection: close\r\n\r\n"
                        ).encode("ascii")
                        sock.sendall(req_hdr)
                    chunk = q.get(timeout=1.0)
                    if chunk is None:
                        break
                    sock.sendall(chunk)
                except _q.Empty:
                    continue
                except Exception:
                    if sock:
                        try:
                            sock.close()
                        except Exception:
                            pass
                        sock = None
                    time.sleep(0.3)
        finally:
            self.remote_srv.pcm_hub.remove_client(q)
            if sock:
                try:
                    sock.close()
                except Exception:
                    pass

    def _rev_frame_pusher(self, base_url: str, quality: str, ev: threading.Event):
        """Persistent single-TCP streaming JPEG uploader (ZERO per-frame HTTP RTT -> 5x faster Wi-Fi control!)."""
        parsed = urllib.parse.urlparse(base_url)
        host = parsed.hostname or self.cfg.get("teacher_ip", "192.168.1.0")
        port = parsed.port or 12345
        # Compact Wi-Fi JPEG sizing (~25-38KB/frame) for snappy 15-25 FPS over campus Wi-Fi
        max_w, jpeg_q = (960, 44) if quality == "fast" else ((1280, 62) if quality == "ultra" else (1024, 50))
        sock = None
        fails = 0
        sct = None
        last_crc = 0
        last_sent_ts = 0.0
        try:
            sct = mss.mss()
        except Exception:
            sct = None
        try:
            while not ev.is_set() and not self._stop.is_set():
                t0 = time.perf_counter()
                try:
                    jpg = capture_jpeg(max_width=max_w, quality=jpeg_q, sct=sct)
                    crc = zlib.crc32(jpg)
                    if crc == last_crc and (t0 - last_sent_ts) < 0.8:
                        time.sleep(0.03)
                        continue
                    if sock is None:
                        sock = socket.create_connection((host, port), timeout=3.5)
                        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                        sock.settimeout(4.0)
                        req_hdr = (
                            f"POST /api/rev_frame_stream?ip={urllib.parse.quote(self.my_ip)} HTTP/1.1\r\n"
                            f"Host: {host}:{port}\r\n"
                            f"Content-Type: application/octet-stream\r\n"
                            f"Connection: close\r\n\r\n"
                        ).encode("ascii")
                        sock.sendall(req_hdr)
                    sock.sendall(struct.pack(">I", len(jpg)) + jpg)
                    last_crc = crc
                    last_sent_ts = t0
                    fails = 0
                except Exception:
                    fails += 1
                    if sock:
                        try:
                            sock.close()
                        except Exception:
                            pass
                        sock = None
                    if fails >= 10:
                        ev.set()
                        break
                    time.sleep(0.2)
                dt = time.perf_counter() - t0
                if dt < 0.04:
                    time.sleep(0.04 - dt)
        finally:
            if sct:
                try:
                    sct.close()
                except Exception:
                    pass
            if sock:
                try:
                    sock.close()
                except Exception:
                    pass

    def _rev_input_poller(self, base_url: str, ev: threading.Event):
        """Persistent server-push NDJSON input receiver (ZERO polling RTT -> instant clicks & keystrokes!)."""
        parsed = urllib.parse.urlparse(base_url)
        host = parsed.hostname or self.cfg.get("teacher_ip", "192.168.1.0")
        port = parsed.port or 12345
        conn = None
        fails = 0
        try:
            while not ev.is_set() and not self._stop.is_set():
                try:
                    conn = http.client.HTTPConnection(host, port, timeout=6.0)
                    conn.connect()
                    if conn.sock:
                        conn.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    conn.request(
                        "GET",
                        f"/api/rev_input_stream?ip={urllib.parse.quote(self.my_ip)}",
                        headers={"Connection": "close"},
                    )
                    resp = conn.getresponse()
                    if resp.status != 200:
                        raise RuntimeError(f"HTTP {resp.status}")
                    fails = 0
                    while not ev.is_set() and not self._stop.is_set():
                        line = resp.readline()
                        if not line:
                            break
                        s = line.strip()
                        if not s:
                            continue
                        try:
                            evt = json.loads(s.decode("utf-8", errors="ignore"))
                            if isinstance(evt, dict):
                                exec_input_event(evt)
                        except Exception:
                            pass
                except Exception:
                    fails += 1
                    if fails >= 10:
                        ev.set()
                        break
                    time.sleep(0.25)
                finally:
                    if conn:
                        try:
                            conn.close()
                        except Exception:
                            pass
                        conn = None
        finally:
            if conn:
                try:
                    conn.close()
                except Exception:
                    pass

    def _trigger_elevate_async(self):
        """Request official Windows UAC elevation on a daemon thread so the Student upgrades from
        Medium IL (0x2000) to High IL (0x3000) and registers a permanent HighestAvailable logon task.
        """
        if not IS_WIN or is_admin():
            return
        now = time.monotonic()
        if now - float(getattr(self, "_last_elevate_req_ts", 0.0) or 0.0) < 4.0:
            return
        self._last_elevate_req_ts = now
        threading.Thread(target=self._request_elevate_admin, daemon=True).start()

    def _request_elevate_admin(self) -> tuple[bool, str]:
        if not IS_WIN:
            return False, "not_windows"
        if is_admin():
            return True, "already_admin"
        try:
            # Release any exclusive input lock before showing the official Windows UAC dialog so the student can click Yes!
            try:
                self.bridge.remote_ctrl_mode.emit("shared")
            except Exception:
                pass
            write_student_maintenance_flag()
            ok = relaunch_as_admin(["--wait-old-pid", str(os.getpid()), "--register-elevated-task"])
            return (True, "elevating") if ok else (False, "uac_cancelled")
        except Exception as e:
            return False, str(e)

    def _run_self_update(self, url: str, ver: str):
        if getattr(self, "_update_in_progress", False):
            return
        self._update_in_progress = True
        handed_off = False
        try:
            # Silent background update: NEVER show popup/balloon notifications; display red dot on taskbar tray icon only!
            self.bridge.update_badge_changed.emit(True, f"正在后台静默更新至 {ver or '最新版本'}...")
            if IS_MAC:
                if url.lower().endswith(".dmg"):
                    dst = Path.home() / "Downloads" / f"ClassCastPro_Student_{ver or 'latest'}.dmg"
                    with urllib.request.urlopen(url, timeout=180) as resp, open(dst, "wb") as fp:
                        while True:
                            chunk = resp.read(1048576)
                            if not chunk:
                                break
                            fp.write(chunk)
                    open_path_in_os(dst)
                return
            tmp_dir = Path(os.environ.get("TEMP", str(Path.home())))
            # Clean up older downloaded setup files if unlocked, and always use a unique filename
            # so Windows PermissionError / AV lock on a previous file NEVER blocks an update!
            for old in tmp_dir.glob("ClassCastStudentSetup_update*.exe"):
                try:
                    old.unlink()
                except Exception:
                    pass
            safe_ver = re.sub(r"[^A-Za-z0-9._-]+", "", ver or "latest")
            setup_exe = tmp_dir / f"ClassCastStudentSetup_update_{safe_ver}_{int(time.time())}.exe"
            last_err: Exception | None = None
            for _attempt in range(2):
                try:
                    with urllib.request.urlopen(url, timeout=180) as resp, open(setup_exe, "wb") as fp:
                        while True:
                            chunk = resp.read(1048576)
                            if not chunk:
                                break
                            fp.write(chunk)
                    if setup_exe.exists() and setup_exe.stat().st_size > 1_000_000:
                        last_err = None
                        break
                except Exception as e:
                    last_err = e
                    time.sleep(1.0)
            if last_err is not None:
                raise last_err
            if setup_exe.exists() and setup_exe.stat().st_size > 1_000_000:
                self.bridge.remote_ctrl_mode.emit("shared")
                write_student_maintenance_flag()
                cf = SUBPROCESS_FLAGS
                proc = subprocess.Popen([str(setup_exe), "--silent"], creationflags=cf)
                handed_off = True
                # If the installer finishes without terminating this process (rare edge case), clear the red dot automatically
                def _watch_installer(_p=proc):
                    try:
                        _p.wait()
                    except Exception:
                        pass
                    self._update_in_progress = False
                    try:
                        self.bridge.update_badge_changed.emit(False, "")
                    except Exception:
                        pass
                threading.Thread(target=_watch_installer, daemon=True).start()
        except Exception:
            pass
        finally:
            if not handed_off:
                self._update_in_progress = False
                try:
                    self.bridge.update_badge_changed.emit(False, "")
                except Exception:
                    pass

    def _download_file(self, url: str, fname: str):
        try:
            # Safely percent-encode any non-ASCII (e.g. Chinese) characters in URL path
            parts = urllib.parse.urlsplit(url)
            safe_path = urllib.parse.quote(urllib.parse.unquote(parts.path), safe="/:@!$&'()*+,;=-._~")
            safe_url = urllib.parse.urlunsplit((parts.scheme, parts.netloc, safe_path, parts.query, parts.fragment))

            desktop = Path.home() / "Desktop" / "教师分发文件"
            desktop.mkdir(parents=True, exist_ok=True)
            dest = desktop / Path(fname).name
            if dest.exists():
                try:
                    with open(dest, "ab"):
                        pass
                except PermissionError:
                    stem, suf = dest.stem, dest.suffix
                    for idx in range(2, 1000):
                        cand = desktop / f"{stem} ({idx}){suf}"
                        if not cand.exists():
                            dest = cand
                            break
            with urllib.request.urlopen(safe_url, timeout=300) as resp, open(dest, "wb") as f:
                while True:
                    chunk = resp.read(262144)
                    if not chunk:
                        break
                    f.write(chunk)
            self.bridge.notify.emit("收到老师分发文件", f"已保存到桌面\\教师分发文件\\{dest.name}")
        except Exception as e:
            self.bridge.notify.emit("文件接收失败", str(e))

    def _send_one_heartbeat(self):
        try:
            touch_student_interactive_alive()
            # Re-detect IP if Ethernet/Wi-Fi DHCP completed after boot and rebind multicast listener!
            if self.my_ip.startswith(("127.", "169.254.")) or (self._hb_tick % 10 == 0):
                new_ip = detect_lan_ip()
                if new_ip and not new_ip.startswith(("127.", "169.254.")) and new_ip != self.my_ip:
                    self.my_ip = new_ip
                    self.mac_addr = resolve_mac_via_arp(self.my_ip)
                    try:
                        self.listener.update_local_ip(self.my_ip)
                    except Exception:
                        pass
                    threading.Thread(target=self._refresh_wifi_flag, daemon=True).start()
            elif not self.mac_addr:
                self.mac_addr = resolve_mac_via_arp(self.my_ip)
            self._hb_tick += 1
            payload = {
                "name": self.computer_name,
                "student_note": self.student_note,
                "ip": self.my_ip,
                "mac": self.mac_addr,
                "state": self.state_text,
                "ver": APP_VERSION,
                "admin": is_admin(),
                "is_wifi": self.is_wifi,
                "is_laptop": self.is_laptop,
                "power_sched_ver": self._power_sched_ver,
                "channel": self.channel,
                "hand_raised": self.hand_raised,
                "hand_msg": self.hand_msg,
                "last_seq": self._last_cmd_seq,
            }
            # On Wi-Fi during casting, throttle thumbnail uploads to every 3s to preserve wireless bandwidth!
            send_thumb = (not self.is_wifi) or (not self.casting) or (self._hb_tick % 3 == 0)
            if send_thumb:
                try:
                    jpg = capture_jpeg(max_width=320, quality=45)
                    payload["thumb_b64"] = base64.b64encode(jpg).decode("ascii")
                except Exception:
                    pass
            body = json.dumps(payload).encode("utf-8")
            req = urllib.request.Request(
                f"{self.teacher_http}/api/heartbeat",
                data=body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            raw_resp = urllib.request.urlopen(req, timeout=3.5 if self.is_wifi else 2.0).read()
            self._hb_fail_count = 0
            try:
                data = json.loads(raw_resp.decode("utf-8", errors="ignore"))
                if isinstance(data, dict) and not data.get("ignored_channel"):
                    if "seq" in data:
                        self._last_cmd_seq = int(data["seq"])
                    for cmd_msg in data.get("cmds") or []:
                        if isinstance(cmd_msg, dict):
                            self._dispatch_cmd(cmd_msg)
                    if "group_session_id" in data and self.active_group_info.get("session_id"):
                        live_sid = str(data.get("group_session_id") or "")
                        if live_sid != str(self.active_group_info.get("session_id") or ""):
                            self._dispatch_cmd({"cmd": "GROUP_DISBAND", "reason": "session_mismatch"})
            except Exception:
                pass
        except Exception:
            self._hb_fail_count += 1

    def _push_heartbeat_soon(self, delay: float = 0.5):
        time.sleep(delay)
        self._send_one_heartbeat()

    def _heartbeat_loop(self):
        while not self._stop.is_set():
            self._send_one_heartbeat()
            time.sleep(1.0)


def _run_guard_loop(parent_pid: int) -> None:
    """Lightweight companion process (--guard <pid>): waits on Student main process and immediately relaunches
    it (~1.2s) if a student kills it in Task Manager, while stepping aside cleanly during official update/uninstall.
    """
    guard_mutex = acquire_single_instance("ClassCastProStudentGuardInstance")
    if guard_mutex is None:
        sys.exit(0)
    try:
        if IS_WIN:
            k32 = ctypes.windll.kernel32
            SYNCHRONIZE = 0x00100000
            WAIT_TIMEOUT = 0x00000102
            h_proc = k32.OpenProcess(SYNCHRONIZE, False, int(parent_pid))
            if h_proc:
                try:
                    while True:
                        rc = k32.WaitForSingleObject(h_proc, 500)
                        if rc != WAIT_TIMEOUT:
                            break
                        if is_student_maintenance_active():
                            return
                finally:
                    k32.CloseHandle(h_proc)
            else:
                time.sleep(1.0)
        else:
            while True:
                if is_student_maintenance_active():
                    return
                try:
                    os.kill(int(parent_pid), 0)
                except OSError:
                    break
                time.sleep(0.5)

        if is_student_maintenance_active():
            return
        time.sleep(1.2)
        if is_student_maintenance_active():
            return

        exe = Path(sys.executable)
        if getattr(sys, "frozen", False) and exe.exists():
            cf = (
                subprocess.CREATE_NO_WINDOW
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                | getattr(subprocess, "DETACHED_PROCESS", 0)
            ) if IS_WIN else 0
            subprocess.Popen(
                [str(exe)],
                cwd=str(exe.parent),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=cf,
            )
    except Exception:
        pass


def _run_scheduled_power_task(action: str) -> None:
    """Headless OS Task Scheduler callback (--exec-scheduled-power <wake|shutdown|reboot>).
    - Runs before Qt init with ZERO UI / ZERO notification on the student PC.
    - Re-verifies hardware laptop status & wired-only Ethernet right before acting: laptops & Wi-Fi PCs exit immediately.
    """
    act = str(action or "").strip().lower()
    if act not in ("wake", "shutdown", "reboot"):
        return
    try:
        # Strict double guard: laptops (battery present) or Wi-Fi adapters are NEVER affected!
        if detect_is_laptop_os():
            return
        cur_ip = detect_lan_ip()
        if detect_is_wifi_os(cur_ip):
            return
    except Exception:
        return
    if act == "wake":
        # Windows Task Scheduler <WakeToRun> already woke the PC from Sleep/Hibernate; exit silently.
        return
    if IS_WIN:
        cf = SUBPROCESS_FLAGS
        sysroot = os.environ.get("SystemRoot", r"C:\Windows")
        sd_exe = os.path.join(sysroot, "System32", "shutdown.exe")
        if not os.path.exists(sd_exe):
            sd_exe = "shutdown.exe"
        flag = "/r" if act == "reboot" else "/s"
        try:
            subprocess.run([sd_exe, "/a"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3, creationflags=cf)
        except Exception:
            pass
        try:
            subprocess.run([sd_exe, flag, "/f", "/t", "0"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=6, creationflags=cf)
        except Exception:
            pass
    elif IS_MAC:
        try:
            script = 'tell app "System Events" to restart' if act == "reboot" else 'tell app "System Events" to shut down'
            subprocess.run(["osascript", "-e", script], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
        except Exception:
            pass


def _run_capture_frame_cli(out_path: str) -> None:
    """Headless fast screen capture helper (--capture-frame <out_jpg>) invoked in active console session by --boot-agent.
    Only writes <out_jpg> when a REAL non-black desktop/lock-screen frame is captured, so --boot-agent cleanly
    falls through from winsta0\\default to winsta0\\winlogon when sitting on the Windows Sign-In screen.
    """
    img = None
    try:
        with mss.mss() as local_sct:
            mon = local_sct.monitors[1]
            raw = local_sct.grab(mon)
            img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
    except Exception:
        img = None
    if img is None:
        try:
            g = ImageGrab.grab(all_screens=False)
            if g is not None:
                img = g.convert("RGB")
        except Exception:
            img = None
    if img is None:
        return
    try:
        # Reject solid all-black frames (inactive desktop while Winlogon lock screen is active)
        ext = img.getextrema()
        if all(hi <= 2 for _lo, hi in ext):
            return
        if img.width > 320:
            h = max(1, int(img.height * (320.0 / float(img.width))))
            img = img.resize((320, h), Image.Resampling.BILINEAR)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=50, subsampling=2)
        p = Path(out_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_bytes(buf.getvalue())
        os.replace(tmp, p)
    except Exception:
        pass


def _win_spawn_in_console_session(
    exe_path: Path,
    args: str,
    desktop_name: str = r"winsta0\default",
    use_logged_in_user: bool = False,
    wait_ms: int = 0,
) -> bool:
    """Standard Win32 Session-0 -> Console-Session bridge used by SYSTEM --boot-agent on classroom desktops.
    - When use_logged_in_user=False: duplicates SYSTEM token into active console session (works on Lock/Sign-In Screen!).
    - When use_logged_in_user=True: queries logged-in user token (and linked elevated token if admin) + user env block.
    """
    if not IS_WIN:
        return False
    try:
        import ctypes.wintypes as _wt

        k32 = ctypes.windll.kernel32
        adv = ctypes.windll.advapi32
        wts = ctypes.windll.wtsapi32
        uenv = ctypes.windll.userenv

        k32.WTSGetActiveConsoleSessionId.restype = _wt.DWORD
        sess_id = int(k32.WTSGetActiveConsoleSessionId())
        if sess_id == 0xFFFFFFFF:
            return False

        class _STARTUPINFOW(ctypes.Structure):
            _fields_ = [
                ("cb", _wt.DWORD),
                ("lpReserved", _wt.LPWSTR),
                ("lpDesktop", _wt.LPWSTR),
                ("lpTitle", _wt.LPWSTR),
                ("dwX", _wt.DWORD),
                ("dwY", _wt.DWORD),
                ("dwXSize", _wt.DWORD),
                ("dwYSize", _wt.DWORD),
                ("dwXCountChars", _wt.DWORD),
                ("dwYCountChars", _wt.DWORD),
                ("dwFillAttribute", _wt.DWORD),
                ("dwFlags", _wt.DWORD),
                ("wShowWindow", _wt.WORD),
                ("cbReserved2", _wt.WORD),
                ("lpReserved2", ctypes.POINTER(ctypes.c_byte)),
                ("hStdInput", _wt.HANDLE),
                ("hStdOutput", _wt.HANDLE),
                ("hStdError", _wt.HANDLE),
            ]

        class _PROCESS_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("hProcess", _wt.HANDLE),
                ("hThread", _wt.HANDLE),
                ("dwProcessId", _wt.DWORD),
                ("dwThreadId", _wt.DWORD),
            ]

        k32.GetCurrentProcess.restype = _wt.HANDLE
        k32.CloseHandle.argtypes = [_wt.HANDLE]
        k32.WaitForSingleObject.argtypes = [_wt.HANDLE, _wt.DWORD]
        adv.OpenProcessToken.argtypes = [_wt.HANDLE, _wt.DWORD, ctypes.POINTER(_wt.HANDLE)]
        adv.DuplicateTokenEx.argtypes = [
            _wt.HANDLE, _wt.DWORD, ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.POINTER(_wt.HANDLE),
        ]
        adv.SetTokenInformation.argtypes = [_wt.HANDLE, ctypes.c_int, ctypes.c_void_p, _wt.DWORD]
        adv.GetTokenInformation.argtypes = [
            _wt.HANDLE, ctypes.c_int, ctypes.c_void_p, _wt.DWORD, ctypes.POINTER(_wt.DWORD),
        ]
        wts.WTSQueryUserToken.argtypes = [_wt.DWORD, ctypes.POINTER(_wt.HANDLE)]
        uenv.CreateEnvironmentBlock.argtypes = [ctypes.POINTER(ctypes.c_void_p), _wt.HANDLE, _wt.BOOL]
        uenv.DestroyEnvironmentBlock.argtypes = [ctypes.c_void_p]
        adv.CreateProcessAsUserW.argtypes = [
            _wt.HANDLE, _wt.LPCWSTR, _wt.LPWSTR, ctypes.c_void_p, ctypes.c_void_p,
            _wt.BOOL, _wt.DWORD, ctypes.c_void_p, _wt.LPCWSTR,
            ctypes.POINTER(_STARTUPINFOW), ctypes.POINTER(_PROCESS_INFORMATION),
        ]

        TOKEN_ALL_ACCESS = 0xF01FF
        MAXIMUM_ALLOWED = 0x02000000
        TokenSessionId = 12
        TokenLinkedToken = 19
        CREATE_NO_WINDOW = 0x08000000
        CREATE_UNICODE_ENVIRONMENT = 0x00000400

        h_src = _wt.HANDLE()
        h_dup = _wt.HANDLE()
        h_linked = _wt.HANDLE()
        env_block = ctypes.c_void_p()
        pi = _PROCESS_INFORMATION()

        try:
            if use_logged_in_user:
                if not wts.WTSQueryUserToken(sess_id, ctypes.byref(h_src)):
                    return False
                # Prefer linked elevated token if user is in Administrators (silent HighestAvailable, zero UAC!)
                ret_len = _wt.DWORD(0)
                if adv.GetTokenInformation(h_src, TokenLinkedToken, ctypes.byref(h_linked), ctypes.sizeof(h_linked), ctypes.byref(ret_len)) and h_linked.value:
                    tok_for_dup = h_linked
                else:
                    tok_for_dup = h_src
                if not adv.DuplicateTokenEx(tok_for_dup, MAXIMUM_ALLOWED, None, 2, 1, ctypes.byref(h_dup)):
                    return False
                uenv.CreateEnvironmentBlock(ctypes.byref(env_block), h_dup, False)
            else:
                if not adv.OpenProcessToken(k32.GetCurrentProcess(), TOKEN_ALL_ACCESS, ctypes.byref(h_src)):
                    return False
                if not adv.DuplicateTokenEx(h_src, MAXIMUM_ALLOWED, None, 2, 1, ctypes.byref(h_dup)):
                    return False
                dw_sess = _wt.DWORD(sess_id)
                if not adv.SetTokenInformation(h_dup, TokenSessionId, ctypes.byref(dw_sess), ctypes.sizeof(dw_sess)):
                    return False

            si = _STARTUPINFOW()
            si.cb = ctypes.sizeof(_STARTUPINFOW)
            si.lpDesktop = desktop_name
            si.dwFlags = 0x00000001  # STARTF_USESHOWWINDOW
            si.wShowWindow = 0  # SW_HIDE

            cmdline = f'"{exe_path}"' + (f" {args}" if args else "")
            cmd_buf = ctypes.create_unicode_buffer(cmdline)
            flags = CREATE_NO_WINDOW | (CREATE_UNICODE_ENVIRONMENT if env_block.value else 0)
            ok = bool(
                adv.CreateProcessAsUserW(
                    h_dup,
                    None,
                    cmd_buf,
                    None,
                    None,
                    False,
                    flags,
                    env_block.value if env_block.value else None,
                    str(exe_path.parent),
                    ctypes.byref(si),
                    ctypes.byref(pi),
                )
            )
            if ok and wait_ms > 0 and pi.hProcess:
                k32.WaitForSingleObject(pi.hProcess, int(wait_ms))
            return ok
        finally:
            if pi.hThread:
                k32.CloseHandle(pi.hThread)
            if pi.hProcess:
                k32.CloseHandle(pi.hProcess)
            if env_block.value:
                uenv.DestroyEnvironmentBlock(env_block)
            if h_dup.value:
                k32.CloseHandle(h_dup)
            if h_linked.value:
                k32.CloseHandle(h_linked)
            if h_src.value:
                k32.CloseHandle(h_src)
    except Exception:
        return False


def _run_boot_agent_loop() -> None:
    """Desktop-only OS-boot silent SYSTEM service (--boot-agent):
    1. Immediately exits on laptops (laptops are not required & remain unaffected).
    2. On desktop PCs, runs at OS power-on BEFORE user login: captures real Lock Screen / Console screen
       and reports online + live thumbnail to Teacher PC, while obeying POWER & SYNC_POWER_SCHEDULES.
    3. The moment a user logs into Windows (if interactive GUI isn't running yet), silently launches
       ClassCast学生端.exe directly into the user's desktop session and steps back into 0%-CPU standby.
    """
    if not IS_WIN or detect_is_laptop_os():
        return
    boot_mutex = acquire_single_instance("ClassCastProStudentBootAgent")
    if boot_mutex is None:
        return

    exe_path = Path(sys.executable).resolve()
    is_frozen = getattr(sys, "frozen", False)
    comp_name = os.environ.get("COMPUTERNAME") or socket.gethostname()

    cfg = load_config()
    shared = load_student_boot_config()
    if shared:
        cfg.update(shared)
    channel = max(1, min(32, int(cfg.get("channel", 1))))
    teacher_http = f"http://{cfg.get('teacher_ip', '192.168.1.0')}:{int(cfg.get('http_port', 12345))}"
    student_note = str(cfg.get("student_note") or "").strip()[:32]
    power_sched_ver = str(cfg.get("power_schedules_ver") or "")
    last_seq = -1
    last_launch_mono = 0.0
    my_ip = detect_lan_ip()
    mac_addr = resolve_mac_via_arp(my_ip) if not my_ip.startswith(("127.", "169.254.")) else ""
    tmp_jpg = Path(tempfile.gettempdir()) / "cc_boot_frame.jpg"

    state_lock = threading.Lock()
    listener: MulticastControlListener | None = None

    def _handle_boot_cmd(msg: dict):
        nonlocal teacher_http, channel, power_sched_ver
        cmd = str(msg.get("cmd") or "")
        if cmd == "TEACHER_HELLO":
            u = str(msg.get("http_url") or "").strip()
            if u and u != teacher_http:
                with state_lock:
                    teacher_http = u
                try:
                    p = urllib.parse.urlparse(u)
                    if p.hostname:
                        cfg["teacher_ip"] = p.hostname
                        if p.port:
                            cfg["http_port"] = int(p.port)
                        save_student_boot_config(cfg)
                except Exception:
                    pass
        elif cmd == "POWER":
            act = str(msg.get("action") or "")
            if act in ("shutdown_now", "shutdown", "reboot_now", "reboot"):
                _run_scheduled_power_task("reboot" if "reboot" in act else "shutdown")
        elif cmd == "SYNC_POWER_SCHEDULES":
            scheds = msg.get("schedules") if isinstance(msg.get("schedules"), list) else []
            ver = str(msg.get("ver") or "")
            power_sched_ver = ver
            cfg["power_schedules_ver"] = ver
            save_student_boot_config(cfg)
            is_wifi_now = detect_is_wifi_os(my_ip)
            sync_student_power_tasks(scheds, exe_path, eligible_wired_desktop=(not is_wifi_now))
        elif cmd == "SET_CHANNEL":
            new_ch = max(1, min(32, int(msg.get("target_channel") or msg.get("channel") or channel)))
            if new_ch != channel:
                channel = new_ch
                cfg["channel"] = new_ch
                save_student_boot_config(cfg)
                if listener is not None:
                    listener.switch_channel(new_ch)

    def _ensure_listener(cur_ip: str):
        nonlocal listener
        if listener is None:
            listener = MulticastControlListener(
                channel_to_multicast_ip(channel),
                int(cfg.get("ctrl_port", 12341)),
                cur_ip,
                _handle_boot_cmd,
                channel=channel,
            )
            listener.start()
        elif cur_ip and not cur_ip.startswith(("127.", "169.254.")) and listener.local_ip != cur_ip:
            listener.update_local_ip(cur_ip)

    def _stop_listener():
        nonlocal listener
        if listener is not None:
            try:
                listener.stop()
            except Exception:
                pass
            listener = None

    try:
        while True:
            if is_student_maintenance_active():
                _stop_listener()
                time.sleep(2.0)
                continue

            # If interactive user-session StudentAgent is alive, stay in silent 0%-CPU standby!
            if is_student_interactive_alive(max_age_sec=6.5):
                _stop_listener()
                time.sleep(2.5)
                continue

            # Re-read shared boot config in case interactive app updated teacher_ip/channel/note before logout
            latest = load_student_boot_config()
            if latest:
                t_ip = str(latest.get("teacher_ip") or "")
                h_port = int(latest.get("http_port", 12345))
                if t_ip:
                    teacher_http = f"http://{t_ip}:{h_port}"
                student_note = str(latest.get("student_note") or "").strip()[:32]
                new_ch = max(1, min(32, int(latest.get("channel", channel))))
                if new_ch != channel:
                    channel = new_ch
                    if listener is not None:
                        listener.switch_channel(new_ch)

            # Proactively launch interactive StudentAgent silently if a user IS logged into the console session!
            now_m = time.monotonic()
            if is_frozen and (now_m - last_launch_mono >= 10.0):
                if _win_spawn_in_console_session(exe_path, "", desktop_name=r"winsta0\default", use_logged_in_user=True, wait_ms=0):
                    last_launch_mono = now_m

            # Wait for valid LAN IP
            cur_ip = detect_lan_ip()
            if cur_ip.startswith(("127.", "169.254.")):
                time.sleep(1.0)
                continue
            if cur_ip != my_ip or not mac_addr:
                my_ip = cur_ip
                mac_addr = resolve_mac_via_arp(my_ip)
            _ensure_listener(my_ip)

            # Capture real active console screen (Lock Screen / Desktop) via session-bridged helper
            thumb_b64 = ""
            if is_frozen:
                try:
                    if tmp_jpg.exists():
                        tmp_jpg.unlink()
                except Exception:
                    pass
                for desk in (r"winsta0\default", r"winsta0\winlogon"):
                    if _win_spawn_in_console_session(
                        exe_path,
                        f'--capture-frame "{tmp_jpg}"',
                        desktop_name=desk,
                        use_logged_in_user=False,
                        wait_ms=3000,
                    ) and tmp_jpg.exists() and tmp_jpg.stat().st_size > 1500:
                        try:
                            thumb_b64 = base64.b64encode(tmp_jpg.read_bytes()).decode("ascii")
                            break
                        except Exception:
                            pass

            payload = {
                "name": comp_name,
                "student_note": student_note,
                "ip": my_ip,
                "mac": mac_addr,
                "state": "已开机(待登录)",
                "ver": APP_VERSION,
                "admin": True,
                "is_wifi": detect_is_wifi_os(my_ip),
                "is_laptop": False,
                "power_sched_ver": power_sched_ver,
                "channel": channel,
                "hand_raised": False,
                "hand_msg": "",
                "last_seq": last_seq,
            }
            if thumb_b64:
                payload["thumb_b64"] = thumb_b64
            try:
                body = json.dumps(payload).encode("utf-8")
                req = urllib.request.Request(
                    f"{teacher_http}/api/heartbeat",
                    data=body,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                raw_resp = urllib.request.urlopen(req, timeout=2.5).read()
                data = json.loads(raw_resp.decode("utf-8", errors="ignore"))
                if isinstance(data, dict) and not data.get("ignored_channel"):
                    if "seq" in data:
                        last_seq = int(data["seq"])
                    for cmd_msg in data.get("cmds") or []:
                        if isinstance(cmd_msg, dict):
                            _handle_boot_cmd(cmd_msg)
            except Exception:
                pass
            time.sleep(2.0)
    finally:
        _stop_listener()


def _handoff_terminate_old_student_pid(old_pid: int, timeout_sec: float = 4.0) -> None:
    """When freshly launched with Admin elevation (--wait-old-pid), cleanly terminate the previous
    non-elevated Student PID and wait for it to release port :12346 and the single-instance mutex."""
    if not IS_WIN or old_pid <= 0 or old_pid == os.getpid() or kernel32 is None:
        return
    try:
        _, _, exe_bn = _inspect_pid_security(old_pid)
        low = (exe_bn or "").lower()
        if low and not any(tok in low for tok in ("classcast", "python")):
            return
    except Exception:
        pass
    try:
        hp = kernel32.OpenProcess(0x00100001, False, int(old_pid))  # SYNCHRONIZE | PROCESS_TERMINATE
        if hp:
            try:
                kernel32.TerminateProcess(hp, 0)
                kernel32.WaitForSingleObject(hp, int(max(500, timeout_sec * 1000)))
            finally:
                kernel32.CloseHandle(hp)
    except Exception:
        try:
            subprocess.run(
                ["taskkill", "/F", "/PID", str(old_pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=4,
                creationflags=SUBPROCESS_FLAGS,
            )
        except Exception:
            pass
    time.sleep(0.25)


def main():
    if len(sys.argv) >= 3 and sys.argv[1] == "--capture-frame":
        _run_capture_frame_cli(sys.argv[2])
        sys.exit(0)
    if len(sys.argv) >= 2 and sys.argv[1] == "--boot-agent":
        try:
            _run_boot_agent_loop()
        except Exception:
            pass
        sys.exit(0)
    if len(sys.argv) >= 3 and sys.argv[1] == "--exec-scheduled-power":
        try:
            _run_scheduled_power_task(sys.argv[2])
        except Exception:
            pass
        sys.exit(0)
    if len(sys.argv) >= 3 and sys.argv[1] == "--guard":
        try:
            _run_guard_loop(int(sys.argv[2]))
        except Exception:
            pass
        sys.exit(0)
    if IS_WIN:
        if "--wait-old-pid" in sys.argv:
            try:
                idx = sys.argv.index("--wait-old-pid")
                if idx + 1 < len(sys.argv):
                    _handoff_terminate_old_student_pid(int(sys.argv[idx + 1]))
            except Exception:
                pass
        if "--register-elevated-task" in sys.argv and is_admin() and getattr(sys, "frozen", False):
            try:
                register_autostart_task(STUDENT_TASK_NAME, Path(sys.executable), highest=True, interactive_elevate=False)
            except Exception:
                pass
        try:
            # Suppress blocking OS critical/DLL error dialogs (inherited by child mpv.exe!)
            ctypes.windll.kernel32.SetErrorMode(0x0001 | 0x0002)
        except Exception:
            pass
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("ClassCast.Pro.Student.4")
        except Exception:
            pass
    mutex = acquire_single_instance("ClassCastProStudentSingleInstance")
    if mutex is None and IS_WIN and "--wait-old-pid" in sys.argv:
        # Retry briefly while Windows closes the old process handle
        for _ in range(15):
            time.sleep(0.2)
            mutex = acquire_single_instance("ClassCastProStudentSingleInstance")
            if mutex is not None:
                break
    if mutex is None:
        sys.exit(0)
    app = QApplication(sys.argv)
    ico_path = get_app_icon_path("student.ico")
    if ico_path.exists():
        app.setWindowIcon(QIcon(str(ico_path)))
    app.setQuitOnLastWindowClosed(False)
    agent = StudentAgent(app)
    agent._single_mutex = mutex

    def _cleanup():
        if IS_WIN and user32 is not None:
            try:
                user32.UnregisterHotKey(None, 1001)
            except Exception:
                pass
        agent._stop.set()
        agent._uninstall_cast_lock_hook()
        agent.listener.stop()
        agent.remote_srv.stop()
        agent._kill_mpv()

    app.aboutToQuit.connect(_cleanup)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
