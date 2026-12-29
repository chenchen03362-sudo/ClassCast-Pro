import collections
import ctypes
import math
import os
import re
import shutil
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

import numpy as np

from common.platform_utils import (
    IS_MAC,
    IS_WIN,
    SUBPROCESS_FLAGS,
    find_ffmpeg_bin,
    list_avfoundation_screens,
    list_mac_audio_devices,
)
from common.protocol import get_app_root


def _enumerate_dxgi_outputs() -> list[tuple[int, int, int, int, int]]:
    """Return attached DXGI outputs as [(output_idx, left, top, width, height), ...] in physical desktop pixels."""
    if os.name != "nt":
        return []
    outputs: list[tuple[int, int, int, int, int]] = []
    try:
        from ctypes import wintypes

        class _GUID(ctypes.Structure):
            _fields_ = [
                ("Data1", ctypes.c_ulong),
                ("Data2", ctypes.c_ushort),
                ("Data3", ctypes.c_ushort),
                ("Data4", ctypes.c_ubyte * 8),
            ]

        class _DXGI_OUTPUT_DESC(ctypes.Structure):
            _fields_ = [
                ("DeviceName", ctypes.c_wchar * 32),
                ("DesktopCoordinates", wintypes.RECT),
                ("AttachedToDesktop", wintypes.BOOL),
                ("Rotation", ctypes.c_int),
                ("Monitor", wintypes.HMONITOR),
            ]

        def _vtbl(obj, idx, restype, *argtypes):
            vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
            return ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vtbl[idx])

        iid = _GUID(0x770AAE78, 0xF26F, 0x4DBA, (ctypes.c_ubyte * 8)(0xA8, 0x29, 0x25, 0x3C, 0x83, 0xD1, 0xB3, 0x87))
        dxgi = ctypes.windll.dxgi
        factory = ctypes.c_void_p()
        if dxgi.CreateDXGIFactory1(ctypes.byref(iid), ctypes.byref(factory)) != 0 or not factory:
            return []
        try:
            enum_adapters1 = _vtbl(factory, 12, ctypes.c_long, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p))
            adapter = ctypes.c_void_p()
            if enum_adapters1(factory, 0, ctypes.byref(adapter)) != 0 or not adapter:
                return []
            try:
                enum_outputs = _vtbl(adapter, 7, ctypes.c_long, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p))
                for idx in range(16):
                    out = ctypes.c_void_p()
                    if enum_outputs(adapter, idx, ctypes.byref(out)) != 0 or not out:
                        break
                    try:
                        desc = _DXGI_OUTPUT_DESC()
                        _vtbl(out, 7, ctypes.c_long, ctypes.POINTER(_DXGI_OUTPUT_DESC))(out, ctypes.byref(desc))
                        r = desc.DesktopCoordinates
                        if desc.AttachedToDesktop and (r.right - r.left) > 0 and (r.bottom - r.top) > 0:
                            outputs.append((idx, int(r.left), int(r.top), int(r.right - r.left), int(r.bottom - r.top)))
                    finally:
                        _vtbl(out, 2, ctypes.c_ulong)(out)
            finally:
                _vtbl(adapter, 2, ctypes.c_ulong)(adapter)
        finally:
            _vtbl(factory, 2, ctypes.c_ulong)(factory)
    except Exception:
        return []
    return outputs


def normalize_capture_region(region) -> Optional[list[int]]:
    """Validate and normalize [x, y, w, h] capture region to even H.264/NVENC-safe dimensions (>=160x120)."""
    if not isinstance(region, (list, tuple)) or len(region) != 4:
        return None
    try:
        x, y, w, h = [int(round(float(v))) for v in region]
    except Exception:
        return None
    if w < 64 or h < 64:
        return None
    w = max(160, w - (w % 2))
    h = max(120, h - (h % 2))
    return [x, y, w, h]


def _resolve_region_for_dda(region: list[int]) -> tuple[Optional[int], int, int, int, int]:
    """Match a global physical capture region [rx, ry, rw, rh] to a single DXGI output_idx for zero-copy ddagrab.
    Returns (output_idx, rel_x, rel_y, w, h) if completely inside one monitor, else (None, rx, ry, w, h) for gdigrab.
    """
    rx, ry, rw, rh = region
    outputs = _enumerate_dxgi_outputs()
    for idx, mx, my, mw, mh in outputs:
        # Allow 2px tolerance at monitor edges and clamp safely inside the monitor bounds
        if (
            rx >= mx - 2
            and ry >= my - 2
            and (rx + rw) <= (mx + mw + 2)
            and (ry + rh) <= (my + mh + 2)
            and rw <= mw
            and rh <= mh
        ):
            ox = max(0, min(mw - rw, rx - mx))
            oy = max(0, min(mh - rh, ry - my))
            return idx, ox, oy, rw, rh
    return None, rx, ry, rw, rh


def _resolve_dda_output_idx(mon_rect) -> Optional[int]:
    """Match a monitor [x, y, w, h] to its exact DXGI output_idx for zero-copy GPU ddagrab."""
    if os.name != "nt" or not mon_rect or len(mon_rect) != 4:
        return None
    mx, my, mw, mh = [int(v) for v in mon_rect]
    for idx, ox, oy, ow, oh in _enumerate_dxgi_outputs():
        if ox == mx and oy == my and ow == mw and oh == mh:
            return idx
    return None


def find_ffmpeg() -> str:
    found = find_ffmpeg_bin(get_app_root())
    if found is not None:
        return str(found)
    hint = "bin\\ffmpeg.exe" if IS_WIN else "ffmpeg（可通过 brew install ffmpeg 安装）"
    raise FileNotFoundError(f"未找到 ffmpeg，请确认 {hint} 存在。")


_PA_LOCK = threading.Lock()
_SHARED_PA = None
_PA_ACTIVE_USERS = 0
_SHARED_PA_SIG: Optional[tuple] = None


def _get_win_audio_topology_sig() -> tuple[int, str]:
    """Return live Windows audio topology signature (waveOut_count, default_render_endpoint_id).

    Bypasses PortAudio's frozen initialization cache so Bluetooth speakers (e.g. SRS-XB22 Stereo),
    HDMI monitors, or USB headphones connected/switched after app startup are detected immediately!
    """
    if not IS_WIN:
        return (-1, "")
    n_out = -1
    try:
        n_out = int(ctypes.windll.winmm.waveOutGetNumDevs())
    except Exception:
        n_out = -1
    dev_id_str = ""
    try:
        import uuid as _uuid

        ole32 = ctypes.windll.ole32
        hr_co = ole32.CoInitializeEx(None, 0x0)
        did_co = hr_co in (0, 1)  # S_OK or S_FALSE
        try:
            class _GUID(ctypes.Structure):
                _fields_ = [
                    ("Data1", ctypes.c_ulong),
                    ("Data2", ctypes.c_ushort),
                    ("Data3", ctypes.c_ushort),
                    ("Data4", ctypes.c_ubyte * 8),
                ]

            def _mk_guid(s: str) -> _GUID:
                u = _uuid.UUID(s)
                return _GUID(u.time_low, u.time_mid, u.time_hi_version, (ctypes.c_ubyte * 8)(*u.bytes[8:]))

            def _vt(obj, idx, restype, *argtypes):
                v = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
                return ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(v[idx])

            clsid = _mk_guid("{BCDE0395-E52F-467C-8E3D-C4579291692E}")
            iid = _mk_guid("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
            enum_p = ctypes.c_void_p()
            if ole32.CoCreateInstance(ctypes.byref(clsid), None, 23, ctypes.byref(iid), ctypes.byref(enum_p)) == 0 and enum_p:
                try:
                    dev_p = ctypes.c_void_p()
                    if _vt(enum_p, 4, ctypes.c_long, ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p))(enum_p, 0, 0, ctypes.byref(dev_p)) == 0 and dev_p:
                        try:
                            wid = ctypes.c_wchar_p()
                            if _vt(dev_p, 5, ctypes.c_long, ctypes.POINTER(ctypes.c_wchar_p))(dev_p, ctypes.byref(wid)) == 0 and wid.value:
                                dev_id_str = str(wid.value)
                                ole32.CoTaskMemFree(wid)
                        finally:
                            _vt(dev_p, 2, ctypes.c_ulong)(dev_p)
                finally:
                    _vt(enum_p, 2, ctypes.c_ulong)(enum_p)
        finally:
            if did_co:
                try:
                    ole32.CoUninitialize()
                except Exception:
                    pass
    except Exception:
        pass
    return (n_out, dev_id_str)


def _get_shared_pa(force_refresh_if_idle: bool = False):
    global _SHARED_PA, _SHARED_PA_SIG
    import pyaudiowpatch as pyaudio

    cur_sig = _get_win_audio_topology_sig()
    if _SHARED_PA is not None and _PA_ACTIVE_USERS == 0 and (force_refresh_if_idle or cur_sig != _SHARED_PA_SIG):
        try:
            _SHARED_PA.terminate()
        except Exception:
            pass
        _SHARED_PA = None
    if _SHARED_PA is None:
        _SHARED_PA = pyaudio.PyAudio()
        _SHARED_PA_SIG = cur_sig
    return _SHARED_PA


def _acquire_shared_pa():
    global _PA_ACTIVE_USERS
    p = _get_shared_pa()
    _PA_ACTIVE_USERS += 1
    return p


def _release_shared_pa() -> None:
    global _PA_ACTIVE_USERS
    _PA_ACTIVE_USERS = max(0, _PA_ACTIVE_USERS - 1)


def _refresh_shared_pa_if_sole():
    """Safely recycle PortAudio when THIS feeder is the sole active user (refreshes newly plugged Bluetooth/USB devices)."""
    global _SHARED_PA, _SHARED_PA_SIG
    import pyaudiowpatch as pyaudio

    cur_sig = _get_win_audio_topology_sig()
    if _PA_ACTIVE_USERS <= 1:
        if _SHARED_PA is not None:
            try:
                _SHARED_PA.terminate()
            except Exception:
                pass
            _SHARED_PA = None
        _SHARED_PA = pyaudio.PyAudio()
        _SHARED_PA_SIG = cur_sig
    return _SHARED_PA


def list_audio_devices() -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """Return (loopback_devices, mic_devices) as [(device_name_key, display_label), ...]."""
    if IS_MAC or not IS_WIN:
        return list_mac_audio_devices()
    loopbacks: list[tuple[str, str]] = [("", "自动跟随系统默认扬声器（多通道全覆盖）")]
    mics: list[tuple[str, str]] = [("", "自动跟随系统默认麦克风")]
    try:
        import pyaudiowpatch as pyaudio

        with _PA_LOCK:
            p = _get_shared_pa(force_refresh_if_idle=True)
            wasapi = p.get_host_api_info_by_type(pyaudio.paWASAPI)
            seen_lb: set[str] = set()
            for dev in p.get_loopback_device_info_generator():
                name = str(dev.get("name", "")).strip()
                if name and name not in seen_lb:
                    seen_lb.add(name)
                    loopbacks.append((name, name))
            seen_mic: set[str] = set()
            for i in range(p.get_device_count()):
                dev = p.get_device_info_by_index(i)
                if (
                    dev.get("hostApi") == wasapi["index"]
                    and dev.get("maxInputChannels", 0) > 0
                    and not dev.get("isLoopbackDevice", False)
                ):
                    name = str(dev.get("name", "")).strip()
                    if name and name not in seen_mic:
                        seen_mic.add(name)
                        mics.append((name, name))
    except Exception:
        pass
    return loopbacks, mics


class NamedPipeWriter:
    """Cross-platform outbound named pipe (Windows CreateNamedPipeW / macOS POSIX FIFO)."""

    def __init__(self, pipe_name: str):
        self.pipe_name = pipe_name
        self._connected = False
        self._closed = False
        self._fp = None
        if IS_WIN:
            self._k32 = ctypes.windll.kernel32
            self._k32.CreateNamedPipeW.argtypes = [
                ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32,
                ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32,
                ctypes.c_uint32, ctypes.c_void_p,
            ]
            self._k32.CreateNamedPipeW.restype = ctypes.c_void_p
            self._k32.ConnectNamedPipe.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            self._k32.WriteFile.argtypes = [
                ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32,
                ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p,
            ]
            self._k32.CloseHandle.argtypes = [ctypes.c_void_p]
            PIPE_ACCESS_OUTBOUND = 0x00000002
            self._handle = self._k32.CreateNamedPipeW(
                pipe_name, PIPE_ACCESS_OUTBOUND, 0, 1, 65536, 65536, 0, None
            )
            if not self._handle or self._handle == ctypes.c_void_p(-1).value:
                raise OSError(f"CreateNamedPipeW failed for {pipe_name}")
        else:
            self._handle = None
            try:
                if os.path.exists(pipe_name):
                    os.unlink(pipe_name)
                os.mkfifo(pipe_name)
            except Exception as e:
                raise OSError(f"mkfifo failed for {pipe_name}: {e}")

    def wait_connected(self) -> bool:
        if self._closed:
            return False
        if not self._connected:
            if IS_WIN:
                ok = self._k32.ConnectNamedPipe(self._handle, None)
                err = self._k32.GetLastError()
                if ok or err == 535:  # ERROR_PIPE_CONNECTED
                    self._connected = True
                else:
                    return False
            else:
                try:
                    self._fp = open(self.pipe_name, "wb", buffering=0)
                    self._connected = True
                except Exception:
                    return False
        return True

    def write(self, data: bytes) -> int:
        if self._closed or not self._connected:
            raise BrokenPipeError("Named pipe closed")
        if IS_WIN:
            written = ctypes.c_uint32(0)
            ok = self._k32.WriteFile(self._handle, data, len(data), ctypes.byref(written), None)
            if not ok:
                raise BrokenPipeError("WriteFile failed")
            return int(written.value)
        if self._fp is None:
            raise BrokenPipeError("FIFO closed")
        return int(self._fp.write(data))

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            if IS_WIN:
                try:
                    self._k32.CloseHandle(self._handle)
                except Exception:
                    pass
            else:
                if self._fp is not None:
                    try:
                        self._fp.close()
                    except Exception:
                        pass
                    self._fp = None
                try:
                    if os.path.exists(self.pipe_name):
                        os.unlink(self.pipe_name)
                except Exception:
                    pass


class NamedPipeReader:
    """Cross-platform inbound named pipe (Windows CreateNamedPipeW / macOS POSIX FIFO) for Wi-Fi sub-stream."""

    def __init__(self, pipe_name: str):
        self.pipe_name = pipe_name
        self._closed = False
        self._fp = None
        if IS_WIN:
            self._k32 = ctypes.windll.kernel32
            self._k32.CreateNamedPipeW.argtypes = [
                ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32,
                ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32,
                ctypes.c_uint32, ctypes.c_void_p,
            ]
            self._k32.CreateNamedPipeW.restype = ctypes.c_void_p
            self._k32.ConnectNamedPipe.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            self._k32.ReadFile.argtypes = [
                ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32,
                ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p,
            ]
            self._k32.CloseHandle.argtypes = [ctypes.c_void_p]
            PIPE_ACCESS_INBOUND = 0x00000001
            self._handle = self._k32.CreateNamedPipeW(
                pipe_name, PIPE_ACCESS_INBOUND, 0, 1, 524288, 524288, 0, None
            )
            if not self._handle or self._handle == ctypes.c_void_p(-1).value:
                raise OSError(f"CreateNamedPipeW(INBOUND) failed for {pipe_name}")
        else:
            self._handle = None
            try:
                if os.path.exists(pipe_name):
                    os.unlink(pipe_name)
                os.mkfifo(pipe_name)
            except Exception as e:
                raise OSError(f"mkfifo failed for {pipe_name}: {e}")

    def pump_to(self, callback: Callable[[bytes], None], chunk_size: int = 3760) -> None:
        try:
            if IS_WIN:
                ok = self._k32.ConnectNamedPipe(self._handle, None)
                err = self._k32.GetLastError()
                if not ok and err != 535:
                    return
                buf = ctypes.create_string_buffer(chunk_size)
                rd = ctypes.c_uint32(0)
                while not self._closed:
                    ok_r = self._k32.ReadFile(self._handle, buf, chunk_size, ctypes.byref(rd), None)
                    if not ok_r or rd.value == 0:
                        break
                    try:
                        callback(buf.raw[: rd.value])
                    except Exception:
                        pass
            else:
                with open(self.pipe_name, "rb", buffering=0) as fp:
                    self._fp = fp
                    fd = fp.fileno()
                    while not self._closed:
                        data = os.read(fd, chunk_size)
                        if not data:
                            break
                        try:
                            callback(data)
                        except Exception:
                            pass
        except Exception:
            pass
        finally:
            self.close()

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            if IS_WIN:
                try:
                    self._k32.CloseHandle(self._handle)
                except Exception:
                    pass
            else:
                if self._fp is not None:
                    try:
                        self._fp.close()
                    except Exception:
                        pass
                    self._fp = None
                try:
                    if os.path.exists(self.pipe_name):
                        os.unlink(self.pipe_name)
                except Exception:
                    pass


class _CallbackPipe:
    """File-like sink forwarding raw 10ms PCM chunks directly to TeacherHttpServer without FFmpeg AAC encoding."""

    def __init__(self, callback: Callable[[bytes], None]):
        self._cb = callback
        self._closed = False

    def write(self, data: bytes) -> int:
        if self._closed:
            raise BrokenPipeError("CallbackPipe closed")
        self._cb(data)
        return len(data)

    def close(self) -> None:
        self._closed = True


class MicVoiceProcessor:
    """Broadcast-grade real-time 48kHz microphone hum/buzz suppressor + voice clarity & AGC (10ms hop, pure NumPy).
    Runs ONLY on the microphone track BEFORE mixing with digital system loopback audio, so computer video/music
    remains 100% lossless hi-fi while analog 3.5mm motherboard 50Hz AC buzz (50/150/250/350/...Hz) is crushed >40 dB
    and quiet teacher speech is cleanly boosted to ~-16 dBFS without pumping background noise.
    """

    def __init__(self, sample_rate: int = 48000, hop: int = 480):
        self.sr = int(sample_rate)
        self.hop = int(hop)
        self.n_fft = self.hop * 4  # 1920 @ 48kHz -> exact 25.0 Hz bin spacing
        self.n_bins = self.n_fft // 2 + 1
        self.win = np.hanning(self.n_fft).astype(np.float32)
        self.ola_norm = 1.5
        self.in_buf = np.zeros(self.n_fft, dtype=np.float32)
        self.out_buf = np.zeros(self.n_fft, dtype=np.float32)

        # Stage 1: Adaptive 50Hz periodic waveform canceller (960 samples = 20ms @ 48kHz)
        self.hum_period = max(16, int(round(self.sr / 50.0)))
        self.hum_tpl = np.zeros(self.hum_period, dtype=np.float32)
        self.hum_phase = 0

        # Stage 2: 2nd-order 95Hz Butterworth HPF (removes DC + sub-80Hz rumble + residual 50Hz fundamental)
        w0 = 2.0 * math.pi * 95.0 / self.sr
        cw, sw = math.cos(w0), math.sin(w0)
        alpha = sw / (2.0 * 0.70710678)
        a0 = 1.0 + alpha
        self._b0 = ((1.0 + cw) * 0.5) / a0
        self._b1 = (-(1.0 + cw)) / a0
        self._b2 = ((1.0 + cw) * 0.5) / a0
        self._a1 = (-2.0 * cw) / a0
        self._a2 = (1.0 - alpha) / a0
        self._z1 = 0.0
        self._z2 = 0.0

        self.freqs = np.fft.rfftfreq(self.n_fft, 1.0 / self.sr).astype(np.float32)
        df = self.sr / float(self.n_fft)

        # Clean speech EQ: steep cut <95Hz, gentle +2dB vocal presence @ 2.4 kHz, smooth hiss rolloff >7.5 kHz (-20dB by 12kHz)
        eq = np.clip((self.freqs - 80.0) / 40.0, 0.0, 1.0).astype(np.float32) ** 2
        pres = np.exp(-0.5 * ((self.freqs - 2400.0) / 1000.0) ** 2).astype(np.float32)
        eq *= (1.0 + 0.25 * pres)
        hi = self.freqs > 7500.0
        eq[hi] *= np.clip(1.0 - 0.90 * (self.freqs[hi] - 7500.0) / 4500.0, 0.10, 1.0)
        self.eq_curve = eq.astype(np.float32)

        # 50Hz odd harmonics (50..1950Hz) + low even harmonics (100, 200, 300Hz)
        self.hum_core = np.zeros(self.n_bins, dtype=bool)
        self.hum_near = np.zeros(self.n_bins, dtype=bool)
        for fh in list(range(50, 2000, 100)) + [100, 200, 300]:
            b = int(round(fh / df))
            if 0 <= b < self.n_bins:
                self.hum_core[b] = True
                for d in (-1, 0, 1):
                    if 0 <= b + d < self.n_bins:
                        self.hum_near[b + d] = True
        self.vad_mask = (self.freqs >= 275.0) & (self.freqs <= 3800.0) & (~self.hum_near)

        # Per-bin minimum-statistics noise PSD tracker (Martin bias compensation B_min=2.6)
        self._min_ring = np.full((12, self.n_bins), 1e12, dtype=np.float32)
        self._min_cur = np.full(self.n_bins, 1e12, dtype=np.float32)
        self._min_slot = 0
        self._min_cnt = 0
        self.noise_psd: Optional[np.ndarray] = None
        self.smooth_psd: Optional[np.ndarray] = None
        self.prev_clean_psd = np.zeros(self.n_bins, dtype=np.float32)
        self.prev_gain = np.ones(self.n_bins, dtype=np.float32)
        self.frame_idx = 0

        # 1D non-hum voice-band energy floor tracker (ultra-low variance -> zero false gate triggers!)
        self._band_min_ring = np.full(15, 1e12, dtype=np.float64)
        self._band_min_cur = 1e12
        self._band_slot = 0
        self._band_cnt = 0
        self.band_floor = 1e-6

        self.agc_gain = 2.5
        self.gate_gain = 0.012
        self.speech_hold = 0

    def _apply_hpf(self, x: np.ndarray) -> np.ndarray:
        b0, b1, b2, a1, a2 = self._b0, self._b1, self._b2, self._a1, self._a2
        z1, z2 = self._z1, self._z2
        out = np.empty_like(x)
        for k in range(len(x)):
            xk = float(x[k])
            yk = b0 * xk + z1
            z1 = b1 * xk - a1 * yk + z2
            z2 = b2 * xk - a2 * yk
            out[k] = yk
        self._z1, self._z2 = z1, z2
        return out

    def _cancel_50hz_periodic(self, x: np.ndarray, is_quiet: bool) -> np.ndarray:
        n = len(x)
        p = self.hum_period
        start = self.hum_phase
        idx = (np.arange(n) + start) % p
        self.hum_phase = (start + n) % p

        tpl = self.hum_tpl[idx]
        err = x - tpl
        if self.frame_idx < 40:
            alpha, lim = 0.20, 0.20
        elif is_quiet:
            alpha, lim = 0.16, 0.05
        else:
            alpha, lim = 0.03, 0.012
        self.hum_tpl[idx] = tpl + alpha * np.clip(err, -lim, lim)
        if start == 0:
            self.hum_tpl -= float(np.mean(self.hum_tpl))
        return err

    def process_stereo_i16(self, stereo_i16: np.ndarray) -> np.ndarray:
        n = len(stereo_i16)
        if n == 0:
            return stereo_i16
        mono = 0.5 * (stereo_i16[:, 0].astype(np.float32) + stereo_i16[:, 1].astype(np.float32)) / 32768.0
        if n == self.hop:
            out_m = self._process_hop(mono)
        else:
            out_m = np.zeros(n, dtype=np.float32)
            pos = 0
            while pos < n:
                end = min(n, pos + self.hop)
                chunk = mono[pos:end]
                if len(chunk) < self.hop:
                    pad = np.zeros(self.hop, dtype=np.float32)
                    pad[: len(chunk)] = chunk
                    out_m[pos:end] = self._process_hop(pad)[: len(chunk)]
                else:
                    out_m[pos:end] = self._process_hop(chunk)
                pos = end
        out_i16 = np.clip(out_m * 32767.0, -32768.0, 32767.0).astype(np.int16)
        return np.repeat(out_i16[:, None], 2, axis=1)

    def _process_hop(self, x_hop: np.ndarray) -> np.ndarray:
        x_dehum = self._cancel_50hz_periodic(x_hop, is_quiet=(self.speech_hold == 0))
        xf = self._apply_hpf(x_dehum)

        h = self.hop
        self.in_buf[:-h] = self.in_buf[h:]
        self.in_buf[-h:] = xf
        spec = np.fft.rfft(self.in_buf * self.win)
        psd = (spec.real * spec.real + spec.imag * spec.imag).astype(np.float32) + 1e-12

        self.frame_idx += 1
        # Wait until STFT window is 100% filled (frame_idx >= 4) before locking initial noise floor
        if self.frame_idx < 4 or self.smooth_psd is None:
            self.smooth_psd = psd.copy()
            self.noise_psd = psd * 1.4
            self._min_cur = psd.copy()
            self._min_ring[:] = psd
            be = float(np.sum(psd[self.vad_mask]))
            self.band_floor = max(be * 1.4, 1e-9)
            self._band_min_cur = be
            self._band_min_ring[:] = be
        else:
            self.smooth_psd = 0.72 * self.smooth_psd + 0.28 * psd
            np.minimum(self._min_cur, self.smooth_psd, out=self._min_cur)
            self._min_cnt += 1
            if self._min_cnt >= 20:
                self._min_ring[self._min_slot] = self._min_cur
                self._min_slot = (self._min_slot + 1) % len(self._min_ring)
                self._min_cur = self.smooth_psd.copy()
                self._min_cnt = 0
            min_est = np.minimum(np.min(self._min_ring, axis=0), self._min_cur) * 2.6
            alpha_up = np.where(self.hum_near, 0.16, 0.06)
            alpha_n = np.where(min_est < self.noise_psd, 0.22, alpha_up)
            self.noise_psd = (1.0 - alpha_n) * self.noise_psd + alpha_n * min_est

            be = float(np.sum(self.smooth_psd[self.vad_mask]))
            if be < self._band_min_cur:
                self._band_min_cur = be
            self._band_cnt += 1
            if self._band_cnt >= 20:
                self._band_min_ring[self._band_slot] = self._band_min_cur
                self._band_slot = (self._band_slot + 1) % len(self._band_min_ring)
                self._band_min_cur = be
                self._band_cnt = 0
            b_est = min(float(np.min(self._band_min_ring)), self._band_min_cur) * 1.45
            b_alpha = 0.20 if b_est < self.band_floor else 0.06
            self.band_floor = (1.0 - b_alpha) * self.band_floor + b_alpha * b_est

        band_snr = float(np.sum(self.smooth_psd[self.vad_mask])) / (self.band_floor + 1e-12)
        inst_snr = float(np.sum(psd[self.vad_mask])) / (self.band_floor + 1e-12)

        # Decision-Directed Ephraim-Malah Wiener suppression (zero metallic musical noise)
        post_snr = psd / (self.noise_psd + 1e-12)
        over_sub = np.where(self.hum_core, 3.8, np.where(self.hum_near, 2.6, 1.6)).astype(np.float32)
        inst_prior = np.maximum(post_snr - over_sub, 0.0)
        prior_snr = 0.90 * (self.prev_clean_psd / (self.noise_psd + 1e-12)) + 0.10 * inst_prior
        g_wiener = prior_snr / (1.0 + prior_snr)

        g_floor = np.where(self.hum_core, 0.005, np.where(self.hum_near, 0.015, 0.022)).astype(np.float32)
        gain = np.maximum(g_wiener, g_floor)
        g_sm = gain.copy()
        g_sm[1:-1] = np.where(self.hum_near[1:-1], gain[1:-1], 0.15 * gain[:-2] + 0.70 * gain[1:-1] + 0.15 * gain[2:])
        gain = 0.30 * self.prev_gain + 0.70 * g_sm
        self.prev_gain = gain

        clean_spec = spec * gain
        self.prev_clean_psd = (clean_spec.real * clean_spec.real + clean_spec.imag * clean_spec.imag).astype(np.float32)
        clean_spec *= self.eq_curve

        frame_out = np.fft.irfft(clean_spec, n=self.n_fft).astype(np.float32) * self.win / self.ola_norm
        self.out_buf += frame_out
        y_hop = self.out_buf[:h].copy()
        self.out_buf[:-h] = self.out_buf[h:]
        self.out_buf[-h:] = 0.0

        hop_rms = float(np.sqrt(np.mean(y_hop * y_hop)) + 1e-9)
        hop_pk = float(np.max(np.abs(y_hop)))
        is_speech = (band_snr > 2.6 and hop_rms > 0.0010) or (inst_snr > 4.0 and band_snr > 1.7 and hop_rms > 0.0012)
        if is_speech:
            self.speech_hold = 30  # 300ms natural vocal hangover so word endings never chop
        elif self.speech_hold > 0:
            self.speech_hold -= 1

        # Smooth soft gate: 1.0 during speech, 0.012 (-38 dB) during silence
        target_gate = 1.0 if self.speech_hold > 0 else 0.012
        g_rate = 0.55 if target_gate > self.gate_gain else 0.06
        self.gate_gain += g_rate * (target_gate - self.gate_gain)

        # Conservative, feedback-safe voice-only AGC (target -18.4 dBFS, max +16.9 dB, instant peak guard!)
        target_rms = 0.12
        if hop_pk * self.agc_gain > 0.60:
            desired = max(0.5, 0.55 / max(hop_pk, 1e-6))
            self.agc_gain += 0.35 * (desired - self.agc_gain)
        elif is_speech and band_snr > 3.5 and hop_rms > 0.003:
            desired = min(7.0, max(0.6, target_rms / hop_rms))
            a_rate = 0.18 if desired < self.agc_gain else 0.03
            self.agc_gain += a_rate * (desired - self.agc_gain)

        # 100% continuous smooth limiter (unity slope at 0, saturates smoothly at +/-0.88, ZERO frame-edge step jump!)
        y_out = 0.88 * np.tanh((y_hop * (self.agc_gain * self.gate_gain)) / 0.88)
        return np.clip(y_out, -0.95, 0.95)


class WasapiDualAudioFeeder:
    """Single-PyAudio WASAPI loopback + mic mixer outputting 1 or 2 independent 48kHz stereo s16le pipes."""

    def __init__(
        self,
        target_pipe,
        mode: str = "both",
        loopback_name: str = "",
        mic_name: str = "",
        target_rate: int = 48000,
        secondary_pipe=None,
        secondary_mode: str = "none",
        mic_denoise: bool = True,
    ):
        self.target_pipe = target_pipe
        self.mode = mode  # "both" | "loopback" | "mic"
        self.secondary_pipe = secondary_pipe
        self.secondary_mode = secondary_mode  # "none" | "both" | "loopback" | "mic"
        self.loopback_name = (loopback_name or "").strip()
        self.mic_name = (mic_name or "").strip()
        self.sample_rate = target_rate
        self.channels = 2
        self.mic_denoise = bool(mic_denoise)
        self._mode_lock = threading.Lock()
        self._mode_dirty = threading.Event()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def set_mode(self, new_mode: str) -> None:
        """Atomically switch primary audio mode ('both'|'loopback'|'mic'|'none') live without breaking the pipe."""
        m = str(new_mode or "none").strip().lower()
        if m not in ("both", "loopback", "mic", "none"):
            m = "none"
        with self._mode_lock:
            if self.mode == m:
                return
            self.mode = m
        self._mode_dirty.set()

    def start(self) -> bool:
        if IS_WIN:
            try:
                import pyaudiowpatch as pyaudio  # noqa: F401
            except Exception:
                return False
        else:
            try:
                import sounddevice as sd  # noqa: F401
            except Exception:
                return False
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop.set()
        for pipe in (self.target_pipe, self.secondary_pipe):
            if isinstance(pipe, NamedPipeWriter) and not pipe._connected:
                try:
                    with open(pipe.pipe_name, "rb"):
                        pass
                except Exception:
                    pass

    @staticmethod
    def _to_stereo_48k(raw: bytes, in_ch: int, in_rate: int, target_rate: int, prev_tail=None, is_float32: bool = False):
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
        if in_rate != target_rate and len(stereo) > 0:
            n_in = len(stereo)
            n_out = max(1, int(round(n_in * target_rate / float(in_rate))))
            if prev_tail is not None and len(prev_tail) == 1:
                # Boundary-continuous resampling using previous chunk's final sample (zero 100Hz seam ticks on 44.1kHz Bluetooth!)
                # Exact step-invariant grid: k=0 sits at (-1 + step) right after prev_tail(-1), k=n_out-1 lands exactly on (n_in - 1).
                ext = np.concatenate([prev_tail, stereo], axis=0).astype(np.float32)
                x_old = np.arange(-1, n_in, dtype=np.float32)
                x_new = -1.0 + (np.arange(1, n_out + 1, dtype=np.float32) * (float(n_in) / float(n_out)))
                left = np.interp(x_new, x_old, ext[:, 0])
                right = np.interp(x_new, x_old, ext[:, 1])
            elif n_in > 1:
                x_old = np.arange(n_in, dtype=np.float32)
                x_new = np.linspace(0.0, float(n_in - 1), n_out, dtype=np.float32)
                left = np.interp(x_new, x_old, stereo[:, 0].astype(np.float32))
                right = np.interp(x_new, x_old, stereo[:, 1].astype(np.float32))
            else:
                left = np.full(n_out, float(stereo[0, 0]), dtype=np.float32)
                right = np.full(n_out, float(stereo[0, 1]), dtype=np.float32)
            stereo = np.stack([left, right], axis=1).clip(-32768, 32767).astype(np.int16)
        return stereo

    def _pick_loopbacks(self, p, wasapi) -> list[dict]:
        """Select loopback capture endpoint(s).
        - If loopback_name is explicitly pinned in Settings, open that endpoint (with default fallback).
        - If auto (''), open ALL active wideband (>=16kHz, non-Hands-Free) loopback endpoints simultaneously
          with Windows' actual default playback endpoint FIRST! Idle WASAPI loopback endpoints fire 0 callbacks
          (0% CPU), while audio playing on Bluetooth speaker, HDMI monitor, Realtek, or virtual audio is ALWAYS captured!
        """
        all_lbs = list(p.get_loopback_device_info_generator())
        if not all_lbs:
            return []
        if self.loopback_name:
            for d in all_lbs:
                if d["name"] == self.loopback_name or self.loopback_name in d["name"]:
                    return [d]
        def_lb = None
        try:
            def_lb = p.get_default_wasapi_loopback()
        except Exception:
            try:
                default_spk = p.get_device_info_by_index(wasapi["defaultOutputDevice"])
                for d in all_lbs:
                    if default_spk["name"] in d["name"]:
                        def_lb = d
                        break
            except Exception:
                def_lb = None

        wideband = [
            d for d in all_lbs
            if int(d.get("defaultSampleRate", 0)) >= 16000
            and "hands-free" not in str(d.get("name", "")).lower()
        ]
        pool = wideband if wideband else all_lbs
        ordered: list[dict] = []
        seen_idx: set[int] = set()
        if def_lb is not None:
            di = int(def_lb.get("index", -1))
            if di >= 0:
                ordered.append(def_lb)
                seen_idx.add(di)
        for d in pool:
            di = int(d.get("index", -1))
            if di >= 0 and di not in seen_idx:
                ordered.append(d)
                seen_idx.add(di)
        return ordered[:6]

    def _pick_loopback(self, p, wasapi):
        lbs = self._pick_loopbacks(p, wasapi)
        return lbs[0] if lbs else None

    def _pick_mic(self, p, wasapi):
        all_mics = []
        for i in range(p.get_device_count()):
            d = p.get_device_info_by_index(i)
            if (
                d.get("hostApi") == wasapi["index"]
                and d.get("maxInputChannels", 0) > 0
                and not d.get("isLoopbackDevice", False)
            ):
                all_mics.append(d)
        if not all_mics:
            return None
        if self.mic_name:
            for d in all_mics:
                if d["name"] == self.mic_name or self.mic_name in d["name"]:
                    return d
        try:
            default_in = p.get_device_info_by_index(wasapi["defaultInputDevice"])
            for d in all_mics:
                if d["index"] == default_in["index"] or default_in["name"] in d["name"]:
                    return d
        except Exception:
            pass
        return all_mics[0]

    def _run(self) -> None:
        use_pa = IS_WIN
        pyaudio = None
        sd = None
        if use_pa:
            import pyaudiowpatch as pyaudio
        else:
            import sounddevice as sd

        p = None
        pa_acquired = False
        lb_slots: list[dict] = []  # [{"buf": deque, "len": [0], "primed": [False], "tail": [None], "stream": obj, "idx": int}]
        mic_stream_ref = [None]
        streams = []
        try:
            def _active_wants() -> tuple[str, bool, bool]:
                with self._mode_lock:
                    cur_m = self.mode
                modes_now = {cur_m}
                if self.secondary_pipe is not None and self.secondary_mode != "none":
                    modes_now.add(self.secondary_mode)
                return cur_m, (("loopback" in modes_now) or ("both" in modes_now)), (("mic" in modes_now) or ("both" in modes_now))

            cur_mode, want_lb, want_mic = _active_wants()
            target_rate = self.sample_rate
            tick_frames = 480  # 10ms @ 48kHz for minimal muxer audio/video interleave latency
            prime_frames = tick_frames * 2  # 20ms jitter cushion absorbs 13ms WASAPI callback jitter with ZERO underrun zeros!
            max_buf_frames = target_rate // 10  # cap drift at 100ms

            lb_lock = threading.Lock()
            mic_buf: collections.deque = collections.deque()
            mic_lock = threading.Lock()
            mic_len = [0]
            mic_primed = [False]
            mic_prev_tail = [None]

            def _push_pcm(buf, lock, cur_len, prev_tail_ref, raw: bytes, in_ch: int, in_rate: int, is_float32: bool = False):
                try:
                    # Capture exact pre-resampling raw tail sample for boundary-free 44.1k->48k interpolation
                    if is_float32:
                        arr_f = np.frombuffer(raw, dtype=np.float32)
                        if in_ch <= 1:
                            next_tail = np.clip(np.repeat(arr_f[-1:, None], 2, axis=1) * 32767.0, -32768.0, 32767.0).astype(np.int16).copy() if len(arr_f) > 0 else None
                        else:
                            fr = len(arr_f) // in_ch
                            next_tail = np.clip(arr_f[(fr - 1) * in_ch : fr * in_ch][:2].reshape(1, 2) * 32767.0, -32768.0, 32767.0).astype(np.int16).copy() if fr > 0 else None
                    else:
                        arr_raw = np.frombuffer(raw, dtype=np.int16)
                        if in_ch <= 1:
                            next_tail = np.repeat(arr_raw[-1:, None], 2, axis=1).copy() if len(arr_raw) > 0 else None
                        else:
                            fr = len(arr_raw) // in_ch
                            next_tail = arr_raw[(fr - 1) * in_ch : fr * in_ch][:2].reshape(1, 2).copy() if fr > 0 else None
                    st = self._to_stereo_48k(raw, in_ch, in_rate, target_rate, prev_tail=prev_tail_ref[0], is_float32=is_float32)
                    if next_tail is not None:
                        prev_tail_ref[0] = next_tail
                    if len(st) > 0:
                        with lock:
                            buf.append(st)
                            cur_len[0] += len(st)
                            while cur_len[0] > max_buf_frames and len(buf) > 1:
                                dropped = buf.popleft()
                                cur_len[0] -= len(dropped)
                except Exception:
                    pass

            def _make_cb(buf, lock, cur_len, prev_tail_ref, in_ch, in_rate, is_float32: bool = False):
                def _cb(in_data, frame_count, time_info, status):
                    _push_pcm(buf, lock, cur_len, prev_tail_ref, in_data, in_ch, in_rate, is_float32=is_float32)
                    return (None, pyaudio.paContinue)
                return _cb

            def _make_sd_cb(buf, lock, cur_len, prev_tail_ref, in_ch, in_rate):
                def _cb(indata, frames, time_info, status):
                    _push_pcm(buf, lock, cur_len, prev_tail_ref, bytes(indata), in_ch, in_rate, is_float32=False)
                return _cb

            def _pull(buf, lock, cur_len, primed_ref, n: int):
                with lock:
                    if not primed_ref[0]:
                        if cur_len[0] < prime_frames:
                            return None
                        primed_ref[0] = True
                    if cur_len[0] == 0:
                        primed_ref[0] = False
                        return None
                    parts = []
                    need = n
                    while need > 0 and buf:
                        head = buf[0]
                        if len(head) <= need:
                            parts.append(buf.popleft())
                            cur_len[0] -= len(head)
                            need -= len(head)
                        else:
                            parts.append(head[:need])
                            buf[0] = head[need:]
                            cur_len[0] -= need
                            need = 0
                out = np.concatenate(parts, axis=0) if len(parts) > 1 else parts[0].copy()
                if len(out) < n:
                    # Stream went silent/underran: smoothly ramp trailing samples to 0 (no hard discontinuity click!)
                    primed_ref[0] = False
                    fade_n = min(64, len(out))
                    if fade_n > 1:
                        ramp = np.linspace(1.0, 0.0, fade_n, dtype=np.float32)[:, None]
                        out[-fade_n:] = (out[-fade_n:].astype(np.float32) * ramp).astype(np.int16)
                    pad = np.zeros((n - len(out), 2), dtype=np.int16)
                    out = np.concatenate([out, pad], axis=0)
                return out

            def _pull_all_loopbacks(n: int):
                with lb_lock:
                    slots_snap = list(lb_slots)
                active_arrays = []
                for sl in slots_snap:
                    arr = _pull(sl["buf"], lb_lock, sl["len"], sl["primed"], n)
                    if arr is not None:
                        active_arrays.append(arr)
                if not active_arrays:
                    return None
                if len(active_arrays) == 1:
                    return active_arrays[0]
                acc = np.zeros((n, 2), dtype=np.float32)
                for arr in active_arrays:
                    acc += arr.astype(np.float32)
                acc = 31000.0 * np.tanh(acc / 31000.0)
                return np.clip(acc, -32768.0, 32767.0).astype(np.int16)

            def _close_stream_safe(st_obj):
                if st_obj is None:
                    return
                try:
                    if hasattr(st_obj, "stop_stream"):
                        st_obj.stop_stream()
                    else:
                        st_obj.stop()
                except Exception:
                    pass
                try:
                    st_obj.close()
                except Exception:
                    pass

            def _is_stream_alive(st_obj) -> bool:
                if st_obj is None:
                    return False
                try:
                    if hasattr(st_obj, "is_active"):
                        return bool(st_obj.is_active())
                    return bool(getattr(st_obj, "active", True))
                except Exception:
                    return False

            def _close_all_lb_slots() -> None:
                with lb_lock:
                    old = list(lb_slots)
                    lb_slots.clear()
                for sl in old:
                    _close_stream_safe(sl.get("stream"))

            def _has_alive_lb() -> bool:
                with lb_lock:
                    return any(_is_stream_alive(sl.get("stream")) for sl in lb_slots)

            opened_topo_sig = [None]

            def _open_audio_streams(reinit_pa: bool = False) -> None:
                nonlocal p, pa_acquired, cur_mode, want_lb, want_mic
                cur_mode, want_lb, want_mic = _active_wants()
                if not want_lb:
                    _close_all_lb_slots()
                if not want_mic and mic_stream_ref[0] is not None:
                    _close_stream_safe(mic_stream_ref[0])
                    mic_stream_ref[0] = None
                    with mic_lock:
                        mic_buf.clear()
                        mic_len[0] = 0
                        mic_primed[0] = False
                        mic_prev_tail[0] = None
                if not want_lb and not want_mic:
                    return
                if use_pa and pyaudio is not None:
                    try:
                        with _PA_LOCK:
                            if not pa_acquired:
                                p = _acquire_shared_pa()
                                pa_acquired = True
                            elif reinit_pa:
                                _close_all_lb_slots()
                                _close_stream_safe(mic_stream_ref[0])
                                mic_stream_ref[0] = None
                                p = _refresh_shared_pa_if_sole()
                            opened_topo_sig[0] = _get_win_audio_topology_sig()
                            wasapi = p.get_host_api_info_by_type(pyaudio.paWASAPI)
                            if want_lb and (reinit_pa or not _has_alive_lb()):
                                _close_all_lb_slots()
                                lb_cands = self._pick_loopbacks(p, wasapi)
                                new_slots = []
                                for cand in lb_cands:
                                    lb_ch = max(1, int(cand.get("maxInputChannels") or 2))
                                    lb_rate = int(cand.get("defaultSampleRate") or 48000)
                                    slot = {
                                        "buf": collections.deque(),
                                        "len": [0],
                                        "primed": [False],
                                        "tail": [None],
                                        "stream": None,
                                        "idx": int(cand["index"]),
                                    }
                                    for fmt, is_f32 in ((pyaudio.paInt16, False), (pyaudio.paFloat32, True)):
                                        try:
                                            s_lb = p.open(
                                                format=fmt,
                                                channels=lb_ch,
                                                rate=lb_rate,
                                                input=True,
                                                input_device_index=int(cand["index"]),
                                                frames_per_buffer=max(128, int(lb_rate * 0.01)),
                                                stream_callback=_make_cb(
                                                    slot["buf"], lb_lock, slot["len"], slot["tail"], lb_ch, lb_rate, is_float32=is_f32
                                                ),
                                            )
                                            s_lb.start_stream()
                                            slot["stream"] = s_lb
                                            new_slots.append(slot)
                                            break
                                        except Exception:
                                            continue
                                with lb_lock:
                                    lb_slots.extend(new_slots)

                            if want_mic and not _is_stream_alive(mic_stream_ref[0]):
                                _close_stream_safe(mic_stream_ref[0])
                                mic_stream_ref[0] = None
                                mic = self._pick_mic(p, wasapi)
                                if mic is not None:
                                    mic_ch = max(1, int(mic.get("maxInputChannels") or 1))
                                    mic_rate = int(mic.get("defaultSampleRate") or 48000)
                                    for fmt, is_f32 in ((pyaudio.paInt16, False), (pyaudio.paFloat32, True)):
                                        try:
                                            s_mic = p.open(
                                                format=fmt,
                                                channels=mic_ch,
                                                rate=mic_rate,
                                                input=True,
                                                input_device_index=int(mic["index"]),
                                                frames_per_buffer=max(128, int(mic_rate * 0.01)),
                                                stream_callback=_make_cb(
                                                    mic_buf, mic_lock, mic_len, mic_prev_tail, mic_ch, mic_rate, is_float32=is_f32
                                                ),
                                            )
                                            s_mic.start_stream()
                                            mic_stream_ref[0] = s_mic
                                            break
                                        except Exception:
                                            continue
                    except Exception:
                        pass
                elif sd is not None:
                    try:
                        all_devs = sd.query_devices()

                        def _pick_sd_dev(wanted_name: str, is_lb: bool):
                            cands = [(i, d) for i, d in enumerate(all_devs) if int(d.get("max_input_channels", 0)) > 0]
                            if wanted_name:
                                for i, d in cands:
                                    if wanted_name in str(d.get("name", "")):
                                        return i, d
                            if is_lb:
                                for i, d in cands:
                                    if any(k in str(d.get("name", "")).lower() for k in ("blackhole", "soundflower", "loopback", "virtual")):
                                        return i, d
                                return None
                            try:
                                def_in = sd.default.device[0]
                                if def_in is not None and def_in >= 0:
                                    return int(def_in), all_devs[int(def_in)]
                            except Exception:
                                pass
                            return cands[0] if cands else None

                        if want_lb and not _has_alive_lb():
                            _close_all_lb_slots()
                            picked = _pick_sd_dev(self.loopback_name, True)
                            if picked is not None:
                                idx, d = picked
                                try:
                                    in_ch = min(2, max(1, int(d.get("max_input_channels", 2))))
                                    in_rate = int(d.get("default_samplerate", 48000))
                                    slot = {
                                        "buf": collections.deque(),
                                        "len": [0],
                                        "primed": [False],
                                        "tail": [None],
                                        "stream": None,
                                        "idx": int(idx),
                                    }
                                    s_lb = sd.RawInputStream(
                                        samplerate=in_rate, channels=in_ch, dtype="int16",
                                        device=idx, blocksize=max(128, int(in_rate * 0.01)),
                                        callback=_make_sd_cb(slot["buf"], lb_lock, slot["len"], slot["tail"], in_ch, in_rate),
                                    )
                                    s_lb.start()
                                    slot["stream"] = s_lb
                                    with lb_lock:
                                        lb_slots.append(slot)
                                except Exception:
                                    pass
                        if want_mic and not _is_stream_alive(mic_stream_ref[0]):
                            _close_stream_safe(mic_stream_ref[0])
                            mic_stream_ref[0] = None
                            picked = _pick_sd_dev(self.mic_name, False)
                            if picked is not None:
                                idx, d = picked
                                try:
                                    in_ch = min(2, max(1, int(d.get("max_input_channels", 1))))
                                    in_rate = int(d.get("default_samplerate", 48000))
                                    s_mic = sd.RawInputStream(
                                        samplerate=in_rate, channels=in_ch, dtype="int16",
                                        device=idx, blocksize=max(128, int(in_rate * 0.01)),
                                        callback=_make_sd_cb(mic_buf, mic_lock, mic_len, mic_prev_tail, in_ch, in_rate),
                                    )
                                    s_mic.start()
                                    mic_stream_ref[0] = s_mic
                                except Exception:
                                    pass
                    except Exception:
                        pass

            # Open audio input devices FIRST so audio starts aligned with video frame 0!
            _open_audio_streams()

            prime = b"\x00" * (tick_frames * 2 * 2)
            if self.target_pipe is not None:
                if isinstance(self.target_pipe, NamedPipeWriter):
                    if not self.target_pipe.wait_connected():
                        self.target_pipe.close()
                        return
                try:
                    self.target_pipe.write(prime)
                except Exception:
                    try:
                        self.target_pipe.close()
                    except Exception:
                        pass
                    return

            if self.secondary_pipe is not None:
                if isinstance(self.secondary_pipe, NamedPipeWriter):
                    if not self.secondary_pipe.wait_connected():
                        self.secondary_pipe.close()
                        self.secondary_pipe = None
                if self.secondary_pipe is not None:
                    try:
                        self.secondary_pipe.write(prime)
                    except Exception:
                        try:
                            self.secondary_pipe.close()
                        except Exception:
                            pass
                        self.secondary_pipe = None

            silence = b"\x00" * (tick_frames * 2 * 2)
            keepalive_silence = b"\x00" * (tick_frames * 2 * 2 * 2)  # 20ms silent keepalive (3840B) for muted cast
            mic_proc = MicVoiceProcessor(sample_rate=target_rate, hop=tick_frames) if self.mic_denoise else None

            def _mix_for(mode_key: str, lb_pcm, mic_pcm) -> bytes:
                if mode_key == "both":
                    if lb_pcm is not None and mic_pcm is not None:
                        mixed = (lb_pcm.astype(np.float32) * 0.90) + mic_pcm.astype(np.float32)
                        # Continuous soft-knee mix ceiling (unity slope near 0, ZERO step jump at peak!)
                        mixed = 31000.0 * np.tanh(mixed / 31000.0)
                        return np.clip(mixed, -32768.0, 32767.0).astype(np.int16).tobytes()
                    if lb_pcm is not None:
                        return lb_pcm.tobytes()
                    if mic_pcm is not None:
                        return mic_pcm.tobytes()
                    return silence
                if mode_key == "loopback":
                    return lb_pcm.tobytes() if lb_pcm is not None else silence
                if mode_key == "mic":
                    return mic_pcm.tobytes() if mic_pcm is not None else silence
                return silence

            # Request 1ms Windows timer precision so sleep() is accurate without 100% CPU busy-spinning the GIL!
            _winmm = None
            if os.name == "nt":
                try:
                    _winmm = ctypes.windll.winmm
                    _winmm.timeBeginPeriod(1)
                except Exception:
                    _winmm = None

            tick_sec = tick_frames / float(target_rate)
            next_t = time.perf_counter()
            last_health_chk = next_t
            last_mute_ka = next_t
            is_cb_pipe = isinstance(self.target_pipe, _CallbackPipe) and self.secondary_pipe is None
            try:
                while not self._stop.is_set():
                    if self._mode_dirty.is_set():
                        self._mode_dirty.clear()
                        _open_audio_streams(reinit_pa=False)
                        next_t = time.perf_counter()

                    now = time.perf_counter()
                    # When live-casting in muted ('none') mode over _CallbackPipe, stay completely idle
                    # (0% audio CPU, ~2.5 KB/s silent keepalive every 1.5s) until Teacher clicks Unmute!
                    if is_cb_pipe and cur_mode == "none":
                        if (now - last_mute_ka) >= 1.5:
                            last_mute_ka = now
                            try:
                                self.target_pipe.write(keepalive_silence)
                            except (BrokenPipeError, OSError, ValueError):
                                break
                        self._mode_dirty.wait(timeout=0.05)
                        continue

                    if now < next_t:
                        rem = next_t - now
                        if rem > 0.002:
                            time.sleep(rem - 0.001)
                        else:
                            time.sleep(0.0005)
                        continue
                    next_t += tick_sec
                    if now - next_t > 0.2:
                        next_t = now

                    # Periodically heal disconnected/hot-plugged WASAPI loopback/mic devices (incl. Bluetooth speaker!)
                    if (now - last_health_chk) >= 2.5:
                        last_health_chk = now
                        topo_changed = bool(use_pa and opened_topo_sig[0] is not None and _get_win_audio_topology_sig() != opened_topo_sig[0])
                        if topo_changed:
                            _open_audio_streams(reinit_pa=True)
                        elif (want_lb and not _has_alive_lb()) or (want_mic and not _is_stream_alive(mic_stream_ref[0])):
                            _open_audio_streams(reinit_pa=False)

                    try:
                        lb_pcm = _pull_all_loopbacks(tick_frames) if want_lb else None
                        mic_pcm = _pull(mic_buf, mic_lock, mic_len, mic_primed, tick_frames) if want_mic else None
                        if mic_pcm is not None and mic_proc is not None:
                            mic_pcm = mic_proc.process_stereo_i16(mic_pcm)
                        out_primary = _mix_for(cur_mode, lb_pcm, mic_pcm)
                        out_secondary = _mix_for(self.secondary_mode, lb_pcm, mic_pcm) if self.secondary_pipe is not None else None
                    except Exception:
                        out_primary = silence
                        out_secondary = silence if self.secondary_pipe is not None else None

                    try:
                        if self.target_pipe is not None:
                            self.target_pipe.write(out_primary)
                        if self.secondary_pipe is not None and out_secondary is not None:
                            self.secondary_pipe.write(out_secondary)
                    except (BrokenPipeError, OSError, ValueError):
                        break
            finally:
                if _winmm is not None:
                    try:
                        _winmm.timeEndPeriod(1)
                    except Exception:
                        pass
        except Exception:
            pass
        finally:
            # Close pipes FIRST so FFmpeg receives immediate EOF and flushes MP4 in <100ms
            for pipe in (self.target_pipe, self.secondary_pipe):
                if pipe is not None:
                    try:
                        pipe.close()
                    except Exception:
                        pass
            _close_all_lb_slots()
            for st in (mic_stream_ref[0], *streams):
                _close_stream_safe(st)
            if pa_acquired:
                with _PA_LOCK:
                    _release_shared_pa()


# Backwards compatibility alias
WasapiLoopbackFeeder = WasapiDualAudioFeeder


RECORD_QUALITY_PRESETS = {
    "720p_std":   {"label": "标清省空间 (720p · ~4M H.264)",           "codec": "h264_nvenc", "scale": "1280:720", "cq": "26", "maxrate": "5M",  "bufsize": "10M"},
    "1080p_std":  {"label": "高清均衡 (1080p · ~8M H.264 推荐)",       "codec": "h264_nvenc", "scale": "",         "cq": "23", "maxrate": "10M", "bufsize": "20M"},
    "1080p_hd":   {"label": "超清高画质 (1080p · ~16M H.264)",         "codec": "h264_nvenc", "scale": "",         "cq": "19", "maxrate": "18M", "bufsize": "36M"},
    "orig_ultra": {"label": "原画极清 (原分辨率 · ~28M H.264)",        "codec": "h264_nvenc", "scale": "",         "cq": "16", "maxrate": "32M", "bufsize": "64M"},
    "1080p_hevc": {"label": "超清小体积 (原分辨率 · H.265 省40%空间)", "codec": "hevc_nvenc", "scale": "",         "cq": "21", "maxrate": "14M", "bufsize": "28M"},
}

RECORD_NAME_MODES = [
    ("prefix_datetime",  "前缀 + 日期时间（例：课堂录屏_20261213_210530.mp4）"),
    ("date_prefix_time", "日期 + 前缀 + 时间（例：2026-12-13_课堂录屏_21-05-30.mp4）"),
    ("prefix_seq",       "前缀 + 自动递增序号（例：课堂录屏_第001节.mp4）"),
    ("date_folder",      "按日期自动分文件夹（例：2026-12-13\\课堂录屏_210530.mp4）"),
    ("custom",           "自定义模板（支持 {前缀} {日期} {时间} {序号}）"),
]


def _sanitize_filename(name: str, fallback: str = "课堂录屏") -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", (name or "").strip()).strip(" .")
    return cleaned or fallback


def get_default_record_dir(cfg: dict) -> Path:
    cfg_rdir = (cfg.get("record_dir") or "").strip()
    return Path(cfg_rdir) if cfg_rdir else (Path.home() / "Desktop" / "课堂录屏")


def build_record_path(cfg: dict, record_dir: Optional[Path] = None, ensure_dir: bool = True) -> Path:
    now = datetime.now()
    base_dir = record_dir or get_default_record_dir(cfg)
    mode = cfg.get("record_name_mode", "prefix_datetime")
    prefix = _sanitize_filename(cfg.get("record_prefix", "课堂录屏"), "课堂录屏")
    date_compact = now.strftime("%Y%m%d")
    date_dash = now.strftime("%Y-%m-%d")
    time_compact = now.strftime("%H%M%S")
    time_dash = now.strftime("%H-%M-%S")

    target_dir = base_dir / date_dash if mode == "date_folder" else base_dir
    if ensure_dir:
        target_dir.mkdir(parents=True, exist_ok=True)

    def _next_seq(stem_builder) -> Path:
        for seq in range(1, 10000):
            cand = target_dir / f"{_sanitize_filename(stem_builder(seq), prefix)}.mp4"
            if not cand.exists():
                return cand
        return target_dir / f"{prefix}_{date_compact}_{time_compact}.mp4"

    if mode == "date_prefix_time":
        stem = f"{date_dash}_{prefix}_{time_dash}"
        path = target_dir / f"{_sanitize_filename(stem, prefix)}.mp4"
    elif mode == "prefix_seq":
        return _next_seq(lambda seq: f"{prefix}_第{seq:03d}节")
    elif mode == "date_folder":
        stem = f"{prefix}_{time_compact}"
        path = target_dir / f"{_sanitize_filename(stem, prefix)}.mp4"
    elif mode == "custom":
        tpl = (cfg.get("record_custom_pattern") or "{前缀}_{日期}_{时间}").strip()
        if "{序号}" in tpl:
            return _next_seq(
                lambda seq: tpl.replace("{前缀}", prefix)
                .replace("{日期}", date_dash)
                .replace("{时间}", time_dash)
                .replace("{序号}", f"{seq:03d}")
            )
        stem = (
            tpl.replace("{前缀}", prefix)
            .replace("{日期}", date_dash)
            .replace("{时间}", time_dash)
        )
        path = target_dir / f"{_sanitize_filename(stem, prefix)}.mp4"
    else:
        stem = f"{prefix}_{date_compact}_{time_compact}"
        path = target_dir / f"{_sanitize_filename(stem, prefix)}.mp4"

    # Never overwrite an existing recording if triggered twice in the same second
    if path.exists():
        base_stem = path.stem
        for i in range(2, 1000):
            alt = target_dir / f"{base_stem}_{i}.mp4"
            if not alt.exists():
                return alt
    return path


_FINALIZE_LOCK = threading.Lock()
_FINALIZING_PATHS: set[str] = set()
_ACTIVE_FINALIZE_THREADS: set[threading.Thread] = set()


_HYBRID_MP4_CACHE: dict[str, bool] = {}
_HYBRID_MP4_LOCK = threading.Lock()


def recording_staging_path(final_mp4: Path) -> Path:
    """Hidden non-.mp4 staging path used while FFmpeg is actively writing a recording.

    Prevents Windows Explorer / mfmp4srcsnk.dll / Windows Search from ever inspecting or caching
    blank duration on an incomplete MP4 before finalization completes!
    """
    name = final_mp4.name
    if name.startswith(".") and name.lower().endswith(".ccrec"):
        return final_mp4
    return final_mp4.with_name(f".{name}.ccrec")


def staging_to_final_mp4(path: Path) -> Optional[Path]:
    """Map hidden staging '.foo.mp4.ccrec' back to its final visible 'foo.mp4' path."""
    name = path.name
    if name.startswith(".") and name.lower().endswith(".mp4.ccrec"):
        return path.with_name(name[1 : -len(".ccrec")])
    return None


def recording_active_file(final_mp4: Optional[Path]) -> Optional[Path]:
    """Return whichever recording file currently exists on disk (hidden .ccrec staging or final .mp4)."""
    if final_mp4 is None:
        return None
    st = recording_staging_path(final_mp4)
    if st.exists():
        return st
    if final_mp4.exists():
        return final_mp4
    return None


def _set_win_hidden_attr(path: Path, hidden: bool) -> None:
    """Set or clear Windows FILE_ATTRIBUTE_HIDDEN so in-progress .ccrec files stay invisible while final .mp4 is always visible."""
    if not IS_WIN or not path:
        return
    try:
        import ctypes as _ct

        k32 = _ct.windll.kernel32
        p_str = str(path)
        attrs = int(k32.GetFileAttributesW(p_str))
        if attrs == -1 or attrs == 0xFFFFFFFF:
            return
        FILE_ATTRIBUTE_HIDDEN = 0x02
        FILE_ATTRIBUTE_NORMAL = 0x80
        new_attrs = (attrs | FILE_ATTRIBUTE_HIDDEN) if hidden else (attrs & ~FILE_ATTRIBUTE_HIDDEN)
        if new_attrs == 0:
            new_attrs = FILE_ATTRIBUTE_NORMAL
        if new_attrs != attrs:
            k32.SetFileAttributesW(p_str, new_attrs)
    except Exception:
        pass


def _notify_shell_mp4_ready(mp4_path: Path, created: bool = True) -> None:
    """Notify Windows Explorer Shell immediately so open folders show exact MP4 duration & bitrate without F5."""
    if not IS_WIN or not mp4_path:
        return
    try:
        import ctypes as _ct

        shell32 = _ct.windll.shell32
        SHCNE_CREATE = 0x00000002
        SHCNE_UPDATEDIR = 0x00001000
        SHCNE_UPDATEITEM = 0x00002000
        SHCNF_PATHW = 0x0005
        SHCNF_FLUSH = 0x1000
        p_res = mp4_path.resolve()
        p_str = str(p_res)
        d_str = str(p_res.parent)
        if created:
            shell32.SHChangeNotify(SHCNE_CREATE, SHCNF_PATHW, p_str, None)
        shell32.SHChangeNotify(SHCNE_UPDATEITEM, SHCNF_PATHW, p_str, None)
        shell32.SHChangeNotify(SHCNE_UPDATEDIR, SHCNF_PATHW | SHCNF_FLUSH, d_str, None)
    except Exception:
        pass


def _ffmpeg_supports_hybrid_mp4(ffmpeg: str) -> bool:
    """Return True if this FFmpeg build supports OBS-style '-movflags +hybrid_fragmented' (FFmpeg >= 7.0)."""
    key = str(ffmpeg)
    with _HYBRID_MP4_LOCK:
        if key in _HYBRID_MP4_CACHE:
            return _HYBRID_MP4_CACHE[key]
    supported = False
    try:
        r = subprocess.run(
            [ffmpeg, "-hide_banner", "-h", "muxer=mp4"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=6,
            creationflags=SUBPROCESS_FLAGS,
        )
        out = r.stdout.decode("utf-8", errors="ignore")
        supported = ("hybrid_fragmented" in out) and ("movie_timescale" in out)
    except Exception:
        supported = False
    with _HYBRID_MP4_LOCK:
        _HYBRID_MP4_CACHE[key] = supported
    return supported


def _record_mp4_mux_args(ffmpeg: str) -> list[str]:
    """Return crash-proof MP4 mux flags:
    - Modern FFmpeg (>=7.0): OBS Hybrid MP4 (-movflags +hybrid_fragmented -movie_timescale 1000):
      writes 1s crash-safe fragments while recording, then converts IN-PLACE (<20ms, zero copy!)
      to a standard non-fragmented mvhd-v0 (timescale=1000) MP4 on clean stop!
    - Legacy FFmpeg: standard fragmented MP4 converted to faststart + movie_timescale 1000 on stop.
    """
    if _ffmpeg_supports_hybrid_mp4(ffmpeg):
        return [
            "-flush_packets", "1",
            "-f", "mp4",
            "-movflags", "+hybrid_fragmented+frag_keyframe",
            "-frag_duration", "500000",
            "-movie_timescale", "1000",
        ]
    return [
        "-flush_packets", "1",
        "-f", "mp4",
        "-movflags", "+frag_keyframe+empty_moov+default_base_moof",
        "-frag_duration", "1000000",
    ]


def mp4_inspect_header(mp4_path: Path) -> dict:
    """Fast (<0.5ms) pure-Python MP4 box parser returning {valid, has_moof, mvhd_ver, mvhd_timescale, mvhd_dur}."""
    res = {"valid": False, "has_moof": False, "mvhd_ver": -1, "mvhd_timescale": 0, "mvhd_dur": -1.0}
    try:
        if not mp4_path or not mp4_path.exists():
            return res
        fsize = mp4_path.stat().st_size
        if fsize < 1024:
            return res
        import struct as _struct

        with open(mp4_path, "rb") as fh:
            pos = 0
            boxes_seen = 0
            while pos + 8 <= fsize and boxes_seen < 64:
                fh.seek(pos)
                hdr = fh.read(8)
                if len(hdr) < 8:
                    break
                sz, btype = _struct.unpack(">I4s", hdr)
                hl = 8
                if sz == 1:
                    ext = fh.read(8)
                    if len(ext) < 8:
                        break
                    sz = _struct.unpack(">Q", ext)[0]
                    hl = 16
                elif sz == 0:
                    sz = fsize - pos
                if sz < hl:
                    break
                boxes_seen += 1
                if btype == b"ftyp":
                    res["valid"] = True
                elif btype == b"moof":
                    res["has_moof"] = True
                elif btype == b"moov":
                    mpos = pos + hl
                    mend = min(fsize, pos + sz)
                    while mpos + 8 <= mend:
                        fh.seek(mpos)
                        mh = fh.read(8)
                        if len(mh) < 8:
                            break
                        msz, mbt = _struct.unpack(">I4s", mh)
                        mhl = 8
                        if msz == 1:
                            mext = fh.read(8)
                            if len(mext) < 8:
                                break
                            msz = _struct.unpack(">Q", mext)[0]
                            mhl = 16
                        elif msz == 0:
                            msz = mend - mpos
                        if msz < mhl:
                            break
                        if mbt == b"mvhd":
                            body = fh.read(32)
                            if len(body) >= 20:
                                ver = body[0]
                                res["mvhd_ver"] = int(ver)
                                if ver == 1 and len(body) >= 32:
                                    ts, dur = _struct.unpack(">IQ", body[20:32])
                                else:
                                    ts, dur = _struct.unpack(">II", body[12:20])
                                res["mvhd_timescale"] = int(ts)
                                res["mvhd_dur"] = (float(dur) / float(ts)) if ts > 0 else 0.0
                            break
                        mpos += msz
                pos += sz
        return res
    except Exception:
        return res


def mp4_needs_finalize(mp4_path: Path) -> bool:
    """Fast (<0.5ms) pure-Python MP4 box check: True if fragmented (has moof) or mvhd duration == 0."""
    if not mp4_path or not mp4_path.exists():
        return False
    try:
        if mp4_path.stat().st_size < 1024:
            return False
    except Exception:
        return False
    info = mp4_inspect_header(mp4_path)
    return bool(info["has_moof"] or info["mvhd_dur"] <= 0.0)


def finalize_mp4_metadata(mp4_path: Path) -> bool:
    """Ensure `mp4_path` is a clean, non-fragmented, standard mvhd (v0, timescale=1000) MP4 with instant Explorer duration.

    Supports BOTH:
      1. Fast-path atomic publish (<5ms, ZERO 700MB copy!) when hidden `.ccrec` staging file was cleanly closed
         by FFmpeg's `-movflags +hybrid_fragmented -movie_timescale 1000`.
      2. Lossless (-c copy -movflags +faststart -movie_timescale 1000) recovery remux when recovering a crashed
         `.ccrec` or repairing a legacy fragmented/zero-duration `.mp4`.

    NEVER backdates mtime (which poisoned Windows Explorer's cached blank duration!) and always sends
    Win32 SHChangeNotify so open Explorer windows display exact duration immediately.
    """
    if not mp4_path:
        return False
    staging_path = recording_staging_path(mp4_path)
    has_staging = staging_path != mp4_path and staging_path.exists()
    src_path = staging_path if has_staging else mp4_path
    if not src_path.exists():
        return False

    key = str(mp4_path.resolve()).lower()
    with _FINALIZE_LOCK:
        if key in _FINALIZING_PATHS:
            return False
        _FINALIZING_PATHS.add(key)
    tmp_path = mp4_path.with_name(f".{mp4_path.stem}.__faststart__.mp4")
    try:
        orig_stat = src_path.stat()
        if orig_stat.st_size < 1024:
            return False
        prev_final_mtime = mp4_path.stat().st_mtime if mp4_path.exists() else 0.0
        was_new_final = not mp4_path.exists()

        # FAST PATH (OBS Hybrid MP4 / EV-speed <5ms publish!):
        # Staging .ccrec was cleanly converted in-place by FFmpeg hybrid_fragmented -> standard non-fragmented MP4
        # with valid mvhd v=0 & timescale <= 10000: just clear HIDDEN, bump fresh mtime, atomic replace & notify Explorer!
        if has_staging:
            hdr = mp4_inspect_header(staging_path)
            if (not hdr["has_moof"]) and hdr["mvhd_dur"] > 0.0 and hdr["mvhd_ver"] == 0 and 0 < hdr["mvhd_timescale"] <= 10000:
                _set_win_hidden_attr(staging_path, False)
                try:
                    fresh_t = max(time.time(), prev_final_mtime + 2.0)
                    os.utime(staging_path, (fresh_t, fresh_t))
                except Exception:
                    pass
                for _ in range(24):
                    try:
                        os.replace(staging_path, mp4_path)
                        _set_win_hidden_attr(mp4_path, False)
                        _notify_shell_mp4_ready(mp4_path, created=was_new_final)
                        return True
                    except PermissionError:
                        time.sleep(0.25)

        # RECOVERY / LEGACY REMUX PATH (crashed .ccrec, legacy FFmpeg, or existing fragmented/bad-timescale .mp4):
        ffmpeg = find_ffmpeg()
        cf = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        remux_cmds = [
            [
                ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                "-fflags", "+genpts",
                "-err_detect", "ignore_err",
                "-f", "mp4",
                "-i", str(src_path),
                "-map", "0",
                "-c", "copy",
                "-movflags", "+faststart",
                "-movie_timescale", "1000",
                "-f", "mp4",
                str(tmp_path),
            ],
            [
                ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                "-fflags", "+genpts",
                "-err_detect", "ignore_err",
                "-f", "mp4",
                "-i", str(src_path),
                "-map", "0:v:0", "-map", "0:a?",
                "-c", "copy",
                "-movflags", "+faststart",
                "-movie_timescale", "1000",
                "-f", "mp4",
                str(tmp_path),
            ],
        ]
        ok_remux = False
        # For tiny (<8MB) crash-interrupted staging files, losing the final half-written 1s GOP can shrink size by >30%
        min_ratio = 0.20 if (has_staging and orig_stat.st_size < 8 * 1024 * 1024) else 0.70
        min_ok_size = max(1024, int(orig_stat.st_size * min_ratio))
        for cmd in remux_cmds:
            try:
                if tmp_path.exists():
                    tmp_path.unlink()
            except Exception:
                pass
            r = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=240, creationflags=cf)
            if tmp_path.exists() and tmp_path.stat().st_size >= min_ok_size and not mp4_needs_finalize(tmp_path):
                if r.returncode == 0 or has_staging:
                    ok_remux = True
                    break
        if ok_remux:
            _set_win_hidden_attr(tmp_path, False)
            try:
                # Always advance mtime strictly past any previously cached timestamp so Windows Explorer refreshes duration!
                fresh_t = max(time.time(), prev_final_mtime + 2.0)
                os.utime(tmp_path, (fresh_t, fresh_t))
            except Exception:
                pass
            for _ in range(24):
                try:
                    os.replace(tmp_path, mp4_path)
                    _set_win_hidden_attr(mp4_path, False)
                    if has_staging and staging_path.exists():
                        try:
                            staging_path.unlink()
                        except Exception:
                            pass
                    _notify_shell_mp4_ready(mp4_path, created=was_new_final)
                    return True
                except PermissionError:
                    time.sleep(0.35)
        return False
    except Exception:
        return False
    finally:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except Exception:
            pass
        with _FINALIZE_LOCK:
            _FINALIZING_PATHS.discard(key)


def spawn_finalize_mp4(mp4_path: Path, on_done: Optional[Callable[[Path, bool], None]] = None) -> threading.Thread:
    """Launch finalize_mp4_metadata in a tracked thread so app shutdown waits for duration remux to finish."""
    def _runner():
        ok = False
        try:
            ok = finalize_mp4_metadata(mp4_path)
        finally:
            with _FINALIZE_LOCK:
                _ACTIVE_FINALIZE_THREADS.discard(threading.current_thread())
            if on_done is not None:
                try:
                    on_done(mp4_path, ok)
                except Exception:
                    pass

    t = threading.Thread(target=_runner, daemon=True)
    with _FINALIZE_LOCK:
        _ACTIVE_FINALIZE_THREADS.add(t)
    t.start()
    return t


def spawn_concat_mp4(parts: list[Path], out_path: Optional[Path] = None) -> threading.Thread:
    """Launch concat_mp4_segments in a tracked thread so shutdown waits for lossless merge to complete."""
    def _runner():
        try:
            concat_mp4_segments(parts, out_path)
        finally:
            with _FINALIZE_LOCK:
                _ACTIVE_FINALIZE_THREADS.discard(threading.current_thread())

    t = threading.Thread(target=_runner, daemon=True)
    with _FINALIZE_LOCK:
        _ACTIVE_FINALIZE_THREADS.add(t)
    t.start()
    return t


def wait_pending_finalizers(timeout_sec: float = 12.0) -> None:
    """Block briefly on graceful shutdown so in-flight MP4 faststart remux/concat threads never get killed mid-write."""
    deadline = time.monotonic() + max(0.5, float(timeout_sec))
    while time.monotonic() < deadline:
        with _FINALIZE_LOCK:
            alive = [t for t in _ACTIVE_FINALIZE_THREADS if t.is_alive()]
        if not alive:
            return
        for t in alive:
            rem = deadline - time.monotonic()
            if rem <= 0:
                return
            t.join(timeout=min(0.5, rem))


def repair_unfinalized_recordings(
    record_dir: Path,
    max_age_days: float = 7.0,
    skip_paths: Optional[set[str]] = None,
    on_repaired: Optional[Callable[[Path, bool], None]] = None,
) -> list[Path]:
    """Scan recent recordings and losslessly finalize any fragmented / zero-duration MP4 left by crashes or locks."""
    repaired: list[Path] = []
    if not record_dir or not record_dir.exists() or not record_dir.is_dir():
        return repaired
    now = time.time()
    cutoff = now - max(0.1, float(max_age_days)) * 86400.0
    skip_norm = {str(Path(p).resolve()).lower() for p in (skip_paths or set()) if p}

    candidates: list[Path] = []
    try:
        for entry in record_dir.iterdir():
            if entry.is_file():
                candidates.append(entry)
            elif entry.is_dir():
                try:
                    for sub in entry.iterdir():
                        if sub.is_file():
                            candidates.append(sub)
                except Exception:
                    pass
    except Exception:
        return repaired

    for p in candidates:
        name_low = p.name.lower()
        # Clean orphaned temporary remux/concat artifacts older than 60s
        if (".__faststart__.mp4" in name_low or ".__concat__.mp4" in name_low or ".__concat_list__.txt" in name_low):
            try:
                if now - p.stat().st_mtime > 60.0:
                    p.unlink(missing_ok=True)
            except Exception:
                pass
            continue

        # 1) Crash-interrupted hidden staging recording (.foo.mp4.ccrec) -> recover into visible foo.mp4 with full duration!
        final_from_stage = staging_to_final_mp4(p)
        if final_from_stage is not None:
            try:
                st = p.stat()
            except Exception:
                continue
            if st.st_size < 16 * 1024 or st.st_mtime < cutoff or (now - st.st_mtime) < 8.0:
                continue
            if str(p.resolve()).lower() in skip_norm or str(final_from_stage.resolve()).lower() in skip_norm:
                continue
            ok = finalize_mp4_metadata(final_from_stage)
            if ok:
                repaired.append(final_from_stage)
            if on_repaired is not None:
                try:
                    on_repaired(final_from_stage, ok)
                except Exception:
                    pass
            continue

        if p.suffix.lower() != ".mp4":
            continue
        try:
            st = p.stat()
        except Exception:
            continue
        # Skip actively recording files (modified within last 8s), tiny files, or old archives
        if st.st_size < 64 * 1024 or st.st_mtime < cutoff or (now - st.st_mtime) < 8.0:
            continue
        if str(p.resolve()).lower() in skip_norm:
            continue
        if not mp4_needs_finalize(p):
            continue
        ok = finalize_mp4_metadata(p)
        if ok:
            repaired.append(p)
        if on_repaired is not None:
            try:
                on_repaired(p, ok)
            except Exception:
                pass
    return repaired


def concat_mp4_segments(parts: list[Path], out_path: Optional[Path] = None) -> bool:
    """Losslessly (-c copy +faststart -movie_timescale 1000) merge multiple paused/resumed segments into ONE clean MP4."""
    resolved_pairs: list[tuple[Path, Path]] = []  # (logical_mp4, actual_disk_file)
    for p in (parts or []):
        if not p:
            continue
        act = recording_active_file(p)
        if act is not None and act.stat().st_size >= 1024:
            resolved_pairs.append((p, act))
    if not resolved_pairs:
        return False
    target = out_path or resolved_pairs[0][0]
    if len(resolved_pairs) == 1:
        logical_0, act_0 = resolved_pairs[0]
        if logical_0.resolve() == target.resolve():
            return finalize_mp4_metadata(target)
        ok = finalize_mp4_metadata(logical_0)
        if ok and logical_0.exists():
            try:
                _set_win_hidden_attr(logical_0, False)
                os.replace(logical_0, target)
                _notify_shell_mp4_ready(target, created=True)
            except Exception:
                pass
        return ok

    keys = {str(lp.resolve()).lower() for lp, _ap in resolved_pairs}
    keys.add(str(target.resolve()).lower())
    # Coordinate with finalize_mp4_metadata so concurrent rotation finalizers never race on the same MP4
    deadline = time.monotonic() + 8.0
    while True:
        with _FINALIZE_LOCK:
            if not (keys & _FINALIZING_PATHS):
                _FINALIZING_PATHS.update(keys)
                break
        if time.monotonic() >= deadline:
            with _FINALIZE_LOCK:
                _FINALIZING_PATHS.update(keys)
            break
        time.sleep(0.15)

    list_file = target.with_name(f".{target.stem}.__concat_list__.txt")
    tmp_out = target.with_name(f".{target.stem}.__concat__.mp4")
    try:
        was_new_final = not target.exists()
        prev_mtime = target.stat().st_mtime if target.exists() else 0.0
        lines = []
        for _lp, ap in resolved_pairs:
            safe_p = str(ap.resolve()).replace("\\", "/").replace("'", "'\\''")
            lines.append(f"file '{safe_p}'")
        list_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

        ffmpeg = find_ffmpeg()
        cf = SUBPROCESS_FLAGS
        cmd = [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-f", "concat", "-safe", "0",
            "-i", str(list_file),
            "-c", "copy",
            "-movflags", "+faststart",
            "-movie_timescale", "1000",
            "-f", "mp4",
            str(tmp_out),
        ]
        r = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=300, creationflags=cf)
        if r.returncode == 0 and tmp_out.exists() and tmp_out.stat().st_size >= 1024 and not mp4_needs_finalize(tmp_out):
            _set_win_hidden_attr(tmp_out, False)
            try:
                fresh_t = max(time.time(), prev_mtime + 2.0)
                os.utime(tmp_out, (fresh_t, fresh_t))
            except Exception:
                pass
            for _ in range(8):
                try:
                    os.replace(tmp_out, target)
                    _set_win_hidden_attr(target, False)
                    break
                except PermissionError:
                    time.sleep(0.25)
            # Clean up all staging files & extra part files now that they are merged cleanly into target
            for lp, ap in resolved_pairs:
                for cand in (ap, lp, recording_staging_path(lp)):
                    if cand.resolve() != target.resolve():
                        for _ in range(5):
                            try:
                                if cand.exists():
                                    cand.unlink()
                                break
                            except PermissionError:
                                time.sleep(0.2)
                            except Exception:
                                break
            _notify_shell_mp4_ready(target, created=was_new_final)
            return True
        return False
    except Exception:
        return False
    finally:
        for f in (list_file, tmp_out):
            try:
                if f.exists():
                    f.unlink()
            except Exception:
                pass
        with _FINALIZE_LOCK:
            _FINALIZING_PATHS.difference_update(keys)


def _make_pipe_path(prefix: str) -> str:
    tag = f"{prefix}_{os.getpid()}_{int(time.time()*1000)%100000}"
    if IS_WIN:
        return rf"\\.\pipe\{tag}"
    return f"/tmp/{tag}.fifo"


_WIN_ENC_CACHE: dict[bool, str] = {}
_WIN_ENC_LOCK = threading.Lock()


def detect_win_encoder(ffmpeg: str, want_hevc: bool = False) -> str:
    """Auto-detect best available Windows video encoder: NVENC -> Intel QSV -> AMD AMF -> CPU libx264."""
    if not IS_WIN:
        return "hevc_videotoolbox" if want_hevc else "h264_videotoolbox"
    with _WIN_ENC_LOCK:
        if want_hevc in _WIN_ENC_CACHE:
            return _WIN_ENC_CACHE[want_hevc]
    cands = (
        ["hevc_nvenc", "hevc_qsv", "hevc_amf", "libx264"]
        if want_hevc
        else ["h264_nvenc", "h264_qsv", "h264_amf", "libx264"]
    )
    chosen = "libx264"
    for enc in cands:
        if enc == "libx264":
            chosen = "libx264"
            break
        try:
            r = subprocess.run(
                [
                    ffmpeg, "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i", "color=black:s=640x360:r=30",
                    "-t", "0.1", "-pix_fmt", "nv12", "-c:v", enc, "-f", "null", "-",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=4.0,
                creationflags=SUBPROCESS_FLAGS,
            )
            if r.returncode == 0:
                chosen = enc
                break
        except Exception:
            continue
    with _WIN_ENC_LOCK:
        _WIN_ENC_CACHE[want_hevc] = chosen
    return chosen


def _video_encode_args(
    codec: str,
    fps: int,
    gop: int,
    bitrate: str,
    maxrate: str,
    bufsize: str,
    is_record: bool = False,
    rec_cq: str = "21",
    rec_preset: str = "p4",
    ffmpeg: Optional[str] = None,
) -> list[str]:
    """Cross-platform hardware video encoder flags (Windows NVENC/QSV/AMF/x264 & macOS VideoToolbox)."""
    want_hevc = "hevc" in (codec or "").lower()
    if IS_MAC:
        vt_codec = "hevc_videotoolbox" if want_hevc else "h264_videotoolbox"
        args = [
            "-fps_mode", "cfr",
            "-r", str(fps),
            "-c:v", vt_codec,
            "-allow_sw", "1",
        ]
        if not is_record:
            args += ["-realtime", "1", "-b:v", bitrate]
        else:
            args += ["-b:v", maxrate]
        args += [
            "-maxrate", maxrate,
            "-bufsize", bufsize,
            "-g", str(gop),
            "-bf", "0",
            "-profile:v", "high" if vt_codec == "h264_videotoolbox" else "main",
        ]
        return args

    # Windows: auto-select NVENC -> Intel QSV -> AMD AMF -> CPU libx264
    enc = detect_win_encoder(ffmpeg or find_ffmpeg(), want_hevc=want_hevc)
    if enc in ("h264_nvenc", "hevc_nvenc"):
        if is_record:
            return [
                "-fps_mode", "cfr",
                "-r", str(fps),
                "-c:v", enc,
                "-preset", rec_preset,
                "-zerolatency", "1",
                "-rc-lookahead", "0",
                "-rc", "vbr",
                "-cq", rec_cq,
                "-b:v", "0",
                "-maxrate", maxrate,
                "-bufsize", bufsize,
                "-g", str(gop),
                "-bf", "0",
                "-forced-idr", "1",
                "-profile:v", "high" if enc == "h264_nvenc" else "main",
            ]
        return [
            "-fps_mode", "cfr",
            "-r", str(fps),
            "-c:v", enc,
            "-preset", "p1",
            "-tune", "ull",
            "-zerolatency", "1",
            "-rc-lookahead", "0",
            "-spatial-aq", "0",
            "-temporal-aq", "0",
            "-delay", "0",
            "-rc", "cbr",
            "-b:v", bitrate,
            "-maxrate", maxrate,
            "-bufsize", bufsize,
            "-g", str(gop),
            "-bf", "0",
            "-forced-idr", "1",
            "-profile:v", "high" if enc == "h264_nvenc" else "main",
        ]

    if enc in ("h264_qsv", "hevc_qsv"):
        return [
            "-fps_mode", "cfr",
            "-r", str(fps),
            "-c:v", enc,
            "-preset", "fast" if is_record else "veryfast",
            "-async_depth", "1",
            "-b:v", maxrate if is_record else bitrate,
            "-maxrate", maxrate,
            "-bufsize", bufsize,
            "-g", str(gop),
            "-bf", "0",
        ]

    if enc in ("h264_amf", "hevc_amf"):
        return [
            "-fps_mode", "cfr",
            "-r", str(fps),
            "-c:v", enc,
            "-usage", "transcoding" if is_record else "ultralowlatency",
            "-quality", "balanced" if is_record else "speed",
            "-b:v", maxrate if is_record else bitrate,
            "-maxrate", maxrate,
            "-bufsize", bufsize,
            "-g", str(gop),
            "-bf", "0",
        ]

    # Universal CPU software fallback (libx264)
    if is_record:
        return [
            "-fps_mode", "cfr",
            "-r", str(fps),
            "-c:v", "libx264",
            "-preset", "veryfast",
            "-crf", "23",
            "-maxrate", maxrate,
            "-bufsize", bufsize,
            "-g", str(gop),
            "-bf", "0",
            "-pix_fmt", "yuv420p",
        ]
    return [
        "-fps_mode", "cfr",
        "-r", str(fps),
        "-c:v", "libx264",
        "-preset", "ultrafast",
        "-tune", "zerolatency",
        "-b:v", bitrate,
        "-maxrate", maxrate,
        "-bufsize", bufsize,
        "-g", str(gop),
        "-bf", "0",
        "-pix_fmt", "yuv420p",
    ]


class MediaEngine:
    """Manages 60FPS NVENC multicast casting and/or hardware MP4 screen recording."""

    STATS_RE = re.compile(r"fps=\s*([\d.]+).*?time=(\d+:\d+:\d+\.\d+).*?bitrate=\s*([\d.]+\w+/s)")

    def __init__(
        self,
        on_stats: Optional[Callable[[dict], None]] = None,
        on_stopped: Optional[Callable[[str], None]] = None,
        on_ts_chunk: Optional[Callable[[bytes], None]] = None,
        on_pcm_chunk: Optional[Callable[[bytes], None]] = None,
        on_wifi_ts_chunk: Optional[Callable[[bytes], None]] = None,
        on_record_rotated: Optional[Callable[[Path, Path, int], None]] = None,
        on_recovered: Optional[Callable[[str], None]] = None,
        auto_recover: bool = True,
    ):
        self.on_stats = on_stats
        self.on_stopped = on_stopped
        self.on_ts_chunk = on_ts_chunk
        self.on_pcm_chunk = on_pcm_chunk
        self.on_wifi_ts_chunk = on_wifi_ts_chunk
        self.on_record_rotated = on_record_rotated
        self.on_recovered = on_recovered
        self.auto_recover: bool = bool(auto_recover)
        self._proc: Optional[subprocess.Popen] = None
        self._audio_feeders: list[WasapiDualAudioFeeder] = []
        self._wifi_pipe_reader: Optional[NamedPipeReader] = None
        self._demo_audio_stop: Optional[threading.Event] = None
        self._lock = threading.Lock()
        self.is_casting = False
        self.is_recording = False
        self._user_stopping = False
        self._rotating = False
        self._recovering = False
        self._stdin_is_control = False
        self._force_gdigrab = False
        self._last_start_spec: Optional[tuple] = None
        self._recover_times: collections.deque = collections.deque(maxlen=8)
        self._last_start_mono: float = 0.0
        self.active_encoder: str = ""
        self.current_record_path: Optional[Path] = None
        self.current_record_bytes: int = 0
        self.current_record_max_mb: int = 700

    def is_running(self) -> bool:
        return (self._proc is not None and self._proc.poll() is None) or self._recovering

    def set_live_cast_audio_mode(
        self,
        audio_mode: str,
        loopback_device: str = "",
        mic_device: str = "",
        mic_denoise: bool = True,
    ) -> bool:
        """Zero-flicker live hot-switch of decoupled cast audio source (loopback / both / mic / none).

        Swaps ONLY the WasapiDualAudioFeeder feeding /live_audio.pcm without touching the running
        60FPS video FFmpeg process!
        """
        mode = str(audio_mode or "none").strip().lower()
        if mode not in ("loopback", "both", "mic", "none"):
            mode = "loopback"
        lb_clean = (loopback_device or "").strip()
        mic_clean = (mic_device or "").strip()
        denoise_b = bool(mic_denoise)
        with self._lock:
            if not (self.is_casting and not self.is_recording and self.on_pcm_chunk is not None):
                return False
            if self._last_start_spec is not None and self._last_start_spec[0] == "local":
                kind, s_cfg, s_cast, s_rec, s_rdir = self._last_start_spec
                upd_cfg = dict(s_cfg)
                upd_cfg["audio_mode"] = mode
                upd_cfg["loopback_device"] = lb_clean
                upd_cfg["mic_device"] = mic_clean
                upd_cfg["mic_denoise_boost"] = denoise_b
                self._last_start_spec = (kind, upd_cfg, s_cast, s_rec, s_rdir)
            # Fast-path in-place switch (<1ms, zero socket break, zero click!) when feeder is alive & devices unchanged
            if (
                len(self._audio_feeders) == 1
                and self._audio_feeders[0]._thread is not None
                and self._audio_feeders[0]._thread.is_alive()
                and self._audio_feeders[0].loopback_name == lb_clean
                and self._audio_feeders[0].mic_name == mic_clean
                and self._audio_feeders[0].mic_denoise == denoise_b
            ):
                self._audio_feeders[0].set_mode(mode)
                return True
            old_feeders = list(self._audio_feeders)
            self._audio_feeders = []

        for f in old_feeders:
            try:
                f.stop()
            except Exception:
                pass
            t = getattr(f, "_thread", None)
            if t is not None and t.is_alive() and t is not threading.current_thread():
                try:
                    t.join(timeout=0.35)
                except Exception:
                    pass

        f_pcm = WasapiDualAudioFeeder(
            _CallbackPipe(self.on_pcm_chunk),
            mode=mode,
            loopback_name=lb_clean,
            mic_name=mic_clean,
            mic_denoise=denoise_b,
        )
        f_pcm.start()
        with self._lock:
            if self.is_casting and not self.is_recording:
                self._audio_feeders = [f_pcm]
            else:
                f_pcm.stop()
                return False
        return True

    def start(self, cfg: dict, cast: bool = True, record: bool = False, record_dir: Optional[Path] = None) -> Optional[Path]:
        self._force_gdigrab = False
        self._recover_times.clear()
        return self._start_local(cfg, cast=cast, record=record, record_dir=record_dir)

    def _start_local(self, cfg: dict, cast: bool = True, record: bool = False, record_dir: Optional[Path] = None) -> Optional[Path]:
        self._stop_internal(discard=False, finalize=False, keep_spec=True)
        self._user_stopping = False
        if not cast and not record:
            return None
        self._last_start_spec = ("local", dict(cfg), bool(cast), bool(record), record_dir)
        self._last_start_mono = time.monotonic()

        ffmpeg = find_ffmpeg()
        cast_fps = int(cfg.get("fps", 60))
        rec_fps = int(cfg.get("record_fps", 60))
        rec_fps = rec_fps if rec_fps in (24, 30, 60) else 60
        rec_q_key = cfg.get("record_quality", "1080p_hd")
        rec_preset = RECORD_QUALITY_PRESETS.get(rec_q_key, RECORD_QUALITY_PRESETS["1080p_hd"])
        rec_codec = rec_preset["codec"]
        rec_scale = rec_preset["scale"]
        # Region capture (optional [x, y, w, h] in physical desktop pixels)
        cap_region = normalize_capture_region(cfg.get("capture_region"))
        # If desktop/region is >1080p (e.g. 4K/2K) and user picked a 1080p recording preset, scale cleanly;
        # keep rec_scale="" on <=1080p displays or regions for zero-copy GPU 1:1 clarity!
        mon_rect_chk = cap_region if cap_region else cfg.get("monitor_rect")
        if not rec_scale and rec_q_key in ("1080p_std", "1080p_hd") and mon_rect_chk and len(mon_rect_chk) == 4:
            if int(mon_rect_chk[2]) > 1920 or int(mon_rect_chk[3]) > 1080:
                rec_scale = "1920:1080"

        def _fit_scale_expr(target_wh: str) -> str:
            """Return FFmpeg scale filter string; when region capture is active, preserve aspect ratio & skip upscaling."""
            if not target_wh:
                return ""
            if cap_region is None:
                return f"scale={target_wh}:flags=fast_bilinear"
            try:
                tw, th = [int(v) for v in target_wh.split(":", 1)]
                if cap_region[2] <= tw and cap_region[3] <= th:
                    return ""
                return f"scale={tw}:{th}:force_original_aspect_ratio=decrease:flags=fast_bilinear,scale=trunc(iw/2)*2:trunc(ih/2)*2"
            except Exception:
                return f"scale={target_wh}:flags=fast_bilinear"
        rec_cq = rec_preset["cq"]
        rec_maxrate = rec_preset["maxrate"]
        rec_bufsize = rec_preset["bufsize"]

        capture_fps = cast_fps if cast else rec_fps
        # 0.5s GOP (30 frames @ 60fps): halves IDR bitrate burst spikes while HTTP-TS GOP cache keeps join <100ms!
        gop = max(20, min(30, cast_fps // 2))
        rec_gop = max(15, rec_fps)
        monitor_idx = int(cfg.get("monitor_index", 0))
        codec = cfg.get("codec", "h264_nvenc")
        preset = "p1"
        bitrate = cfg.get("bitrate", "8M")
        maxrate = cfg.get("maxrate", "9M")
        bufsize = cfg.get("bufsize", "250k")
        cast_audio_mode = cfg.get("audio_mode", "loopback") if cast else "none"
        rec_audio_mode = cfg.get("record_audio_mode", "both") if record else "none"
        lb_dev = cfg.get("loopback_device", "")
        mic_dev = cfg.get("mic_device", "")

        # True zero-latency mode: when casting with on_pcm_chunk available, ALWAYS decouple audio
        # into a live-switchable WasapiDualAudioFeeder (even in 'none' muted mode, where it idles at
        # 0% CPU + ~2.5KB/s keepalive so Teacher can unmute computer audio or mic mid-cast in <30ms!).
        decoupled_cast_audio = bool(cast and not record and self.on_pcm_chunk is not None)
        ff_cast_audio_mode = "none" if decoupled_cast_audio else cast_audio_mode

        rec_path: Optional[Path] = None
        if record:
            rec_path = build_record_path(cfg, record_dir=record_dir, ensure_dir=True)

        cmd = [ffmpeg, "-y", "-hide_banner", "-loglevel", "warning", "-stats", "-fflags", "+nobuffer", "-flags", "+low_delay"]

        # Enable dedicated low-bitrate 720p30 1.8M Wi-Fi sub-stream alongside primary 1080p60 wired stream!
        enable_wifi_sub = bool(cast and not record and self.on_ts_chunk is not None and self.on_wifi_ts_chunk is not None)
        wifi_pipe_reader: Optional[NamedPipeReader] = None
        if enable_wifi_sub:
            try:
                wp_name = _make_pipe_path("cc_wifi_ts")
                wifi_pipe_reader = NamedPipeReader(wp_name)
            except Exception:
                wifi_pipe_reader = None
                enable_wifi_sub = False

        # Build clean WASAPI dual-audio inputs (48kHz stereo s16le) for FFmpeg when needed
        next_in_idx = 0
        stdin_mode: Optional[str] = None
        named_pipe_spec: Optional[tuple[NamedPipeWriter, str]] = None
        cast_aud_idx: Optional[int] = None
        rec_aud_idx: Optional[int] = None

        if cast and record:
            if ff_cast_audio_mode != "none" and ff_cast_audio_mode == rec_audio_mode:
                cmd += ["-probesize", "32768", "-analyzeduration", "0", "-f", "s16le", "-ar", "48000", "-ac", "2", "-i", "pipe:0"]
                stdin_mode = ff_cast_audio_mode
                cast_aud_idx = next_in_idx
                rec_aud_idx = next_in_idx
                next_in_idx += 1
            else:
                if ff_cast_audio_mode != "none":
                    cmd += ["-probesize", "32768", "-analyzeduration", "0", "-f", "s16le", "-ar", "48000", "-ac", "2", "-i", "pipe:0"]
                    stdin_mode = ff_cast_audio_mode
                    cast_aud_idx = next_in_idx
                    next_in_idx += 1
                if rec_audio_mode != "none":
                    if stdin_mode is None:
                        cmd += ["-probesize", "32768", "-analyzeduration", "0", "-f", "s16le", "-ar", "48000", "-ac", "2", "-i", "pipe:0"]
                        stdin_mode = rec_audio_mode
                        rec_aud_idx = next_in_idx
                        next_in_idx += 1
                    else:
                        pname = _make_pipe_path("cc_rec_aud")
                        npw = NamedPipeWriter(pname)
                        cmd += ["-probesize", "32768", "-analyzeduration", "0", "-f", "s16le", "-ar", "48000", "-ac", "2", "-i", pname]
                        named_pipe_spec = (npw, rec_audio_mode)
                        rec_aud_idx = next_in_idx
                        next_in_idx += 1
        elif cast and ff_cast_audio_mode != "none":
            cmd += ["-probesize", "32768", "-analyzeduration", "0", "-f", "s16le", "-ar", "48000", "-ac", "2", "-i", "pipe:0"]
            stdin_mode = ff_cast_audio_mode
            cast_aud_idx = next_in_idx
            next_in_idx += 1
        elif record and rec_audio_mode != "none":
            cmd += ["-probesize", "32768", "-analyzeduration", "0", "-f", "s16le", "-ar", "48000", "-ac", "2", "-i", "pipe:0"]
            stdin_mode = rec_audio_mode
            rec_aud_idx = next_in_idx
            next_in_idx += 1

        use_audio_pipe = (stdin_mode is not None) or (named_pipe_spec is not None)

        # Multi-monitor / Region capture:
        # - macOS: AVFoundation native screen capture (+ optional crop) -> Apple VideoToolbox hardware encode
        # - Windows: Zero-copy GPU ddagrab (full monitor OR native offset_x/offset_y/video_size region!)
        #            with automatic gdigrab fallback for virtual displays or cross-monitor regions
        mon_rect = cfg.get("monitor_rect")
        is_primary = cfg.get("monitor_is_primary", monitor_idx == 0)
        primary_aud_idx = cast_aud_idx if cast else rec_aud_idx

        dda_idx = None
        dda_region_opts = ""
        if IS_WIN and not self._force_gdigrab:
            if cap_region is not None:
                dda_idx, rox, roy, rw, rh = _resolve_region_for_dda(cap_region)
                if dda_idx is not None:
                    dda_region_opts = f":offset_x={rox}:offset_y={roy}:video_size={rw}x{rh}"
            else:
                dda_idx = _resolve_dda_output_idx(mon_rect) if mon_rect else (0 if is_primary else None)
                if dda_idx is None and (is_primary or not mon_rect):
                    dda_idx = 0

        cast_scale = cfg.get("scale", "")
        cast_scale_expr = _fit_scale_expr(cast_scale)
        rec_scale_expr = _fit_scale_expr(rec_scale)
        wifi_scale_expr = (
            "scale=1280:720:force_original_aspect_ratio=decrease:flags=fast_bilinear,scale=trunc(iw/2)*2:trunc(ih/2)*2"
            if cap_region is not None
            else "scale=1280:720:flags=fast_bilinear"
        )
        rec_map_label = "[v2]"
        if IS_MAC:
            screens = list_avfoundation_screens(ffmpeg)
            avf_idx = screens[monitor_idx][0] if (0 <= monitor_idx < len(screens)) else (screens[0][0] if screens else monitor_idx)
            cmd += [
                "-f", "avfoundation",
                "-capture_cursor", "1",
                "-framerate", str(capture_fps),
                "-pixel_format", "uyvy422",
                "-i", f"{avf_idx}:none",
            ]
            v_in = f"{next_in_idx}:v"
            even_f = "scale=trunc(iw/2)*2:trunc(ih/2)*2:flags=fast_bilinear"
            crop_pre = ""
            if cap_region is not None:
                mx_off = int(mon_rect[0]) if (mon_rect and len(mon_rect) == 4) else 0
                my_off = int(mon_rect[1]) if (mon_rect and len(mon_rect) == 4) else 0
                cx = max(0, cap_region[0] - mx_off)
                cy = max(0, cap_region[1] - my_off)
                crop_pre = f"crop={cap_region[2]}:{cap_region[3]}:{cx}:{cy},"
            if cast and record and rec_path:
                fg_parts = [f"[{v_in}]{crop_pre}split=2[c0][r0]"]
                c_sc = cast_scale_expr or even_f
                fg_parts.append(f"[c0]{c_sc},format=yuv420p[v1]")
                r_parts = []
                if rec_fps != cast_fps:
                    r_parts.append(f"fps={rec_fps}")
                r_parts.append(rec_scale_expr or even_f)
                r_parts.append("format=yuv420p")
                fg_parts.append(f"[r0]{','.join(r_parts)}[v2]")
                rec_map_label = "[v2]"
                cmd += ["-filter_complex", ";".join(fg_parts), "-map", "[v1]"]
            elif enable_wifi_sub:
                fg_parts = [f"[{v_in}]{crop_pre}split=2[c0][w0]"]
                c_sc = cast_scale_expr or even_f
                fg_parts.append(f"[c0]{c_sc},format=yuv420p[vout]")
                fg_parts.append(f"[w0]fps=30,{wifi_scale_expr},format=yuv420p[vwifi]")
                cmd += ["-filter_complex", ";".join(fg_parts), "-map", "[vout]"]
            else:
                active_scale_expr = cast_scale_expr if cast else rec_scale_expr
                s_expr = active_scale_expr or even_f
                cmd += ["-filter_complex", f"[{v_in}]{crop_pre}{s_expr},format=yuv420p[vout]", "-map", "[vout]"]
            if primary_aud_idx is not None:
                cmd += ["-map", f"{primary_aud_idx}:a"]
        elif dda_idx is not None:
            # Non-NVENC encoders (Intel QSV / AMD AMF / libx264) require CPU-accessible nv12/yuv420p frames from ddagrab
            active_win_enc = detect_win_encoder(ffmpeg, want_hevc=("hevc" in (codec if cast else rec_codec).lower()))
            need_hwdown = active_win_enc not in ("h264_nvenc", "hevc_nvenc")
            sw_fmt = "yuv420p" if active_win_enc == "libx264" else "nv12"
            if cast and record and rec_path:
                fg_parts = [f"ddagrab=output_idx={dda_idx}:framerate={cast_fps}:draw_mouse=1{dda_region_opts},split=2[c0][r0]"]
                if cast_scale_expr:
                    fg_parts.append(f"[c0]hwdownload,format=bgra,{cast_scale_expr},format={sw_fmt}[v1]")
                    cast_map = "[v1]"
                elif need_hwdown:
                    fg_parts.append(f"[c0]hwdownload,format=bgra,format={sw_fmt}[v1]")
                    cast_map = "[v1]"
                else:
                    cast_map = "[c0]"

                r_chain = []
                if rec_fps != cast_fps:
                    r_chain.append(f"fps={rec_fps}")
                if rec_scale_expr:
                    r_chain.append(f"hwdownload,format=bgra,{rec_scale_expr},format={sw_fmt}")
                elif need_hwdown:
                    r_chain.append(f"hwdownload,format=bgra,format={sw_fmt}")
                if r_chain:
                    fg_parts.append(f"[r0]{','.join(r_chain)}[v2]")
                    rec_map_label = "[v2]"
                else:
                    rec_map_label = "[r0]"

                cmd += ["-filter_complex", ";".join(fg_parts), "-map", cast_map]
            else:
                active_scale_expr = cast_scale_expr if cast else rec_scale_expr
                if enable_wifi_sub:
                    fg_parts = [f"ddagrab=output_idx={dda_idx}:framerate={capture_fps}:draw_mouse=1{dda_region_opts},split=2[c0][w0]"]
                    if active_scale_expr:
                        fg_parts.append(f"[c0]hwdownload,format=bgra,{active_scale_expr},format={sw_fmt}[vout]")
                        cast_map = "[vout]"
                    elif need_hwdown:
                        fg_parts.append(f"[c0]hwdownload,format=bgra,format={sw_fmt}[vout]")
                        cast_map = "[vout]"
                    else:
                        cast_map = "[c0]"
                    fg_parts.append(f"[w0]fps=30,hwdownload,format=bgra,{wifi_scale_expr},format={sw_fmt}[vwifi]")
                    cmd += ["-filter_complex", ";".join(fg_parts), "-map", cast_map]
                else:
                    base_vf = f"ddagrab=output_idx={dda_idx}:framerate={capture_fps}:draw_mouse=1{dda_region_opts}"
                    if active_scale_expr:
                        base_vf += f",hwdownload,format=bgra,{active_scale_expr},format={sw_fmt}"
                    elif need_hwdown:
                        base_vf += f",hwdownload,format=bgra,format={sw_fmt}"
                    cmd += ["-filter_complex", f"{base_vf}[vout]", "-map", "[vout]"]
            if primary_aud_idx is not None:
                cmd += ["-map", f"{primary_aud_idx}:a"]
        else:
            if cap_region is not None:
                mx, my, mw, mh = cap_region
            elif mon_rect and len(mon_rect) == 4:
                mx, my, mw, mh = [int(v) for v in mon_rect]
            else:
                mx, my, mw, mh = 0, 0, 1920, 1080
                if IS_WIN:
                    try:
                        u32 = ctypes.windll.user32
                        mw = int(u32.GetSystemMetrics(0)) or 1920
                        mh = int(u32.GetSystemMetrics(1)) or 1080
                    except Exception:
                        pass
            mw -= mw % 2
            mh -= mh % 2
            cmd += [
                "-f", "gdigrab",
                "-framerate", str(capture_fps),
                "-offset_x", str(mx),
                "-offset_y", str(my),
                "-video_size", f"{mw}x{mh}",
                "-draw_mouse", "1",
                "-i", "desktop",
            ]
            v_in = f"{next_in_idx}:v"
            if cast and record and rec_path:
                fg_parts = [f"[{v_in}]split=2[c0][r0]"]
                c_sc = f"{cast_scale_expr}," if cast_scale_expr else ""
                fg_parts.append(f"[c0]{c_sc}format=nv12[v1]")
                r_parts = []
                if rec_fps != cast_fps:
                    r_parts.append(f"fps={rec_fps}")
                if rec_scale_expr:
                    r_parts.append(rec_scale_expr)
                r_parts.append("format=nv12")
                fg_parts.append(f"[r0]{','.join(r_parts)}[v2]")
                rec_map_label = "[v2]"
                cmd += ["-filter_complex", ";".join(fg_parts), "-map", "[v1]"]
            elif enable_wifi_sub:
                fg_parts = [f"[{v_in}]split=2[c0][w0]"]
                c_sc = f"{cast_scale_expr}," if cast_scale_expr else ""
                fg_parts.append(f"[c0]{c_sc}format=yuv420p[vout]")
                fg_parts.append(f"[w0]fps=30,{wifi_scale_expr},format=yuv420p[vwifi]")
                cmd += ["-filter_complex", ";".join(fg_parts), "-map", "[vout]"]
            else:
                active_scale_expr = cast_scale_expr if cast else rec_scale_expr
                if active_scale_expr:
                    cmd += ["-filter_complex", f"[{v_in}]{active_scale_expr},format=yuv420p[vout]", "-map", "[vout]"]
                else:
                    cmd += ["-map", v_in, "-pix_fmt", "yuv420p"]
            if primary_aud_idx is not None:
                cmd += ["-map", f"{primary_aud_idx}:a"]

        if cast:
            v_args = _video_encode_args(codec, cast_fps, gop, bitrate, maxrate, bufsize, is_record=False, ffmpeg=ffmpeg)
        else:
            v_args = _video_encode_args(
                rec_codec, rec_fps, rec_gop, rec_maxrate, rec_maxrate, rec_bufsize,
                is_record=True, rec_cq=rec_cq, rec_preset="p4", ffmpeg=ffmpeg,
            )
        try:
            self.active_encoder = v_args[v_args.index("-c:v") + 1]
        except Exception:
            self.active_encoder = codec if cast else rec_codec
        cmd += v_args

        if primary_aud_idx is not None:
            cmd += ["-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2"]

        use_http_ts = self.on_ts_chunk is not None
        ts_target = "pipe:1" if use_http_ts else f"udp://{cfg.get('multicast_ip', '239.255.10.10')}:{int(cfg.get('video_port', 12340))}?pkt_size=1316&ttl={int(cfg.get('ttl', 4))}&buffer_size=2097152" + (f"&localaddr={cfg.get('teacher_ip', '').strip()}" if cfg.get("teacher_ip", "").strip() else "")

        rec_stage_path = recording_staging_path(rec_path) if (record and rec_path is not None) else None
        if cast and record and rec_path and rec_stage_path is not None:
            cmd += [
                "-max_interleave_delta", "0",
                "-flush_packets", "1",
                "-f", "mpegts",
                "-mpegts_flags", "+resend_headers+pat_pmt_at_frames",
                "-muxdelay", "0",
                "-muxpreload", "0",
                ts_target,
                "-map", rec_map_label,
            ]
            if rec_aud_idx is not None:
                cmd += ["-map", f"{rec_aud_idx}:a"]
            cmd += _video_encode_args(
                rec_codec, rec_fps, rec_gop, rec_maxrate, rec_maxrate, rec_bufsize,
                is_record=True, rec_cq=rec_cq, rec_preset="p3",
            )
            if rec_aud_idx is not None:
                cmd += ["-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2"]
            if use_audio_pipe:
                cmd += ["-shortest"]
            cmd += _record_mp4_mux_args(ffmpeg) + [str(rec_stage_path)]
        elif cast:
            # NEVER pass -shortest to live casting: FFmpeg 7/8's SyncQueue buffers up to 10s when -shortest is set!
            cmd += [
                "-max_interleave_delta", "0",
                "-flush_packets", "1",
                "-f", "mpegts",
                "-mpegts_flags", "+resend_headers+pat_pmt_at_frames",
                "-muxdelay", "0",
                "-muxpreload", "0",
                ts_target,
            ]
            if enable_wifi_sub and wifi_pipe_reader is not None:
                # Secondary ultra-lightweight 720p30 1.8M hardware stream for campus Wi-Fi laptops!
                cmd += ["-map", "[vwifi]"]
                cmd += _video_encode_args("h264", 30, 30, "1800k", "2000k", "400k", is_record=False)
                cmd += [
                    "-max_interleave_delta", "0",
                    "-flush_packets", "1",
                    "-f", "mpegts",
                    "-mpegts_flags", "+resend_headers+pat_pmt_at_frames",
                    "-muxdelay", "0",
                    "-muxpreload", "0",
                    wifi_pipe_reader.pipe_name,
                ]
        elif record and rec_path and rec_stage_path is not None:
            if use_audio_pipe:
                cmd += ["-shortest"]
            cmd += _record_mp4_mux_args(ffmpeg) + [str(rec_stage_path)]

        if enable_wifi_sub and wifi_pipe_reader is not None and self.on_wifi_ts_chunk is not None:
            self._wifi_pipe_reader = wifi_pipe_reader
            threading.Thread(target=wifi_pipe_reader.pump_to, args=(self.on_wifi_ts_chunk,), daemon=True).start()

        # For muted recording (no audio stdin), still attach stdin=PIPE so stop/rotation sends 'q\n'
        # for graceful FFmpeg MP4 trailer flushing instead of hard TerminateProcess!
        use_control_stdin = bool(record and stdin_mode is None)
        creation_flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE if (stdin_mode is not None or use_control_stdin) else subprocess.DEVNULL,
            stdout=subprocess.PIPE if (cast and use_http_ts) else subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            bufsize=0,
            creationflags=creation_flags,
        )

        with self._lock:
            self._proc = proc
            self.is_casting = cast
            self.is_recording = record
            self._stdin_is_control = use_control_stdin
            self.current_record_path = rec_path
            self.current_record_bytes = 0
            self.current_record_max_mb = max(0, int(cfg.get("record_max_mb", 700))) if record else 0

        if cast and use_http_ts and proc.stdout:
            threading.Thread(target=self._pump_stdout_ts, args=(proc,), daemon=True).start()

        feeders: list[WasapiDualAudioFeeder] = []
        mic_denoise = bool(cfg.get("mic_denoise_boost", True))
        if decoupled_cast_audio and self.on_pcm_chunk is not None:
            f_pcm = WasapiDualAudioFeeder(
                _CallbackPipe(self.on_pcm_chunk),
                mode=cast_audio_mode,
                loopback_name=lb_dev,
                mic_name=mic_dev,
                mic_denoise=mic_denoise,
            )
            f_pcm.start()
            feeders.append(f_pcm)
        if stdin_mode is not None and proc.stdin:
            sec_pipe = named_pipe_spec[0] if named_pipe_spec is not None else None
            sec_mode = named_pipe_spec[1] if named_pipe_spec is not None else "none"
            f_single = WasapiDualAudioFeeder(
                proc.stdin,
                mode=stdin_mode,
                loopback_name=lb_dev,
                mic_name=mic_dev,
                secondary_pipe=sec_pipe,
                secondary_mode=sec_mode,
                mic_denoise=mic_denoise,
            )
            f_single.start()
            feeders.append(f_single)
        elif named_pipe_spec is not None:
            npw, np_mode = named_pipe_spec
            f_np = WasapiDualAudioFeeder(npw, mode=np_mode, loopback_name=lb_dev, mic_name=mic_dev, mic_denoise=mic_denoise)
            f_np.start()
            feeders.append(f_np)

        self._audio_feeders = feeders

        if rec_stage_path is not None and IS_WIN:
            def _hide_staging_soon(sp: Path):
                for _ in range(15):
                    if sp.exists():
                        _set_win_hidden_attr(sp, True)
                        return
                    time.sleep(0.1)
            threading.Thread(target=_hide_staging_soon, args=(rec_stage_path,), daemon=True).start()

        threading.Thread(target=self._watch_stderr, args=(proc,), daemon=True).start()
        if record and rec_path is not None and not cast:
            max_mb = max(0, int(cfg.get("record_max_mb", 700)))
            threading.Thread(
                target=self._watch_record_size,
                args=(proc, rec_path, dict(cfg), record_dir, max_mb),
                daemon=True,
            ).start()
        return rec_path

    @staticmethod
    def _graceful_stop_ffmpeg(proc: subprocess.Popen, has_control_stdin: bool, wait_sec: float = 2.8) -> None:
        """Ask FFmpeg to finalize the current GOP/MP4 cleanly via 'q\\n' before resorting to terminate/kill."""
        if proc.poll() is not None:
            return
        if has_control_stdin and proc.stdin is not None:
            try:
                proc.stdin.write(b"q\n")
                proc.stdin.flush()
            except Exception:
                pass
            try:
                proc.stdin.close()
            except Exception:
                pass
            try:
                proc.wait(timeout=wait_sec)
            except Exception:
                pass
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=1.5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    def _watch_record_size(
        self,
        proc: subprocess.Popen,
        rec_path: Path,
        cfg_copy: dict,
        record_dir: Optional[Path],
        max_mb: int,
    ) -> None:
        """Monitor active MP4 size; auto-finalize & start a new segment right before max_mb (default 700 MB)."""
        # Trigger slightly early (10 MB headroom for 700 MB -> 690 MB) so finalized MP4 stays strictly <= max_mb!
        if max_mb > 0:
            max_bytes = max_mb * 1024 * 1024
            headroom = min(10 * 1024 * 1024, max(256 * 1024, int(max_bytes * 0.03)))
            split_bytes = max(512 * 1024, max_bytes - headroom)
        else:
            split_bytes = 0

        stage_path = recording_staging_path(rec_path)
        while True:
            time.sleep(0.5)
            with self._lock:
                if self._proc is not proc or self._user_stopping or not self.is_recording:
                    return
            if proc.poll() is not None:
                return
            try:
                if stage_path.exists():
                    sz = stage_path.stat().st_size
                elif rec_path.exists():
                    sz = rec_path.stat().st_size
                else:
                    sz = 0
            except Exception:
                sz = 0
            self.current_record_bytes = sz
            if split_bytes > 0 and sz >= split_bytes:
                with self._lock:
                    if self._proc is not proc or self._user_stopping or self._rotating:
                        return
                    self._rotating = True
                try:
                    # Cleanly finalize current MP4 segment before starting the next one
                    feeders = self._audio_feeders
                    self._audio_feeders = []
                    for f in feeders:
                        f.stop()
                    if feeders:
                        try:
                            proc.wait(timeout=2.8)
                        except Exception:
                            pass
                    if proc.poll() is None:
                        self._graceful_stop_ffmpeg(proc, self._stdin_is_control, wait_sec=2.8)
                    try:
                        act_f = recording_active_file(rec_path)
                        final_sz = act_f.stat().st_size if act_f is not None else sz
                    except Exception:
                        final_sz = sz
                    if self._user_stopping:
                        self._publish_or_spawn_finalize(rec_path)
                        return
                    # Fast-path hybrid_fragmented publish takes ~1ms (instant Explorer duration!), else background remux
                    self._publish_or_spawn_finalize(rec_path)
                    next_cfg = dict(cfg_copy)
                    if "_orig_record_max_mb" in next_cfg:
                        next_cfg["record_max_mb"] = next_cfg["_orig_record_max_mb"]
                    new_path = self._start_local(next_cfg, cast=False, record=True, record_dir=record_dir)
                    if new_path is not None and self.on_record_rotated:
                        self.on_record_rotated(rec_path, new_path, final_sz)
                finally:
                    with self._lock:
                        self._rotating = False
                return

    @staticmethod
    def _publish_or_spawn_finalize(rec_path: Path) -> None:
        """Publish cleanly closed hybrid_fragmented staging file synchronously (~1ms, instant Explorer duration!),
        falling back to tracked background remux only when a full FFmpeg copy recovery is required."""
        st = recording_staging_path(rec_path)
        if st.exists():
            hdr = mp4_inspect_header(st)
            if (not hdr["has_moof"]) and hdr["mvhd_dur"] > 0.0 and hdr["mvhd_ver"] == 0 and 0 < hdr["mvhd_timescale"] <= 10000:
                if finalize_mp4_metadata(rec_path):
                    return
        spawn_finalize_mp4(rec_path)

    def _pump_stdout_ts(self, proc: subprocess.Popen) -> None:
        try:
            fd = proc.stdout.fileno() if proc.stdout else -1
            while fd >= 0:
                # 15040 = 80 * 188 bytes (MPEG-TS aligned, ~5ms @ 24Mbps -> 4x lower Python GIL/syscall overhead!)
                chunk = os.read(fd, 15040)
                if not chunk:
                    break
                if self.on_ts_chunk:
                    self.on_ts_chunk(chunk)
        except Exception:
            pass

    def start_student_demo(
        self,
        cfg: dict,
        student_ip: str,
        remote_port: int = 12346,
        mjpeg_url: Optional[str] = None,
        audio_pcm_url: Optional[str] = None,
    ) -> None:
        """Hardware NVENC dual-stream relay of a student's screen (+ decoupled 48kHz PCM audio) to the whole class.
        Works for BOTH wired desktops (/stream.mjpeg + /audio.pcm) AND Wi-Fi laptops (/api/rev_stream + /api/rev_audio)
        with 0% CPU encoding load on the demoed student PC!
        """
        self._recover_times.clear()
        self._start_student_demo_internal(
            cfg, student_ip, remote_port=remote_port, mjpeg_url=mjpeg_url, audio_pcm_url=audio_pcm_url
        )

    def _start_student_demo_internal(
        self,
        cfg: dict,
        student_ip: str,
        remote_port: int = 12346,
        mjpeg_url: Optional[str] = None,
        audio_pcm_url: Optional[str] = None,
    ) -> None:
        self._stop_internal(discard=False, finalize=False, keep_spec=True)
        self._user_stopping = False
        self._last_start_spec = ("demo", dict(cfg), student_ip, remote_port, mjpeg_url, audio_pcm_url)
        self._last_start_mono = time.monotonic()
        ffmpeg = find_ffmpeg()
        codec = cfg.get("codec", "h264_nvenc")

        use_http_ts = self.on_ts_chunk is not None
        ts_target = "pipe:1" if use_http_ts else f"udp://{cfg.get('multicast_ip', '239.255.10.10')}:{int(cfg.get('video_port', 12340))}?pkt_size=1316&ttl={int(cfg.get('ttl', 4))}&buffer_size=2097152" + (f"&localaddr={cfg.get('teacher_ip', '').strip()}" if cfg.get("teacher_ip", "").strip() else "")

        src_mjpeg = mjpeg_url or f"http://{student_ip}:{remote_port}/stream.mjpeg?q=hd"
        src_audio = audio_pcm_url if audio_pcm_url is not None else f"http://{student_ip}:{remote_port}/audio.pcm"

        enable_wifi_sub = bool(use_http_ts and self.on_wifi_ts_chunk is not None)
        wifi_pipe_reader: Optional[NamedPipeReader] = None
        if enable_wifi_sub:
            try:
                wp_name = _make_pipe_path("cc_demo_wifi")
                wifi_pipe_reader = NamedPipeReader(wp_name)
            except Exception:
                wifi_pipe_reader = None
                enable_wifi_sub = False

        cmd = [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "warning", "-stats",
            "-fflags", "+nobuffer", "-flags", "+low_delay",
            "-probesize", "32768", "-analyzeduration", "0",
            "-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "2",
            "-f", "mpjpeg",
            "-i", src_mjpeg,
        ]
        if enable_wifi_sub:
            cmd += [
                "-filter_complex",
                "[0:v]setpts=(RTCTIME-RTCSTART)/(TB*1000000),scale=trunc(iw/2)*2:trunc(ih/2)*2,format=yuv420p,split=2[vwired][vw0];"
                "[vw0]scale=1280:720:flags=fast_bilinear,format=yuv420p[vwifi]",
                "-map", "[vwired]",
            ]
        else:
            cmd += [
                "-filter_complex",
                "[0:v]setpts=(RTCTIME-RTCSTART)/(TB*1000000),scale=trunc(iw/2)*2:trunc(ih/2)*2,format=yuv420p[vwired]",
                "-map", "[vwired]",
            ]

        cmd += _video_encode_args(codec, 30, 30, "10M", "12M", "800k", is_record=False)
        cmd += [
            "-max_interleave_delta", "0",
            "-flush_packets", "1",
            "-f", "mpegts",
            "-mpegts_flags", "+resend_headers+pat_pmt_at_frames",
            "-muxdelay", "0",
            "-muxpreload", "0",
            ts_target,
        ]
        if enable_wifi_sub and wifi_pipe_reader is not None:
            cmd += ["-map", "[vwifi]"]
            cmd += _video_encode_args("h264", 30, 30, "1800k", "2000k", "400k", is_record=False)
            cmd += [
                "-max_interleave_delta", "0",
                "-flush_packets", "1",
                "-f", "mpegts",
                "-mpegts_flags", "+resend_headers+pat_pmt_at_frames",
                "-muxdelay", "0",
                "-muxpreload", "0",
                wifi_pipe_reader.pipe_name,
            ]

        if enable_wifi_sub and wifi_pipe_reader is not None and self.on_wifi_ts_chunk is not None:
            self._wifi_pipe_reader = wifi_pipe_reader
            threading.Thread(target=wifi_pipe_reader.pump_to, args=(self.on_wifi_ts_chunk,), daemon=True).start()

        # Strip system proxy env vars (e.g. Clash Verge) so FFmpeg connects directly to Student LAN IP!
        clean_env = dict(os.environ)
        for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
            clean_env.pop(k, None)
        clean_env["NO_PROXY"] = "*"
        clean_env["no_proxy"] = "*"

        creation_flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        proc = subprocess.Popen(
            cmd,
            env=clean_env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE if use_http_ts else subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            bufsize=0,
            creationflags=creation_flags,
        )
        demo_aud_ev = threading.Event()
        with self._lock:
            self._proc = proc
            self.is_casting = True
            self.is_recording = False
            self.current_record_path = None
            self._demo_audio_stop = demo_aud_ev
        if use_http_ts and proc.stdout:
            threading.Thread(target=self._pump_stdout_ts, args=(proc,), daemon=True).start()
        if src_audio and self.on_pcm_chunk is not None:
            threading.Thread(target=self._relay_student_pcm, args=(src_audio, demo_aud_ev), daemon=True).start()

        threading.Thread(target=self._watch_stderr, args=(proc,), daemon=True).start()

    def _relay_student_pcm(self, audio_url: str, stop_ev: threading.Event) -> None:
        """Pull 48kHz stereo PCM from the demoed student and fan out to all wired & Wi-Fi students."""
        import http.client
        import socket as _sock
        import urllib.parse as _up

        parsed = _up.urlparse(audio_url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 12346
        path = parsed.path or "/audio.pcm"
        if parsed.query:
            path += f"?{parsed.query}"

        while not stop_ev.is_set() and not self._user_stopping:
            conn = None
            try:
                conn = http.client.HTTPConnection(host, port, timeout=4.0)
                conn.connect()
                if conn.sock:
                    conn.sock.setsockopt(_sock.IPPROTO_TCP, _sock.TCP_NODELAY, 1)
                conn.request("GET", path, headers={"Connection": "close"})
                resp = conn.getresponse()
                if resp.status != 200:
                    time.sleep(0.4)
                    continue
                try:
                    sr = int(resp.getheader("X-Audio-Rate") or "48000")
                    ch = int(resp.getheader("X-Audio-Channels") or "2")
                except Exception:
                    sr, ch = 48000, 2
                in_chunk = max(480, (sr // 100) * (max(1, ch) * 2))
                while not stop_ev.is_set() and not self._user_stopping:
                    raw = resp.read(in_chunk)
                    if not raw:
                        break
                    if sr != 48000 or ch != 2:
                        st = WasapiDualAudioFeeder._to_stereo_48k(raw, ch, sr, 48000)
                        out = st.tobytes()
                    else:
                        out = raw
                    if out and self.on_pcm_chunk:
                        self.on_pcm_chunk(out)
            except Exception:
                if not stop_ev.is_set():
                    time.sleep(0.35)
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass

    def _watch_stderr(self, proc: subprocess.Popen) -> None:
        buf = ""
        err_lines: collections.deque = collections.deque(maxlen=6)
        try:
            while proc.stderr:
                ch = proc.stderr.read(1)
                if not ch:
                    break
                c = ch.decode("utf-8", errors="ignore")
                if c in ("\r", "\n"):
                    line = buf.strip()
                    m = self.STATS_RE.search(line)
                    if m and self.on_stats:
                        self.on_stats({
                            "fps": m.group(1),
                            "time": m.group(2).split(".")[0],
                            "bitrate": m.group(3),
                        })
                    elif line and "Guessed Channel Layout" not in line:
                        err_lines.append(line)
                    buf = ""
                else:
                    buf += c
        except Exception:
            pass
        finally:
            code = proc.wait()
            last_err = " | ".join(list(err_lines)[-2:]) if err_lines else ""
            with self._lock:
                is_current = (self._proc is proc)
                is_rot = self._rotating
                was_casting = self.is_casting
                was_recording = self.is_recording
                rec_to_fix = self.current_record_path if (is_current and not is_rot and was_recording) else None
                spec = self._last_start_spec if is_current else None
                user_stop = self._user_stopping

            if rec_to_fix is not None:
                spawn_finalize_mp4(rec_to_fix)

            if not is_current or is_rot:
                return

            # Clean up old feeders & Wi-Fi pipe before either recovering or stopping
            feeders = self._audio_feeders
            self._audio_feeders = []
            for f in feeders:
                f.stop()
            with self._lock:
                old_wpr = self._wifi_pipe_reader
                self._wifi_pipe_reader = None
            if old_wpr is not None:
                old_wpr.close()

            if user_stop:
                with self._lock:
                    if self._proc is proc:
                        self._proc = None
                        self.is_casting = False
                        self.is_recording = False
                if self.on_stopped:
                    self.on_stopped("正常停止")
                return

            # UNEXPECTED EXIT (even if code == 0, e.g. ddagrab DXGI_ERROR_ACCESS_LOST EOF on UAC/display switch!)
            if code == 0:
                detail = f"unexpected_eof: {last_err[:160]}" if last_err else "unexpected_eof (DXGI桌面切换或输入中断)"
            else:
                detail = f"exit={code}" if not last_err else f"exit={code}: {last_err[:160]}"

            # Attempt seamless automatic recovery (up to 5 retries per rolling 60s window -> handles unlimited classroom UAC/display glitches!)
            now_m = time.monotonic()
            while self._recover_times and (now_m - self._recover_times[0]) > 60.0:
                self._recover_times.popleft()

            can_recover = bool(self.auto_recover and spec is not None and len(self._recover_times) < 5)
            if can_recover:
                with self._lock:
                    self._recovering = True
                attempt_n = len(self._recover_times) + 1
                self._recover_times.append(now_m)
                # If ddagrab failed rapidly twice in a row (<= 10s lifetime), switch recovery to gdigrab fallback!
                err_low = last_err.lower()
                if IS_WIN and spec[0] == "local" and (
                    ("ddagrab" in err_low and attempt_n >= 2)
                    or ((now_m - self._last_start_mono) < 10.0 and attempt_n >= 2)
                ):
                    self._force_gdigrab = True
                backoff = min(2.0, 0.45 * attempt_n)
                # Sleep in small increments so manual stop() interrupts recovery instantly
                slept = 0.0
                while slept < backoff and not self._user_stopping:
                    time.sleep(0.1)
                    slept += 0.1
                if self._user_stopping:
                    with self._lock:
                        self._recovering = False
                        self._proc = None
                        self.is_casting = False
                        self.is_recording = False
                    if self.on_stopped:
                        self.on_stopped("正常停止")
                    return
                try:
                    if spec[0] == "local":
                        _, s_cfg, s_cast, s_rec, s_rdir = spec
                        next_cfg = dict(s_cfg)
                        if "_orig_record_max_mb" in next_cfg:
                            next_cfg["record_max_mb"] = next_cfg["_orig_record_max_mb"]
                        new_path = self._start_local(next_cfg, cast=s_cast, record=s_rec, record_dir=s_rdir)
                        with self._lock:
                            self._recovering = False
                        if s_rec and rec_to_fix is not None and new_path is not None and self.on_record_rotated:
                            try:
                                act_fix = recording_active_file(rec_to_fix)
                                fsz = act_fix.stat().st_size if act_fix is not None else 0
                            except Exception:
                                fsz = 0
                            self.on_record_rotated(rec_to_fix, new_path, fsz)
                    else:
                        _, s_cfg, s_ip, s_port, s_mjpeg, s_aud = spec
                        self._start_student_demo_internal(
                            dict(s_cfg), s_ip, remote_port=s_port, mjpeg_url=s_mjpeg, audio_pcm_url=s_aud
                        )
                        with self._lock:
                            self._recovering = False
                    if self.on_recovered:
                        cap_tag = " [GDI备用采集]" if self._force_gdigrab else ""
                        self.on_recovered(f"第 {attempt_n} 次自动无缝恢复{cap_tag}（原中断原因：{detail}）")
                    return
                except Exception as rec_e:
                    detail = f"{detail} | 自动恢复失败: {rec_e}"
                    with self._lock:
                        self._recovering = False

            with self._lock:
                if self._proc is proc or self._proc is None:
                    self._proc = None
                    self.is_casting = False
                    self.is_recording = False
            if self.on_stopped:
                self.on_stopped(detail)

    def stop(self, discard: bool = False, finalize: bool = True) -> None:
        self._stop_internal(discard=discard, finalize=finalize, keep_spec=False)

    def _stop_internal(self, discard: bool = False, finalize: bool = True, keep_spec: bool = False) -> None:
        self._user_stopping = True
        if not keep_spec:
            self._last_start_spec = None
            self._recovering = False
        feeders = self._audio_feeders
        self._audio_feeders = []
        for f in feeders:
            f.stop()
        with self._lock:
            proc = self._proc
            was_recording = self.is_recording
            had_ctrl_stdin = self._stdin_is_control
            rec_path = self.current_record_path if was_recording else None
            wpr = self._wifi_pipe_reader
            demo_ev = self._demo_audio_stop
            self._demo_audio_stop = None
            self._wifi_pipe_reader = None
            self._proc = None
            if not keep_spec:
                self.is_casting = False
                self.is_recording = False
            self._stdin_is_control = False
        if demo_ev is not None:
            demo_ev.set()
        if proc and proc.poll() is None:
            if was_recording and not had_ctrl_stdin:
                # Audio-pipe recording: wait briefly for FFmpeg to see audio pipe EOF and exit cleanly
                try:
                    proc.wait(timeout=2.5)
                except Exception:
                    pass
            if proc.poll() is None:
                self._graceful_stop_ffmpeg(proc, had_ctrl_stdin, wait_sec=2.8)
        if wpr is not None:
            wpr.close()
        if rec_path is not None:
            if discard:
                def _del_short(p: Path):
                    st_p = recording_staging_path(p)
                    tmp_p = p.with_name(f".{p.stem}.__faststart__.mp4")
                    old_tmp_p = p.with_name(p.stem + ".__faststart__.mp4")
                    for _ in range(8):
                        try:
                            for cand in (st_p, p, tmp_p, old_tmp_p):
                                if cand.exists():
                                    cand.unlink()
                            break
                        except PermissionError:
                            time.sleep(0.2)
                        except Exception:
                            break
                threading.Thread(target=_del_short, args=(rec_path,), daemon=True).start()
            elif finalize:
                self._publish_or_spawn_finalize(rec_path)
