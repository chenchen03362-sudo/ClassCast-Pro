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

# Never route local LAN/Wi-Fi connections through system HTTP proxies (e.g. Clash Verge)
urllib.request.install_opener(urllib.request.build_opener(urllib.request.ProxyHandler({})))

from PySide6.QtCore import QRect, Qt, QTimer, Signal, QObject
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import (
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

from common.platform_utils import IS_WIN, find_mpv_bin
from common.protocol import get_app_root

WH_KEYBOARD_LL = 13
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105
LLKHF_EXTENDED = 0x0001
LLKHF_INJECTED = 0x0010

user32 = None
if IS_WIN:
    import ctypes.wintypes as wt

    user32 = ctypes.windll.user32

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
    """Zero-latency (~25ms), proxy-immune WASAPI callback player for Student /audio.pcm & /api/rev_audio."""

    def __init__(self, url: str):
        self.url = url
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

    def _run(self) -> None:
        use_pa = False
        pyaudio = None
        sd = None
        if IS_WIN:
            try:
                import pyaudiowpatch as pyaudio
                use_pa = True
            except Exception:
                pass
        if not use_pa:
            try:
                import sounddevice as sd
            except Exception:
                return
        parsed = urllib.parse.urlparse(self.url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 12346
        path = parsed.path or "/audio.pcm"
        if parsed.query:
            path += f"?{parsed.query}"

        p = None
        stream = None
        opened_spec: tuple[int, int] | None = None
        fb = 4

        def _ensure_stream(sr: int, ch: int):
            nonlocal p, stream, opened_spec, fb
            if opened_spec == (sr, ch) and stream is not None:
                return
            if stream is not None:
                try:
                    if use_pa:
                        stream.stop_stream()
                    else:
                        stream.stop()
                    stream.close()
                except Exception:
                    pass
                stream = None
            fb = max(2, ch * 2)
            chunk_frames = max(120, sr // 100)  # 10ms

            if use_pa and pyaudio is not None:
                if p is None:
                    p = pyaudio.PyAudio()

                def _cb(in_data, frame_count, time_info, status):
                    need = frame_count * fb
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
                    return (out, pyaudio.paContinue)

                stream = p.open(
                    format=pyaudio.paInt16,
                    channels=ch,
                    rate=sr,
                    output=True,
                    frames_per_buffer=chunk_frames,
                    stream_callback=_cb,
                )
                stream.start_stream()
            elif sd is not None:
                def _sd_cb(outdata, frames, time_info, status):
                    need = frames * fb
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

                stream = sd.RawOutputStream(
                    samplerate=sr,
                    channels=ch,
                    dtype="int16",
                    blocksize=chunk_frames,
                    callback=_sd_cb,
                )
                stream.start()
            opened_spec = (sr, ch)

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
                        time.sleep(0.4)
                        continue
                    try:
                        sr = int(resp.getheader("X-Audio-Rate") or "48000")
                        ch = int(resp.getheader("X-Audio-Channels") or "2")
                    except Exception:
                        sr, ch = 48000, 2
                    sr = sr if 8000 <= sr <= 192000 else 48000
                    ch = 2 if ch >= 2 else 1
                    _ensure_stream(sr, ch)
                    chunk_bytes = max(480, (sr // 100) * (ch * 2))
                    max_bytes = (sr * (ch * 2) * 80) // 1000
                    trim_bytes = (sr * (ch * 2) * 25) // 1000
                    while not self._stop.is_set():
                        chunk = resp.read(chunk_bytes)
                        if not chunk:
                            break
                        with self._lock:
                            self._buf.extend(chunk)
                            if len(self._buf) > max_bytes:
                                drop = ((len(self._buf) - trim_bytes) // fb) * fb
                                if drop > 0:
                                    del self._buf[:drop]
                except Exception:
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
            if stream is not None:
                try:
                    if use_pa:
                        stream.stop_stream()
                    else:
                        stream.stop()
                    stream.close()
                except Exception:
                    pass
            if p is not None:
                try:
                    p.terminate()
                except Exception:
                    pass


class _ViewerSignals(QObject):
    status_msg = Signal(str, str)
    frame_ready = Signal()
    restart_audio = Signal()


class LiveScreenCanvas(QWidget):
    """Zero-buffer native Qt canvas that always paints the exact newest decoded QImage with <1ms overhead."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMouseTracking(True)
        self.setAttribute(Qt.WA_OpaquePaintEvent, True)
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
    ):
        super().__init__(parent)
        self.student_name = student_name
        self.student_ip = student_ip
        self.port = port
        self.teacher_http_port = teacher_http_port
        self.on_demo_toggle = on_demo_toggle
        self.on_quality_change = on_quality_change
        self.on_reverse_toggle = on_reverse_toggle
        self._reverse_mode = False
        self.base_url = f"http://{student_ip}:{port}"
        self._quality_key = "hd"
        self.snap_dir = snap_dir or (Path.home() / "Desktop" / "学生提交作业")
        self._vsig = _ViewerSignals()
        self._vsig.status_msg.connect(self._set_status_msg)
        self._vsig.restart_audio.connect(self._restart_audio_if_enabled)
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

        self.setWindowFlags(
            Qt.Window
            | Qt.WindowMinimizeButtonHint
            | Qt.WindowMaximizeButtonHint
            | Qt.WindowCloseButtonHint
        )
        self.setWindowTitle(f"远程控制 - {student_name} ({student_ip}) [零延迟直连]")
        self.resize(1280, 760)
        self.setMinimumSize(640, 400)
        self.setStyleSheet("background-color: #1C1C1E; color: #F5F5F7; font-family: 'Microsoft YaHei UI', sans-serif;")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 10)
        layout.setSpacing(8)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.status_lbl = QLabel(f"[共同操作] 连接中 · {student_name} ({student_ip})")
        self.status_lbl.setStyleSheet("color: #34C759; font-weight: 600; font-size: 13px;")
        self.status_lbl.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        bar.addWidget(self.status_lbl, 1)

        self.qual_cmb = QComboBox()
        self.qual_cmb.setFocusPolicy(Qt.NoFocus)
        self.qual_cmb.addItems(["极速零延迟 (720p)", "高清零延迟 (1080p)", "原画超清 (1080p)"])
        self.qual_cmb.setCurrentIndex(1)
        self.qual_cmb.setStyleSheet(
            "QComboBox { background: #2C2C2E; color: #F5F5F7; border: 1px solid #3A3A3C; border-radius: 7px; padding: 5px 10px; font-size: 12px; }"
            "QComboBox QAbstractItemView { background: #2C2C2E; color: #F5F5F7; selection-background-color: #007AFF; }"
        )
        self.qual_cmb.currentIndexChanged.connect(self._on_quality_changed)
        bar.addWidget(self.qual_cmb)

        self.demo_btn = QPushButton("投屏给全班看 (30FPS)")
        self.demo_btn.setCheckable(True)
        self.demo_btn.setChecked(False)
        self.demo_btn.setFocusPolicy(Qt.NoFocus)
        self.demo_btn.setStyleSheet(
            "QPushButton { background: #2C2C2E; color: #F5F5F7; border: 1px solid #3A3A3C; border-radius: 7px; padding: 6px 12px; font-size: 12px; font-weight: 500; }"
            "QPushButton:hover { background: #3A3A3C; }"
            "QPushButton:checked { background: #FF9500; border: none; color: #FFFFFF; font-weight: 600; }"
        )
        self.demo_btn.toggled.connect(self._toggle_demo)
        bar.addWidget(self.demo_btn)

        self.snap_btn = QPushButton("截屏")
        self.snap_btn.setFocusPolicy(Qt.NoFocus)
        self.snap_btn.setToolTip("抓取该学生当前原画高清截屏并保存到作业目录")
        self.snap_btn.setStyleSheet(
            "QPushButton { background: #2C2C2E; color: #F5F5F7; border: 1px solid #3A3A3C; border-radius: 7px; padding: 6px 12px; font-size: 12px; }"
            "QPushButton:hover { background: #3A3A3C; }"
        )
        self.snap_btn.clicked.connect(self._take_snapshot)
        bar.addWidget(self.snap_btn)

        self.audio_btn = QPushButton("学生声音：已开启")
        self.audio_btn.setCheckable(True)
        self.audio_btn.setChecked(True)
        self.audio_btn.setFocusPolicy(Qt.NoFocus)
        self.audio_btn.setStyleSheet(
            "QPushButton { background: #34C759; color: #FFFFFF; border: none; border-radius: 7px; padding: 6px 12px; font-size: 12px; font-weight: 600; }"
            "QPushButton:!checked { background: #2C2C2E; color: #AEAEB2; border: 1px solid #3A3A3C; font-weight: 500; }"
        )
        self.audio_btn.toggled.connect(self._toggle_audio)
        bar.addWidget(self.audio_btn)

        self.mode_seg = QFrame()
        self.mode_seg.setObjectName("CtrlModeSeg")
        self.mode_seg.setStyleSheet(
            "QFrame#CtrlModeSeg { background: #2C2C2E; border: 1px solid #3A3A3C; border-radius: 8px; }"
        )
        seg_lay = QHBoxLayout(self.mode_seg)
        seg_lay.setContentsMargins(2, 2, 2, 2)
        seg_lay.setSpacing(2)

        self.btn_mode_view = QPushButton("观看模式")
        self.btn_mode_view.setFocusPolicy(Qt.NoFocus)
        self.btn_mode_view.setToolTip("仅观看学生画面，不向学生发送键鼠操作")
        self.btn_mode_view.clicked.connect(lambda: self.set_control_mode("view"))
        seg_lay.addWidget(self.btn_mode_view)

        self.btn_mode_shared = QPushButton("共同操作")
        self.btn_mode_shared.setFocusPolicy(Qt.NoFocus)
        self.btn_mode_shared.setToolTip("老师与学生可同时使用键鼠操作")
        self.btn_mode_shared.clicked.connect(lambda: self.set_control_mode("shared"))
        seg_lay.addWidget(self.btn_mode_shared)

        self.btn_mode_exclusive = QPushButton("全权控制")
        self.btn_mode_exclusive.setFocusPolicy(Qt.NoFocus)
        self.btn_mode_exclusive.setToolTip("老师独占操作，自动锁定学生本地鼠标与键盘")
        self.btn_mode_exclusive.clicked.connect(lambda: self.set_control_mode("exclusive"))
        seg_lay.addWidget(self.btn_mode_exclusive)
        bar.addWidget(self.mode_seg)

        close_btn = QPushButton("关闭")
        close_btn.setFocusPolicy(Qt.NoFocus)
        close_btn.setStyleSheet(
            "QPushButton { background: #FF3B30; color: #FFFFFF; border: none; border-radius: 7px; padding: 6px 14px; font-size: 12px; font-weight: 600; }"
            "QPushButton:hover { background: #E02B20; }"
        )
        close_btn.clicked.connect(self.close)
        bar.addWidget(close_btn)
        layout.addLayout(bar)

        self.video_box = LiveScreenCanvas(self)
        self.video_box.installEventFilter(self)
        self._vsig.frame_ready.connect(self.video_box.update)
        layout.addWidget(self.video_box, 1)
        self.video_box.setFocus()

        self._last_move_ts = 0.0
        self._input_q: queue.Queue = queue.Queue(maxsize=512)

        self._exclusive_keepalive_timer = QTimer(self)
        self._exclusive_keepalive_timer.setInterval(1500)
        self._exclusive_keepalive_timer.timeout.connect(self._send_exclusive_keepalive)

        self._hook_handle = None
        self._hook_proc = None
        self._install_kb_hook()

        threading.Thread(target=self._fetch_screen_info, daemon=True).start()
        threading.Thread(target=self._input_worker, daemon=True).start()
        threading.Thread(target=self._mjpeg_worker, daemon=True).start()

        self.set_control_mode(self.control_mode, notify_student=(self.control_mode == "exclusive"))

        if self.audio_enabled:
            QTimer.singleShot(80, self._start_audio_player)

    def _set_status_msg(self, text: str, color: str = "#34C759"):
        self.status_lbl.setText(text)
        self.status_lbl.setStyleSheet(f"color: {color}; font-weight: 600; font-size: 13px;")

    def _mode_badge_info(self) -> tuple[str, str]:
        if self.control_mode == "exclusive":
            return "全权控制 · 学生已锁定", "#FF9F0A"
        if self.control_mode == "view":
            return "观看模式 · 仅查看", "#64D2FF"
        return "共同操作", "#34C759"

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

    def _fetch_screen_info(self):
        try:
            data = urllib.request.urlopen(f"{self.base_url}/screen_info", timeout=2.0).read()
            info = json.loads(data.decode("utf-8"))
            self.remote_w = max(320, int(info.get("w", 1920)))
            self.remote_h = max(240, int(info.get("h", 1080)))
            self._vsig.status_msg.emit(self._default_status_text(), "#34C759")
        except Exception:
            pass

    def _mjpeg_worker(self):
        """Reads direct MJPEG stream (~30ms) with automatic outbound reverse-tunnel fallback for Wi-Fi firewalled PCs."""
        direct_fails = 0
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
                    conn = http.client.HTTPConnection(self.student_ip, self.port, timeout=1.5)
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
                    if direct_fails >= 1 and self.on_reverse_toggle is not None:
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

    def _install_kb_hook(self):
        if not IS_WIN or user32 is None:
            return
        try:
            def _ll_cb(nCode, wParam, lParam):
                if nCode == 0 and self.control_enabled and not self._stop.is_set():
                    try:
                        fg = user32.GetForegroundWindow()
                        my_hwnd = int(self.winId())
                        if fg == my_hwnd and self.isVisible():
                            kb = ctypes.cast(lParam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                            if not (kb.flags & LLKHF_INJECTED):
                                vk = int(kb.vkCode)
                                scan = int(kb.scanCode)
                                ext = bool(kb.flags & LLKHF_EXTENDED)
                                if wParam in (WM_KEYDOWN, WM_SYSKEYDOWN):
                                    self._send_input({"type": "key_down", "vk": vk, "scan": scan, "ext": ext})
                                    return 1
                                elif wParam in (WM_KEYUP, WM_SYSKEYUP):
                                    self._send_input({"type": "key_up", "vk": vk, "scan": scan, "ext": ext})
                                    return 1
                    except Exception:
                        pass
                return user32.CallNextHookEx(self._hook_handle, nCode, wParam, lParam)

            self._hook_proc = HOOKPROC(_ll_cb)
            self._hook_handle = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._hook_proc, None, 0)
        except Exception:
            self._hook_handle = None

    def _uninstall_kb_hook(self):
        if self._hook_handle and user32 is not None:
            try:
                user32.UnhookWindowsHookEx(self._hook_handle)
            except Exception:
                pass
            self._hook_handle = None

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

    def set_control_mode(self, mode: str, notify_student: bool = True):
        if mode not in ("view", "shared", "exclusive"):
            mode = "shared"
        self.control_mode = mode
        self.control_enabled = mode != "view"

        idle_qss = (
            "QPushButton { background: transparent; color: #AEAEB2; border: none; border-radius: 6px; "
            "padding: 4px 10px; font-size: 12px; font-weight: 500; }"
            "QPushButton:hover { background: rgba(255, 255, 255, 0.08); color: #F5F5F7; }"
        )
        active_styles = {
            "view": (
                "QPushButton { background: #5E5CE6; color: #FFFFFF; border: none; border-radius: 6px; "
                "padding: 4px 10px; font-size: 12px; font-weight: 600; }"
            ),
            "shared": (
                "QPushButton { background: #007AFF; color: #FFFFFF; border: none; border-radius: 6px; "
                "padding: 4px 10px; font-size: 12px; font-weight: 600; }"
            ),
            "exclusive": (
                "QPushButton { background: #FF453A; color: #FFFFFF; border: none; border-radius: 6px; "
                "padding: 4px 10px; font-size: 12px; font-weight: 700; }"
            ),
        }
        self.btn_mode_view.setStyleSheet(active_styles["view"] if mode == "view" else idle_qss)
        self.btn_mode_shared.setStyleSheet(active_styles["shared"] if mode == "shared" else idle_qss)
        self.btn_mode_exclusive.setStyleSheet(active_styles["exclusive"] if mode == "exclusive" else idle_qss)

        mode_lbl, mode_col = self._mode_badge_info()
        self.setWindowTitle(f"远程控制 - {self.student_name} ({self.student_ip}) [{mode_lbl}]")
        self._set_status_msg(self._default_status_text(), mode_col)

        if mode == "exclusive":
            if not self._exclusive_keepalive_timer.isActive():
                self._exclusive_keepalive_timer.start()
        else:
            if self._exclusive_keepalive_timer.isActive():
                self._exclusive_keepalive_timer.stop()

        if notify_student:
            if mode == "view":
                self._send_input({"type": "release_all_mods"}, force=True)
            self._send_input({"type": "control_mode", "mode": mode}, force=True)

    def _toggle_ctrl(self, checked: bool):
        self.set_control_mode("shared" if checked else "view")

    def _toggle_audio(self, checked: bool):
        self.audio_enabled = checked
        self.audio_btn.setText("学生声音：已开启" if checked else "学生声音：已静音")
        if checked:
            self._start_audio_player()
        else:
            self._stop_audio_player()

    def _map_pos(self, pos) -> tuple[float, float] | None:
        r = self.video_box.draw_rect
        if r.width() <= 10 or r.height() <= 10:
            return None
        rx = (pos.x() - r.x()) / float(r.width())
        ry = (pos.y() - r.y()) / float(r.height())
        if 0.0 <= rx <= 1.0 and 0.0 <= ry <= 1.0:
            return rx, ry
        return None

    def _send_input(self, payload: dict, force: bool = False):
        if not self.control_enabled and not force:
            return
        try:
            self._input_q.put_nowait(payload)
        except queue.Full:
            try:
                self._input_q.get_nowait()
                self._input_q.put_nowait(payload)
            except Exception:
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
            want_rev = self._reverse_mode
            if conn is not None and conn_rev != want_rev:
                try:
                    conn.close()
                except Exception:
                    pass
                conn = None
            for _ in range(2):
                try:
                    if conn is None:
                        if want_rev:
                            conn = http.client.HTTPConnection("127.0.0.1", self.teacher_http_port, timeout=1.5)
                        else:
                            conn = http.client.HTTPConnection(self.student_ip, self.port, timeout=1.0)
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
        if obj is self.video_box and self.control_enabled:
            etype = event.type()
            if etype == event.Type.MouseMove:
                now = time.perf_counter()
                if now - self._last_move_ts > 0.008:
                    p = self._map_pos(event.position())
                    if p:
                        self._last_move_ts = now
                        self._send_input({"type": "move", "x": p[0], "y": p[1]})
            elif etype in (event.Type.MouseButtonPress, event.Type.MouseButtonDblClick):
                p = self._map_pos(event.position())
                if p:
                    btn = "right" if event.button() == Qt.RightButton else ("middle" if event.button() == Qt.MiddleButton else "left")
                    self._send_input({"type": "down", "btn": btn, "x": p[0], "y": p[1]})
            elif etype == event.Type.MouseButtonRelease:
                p = self._map_pos(event.position())
                if p:
                    btn = "right" if event.button() == Qt.RightButton else ("middle" if event.button() == Qt.MiddleButton else "left")
                    self._send_input({"type": "up", "btn": btn, "x": p[0], "y": p[1]})
            elif etype == event.Type.Wheel:
                delta = event.angleDelta().y()
                self._send_input({"type": "wheel", "delta": delta})
            elif not IS_WIN and etype == event.Type.KeyPress:
                vk = _qt_key_to_vk(event.key())
                if vk:
                    self._send_input({"type": "key_down", "vk": vk, "scan": 0, "ext": False})
                    return True
            elif not IS_WIN and etype == event.Type.KeyRelease:
                vk = _qt_key_to_vk(event.key())
                if vk:
                    self._send_input({"type": "key_up", "vk": vk, "scan": 0, "ext": False})
                    return True
        return super().eventFilter(obj, event)

    def changeEvent(self, event):
        if event.type() == event.Type.ActivationChange and not self.isActiveWindow():
            if self.control_enabled:
                self._send_input({"type": "release_all_mods"}, force=True)
        super().changeEvent(event)

    def closeEvent(self, event):
        self._uninstall_kb_hook()
        if hasattr(self, "_exclusive_keepalive_timer"):
            self._exclusive_keepalive_timer.stop()
        if self.demo_casting and self.on_demo_toggle:
            self.demo_casting = False
            self.on_demo_toggle(self.student_ip, False)
        self._send_input({"type": "release_all_mods"}, force=True)
        self._send_input({"type": "control_mode", "mode": "shared"}, force=True)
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
        with self._stream_lock:
            old_conn = self._stream_conn
            self._stream_conn = None
        if old_conn:
            try:
                old_conn.close()
            except Exception:
                pass
        self._stop_audio_player()
        super().closeEvent(event)
