import ctypes
import faulthandler
import math
import os
import random
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import uuid
from datetime import datetime
from pathlib import Path

# Bypass Windows system proxy (e.g. Clash Verge) for all LAN HTTP requests
urllib.request.install_opener(urllib.request.build_opener(urllib.request.ProxyHandler({})))

# Allow running both directly and via PyInstaller
APP_DIR = Path(__file__).resolve().parent.parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from PySide6.QtCore import QMimeData, QPoint, QPointF, QRectF, QSize, Qt, QTimer, Signal, QObject
from PySide6.QtGui import QAction, QBrush, QColor, QDrag, QGuiApplication, QIcon, QImage, QKeySequence, QPainter, QPen, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QApplication,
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
    QLineEdit,
    QListWidget,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QSystemTrayIcon,
    QTextEdit,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)

from common.chat_store import ChatHistoryStore
from common.checkin_store import (
    CheckInManager,
    DEFAULT_CHECKIN_DURATION_SEC,
    DEFAULT_UNSIGNED_STATUS,
)
from common.daily_archive import DailyClassroomArchive
from common.platform_utils import IS_MAC, IS_WIN, SUBPROCESS_FLAGS, acquire_single_instance, open_path_in_os
from common.protocol import (
    APP_VERSION,
    GROUP_PALETTE,
    MulticastControlSender,
    channel_to_multicast_ip,
    detect_lan_ip,
    get_config_path,
    known_student_matches_channel,
    load_config,
    normalize_mac,
    parse_version_tuple,
    prepare_student_command,
    resolve_mac_via_arp,
    save_config,
    send_wol_magic_packet,
)
from common.win_integration import get_app_icon_path
from teacher.apple_theme import APPLE_MAIN_STYLE, APPLE_MENU_STYLE
from teacher.dialogs import (
    CheckInDialog,
    DistributeSelectDialog,
    FileTransferProgressDialog,
    FloatingHandRaisePopup,
    FloatingStudentMsgPopup,
    GroupingDialog,
    OpenTargetDialog,
    PollDialog,
    PowerControlDialog,
    RegionBorderOverlay,
    RegionSelectorOverlay,
    SendMessageDialog,
    TeacherChatDialog,
    UnifiedSettingsDialog,
    WakeOnLanDialog,
    format_bytes,
)
from teacher.http_server import TeacherHttpServer
from teacher.media_engine import (
    MediaEngine,
    RECORD_QUALITY_PRESETS,
    concat_mp4_segments,
    get_default_record_dir,
    normalize_capture_region,
    recording_active_file,
    recording_staging_path,
    repair_unfinalized_recordings,
    spawn_concat_mp4,
    wait_pending_finalizers,
)
from teacher.remote_viewer import RemoteControlDialog


class _UiSignals(QObject):
    student_updated = Signal(dict)
    file_uploaded = Signal(str, str)
    poll_vote_received = Signal(dict)
    transfer_progress_received = Signal(dict)
    student_chat_received = Signal(dict)
    group_draw_received = Signal(dict)
    group_state_changed = Signal(dict)
    class_chat_received = Signal(dict)
    class_chat_request_received = Signal(dict)
    checkin_updated = Signal()
    checkin_ext_trigger = Signal(dict)
    checkin_ext_result = Signal(dict)
    media_stats = Signal(dict)
    media_stopped = Signal(str)
    media_recovered = Signal(str)
    rec_stats = Signal(dict)
    rec_stopped = Signal(str)
    rec_recovered = Signal(str)
    rec_rotated = Signal(str, str, int)


STUDENT_CARD_MIME = "application/x-classcast-student-key"
STUDENT_CARD_OFFSET_MIME = "application/x-classcast-student-offset"
CLASS_CHAT_LIMIT_PER_MIN = 2
CLASS_CHAT_WINDOW_SEC = 60.0
CLASS_CHAT_APPROVE_BONUS = 3
CLASS_CHAT_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}


class _ClassChatDropPanel(QWidget):
    """Class-chat panel container supporting direct drag-and-drop of any file by the Teacher."""

    files_dropped = Signal(list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)

    def dragEnterEvent(self, event):
        if event.mimeData() and event.mimeData().hasUrls():
            for u in event.mimeData().urls():
                if u.isLocalFile() and os.path.isfile(u.toLocalFile()):
                    event.acceptProposedAction()
                    return
        event.ignore()

    def dropEvent(self, event):
        if event.mimeData() and event.mimeData().hasUrls():
            files = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile() and os.path.isfile(u.toLocalFile())]
            if files:
                event.acceptProposedAction()
                self.files_dropped.emit(files)
                return
        event.ignore()


CANVAS_ZOOM_MIN = 0.50
CANVAS_ZOOM_MAX = 2.00
CANVAS_ZOOM_STEP = 0.10


def _clamp_canvas_zoom(val) -> float:
    try:
        z = float(val)
    except Exception:
        z = 1.0
    if not math.isfinite(z):
        z = 1.0
    return round(max(CANVAS_ZOOM_MIN, min(CANVAS_ZOOM_MAX, z)), 2)


class _ZoomableScrollArea(QScrollArea):
    """QScrollArea that intercepts Ctrl+MouseWheel anywhere over the monitoring canvas to zoom smoothly."""

    zoom_requested = Signal(int, object)  # angleDelta, viewport QPoint

    def wheelEvent(self, event):
        if event.modifiers() & (Qt.ControlModifier | Qt.MetaModifier):
            delta = event.angleDelta().y()
            if delta == 0:
                delta = event.angleDelta().x()
            if delta != 0:
                vp_pt = self.viewport().mapFrom(self, event.position().toPoint())
                self.zoom_requested.emit(int(delta), vp_pt)
            event.accept()
            return
        super().wheelEvent(event)


class _StudentGridCanvas(QWidget):
    """Student canvas host widget:
    - Left-clicking empty background clears all selections; right-clicking offers layout & grid actions.
    - In free layout mode, accepts card drops anywhere on empty canvas to place students at arbitrary (x, y) positions.
    """

    blank_clicked = Signal()
    blank_right_clicked = Signal(object)
    card_dropped_on_canvas = Signal(str, int, int)  # src_key, target_x, target_y

    def __init__(self, parent=None):
        super().__init__(parent)
        self.free_layout_mode: bool = False
        self.zoom_scale: float = 1.0
        self.setAcceptDrops(True)

    def paintEvent(self, event):
        super().paintEvent(event)
        if not self.free_layout_mode:
            return
        # Subtle Apple-minimalist dot-matrix backdrop signaling free-position classroom canvas
        p = QPainter(self)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, 18))
        step = max(12, int(round(28 * self.zoom_scale)))
        rect = event.rect()
        x0 = (rect.left() // step) * step
        y0 = (rect.top() // step) * step
        dot_sz = max(2, int(round(2 * self.zoom_scale)))
        for x in range(max(step // 2, x0), rect.right() + 1, step):
            for y in range(max(step // 2, y0), rect.bottom() + 1, step):
                p.drawEllipse(x, y, dot_sz, dot_sz)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.blank_clicked.emit()
            event.accept()
            return
        super().mousePressEvent(event)

    def dragEnterEvent(self, event):
        if self.free_layout_mode and event.mimeData().hasFormat(STUDENT_CARD_MIME):
            event.acceptProposedAction()
            return
        event.ignore()

    def dragMoveEvent(self, event):
        if self.free_layout_mode and event.mimeData().hasFormat(STUDENT_CARD_MIME):
            event.acceptProposedAction()
            return
        event.ignore()

    def dropEvent(self, event):
        if self.free_layout_mode and event.mimeData().hasFormat(STUDENT_CARD_MIME):
            src_key = bytes(event.mimeData().data(STUDENT_CARD_MIME)).decode("utf-8", errors="ignore")
            ox, oy = 121, 95
            if event.mimeData().hasFormat(STUDENT_CARD_OFFSET_MIME):
                raw_off = bytes(event.mimeData().data(STUDENT_CARD_OFFSET_MIME)).decode("utf-8", errors="ignore")
                try:
                    parts = raw_off.split(",")
                    ox, oy = int(parts[0]), int(parts[1])
                except Exception:
                    pass
            pos = event.position().toPoint()
            if src_key:
                self.card_dropped_on_canvas.emit(src_key, pos.x() - ox, pos.y() - oy)
                event.acceptProposedAction()
                return
        event.ignore()

    def contextMenuEvent(self, event):
        self.blank_right_clicked.emit(event.globalPos())
        event.accept()


class StudentCard(QFrame):
    clicked = Signal(str, object)  # key, Qt.KeyboardModifiers
    double_clicked = Signal(str)
    right_clicked = Signal(str, object)
    reordered = Signal(str, str)  # src_key, dst_key

    def __init__(self, ip: str, name: str, online: bool = True, mac: str = "", zoom: float = 1.0):
        super().__init__()
        self.ip = ip
        self.raw_name = name
        self.student_name = name
        self.teacher_note = ""
        self.student_note = ""
        self.online = online
        self.is_admin: bool | None = None
        self.mac = mac
        self.selected = False
        self.hand_raised = False
        self.hand_msg = ""
        self.unread_chat_count = 0
        self.group_name = ""
        self.group_color = ""
        self._drag_start_pos: QPoint | None = None
        self._drop_hover = False
        self._zoom: float = _clamp_canvas_zoom(zoom)
        self._raw_thumb_img: QImage | None = None
        self.setFixedSize(242, 190)
        self.setCursor(Qt.PointingHandCursor)
        self.setAcceptDrops(True)

        # Soft macOS ambient card shadow
        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(18)
        shadow.setOffset(0, 3)
        shadow.setColor(QColor(0, 0, 0, 18))
        self.setGraphicsEffect(shadow)

        self._main_lay = QVBoxLayout(self)
        self._main_lay.setContentsMargins(10, 10, 10, 9)
        self._main_lay.setSpacing(6)

        self.thumb = QLabel("等待画面...")
        self.thumb.setFixedSize(222, 125)
        self.thumb.setAlignment(Qt.AlignCenter)
        self.thumb.setStyleSheet(
            "background: #1C1C1E; color: #8E8E93; border-radius: 8px; font-size: 12px;"
        )
        self._main_lay.addWidget(self.thumb)

        self._title_row = QHBoxLayout()
        self._title_row.setContentsMargins(2, 0, 2, 0)
        self._title_row.setSpacing(6)

        self.status_dot = QFrame()
        self.status_dot.setFixedSize(8, 8)
        self.status_dot.setStyleSheet("background: #34C759; border-radius: 4px; border: none;")
        self._title_row.addWidget(self.status_dot)

        self.title_lbl = QLabel(f"{name}")
        self.title_lbl.setStyleSheet("font-weight: 600; color: #1D1D1F; font-size: 13px; background: transparent;")
        self._title_row.addWidget(self.title_lbl, 1)

        self.group_lbl = QLabel("")
        self.group_lbl.setVisible(False)
        self._title_row.addWidget(self.group_lbl)

        self.badge_lbl = QLabel("")
        self.badge_lbl.setVisible(False)
        self._title_row.addWidget(self.badge_lbl)
        self._main_lay.addLayout(self._title_row)

        self.sub_lbl = QLabel(f"{ip} · 在线")
        self.sub_lbl.setStyleSheet("color: #86868B; font-size: 11px; padding-left: 2px; background: transparent;")
        self._main_lay.addWidget(self.sub_lbl)

        if not online:
            self.set_offline()
        else:
            self._refresh_style()
        if self._zoom != 1.0:
            self.set_zoom(self._zoom)

    def _font_px(self, base: int, lo: int = 8) -> int:
        return max(lo, int(round(base * self._zoom)))

    def _redraw_thumb(self):
        if self._raw_thumb_img is not None and not self._raw_thumb_img.isNull() and self.online:
            pm = QPixmap.fromImage(self._raw_thumb_img).scaled(
                self.thumb.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation
            )
            self.thumb.setPixmap(pm)

    def set_zoom(self, scale: float):
        s = _clamp_canvas_zoom(scale)
        self._zoom = s
        pad_x = max(5, int(round(10 * s)))
        pad_top = max(5, int(round(10 * s)))
        pad_bot = max(4, int(round(9 * s)))
        sp = max(2, int(round(6 * s)))
        card_w = max(120, int(round(242 * s)))
        thumb_w = max(108, card_w - 2 * pad_x)
        thumb_h = max(60, int(round(125 * s)))
        title_px = self._font_px(13, lo=9)
        sub_px = self._font_px(11, lo=8)
        badge_px = self._font_px(10, lo=8)
        min_card_h = pad_top + pad_bot + thumb_h + (title_px + 6) + (sub_px + 4) + 2 * sp
        card_h = max(int(round(190 * s)), min_card_h)

        self.setFixedSize(card_w, card_h)
        self._main_lay.setContentsMargins(pad_x, pad_top, pad_x, pad_bot)
        self._main_lay.setSpacing(sp)
        self._title_row.setSpacing(max(3, int(round(6 * s))))
        self.thumb.setFixedSize(thumb_w, thumb_h)
        dot_sz = max(5, int(round(8 * s)))
        self.status_dot.setFixedSize(dot_sz, dot_sz)

        # Update font sizes proportionally without losing state colors
        import re as _re
        def _rescale_px(w, px: int):
            ss = w.styleSheet() or ""
            if "font-size:" in ss:
                w.setStyleSheet(_re.sub(r"font-size:\s*\d+px", f"font-size: {px}px", ss))
        _rescale_px(self.title_lbl, title_px)
        _rescale_px(self.sub_lbl, sub_px)
        _rescale_px(self.badge_lbl, badge_px)
        _rescale_px(self.group_lbl, badge_px)
        _rescale_px(self.thumb, self._font_px(12, lo=9))
        dot_ss = self.status_dot.styleSheet() or ""
        if "border-radius:" in dot_ss:
            self.status_dot.setStyleSheet(_re.sub(r"border-radius:\s*\d+px", f"border-radius: {dot_sz // 2}px", dot_ss))
        self._redraw_thumb()

    def set_selected(self, sel: bool):
        self.selected = sel
        self._refresh_style()

    def set_group_badge(self, group_name: str, color_hex: str = "#007AFF"):
        self.group_name = str(group_name or "").strip()
        self.group_color = str(color_hex or "#007AFF")
        if self.group_name:
            self.group_lbl.setText(self.group_name)
            self.group_lbl.setStyleSheet(
                f"background: {self.group_color}; color: #FFFFFF; border-radius: 6px; "
                f"padding: 1px 6px; font-size: {self._font_px(10, lo=8)}px; font-weight: 700;"
            )
            self.group_lbl.setVisible(True)
        else:
            self.group_lbl.setVisible(False)

    def set_unread_chat_count(self, count: int):
        self.unread_chat_count = max(0, int(count))
        if self.unread_chat_count > 0 and self.online and not self.hand_raised:
            self.badge_lbl.setText(f"消息 {self.unread_chat_count}")
            self.badge_lbl.setStyleSheet(
                f"background: #FFE5E5; color: #D70015; border-radius: 6px; padding: 1px 6px; font-size: {self._font_px(10, lo=8)}px; font-weight: 700;"
            )
            self.badge_lbl.setVisible(True)
        elif self.unread_chat_count == 0 and self.online and not self.hand_raised:
            # Restore standard badge visibility cleanly
            if self.badge_lbl.text().startswith("消息"):
                self.badge_lbl.setVisible(False)
        self._refresh_style()

    def _refresh_style(self):
        if self._drop_hover:
            self.setStyleSheet(
                "StudentCard { background: #E5F1FF; border: 2px dashed #007AFF; border-radius: 12px; }"
            )
            return
        if not self.online:
            if self.selected:
                self.setStyleSheet(
                    "StudentCard { background: #EAF3FF; border: 2px solid #007AFF; border-radius: 12px; }"
                )
            else:
                self.setStyleSheet(
                    "StudentCard { background: #F2F2F7; border: 1px dashed #D1D1D6; border-radius: 12px; }"
                    "StudentCard:hover { background: #FFFFFF; border: 1px solid #AEAEB2; }"
                )
            return
        if self.hand_raised and self.selected:
            self.setStyleSheet(
                "StudentCard { background: #FFF8EB; border: 2px solid #FF9500; border-radius: 12px; }"
            )
        elif self.hand_raised:
            self.setStyleSheet(
                "StudentCard { background: #FFFBF2; border: 2px solid #FF9500; border-radius: 12px; }"
                "StudentCard:hover { border: 2px solid #E08200; }"
            )
        elif self.selected:
            self.setStyleSheet(
                "StudentCard { background: #F0F7FF; border: 2px solid #007AFF; border-radius: 12px; }"
            )
        else:
            self.setStyleSheet(
                "StudentCard { background: #FFFFFF; border: 1px solid #E5E5EA; border-radius: 12px; }"
                "StudentCard:hover { border: 1px solid #007AFF; }"
            )

    def set_offline(
        self,
        display_name: str | None = None,
        teacher_note: str | None = None,
        student_note: str | None = None,
    ):
        if teacher_note is not None:
            self.teacher_note = str(teacher_note).strip()
        if student_note is not None:
            self.student_note = str(student_note).strip()
        if display_name:
            self.student_name = display_name
        self.online = False
        self.hand_raised = False
        self.hand_msg = ""
        self._raw_thumb_img = None
        self.thumb.setPixmap(QPixmap())
        self.thumb.setText("已关机 / 离线\n双击或右键远程开机")
        self.thumb.setStyleSheet(
            f"background: #E5E5EA; color: #8E8E93; border-radius: 8px; font-size: {self._font_px(12, lo=9)}px;"
        )
        dot_r = max(2, self.status_dot.width() // 2)
        self.status_dot.setStyleSheet(f"background: #AEAEB2; border-radius: {dot_r}px; border: none;")
        card_title = self.teacher_note or self.student_note or self.student_name or self.raw_name
        self.title_lbl.setText(card_title)
        self.title_lbl.setStyleSheet(f"font-weight: 600; color: #6E6E73; font-size: {self._font_px(13, lo=9)}px; background: transparent;")
        self.badge_lbl.setText("离线")
        self.badge_lbl.setStyleSheet(
            f"background: #E5E5EA; color: #6E6E73; border-radius: 6px; padding: 1px 6px; font-size: {self._font_px(10, lo=8)}px; font-weight: 600;"
        )
        self.badge_lbl.setVisible(True)
        ip_disp = self.ip if not self.ip.startswith("MAC:") else "未分配IP"
        mac_disp = self.mac or "未记录MAC"
        if self.teacher_note and self.student_note and self.teacher_note != self.student_note:
            self.sub_lbl.setText(f"学生备注: {self.student_note} · {ip_disp}")
        elif self.student_note and not self.teacher_note:
            self.sub_lbl.setText(f"自备注 · {ip_disp} · {mac_disp}")
        else:
            self.sub_lbl.setText(f"{ip_disp} · {mac_disp}")
        self.sub_lbl.setStyleSheet(f"color: #8E8E93; font-size: {self._font_px(11, lo=8)}px; padding-left: 2px; background: transparent;")
        notes_tip = (
            f"老师备注：{self.teacher_note or '无'} | 学生自设备注：{self.student_note or '无'} | 原设备名：{self.raw_name}"
        )
        self.setToolTip(
            f"[离线/已关机] {card_title}\n"
            f"{notes_tip}\n"
            f"上次 IP: {ip_disp} | MAC: {mac_disp}\n"
            f"双击或右键可发送 Wake-on-LAN 网络唤醒远程开机。"
        )
        self._refresh_style()

    def update_info(
        self,
        info: dict,
        display_name: str | None = None,
        teacher_note: str | None = None,
        student_note: str | None = None,
    ):
        was_offline = not self.online
        self.online = True
        self.raw_name = info.get("name", self.raw_name)
        if teacher_note is not None:
            self.teacher_note = str(teacher_note).strip()
        if student_note is not None:
            self.student_note = str(student_note).strip()
        elif "student_note" in info:
            self.student_note = str(info.get("student_note") or "").strip()
        self.student_name = display_name if display_name else (self.teacher_note or self.student_note or self.raw_name)
        if info.get("mac"):
            self.mac = normalize_mac(str(info.get("mac"))) or self.mac
        state = info.get("state", "在线")
        ver = info.get("ver", "")
        adm = bool(info.get("admin", False))
        self.is_admin = adm
        prev_hand = self.hand_raised
        self.hand_raised = bool(info.get("hand_raised", False))
        self.hand_msg = str(info.get("hand_msg", "") or "").strip()

        card_title = self.teacher_note or self.student_note or self.raw_name
        t_px = self._font_px(13, lo=9)
        s_px = self._font_px(11, lo=8)
        b_px = self._font_px(10, lo=8)
        dot_r = max(2, self.status_dot.width() // 2)
        self.title_lbl.setText(card_title)
        self.title_lbl.setStyleSheet(f"font-weight: 600; color: #1D1D1F; font-size: {t_px}px; background: transparent;")

        if self.hand_raised:
            self.status_dot.setStyleSheet(f"background: #FF9500; border-radius: {dot_r}px; border: none;")
            self.badge_lbl.setText("举手")
            self.badge_lbl.setStyleSheet(
                f"background: #FFF0D6; color: #C96A00; border-radius: 6px; padding: 1px 6px; font-size: {b_px}px; font-weight: 700;"
            )
            self.badge_lbl.setVisible(True)
        else:
            self.status_dot.setStyleSheet(f"background: #34C759; border-radius: {dot_r}px; border: none;")
            if self.unread_chat_count > 0:
                self.badge_lbl.setText(f"消息 {self.unread_chat_count}")
                self.badge_lbl.setStyleSheet(
                    f"background: #FFE5E5; color: #D70015; border-radius: 6px; padding: 1px 6px; font-size: {b_px}px; font-weight: 700;"
                )
                self.badge_lbl.setVisible(True)
            elif adm:
                self.badge_lbl.setText("高权")
                self.badge_lbl.setStyleSheet(
                    f"background: #EAF3FF; color: #007AFF; border-radius: 6px; padding: 1px 6px; font-size: {b_px}px; font-weight: 600;"
                )
                self.badge_lbl.setVisible(True)
            else:
                self.badge_lbl.setVisible(False)

        ver_tag = f" · {ver}" if ver else ""
        priv_tip = "管理员高权限" if adm else "标准权限"
        notes_tip = f"老师备注：{self.teacher_note or '无'} | 学生自设备注：{self.student_note or '无'} | 原设备名：{self.raw_name}"
        both_diff = bool(self.teacher_note and self.student_note and self.teacher_note != self.student_note)

        if self.hand_raised:
            msg_short = (self.hand_msg[:18] + "…") if len(self.hand_msg) > 18 else (self.hand_msg or "请求老师帮助")
            self.sub_lbl.setText(f"举手: {msg_short}")
            self.sub_lbl.setStyleSheet(f"color: #C96A00; font-weight: 600; font-size: {s_px}px; padding-left: 2px; background: transparent;")
            self.setToolTip(
                f"[举手] {self.student_name} ({self.ip}) 正在举手提问！\n"
                f"{notes_tip}\n"
                f"留言：{self.hand_msg or '无'}\n双击可立即远程协助，右键可应答放下举手。"
            )
        elif ver and ver != APP_VERSION:
            if both_diff:
                self.sub_lbl.setText(f"学生备注: {self.student_note} · {ver}")
            else:
                self.sub_lbl.setText(f"{self.ip} · {state}{ver_tag}")
            self.sub_lbl.setStyleSheet(f"color: #C96A00; font-size: {s_px}px; padding-left: 2px; background: transparent;")
            self.setToolTip(f"{self.student_name} ({self.ip})\n{notes_tip}\n当前版本 {ver} ({priv_tip})，可点击「更新学生端」升级至 {APP_VERSION}")
        else:
            if both_diff:
                self.sub_lbl.setText(f"学生备注: {self.student_note} · {self.ip}")
            elif self.student_note and not self.teacher_note:
                self.sub_lbl.setText(f"自备注 · {self.ip} · {state}{ver_tag}")
            else:
                self.sub_lbl.setText(f"{self.ip} · {state}{ver_tag}")
            self.sub_lbl.setStyleSheet(f"color: #86868B; font-size: {s_px}px; padding-left: 2px; background: transparent;")
            self.setToolTip(f"{self.student_name} ({self.ip})\n{notes_tip}\n{ver or ''} · {priv_tip} — 双击远程控制 / 右键重命名或更多操作")

        if prev_hand != self.hand_raised or was_offline:
            self._refresh_style()
        if was_offline and not info.get("thumb_bytes"):
            self.thumb.setText("已上线，等待画面...")
            self.thumb.setStyleSheet(
                f"background: #1C1C1E; color: #8E8E93; border-radius: 8px; font-size: {self._font_px(12, lo=9)}px;"
            )

        tb = info.get("thumb_bytes")
        if tb:
            img = QImage.fromData(tb, "JPG")
            if not img.isNull():
                self._raw_thumb_img = img
                self.thumb.setStyleSheet("background: #1C1C1E; border-radius: 8px;")
                self._redraw_thumb()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._drag_start_pos = event.position().toPoint()
            self.clicked.emit(self.ip, event.modifiers())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if (event.buttons() & Qt.LeftButton) and self._drag_start_pos is not None:
            dist = (event.position().toPoint() - self._drag_start_pos).manhattanLength()
            if dist >= max(8, QApplication.startDragDistance()):
                grab_pt = QPoint(self._drag_start_pos)
                self._drag_start_pos = None
                drag = QDrag(self)
                mime = QMimeData()
                mime.setData(STUDENT_CARD_MIME, self.ip.encode("utf-8"))
                mime.setData(STUDENT_CARD_OFFSET_MIME, f"{grab_pt.x()},{grab_pt.y()}".encode("utf-8"))
                drag.setMimeData(mime)
                scale = 0.90
                pm = self.grab().scaled(
                    int(self.width() * scale),
                    int(self.height() * scale),
                    Qt.KeepAspectRatio,
                    Qt.SmoothTransformation,
                )
                drag.setPixmap(pm)
                drag.setHotSpot(QPoint(int(grab_pt.x() * scale), int(grab_pt.y() * scale)))
                drag.exec(Qt.MoveAction)
                return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._drag_start_pos = None
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._drag_start_pos = None
            self.double_clicked.emit(self.ip)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def dragEnterEvent(self, event):
        if event.mimeData().hasFormat(STUDENT_CARD_MIME):
            src_key = bytes(event.mimeData().data(STUDENT_CARD_MIME)).decode("utf-8", errors="ignore")
            if src_key and src_key != self.ip:
                self._drop_hover = True
                self._refresh_style()
                event.acceptProposedAction()
                return
        event.ignore()

    def dragMoveEvent(self, event):
        if event.mimeData().hasFormat(STUDENT_CARD_MIME):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragLeaveEvent(self, event):
        if self._drop_hover:
            self._drop_hover = False
            self._refresh_style()
        super().dragLeaveEvent(event)

    def dropEvent(self, event):
        if self._drop_hover:
            self._drop_hover = False
            self._refresh_style()
        if event.mimeData().hasFormat(STUDENT_CARD_MIME):
            src_key = bytes(event.mimeData().data(STUDENT_CARD_MIME)).decode("utf-8", errors="ignore")
            if src_key and src_key != self.ip:
                self.reordered.emit(src_key, self.ip)
                event.acceptProposedAction()
                return
        event.ignore()

    def contextMenuEvent(self, event):
        self.right_clicked.emit(self.ip, event.globalPos())
        event.accept()


def _make_toolbar_icon(kind: str, color: str = "#424245", size: int = 16, badge_dot: str = "") -> QIcon:
    """Render crisp 2x HiDPI Apple-minimalist vector toolbar icons (strictly emoji-free)."""
    dpr = 2
    px = QPixmap(size * dpr, size * dpr)
    px.setDevicePixelRatio(float(dpr))
    px.fill(Qt.transparent)

    p = QPainter(px)
    p.setRenderHint(QPainter.Antialiasing, True)
    c = QColor(color)
    pen = QPen(c, 1.65, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    s = float(size)

    if kind == "chevron_down":
        p.drawLine(QPointF(s * 0.24, s * 0.37), QPointF(s * 0.50, s * 0.65))
        p.drawLine(QPointF(s * 0.50, s * 0.65), QPointF(s * 0.76, s * 0.37))
    elif kind == "subbar_collapse":
        # Top horizontal bar + upward chevron (collapse secondary toolbar)
        p.drawLine(QPointF(s * 0.19, s * 0.23), QPointF(s * 0.81, s * 0.23))
        p.drawLine(QPointF(s * 0.26, s * 0.72), QPointF(s * 0.50, s * 0.45))
        p.drawLine(QPointF(s * 0.50, s * 0.45), QPointF(s * 0.74, s * 0.72))
    elif kind == "subbar_expand":
        # Top horizontal bar + downward chevron (expand secondary toolbar)
        p.drawLine(QPointF(s * 0.19, s * 0.23), QPointF(s * 0.81, s * 0.23))
        p.drawLine(QPointF(s * 0.26, s * 0.47), QPointF(s * 0.50, s * 0.74))
        p.drawLine(QPointF(s * 0.50, s * 0.74), QPointF(s * 0.74, s * 0.47))
    elif kind in ("sidebar_collapse", "sidebar_expand"):
        # Apple SF Symbol sidebar.right: rounded window + vertical divider + shaded pane when visible
        pen.setWidthF(1.45)
        p.setPen(pen)
        outer = QRectF(s * 0.11, s * 0.17, s * 0.78, s * 0.66)
        div_x = s * 0.63
        if kind == "sidebar_collapse":
            fill_c = QColor(c)
            fill_c.setAlpha(58)
            p.save()
            p.setClipRect(QRectF(div_x, outer.top(), outer.right() - div_x, outer.height()))
            p.setBrush(QBrush(fill_c))
            p.setPen(Qt.NoPen)
            p.drawRoundedRect(outer, 2.4, 2.4)
            p.restore()
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(outer, 2.4, 2.4)
        p.drawLine(QPointF(div_x, outer.top() + 0.5), QPointF(div_x, outer.bottom() - 0.5))
    elif kind == "edge_right":
        pen.setWidthF(1.5)
        p.setPen(pen)
        p.drawLine(QPointF(s * 0.35, s * 0.22), QPointF(s * 0.67, s * 0.50))
        p.drawLine(QPointF(s * 0.67, s * 0.50), QPointF(s * 0.35, s * 0.78))
    elif kind == "edge_left":
        pen.setWidthF(1.5)
        p.setPen(pen)
        p.drawLine(QPointF(s * 0.65, s * 0.22), QPointF(s * 0.33, s * 0.50))
        p.drawLine(QPointF(s * 0.33, s * 0.50), QPointF(s * 0.65, s * 0.78))

    if badge_dot:
        p.setPen(QPen(QColor("#FFFFFF"), 1.2))
        p.setBrush(QBrush(QColor(badge_dot)))
        p.drawEllipse(QPointF(s - 3.1, 3.1), 2.5, 2.5)

    p.end()
    return QIcon(px)


def _add_menu_section_label(menu: QMenu, title: str) -> None:
    """Add a clean Apple-style muted section heading inside a QMenu."""
    wa = QWidgetAction(menu)
    lbl = QLabel(title)
    lbl.setStyleSheet(
        "color: #86868B; font-size: 11px; font-weight: 600; "
        "padding: 4px 14px 2px 14px; background: transparent;"
    )
    wa.setDefaultWidget(lbl)
    menu.addAction(wa)


class _ChannelPillButton(QPushButton):
    """Clickable Apple channel badge with crisp right-aligned dropdown chevron."""

    def __init__(self, text: str, parent=None):
        super().__init__(text, parent)
        self.setObjectName("ChannelPill")
        self.setCursor(Qt.PointingHandCursor)

    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        pen = QPen(QColor("#007AFF"), 1.45, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        p.setPen(pen)
        cx = float(self.width()) - 12.0
        cy = float(self.height()) / 2.0
        p.drawLine(QPointF(cx - 3.2, cy - 1.5), QPointF(cx, cy + 1.8))
        p.drawLine(QPointF(cx, cy + 1.8), QPointF(cx + 3.2, cy - 1.5))
        p.end()


class _HorizontalToolbarStrip(QScrollArea):
    """Frameless horizontal scroll strip with ZERO minimum width so the Teacher window can shrink
    all the way down to a compact floating monitor without stacking toolbars vertically.
    At normal desktop width it looks 100% identical to a standard bar; when narrower, mouse-wheel
    scrolling glides horizontally across overflowing controls.
    """

    def __init__(self, height: int = 48, parent=None):
        super().__init__(parent)
        self._strip_h = int(height)
        self.setObjectName("ToolbarStrip")
        self.setFrameShape(QFrame.NoFrame)
        self.setWidgetResizable(True)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.setMinimumWidth(0)
        self.setFixedHeight(self._strip_h)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def minimumSizeHint(self) -> QSize:
        return QSize(0, self._strip_h)

    def wheelEvent(self, event):
        sb = self.horizontalScrollBar()
        if sb is not None and sb.maximum() > 0:
            dy = event.angleDelta().y()
            dx = event.angleDelta().x()
            delta = dx if dx != 0 else dy
            if delta != 0:
                sb.setValue(sb.value() - int(round(delta * 0.6)))
                event.accept()
                return
        super().wheelEvent(event)


class _CollapsibleSidebar(QFrame):
    """Apple right inspector sidebar with preferred 332px width on desktop, but zero minimum width
    so dragging the main window down to 300x220 is NEVER blocked even while the sidebar is visible.
    """

    def __init__(self, pref_width: int = 332, parent=None):
        super().__init__(parent)
        self._pref_w = int(pref_width)
        self.setMinimumWidth(0)
        self.setMaximumWidth(self._pref_w)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Expanding)

    def set_preferred_width(self, w: int) -> None:
        w = max(0, min(332, int(w)))
        if w != self._pref_w or self.maximumWidth() != w:
            self._pref_w = w
            self.setMaximumWidth(w)
            self.updateGeometry()

    def minimumSizeHint(self) -> QSize:
        return QSize(0, 0)

    def sizeHint(self) -> QSize:
        return QSize(self._pref_w, 0)


class TeacherMainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.cfg = load_config()
        # Validate configured teacher_ip against actual active local NIC IPv4 addresses
        local_ips: set[str] = set()
        try:
            _, _, host_ips = socket.gethostbyname_ex(socket.gethostname())
            local_ips.update(host_ips)
        except Exception:
            pass
        detected = detect_lan_ip()
        if detected and detected != "127.0.0.1":
            local_ips.add(detected)
        cur_tip = (self.cfg.get("teacher_ip") or "").strip()
        if not cur_tip or (local_ips and cur_tip not in local_ips):
            self.cfg["teacher_ip"] = detected
            save_config(self.cfg)

        self.channel = max(1, min(32, int(self.cfg.get("channel", 1))))
        self.cfg["channel"] = self.channel
        self.cfg["multicast_ip"] = channel_to_multicast_ip(self.channel)
        if not isinstance(self.cfg.get("student_aliases"), dict):
            self.cfg["student_aliases"] = {}
        if not isinstance(self.cfg.get("student_self_notes"), dict):
            self.cfg["student_self_notes"] = {}
        if not isinstance(self.cfg.get("known_students"), dict):
            self.cfg["known_students"] = {}
        if not isinstance(self.cfg.get("student_order"), list):
            self.cfg["student_order"] = []
        if str(self.cfg.get("student_layout_mode") or "grid") not in ("grid", "free"):
            self.cfg["student_layout_mode"] = "grid"
        if not isinstance(self.cfg.get("student_free_positions"), dict):
            self.cfg["student_free_positions"] = {}
        self._canvas_zoom: float = _clamp_canvas_zoom(self.cfg.get("canvas_zoom", 1.0))
        self.cfg["canvas_zoom"] = self._canvas_zoom
        self._sidebar_visible: bool = bool(self.cfg.get("sidebar_visible", True))
        self._subbar_visible: bool = bool(self.cfg.get("subbar_visible", True))
        self._zoom_save_timer = QTimer(self)
        self._zoom_save_timer.setSingleShot(True)
        self._zoom_save_timer.setInterval(350)
        self._zoom_save_timer.timeout.connect(lambda: save_config(self.cfg))
        if not isinstance(self.cfg.get("active_grouping"), dict):
            self.cfg["active_grouping"] = {"active": False}
        # Remove Teacher PC's own IP from known_students if it was ever recorded accidentally
        my_tip = self.cfg.get("teacher_ip", "")
        if my_tip:
            stale_self = [m for m, r in self.cfg["known_students"].items() if r.get("ip") == my_tip]
            if stale_self:
                for m in stale_self:
                    self.cfg["known_students"].pop(m, None)
                save_config(self.cfg)
        self._mac_resolved_ips: set[str] = set()

        self.setWindowTitle(f"ClassCast Pro 教师端 {APP_VERSION} [频道 {self.channel}] - 60FPS 高清教室系统")
        self.setMinimumSize(260, 200)
        self.resize(1380, 840)
        self._apply_theme()

        self.sig = _UiSignals()
        self.sig.student_updated.connect(self._on_student_updated)
        self.sig.file_uploaded.connect(self._on_file_uploaded)
        self.sig.poll_vote_received.connect(self._on_poll_vote)
        self.sig.transfer_progress_received.connect(self._on_transfer_progress)
        self.sig.student_chat_received.connect(self._on_student_chat_received)
        self.sig.group_draw_received.connect(self._on_group_draw_received)
        self.sig.group_state_changed.connect(self._on_group_state_changed)
        self.sig.class_chat_received.connect(self._on_class_chat_received)
        self.sig.class_chat_request_received.connect(self._on_class_chat_request_received)
        self.sig.checkin_updated.connect(self._on_checkin_ui_updated)
        self.sig.checkin_ext_trigger.connect(self._on_ext_trigger_checkin_ui)
        self.sig.checkin_ext_result.connect(self._on_ext_checkin_result_ui)
        self.sig.media_stats.connect(self._on_media_stats)
        self.sig.media_stopped.connect(self._on_media_stopped)
        self.sig.media_recovered.connect(self._on_media_recovered)
        self.sig.rec_stats.connect(self._on_rec_stats)
        self.sig.rec_stopped.connect(self._on_rec_stopped)
        self.sig.rec_recovered.connect(self._on_rec_recovered)
        self.sig.rec_rotated.connect(self._on_rec_rotated)

        self._last_cast_stat: dict = {}
        self._last_rec_stat: dict = {}
        self._auto_started_rec: bool = False
        self._rec_start_mono: float | None = None
        self._rec_paused: bool = False
        self._rec_paused_accum: float = 0.0
        self._rec_paused_parts: list[Path] = []
        self._rec_paused_bytes: int = 0
        self._active_rec_cfg: dict | None = None
        self._rec_seg_index: int = 1
        self._active_rec_mon_idx: int = 0
        self._pending_updates: dict[str, dict] = {}

        self.cards: dict[str, StudentCard] = {}
        self.selected_ips: set[str] = set()
        self._raised_hands: set[str] = set()
        self._open_remote_dialogs: dict[str, RemoteControlDialog] = {}
        self._poll_dlg: PollDialog | None = None
        self._checkin_dlg: CheckInDialog | None = None
        self._group_dlg: GroupingDialog | None = None
        self._group_lock = threading.Lock()
        self._group_synced_ips: set[str] = set()
        self._pending_team_invites: list[dict] = []
        self._transfer_dlgs: dict[str, FileTransferProgressDialog] = {}
        self.chat_store = ChatHistoryStore("teacher_chat_history.json")
        self.group_chat_store = ChatHistoryStore("teacher_group_chat_history.json")
        self.class_chat_store = ChatHistoryStore("teacher_class_chat_history.json")
        self._class_chat_send_times: dict[str, list[float]] = {}  # oid -> send timestamps within rolling 60s
        self._class_chat_bonus: dict[str, int] = {}  # oid -> teacher-approved bonus sends
        self._class_chat_requests: dict[str, dict] = {}  # oid -> pending quota application
        self._cc_seen_ids: set[str] = set()
        self._cc_unread_count: int = 0
        self._sidebar_mode: str = "activity"  # "activity" or "class_chat"
        self._chat_dlgs: dict[str, TeacherChatDialog] = {}  # peer_key -> dialog
        self._floating_msgs: dict[str, FloatingStudentMsgPopup] = {}  # peer_key -> popup
        self._floating_hands: dict[str, FloatingHandRaisePopup] = {}  # ip -> popup
        self._unread_chats: dict[str, int] = {}  # peer_key -> count
        self._active_cast_targets: list[str] | None = None
        self._active_lock_targets: list[str] | None = None
        self._demo_student_ip: str | None = None
        self._resync_ts: dict[str, float] = {}
        self._power_sched_sync_ts: dict[str, float] = {}
        self._cast_region_border = RegionBorderOverlay("#007AFF")
        self._rec_region_border = RegionBorderOverlay("#FF3B30")
        self._quitting = False

        hw_dir_str = self.cfg.get("homework_dir", "").strip()
        self.homework_dir = Path(hw_dir_str) if hw_dir_str else (Path.home() / "Desktop" / "学生提交作业")
        self.homework_dir.mkdir(parents=True, exist_ok=True)
        self.daily_archive = DailyClassroomArchive()
        self.checkin_mgr = CheckInManager(
            name_map=self.cfg.get("checkin_name_map") if isinstance(self.cfg.get("checkin_name_map"), dict) else {},
            on_persist_name_map=self._persist_checkin_name_map,
        )
        self.checkin_mgr.update_options(
            unsigned_status=str(self.cfg.get("checkin_unsigned_status", DEFAULT_UNSIGNED_STATUS)),
            auto_sync=bool(self.cfg.get("checkin_auto_sync", True)),
            auto_submit=bool(self.cfg.get("checkin_auto_submit", True)),
        )
        self._checkin_timer = QTimer(self)
        self._checkin_timer.setInterval(500)
        self._checkin_timer.timeout.connect(self._on_checkin_timer_tick)

        self.http_srv = TeacherHttpServer(
            port=int(self.cfg["http_port"]),
            on_student_update=lambda info: self.sig.student_updated.emit(info),
            on_file_uploaded=lambda stu, path: self.sig.file_uploaded.emit(stu, str(path)),
            on_poll_vote=lambda v: self.sig.poll_vote_received.emit(v),
            on_transfer_progress=lambda p: self.sig.transfer_progress_received.emit(p),
            on_student_chat=lambda m: self.sig.student_chat_received.emit(m),
            on_group_draw=self._handle_http_group_draw,
            on_group_state=self._handle_http_group_state,
            on_group_team_action=self._handle_http_group_team_action,
            on_group_chat=self._handle_http_group_chat,
            on_class_chat_apply=self._handle_http_class_chat_apply,
            get_group_session_id=self._get_active_group_session_id,
            on_student_checkin=self._handle_http_student_checkin,
            on_checkin_state=self._handle_http_checkin_state,
            on_ext_checkin_bridge=self._handle_http_ext_checkin_bridge,
            on_ext_checkin_result=self._handle_http_ext_checkin_result,
            on_ext_trigger_checkin=self._handle_http_ext_trigger_checkin,
            upload_dir=self.homework_dir,
            channel=self.channel,
            teacher_ip=self.cfg["teacher_ip"],
            mcp_enabled=bool(self.cfg.get("mcp_enabled", True)),
        )
        self.http_srv.start()

        self.ctrl_sender = MulticastControlSender(
            self.cfg["multicast_ip"],
            int(self.cfg["ctrl_port"]),
            self.cfg["teacher_ip"],
            int(self.cfg["ttl"]),
            on_send=self.http_srv.enqueue_command,
            channel=self.channel,
        )

        self.media = MediaEngine(
            on_stats=lambda st: self.sig.media_stats.emit(st),
            on_stopped=lambda msg: self.sig.media_stopped.emit(msg),
            on_ts_chunk=self.http_srv.push_ts_chunk,
            on_pcm_chunk=self.http_srv.push_pcm_chunk,
            on_wifi_ts_chunk=self.http_srv.push_wifi_ts_chunk,
            on_recovered=lambda msg: self.sig.media_recovered.emit(msg),
        )
        self.recorder = MediaEngine(
            on_stats=lambda st: self.sig.rec_stats.emit(st),
            on_stopped=lambda msg: self.sig.rec_stopped.emit(msg),
            on_ts_chunk=None,
            on_record_rotated=lambda old_p, new_p, sz: self.sig.rec_rotated.emit(str(old_p), str(new_p), int(sz)),
            on_recovered=lambda msg: self.sig.rec_recovered.emit(msg),
        )

        self._build_ui()
        self._build_tray()
        self._load_offline_cards_from_known()
        self._refresh_group_ui()

        # Periodically prune offline students (>15s no heartbeat) & announce teacher presence
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(3000)

        # 1-second timer to keep recording elapsed duration pill & button live and accurate
        self._rec_ui_timer = QTimer(self)
        self._rec_ui_timer.timeout.connect(self._refresh_recording_ui)
        self._rec_ui_timer.start(1000)

        self._log(f"教师端已启动 | 频道 {self.channel} ({self.cfg['multicast_ip']}) | 本机网卡: {self.cfg['teacher_ip']}")
        QTimer.singleShot(2500, self._repair_unfinalized_recordings_async)

    def _repair_unfinalized_recordings_async(self):
        """Background startup check: auto-repair any crash-interrupted/unfinalized MP4s so Explorer always shows duration."""
        rdir = get_default_record_dir(self.cfg)
        if not rdir.exists():
            return

        def _worker():
            skip: set[str] = set()
            try:
                if self.recorder.is_recording and self.recorder.current_record_path:
                    skip.add(str(self.recorder.current_record_path))
                    skip.add(str(recording_staging_path(self.recorder.current_record_path)))
                if self.media.is_recording and self.media.current_record_path:
                    skip.add(str(self.media.current_record_path))
                    skip.add(str(recording_staging_path(self.media.current_record_path)))
            except Exception:
                pass

            def _on_rep(p: Path, ok: bool):
                if ok:
                    QTimer.singleShot(0, lambda nm=p.name: self._log(f"[录屏时长修复] 已自动补全时长元数据：{nm}"))

            try:
                repair_unfinalized_recordings(rdir, max_age_days=7.0, skip_paths=skip, on_repaired=_on_rep)
            except Exception:
                pass

        threading.Thread(target=_worker, daemon=True).start()

    def _apply_theme(self):
        self.setStyleSheet(APPLE_MAIN_STYLE)

    def _make_divider(self) -> QFrame:
        d = QFrame()
        d.setObjectName("ToolbarDivider")
        d.setFixedHeight(22)
        return d

    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # 1. Unified Apple macOS Top Toolbar (scrollable strip + right-pinned compact controls so window shrinks freely!)
        top_bar = QFrame()
        top_bar.setObjectName("TopToolbar")
        top_bar.setMinimumWidth(0)
        top_outer = QHBoxLayout(top_bar)
        top_outer.setContentsMargins(0, 0, 10, 0)
        top_outer.setSpacing(6)

        self.top_strip = _HorizontalToolbarStrip(height=52)
        top_inner = QWidget()
        top_inner.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        bar1 = QHBoxLayout(top_inner)
        bar1.setContentsMargins(14, 7, 8, 7)
        bar1.setSpacing(7)

        brand = QLabel("ClassCast Pro")
        brand.setObjectName("BrandTitle")
        bar1.addWidget(brand)

        self.lbl_channel = _ChannelPillButton(f"频道 {self.channel}")
        self.lbl_channel.setToolTip("点击快速切换教室频道（默认仅切换教师端，不改变其他班级学生）")
        self.lbl_channel.clicked.connect(self._open_channel_menu)
        bar1.addWidget(self.lbl_channel)

        bar1.addWidget(self._make_divider())

        self.cast_btn = QPushButton("投屏")
        self.cast_btn.setObjectName("CastBtn")
        self.cast_btn.setCursor(Qt.PointingHandCursor)
        self.cast_btn.setToolTip("开始或停止 60FPS 高清屏幕广播投屏")
        self.cast_btn.clicked.connect(self._toggle_cast)
        bar1.addWidget(self.cast_btn)

        self.rec_btn = QPushButton("录屏")
        self.rec_btn.setObjectName("RecBtn")
        self.rec_btn.setCursor(Qt.PointingHandCursor)
        self.rec_btn.setToolTip("开始或停止高清课堂录屏")
        self.rec_btn.clicked.connect(self._toggle_record)
        bar1.addWidget(self.rec_btn)

        self.rec_pause_btn = QPushButton("暂停录屏")
        self.rec_pause_btn.setVisible(False)
        self.rec_pause_btn.setToolTip("暂停/继续当前录屏，停止时自动无损合并为一个完整 MP4 文件")
        self.rec_pause_btn.clicked.connect(self._toggle_record_pause)
        bar1.addWidget(self.rec_pause_btn)

        self.lbl_rec_badge = QLabel("")
        self.lbl_rec_badge.setObjectName("RecTimerPill")
        self.lbl_rec_badge.setVisible(False)
        self.lbl_rec_badge.setToolTip("当前录屏累计时长与分段体积（支持暂停/继续与 700MB 自动分段连续计时）")
        bar1.addWidget(self.lbl_rec_badge)

        bar1.addWidget(self._make_divider())

        self.dist_btn = QPushButton("分发文件")
        self.dist_btn.setCursor(Qt.PointingHandCursor)
        self.dist_btn.clicked.connect(self._distribute_files)
        bar1.addWidget(self.dist_btn)

        self.collect_btn = QPushButton("收集作业")
        self.collect_btn.setCursor(Qt.PointingHandCursor)
        self.collect_btn.clicked.connect(self._collect_homework)
        bar1.addWidget(self.collect_btn)

        self.checkin_btn = QPushButton("课堂签到")
        self.checkin_btn.setCursor(Qt.PointingHandCursor)
        self.checkin_btn.setToolTip("发起限时课堂签到（默认 1 分钟），自动联动智麻一键签到浏览器插件勾选并提交考勤")
        self.checkin_btn.clicked.connect(self._open_checkin_dialog)
        bar1.addWidget(self.checkin_btn)

        self.url_btn = QPushButton("开网页目录")
        self.url_btn.setCursor(Qt.PointingHandCursor)
        self.url_btn.setToolTip("帮学生一键打开网页、本地文件夹、局域网共享或执行命令")
        self.url_btn.clicked.connect(lambda _=False: self._open_target_dialog())
        bar1.addWidget(self.url_btn)

        self.upd_btn = QPushButton("更新学生端")
        self.upd_btn.setCursor(Qt.PointingHandCursor)
        self.upd_btn.setToolTip("向选中（或全班）学生机一键推送最新学生端完整安装与开机自启")
        self.upd_btn.clicked.connect(lambda _=False: self._push_student_update())
        bar1.addWidget(self.upd_btn)

        # Collapsible dropdown holding secondary classroom controls, interactive tools & system ops
        self._build_more_tools_menu()
        self.btn_more_tools = QPushButton("")
        self.btn_more_tools.setObjectName("MoreToolsBtn")
        self.btn_more_tools.setFixedSize(32, 30)
        self.btn_more_tools.setIconSize(QSize(15, 15))
        self.btn_more_tools.setCursor(Qt.PointingHandCursor)
        self.btn_more_tools.clicked.connect(self._open_more_tools_menu)
        bar1.addWidget(self.btn_more_tools)
        self._refresh_power_btn_badge()
        self._refresh_more_tools_badge()

        bar1.addStretch()

        self.top_strip.setWidget(top_inner)
        top_outer.addWidget(self.top_strip, 1)

        # Always-reachable right-pinned icon controls (never scrolled out even at 280px compact width!)
        top_outer.addWidget(self._make_divider())

        self.btn_subbar_toggle = QPushButton("")
        self.btn_subbar_toggle.setObjectName("ToolbarIconBtn")
        self.btn_subbar_toggle.setFixedSize(30, 30)
        self.btn_subbar_toggle.setIconSize(QSize(16, 16))
        self.btn_subbar_toggle.setCursor(Qt.PointingHandCursor)
        self.btn_subbar_toggle.clicked.connect(self._toggle_subbar)
        self._refresh_subbar_toggle_btn()
        top_outer.addWidget(self.btn_subbar_toggle)

        self.btn_sidebar_toggle = QPushButton("")
        self.btn_sidebar_toggle.setObjectName("SidebarToggleBtn")
        self.btn_sidebar_toggle.setFixedHeight(30)
        self.btn_sidebar_toggle.setIconSize(QSize(16, 16))
        self.btn_sidebar_toggle.setCursor(Qt.PointingHandCursor)
        self.btn_sidebar_toggle.clicked.connect(self._toggle_sidebar)
        top_outer.addWidget(self.btn_sidebar_toggle)

        root.addWidget(top_bar)

        # 2. Sleek macOS Sub-Toolbar (Broadcast & View Controls — scrollable strip & collapsible!)
        self.sub_bar = QFrame()
        self.sub_bar.setObjectName("SubToolbar")
        self.sub_bar.setMinimumWidth(0)
        sub_outer = QHBoxLayout(self.sub_bar)
        sub_outer.setContentsMargins(0, 0, 0, 0)
        sub_outer.setSpacing(0)
        self.sub_strip = _HorizontalToolbarStrip(height=42)
        sub_inner = QWidget()
        sub_inner.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        bar2 = QHBoxLayout(sub_inner)
        bar2.setContentsMargins(14, 5, 14, 5)
        bar2.setSpacing(10)

        self.chk_force_fs = QCheckBox("强制全屏防切屏")
        self.chk_force_fs.setChecked(bool(self.cfg.get("force_fullscreen", True)))
        self.chk_force_fs.setToolTip("勾选：学生强制全屏并禁用 Alt+Tab/Win 切屏；取消勾选：学生以可拖动缩放的小窗观看（投屏中可实时切换）")
        self.chk_force_fs.toggled.connect(self._on_force_fs_toggled)
        bar2.addWidget(self.chk_force_fs)

        self.chk_sync_rec = QCheckBox("投屏时同步录屏")
        self.chk_sync_rec.setChecked(bool(self.cfg.get("sync_record", False)))
        bar2.addWidget(self.chk_sync_rec)

        init_aud_mode = str(self.cfg.get("audio_mode", "loopback") or "loopback").strip().lower()
        self.btn_cast_sys_audio = QPushButton()
        self.btn_cast_sys_audio.setCheckable(True)
        self.btn_cast_sys_audio.setCursor(Qt.PointingHandCursor)
        self.btn_cast_sys_audio.setChecked(init_aud_mode in ("loopback", "both"))
        self.btn_cast_sys_audio.setToolTip("投屏时实时开启或关闭电脑系统声音（不中断投屏画面）")
        self.btn_cast_sys_audio.toggled.connect(self._on_cast_audio_toggle)
        bar2.addWidget(self.btn_cast_sys_audio)

        self.btn_cast_mic_audio = QPushButton()
        self.btn_cast_mic_audio.setCheckable(True)
        self.btn_cast_mic_audio.setCursor(Qt.PointingHandCursor)
        self.btn_cast_mic_audio.setChecked(init_aud_mode in ("mic", "both"))
        self.btn_cast_mic_audio.setToolTip("投屏时实时开启或关闭教师麦克风声音（不中断投屏画面）")
        self.btn_cast_mic_audio.toggled.connect(self._on_cast_audio_toggle)
        bar2.addWidget(self.btn_cast_mic_audio)
        self._refresh_cast_audio_buttons()

        self.btn_region = QPushButton("划区选择")
        self.btn_region.setObjectName("GhostBtn")
        self.btn_region.setCursor(Qt.PointingHandCursor)
        self.btn_region.clicked.connect(self._open_region_menu)
        bar2.addWidget(self.btn_region)
        self._refresh_region_btn()

        lbl_q = QLabel("画质")
        lbl_q.setObjectName("MutedLabel")
        bar2.addWidget(lbl_q)
        self.cmb_quality = QComboBox()
        self.cmb_quality.setObjectName("CompactCombo")
        self.cmb_quality.setFixedWidth(96)
        self.cmb_quality.view().setMinimumWidth(116)
        _q_presets = [
            ("极速 8M", "极速零延迟 · 1080p60 · 8M GPU直通"),
            ("高清 12M", "高清均衡 · 1080p60 · 12M"),
            ("超清 16M", "超清锐利 · 1080p60 · 16M"),
            ("原画 24M", "原画极清 · 1080p60 · 24M"),
            ("省流 5M", "Wi-Fi 省流 · 720p60 · 5M"),
        ]
        for idx_item, (short_lbl, full_tip) in enumerate(_q_presets):
            self.cmb_quality.addItem(short_lbl)
            self.cmb_quality.setItemData(idx_item, full_tip, Qt.ToolTipRole)
        saved_q_idx = int(self.cfg.get("cast_quality_idx", 0))
        self.cmb_quality.setCurrentIndex(saved_q_idx if 0 <= saved_q_idx < 5 else 0)
        self.cmb_quality.currentIndexChanged.connect(self._refresh_compact_combo_tooltips)
        bar2.addWidget(self.cmb_quality)

        lbl_mon = QLabel("屏幕")
        lbl_mon.setObjectName("MutedLabel")
        bar2.addWidget(lbl_mon)
        self.cmb_monitor = QComboBox()
        self.cmb_monitor.setObjectName("CompactCombo")
        self.cmb_monitor.setFixedWidth(88)
        self.cmb_monitor.view().setMinimumWidth(112)
        self._populate_monitors()
        self.cmb_monitor.currentIndexChanged.connect(self._refresh_compact_combo_tooltips)
        self._refresh_compact_combo_tooltips()
        bar2.addWidget(self.cmb_monitor)

        bar2.addStretch()

        self.btn_layout_mode = QPushButton("自定义布局")
        self.btn_layout_mode.setObjectName("GhostBtn")
        self.btn_layout_mode.setCursor(Qt.PointingHandCursor)
        self.btn_layout_mode.clicked.connect(self._toggle_layout_mode)
        bar2.addWidget(self.btn_layout_mode)
        self._refresh_layout_mode_btn()

        bar2.addWidget(self._make_divider())

        self.btn_open_rec = QPushButton("录屏目录")
        self.btn_open_rec.setObjectName("GhostBtn")
        self.btn_open_rec.setCursor(Qt.PointingHandCursor)
        self.btn_open_rec.clicked.connect(self._open_record_dir)
        bar2.addWidget(self.btn_open_rec)

        self.btn_open_hw = QPushButton("作业目录")
        self.btn_open_hw.setObjectName("GhostBtn")
        self.btn_open_hw.setCursor(Qt.PointingHandCursor)
        self.btn_open_hw.clicked.connect(self._open_homework_dir)
        bar2.addWidget(self.btn_open_hw)

        self.sub_strip.setWidget(sub_inner)
        sub_outer.addWidget(self.sub_strip, 1)
        self.sub_bar.setVisible(self._subbar_visible)
        root.addWidget(self.sub_bar)

        # 3. Main Body: Spacious Apple Classroom Canvas + Slim Edge Handle + Collapsible Right Inspector Sidebar
        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)

        self.scroll = _ZoomableScrollArea()
        self.scroll.setObjectName("StudentScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setMinimumSize(80, 60)
        self.scroll.zoom_requested.connect(self._on_canvas_wheel_zoom)
        self.grid_host = _StudentGridCanvas()
        self.grid_host.zoom_scale = self._canvas_zoom
        self.grid_host.setObjectName("GridHost")
        self.grid_host.blank_clicked.connect(self._select_none)
        self.grid_host.blank_right_clicked.connect(self._on_blank_context_menu)
        self.grid_host.card_dropped_on_canvas.connect(self._on_card_dropped_on_canvas)
        self.grid_layout = QGridLayout(self.grid_host)
        self.grid_layout.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.grid_layout.setSpacing(max(6, int(round(16 * self._canvas_zoom))))
        mx = max(8, int(round(20 * self._canvas_zoom)))
        my = max(8, int(round(18 * self._canvas_zoom)))
        self.grid_layout.setContentsMargins(mx, my, mx, my)
        self.scroll.setWidget(self.grid_host)
        body.addWidget(self.scroll, 1)

        # Ctrl+A selects all student cards; Ctrl+= / Ctrl+- / Ctrl+0 zoom canvas cleanly
        self._sc_select_all = QShortcut(QKeySequence.SelectAll, self)
        self._sc_select_all.activated.connect(self._on_ctrl_a_shortcut)
        self._sc_zoom_in_eq = QShortcut(QKeySequence("Ctrl+="), self)
        self._sc_zoom_in_eq.activated.connect(lambda: self._on_zoom_shortcut(CANVAS_ZOOM_STEP))
        self._sc_zoom_in_plus = QShortcut(QKeySequence("Ctrl++"), self)
        self._sc_zoom_in_plus.activated.connect(lambda: self._on_zoom_shortcut(CANVAS_ZOOM_STEP))
        self._sc_zoom_out = QShortcut(QKeySequence("Ctrl+-"), self)
        self._sc_zoom_out.activated.connect(lambda: self._on_zoom_shortcut(-CANVAS_ZOOM_STEP))
        self._sc_zoom_reset = QShortcut(QKeySequence("Ctrl+0"), self)
        self._sc_zoom_reset.activated.connect(lambda: self._on_zoom_shortcut(0.0))
        self._sc_sidebar = QShortcut(QKeySequence("Ctrl+\\"), self)
        self._sc_sidebar.activated.connect(self._toggle_sidebar)

        self.btn_sidebar_edge = QPushButton("")
        self.btn_sidebar_edge.setObjectName("SidebarEdgeHandle")
        self.btn_sidebar_edge.setFixedWidth(12)
        self.btn_sidebar_edge.setIconSize(QSize(10, 10))
        self.btn_sidebar_edge.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Expanding)
        self.btn_sidebar_edge.setCursor(Qt.PointingHandCursor)
        self.btn_sidebar_edge.setIcon(_make_toolbar_icon("edge_right" if self._sidebar_visible else "edge_left", "#8E8E93", 10))
        self.btn_sidebar_edge.setToolTip("隐藏右侧边栏 (Ctrl+\\)" if self._sidebar_visible else "展开右侧边栏 (Ctrl+\\)")
        self.btn_sidebar_edge.clicked.connect(self._toggle_sidebar)
        body.addWidget(self.btn_sidebar_edge)

        self.sidebar = _CollapsibleSidebar(332)
        self.sidebar.setObjectName("RightSidebar")
        right_panel = QVBoxLayout(self.sidebar)
        right_panel.setSizeConstraint(QVBoxLayout.SetNoConstraint)
        right_panel.setContentsMargins(14, 12, 14, 12)
        right_panel.setSpacing(9)

        # Apple segmented switcher: 教室动态 | 班级聊天 (strictly emoji-free)
        seg_host = QFrame()
        seg_host.setObjectName("SidebarSegHost")
        seg_lay = QHBoxLayout(seg_host)
        seg_lay.setContentsMargins(3, 3, 3, 3)
        seg_lay.setSpacing(3)
        self.btn_tab_activity = QPushButton("教室动态")
        self.btn_tab_activity.setObjectName("SidebarSegBtnActive")
        self.btn_tab_activity.setCursor(Qt.PointingHandCursor)
        self.btn_tab_activity.clicked.connect(lambda: self._switch_sidebar_tab("activity"))
        self.btn_tab_class_chat = QPushButton("班级聊天")
        self.btn_tab_class_chat.setObjectName("SidebarSegBtn")
        self.btn_tab_class_chat.setCursor(Qt.PointingHandCursor)
        self.btn_tab_class_chat.clicked.connect(lambda: self._switch_sidebar_tab("class_chat"))
        seg_lay.addWidget(self.btn_tab_activity, 1)
        seg_lay.addWidget(self.btn_tab_class_chat, 1)
        right_panel.addWidget(seg_host)

        pills_row = QHBoxLayout()
        pills_row.setSpacing(6)
        self.pill_online = QLabel("在线 0")
        self.pill_online.setObjectName("StatPillOnline")
        self.pill_offline = QLabel("离线 0")
        self.pill_offline.setObjectName("StatPillOffline")
        self.pill_hand = QLabel("举手 0")
        self.pill_hand.setObjectName("StatPillHand")
        self.pill_hand.setVisible(False)
        pills_row.addWidget(self.pill_online)
        pills_row.addWidget(self.pill_offline)
        pills_row.addWidget(self.pill_hand)
        pills_row.addStretch()
        right_panel.addLayout(pills_row)

        self.sidebar_stack = QStackedWidget()
        self.sidebar_stack.setMinimumSize(0, 0)

        # Page 0: 教室动态 (existing log feed)
        page_act = QWidget()
        act_lay = QVBoxLayout(page_act)
        act_lay.setContentsMargins(0, 0, 0, 0)
        act_lay.setSpacing(8)
        self.online_lbl = QLabel("未选中时默认操作全班")
        self.online_lbl.setObjectName("MutedLabel")
        act_lay.addWidget(self.online_lbl)
        self.log_list = QListWidget()
        self.log_list.setObjectName("LogList")
        self.log_list.setMinimumSize(0, 40)
        self.log_list.setWordWrap(True)
        self.log_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        act_lay.addWidget(self.log_list, 1)
        self.sidebar_stack.addWidget(page_act)

        # Page 1: 班级聊天 (public class chat + teacher unlimited text/files + student 2/min quota approval)
        page_cc = _ClassChatDropPanel()
        page_cc.files_dropped.connect(self._send_teacher_class_files)
        cc_lay = QVBoxLayout(page_cc)
        cc_lay.setContentsMargins(0, 0, 0, 0)
        cc_lay.setSpacing(8)

        lbl_cc_rule = QLabel("老师自由发言/传文件 · 学生每分钟限 2 条，超额需申请")
        lbl_cc_rule.setWordWrap(True)
        lbl_cc_rule.setStyleSheet("font-size: 11px; color: #6E6E73;")
        cc_lay.addWidget(lbl_cc_rule)

        # Pending student quota approval banner (auto-shown when students request extra sends)
        self.cc_req_frame = QFrame()
        self.cc_req_frame.setObjectName("CCReqBox")
        self.cc_req_frame.setVisible(False)
        self.cc_req_lay = QVBoxLayout(self.cc_req_frame)
        self.cc_req_lay.setContentsMargins(8, 7, 8, 7)
        self.cc_req_lay.setSpacing(5)
        cc_lay.addWidget(self.cc_req_frame)

        self.cc_scroll = QScrollArea()
        self.cc_scroll.setMinimumSize(0, 40)
        self.cc_scroll.setWidgetResizable(True)
        self.cc_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.cc_scroll.setStyleSheet("QScrollArea { background: #FBFBFD; border: 1px solid #E5E5EA; border-radius: 10px; }")
        self.cc_host = QWidget()
        self.cc_host.setObjectName("CCHost")
        self.cc_lay = QVBoxLayout(self.cc_host)
        self.cc_lay.setContentsMargins(8, 8, 8, 8)
        self.cc_lay.setSpacing(7)
        self.cc_lay.addStretch()
        self.cc_scroll.setWidget(self.cc_host)
        cc_lay.addWidget(self.cc_scroll, 1)

        cc_inp_row = QHBoxLayout()
        cc_inp_row.setSpacing(5)
        self.btn_cc_file = QPushButton("传文件")
        self.btn_cc_file.setObjectName("CCFileBtn")
        self.btn_cc_file.setCursor(Qt.PointingHandCursor)
        self.btn_cc_file.setToolTip("向全班聊天室发送任意文件（支持多选，也可直接拖入聊天区）")
        self.btn_cc_file.clicked.connect(self._on_teacher_pick_class_files)
        cc_inp_row.addWidget(self.btn_cc_file)

        self.ed_class_chat = QLineEdit()
        self.ed_class_chat.setMinimumWidth(40)
        self.ed_class_chat.setObjectName("CCInput")
        self.ed_class_chat.setPlaceholderText("全班发言 (Enter 发送)...")
        self.ed_class_chat.returnPressed.connect(self._send_teacher_class_chat)
        cc_inp_row.addWidget(self.ed_class_chat, 1)

        self.btn_cc_send = QPushButton("发送")
        self.btn_cc_send.setObjectName("CCSendBtn")
        self.btn_cc_send.setCursor(Qt.PointingHandCursor)
        self.btn_cc_send.clicked.connect(self._send_teacher_class_chat)
        cc_inp_row.addWidget(self.btn_cc_send)
        cc_lay.addLayout(cc_inp_row)

        self.sidebar_stack.addWidget(page_cc)
        right_panel.addWidget(self.sidebar_stack, 1)

        # Load recent 24h class chat history immediately into Teacher sidebar
        self._load_initial_class_chat()

        self.sidebar.setVisible(self._sidebar_visible)
        body.addWidget(self.sidebar)
        root.addLayout(body, 1)

        # 4. Bottom macOS Status Bar (minimumWidth=0 + Ignored horizontal policy so long text never blocks window shrink!)
        self.status_lbl = QLabel(f"就绪  |  本机 {self.cfg['teacher_ip']}  |  频道 {self.channel}")
        self.status_lbl.setMinimumWidth(0)
        self.status_lbl.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.status_lbl.setStyleSheet("color: #6E6E73; font-size: 12px; padding: 3px 10px;")
        self.statusBar().setSizeGripEnabled(True)
        self.statusBar().addWidget(self.status_lbl, 1)
        self._refresh_sidebar_toggle_btn()

    def _update_sidebar_width(self):
        """Keep right sidebar at 332px on desktop widths, and shrink proportionally on narrow windows."""
        sb = getattr(self, "sidebar", None)
        if sb is None or not getattr(self, "_sidebar_visible", True):
            return
        win_w = self.width() if self.width() > 0 else 1380
        target_w = 332 if win_w >= 760 else max(120, min(332, int(win_w * 0.44)))
        if hasattr(sb, "set_preferred_width"):
            sb.set_preferred_width(target_w)
        else:
            sb.setMaximumWidth(target_w)

    def _build_more_tools_menu(self):
        """Build the compact Apple dropdown menu containing all secondary toolbar actions."""
        menu = QMenu(self)
        menu.setStyleSheet(APPLE_MENU_STYLE)

        _add_menu_section_label(menu, "课堂管控")
        self.act_lock = QAction("黑屏安静", self)
        self.act_lock.triggered.connect(lambda _=False: self._lock_students())
        menu.addAction(self.act_lock)

        self.act_unlock = QAction("解除黑屏", self)
        self.act_unlock.triggered.connect(lambda _=False: self._unlock_students())
        menu.addAction(self.act_unlock)

        self.act_remote = QAction("远程控制", self)
        self.act_remote.triggered.connect(lambda _=False: self._open_remote_control())
        menu.addAction(self.act_remote)

        menu.addSeparator()
        _add_menu_section_label(menu, "课堂互动")
        self.act_group = QAction("随机分组", self)
        self.act_group.triggered.connect(lambda _=False: self._open_grouping_dialog())
        menu.addAction(self.act_group)

        self.act_poll = QAction("课堂投票", self)
        self.act_poll.triggered.connect(lambda _=False: self._open_poll_dialog())
        menu.addAction(self.act_poll)

        self.act_msg = QAction("发消息", self)
        self.act_msg.triggered.connect(lambda _=False: self._open_send_message())
        menu.addAction(self.act_msg)

        menu.addSeparator()
        _add_menu_section_label(menu, "设备与系统")
        self.act_wol = QAction("远程开机", self)
        self.act_wol.triggered.connect(lambda _=False: self._open_wol_dialog())
        menu.addAction(self.act_wol)

        self.act_power = QAction("关机/重启", self)
        self.act_power.triggered.connect(lambda _=False: self._power_menu())
        menu.addAction(self.act_power)

        self.act_settings = QAction("设置", self)
        self.act_settings.triggered.connect(lambda _=False: self._open_unified_settings())
        menu.addAction(self.act_settings)

        self.more_tools_menu = menu

    def _open_more_tools_menu(self):
        menu = getattr(self, "more_tools_menu", None)
        btn = getattr(self, "btn_more_tools", None)
        if menu is None or btn is None:
            return
        self._refresh_power_btn_badge()
        self._refresh_more_tools_badge()
        menu.exec(btn.mapToGlobal(QPoint(0, btn.height() + 4)))

    def _refresh_more_tools_badge(self):
        btn = getattr(self, "btn_more_tools", None)
        if btn is None:
            return
        cfg = getattr(self, "cfg", None) or {}
        grp_active = bool((cfg.get("active_grouping") or {}).get("active"))
        scheds = cfg.get("power_schedules") or []
        pwr_cnt = sum(1 for s in scheds if isinstance(s, dict) and s.get("enabled", True))
        notes = []
        if grp_active:
            notes.append("当前有进行中的课堂分组")
        if pwr_cnt > 0:
            notes.append(f"已启用 {pwr_cnt} 条定时开关机")
        dot = "#007AFF" if notes else ""
        btn.setIcon(_make_toolbar_icon("chevron_down", "#1D1D1F", 15, badge_dot=dot))
        base_tip = "更多功能：黑屏安静、解除黑屏、远程控制、随机分组、课堂投票、发消息、远程开机、关机/重启、设置"
        btn.setToolTip(f"{base_tip}\n状态：{'；'.join(notes)}" if notes else base_tip)

    def _build_channel_picker_menu(self) -> QMenu:
        """Build an Apple-minimalist 4x8 quick channel switcher popover (Channels 1..32)."""
        menu = QMenu(self)
        menu.setStyleSheet(
            "QMenu { background-color: #FFFFFF; border: 1px solid #D2D2D7; border-radius: 12px; padding: 8px; }"
        )
        host = QWidget(menu)
        lay = QVBoxLayout(host)
        lay.setContentsMargins(6, 4, 6, 4)
        lay.setSpacing(7)

        hdr = QHBoxLayout()
        hdr.setContentsMargins(0, 0, 0, 0)
        lbl_t = QLabel("快速切换频道")
        lbl_t.setStyleSheet("color: #1D1D1F; font-size: 12px; font-weight: 700;")
        lbl_cur = QLabel(f"当前：频道 {self.channel}")
        lbl_cur.setStyleSheet("color: #007AFF; font-size: 11px; font-weight: 600;")
        hdr.addWidget(lbl_t)
        hdr.addStretch()
        hdr.addWidget(lbl_cur)
        lay.addLayout(hdr)

        known = (getattr(self, "cfg", None) or {}).get("known_students") or {}
        ch_counts: dict[int, int] = {}
        for ch in range(1, 33):
            cnt = sum(1 for rec in known.values() if isinstance(rec, dict) and known_student_matches_channel(rec, ch))
            if cnt > 0:
                ch_counts[ch] = cnt

        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(5)
        grid.setVerticalSpacing(5)
        channel_buttons: dict[int, QPushButton] = {}
        for ch in range(1, 33):
            btn = QPushButton(f"频道 {ch}")
            btn.setCursor(Qt.PointingHandCursor)
            btn.setFixedSize(62, 26)
            mip = channel_to_multicast_ip(ch)
            dev_cnt = ch_counts.get(ch, 0)
            if ch == self.channel:
                btn.setStyleSheet(
                    "QPushButton { background: #007AFF; color: #FFFFFF; border: none; "
                    "border-radius: 7px; font-size: 11px; font-weight: 700; padding: 0px; }"
                )
                btn.setToolTip(f"当前所在频道 {ch} ({mip})" + (f" · 已记录 {dev_cnt} 台设备" if dev_cnt else ""))
            elif dev_cnt > 0:
                btn.setStyleSheet(
                    "QPushButton { background: #F0F7FF; color: #007AFF; border: 1px solid #99C7FF; "
                    "border-radius: 7px; font-size: 11px; font-weight: 600; padding: 0px; }"
                    "QPushButton:hover { background: #DCEBFF; }"
                )
                btn.setToolTip(f"切换至频道 {ch} ({mip}) · 已记录 {dev_cnt} 台设备")
            else:
                btn.setStyleSheet(
                    "QPushButton { background: #FFFFFF; color: #1D1D1F; border: 1px solid #E5E5EA; "
                    "border-radius: 7px; font-size: 11px; font-weight: 500; padding: 0px; }"
                    "QPushButton:hover { background: #F2F2F7; border-color: #C7C7CC; }"
                )
                btn.setToolTip(f"切换至频道 {ch} ({mip})")
            btn.clicked.connect(lambda _=False, _ch=ch, _m=menu: (_m.close(), self._switch_channel(_ch, sync_students=False)))
            idx = ch - 1
            grid.addWidget(btn, idx // 4, idx % 4)
            channel_buttons[ch] = btn
        lay.addLayout(grid)

        sep = QFrame()
        sep.setFrameShape(QFrame.HLine)
        sep.setStyleSheet("background: #E5E5EA; max-height: 1px; border: none;")
        lay.addWidget(sep)

        ftr = QHBoxLayout()
        ftr.setContentsMargins(0, 0, 0, 0)
        lbl_hint = QLabel("仅切教师端，不串台")
        lbl_hint.setStyleSheet("color: #86868B; font-size: 11px;")
        btn_more = QPushButton("迁移学生/设置...")
        btn_more.setCursor(Qt.PointingHandCursor)
        btn_more.setStyleSheet(
            "QPushButton { background: transparent; color: #007AFF; border: none; "
            "font-size: 11px; font-weight: 600; padding: 2px 4px; }"
            "QPushButton:hover { text-decoration: underline; }"
        )
        btn_more.clicked.connect(lambda _=False, _m=menu: (_m.close(), self._open_unified_settings()))
        ftr.addWidget(lbl_hint)
        ftr.addStretch()
        ftr.addWidget(btn_more)
        lay.addLayout(ftr)

        wa = QWidgetAction(menu)
        wa.setDefaultWidget(host)
        menu.addAction(wa)
        menu.channel_buttons = channel_buttons
        return menu

    def _open_channel_menu(self):
        btn = getattr(self, "lbl_channel", None)
        if btn is None:
            return
        menu = self._build_channel_picker_menu()
        menu.exec(btn.mapToGlobal(QPoint(0, btn.height() + 4)))

    def _switch_channel(self, new_ch: int, sync_students: bool = False) -> bool:
        """Switch Teacher PC to a new channel (1..32) with strict per-channel student isolation."""
        old_ch = int(getattr(self, "channel", 1) or 1)
        target_ch = max(1, min(32, int(new_ch or 1)))
        if target_ch == old_ch:
            return False

        self.cfg["channel"] = target_ch
        if sync_students:
            # Keep envelope channel=old_ch so students currently on old_ch accept it, and carry target_channel=target_ch!
            self.ctrl_sender.send("SET_CHANNEL", ["ALL"], repeat=3, target_channel=target_ch)
            # Also open an 8s HTTP heartbeat migration redirect for Wi-Fi students that missed UDP multicast!
            self.http_srv.set_channel_redirect(old_ch, target_ch, duration=8.0)
            # Move currently online students' known_students records to target_ch so they follow cleanly across restarts!
            known = self.cfg.get("known_students") or {}
            for _k, c in self.cards.items():
                if c.online and c.mac and c.mac in known and isinstance(known[c.mac], dict):
                    known[c.mac]["channel"] = target_ch
        try:
            save_config(self.cfg)
        except Exception:
            pass

        self.channel = target_ch
        if hasattr(self, "http_srv") and self.http_srv is not None:
            self.http_srv.channel = target_ch
            if hasattr(self.http_srv, "students"):
                self.http_srv.students.clear()
        if hasattr(self, "ctrl_sender") and self.ctrl_sender is not None:
            self.ctrl_sender.set_channel(target_ch)
        if hasattr(self, "lbl_channel") and self.lbl_channel is not None:
            self.lbl_channel.setText(f"频道 {target_ch}")
        self.setWindowTitle(f"ClassCast Pro 教师端 {APP_VERSION} [频道 {target_ch}] - 60FPS 高清教室系统")

        # Clear old channel's student roster and load ONLY offline students belonging to target_ch
        self.selected_ips.clear()
        self._raised_hands.clear()
        for card in list(self.cards.values()):
            card.deleteLater()
        self.cards.clear()
        if hasattr(self, "_load_offline_cards_from_known"):
            self._load_offline_cards_from_known()
        if hasattr(self, "_relayout_cards"):
            self._relayout_cards()
        if hasattr(self, "_refresh_online_label"):
            self._refresh_online_label()
        if hasattr(self, "recorder") and hasattr(self, "media") and hasattr(self, "status_lbl"):
            self._refresh_status_bar()
        extra = "（已同步通知在线学生切换）" if sync_students else ""
        if hasattr(self, "log_list"):
            self._log(f"已切换至【频道 {target_ch}】({channel_to_multicast_ip(target_ch)}){extra}")
        return True

    def _refresh_subbar_toggle_btn(self):
        vis = bool(getattr(self, "_subbar_visible", True))
        btn = getattr(self, "btn_subbar_toggle", None)
        if btn is None:
            return
        btn.setText("")
        btn.setIcon(_make_toolbar_icon("subbar_collapse" if vis else "subbar_expand", "#424245", 16))
        btn.setToolTip(
            "收起副栏（隐藏画质/声音/视图工具栏）" if vis else "展开副栏（显示画质/声音/视图工具栏）"
        )

    def _refresh_sidebar_toggle_btn(self):
        vis = bool(getattr(self, "_sidebar_visible", True))
        btn = getattr(self, "btn_sidebar_toggle", None)
        edge = getattr(self, "btn_sidebar_edge", None)
        req_cnt = len(getattr(self, "_class_chat_requests", {}) or {})
        unread = int(getattr(self, "_cc_unread_count", 0) or 0)
        if btn is not None:
            if vis:
                btn.setText("")
                btn.setFixedWidth(30)
                btn.setObjectName("SidebarToggleBtn")
                btn.setIcon(_make_toolbar_icon("sidebar_collapse", "#424245", 16))
                btn.setToolTip("隐藏右侧「教室动态 / 班级聊天」边栏 (Ctrl+\\)")
            else:
                if req_cnt > 0:
                    btn.setMinimumWidth(30)
                    btn.setMaximumWidth(120)
                    btn.setText(f"{req_cnt}申请")
                    btn.setObjectName("SidebarToggleBtnAlert")
                    btn.setIcon(_make_toolbar_icon("sidebar_expand", "#007AFF", 16, badge_dot="#FF3B30"))
                    btn.setToolTip(f"展开右侧边栏：{req_cnt} 条学生发言申请待审批 (Ctrl+\\)")
                elif unread > 0:
                    btn.setMinimumWidth(30)
                    btn.setMaximumWidth(96)
                    btn.setText(str(unread))
                    btn.setObjectName("SidebarToggleBtnAlert")
                    btn.setIcon(_make_toolbar_icon("sidebar_expand", "#007AFF", 16, badge_dot="#007AFF"))
                    btn.setToolTip(f"展开右侧边栏：{unread} 条未读班级消息 (Ctrl+\\)")
                else:
                    btn.setText("")
                    btn.setFixedWidth(30)
                    btn.setObjectName("SidebarToggleBtn")
                    btn.setIcon(_make_toolbar_icon("sidebar_expand", "#424245", 16))
                    btn.setToolTip("展开右侧「教室动态 / 班级聊天」边栏 (Ctrl+\\)")
            btn.style().unpolish(btn)
            btn.style().polish(btn)
        if edge is not None:
            edge.setText("")
            edge.setIcon(_make_toolbar_icon("edge_right" if vis else "edge_left", "#8E8E93", 10))
            edge.setToolTip("隐藏右侧边栏 (Ctrl+\\)" if vis else "展开右侧边栏 (Ctrl+\\)")

    def _set_sidebar_visible(self, visible: bool, persist: bool = True):
        vis = bool(visible)
        self._sidebar_visible = vis
        if hasattr(self, "sidebar") and self.sidebar is not None:
            self.sidebar.setVisible(vis)
        if vis:
            self._update_sidebar_width()
            if getattr(self, "_sidebar_mode", "activity") == "class_chat":
                self._cc_unread_count = 0
                self._refresh_sidebar_tab_buttons()
        self._refresh_sidebar_toggle_btn()
        if persist and isinstance(getattr(self, "cfg", None), dict):
            self.cfg["sidebar_visible"] = vis
            try:
                save_config(self.cfg)
            except Exception:
                pass
        if hasattr(self, "recorder") and hasattr(self, "media") and hasattr(self, "status_lbl"):
            self._refresh_status_bar()
        if hasattr(self, "cards"):
            self._relayout_cards()
            QTimer.singleShot(0, self._relayout_cards)

    def _toggle_sidebar(self):
        self._set_sidebar_visible(not getattr(self, "_sidebar_visible", True), persist=True)

    def _set_subbar_visible(self, visible: bool, persist: bool = True):
        vis = bool(visible)
        self._subbar_visible = vis
        if hasattr(self, "sub_bar") and self.sub_bar is not None:
            self.sub_bar.setVisible(vis)
        self._refresh_subbar_toggle_btn()
        if persist and isinstance(getattr(self, "cfg", None), dict):
            self.cfg["subbar_visible"] = vis
            try:
                save_config(self.cfg)
            except Exception:
                pass
        if hasattr(self, "cards"):
            QTimer.singleShot(0, self._relayout_cards)

    def _toggle_subbar(self):
        self._set_subbar_visible(not getattr(self, "_subbar_visible", True), persist=True)

    def _build_tray(self):
        self.tray = QSystemTrayIcon(self)
        ico_path = get_app_icon_path("teacher.ico")
        icon = QIcon(str(ico_path)) if ico_path.exists() else self.style().standardIcon(self.style().StandardPixmap.SP_ComputerIcon)
        self.tray.setIcon(icon)
        self.tray.setToolTip(f"ClassCast Pro 教师端 {APP_VERSION}")
        menu = QMenu()
        act_show = QAction("显示主界面", self)
        act_show.triggered.connect(self.showNormal)
        act_quit = QAction("退出教师端", self)
        act_quit.triggered.connect(self._force_quit)
        menu.addAction(act_show)
        menu.addAction(act_quit)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(lambda r: self.showNormal() if r == QSystemTrayIcon.DoubleClick else None)
        self.tray.show()

    def _log(self, text: str):
        now = datetime.now()
        ts = now.strftime("%H:%M:%S")
        self.log_list.insertItem(0, f"[{ts}] {text}")
        if self.log_list.count() > 200:
            self.log_list.takeItem(self.log_list.count() - 1)
        # Persist rolling diagnostic log on disk (max 2 MB) for post-mortem troubleshooting
        try:
            log_path = get_config_path().parent / "teacher_runtime.log"
            log_path.parent.mkdir(parents=True, exist_ok=True)
            if log_path.exists() and log_path.stat().st_size > 2 * 1024 * 1024:
                bak = log_path.with_suffix(".log.bak")
                try:
                    os.replace(log_path, bak)
                except Exception:
                    pass
            with open(log_path, "a", encoding="utf-8") as fp:
                fp.write(f"[{now.strftime('%Y-%m-%d %H:%M:%S')}] {text}\n")
        except Exception:
            pass

    def _update_keep_awake(self) -> None:
        """Prevent Windows monitor sleep / idle suspension while casting or recording (avoids DXGI_ERROR_ACCESS_LOST)."""
        if not IS_WIN:
            return
        try:
            active = bool(
                (hasattr(self, "media") and self.media.is_casting)
                or (hasattr(self, "recorder") and self.recorder.is_recording)
            )
            ES_CONTINUOUS = 0x80000000
            ES_SYSTEM_REQUIRED = 0x00000001
            ES_DISPLAY_REQUIRED = 0x00000002
            flags = (ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED) if active else ES_CONTINUOUS
            ctypes.windll.kernel32.SetThreadExecutionState(flags)
        except Exception:
            pass

    def _get_targets(self) -> list[str]:
        online_sel = [k for k in self.selected_ips if k in self.cards and self.cards[k].online]
        return online_sel if online_sel else ["ALL"]

    def _create_card(self, key: str, disp_name: str, raw_name: str, online: bool, mac: str = "") -> StudentCard:
        card = StudentCard(key, disp_name, online=online, mac=mac, zoom=getattr(self, "_canvas_zoom", 1.0))
        card.raw_name = raw_name
        card.clicked.connect(self._on_card_clicked)
        card.double_clicked.connect(self._open_remote_control)
        card.right_clicked.connect(self._on_card_context_menu)
        card.reordered.connect(self._on_card_reordered)
        self.cards[key] = card
        return card

    def _load_offline_cards_from_known(self):
        known = self.cfg.get("known_students") or {}
        cur_ch = int(getattr(self, "channel", self.cfg.get("channel", 1)) or 1)
        existing_macs = {c.mac for c in self.cards.values() if c.mac}
        changed = False
        for mac, rec in known.items():
            if not known_student_matches_channel(rec, cur_ch):
                continue
            norm_mac = normalize_mac(mac)
            if not norm_mac or norm_mac in existing_macs:
                continue
            ip = str(rec.get("ip") or "").strip()
            raw = str(rec.get("name") or ip or norm_mac)
            key = ip if (ip and ip not in self.cards) else f"MAC:{norm_mac}"
            if key in self.cards:
                continue
            disp = self._resolve_student_name(ip or key, raw)
            t_note = self._get_teacher_note(ip or key, raw)
            s_note = self._get_student_note(ip or key, raw, mac=norm_mac)
            card = self._create_card(key, disp, raw, online=False, mac=norm_mac)
            card.set_offline(display_name=disp, teacher_note=t_note, student_note=s_note)
            existing_macs.add(norm_mac)
            changed = True
        if changed:
            self._relayout_cards()
            self._refresh_online_label()

    def _populate_monitors(self):
        self.cmb_monitor.clear()
        screens = QGuiApplication.screens()
        primary = QGuiApplication.primaryScreen()
        if not screens:
            self.cmb_monitor.addItem("主屏 #0", 0)
            self.cmb_monitor.setItemData(0, "显示器 #0 (默认)", Qt.ToolTipRole)
            return
        for i, sc in enumerate(screens):
            g = sc.geometry()
            is_pri = (sc == primary)
            short_lbl = f"主屏 #{i}" if is_pri else f"副屏 #{i}"
            tag = " [主屏]" if is_pri else ""
            full_tip = f"显示器 #{i} ({g.width()}x{g.height()}){tag}"
            self.cmb_monitor.addItem(short_lbl, i)
            self.cmb_monitor.setItemData(i, full_tip, Qt.ToolTipRole)
        saved_idx = int(self.cfg.get("monitor_index", 0))
        if 0 <= saved_idx < self.cmb_monitor.count():
            self.cmb_monitor.setCurrentIndex(saved_idx)

    def _refresh_compact_combo_tooltips(self, *_args):
        if hasattr(self, "cmb_quality") and self.cmb_quality is not None:
            qi = self.cmb_quality.currentIndex()
            qtip = self.cmb_quality.itemData(qi, Qt.ToolTipRole) or self.cmb_quality.currentText()
            self.cmb_quality.setToolTip(f"投屏画质：{qtip}")
        if hasattr(self, "cmb_monitor") and self.cmb_monitor is not None:
            mi = self.cmb_monitor.currentIndex()
            mtip = self.cmb_monitor.itemData(mi, Qt.ToolTipRole) or self.cmb_monitor.currentText()
            self.cmb_monitor.setToolTip(f"采集屏幕：{mtip}")

    def _save_default_monitor(self):
        idx = self.cmb_monitor.currentData()
        if idx is None:
            idx = self.cmb_monitor.currentIndex()
        self.cfg["monitor_index"] = int(idx)
        save_config(self.cfg)
        self._log(f"已将【{self.cmb_monitor.currentText()}】设为默认投屏显示器。")

    def _refresh_region_btn(self):
        if not hasattr(self, "btn_region"):
            return
        cr = normalize_capture_region(self.cfg.get("cast_region"))
        rr = normalize_capture_region(self.cfg.get("record_region"))
        if cr and rr and cr == rr:
            self.btn_region.setText(f"划区 {cr[2]}x{cr[3]}")
            self.btn_region.setStyleSheet(
                "QPushButton { background: #EBF4FF; color: #0066D6; border: 1px solid #B5D6FF; "
                "border-radius: 7px; padding: 4px 10px; font-size: 12px; font-weight: 600; }"
                "QPushButton:hover { background: #DCEBFF; }"
            )
            self.btn_region.setToolTip(
                f"投屏与录屏均已启用划区：{cr[2]}x{cr[3]} (起点 {cr[0]},{cr[1]})\n点击可重选或恢复全屏"
            )
        elif cr or rr:
            if cr and rr:
                lbl = "双划区"
            elif cr:
                lbl = f"投屏划区 {cr[2]}x{cr[3]}"
            else:
                lbl = f"录屏划区 {rr[2]}x{rr[3]}"
            self.btn_region.setText(lbl)
            self.btn_region.setStyleSheet(
                "QPushButton { background: #EBF4FF; color: #0066D6; border: 1px solid #B5D6FF; "
                "border-radius: 7px; padding: 4px 10px; font-size: 12px; font-weight: 600; }"
                "QPushButton:hover { background: #DCEBFF; }"
            )
            c_txt = f"划区 {cr[2]}x{cr[3]} ({cr[0]},{cr[1]})" if cr else "全屏"
            r_txt = f"划区 {rr[2]}x{rr[3]} ({rr[0]},{rr[1]})" if rr else "全屏"
            self.btn_region.setToolTip(f"投屏：{c_txt}\n录屏：{r_txt}\n点击可调整或恢复全屏")
        else:
            self.btn_region.setText("划区选择")
            self.btn_region.setStyleSheet("")
            self.btn_region.setToolTip("支持自由框选投屏区域或录屏区域（可分别设置或同时生效）")

    def _refresh_region_borders(self):
        cr = normalize_capture_region(self.cfg.get("cast_region"))
        rr = normalize_capture_region(self.cfg.get("record_region"))
        show_cast = bool(self.media.is_casting and not self._demo_student_ip and cr is not None)
        show_rec = bool((self.recorder.is_recording or self._rec_paused) and rr is not None)
        if show_cast and show_rec and cr == rr:
            # Same region for both cast & record -> show single clean red REC frame to avoid double border
            self._cast_region_border.hide()
            self._rec_region_border.show_region(rr, "#FF3B30")
            return
        if show_cast and cr is not None:
            self._cast_region_border.show_region(cr, "#007AFF")
        else:
            self._cast_region_border.hide()
        if show_rec and rr is not None:
            self._rec_region_border.show_region(rr, "#FF3B30")
        else:
            self._rec_region_border.hide()

    def _open_region_menu(self):
        cr = normalize_capture_region(self.cfg.get("cast_region"))
        rr = normalize_capture_region(self.cfg.get("record_region"))
        menu = QMenu(self)
        menu.setStyleSheet(APPLE_MENU_STYLE)
        act_both = menu.addAction("框选投屏与录屏区域...")
        act_cast = menu.addAction("仅框选投屏区域...")
        act_rec = menu.addAction("仅框选录屏区域...")
        act_clr_cast = act_clr_rec = act_clr_all = None
        if cr or rr:
            menu.addSeparator()
            if cr:
                act_clr_cast = menu.addAction(f"恢复全屏投屏（当前 {cr[2]}x{cr[3]}）")
            if rr:
                act_clr_rec = menu.addAction(f"恢复全屏录屏（当前 {rr[2]}x{rr[3]}）")
            if cr and rr:
                act_clr_all = menu.addAction("全部恢复全屏")
        chosen = menu.exec(self.btn_region.mapToGlobal(QPoint(0, self.btn_region.height() + 4)))
        if chosen is None:
            return
        if chosen == act_both:
            self._select_capture_region("both")
        elif chosen == act_cast:
            self._select_capture_region("cast")
        elif chosen == act_rec:
            self._select_capture_region("record")
        elif act_clr_cast is not None and chosen == act_clr_cast:
            self._clear_capture_region("cast")
        elif act_clr_rec is not None and chosen == act_clr_rec:
            self._clear_capture_region("record")
        elif act_clr_all is not None and chosen == act_clr_all:
            self._clear_capture_region("both")

    def _select_capture_region(self, target: str = "both"):
        title_map = {
            "both": "框选投屏与录屏区域",
            "cast": "框选投屏区域",
            "record": "框选录屏区域",
        }
        init_r = normalize_capture_region(
            self.cfg.get("record_region") if target == "record" else self.cfg.get("cast_region")
        )
        was_vis = self.isVisible()
        self._cast_region_border.hide()
        self._rec_region_border.hide()
        if was_vis:
            self.hide()
            QApplication.processEvents()
            time.sleep(0.08)
        try:
            ov = RegionSelectorOverlay(title_map.get(target, "框选区域"), initial_region=init_r)
            res = ov.exec()
            picked = ov.selected_region if res == QDialog.Accepted else None
        finally:
            if was_vis:
                self.show()
                self.raise_()
                self.activateWindow()
        if not picked:
            self._refresh_region_borders()
            return
        self._apply_capture_region(target, picked)

    def _apply_capture_region(self, target: str, region: list[int] | None):
        norm = normalize_capture_region(region) if region is not None else None
        if target in ("both", "cast"):
            self.cfg["cast_region"] = norm
        if target in ("both", "record"):
            self.cfg["record_region"] = norm
        save_config(self.cfg)
        self._refresh_region_btn()

        label_map = {"both": "投屏与录屏", "cast": "投屏", "record": "录屏"}
        if norm is not None:
            self._log(f"[划区选择] 已设置{label_map.get(target, '')}区域：{norm[2]}x{norm[3]} (坐标 {norm[0]},{norm[1]})")
        else:
            self._log(f"[划区选择] 已恢复{label_map.get(target, '')}为全屏模式。")

        # Hot-apply new cast region immediately if currently casting Teacher screen!
        if target in ("both", "cast") and self.media.is_casting and not self._demo_student_ip:
            self._sync_cfg_from_ui()
            try:
                self.media.start(self.cfg, cast=True, record=False)
                self._log("[划区选择] 正在投屏中，已实时热切换学生端画面范围。")
            except Exception as e:
                self._log(f"[警告] 热切换投屏区域失败：{e}")
        self._refresh_region_borders()
        self._refresh_status_bar()

    def _clear_capture_region(self, target: str = "both"):
        self._apply_capture_region(target, None)

    def _current_audio_mode_from_buttons(self) -> str:
        sys_on = bool(self.btn_cast_sys_audio.isChecked())
        mic_on = bool(self.btn_cast_mic_audio.isChecked())
        if sys_on and mic_on:
            return "both"
        if sys_on:
            return "loopback"
        if mic_on:
            return "mic"
        return "none"

    def _refresh_cast_audio_buttons(self):
        sys_on = bool(self.btn_cast_sys_audio.isChecked())
        mic_on = bool(self.btn_cast_mic_audio.isChecked())
        self.btn_cast_sys_audio.setText("电脑声音：开" if sys_on else "电脑声音：关")
        self.btn_cast_sys_audio.setStyleSheet(
            "QPushButton { background: #EBF5FF; color: #0066CC; border: 1px solid #99CCFF; border-radius: 7px; padding: 3px 9px; font-size: 12px; font-weight: 600; }"
            "QPushButton:hover { background: #D9ECFF; }"
            if sys_on
            else "QPushButton { background: #F2F2F7; color: #6E6E73; border: 1px solid #E5E5EA; border-radius: 7px; padding: 3px 9px; font-size: 12px; font-weight: 500; }"
            "QPushButton:hover { background: #E5E5EA; color: #1D1D1F; }"
        )
        self.btn_cast_mic_audio.setText("麦克风：开" if mic_on else "麦克风：关")
        self.btn_cast_mic_audio.setStyleSheet(
            "QPushButton { background: #EAF9EE; color: #188038; border: 1px solid #9CE0B0; border-radius: 7px; padding: 3px 9px; font-size: 12px; font-weight: 600; }"
            "QPushButton:hover { background: #D7F4DF; }"
            if mic_on
            else "QPushButton { background: #F2F2F7; color: #6E6E73; border: 1px solid #E5E5EA; border-radius: 7px; padding: 3px 9px; font-size: 12px; font-weight: 500; }"
            "QPushButton:hover { background: #E5E5EA; color: #1D1D1F; }"
        )

    def _sync_cfg_from_ui(self):
        self.cfg["audio_mode"] = self._current_audio_mode_from_buttons()
        idx_q = self.cmb_quality.currentIndex()
        hw_codec = "h264_videotoolbox" if IS_MAC else "h264_nvenc"
        mon_idx = self.cmb_monitor.currentData()
        mon_idx = int(mon_idx if mon_idx is not None else self.cmb_monitor.currentIndex())
        self.cfg["monitor_index"] = mon_idx
        screens = QGuiApplication.screens()
        primary = QGuiApplication.primaryScreen()
        if 0 <= mon_idx < len(screens):
            sc = screens[mon_idx]
            g = sc.geometry()
            self.cfg["monitor_rect"] = [g.x(), g.y(), g.width(), g.height()]
            self.cfg["monitor_is_primary"] = (sc == primary)
            need_1080p_scale = (g.width() > 1920 or g.height() > 1080)
        else:
            self.cfg["monitor_rect"] = None
            self.cfg["monitor_is_primary"] = True
            need_1080p_scale = False
        # Zero-copy GPU path on <=1080p displays (scale=""); on >1080p (e.g. 4K/2K) monitors,
        # scale cleanly to 1920:1080 for 1080p presets so output matches the selected 1080p label!
        s_1080 = "1920:1080" if need_1080p_scale else ""
        if idx_q == 0:
            self.cfg.update({"codec": hw_codec, "scale": s_1080, "bitrate": "8M", "maxrate": "9M", "bufsize": "500k"})
        elif idx_q == 1:
            self.cfg.update({"codec": hw_codec, "scale": s_1080, "bitrate": "12M", "maxrate": "13M", "bufsize": "800k"})
        elif idx_q == 2:
            self.cfg.update({"codec": hw_codec, "scale": s_1080, "bitrate": "16M", "maxrate": "18M", "bufsize": "1M"})
        elif idx_q == 3:
            self.cfg.update({"codec": hw_codec, "scale": s_1080, "bitrate": "24M", "maxrate": "26M", "bufsize": "1500k"})
        else:
            self.cfg.update({"codec": hw_codec, "scale": "1280:720", "bitrate": "5M", "maxrate": "6M", "bufsize": "300k"})
        self.cfg["force_fullscreen"] = self.chk_force_fs.isChecked()
        self.cfg["sync_record"] = self.chk_sync_rec.isChecked()
        self.cfg["cast_quality_idx"] = idx_q
        self.cfg["capture_region"] = normalize_capture_region(self.cfg.get("cast_region"))
        save_config(self.cfg)

    def _cast_excluded_identities(self, extra_ips: list[str] | None = None) -> tuple[list[str], list[str]]:
        """Collect all student IPs & MACs that MUST NEVER receive START_CAST (demo source + active remote control)
        to make hall-of-mirrors infinite recursion mathematically impossible!
        """
        ex_ips: set[str] = set()
        if self._demo_student_ip:
            ex_ips.add(self._demo_student_ip)
        for rip in list(self._open_remote_dialogs.keys()):
            if rip:
                ex_ips.add(rip)
        for eip in (extra_ips or []):
            if eip:
                ex_ips.add(eip)
        ex_macs: set[str] = set()
        for eip in ex_ips:
            card = self.cards.get(eip)
            if card is not None and getattr(card, "mac", ""):
                nm = normalize_mac(card.mac)
                if nm:
                    ex_macs.add(nm)
            sinfo = self.http_srv.students.get(eip)
            if isinstance(sinfo, dict) and sinfo.get("mac"):
                nm = normalize_mac(sinfo["mac"])
                if nm:
                    ex_macs.add(nm)
        return sorted(ex_ips), sorted(ex_macs)

    def _send_start_cast(
        self,
        targets: list[str],
        *,
        force_fullscreen: bool,
        with_audio: bool,
        repeat: int = 3,
        extra_exclude_ips: list[str] | None = None,
    ) -> list[str]:
        """Centralized anti-mirror START_CAST dispatcher: strips excluded students, attaches exclude_ips/exclude_macs,
        and explicitly sends STOP_CAST to any excluded student so mirror recursion can NEVER happen!
        """
        ex_ips, ex_macs = self._cast_excluded_identities(extra_ips=extra_exclude_ips)
        ex_set = set(ex_ips)
        if not targets or "ALL" in targets:
            if ex_set:
                # Expand ALL -> explicit online non-excluded list so even older students (pre-v7.28) never mirror!
                resolved = [ip for ip, c in self.cards.items() if c.online and ip not in ex_set]
            else:
                resolved = ["ALL"]
        else:
            resolved = [ip for ip in targets if ip not in ex_set]

        if ex_ips:
            self.ctrl_sender.send("STOP_CAST", list(ex_ips), repeat=2)
        if not resolved:
            return []
        self.ctrl_sender.send(
            "START_CAST",
            resolved,
            repeat=repeat,
            stream_url=self._get_stream_url(),
            wifi_stream_url=self._get_wifi_stream_url(),
            audio_url=(self._get_audio_url() if with_audio else ""),
            wifi_audio_url=(self._get_wifi_audio_url() if with_audio else ""),
            force_fullscreen=bool(force_fullscreen),
            with_audio=bool(with_audio),
            unlock_password=self.cfg.get("unlock_password", "admin"),
            exclude_ips=ex_ips,
            exclude_macs=ex_macs,
            demo_student_ip=self._demo_student_ip or "",
        )
        return resolved

    def _on_cast_audio_toggle(self, _checked: bool = False):
        self._refresh_cast_audio_buttons()
        new_mode = self._current_audio_mode_from_buttons()
        self.cfg["audio_mode"] = new_mode
        save_config(self.cfg)
        if self.media.is_casting and self._demo_student_ip is None:
            switched = self.media.set_live_cast_audio_mode(
                new_mode,
                loopback_device=self.cfg.get("loopback_device", ""),
                mic_device=self.cfg.get("mic_device", ""),
                mic_denoise=bool(self.cfg.get("mic_denoise_boost", True)),
            )
            if switched:
                desc = {
                    "both": "电脑声音开 + 麦克风开",
                    "loopback": "电脑声音开 · 麦克风关",
                    "mic": "电脑声音关 · 麦克风开",
                    "none": "已静音（电脑声音与麦克风均关）",
                }[new_mode]
                self._log(f"投屏音频已实时切换：{desc}（未中断画面）")

    def _on_force_fs_toggled(self, checked: bool):
        self.cfg["force_fullscreen"] = bool(checked)
        save_config(self.cfg)
        if self.media.is_casting and self._active_cast_targets:
            self._send_start_cast(
                list(self._active_cast_targets),
                force_fullscreen=bool(checked),
                with_audio=True,
                repeat=3,
            )
            mode_txt = "强制全屏防切屏" if checked else "自由小窗模式"
            self._log(f"已实时切换学生投屏窗口为：{mode_txt}")

    def _get_stream_url(self) -> str:
        return f"http://{self.cfg['teacher_ip']}:{self.cfg['http_port']}/live.ts"

    def _get_wifi_stream_url(self) -> str:
        return f"http://{self.cfg['teacher_ip']}:{self.cfg['http_port']}/live_wifi.ts"

    def _get_audio_url(self) -> str:
        return f"http://{self.cfg['teacher_ip']}:{self.cfg['http_port']}/live_audio.pcm"

    def _get_wifi_audio_url(self) -> str:
        return f"http://{self.cfg['teacher_ip']}:{self.cfg['http_port']}/live_audio_wifi.pcm"

    @staticmethod
    def _fmt_duration(total_sec: float) -> str:
        s = max(0, int(total_sec))
        h = s // 3600
        m = (s % 3600) // 60
        sec = s % 60
        return f"{h:02d}:{m:02d}:{sec:02d}"

    def _build_record_cfg(self) -> dict:
        """Build dedicated recording config honoring the user's configured recording monitor
        (either fixed record_monitor_index or saved default monitor_index), completely isolated from cast toggles.
        """
        rec_cfg = dict(self.cfg)
        rm = int(self.cfg.get("record_monitor_index", -1))
        mon_idx = rm if rm >= 0 else int(self.cfg.get("monitor_index", 0))
        screens = QGuiApplication.screens()
        primary = QGuiApplication.primaryScreen()
        if 0 <= mon_idx < len(screens):
            sc = screens[mon_idx]
            g = sc.geometry()
            rec_cfg["monitor_index"] = mon_idx
            rec_cfg["monitor_rect"] = [g.x(), g.y(), g.width(), g.height()]
            rec_cfg["monitor_is_primary"] = (sc == primary)
        else:
            rec_cfg["monitor_index"] = 0
            rec_cfg["monitor_rect"] = None
            rec_cfg["monitor_is_primary"] = True
        rec_cfg["capture_region"] = normalize_capture_region(self.cfg.get("record_region"))
        self._active_rec_mon_idx = int(rec_cfg["monitor_index"])
        return rec_cfg

    def _get_rec_elapsed_seconds(self) -> float:
        total = float(self._rec_paused_accum)
        if self._rec_start_mono is not None and not self._rec_paused:
            total += max(0.0, time.monotonic() - self._rec_start_mono)
        return total

    def _get_rec_elapsed_str(self) -> str:
        if self._rec_start_mono is not None or self._rec_paused or self._rec_paused_accum > 0:
            return self._fmt_duration(self._get_rec_elapsed_seconds())
        rs = self._last_rec_stat
        return rs["time"] if rs and rs.get("time") else "00:00:00"

    def _refresh_recording_ui(self):
        rec_active = self.recorder.is_recording or self._rec_paused
        if rec_active:
            dur_str = self._get_rec_elapsed_str()
            cur_bytes = self._rec_paused_bytes + (self.recorder.current_record_bytes if self.recorder.is_recording else 0)
            cur_mb = cur_bytes / (1024 * 1024)
            lim_mb = max(0, int(self.cfg.get("record_max_mb", 700)))
            seg_txt = f" · 第{self._rec_seg_index}段" if self._rec_seg_index > 1 else ""
            sz_txt = f" · {cur_mb:.1f}/{lim_mb} MB" if lim_mb > 0 else (f" · {cur_mb:.1f} MB" if cur_mb > 0 else "")
            self.rec_btn.setText(f"停止录屏 {dur_str}")
            self.rec_pause_btn.setVisible(True)
            self.rec_pause_btn.setText("继续录屏" if self._rec_paused else "暂停录屏")
            want_paused = "true" if self._rec_paused else "false"
            if self.lbl_rec_badge.property("paused") != want_paused:
                self.lbl_rec_badge.setProperty("paused", want_paused)
                self.lbl_rec_badge.style().unpolish(self.lbl_rec_badge)
                self.lbl_rec_badge.style().polish(self.lbl_rec_badge)
            prefix = "已暂停" if self._rec_paused else "REC"
            self.lbl_rec_badge.setText(f"{prefix} {dur_str}{seg_txt}{sz_txt}")
            self.lbl_rec_badge.setVisible(True)
            self._refresh_status_bar()
        else:
            if self.lbl_rec_badge.isVisible() or self.rec_pause_btn.isVisible():
                self.lbl_rec_badge.setVisible(False)
                self.rec_pause_btn.setVisible(False)
                self.rec_btn.setText("录屏")

    def _toggle_record_pause(self):
        if not self.recorder.is_recording and not self._rec_paused:
            return
        if not self._rec_paused:
            # Pause active recording: finalize current MP4 GOP cleanly without merging yet
            cur_part = self.recorder.current_record_path
            if self._rec_start_mono is not None:
                self._rec_paused_accum += max(0.0, time.monotonic() - self._rec_start_mono)
            self._rec_start_mono = None
            self._rec_paused = True
            self.recorder.stop(discard=False, finalize=False)
            act_part = recording_active_file(cur_part)
            if cur_part is not None and act_part is not None:
                try:
                    sz = act_part.stat().st_size
                except Exception:
                    sz = 0
                if sz >= 1024:
                    self._rec_paused_parts.append(cur_part)
                    self._rec_paused_bytes += sz
            self._last_rec_stat = {}
            self._update_media_buttons()
            self._refresh_recording_ui()
            self._refresh_status_bar()
            self._log(f"录屏已暂停（累计有效时长 {self._get_rec_elapsed_str()}），点击「继续录屏」可无缝续录。")
            return

        # Resume recording into a new part that will be merged losslessly with previous paused parts on Stop/Rotate
        try:
            rec_cfg = dict(self._active_rec_cfg or self._build_record_cfg())
            full_max_mb = max(0, int(self.cfg.get("record_max_mb", 700)))
            rec_cfg["_orig_record_max_mb"] = full_max_mb
            if full_max_mb > 0 and self._rec_paused_bytes > 0:
                used_mb = int(self._rec_paused_bytes / (1024 * 1024))
                rec_cfg["record_max_mb"] = max(50, full_max_mb - used_mb)
            else:
                rec_cfg["record_max_mb"] = full_max_mb
            self._rec_paused = False
            self.recorder.start(rec_cfg, cast=False, record=True)
            self._rec_start_mono = time.monotonic()
            self._update_media_buttons()
            self._refresh_recording_ui()
            self._refresh_status_bar()
            self._log(f"录屏已继续（累计时长 {self._get_rec_elapsed_str()}，显示器 #{self._active_rec_mon_idx}）。")
        except Exception as e:
            self._rec_paused = True
            self._update_media_buttons()
            self._refresh_recording_ui()
            QMessageBox.critical(self, "继续录屏失败", str(e))

    def _stop_recording_with_min_check(self, saved_prefix: str = "录屏已保存") -> None:
        """Stop active or paused recording; discard if active duration <= record_min_seconds, else losslessly merge paused parts."""
        cur_part = self.recorder.current_record_path if self.recorder.is_recording else None
        elapsed_sec = self._get_rec_elapsed_seconds() if (self._rec_start_mono is not None or self._rec_paused or self._rec_paused_accum > 0) else 999.0
        dur_str = self._get_rec_elapsed_str()
        min_sec = max(0, int(self.cfg.get("record_min_seconds", 15)))
        should_discard = (self._rec_seg_index <= 1 and min_sec > 0 and elapsed_sec <= min_sec)
        paused_parts = list(self._rec_paused_parts)
        was_recording = self.recorder.is_recording

        self._auto_started_rec = False
        self._rec_start_mono = None
        self._rec_paused = False
        self._rec_paused_accum = 0.0
        self._rec_paused_parts = []
        self._rec_paused_bytes = 0
        self._active_rec_cfg = None
        self._last_rec_stat = {}

        if should_discard:
            if was_recording:
                self.recorder.stop(discard=True, finalize=False)
            for p in paused_parts:
                for cand in (recording_staging_path(p), p):
                    try:
                        if cand.exists():
                            cand.unlink()
                    except Exception:
                        pass
            self._log(f"录屏有效时长仅 {elapsed_sec:.1f} 秒（不超过 {min_sec} 秒），已自动丢弃不保存。")
            return

        if paused_parts:
            if was_recording:
                self.recorder.stop(discard=False, finalize=False)
            all_parts = list(paused_parts)
            if cur_part is not None and cur_part not in all_parts and recording_active_file(cur_part) is not None:
                all_parts.append(cur_part)
            final_out = all_parts[0]
            spawn_concat_mp4(all_parts, final_out)
            self._log(f"{saved_prefix}（总时长 {dur_str}，已自动无损合并 {len(all_parts)} 个暂停分段）：{final_out}")
            if hasattr(self, "daily_archive"):
                self.daily_archive.record("recording", {"path": str(final_out), "filename": final_out.name, "duration_sec": round(elapsed_sec, 1)})
        else:
            self.recorder.stop(discard=False, finalize=True)
            self._log(f"{saved_prefix}（总时长 {dur_str}）：{cur_part}")
            if cur_part is not None and hasattr(self, "daily_archive"):
                self.daily_archive.record("recording", {"path": str(cur_part), "filename": cur_part.name, "duration_sec": round(elapsed_sec, 1)})

    def _toggle_cast(self):
        if self.media.is_casting:
            if self._demo_student_ip:
                d_ip = self._demo_student_ip
                self._demo_student_ip = None
                dlg = self._open_remote_dialogs.get(d_ip)
                if dlg is not None:
                    dlg.demo_casting = False
                    dlg.demo_btn.blockSignals(True)
                    dlg.demo_btn.setChecked(False)
                    dlg.demo_btn.setText("投屏给全班看 (30FPS)")
                    dlg.demo_btn.blockSignals(False)
            self._active_cast_targets = None
            self.media.stop()
            self.http_srv.close_all_ts_clients()
            self.http_srv.close_all_wifi_ts_clients()
            self.http_srv.close_all_pcm_clients()
            self.ctrl_sender.send("STOP_CAST", ["ALL"], repeat=3)
            keep_rec = bool(self.cfg.get("keep_record_on_cast_stop", True))
            rec_active = self.recorder.is_recording or self._rec_paused
            # Respect "关闭投屏时不关闭录屏": only auto-stop synced recording when user disabled keep_rec!
            if self._auto_started_rec and rec_active and not keep_rec:
                self._stop_recording_with_min_check("同步录屏已保存")
            elif rec_active:
                self._auto_started_rec = False
                state_txt = "已暂停中" if self._rec_paused else f"运行中，继续录制显示器 #{self._active_rec_mon_idx}"
                self._log(f"已停止 60FPS 高清投屏（录屏保持{state_txt}）。")
                self._update_media_buttons()
                self._refresh_status_bar()
                return
            self._update_media_buttons()
            self._refresh_status_bar()
            self._log("已停止 60FPS 高清投屏，全班学生端已自动收起。")
            return

        self._sync_cfg_from_ui()
        try:
            self.media.start(self.cfg, cast=True, record=False)
        except Exception as e:
            QMessageBox.critical(self, "启动失败", str(e))
            return

        rec_path = None
        if self.chk_sync_rec.isChecked() and not self.recorder.is_recording and not self._rec_paused:
            try:
                rec_cfg = self._build_record_cfg()
                self._rec_paused = False
                self._rec_paused_accum = 0.0
                self._rec_paused_parts = []
                self._rec_paused_bytes = 0
                self._active_rec_cfg = dict(rec_cfg)
                rec_path = self.recorder.start(rec_cfg, cast=False, record=True)
                self._auto_started_rec = True
                self._rec_start_mono = time.monotonic()
                self._rec_seg_index = 1
            except Exception as e:
                self._log(f"[警告] 同步录屏启动失败：{e}")

        # Always enable decoupled PCM channel on students (muted mode sends ~2.5KB/s keepalive)
        # so Teacher can toggle Computer Audio or Microphone ON/OFF instantaneously with ZERO video blink!
        aud_desc = {
            "both": "电脑声音+麦克风",
            "loopback": "电脑声音",
            "mic": "仅麦克风",
            "none": "初始静音(可随时开启)",
        }.get(str(self.cfg.get("audio_mode", "loopback")), "含声音")
        targets = self._get_targets()
        self._active_cast_targets = list(targets)
        self._active_lock_targets = None
        ex_ips, _ = self._cast_excluded_identities()
        self._send_start_cast(
            targets,
            force_fullscreen=self.cfg["force_fullscreen"],
            with_audio=True,
            repeat=3,
        )
        if ex_ips:
            self._log(f"已自动排除正在远程控制的学生（{', '.join(ex_ips)}），避免画面重复镜像。")
        self._update_media_buttons()
        self._refresh_recording_ui()
        cr_now = normalize_capture_region(self.cfg.get("cast_region"))
        rr_now = normalize_capture_region(self.cfg.get("record_region"))
        c_scope = f"划区 {cr_now[2]}x{cr_now[3]}" if cr_now else f"显示器 #{self.cfg.get('monitor_index', 0)}"
        r_scope = f"划区 {rr_now[2]}x{rr_now[3]}" if rr_now else f"显示器 #{self._active_rec_mon_idx}"
        extra = f" + 同步录屏({r_scope}, {rec_path.name})" if rec_path else ""
        mode = "强制全屏" if self.cfg["force_fullscreen"] else "小窗模式"
        enc_tag = f", 编码 {self.media.active_encoder}" if self.media.active_encoder else ""
        self._log(f"开始 60FPS 高清投屏 ({c_scope}, {mode}, {aud_desc}{enc_tag}){extra}")

    def _toggle_record(self):
        if self.recorder.is_recording or self._rec_paused:
            self._stop_recording_with_min_check("录屏已保存")
            self._update_media_buttons()
            self._refresh_recording_ui()
            self._refresh_status_bar()
            return
        self._sync_cfg_from_ui()
        try:
            rec_cfg = self._build_record_cfg()
            self._rec_paused = False
            self._rec_paused_accum = 0.0
            self._rec_paused_parts = []
            self._rec_paused_bytes = 0
            self._active_rec_cfg = dict(rec_cfg)
            rec_path = self.recorder.start(rec_cfg, cast=False, record=True)
            self._auto_started_rec = False
            self._rec_start_mono = time.monotonic()
            self._rec_seg_index = 1
            self._update_media_buttons()
            self._refresh_recording_ui()
            q_lbl = RECORD_QUALITY_PRESETS.get(self.cfg.get("record_quality", "1080p_hd"), {}).get("label", "")
            r_fps = int(self.cfg.get("record_fps", 60))
            ctx = "（投屏中同步录制，不中断学生画面）" if self.media.is_casting else ""
            enc_tag = f" · {self.recorder.active_encoder}" if self.recorder.active_encoder else ""
            rr_now = normalize_capture_region(self.cfg.get("record_region"))
            r_scope = f"划区 {rr_now[2]}x{rr_now[3]}" if rr_now else f"显示器 #{self._active_rec_mon_idx}"
            self._log(f"开始录屏{ctx} ({r_scope} · {r_fps} FPS · {q_lbl}{enc_tag})：{rec_path}")
        except Exception as e:
            QMessageBox.critical(self, "录屏启动失败", str(e))

    def _open_unified_settings(self):
        old_ch = self.channel
        dlg = UnifiedSettingsDialog(
            self.cfg,
            self.homework_dir,
            dict(self.http_srv.students),
            self._force_quit,
            self,
        )
        if dlg.exec() != QDialog.Accepted:
            return

        # Apply homework directory & MCP toggle
        if dlg.new_homework_dir != self.homework_dir:
            self.homework_dir = dlg.new_homework_dir
            self.http_srv.upload_dir = self.homework_dir
        self.http_srv.mcp_enabled = bool(self.cfg.get("mcp_enabled", True))
        if self.media.is_casting and self._demo_student_ip is None:
            self.media.set_live_cast_audio_mode(
                str(self.cfg.get("audio_mode", "loopback")),
                loopback_device=self.cfg.get("loopback_device", ""),
                mic_device=self.cfg.get("mic_device", ""),
                mic_denoise=bool(self.cfg.get("mic_denoise_boost", True)),
            )

        # Apply default monitor selection
        mon_idx = int(self.cfg.get("monitor_index", 0))
        if 0 <= mon_idx < self.cmb_monitor.count():
            self.cmb_monitor.setCurrentIndex(mon_idx)

        # Apply channel switch
        new_ch = int(self.cfg.get("channel", old_ch))
        if new_ch != old_ch:
            self._switch_channel(new_ch, sync_students=bool(dlg.sync_students_to_new_channel))
        else:
            q_lbl = RECORD_QUALITY_PRESETS.get(self.cfg.get("record_quality", "1080p_hd"), {}).get("label", "")
            r_fps = int(self.cfg.get("record_fps", 60))
            self._log(f"已保存系统设置 | 频道 {self.channel} | 录屏 {r_fps}FPS {q_lbl}")

    def _get_teacher_note(self, ip: str, raw_name: str) -> str:
        """Return ONLY the Teacher's private remark/alias for this student (NEVER exposed to students)."""
        aliases = self.cfg.get("student_aliases") or {}
        if raw_name and aliases.get(raw_name):
            return str(aliases[raw_name]).strip()
        if ip and aliases.get(ip):
            return str(aliases[ip]).strip()
        return ""

    def _get_student_note(self, ip: str, raw_name: str, mac: str = "", incoming_note: str | None = None) -> str:
        """Return ONLY the Student's own self-remark (visible to both Teacher and classmates)."""
        if incoming_note is not None:
            return str(incoming_note).strip()[:32]
        notes = self.cfg.get("student_self_notes") or {}
        nm = normalize_mac(mac) if mac else ""
        if nm and nm in notes:
            return str(notes.get(nm) or "").strip()
        if raw_name and raw_name in notes:
            return str(notes.get(raw_name) or "").strip()
        if ip and ip in notes:
            return str(notes.get(ip) or "").strip()
        cards_d = getattr(self, "cards", None)
        card = cards_d.get(ip) if (ip and isinstance(cards_d, dict)) else None
        if card is not None and isinstance(getattr(card, "student_note", None), str) and card.student_note:
            return str(card.student_note).strip()
        return ""

    def _save_student_self_note(self, ip: str, raw_name: str, mac: str, note: str) -> bool:
        """Persist a student's self-set device remark on Teacher PC; returns True if value changed."""
        clean = str(note or "").strip()[:32]
        notes = self.cfg.setdefault("student_self_notes", {})
        nm = normalize_mac(mac) if mac else ""
        keys = [k for k in (nm, raw_name, ip) if k]
        if not keys:
            return False
        prev = ""
        for k in keys:
            if k in notes:
                prev = str(notes.get(k) or "").strip()
                break
        changed = (clean != prev)
        for k in keys:
            if clean:
                notes[k] = clean
            else:
                notes.pop(k, None)
        if changed:
            save_config(self.cfg)
        return changed

    def _resolve_student_name(self, ip: str, raw_name: str) -> str:
        """Teacher-side display name: displays BOTH Teacher's remark and Student's self-remark when both exist."""
        t_note = self._get_teacher_note(ip, raw_name)
        s_note = self._get_student_note(ip, raw_name)
        if t_note and s_note and t_note != s_note:
            return f"{t_note}（自:{s_note}）"
        if t_note:
            return t_note
        if s_note:
            return s_note
        return raw_name or ip

    def _student_visible_name(self, ip: str, raw_name: str, mac: str = "", incoming_note: str | None = None) -> str:
        """Student-visible display name: ONLY Student's own self-remark or computer name — NEVER exposes Teacher's remark!"""
        s_note = TeacherMainWindow._get_student_note(self, ip, raw_name, mac=mac, incoming_note=incoming_note)
        return s_note or raw_name or ip

    def _rename_student(self, ip: str):
        card = self.cards.get(ip)
        if not card:
            return
        raw = card.raw_name
        t_cur = self._get_teacher_note(ip, raw)
        s_cur = self._get_student_note(ip, raw, mac=card.mac)
        new_name, ok = QInputDialog.getText(
            self,
            "重命名 / 备注学生机",
            f"为 {ip}（原计算机名：{raw}｜学生自设备注：{s_cur or '无'}）设置老师专属备注：\n"
            f"（老师备注仅教师端可见，不会暴露给学生；留空点确定可清除老师备注）",
            text=t_cur,
        )
        if not ok:
            return
        aliases = self.cfg.setdefault("student_aliases", {})
        clean = new_name.strip()
        if clean and clean != raw:
            aliases[raw] = clean
            aliases[ip] = clean
        else:
            aliases.pop(raw, None)
            aliases.pop(ip, None)
        save_config(self.cfg)
        info = self.http_srv.students.get(ip, {"ip": ip, "name": raw})
        disp = self._resolve_student_name(ip, raw)
        t_now = self._get_teacher_note(ip, raw)
        s_now = self._get_student_note(ip, raw, mac=card.mac)
        if card.online:
            card.update_info(info, display_name=disp, teacher_note=t_now, student_note=s_now)
        else:
            card.set_offline(display_name=disp, teacher_note=t_now, student_note=s_now)
        if self._group_dlg is not None and self._group_dlg.isVisible():
            self._group_dlg.refresh_from_state(initial_reveal=False)
        self._log(f"已更新学生 {ip} 老师备注：{disp}")

    def _clear_student_hand(self, ip: str):
        self.ctrl_sender.send("CLEAR_HAND", [ip], repeat=2)
        self._raised_hands.discard(ip)
        self._dismiss_hand_raise_popup(ip)
        card = self.cards.get(ip)
        if card and card.hand_raised:
            info = dict(self.http_srv.students.get(ip, {"ip": ip, "name": card.raw_name}))
            info["hand_raised"] = False
            info["hand_msg"] = ""
            card.update_info(info, display_name=card.student_name)
            self._relayout_cards()
            self._refresh_online_label()
            self._log(f"已应答并放下 {card.student_name} ({ip}) 的举手。")

    def _open_poll_dialog(self):
        if self._poll_dlg is not None and self._poll_dlg.isVisible():
            self._poll_dlg.total_students = max(1, len(self.cards))
            self._poll_dlg.raise_()
            self._poll_dlg.activateWindow()
            return

        def _launch(poll_id: str, question: str, options: list[str], multi: bool):
            targets = self._get_targets()
            online_cnt = max(1, sum(1 for c in self.cards.values() if c.online) or len(self.cards))
            if self._poll_dlg is not None:
                self._poll_dlg.total_students = online_cnt
            vote_url = f"http://{self.cfg['teacher_ip']}:{self.cfg['http_port']}/api/poll_vote"
            results_url = f"http://{self.cfg['teacher_ip']}:{self.cfg['http_port']}/api/poll_state?poll_id={urllib.parse.quote(poll_id)}"
            poll_state = self.http_srv.start_poll_state(poll_id, question, options, multi, online_cnt)
            self._last_poll_push_mono = time.monotonic()
            self.ctrl_sender.send(
                "START_POLL",
                targets,
                repeat=3,
                poll_id=poll_id,
                question=question,
                options=options,
                multi=multi,
                vote_url=vote_url,
                results_url=results_url,
                poll_state=poll_state,
            )
            scope = "全班" if targets == ["ALL"] else f"{len(targets)} 台学生"
            self._log(f"已向{scope}发起投票（实时结果全班可见）：{question}")
            if hasattr(self, "daily_archive"):
                self.daily_archive.record("poll", {"poll_id": poll_id, "scope": scope, "question": question, "options": list(options), "multi": bool(multi)})

        def _close(poll_id: str):
            final_state = self.http_srv.close_poll_state(poll_id)
            t_push = getattr(self, "_poll_push_timer", None)
            if t_push is not None and t_push.isActive():
                t_push.stop()
            self.ctrl_sender.send("CLOSE_POLL", ["ALL"], repeat=2, poll_id=poll_id, poll_state=final_state)
            self._log("已结束当前课堂投票（最终结果已同步给学生）。")
            if hasattr(self, "daily_archive") and self._poll_dlg is not None:
                try:
                    counts: dict[str, int] = {opt: 0 for opt in (self._poll_dlg.options_list or [])}
                    for _, (_, choices) in (self._poll_dlg.votes or {}).items():
                        for ci in choices:
                            if 0 <= ci < len(self._poll_dlg.options_list):
                                opt = self._poll_dlg.options_list[ci]
                                counts[opt] = counts.get(opt, 0) + 1
                    self.daily_archive.record(
                        "poll",
                        {
                            "poll_id": poll_id,
                            "question": self._poll_dlg.ed_q.text().strip() if hasattr(self._poll_dlg, "ed_q") else "",
                            "options": list(self._poll_dlg.options_list or []),
                            "results": counts,
                            "total_votes": len(self._poll_dlg.votes or {}),
                        },
                    )
                except Exception:
                    pass

        self._poll_dlg = PollDialog(
            _launch,
            _close,
            max(1, sum(1 for c in self.cards.values() if c.online) or len(self.cards)),
            self._resolve_student_name,
            self,
            cfg=self.cfg,
        )
        self._poll_dlg.show()

    def _broadcast_poll_update_now(self):
        st = self.http_srv.get_poll_state() if hasattr(self, "http_srv") and self.http_srv is not None else None
        if not st or not st.get("active") or not st.get("poll_id"):
            return
        self._last_poll_push_mono = time.monotonic()
        self.ctrl_sender.send(
            "POLL_UPDATE",
            ["ALL"],
            repeat=1,
            poll_id=st["poll_id"],
            poll_state={
                "poll_id": st["poll_id"],
                "counts": list(st.get("counts") or []),
                "total_votes": int(st.get("total_votes", 0)),
                "total_students": int(st.get("total_students", 1)),
                "closed": bool(st.get("closed", False)),
                "rev": int(st.get("rev", 0)),
            },
        )

    def _schedule_poll_update_broadcast(self):
        now = time.monotonic()
        last = float(getattr(self, "_last_poll_push_mono", 0.0) or 0.0)
        if now - last >= 0.12:
            self._broadcast_poll_update_now()
            return
        t_push = getattr(self, "_poll_push_timer", None)
        if t_push is None:
            t_push = QTimer(self)
            t_push.setSingleShot(True)
            t_push.setInterval(120)
            t_push.timeout.connect(self._broadcast_poll_update_now)
            self._poll_push_timer = t_push
        if not t_push.isActive():
            t_push.start()

    def _on_poll_vote(self, vote: dict):
        if self._poll_dlg is not None:
            self._poll_dlg.record_vote(vote)
        self._schedule_poll_update_broadcast()

    # ---- Classroom Timed Check-In & Zhima Attendance Extension Bridge (v7.43) ----
    def _persist_checkin_name_map(self, name_map: dict[str, str]):
        self.cfg["checkin_name_map"] = dict(name_map)
        save_config(self.cfg)

    def _collect_online_students_for_checkin(self) -> list[dict]:
        aliases = self.cfg.get("student_aliases") if isinstance(self.cfg.get("student_aliases"), dict) else {}
        out: list[dict] = []
        for k, card in list(self.cards.items()):
            if not card.online:
                continue
            ip = str(getattr(card, "ip", "") or "")
            mac = str(getattr(card, "mac", "") or "").upper()
            t_rem = str(
                getattr(card, "teacher_remark", "")
                or (aliases.get(mac) if mac else "")
                or aliases.get(ip)
                or ""
            ).strip()
            out.append(
                {
                    "ip": ip,
                    "mac": mac,
                    "name": str(getattr(card, "raw_name", "") or getattr(card, "student_name", "") or ip),
                    "teacher_remark": t_rem,
                    "student_note": str(getattr(card, "student_note", "") or "").strip(),
                }
            )
        return out

    def _lookup_student_info_for_checkin(self, ip: str, mac: str) -> dict:
        aliases = self.cfg.get("student_aliases") if isinstance(self.cfg.get("student_aliases"), dict) else {}
        mac_u = str(mac or "").strip().upper()
        ip_s = str(ip or "").strip()
        for card in list(self.cards.values()):
            c_mac = str(getattr(card, "mac", "") or "").upper()
            c_ip = str(getattr(card, "ip", "") or "")
            if (mac_u and c_mac == mac_u) or (ip_s and c_ip == ip_s):
                t_rem = str(
                    getattr(card, "teacher_remark", "")
                    or (aliases.get(c_mac) if c_mac else "")
                    or aliases.get(c_ip)
                    or ""
                ).strip()
                return {
                    "ip": c_ip or ip_s,
                    "mac": c_mac or mac_u,
                    "name": str(getattr(card, "raw_name", "") or getattr(card, "student_name", "") or ip_s),
                    "teacher_remark": t_rem,
                    "student_note": str(getattr(card, "student_note", "") or "").strip(),
                }
        known = self.cfg.get("known_students") if isinstance(self.cfg.get("known_students"), dict) else {}
        rec = known.get(mac_u) if mac_u else None
        if not isinstance(rec, dict) and ip_s:
            for r in known.values():
                if isinstance(r, dict) and str(r.get("ip") or "") == ip_s:
                    rec = r
                    break
        rec = rec if isinstance(rec, dict) else {}
        t_rem = str((aliases.get(mac_u) if mac_u else "") or aliases.get(ip_s) or "").strip()
        return {
            "ip": ip_s,
            "mac": mac_u,
            "name": str(rec.get("name") or ip_s),
            "teacher_remark": t_rem,
            "student_note": str(rec.get("student_note") or "").strip(),
        }

    def _handle_http_student_checkin(self, req: dict) -> dict:
        info = self._lookup_student_info_for_checkin(str(req.get("ip") or ""), str(req.get("mac") or ""))
        res = self.checkin_mgr.record_student_checkin(req, known_student_info=info)
        self.sig.checkin_updated.emit()
        return res

    def _handle_http_checkin_state(self, _req: dict) -> dict:
        return self.checkin_mgr.get_student_poll_state()

    def _handle_http_ext_checkin_bridge(self, req: dict) -> dict:
        res = self.checkin_mgr.handle_extension_bridge(req)
        self.sig.checkin_updated.emit()
        return res

    def _handle_http_ext_checkin_result(self, req: dict) -> dict:
        res = self.checkin_mgr.handle_extension_result(req)
        self.sig.checkin_ext_result.emit(res.get("result") or {})
        self.sig.checkin_updated.emit()
        return res

    def _handle_http_ext_trigger_checkin(self, req: dict) -> dict:
        if self.checkin_mgr.get_state_snapshot().get("active"):
            return {"ok": False, "error": "当前已有签到正在进行中", "session": self.checkin_mgr.get_state_snapshot()}
        dur = max(10, min(600, int(req.get("duration_sec") or self.cfg.get("checkin_duration_sec", DEFAULT_CHECKIN_DURATION_SEC))))
        un_st = str(req.get("unsigned_status") if "unsigned_status" in req else self.cfg.get("checkin_unsigned_status", DEFAULT_UNSIGNED_STATUS))
        auto_sync = bool(req.get("auto_sync", self.cfg.get("checkin_auto_sync", True)))
        auto_sub = bool(req.get("auto_submit", self.cfg.get("checkin_auto_submit", True)))
        snap = self.checkin_mgr.start_session(
            duration_sec=dur,
            unsigned_status=un_st,
            auto_sync=auto_sync,
            auto_submit=auto_sub,
        )
        self.sig.checkin_ext_trigger.emit(snap)
        return {"ok": True, "session": snap}

    def _on_checkin_options_changed(self, duration_sec: int, unsigned_status: str, auto_sync: bool, auto_submit: bool):
        self.cfg["checkin_duration_sec"] = int(duration_sec)
        self.cfg["checkin_unsigned_status"] = str(unsigned_status)
        self.cfg["checkin_auto_sync"] = bool(auto_sync)
        self.cfg["checkin_auto_submit"] = bool(auto_submit)
        save_config(self.cfg)

    def _broadcast_start_checkin(self, snap: dict):
        checkin_url = f"http://{self.cfg['teacher_ip']}:{self.cfg['http_port']}/api/student_checkin"
        self.ctrl_sender.send(
            "START_CHECKIN",
            ["ALL"],
            repeat=3,
            session_id=snap["session_id"],
            title=snap["title"],
            duration_sec=int(snap["duration_sec"]),
            remaining_sec=int(snap.get("remaining_sec") or snap["duration_sec"]),
            deadline_at=float(snap["deadline_at"]),
            checkin_url=checkin_url,
            roster_names=list(snap.get("roster_names") or []),
        )
        if not self._checkin_timer.isActive():
            self._checkin_timer.start()
        self._refresh_checkin_toolbar_btn()
        dur = int(snap["duration_sec"])
        dur_lbl = f"{dur // 60}分钟" if dur % 60 == 0 else f"{dur}秒"
        un_lbl = snap.get("unsigned_status") or "留空"
        sub_lbl = "自动提交智麻" if snap.get("auto_submit") else "不自动提交"
        self._log(f"已向全班发起课堂签到（限时 {dur_lbl} · 未签默认：{un_lbl} · {sub_lbl}）。")
        if hasattr(self, "daily_archive"):
            self.daily_archive.record(
                "checkin",
                {
                    "event": "start",
                    "session_id": snap["session_id"],
                    "duration_sec": dur,
                    "unsigned_status": un_lbl,
                    "auto_submit": bool(snap.get("auto_submit")),
                    "roster_total": int(snap.get("roster_total") or 0),
                },
            )

    def _start_checkin_session(self, duration_sec: int, unsigned_status: str, auto_sync: bool, auto_submit: bool):
        self._on_checkin_options_changed(duration_sec, unsigned_status, auto_sync, auto_submit)
        snap = self.checkin_mgr.start_session(
            duration_sec=duration_sec,
            unsigned_status=unsigned_status,
            auto_sync=auto_sync,
            auto_submit=auto_submit,
        )
        self._broadcast_start_checkin(snap)

    def _on_ext_trigger_checkin_ui(self, snap: dict):
        self._broadcast_start_checkin(snap)
        if self._checkin_dlg is not None and self._checkin_dlg.isVisible():
            self._checkin_dlg.refresh_ui()

    def _finish_checkin_session(self, force_submit: bool | None = None):
        if self._checkin_timer.isActive():
            self._checkin_timer.stop()
        res = self.checkin_mgr.finish_session(trigger_sync=True, force_submit=force_submit)
        snap = res["snapshot"]
        self.ctrl_sender.send("STOP_CHECKIN", ["ALL"], repeat=2, session_id=snap["session_id"])
        self._refresh_checkin_toolbar_btn()
        self._log(
            f"课堂签到已结束：共 {snap['signed_count']} 人完成签到。"
            + (f" {snap['last_sync_note']}" if snap.get("last_sync_note") else "")
        )
        if hasattr(self, "daily_archive"):
            self.daily_archive.record(
                "checkin",
                {
                    "event": "finish",
                    "session_id": snap["session_id"],
                    "signed_count": int(snap["signed_count"]),
                    "roster_total": int(snap["roster_total"]),
                    "stats": dict(snap.get("stats") or {}),
                },
            )
        if self._checkin_dlg is not None and self._checkin_dlg.isVisible():
            self._checkin_dlg.refresh_ui()

    def _manual_sync_zhima(self, auto_submit: bool):
        res = self.checkin_mgr.queue_zhima_sync(
            auto_submit=auto_submit,
            include_unsigned=True,
            force_submit=auto_submit,
            reason="manual_submit" if auto_submit else "manual_fill",
        )
        if res.get("note"):
            self._log(f"[智麻联动] {res['note']}")
        if self._checkin_dlg is not None and self._checkin_dlg.isVisible():
            self._checkin_dlg.refresh_ui()

    def _on_checkin_timer_tick(self):
        snap = self.checkin_mgr.get_state_snapshot()
        if not snap["active"]:
            if self._checkin_timer.isActive():
                self._checkin_timer.stop()
            self._refresh_checkin_toolbar_btn()
            return
        self._refresh_checkin_toolbar_btn()
        if snap["remaining_sec"] <= 0:
            self._finish_checkin_session()

    def _refresh_checkin_toolbar_btn(self):
        if not hasattr(self, "checkin_btn"):
            return
        snap = self.checkin_mgr.get_state_snapshot()
        if snap["active"]:
            rem = int(snap["remaining_sec"])
            self.checkin_btn.setText(f"签到中 {rem // 60:02d}:{rem % 60:02d} ({snap['signed_count']})")
        else:
            self.checkin_btn.setText("课堂签到")

    def _on_checkin_ui_updated(self):
        self._refresh_checkin_toolbar_btn()
        if self._checkin_dlg is not None and self._checkin_dlg.isVisible():
            self._checkin_dlg.refresh_ui()

    def _on_ext_checkin_result_ui(self, res: dict):
        msg = str(res.get("message") or "").strip()
        if msg:
            self._log(f"[智麻考勤] {msg}")

    def _open_checkin_dialog(self):
        if self._checkin_dlg is None:
            self._checkin_dlg = CheckInDialog(
                self.checkin_mgr,
                self._collect_online_students_for_checkin,
                self._start_checkin_session,
                self._finish_checkin_session,
                self._manual_sync_zhima,
                on_options_changed_cb=self._on_checkin_options_changed,
                cfg=self.cfg,
                parent=self,
            )
        self._checkin_dlg.refresh_ui()
        self._checkin_dlg.show()
        self._checkin_dlg.raise_()
        self._checkin_dlg.activateWindow()

    # ---- Temporary Homework Random Grouping (Auto-Shuffle + Student Wheel Draw, Persisted Across Restarts) ----
    def _get_active_group_session_id(self) -> str:
        with self._group_lock:
            st = self.cfg.get("active_grouping") or {}
            return str(st.get("session_id") or "") if st.get("active") else ""

    def _get_group_participants(self) -> list[tuple[str, str, str]]:
        """Return list of (stable_oid, ip, display_name) for currently online students.
        Only restricts to selected students when >= 2 online students are explicitly multi-selected
        (prevents single-clicking one card from accidentally excluding the rest of the class!).
        """
        online_sel = [k for k in self.selected_ips if k in self.cards and self.cards[k].online]
        keys = online_sel if len(online_sel) >= 2 else [k for k, c in self.cards.items() if c.online]
        out: list[tuple[str, str, str]] = []
        for k in keys:
            c = self.cards[k]
            out.append((self._card_order_id(c), c.ip, c.student_name))
        return out

    def _group_members_names(self, st: dict, group_idx: int, for_students: bool = False) -> list[str]:
        assignments = st.get("assignments") or {}
        meta = st.get("student_meta") or {}
        if for_students:
            online_map = {
                self._card_order_id(c): self._student_visible_name(c.ip, c.raw_name, mac=c.mac)
                for c in self.cards.values()
            }
        else:
            online_map = {self._card_order_id(c): c.student_name for c in self.cards.values()}
        mems = []
        for oid, gi in assignments.items():
            if int(gi) == int(group_idx):
                if oid in online_map:
                    mems.append(online_map[oid])
                else:
                    rec = meta.get(oid) or {}
                    if for_students:
                        mems.append(str(rec.get("student_name") or rec.get("raw_name") or oid))
                    else:
                        mems.append(str(rec.get("name") or rec.get("student_name") or oid))
        return mems

    def _refresh_group_ui(self):
        with self._group_lock:
            st = dict(self.cfg.get("active_grouping") or {})
        active = bool(st.get("active"))
        mode = str(st.get("mode") or "teacher_auto")
        gnames = list(st.get("group_names") or [])
        assignments = dict(st.get("assignments") or {})
        if mode == "free_team":
            formed = len({int(g) for g in assignments.values()})
            btn_lbl = f"自由组队 ({formed}组)" if formed > 0 else "自由组队中"
        else:
            gcount = max(2, int(st.get("group_count", len(gnames) or 4)))
            btn_lbl = f"分组中 ({gcount}组)"

        act_grp = getattr(self, "act_group", None)
        if act_grp is not None:
            act_grp.setText(f"随机分组 ({btn_lbl})" if active else "随机分组")
        grp_btn = getattr(self, "group_btn", None)
        if grp_btn is not None:
            if active:
                grp_btn.setText(btn_lbl)
                grp_btn.setStyleSheet(
                    "QPushButton { background: #EAF3FF; color: #007AFF; border: 1px solid #007AFF; font-weight: 600; }"
                    "QPushButton:hover { background: #D9EBFF; }"
                )
            else:
                grp_btn.setText("随机分组")
                grp_btn.setStyleSheet("")
        self._refresh_more_tools_badge()

        for card in self.cards.values():
            if not active:
                card.set_group_badge("", "")
                continue
            oid = self._card_order_id(card)
            if oid in assignments:
                gi = int(assignments[oid])
                gn = gnames[gi] if 0 <= gi < len(gnames) else f"第 {gi + 1} 组"
                col = GROUP_PALETTE[gi % len(GROUP_PALETTE)]
                card.set_group_badge(gn, col)
            else:
                card.set_group_badge("", "")

    def _open_grouping_dialog(self):
        if self._group_dlg is not None and self._group_dlg.isVisible():
            self._group_dlg.refresh_from_state()
            self._group_dlg.raise_()
            self._group_dlg.activateWindow()
            return
        dlg = GroupingDialog(
            get_state=lambda: dict(self.cfg.get("active_grouping") or {}),
            get_participants=self._get_group_participants,
            on_auto_group=self._perform_auto_grouping,
            on_start_student_draw=self._start_student_draw_grouping,
            on_start_free_team=self._start_free_team_grouping,
            on_fill_remaining=self._fill_remaining_group_students,
            on_disband=self._disband_grouping,
            parent=self,
        )
        self._group_dlg = dlg
        dlg.show()

    def _make_student_meta_entry(self, ip: str, disp: str) -> dict:
        cards_d = getattr(self, "cards", None)
        card = cards_d.get(ip) if isinstance(cards_d, dict) else None
        raw = str(card.raw_name) if (card is not None and isinstance(getattr(card, "raw_name", None), str)) else str(disp)
        mac = str(card.mac) if (card is not None and isinstance(getattr(card, "mac", None), str)) else ""
        stu_vis = str(TeacherMainWindow._student_visible_name(self, ip, raw, mac=mac))
        return {"ip": str(ip), "name": str(disp), "student_name": stu_vis, "raw_name": raw}

    def _perform_auto_grouping(self, group_count: int, group_names: list[str]) -> dict:
        parts = self._get_group_participants()
        if not parts:
            return {}
        n = max(2, min(12, int(group_count)))
        names = [group_names[i] if i < len(group_names) else f"第 {i + 1} 组" for i in range(n)]
        colors = [GROUP_PALETTE[i % len(GROUP_PALETTE)] for i in range(n)]
        shuffled = list(parts)
        random.SystemRandom().shuffle(shuffled)

        assignments: dict[str, int] = {}
        meta: dict[str, dict] = {}
        for idx, (oid, ip, disp) in enumerate(shuffled):
            gi = idx % n
            assignments[oid] = gi
            meta[oid] = TeacherMainWindow._make_student_meta_entry(self, ip, disp)

        sid = uuid.uuid4().hex[:10]
        state = {
            "active": True,
            "session_id": sid,
            "mode": "teacher_auto",
            "group_count": n,
            "group_names": names,
            "assignments": assignments,
            "student_meta": meta,
            "created_ts": time.time(),
        }
        with self._group_lock:
            self.cfg["active_grouping"] = state
            save_config(self.cfg)
            self._group_synced_ips = {ip for _oid, ip, _d in shuffled}

        self._refresh_group_ui()
        # Push reveal animation with group assignment & teammate list to every assigned student!
        for oid, ip, _disp in shuffled:
            gi = assignments[oid]
            self.ctrl_sender.send(
                "GROUP_ASSIGNED",
                [ip],
                repeat=3,
                session_id=sid,
                group_index=gi,
                group_name=names[gi],
                group_color=colors[gi],
                group_names=names,
                group_colors=colors,
                members=self._group_members_names(state, gi, for_students=True),
                animate=True,
            )
        self._log(f"[随机分组] 已一键自动分成 {n} 组（共 {len(shuffled)} 名学生，状态已保存）")
        return state

    def _start_student_draw_grouping(self, group_count: int, group_names: list[str]) -> dict:
        parts = self._get_group_participants()
        if not parts:
            return {}
        n = max(2, min(12, int(group_count)))
        names = [group_names[i] if i < len(group_names) else f"第 {i + 1} 组" for i in range(n)]
        colors = [GROUP_PALETTE[i % len(GROUP_PALETTE)] for i in range(n)]
        sid = uuid.uuid4().hex[:10]
        state = {
            "active": True,
            "session_id": sid,
            "mode": "student_draw",
            "group_count": n,
            "group_names": names,
            "assignments": {},
            "student_meta": {oid: TeacherMainWindow._make_student_meta_entry(self, ip, disp) for oid, ip, disp in parts},
            "created_ts": time.time(),
        }
        with self._group_lock:
            self.cfg["active_grouping"] = state
            save_config(self.cfg)
            self._group_synced_ips = {ip for _oid, ip, _d in parts}

        self._refresh_group_ui()
        draw_url = f"http://{self.cfg['teacher_ip']}:{self.cfg['http_port']}/api/group_draw"
        target_ips = [ip for _oid, ip, _d in parts]
        self.ctrl_sender.send(
            "GROUP_DRAW_OPEN",
            target_ips,
            repeat=3,
            session_id=sid,
            group_names=names,
            group_colors=colors,
            draw_url=draw_url,
        )
        self._log(f"[随机分组] 已向 {len(target_ips)} 台学生机发起转盘抽组（共 {n} 组，等待学生点击抽签）")
        return state

    def _fill_remaining_group_students(self) -> dict:
        parts = self._get_group_participants()
        newly_assigned: list[tuple[str, str, int]] = []
        with self._group_lock:
            st = self.cfg.get("active_grouping") or {}
            if not st.get("active"):
                return {}
            n = max(2, int(st.get("group_count", 4)))
            names = list(st.get("group_names") or [f"第 {i + 1} 组" for i in range(n)])
            colors = [GROUP_PALETTE[i % len(GROUP_PALETTE)] for i in range(n)]
            assignments = st.setdefault("assignments", {})
            meta = st.setdefault("student_meta", {})
            rng = random.SystemRandom()
            undrawn = [(oid, ip, disp) for oid, ip, disp in parts if oid not in assignments]
            rng.shuffle(undrawn)
            for oid, ip, disp in undrawn:
                counts = [sum(1 for g in assignments.values() if int(g) == i) for i in range(n)]
                min_c = min(counts)
                eligible = [i for i in range(n) if counts[i] == min_c]
                gi = rng.choice(eligible)
                assignments[oid] = gi
                meta[oid] = TeacherMainWindow._make_student_meta_entry(self, ip, disp)
                newly_assigned.append((oid, ip, gi))
            if newly_assigned:
                save_config(self.cfg)
            sid = str(st.get("session_id") or "")
            st_copy = dict(st)

        self._refresh_group_ui()
        for _oid, ip, gi in newly_assigned:
            self.ctrl_sender.send(
                "GROUP_ASSIGNED",
                [ip],
                repeat=3,
                session_id=sid,
                group_index=gi,
                group_name=names[gi],
                group_color=colors[gi],
                group_names=names,
                group_colors=colors,
                members=self._group_members_names(st_copy, gi, for_students=True),
                animate=True,
            )
        if newly_assigned:
            self._log(f"[随机分组] 已为 {len(newly_assigned)} 名未抽签学生自动补分进组。")
        return st_copy

    def _start_free_team_grouping(self, size_mode: str = "fixed", min_size: int = 2, max_size: int = 3) -> dict:
        """Teacher starts Student Free Teaming with either fixed size or custom min/max (max=0 means unlimited)."""
        parts = self._get_group_participants()
        if not parts:
            return {}
        clean_mode = "fixed" if size_mode == "fixed" else "custom"
        min_s = max(1, min(20, int(min_size or 2)))
        if clean_mode == "fixed":
            max_s = max(2, min(20, int(max_size or min_s)))
            min_s = max_s
        else:
            raw_max = int(max_size or 0)
            max_s = 0 if raw_max <= 0 else max(min_s, min(20, raw_max))
        sid = uuid.uuid4().hex[:10]
        state = {
            "active": True,
            "session_id": sid,
            "mode": "free_team",
            "group_count": 0,
            "group_names": [],
            "team_size_mode": clean_mode,
            "team_min_size": min_s,
            "team_max_size": max_s,
            "assignments": {},
            "student_meta": {oid: TeacherMainWindow._make_student_meta_entry(self, ip, disp) for oid, ip, disp in parts},
            "created_ts": time.time(),
        }
        with self._group_lock:
            self.cfg["active_grouping"] = state
            if hasattr(self, "_pending_team_invites"):
                self._pending_team_invites.clear()
            save_config(self.cfg)
            self._group_synced_ips = {ip for _oid, ip, _d in parts}

        self._refresh_group_ui()
        base = f"http://{self.cfg['teacher_ip']}:{self.cfg['http_port']}"
        target_ips = [ip for _oid, ip, _d in parts]
        self.ctrl_sender.send(
            "GROUP_FREE_TEAM_OPEN",
            target_ips,
            repeat=3,
            session_id=sid,
            team_size_mode=clean_mode,
            team_min_size=min_s,
            team_max_size=max_s,
            state_url=f"{base}/api/group_state",
            action_url=f"{base}/api/group_team_action",
            chat_url=f"{base}/api/group_chat",
            auto_popup=True,
        )
        rule_txt = f"固定每组 {max_s} 人" if clean_mode == "fixed" else (f"每组 {min_s}~{max_s} 人" if max_s > 0 else f"每组至少 {min_s} 人（人数不限）")
        self._log(f"[自由组队] 已向 {len(target_ips)} 台学生机发起自由组队（{rule_txt}）")
        return state

    def _disband_grouping(self):
        with self._group_lock:
            self.cfg["active_grouping"] = {"active": False}
            if hasattr(self, "_pending_team_invites"):
                self._pending_team_invites.clear()
            save_config(self.cfg)
            self._group_synced_ips.clear()
        self._refresh_group_ui()
        self.ctrl_sender.send("GROUP_DISBAND", ["ALL"], repeat=3)
        self._log("[随机分组] 已解除临时分组，全班学生端已同步恢复自由状态。")

    def _online_student_directory(self, for_students: bool = False) -> dict[str, tuple[str, str]]:
        """Return mapping oid -> (ip, display_name) for online students.
        When for_students=True, ONLY returns student-visible names (student_note or hostname — NEVER teacher's remark!).
        """
        out: dict[str, tuple[str, str]] = {}
        try:
            for ip, card in list(self.cards.items()):
                if card.online:
                    nm = (
                        self._student_visible_name(card.ip, card.raw_name, mac=card.mac)
                        if for_students
                        else card.student_name
                    )
                    out[self._card_order_id(card)] = (card.ip, nm)
        except Exception:
            pass
        return out

    def _prune_invites_locked(self, sid: str) -> None:
        cutoff = time.time() - 300.0
        self._pending_team_invites = [
            inv for inv in self._pending_team_invites
            if inv.get("session_id") == sid and float(inv.get("ts", 0.0)) >= cutoff
        ]

    def _class_chat_quota_locked(self, oid: str, now: float | None = None) -> dict:
        t = time.time() if now is None else float(now)
        times = [x for x in self._class_chat_send_times.get(oid, []) if (t - x) < CLASS_CHAT_WINDOW_SEC]
        self._class_chat_send_times[oid] = times
        used = len(times)
        base_rem = max(0, CLASS_CHAT_LIMIT_PER_MIN - used)
        bonus = max(0, int(self._class_chat_bonus.get(oid, 0)))
        wait_sec = 0
        if base_rem == 0 and bonus == 0 and times:
            wait_sec = max(1, int(math.ceil(CLASS_CHAT_WINDOW_SEC - (t - times[0]))))
        return {
            "limit": CLASS_CHAT_LIMIT_PER_MIN,
            "window_sec": int(CLASS_CHAT_WINDOW_SEC),
            "used_in_window": used,
            "bonus": bonus,
            "remaining": base_rem + bonus,
            "wait_seconds": wait_sec,
            "pending_apply": oid in self._class_chat_requests,
        }

    def _build_group_state_payload_locked(self, my_oid: str = "") -> dict:
        ccs = getattr(self, "class_chat_store", None)
        class_msgs = ccs.get_messages("class_public") if isinstance(ccs, ChatHistoryStore) else []
        class_quota = (
            self._class_chat_quota_locked(my_oid)
            if (my_oid and isinstance(getattr(self, "_class_chat_send_times", None), dict))
            else {
                "limit": CLASS_CHAT_LIMIT_PER_MIN,
                "window_sec": int(CLASS_CHAT_WINDOW_SEC),
                "used_in_window": 0,
                "bonus": 0,
                "remaining": CLASS_CHAT_LIMIT_PER_MIN,
                "wait_seconds": 0,
                "pending_apply": False,
            }
        )
        st = self.cfg.get("active_grouping") or {}
        active = bool(st.get("active"))
        online_dir = self._online_student_directory(for_students=True)
        if not active:
            all_online_idle = [
                {"oid": oid, "name": disp, "online": True}
                for oid, (_ip, disp) in online_dir.items()
                if oid != my_oid
            ]
            all_online_idle.sort(key=lambda x: str(x.get("name") or "").lower())
            return {
                "ok": True,
                "active": False,
                "my_oid": my_oid,
                "all_online": all_online_idle,
                "class_chat_messages": class_msgs,
                "class_chat_quota": class_quota,
            }

        sid = str(st.get("session_id") or "")
        mode = str(st.get("mode") or "teacher_auto")
        gnames = list(st.get("group_names") or [])
        assignments: dict[str, int] = dict(st.get("assignments") or {})
        meta: dict[str, dict] = dict(st.get("student_meta") or {})
        self._prune_invites_locked(sid)

        if mode == "free_team":
            max_idx = max([int(g) for g in assignments.values()], default=-1)
            gcount = max(len(gnames), max_idx + 1)
        else:
            gcount = max(2, int(st.get("group_count", len(gnames) or 4)))
        while len(gnames) < gcount:
            gnames.append(f"第 {len(gnames) + 1} 组")

        buckets: list[list[dict]] = [[] for _ in range(gcount)]
        for oid, gi_raw in assignments.items():
            gi = int(gi_raw)
            if 0 <= gi < gcount:
                if oid in online_dir:
                    _ip, disp = online_dir[oid]
                    buckets[gi].append({"oid": oid, "name": disp, "online": True})
                else:
                    rec = meta.get(oid) or {}
                    saved_nm = str(rec.get("student_name") or rec.get("raw_name") or oid)
                    buckets[gi].append({"oid": oid, "name": saved_nm, "online": False})

        groups_out: list[dict] = []
        for gi in range(gcount):
            mems = buckets[gi]
            if mode == "free_team" and not mems:
                continue
            groups_out.append({
                "index": gi,
                "name": gnames[gi],
                "color": GROUP_PALETTE[gi % len(GROUP_PALETTE)],
                "members": mems,
            })

        ungrouped_out: list[dict] = []
        for oid, (_ip, disp) in online_dir.items():
            if oid not in assignments:
                ungrouped_out.append({"oid": oid, "name": disp, "online": True})

        my_gi = int(assignments[my_oid]) if (my_oid and my_oid in assignments) else -1
        my_gname = gnames[my_gi] if 0 <= my_gi < len(gnames) else ""
        my_members = [m["name"] for m in buckets[my_gi]] if 0 <= my_gi < len(buckets) else []

        inc_invites = []
        out_invites = []
        if my_oid:
            for inv in self._pending_team_invites:
                if inv.get("to_oid") == my_oid:
                    from_oid = str(inv.get("from_oid") or "")
                    from_gi = int(assignments[from_oid]) if from_oid in assignments else -1
                    from_gn = gnames[from_gi] if 0 <= from_gi < len(gnames) else ""
                    inc_invites.append({
                        "invite_id": inv["invite_id"],
                        "from_oid": from_oid,
                        "from_name": str(inv.get("from_name") or from_oid),
                        "from_group_name": from_gn,
                        "ts": float(inv.get("ts") or 0.0),
                    })
                elif inv.get("from_oid") == my_oid:
                    out_invites.append({
                        "invite_id": inv["invite_id"],
                        "to_oid": str(inv.get("to_oid") or ""),
                        "to_name": str(inv.get("to_name") or ""),
                        "ts": float(inv.get("ts") or 0.0),
                    })

        chat_msgs = []
        if my_gi >= 0:
            chat_msgs = self.group_chat_store.get_messages(f"grp:{sid}:{my_gi}")

        my_teammates: list[dict] = []
        if 0 <= my_gi < len(buckets):
            for m in buckets[my_gi]:
                if str(m.get("oid") or "") != my_oid:
                    my_teammates.append({
                        "oid": str(m["oid"]),
                        "name": str(m["name"]),
                        "online": bool(m.get("online", True)),
                    })

        all_online: list[dict] = []
        for oid, (_ip, disp) in online_dir.items():
            if oid != my_oid:
                all_online.append({"oid": oid, "name": disp, "online": True})
        all_online.sort(key=lambda x: str(x.get("name") or "").lower())

        # Collect all 24h 1-on-1 DM threads involving my_oid
        dm_threads: dict[str, list[dict]] = {}
        if my_oid:
            candidate_peers: set[str] = {m["oid"] for m in my_teammates} | {u["oid"] for u in all_online}
            for pk in self.group_chat_store.all_peers():
                if pk.startswith("dm:") and "|" in pk:
                    pair = pk[3:].split("|", 1)
                    if my_oid == pair[0] and pair[1]:
                        candidate_peers.add(pair[1])
                    elif my_oid == pair[1] and pair[0]:
                        candidate_peers.add(pair[0])
            for p_oid in candidate_peers:
                if not p_oid or p_oid == my_oid:
                    continue
                a, b = sorted((my_oid, p_oid))
                d_msgs = self.group_chat_store.get_messages(f"dm:{a}|{b}")
                if d_msgs:
                    dm_threads[p_oid] = d_msgs

        return {
            "ok": True,
            "active": True,
            "session_id": sid,
            "mode": mode,
            "team_size_mode": str(st.get("team_size_mode") or "fixed"),
            "team_min_size": int(st.get("team_min_size", 2)),
            "team_max_size": int(st.get("team_max_size", 0)),
            "my_oid": my_oid,
            "my_group_index": my_gi,
            "my_group_name": my_gname,
            "my_members": my_members,
            "my_teammates": my_teammates,
            "all_online": all_online,
            "groups": groups_out,
            "ungrouped": ungrouped_out,
            "incoming_invites": inc_invites,
            "outgoing_invites": out_invites,
            "chat_messages": chat_msgs,
            "dm_threads": dm_threads,
            "class_chat_messages": class_msgs,
            "class_chat_quota": class_quota,
        }

    def _resolve_req_card_and_oid(self, req: dict) -> tuple[str, str, str, str]:
        """Resolve canonical (oid, canonical_ip, raw_name, mac) for any student HTTP request,
        matching client_ip, reported ip, mac, OR raw_name against live Teacher cards so multi-NIC / empty-MAC
        students ALWAYS get the exact same OID as _online_student_directory()!
        """
        rep_ip = str(req.get("ip") or "").strip()
        cli_ip = str(req.get("client_ip") or "").strip()
        raw_name = str(req.get("name") or "").strip()
        mac = normalize_mac(str(req.get("mac") or ""))

        card = None
        cards_d = getattr(self, "cards", None)
        if isinstance(cards_d, dict):
            if cli_ip and cli_ip in cards_d:
                card = cards_d[cli_ip]
            elif rep_ip and rep_ip in cards_d:
                card = cards_d[rep_ip]
            else:
                # Fallback match by MAC or raw hostname among online cards first, then all cards
                all_cards = list(cards_d.values())
                for pool in ([c for c in all_cards if getattr(c, "online", False)], all_cards):
                    if mac:
                        for c in pool:
                            if getattr(c, "mac", "") and normalize_mac(c.mac) == mac:
                                card = c
                                break
                    if card is None and raw_name:
                        for c in pool:
                            if getattr(c, "raw_name", "") == raw_name:
                                card = c
                                break
                    if card is not None:
                        break

        if card is not None:
            canon_ip = str(card.ip or cli_ip or rep_ip)
            canon_raw = str(card.raw_name or raw_name or canon_ip)
            canon_mac = normalize_mac(str(card.mac or mac))
            oid = self._card_order_id(card)
            return oid, canon_ip, canon_raw, canon_mac

        canon_ip = cli_ip or rep_ip
        canon_raw = raw_name or canon_ip
        oid = self._student_peer_key(canon_ip, mac=mac, raw_name=canon_raw)
        return oid, canon_ip, canon_raw, mac

    def _handle_http_group_state(self, req: dict) -> dict:
        my_oid, ip, raw_name, mac = TeacherMainWindow._resolve_req_card_and_oid(self, req)
        with self._group_lock:
            if "student_note" in req:
                self._save_student_self_note(ip, raw_name, mac, str(req.get("student_note") or ""))
            return self._build_group_state_payload_locked(my_oid=my_oid)

    def _handle_http_group_team_action(self, req: dict) -> dict:
        """Atomic thread-safe Free Teaming workflow: invite (with automatic mutual-selection match!), respond, leave."""
        my_oid, ip, raw_name, mac = TeacherMainWindow._resolve_req_card_and_oid(self, req)
        cli_ip = str(req.get("client_ip") or ip).strip()
        rep_ip = str(req.get("ip") or ip).strip()
        action = str(req.get("action") or "").strip().lower()

        notify_cmds: list[tuple[str, list[str], dict]] = []
        emit_event: dict | None = None

        with self._group_lock:
            if "student_note" in req:
                self._save_student_self_note(ip, raw_name, mac, str(req.get("student_note") or ""))
            # Student-visible name (NEVER leaks teacher's private remark to classmates!)
            my_name = self._student_visible_name(ip, raw_name, mac=mac)
            my_teacher_name = self._resolve_student_name(ip, raw_name)

            st = self.cfg.get("active_grouping") or {}
            if not st.get("active"):
                return {"ok": False, "error": "老师尚未开启分组或分组已解除"}
            if str(st.get("mode") or "") != "free_team":
                return {"ok": False, "error": "当前不是自由组队模式"}

            sid = str(st.get("session_id") or "")
            max_size = int(st.get("team_max_size", 0))
            assignments: dict[str, int] = st.setdefault("assignments", {})
            gnames: list[str] = st.setdefault("group_names", [])
            meta: dict[str, dict] = st.setdefault("student_meta", {})
            meta[my_oid] = {"ip": ip, "name": my_teacher_name, "student_name": my_name, "raw_name": raw_name}
            online_dir = self._online_student_directory(for_students=True)
            self._prune_invites_locked(sid)

            def _group_members_oids(gi: int) -> list[str]:
                return [o for o, idx in assignments.items() if int(idx) == gi]

            def _resolve_oid_ip_name(oid: str) -> tuple[str, str]:
                if oid in online_dir:
                    return online_dir[oid]
                m = meta.get(oid) or {}
                return str(m.get("ip") or ""), str(m.get("student_name") or m.get("raw_name") or oid)

            def _complete_pair_locked(peer_oid: str, peer_ip: str, peer_name: str) -> dict:
                nonlocal emit_event
                peer_gi = int(assignments[peer_oid]) if peer_oid in assignments else -1
                cur_my_gi = int(assignments[my_oid]) if my_oid in assignments else -1
                if peer_gi >= 0 and cur_my_gi >= 0:
                    if peer_gi == cur_my_gi:
                        target_gi = peer_gi
                    else:
                        return {"ok": False, "error": "双方已各自加入不同小组，无法合并"}
                elif peer_gi >= 0:
                    if max_size > 0 and len(_group_members_oids(peer_gi)) >= max_size:
                        return {"ok": False, "error": f"对方小组已满（上限 {max_size} 人）"}
                    target_gi = peer_gi
                    assignments[my_oid] = target_gi
                elif cur_my_gi >= 0:
                    if max_size > 0 and len(_group_members_oids(cur_my_gi)) >= max_size:
                        return {"ok": False, "error": f"你的小组已满（上限 {max_size} 人）"}
                    target_gi = cur_my_gi
                    assignments[peer_oid] = target_gi
                else:
                    used_gis = {int(g) for g in assignments.values()}
                    target_gi = 0
                    while target_gi in used_gis:
                        target_gi += 1
                    while len(gnames) <= target_gi:
                        gnames.append(f"第 {len(gnames) + 1} 组")
                    assignments[peer_oid] = target_gi
                    assignments[my_oid] = target_gi

                st["group_count"] = max(len(gnames), target_gi + 1)
                prev_fm = meta.get(peer_oid) or {}
                meta[peer_oid] = {
                    "ip": peer_ip,
                    "name": str(prev_fm.get("name") or peer_name),
                    "student_name": peer_name,
                    "raw_name": str(prev_fm.get("raw_name") or peer_name),
                }
                meta[my_oid] = {"ip": ip, "name": my_teacher_name, "student_name": my_name, "raw_name": raw_name}

                grp_mems_oids = _group_members_oids(target_gi)
                grp_full = (max_size > 0 and len(grp_mems_oids) >= max_size)
                cleaned_invs = []
                for x in self._pending_team_invites:
                    if x["from_oid"] in grp_mems_oids and x["to_oid"] in grp_mems_oids:
                        continue
                    if grp_full and (x["from_oid"] in grp_mems_oids or x["to_oid"] in grp_mems_oids):
                        continue
                    cleaned_invs.append(x)
                self._pending_team_invites = cleaned_invs
                save_config(self.cfg)

                gn = gnames[target_gi]
                col = GROUP_PALETTE[target_gi % len(GROUP_PALETTE)]
                mems_names = self._group_members_names(st, target_gi, for_students=True)
                for m_oid in grp_mems_oids:
                    m_ip, _m_nm = _resolve_oid_ip_name(m_oid)
                    if m_ip:
                        notify_cmds.append((
                            "GROUP_SYNC",
                            [m_ip],
                            {
                                "session_id": sid,
                                "group_index": target_gi,
                                "group_name": gn,
                                "group_color": col,
                                "members": mems_names,
                                "mode": "free_team",
                            },
                        ))
                if peer_ip:
                    notify_cmds.append((
                        "GROUP_TEAM_NOTICE",
                        [peer_ip],
                        {"session_id": sid, "text": f"组队成功！你和 {my_name} 已进入【{gn}】"},
                    ))
                notify_cmds.append(("GROUP_STATE_CHANGED", ["ALL"], {"session_id": sid}))
                emit_event = {
                    "event": "team_formed",
                    "log": f"[自由组队] {peer_name} 与 {my_name} 组队成功 ->【{gn}】({len(mems_names)}人)",
                    "group_index": target_gi,
                }
                return {
                    "ok": True,
                    "accepted": True,
                    "group_index": target_gi,
                    "group_name": gn,
                    "message": f"组队成功！你和 {peer_name} 已进入【{gn}】",
                    "state": self._build_group_state_payload_locked(my_oid=my_oid),
                }

            if action == "invite":
                target_oid = str(req.get("target_oid") or "").strip()
                if not target_oid or target_oid == my_oid:
                    return {"ok": False, "error": "请选择其他同学发起组队申请"}
                target_ip, target_name = _resolve_oid_ip_name(target_oid)
                if not target_ip:
                    return {"ok": False, "error": "对方当前不在线"}

                # Mutual selection! If target ALREADY invited me, immediately auto-accept and form team!
                reciprocal = next(
                    (x for x in self._pending_team_invites if x["from_oid"] == target_oid and (x["to_oid"] == my_oid or x.get("to_ip") in (ip, cli_ip, rep_ip))),
                    None,
                )
                if reciprocal is not None:
                    self._pending_team_invites = [x for x in self._pending_team_invites if x["invite_id"] != reciprocal["invite_id"]]
                    res = _complete_pair_locked(target_oid, target_ip, target_name)
                else:
                    my_gi = int(assignments[my_oid]) if my_oid in assignments else -1
                    tg_gi = int(assignments[target_oid]) if target_oid in assignments else -1
                    if my_gi >= 0 and my_gi == tg_gi:
                        return {"ok": False, "error": "你们已经在同一个小组里了"}
                    if my_gi >= 0 and tg_gi >= 0:
                        return {"ok": False, "error": "对方已有小组，请邀请未分组同学或先退出当前小组"}
                    if my_gi >= 0 and max_size > 0 and len(_group_members_oids(my_gi)) >= max_size:
                        return {"ok": False, "error": f"你们小组已满（上限 {max_size} 人）"}
                    if tg_gi >= 0 and max_size > 0 and len(_group_members_oids(tg_gi)) >= max_size:
                        return {"ok": False, "error": f"对方小组已满（上限 {max_size} 人）"}
                    if my_gi < 0 and tg_gi < 0 and max_size > 0 and max_size < 2:
                        return {"ok": False, "error": f"当前人数上限为 {max_size} 人"}

                    for inv in self._pending_team_invites:
                        if inv["from_oid"] == my_oid and inv["to_oid"] == target_oid:
                            return {
                                "ok": True,
                                "invite_id": inv["invite_id"],
                                "message": f"已向 {target_name} 发送过组队申请，等待对方确认",
                                "state": self._build_group_state_payload_locked(my_oid=my_oid),
                            }

                    inv_id = uuid.uuid4().hex[:10]
                    inv_obj = {
                        "invite_id": inv_id,
                        "session_id": sid,
                        "from_oid": my_oid,
                        "from_name": my_name,
                        "from_ip": ip,
                        "to_oid": target_oid,
                        "to_name": target_name,
                        "to_ip": target_ip,
                        "ts": time.time(),
                    }
                    self._pending_team_invites.append(inv_obj)
                    from_gname = gnames[my_gi] if 0 <= my_gi < len(gnames) else ""
                    notify_cmds.append((
                        "GROUP_TEAM_INVITE",
                        [target_ip],
                        {
                            "session_id": sid,
                            "invite_id": inv_id,
                            "from_oid": my_oid,
                            "from_name": my_name,
                            "from_group_name": from_gname,
                        },
                    ))
                    res = {
                        "ok": True,
                        "invite_id": inv_id,
                        "message": f"已向 {target_name} 发送组队申请，等待对方同意",
                        "state": self._build_group_state_payload_locked(my_oid=my_oid),
                    }

            elif action == "respond":
                invite_id = str(req.get("invite_id") or "").strip()
                accept = bool(req.get("accept", False))
                inv = next(
                    (
                        x for x in self._pending_team_invites
                        if x["invite_id"] == invite_id
                        and (x["to_oid"] == my_oid or x.get("to_ip") in (ip, cli_ip, rep_ip))
                    ),
                    None,
                )
                if inv is None:
                    return {"ok": False, "error": "该组队申请已失效或已处理"}
                self._pending_team_invites = [x for x in self._pending_team_invites if x["invite_id"] != invite_id]

                from_oid = str(inv["from_oid"])
                from_ip, from_name = _resolve_oid_ip_name(from_oid)
                if not accept:
                    if from_ip:
                        notify_cmds.append((
                            "GROUP_TEAM_NOTICE",
                            [from_ip],
                            {"session_id": sid, "text": f"{my_name} 婉拒了你的组队申请"},
                        ))
                    res = {
                        "ok": True,
                        "accepted": False,
                        "message": f"已婉拒 {from_name} 的组队申请",
                        "state": self._build_group_state_payload_locked(my_oid=my_oid),
                    }
                else:
                    res = _complete_pair_locked(from_oid, from_ip, from_name)

            elif action == "cancel_invite":
                target_oid = str(req.get("target_oid") or "").strip()
                invite_id = str(req.get("invite_id") or "").strip()
                before_n = len(self._pending_team_invites)
                self._pending_team_invites = [
                    x for x in self._pending_team_invites
                    if not (
                        x["from_oid"] == my_oid
                        and ((invite_id and x["invite_id"] == invite_id) or (target_oid and x["to_oid"] == target_oid))
                    )
                ]
                if len(self._pending_team_invites) != before_n:
                    notify_cmds.append(("GROUP_STATE_CHANGED", ["ALL"], {"session_id": sid}))
                res = {
                    "ok": True,
                    "message": "已撤回组队申请",
                    "state": self._build_group_state_payload_locked(my_oid=my_oid),
                }

            elif action == "leave":
                if my_oid not in assignments:
                    return {"ok": True, "state": self._build_group_state_payload_locked(my_oid=my_oid)}
                old_gi = int(assignments.pop(my_oid))
                save_config(self.cfg)
                gn = gnames[old_gi] if 0 <= old_gi < len(gnames) else f"第 {old_gi + 1} 组"
                col = GROUP_PALETTE[old_gi % len(GROUP_PALETTE)]
                # Sync remaining teammates + the student who left
                rem_oids = _group_members_oids(old_gi)
                rem_names = self._group_members_names(st, old_gi, for_students=True)
                for m_oid in rem_oids:
                    m_ip, _m_nm = _resolve_oid_ip_name(m_oid)
                    if m_ip:
                        notify_cmds.append((
                            "GROUP_SYNC",
                            [m_ip],
                            {
                                "session_id": sid,
                                "group_index": old_gi,
                                "group_name": gn,
                                "group_color": col,
                                "members": rem_names,
                                "mode": "free_team",
                            },
                        ))
                notify_cmds.append((
                    "GROUP_SYNC",
                    [ip],
                    {"session_id": sid, "group_index": -1, "group_name": "", "group_color": "", "members": [], "mode": "free_team"},
                ))
                notify_cmds.append(("GROUP_STATE_CHANGED", ["ALL"], {"session_id": sid}))
                emit_event = {"event": "team_left", "log": f"[自由组队] {my_name} 退出了【{gn}】", "group_index": old_gi}
                res = {"ok": True, "state": self._build_group_state_payload_locked(my_oid=my_oid)}
            else:
                return {"ok": False, "error": f"不支持的组队操作：{action}"}

        for cmd_name, targets, kwargs in notify_cmds:
            try:
                self.ctrl_sender.send(cmd_name, targets, repeat=2, **kwargs)
            except Exception:
                pass
        if emit_event is not None:
            self.sig.group_state_changed.emit(emit_event)
        return res

    def _handle_http_class_chat_apply(self, req: dict) -> dict:
        """Student applies to Teacher for extra class-chat send quota after hitting the 2/min limit."""
        my_oid, ip, raw_name, mac = TeacherMainWindow._resolve_req_card_and_oid(self, req)
        reason = str(req.get("reason") or "").strip()[:120]
        with self._group_lock:
            if "student_note" in req:
                self._save_student_self_note(ip, raw_name, mac, str(req.get("student_note") or ""))
            stu_name = self._student_visible_name(ip, raw_name, mac=mac)
            teacher_disp = self._resolve_student_name(ip, raw_name)
            req_obj = {
                "req_id": uuid.uuid4().hex[:10],
                "oid": my_oid,
                "ip": ip,
                "name": teacher_disp,
                "student_name": stu_name,
                "reason": reason,
                "ts": time.time(),
            }
            self._class_chat_requests[my_oid] = req_obj
            quota = self._class_chat_quota_locked(my_oid)
        if hasattr(self, "sig") and hasattr(self.sig, "class_chat_request_received"):
            self.sig.class_chat_request_received.emit(req_obj)
        return {"ok": True, "message": "已向老师提交申请，等待老师同意", "quota": quota}

    def _handle_http_group_chat(self, req: dict) -> dict:
        """Relay and persist class-wide chat (2/min student rate limit + approval), group chat & 1-on-1 DM."""
        chat_type = str(req.get("chat_type") or "group").strip().lower()
        if chat_type not in ("group", "dm", "class"):
            chat_type = "group"
        target_oid = str(req.get("target_oid") or "").strip()
        text = str(req.get("text") or "").strip()
        if len(text) > 1000:
            text = text[:1000]

        raw_att = req.get("attachment")
        attachment: dict | None = None
        if isinstance(raw_att, dict) and str(raw_att.get("file_id") or "").strip():
            fid = str(raw_att.get("file_id") or "").strip()
            fname = str(raw_att.get("filename") or "附件文件").strip() or "附件文件"
            fsize = int(raw_att.get("size") or 0)
            furl = str(raw_att.get("url") or f"/chat_file/{fid}").strip()
            attachment = {"file_id": fid, "filename": fname, "size": fsize, "url": furl}

        if not text and attachment is None:
            return {"ok": False, "error": "消息或附件不能为空"}

        my_oid, ip, raw_name, mac = TeacherMainWindow._resolve_req_card_and_oid(self, req)
        ts_val = float(req.get("ts") or time.time())
        msg_id = str(req.get("msg_id") or uuid.uuid4().hex[:12])

        # ---- Class-Wide Public Chat (works anytime, enforces 2/min student limit unless Teacher approved bonus) ----
        if chat_type == "class":
            now_t = time.time()
            with self._group_lock:
                if "student_note" in req:
                    self._save_student_self_note(ip, raw_name, mac, str(req.get("student_note") or ""))
                my_name = self._student_visible_name(ip, raw_name, mac=mac)
                teacher_disp = self._resolve_student_name(ip, raw_name)
                times = [x for x in self._class_chat_send_times.get(my_oid, []) if (now_t - x) < CLASS_CHAT_WINDOW_SEC]
                self._class_chat_send_times[my_oid] = times
                bonus = max(0, int(self._class_chat_bonus.get(my_oid, 0)))
                if len(times) < CLASS_CHAT_LIMIT_PER_MIN:
                    times.append(now_t)
                elif bonus > 0:
                    self._class_chat_bonus[my_oid] = bonus - 1
                else:
                    quota = self._class_chat_quota_locked(my_oid, now=now_t)
                    ws = int(quota.get("wait_seconds") or 1)
                    return {
                        "ok": False,
                        "rate_limited": True,
                        "wait_seconds": ws,
                        "quota": quota,
                        "error": f"1 分钟内最多发送 {CLASS_CHAT_LIMIT_PER_MIN} 条消息或文件，请向老师申请继续发送（或等待 {ws} 秒）。",
                    }
                entry = self.class_chat_store.append(
                    "class_public",
                    my_oid,
                    text,
                    ts=ts_val,
                    sender_name=my_name,
                    msg_id=msg_id,
                    attachment=attachment,
                )
                if hasattr(self, "daily_archive"):
                    att_path = ""
                    if attachment and attachment.get("file_id") and hasattr(self, "http_srv"):
                        cp = self.http_srv.get_chat_file_path(str(attachment["file_id"]))
                        if cp is not None:
                            att_path = str(cp)
                    self.daily_archive.record(
                        "class_chat",
                        {
                            "role": "student",
                            "sender": teacher_disp or my_name,
                            "text": text,
                            "filename": attachment["filename"] if attachment else "",
                            "size": int(attachment.get("size") or 0) if attachment else 0,
                            "file_id": attachment["file_id"] if attachment else "",
                            "path": att_path,
                        },
                        ts=ts_val,
                        event_id=msg_id,
                    )
                quota_after = self._class_chat_quota_locked(my_oid, now=now_t)

            teacher_entry = dict(entry)
            teacher_entry["teacher_display_name"] = teacher_disp
            if hasattr(self, "sig") and hasattr(self.sig, "class_chat_received"):
                self.sig.class_chat_received.emit(teacher_entry)

            cmd_kwargs = {
                "chat_type": "class",
                "sender_oid": my_oid,
                "sender_name": my_name,
                "text": text,
                "ts": ts_val,
                "msg_id": msg_id,
            }
            if attachment is not None:
                cmd_kwargs["attachment"] = attachment
            self.ctrl_sender.send("GROUP_CHAT_MSG", ["ALL"], repeat=2, **cmd_kwargs)
            return {
                "ok": True,
                "chat_type": "class",
                "message": entry,
                "quota": quota_after,
            }

        target_ips: list[str] = []
        gi = -1
        gn = ""
        with self._group_lock:
            if "student_note" in req:
                self._save_student_self_note(ip, raw_name, mac, str(req.get("student_note") or ""))
            # Student chat strictly uses student-visible self-remark (NEVER leaks teacher's remark!)
            my_name = self._student_visible_name(ip, raw_name, mac=mac)
            st = self.cfg.get("active_grouping") or {}
            if not st.get("active"):
                return {"ok": False, "error": "当前未开启分组"}
            sid = str(st.get("session_id") or "")
            assignments = st.get("assignments") or {}
            online_dir = self._online_student_directory(for_students=True)
            meta = st.get("student_meta") or {}

            if chat_type == "dm":
                if not target_oid or target_oid == my_oid:
                    return {"ok": False, "error": "请选择一位同学进行单聊"}
                a, b = sorted((my_oid, target_oid))
                entry = self.group_chat_store.append(
                    f"dm:{a}|{b}",
                    my_oid,
                    text,
                    ts=ts_val,
                    sender_name=my_name,
                    msg_id=msg_id,
                    attachment=attachment,
                )
                t_ip = online_dir[target_oid][0] if target_oid in online_dir else str((meta.get(target_oid) or {}).get("ip") or "")
                if t_ip and t_ip != ip:
                    target_ips.append(t_ip)
            else:
                if my_oid not in assignments:
                    return {"ok": False, "error": "请先加入小组后再使用小组群聊"}
                gi = int(assignments[my_oid])
                gnames = list(st.get("group_names") or [])
                gn = gnames[gi] if 0 <= gi < len(gnames) else f"第 {gi + 1} 组"
                entry = self.group_chat_store.append(
                    f"grp:{sid}:{gi}",
                    my_oid,
                    text,
                    ts=ts_val,
                    sender_name=my_name,
                    msg_id=msg_id,
                    attachment=attachment,
                )
                for m_oid, m_gi in assignments.items():
                    if int(m_gi) == gi and m_oid != my_oid:
                        m_ip = online_dir[m_oid][0] if m_oid in online_dir else str((meta.get(m_oid) or {}).get("ip") or "")
                        if m_ip and m_ip != ip:
                            target_ips.append(m_ip)

        if target_ips:
            cmd_kwargs = {
                "session_id": sid,
                "chat_type": chat_type,
                "group_index": gi,
                "group_name": gn,
                "peer_oid": my_oid,
                "target_oid": target_oid,
                "sender_oid": my_oid,
                "sender_name": my_name,
                "text": text,
                "ts": ts_val,
                "msg_id": msg_id,
            }
            if attachment is not None:
                cmd_kwargs["attachment"] = attachment
            self.ctrl_sender.send("GROUP_CHAT_MSG", target_ips, repeat=2, **cmd_kwargs)
        return {
            "ok": True,
            "chat_type": chat_type,
            "target_oid": target_oid,
            "message": entry,
        }

    # ---------- Teacher Sidebar Class Chat UI & Quota Approval ----------

    def _switch_sidebar_tab(self, mode: str):
        self._sidebar_mode = "class_chat" if mode == "class_chat" else "activity"
        if self._sidebar_mode == "class_chat":
            self._cc_unread_count = 0
            self.sidebar_stack.setCurrentIndex(1)
            QTimer.singleShot(25, self._scroll_class_chat_bottom)
        else:
            self.sidebar_stack.setCurrentIndex(0)
        self._refresh_sidebar_tab_buttons()

    def _refresh_sidebar_tab_buttons(self):
        if not hasattr(self, "btn_tab_activity"):
            return
        req_cnt = len(self._class_chat_requests)
        if self._sidebar_mode == "activity":
            self.btn_tab_activity.setObjectName("SidebarSegBtnActive")
            if req_cnt > 0:
                self.btn_tab_class_chat.setText(f"班级聊天 ({req_cnt}申请)")
                self.btn_tab_class_chat.setObjectName("SidebarSegBtnAlert")
            elif self._cc_unread_count > 0:
                self.btn_tab_class_chat.setText(f"班级聊天 ({self._cc_unread_count})")
                self.btn_tab_class_chat.setObjectName("SidebarSegBtnAlert")
            else:
                self.btn_tab_class_chat.setText("班级聊天")
                self.btn_tab_class_chat.setObjectName("SidebarSegBtn")
        else:
            self.btn_tab_activity.setObjectName("SidebarSegBtn")
            self.btn_tab_class_chat.setText(f"班级聊天 ({req_cnt}申请)" if req_cnt > 0 else "班级聊天")
            self.btn_tab_class_chat.setObjectName("SidebarSegBtnActive")
        for b in (self.btn_tab_activity, self.btn_tab_class_chat):
            b.style().unpolish(b)
            b.style().polish(b)
        self._refresh_sidebar_toggle_btn()

    def _load_initial_class_chat(self):
        for m in self.class_chat_store.get_messages("class_public"):
            self._append_teacher_class_chat_bubble(m, auto_scroll=False)
        QTimer.singleShot(40, self._scroll_class_chat_bottom)

    def _scroll_class_chat_bottom(self):
        if hasattr(self, "cc_scroll"):
            sb = self.cc_scroll.verticalScrollBar()
            sb.setValue(sb.maximum())

    def _on_class_chat_received(self, entry: dict):
        self._append_teacher_class_chat_bubble(entry, auto_scroll=True)
        if self._sidebar_mode != "class_chat" or not getattr(self, "_sidebar_visible", True):
            self._cc_unread_count += 1
            self._refresh_sidebar_tab_buttons()

    def _on_class_chat_request_received(self, req_obj: dict):
        nm = str(req_obj.get("name") or req_obj.get("student_name") or "学生")
        self._log(f"[班级聊天申请] {nm} 已超过每分钟 2 条限制，申请继续发言/传文件（请切至「班级聊天」审批）")
        self._rebuild_class_chat_requests_ui()
        self._refresh_sidebar_tab_buttons()

    def _rebuild_class_chat_requests_ui(self):
        if not hasattr(self, "cc_req_lay"):
            return
        while self.cc_req_lay.count() > 0:
            item = self.cc_req_lay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        reqs = list(self._class_chat_requests.values())
        if not reqs:
            self.cc_req_frame.setVisible(False)
            return
        self.cc_req_frame.setVisible(True)
        hdr = QLabel(f"学生超额发言申请（{len(reqs)}）")
        hdr.setStyleSheet("font-size: 11px; font-weight: 700; color: #0066D6; background: transparent;")
        self.cc_req_lay.addWidget(hdr)
        for r in reqs:
            oid = str(r.get("oid") or "")
            nm = str(r.get("name") or r.get("student_name") or oid)
            row_f = QFrame()
            row_f.setObjectName("CCReqRow")
            rl = QHBoxLayout(row_f)
            rl.setContentsMargins(7, 5, 6, 5)
            rl.setSpacing(5)
            lbl = QLabel(f"{nm} 申请放行")
            lbl.setWordWrap(True)
            lbl.setStyleSheet("font-size: 11px; font-weight: 600; color: #1D1D1F; background: transparent;")
            rl.addWidget(lbl, 1)
            b_ok = QPushButton(f"同意(+{CLASS_CHAT_APPROVE_BONUS}次)")
            b_ok.setObjectName("CCApproveBtn")
            b_ok.setCursor(Qt.PointingHandCursor)
            b_ok.clicked.connect(lambda _=False, x=oid: self._respond_class_chat_request(x, True))
            rl.addWidget(b_ok)
            b_no = QPushButton("拒绝")
            b_no.setObjectName("CCDeclineBtn")
            b_no.setCursor(Qt.PointingHandCursor)
            b_no.clicked.connect(lambda _=False, x=oid: self._respond_class_chat_request(x, False))
            rl.addWidget(b_no)
            self.cc_req_lay.addWidget(row_f)

    def _respond_class_chat_request(self, oid: str, approve: bool, grant_count: int = CLASS_CHAT_APPROVE_BONUS):
        with self._group_lock:
            req_obj = self._class_chat_requests.pop(oid, None)
            if approve:
                self._class_chat_bonus[oid] = int(self._class_chat_bonus.get(oid, 0)) + int(grant_count)
            quota = self._class_chat_quota_locked(oid)
            online_dir = self._online_student_directory()
            target_ip = online_dir[oid][0] if oid in online_dir else str((req_obj or {}).get("ip") or "")
            nm = str((req_obj or {}).get("name") or oid)
        if target_ip:
            self.ctrl_sender.send(
                "CLASS_CHAT_QUOTA",
                [target_ip],
                repeat=2,
                approved=bool(approve),
                added=int(grant_count) if approve else 0,
                quota=quota,
            )
        self._log(
            f"[班级聊天审批] 已同意 {nm} 的发言申请（额外 +{grant_count} 次）"
            if approve else
            f"[班级聊天审批] 已拒绝 {nm} 的额外发言申请"
        )
        self._rebuild_class_chat_requests_ui()
        self._refresh_sidebar_tab_buttons()

    def _send_teacher_class_chat(self):
        txt = self.ed_class_chat.text().strip()
        if not txt:
            return
        if len(txt) > 1000:
            txt = txt[:1000]
        self.ed_class_chat.clear()
        ts_val = time.time()
        msg_id = f"tc_{int(ts_val * 1000)}_{uuid.uuid4().hex[:6]}"
        entry = self.class_chat_store.append(
            "class_public",
            "TEACHER",
            txt,
            ts=ts_val,
            sender_name="老师",
            msg_id=msg_id,
        )
        if hasattr(self, "daily_archive"):
            self.daily_archive.record("class_chat", {"role": "teacher", "sender": "老师", "text": txt}, ts=ts_val, event_id=msg_id)
        self._append_teacher_class_chat_bubble(entry, auto_scroll=True)
        self.ctrl_sender.send(
            "GROUP_CHAT_MSG",
            ["ALL"],
            repeat=2,
            chat_type="class",
            sender_oid="TEACHER",
            sender_name="老师",
            text=txt,
            ts=ts_val,
            msg_id=msg_id,
        )

    def _on_teacher_pick_class_files(self):
        files, _ = QFileDialog.getOpenFileNames(self, "选择发送到班级聊天室的文件（不限类型与大小）")
        if files:
            self._send_teacher_class_files(files)

    def _send_teacher_class_files(self, files: list[str]):
        valid = [Path(p) for p in files if p and os.path.isfile(p)]
        if not valid:
            return
        self.btn_cc_file.setEnabled(False)
        self.btn_cc_file.setText("发送中...")

        def _worker():
            sent_entries: list[dict] = []
            try:
                for fpath in valid:
                    meta = self.http_srv.register_local_chat_file(fpath)
                    att = {
                        "file_id": meta["file_id"],
                        "filename": meta["filename"],
                        "size": int(meta["size"]),
                        "url": meta["url"],
                    }
                    ts_val = time.time()
                    msg_id = f"tca_{int(ts_val * 1000)}_{uuid.uuid4().hex[:6]}"
                    entry = self.class_chat_store.append(
                        "class_public",
                        "TEACHER",
                        "",
                        ts=ts_val,
                        sender_name="老师",
                        msg_id=msg_id,
                        attachment=att,
                    )
                    if hasattr(self, "daily_archive"):
                        self.daily_archive.record(
                            "class_chat",
                            {
                                "role": "teacher",
                                "sender": "老师",
                                "text": "",
                                "filename": meta["filename"],
                                "size": int(meta["size"]),
                                "file_id": meta["file_id"],
                                "src_path": str(fpath.resolve()),
                                "cached_path": str(meta.get("local_path") or ""),
                            },
                            ts=ts_val,
                            event_id=msg_id,
                        )
                    self.ctrl_sender.send(
                        "GROUP_CHAT_MSG",
                        ["ALL"],
                        repeat=2,
                        chat_type="class",
                        sender_oid="TEACHER",
                        sender_name="老师",
                        text="",
                        attachment=att,
                        ts=ts_val,
                        msg_id=msg_id,
                    )
                    sent_entries.append(entry)
            except Exception as e:
                QTimer.singleShot(0, lambda err=str(e): QMessageBox.warning(self, "发送文件失败", err))
            finally:
                def _finish():
                    self.btn_cc_file.setEnabled(True)
                    self.btn_cc_file.setText("传文件")
                    for ent in sent_entries:
                        self._append_teacher_class_chat_bubble(ent, auto_scroll=True)
                QTimer.singleShot(0, _finish)

        threading.Thread(target=_worker, daemon=True).start()

    def _open_teacher_chat_file(self, file_id: str, reveal: bool = False):
        p = self.http_srv.get_chat_file_path(file_id)
        if p is None or not p.exists():
            QMessageBox.information(self, "文件不可用", "该聊天附件已过期或被清理。")
            return
        if reveal and IS_WIN:
            try:
                subprocess.Popen(["explorer", f"/select,{str(p)}"], creationflags=SUBPROCESS_FLAGS)
                return
            except Exception:
                pass
        open_path_in_os(p)

    def _append_teacher_class_chat_bubble(self, entry: dict, auto_scroll: bool = True):
        if not hasattr(self, "cc_lay"):
            return
        mid = str(entry.get("msg_id") or entry.get("id") or "")
        if mid and mid in self._cc_seen_ids:
            return
        if mid:
            self._cc_seen_ids.add(mid)

        sender = str(entry.get("sender") or entry.get("sender_oid") or "")
        is_teacher = (sender == "TEACHER")
        disp_name = "我（老师）" if is_teacher else str(entry.get("teacher_display_name") or entry.get("sender_name") or sender or "学生")
        ts_val = float(entry.get("ts") or time.time())
        t_str = datetime.fromtimestamp(ts_val).strftime("%H:%M")

        row_w = QWidget()
        row_w.setObjectName("CCRow")
        rlay = QHBoxLayout(row_w)
        rlay.setContentsMargins(0, 0, 0, 0)

        bubble = QFrame()
        bubble.setObjectName("CCBubbleMe" if is_teacher else "CCBubbleStu")
        blay = QVBoxLayout(bubble)
        blay.setContentsMargins(9, 6, 9, 6)
        blay.setSpacing(4)

        meta_lbl = QLabel(f"{disp_name} · {t_str}")
        meta_lbl.setStyleSheet(
            "font-size: 10px; color: rgba(255,255,255,0.70); background: transparent; border: none;"
            if is_teacher else
            "font-size: 10px; color: #71717A; background: transparent; border: none;"
        )
        blay.addWidget(meta_lbl)

        txt = str(entry.get("text") or "").strip()
        if txt:
            txt_lbl = QLabel(txt)
            txt_lbl.setWordWrap(True)
            txt_lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
            txt_lbl.setStyleSheet(
                "font-size: 12px; color: #FFFFFF; background: transparent; border: none;"
                if is_teacher else
                "font-size: 12px; color: #18181B; background: transparent; border: none;"
            )
            blay.addWidget(txt_lbl)

        att = entry.get("attachment")
        if isinstance(att, dict) and att.get("file_id"):
            fid = str(att.get("file_id") or "")
            fname = str(att.get("filename") or "附件文件")
            fsize = int(att.get("size") or 0)
            att_f = QFrame()
            att_f.setObjectName("CCAttachMe" if is_teacher else "CCAttachStu")
            al = QVBoxLayout(att_f)
            al.setContentsMargins(7, 6, 7, 6)
            al.setSpacing(4)

            # Inline thumbnail preview in Teacher sidebar if image file exists locally!
            local_p = self.http_srv.get_chat_file_path(fid)
            if local_p is not None and local_p.suffix.lower() in CLASS_CHAT_IMAGE_EXTS:
                pm = QPixmap(str(local_p))
                if not pm.isNull():
                    img_lbl = QLabel()
                    img_lbl.setPixmap(pm.scaled(210, 120, Qt.KeepAspectRatio, Qt.SmoothTransformation))
                    img_lbl.setStyleSheet("background: transparent; border: none;")
                    al.addWidget(img_lbl)

            fn_lbl = QLabel(fname)
            fn_lbl.setWordWrap(True)
            fn_lbl.setStyleSheet(
                "font-size: 11px; font-weight: 700; color: #FFFFFF; background: transparent; border: none;"
                if is_teacher else
                "font-size: 11px; font-weight: 700; color: #18181B; background: transparent; border: none;"
            )
            al.addWidget(fn_lbl)

            sz_row = QHBoxLayout()
            sz_row.setSpacing(5)
            sz_lbl = QLabel(format_bytes(fsize))
            sz_lbl.setStyleSheet(
                "font-size: 10px; color: rgba(255,255,255,0.75); background: transparent; border: none;"
                if is_teacher else
                "font-size: 10px; color: #71717A; background: transparent; border: none;"
            )
            sz_row.addWidget(sz_lbl, 1)

            b_open = QPushButton("打开")
            b_open.setFixedHeight(22)
            b_open.setCursor(Qt.PointingHandCursor)
            b_open.setStyleSheet(
                "QPushButton { background: #FFFFFF; color: #18181B; border: none; border-radius: 5px; padding: 2px 8px; font-size: 10px; font-weight: 700; }"
                if is_teacher else
                "QPushButton { background: #007AFF; color: #FFFFFF; border: none; border-radius: 5px; padding: 2px 8px; font-size: 10px; font-weight: 700; }"
            )
            b_open.clicked.connect(lambda _=False, x=fid: self._open_teacher_chat_file(x, reveal=False))
            sz_row.addWidget(b_open)

            b_dir = QPushButton("目录")
            b_dir.setFixedHeight(22)
            b_dir.setCursor(Qt.PointingHandCursor)
            b_dir.setStyleSheet(
                "QPushButton { background: rgba(255,255,255,0.20); color: #FFFFFF; border: none; border-radius: 5px; padding: 2px 7px; font-size: 10px; font-weight: 600; }"
                if is_teacher else
                "QPushButton { background: #F4F4F5; color: #18181B; border: 1px solid #D4D4D8; border-radius: 5px; padding: 2px 7px; font-size: 10px; font-weight: 600; }"
            )
            b_dir.clicked.connect(lambda _=False, x=fid: self._open_teacher_chat_file(x, reveal=True))
            sz_row.addWidget(b_dir)
            al.addLayout(sz_row)
            blay.addWidget(att_f)

        bubble.setMaximumWidth(256)
        if is_teacher:
            rlay.addStretch()
            rlay.addWidget(bubble)
        else:
            rlay.addWidget(bubble)
            rlay.addStretch()

        idx = max(0, self.cc_lay.count() - 1)
        self.cc_lay.insertWidget(idx, row_w)
        if auto_scroll:
            QTimer.singleShot(25, self._scroll_class_chat_bottom)

    def _on_group_state_changed(self, evt: dict):
        self._refresh_group_ui()
        log_line = str(evt.get("log") or "").strip()
        if log_line:
            self._log(log_line)
        if self._group_dlg is not None and self._group_dlg.isVisible():
            self._group_dlg.refresh_from_state(initial_reveal=False)
            gi = int(evt.get("group_index", -1))
            if evt.get("event") == "team_formed" and 0 <= gi < len(self._group_dlg.flip_cards):
                card = self._group_dlg.flip_cards[gi]
                if not card.is_flipped:
                    card.flip_to(True, duration_sec=0.62)

    def _handle_http_group_draw(self, req: dict) -> dict:
        """Thread-safe balanced random group assignment endpoint for Student wheel draw."""
        req_sid = str(req.get("session_id") or "")
        oid, ip, raw_name, mac = TeacherMainWindow._resolve_req_card_and_oid(self, req)

        with self._group_lock:
            if "student_note" in req:
                self._save_student_self_note(ip, raw_name, mac, str(req.get("student_note") or ""))
            disp_name = self._resolve_student_name(ip, raw_name)
            stu_vis_name = self._student_visible_name(ip, raw_name, mac=mac)
            st = self.cfg.get("active_grouping") or {}
            if not st.get("active"):
                return {"ok": False, "error": "老师尚未开启分组或分组已解除"}
            sid = str(st.get("session_id") or "")
            if req_sid and req_sid != sid:
                return {"ok": False, "error": "该分组场次已更新，请等待新窗口"}
            n = max(2, int(st.get("group_count", 4)))
            names = list(st.get("group_names") or [f"第 {i + 1} 组" for i in range(n)])
            colors = [GROUP_PALETTE[i % len(GROUP_PALETTE)] for i in range(n)]
            assignments = st.setdefault("assignments", {})
            meta = st.setdefault("student_meta", {})

            is_new = False
            if oid in assignments:
                gi = int(assignments[oid])
            else:
                # Balanced uniform random selection among least-filled groups
                counts = [sum(1 for g in assignments.values() if int(g) == i) for i in range(n)]
                min_c = min(counts)
                eligible = [i for i in range(n) if counts[i] == min_c]
                gi = random.SystemRandom().choice(eligible)
                assignments[oid] = gi
                meta[oid] = {"ip": ip, "name": disp_name, "student_name": stu_vis_name, "raw_name": raw_name}
                save_config(self.cfg)
                is_new = True

            members = self._group_members_names(st, gi, for_students=True)
            res = {
                "ok": True,
                "session_id": sid,
                "group_index": gi,
                "group_name": names[gi],
                "group_color": colors[gi],
                "group_names": names,
                "group_colors": colors,
                "members": members,
                "student_name": stu_vis_name,
                "teacher_student_name": disp_name,
                "ip": ip,
                "oid": oid,
                "is_new": is_new,
            }
        self.sig.group_draw_received.emit(res)
        return res

    def _on_group_draw_received(self, res: dict):
        self._refresh_group_ui()
        t_nm = str(res.get("teacher_student_name") or res.get("student_name") or "")
        if res.get("is_new"):
            self._log(f"[学生抽组] {t_nm} ({res.get('ip')}) 抽中了【{res.get('group_name')}】")
        if self._group_dlg is not None and self._group_dlg.isVisible():
            self._group_dlg.on_live_student_drawn(
                t_nm,
                int(res.get("group_index", 0)),
                str(res.get("group_name") or ""),
                str(res.get("group_color") or "#007AFF"),
            )

    def _open_send_message(self, targets_override: list[str] | None = None):
        targets = targets_override if isinstance(targets_override, list) else self._get_targets()
        if targets == ["ALL"]:
            scope = "全班在线学生"
        elif len(targets) == 1 and targets[0] in self.cards:
            scope = self.cards[targets[0]].student_name
        else:
            scope = f"选中的 {len(targets)} 台学生"
        dlg = SendMessageDialog(scope, self)
        if dlg.exec() == QDialog.Accepted and dlg.message_text:
            self.ctrl_sender.send("SHOW_MSG", targets, repeat=2, text=dlg.message_text)
            short = (dlg.message_text[:30] + "…") if len(dlg.message_text) > 30 else dlg.message_text
            self._log(f"已发消息给【{scope}】：{short}")
            if hasattr(self, "daily_archive"):
                self.daily_archive.record("broadcast_msg", {"scope": scope, "text": dlg.message_text})

    def _open_target_dialog(self, targets_override: list[str] | None = None):
        targets = targets_override if isinstance(targets_override, list) else self._get_targets()
        if targets == ["ALL"]:
            scope = "全班在线学生"
        elif len(targets) == 1 and targets[0] in self.cards:
            scope = self.cards[targets[0]].student_name
        else:
            scope = f"选中的 {len(targets)} 台学生"
        dlg = OpenTargetDialog(scope, self, cfg=self.cfg)
        if dlg.exec() != QDialog.Accepted:
            return
        if dlg.mode == "url":
            self.ctrl_sender.send("OPEN_URL", targets, repeat=2, url=dlg.value)
            self._log(f"已为【{scope}】打开网页：{dlg.value}")
        elif dlg.mode == "folder":
            self.ctrl_sender.send("OPEN_PATH", targets, repeat=2, path=dlg.value)
            self._log(f"已为【{scope}】打开文件夹/共享：{dlg.value}")
        else:
            exec_cmd, resolved_sh = prepare_student_command(
                dlg.value,
                shell_mode=getattr(dlg, "cmd_shell", "auto"),
                show_window=bool(getattr(dlg, "show_window", False)),
            )
            self.ctrl_sender.send(
                "RUN_CMD",
                targets,
                repeat=2,
                cmdline=exec_cmd,
                shell=resolved_sh,
                show_window=bool(getattr(dlg, "show_window", False)),
                raw_cmd=dlg.value,
            )
            sh_tag = {"powershell": "PowerShell", "explorer": "资源管理器"}.get(resolved_sh, "CMD")
            preview = dlg.value.replace("\n", " ")[:120]
            self._log(f"已向【{scope}】下发 {sh_tag} 命令：{preview}")
        if hasattr(self, "daily_archive"):
            self.daily_archive.record("open_target", {"mode": dlg.mode, "scope": scope, "value": dlg.value})

    def _update_media_buttons(self):
        self.cast_btn.setProperty("active", "true" if self.media.is_casting else "false")
        self.cast_btn.setText("停止投屏" if self.media.is_casting else "投屏")
        self.cast_btn.style().unpolish(self.cast_btn)
        self.cast_btn.style().polish(self.cast_btn)

        rec_active = self.recorder.is_recording or self._rec_paused
        self.rec_btn.setProperty("active", "true" if rec_active else "false")
        self.rec_btn.setText(f"停止录屏 {self._get_rec_elapsed_str()}" if rec_active else "录屏")
        self.rec_pause_btn.setVisible(rec_active)
        self.rec_pause_btn.setText("继续录屏" if self._rec_paused else "暂停录屏")
        self.lbl_rec_badge.setVisible(rec_active)
        self.rec_btn.style().unpolish(self.rec_btn)
        self.rec_btn.style().polish(self.rec_btn)
        self._refresh_region_borders()

    def _lock_students(self, targets_override: list[str] | None = None):
        targets = targets_override if isinstance(targets_override, list) else self._get_targets()
        if targets == ["ALL"]:
            self._active_lock_targets = ["ALL"]
        else:
            prev = set(self._active_lock_targets or [])
            if "ALL" not in prev:
                prev.update(targets)
                self._active_lock_targets = list(prev)
        self.ctrl_sender.send("LOCK_SCREEN", targets, repeat=3, text="老师已开启黑屏安静，请专注听讲", unlock_password=self.cfg.get("unlock_password", "admin"))
        self._log(f"已对 {'全班' if targets == ['ALL'] else f'{len(targets)} 台学生'} 开启黑屏安静")

    def _unlock_students(self, targets_override: list[str] | None = None):
        targets = targets_override if isinstance(targets_override, list) else self._get_targets()
        if targets == ["ALL"]:
            self._active_lock_targets = None
        elif self._active_lock_targets and self._active_lock_targets != ["ALL"]:
            rem = [x for x in self._active_lock_targets if x not in targets]
            self._active_lock_targets = rem or None
        self.ctrl_sender.send("UNLOCK_SCREEN", targets, repeat=3)
        self._log("已解除学生黑屏锁屏")

    def _distribute_files(self, targets_override: list[str] | None = None):
        targets = targets_override if isinstance(targets_override, list) else self._get_targets()
        if targets == ["ALL"]:
            scope = "全班在线学生"
            expected = [(ip, c.student_name) for ip, c in sorted(self.cards.items()) if c.online]
        elif len(targets) == 1 and targets[0] in self.cards:
            scope = self.cards[targets[0]].student_name
            expected = [(targets[0], scope)]
        else:
            scope = f"选中的 {len(targets)} 台学生"
            expected = [(ip, self.cards[ip].student_name if ip in self.cards else ip) for ip in sorted(targets)]

        sel_dlg = DistributeSelectDialog(scope, self)
        if sel_dlg.exec() != QDialog.Accepted:
            return

        meta = self.http_srv.register_transfer(
            sel_dlg.transfer_title,
            sel_dlg.file_entries,
            sel_dlg.empty_dirs,
        )
        tid = meta["tid"]
        base_url = f"http://{self.cfg['teacher_ip']}:{self.cfg['http_port']}"
        self.ctrl_sender.send(
            "DISTRIBUTE_BATCH",
            targets,
            repeat=3,
            tid=tid,
            title=meta["title"],
            total_files=meta["total_files"],
            total_bytes=meta["total_bytes"],
            base_url=base_url,
        )
        self._log(
            f"开始分发：{meta['title']}（{meta['total_files']} 个文件，{format_bytes(meta['total_bytes'])}）-> {scope}"
        )
        if hasattr(self, "daily_archive"):
            arch_files = []
            for rel_posix, fpath in sel_dlg.file_entries[:200]:
                try:
                    sz = int(Path(fpath).stat().st_size)
                except Exception:
                    sz = 0
                arch_files.append({"rel": str(rel_posix), "path": str(Path(fpath).resolve()), "size": sz})
            self.daily_archive.record(
                "distribute_files",
                {
                    "tid": tid,
                    "title": meta["title"],
                    "scope": scope,
                    "total_files": meta["total_files"],
                    "total_bytes": meta["total_bytes"],
                    "files": arch_files,
                },
            )

        prog_dlg = FileTransferProgressDialog(
            tid,
            meta["title"],
            meta["total_files"],
            meta["total_bytes"],
            expected,
            self,
        )
        self._transfer_dlgs[tid] = prog_dlg
        prog_dlg.show()

    def _on_transfer_progress(self, prog: dict):
        tid = str(prog.get("tid", ""))
        dlg = self._transfer_dlgs.get(tid)
        if dlg is None:
            return
        ip = str(prog.get("ip", ""))
        raw_name = str(prog.get("name", ip))
        disp = self._resolve_student_name(ip, raw_name)
        dlg.update_student_progress(prog, disp)

    def _open_record_dir(self):
        rdir = get_default_record_dir(self.cfg)
        rdir.mkdir(parents=True, exist_ok=True)
        open_path_in_os(rdir)

    def _open_homework_dir(self):
        self.homework_dir.mkdir(parents=True, exist_ok=True)
        open_path_in_os(self.homework_dir)

    def _choose_homework_dir(self):
        d = QFileDialog.getExistingDirectory(self, "选择学生作业保存目录", str(self.homework_dir))
        if d:
            self.homework_dir = Path(d)
            self.homework_dir.mkdir(parents=True, exist_ok=True)
            self.http_srv.upload_dir = self.homework_dir
            self.cfg["homework_dir"] = str(self.homework_dir)
            save_config(self.cfg)
            self._log(f"作业保存目录已改为：{self.homework_dir}")

    def _collect_homework(self, targets_override: list[str] | None = None):
        targets = targets_override if isinstance(targets_override, list) else self._get_targets()
        upload_url = f"http://{self.cfg['teacher_ip']}:{self.cfg['http_port']}/api/upload"
        self.ctrl_sender.send("OPEN_SUBMIT_BOX", targets, repeat=2, upload_url=upload_url)
        self._log(f"已向学生弹出作业提交窗口，收到的作业将保存到：{self.homework_dir}")

    def _open_remote_control(self, target_ip: str | None = None, initial_mode: str = "shared"):
        ip = target_ip if isinstance(target_ip, str) and target_ip else None
        if not ip:
            if len(self.selected_ips) != 1:
                QMessageBox.information(self, "请选择 1 台学生机", "请先单击选中 1 台学生机（或直接双击学生画面卡片）再进行远程控制。")
                return
            ip = next(iter(self.selected_ips))

        card_chk = self.cards.get(ip)
        if card_chk is not None and not card_chk.online:
            ans = QMessageBox.question(
                self,
                "学生机当前离线",
                f"【{card_chk.student_name}】当前处于关机/离线状态，无法远程控制。\n是否立即发送 Wake-on-LAN 网络唤醒指令帮其远程开机？",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.Yes,
            )
            if ans == QMessageBox.Yes:
                self._wake_cards([ip])
            return

        # Prevent opening duplicate remote control windows for the same student
        existing = self._open_remote_dialogs.get(ip)
        if existing is not None and existing.isVisible():
            if initial_mode in ("view", "shared", "exclusive") and existing.control_mode != initial_mode:
                existing.set_control_mode(initial_mode)
            if existing.isMinimized():
                existing.showNormal()
            existing.raise_()
            existing.activateWindow()
            return

        # Close any other student's remote window first so the shared 60FPS relay switches cleanly
        for other_ip, other_dlg in list(self._open_remote_dialogs.items()):
            if other_ip != ip:
                try:
                    other_dlg.close()
                except Exception:
                    pass

        # If currently casting, pause broadcast on THIS student to avoid hall-of-mirrors recursion!
        paused_cast_for_student = False
        if self.media.is_casting:
            self.ctrl_sender.send("STOP_CAST", [ip], repeat=2)
            paused_cast_for_student = True
            self._log(f"远程控制 {ip}：已自动暂停该学生投屏，避免画面套娃。")

        # Auto-acknowledge raised hand when teacher starts remote-controlling this student
        if ip in self._raised_hands:
            self._clear_student_hand(ip)

        # Direct 1-hop ultra-low-latency /video.ts connection from Student -> Teacher mpv (zero relay hop!)
        # Use parent=None so RemoteControlDialog is a truly independent top-level window:
        # minimizing or hiding TeacherMainWindow will NEVER minimize or hide the student control window!
        card = self.cards.get(ip)
        name = card.student_name if card else ip
        dlg = RemoteControlDialog(
            name,
            ip,
            int(self.cfg.get("remote_ctrl_port", 12346)),
            None,
            on_demo_toggle=self._handle_student_demo_toggle,
            on_quality_change=None,
            stream_url=None,
            snap_dir=self.homework_dir,
            teacher_http_port=int(self.cfg.get("http_port", 12345)),
            on_reverse_toggle=self._handle_reverse_rc_toggle,
            initial_mode=initial_mode,
            http_srv=getattr(self, "http_srv", None),
            teacher_ip=self.cfg.get("teacher_ip", ""),
            on_elevate_request=self._request_student_elevate,
            initial_student_admin=(getattr(card, "is_admin", None) if card is not None else None),
        )
        dlg.setWindowIcon(self.windowIcon())
        dlg.setAttribute(Qt.WA_DeleteOnClose, True)
        self._open_remote_dialogs[ip] = dlg
        dlg.finished.connect(lambda _res, _ip=ip, _paused=paused_cast_for_student: self._on_remote_closed(_ip, _paused))
        dlg.show()

    def _on_remote_closed(self, ip: str, paused_cast_for_student: bool):
        self._open_remote_dialogs.pop(ip, None)
        if not self._open_remote_dialogs:
            self.http_srv.stop_student_relay()
        if paused_cast_for_student and self.media.is_casting and self._demo_student_ip is None and ip not in self._open_remote_dialogs:
            self._send_start_cast(
                [ip],
                force_fullscreen=self.cfg["force_fullscreen"],
                with_audio=True,
                repeat=2,
            )

    def _request_student_elevate(self, student_ip: str):
        if not student_ip:
            return
        self.ctrl_sender.send("ELEVATE_STUDENT", [student_ip], repeat=2)
        self._log(f"已向 {student_ip} 发送管理员高权限提升请求（请学生在屏幕授权弹窗点击「是」即可永久获得高权控屏）。")

    def _handle_reverse_rc_toggle(self, student_ip: str, enable: bool, quality: str = "fast"):
        if enable:
            base_url = f"http://{self.cfg['teacher_ip']}:{self.cfg['http_port']}"
            self.ctrl_sender.send("START_REVERSE_RC", [student_ip], repeat=3, base_url=base_url, quality=quality or "fast")
            self._log(f"直连 {student_ip}:12346 受防火墙/Wi-Fi 隔离限制，已自动切换为反向穿透远程控制。")
        else:
            self.http_srv.clear_rev_clipboard(student_ip)
            self.ctrl_sender.send("STOP_REVERSE_RC", [student_ip], repeat=2)

    def _handle_student_demo_toggle(self, demo_student_ip: str, enable: bool):
        if not enable:
            self._demo_student_ip = None
            self._active_cast_targets = None
            self.media.stop()
            self.http_srv.stop_student_relay()
            self.http_srv.close_all_ts_clients()
            self.http_srv.close_all_wifi_ts_clients()
            self.http_srv.close_all_pcm_clients()
            self.ctrl_sender.send("STOP_CAST", ["ALL"], repeat=3)
            self._update_media_buttons()
            self._refresh_status_bar()
            self._log(f"已停止学生演示（{demo_student_ip}），全班已恢复桌面。")
            return

        # Cleanly stop any previous cast & purge stale START_CAST commands before starting student demo
        self.media.stop()
        self.http_srv.stop_student_relay()
        self.http_srv.close_all_ts_clients()
        self.http_srv.close_all_wifi_ts_clients()
        self.http_srv.close_all_pcm_clients()
        self.http_srv.clear_stale_cast_commands("ALL")
        self.ctrl_sender.send("STOP_CAST", [demo_student_ip], repeat=3)

        # Ensure no other open RemoteControlDialog still shows demo_casting checked
        for other_ip, other_dlg in list(self._open_remote_dialogs.items()):
            if other_ip != demo_student_ip and getattr(other_dlg, "demo_casting", False):
                other_dlg.demo_casting = False
                other_dlg.demo_btn.blockSignals(True)
                other_dlg.demo_btn.setChecked(False)
                other_dlg.demo_btn.setText("投屏给全班看 (30FPS)")
                other_dlg.demo_btn.blockSignals(False)

        rport = int(self.cfg.get("remote_ctrl_port", 12346))
        hport = int(self.cfg.get("http_port", 12345))
        dlg = self._open_remote_dialogs.get(demo_student_ip)
        is_rev = bool(dlg is not None and getattr(dlg, "_reverse_mode", False))
        if is_rev:
            mjpeg_url = f"http://127.0.0.1:{hport}/api/rev_stream?ip={urllib.parse.quote(demo_student_ip)}"
            audio_pcm_url = f"http://127.0.0.1:{hport}/api/rev_audio?ip={urllib.parse.quote(demo_student_ip)}"
        else:
            mjpeg_url = f"http://{demo_student_ip}:{rport}/stream.mjpeg?q=hd"
            audio_pcm_url = f"http://{demo_student_ip}:{rport}/audio.pcm"

        self._demo_student_ip = demo_student_ip
        self._active_cast_targets = ["ALL"]

        try:
            self.media.start_student_demo(
                self.cfg,
                demo_student_ip,
                remote_port=rport,
                mjpeg_url=mjpeg_url,
                audio_pcm_url=audio_pcm_url,
            )
        except Exception as e:
            self._demo_student_ip = None
            self._active_cast_targets = None
            self._log(f"[错误] 启动学生演示失败：{e}")
            return

        self._update_media_buttons()
        self._refresh_status_bar()
        self._log(f"正在通过教师机 GPU 硬编全班转播学生 {demo_student_ip} 的画面与声音（有线 + Wi-Fi 同步，已自动隔离被演示学生防止镜像）...")

        # Wait ~450ms for first NVENC IDR keyframe before telling the class to connect -> instant 0-error join!
        def _notify_class():
            if self._demo_student_ip != demo_student_ip or not self.media.is_casting:
                return
            self._send_start_cast(
                ["ALL"],
                force_fullscreen=self.cfg["force_fullscreen"],
                with_audio=True,
                repeat=3,
                extra_exclude_ips=[demo_student_ip],
            )

        QTimer.singleShot(450, _notify_class)

    def _send_url_or_cmd(self):
        text, ok = QInputDialog.getText(
            self,
            "推送网址或远程命令",
            "输入网址（以 http:// 或 https:// 开头）或 Windows 命令：",
        )
        if not ok or not text.strip():
            return
        val = text.strip()
        targets = self._get_targets()
        if val.startswith(("http://", "https://")):
            self.ctrl_sender.send("OPEN_URL", targets, repeat=2, url=val)
            self._log(f"已推送网址：{val}")
            if hasattr(self, "daily_archive"):
                self.daily_archive.record("open_target", {"mode": "url", "scope": "全班" if targets == ["ALL"] else f"{len(targets)} 台学生", "value": val})
        else:
            self.ctrl_sender.send("RUN_CMD", targets, repeat=2, cmdline=val)
            self._log(f"已下发远程命令：{val}")
            if hasattr(self, "daily_archive"):
                self.daily_archive.record("open_target", {"mode": "cmd", "scope": "全班" if targets == ["ALL"] else f"{len(targets)} 台学生", "value": val})

    def _find_student_installer(self) -> Path | None:
        from common.protocol import get_app_root
        search_dirs = [
            get_app_root() / "updates",
            get_app_root(),
            get_app_root().parent / "Release_安装包",
            get_app_root().parent.parent / "Release_安装包",
            Path.home() / "Downloads",
            Path.home() / "Desktop",
        ]
        # Prefer exact current APP_VERSION match first (both Chinese local build & English GitHub Release filenames)
        exact_names = [
            f"ClassCastPro_学生端安装程序_{APP_VERSION}.exe",
            f"ClassCastPro_Student_Setup_{APP_VERSION}.exe",
        ]
        for d in search_dirs:
            for name in exact_names:
                try:
                    exact = d / name
                    if exact.exists():
                        return exact
                except Exception:
                    pass
        cands: list[Path] = []
        for d in search_dirs:
            try:
                if d.exists():
                    cands.extend(d.glob("ClassCastPro_学生端安装程序_*.exe"))
                    cands.extend(d.glob("ClassCastPro_Student_Setup_*.exe"))
            except Exception:
                pass
        if cands:
            cands.sort(key=lambda p: p.stat().st_mtime, reverse=True)
            return cands[0]
        return None

    @staticmethod
    def _build_legacy_update_cmd(url: str, tag: str) -> str:
        """Build a universal, proxy-proof, collision-free Windows silent updater command for ANY older student version."""
        safe_tag = "".join(c for c in str(tag) if c.isalnum() or c == "_") or str(int(time.time()))
        tmp_exe = f"%TEMP%\\cc_upd_{safe_tag}.exe"
        ps_dst = f"$env:TEMP + '\\cc_upd_{safe_tag}.exe'"
        return (
            f'(curl.exe --noproxy * --retry 3 --connect-timeout 15 -fsSL -o "{tmp_exe}" "{url}" '
            f'|| powershell -NoProfile -ExecutionPolicy Bypass -Command '
            f'"$wc=New-Object Net.WebClient;$wc.Proxy=$null;$wc.DownloadFile(\'{url}\',({ps_dst}))") '
            f'&& if exist "{tmp_exe}" "{tmp_exe}" --silent'
        )

    def _push_student_update(self, targets_override: list[str] | None = None):
        targets = targets_override if isinstance(targets_override, list) else self._get_targets()
        online_ips = [ip for ip, c in self.cards.items() if c.online]
        if targets == ["ALL"]:
            target_ips = online_ips
        else:
            target_ips = [ip for ip in targets if ip in self.cards and self.cards[ip].online]

        if not target_ips:
            QMessageBox.information(self, "暂无在线学生", "当前没有在线学生机可以推送更新。")
            return

        installer = self._find_student_installer()
        if installer is None:
            picked, _ = QFileDialog.getOpenFileName(
                self,
                "选择学生端安装包 (ClassCastPro_学生端安装程序_*.exe)",
                "",
                "可执行安装包 (*.exe)",
            )
            if not picked:
                return
            installer = Path(picked)

        scope = f"全班 {len(target_ips)} 台在线学生机" if targets == ["ALL"] else f"选中的 {len(target_ips)} 台在线学生机"
        ans = QMessageBox.question(
            self,
            "一键更新学生端",
            f"确定向【{scope}】推送学生端更新吗？\n\n"
            f"安装包：{installer.name}\n"
            f"传输方式：分批直推 + 代理穿透 + 旧版本自动兼容 + 40秒未升级自动补发\n"
            f"学生机将在约 15~35 秒内自动静默更新并重新上线。",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.Yes,
        )
        if ans != QMessageBox.Yes:
            return

        fid, _fname = self.http_srv.register_file(installer)
        # Pure ASCII URL path (no %xx encoding that cmd.exe shell=True would corrupt!)
        url = f"http://{self.cfg['teacher_ip']}:{self.cfg['http_port']}/files/{fid}/StudentSetup.exe"

        # Use semantic version comparison:
        # - >= v7.6 has native unique-filename + retry + proxy-bypass SELF_UPDATE
        # - Any older version (< v7.6, including v5.x / v6.x / v6.9 / v7.1 / v7.5.x / unknown) uses the universal
        #   proxy-proof RUN_CMD (curl.exe --noproxy * + PowerShell $wc.Proxy=$null + unique temp exe) so wide version gaps NEVER fail!
        modern_ips: list[str] = []
        legacy_ips: list[str] = []
        now_ts = time.time()
        batch_tag = f"{int(now_ts)}"
        for ip in target_ips:
            st_info = self.http_srv.students.get(ip, {})
            ver = str(st_info.get("ver") or "")
            is_adm = bool(st_info.get("is_admin", True))
            card = self.cards.get(ip)
            disp_name = card.student_name if card else ip
            self._pending_updates[ip] = {
                "target_ver": APP_VERSION,
                "url": url,
                "retried": False,
                "sent_ts": now_ts,
                "name": disp_name,
                "is_admin": is_adm,
                "from_ver": ver or "未知旧版",
            }
            if parse_version_tuple(ver) >= (7, 6):
                modern_ips.append(ip)
            else:
                legacy_ips.append(ip)

        # Stagger sends in batches of 6 every 2.0s so 20+ students don't saturate LAN downloading 150MB simultaneously
        batch_size = 6
        delay_ms = 0

        def _dispatch_batches(ips: list[str], is_modern: bool):
            nonlocal delay_ms
            for idx in range(0, len(ips), batch_size):
                chunk = ips[idx : idx + batch_size]
                if is_modern:
                    def _send_m(c=chunk):
                        self.ctrl_sender.send("SELF_UPDATE", c, repeat=3, url=url, version=APP_VERSION)
                    if delay_ms == 0:
                        _send_m()
                    else:
                        QTimer.singleShot(delay_ms, _send_m)
                else:
                    cmd_str = self._build_legacy_update_cmd(url, f"{batch_tag}_{idx}")
                    def _send_l(c=chunk, cs=cmd_str):
                        self.ctrl_sender.send("RUN_CMD", c, repeat=3, cmdline=cs)
                    if delay_ms == 0:
                        _send_l()
                    else:
                        QTimer.singleShot(delay_ms, _send_l)
                delay_ms += 2000

        _dispatch_batches(modern_ips, True)
        _dispatch_batches(legacy_ips, False)

        # Schedule automatic straggler check + retry 42s after the last batch is dispatched
        QTimer.singleShot(delay_ms + 42000, self._check_student_update_stragglers)

        compat_tip = f"（含 {len(legacy_ips)} 台跨版本旧端，已启用通用穿透通道）" if legacy_ips else ""
        self._log(f"已向 {scope} 分批推送学生端更新 ({installer.name}){compat_tip}，约 15~40 秒内陆续重连上线。")

    def _check_student_update_stragglers(self):
        """Auto-retry any student still stuck on an older version ~42s after update dispatch."""
        if not self._pending_updates:
            return
        now_ts = time.time()
        retry_ips: list[str] = []
        retry_url = ""
        non_admin_notes: list[str] = []
        for ip, rec in list(self._pending_updates.items()):
            if now_ts - rec.get("sent_ts", 0.0) < 35.0:
                continue
            st_info = self.http_srv.students.get(ip)
            if st_info:
                cur_ver = str(st_info.get("ver") or "")
                if parse_version_tuple(cur_ver) >= parse_version_tuple(rec["target_ver"]):
                    self._pending_updates.pop(ip, None)
                    continue
                if not rec.get("retried"):
                    rec["retried"] = True
                    rec["sent_ts"] = now_ts
                    retry_ips.append(ip)
                    retry_url = rec["url"]
                    if not bool(st_info.get("is_admin", True)):
                        non_admin_notes.append(f"{rec['name']}({ip})")
                else:
                    self._pending_updates.pop(ip, None)
                    self._log(f"[更新提示] {rec['name']} ({ip}, 当前 {cur_ver or '旧版'}) 两次自动更新均未完成，建议右键远程控制查看或手动安装。")
            else:
                # Offline > 120s since push -> clear stale tracker
                if now_ts - rec.get("sent_ts", 0.0) > 120.0:
                    self._pending_updates.pop(ip, None)

        if retry_ips and retry_url:
            retry_cmd = self._build_legacy_update_cmd(retry_url, f"retry_{int(now_ts)}")
            self.ctrl_sender.send("RUN_CMD", retry_ips, repeat=3, cmdline=retry_cmd)
            extra = f"（其中 {', '.join(non_admin_notes)} 为标准用户权限，已切换用户目录静默升级）" if non_admin_notes else ""
            self._log(f"[更新补发] 检测到 {len(retry_ips)} 台学生机尚未升级到位，已自动启用通用穿透通道补发更新{extra}。")
            QTimer.singleShot(45000, self._check_student_update_stragglers)

    def _wake_cards(self, keys: list[str]):
        teacher_ip = self.cfg.get("teacher_ip", "")
        sent_names = []
        missing_mac = []
        for k in keys:
            card = self.cards.get(k)
            if not card:
                continue
            mac = normalize_mac(card.mac)
            if not mac:
                missing_mac.append(card.student_name)
                continue
            extra = []
            if card.ip and card.ip.count(".") == 3:
                ps = card.ip.split(".")
                extra.append(f"{ps[0]}.{ps[1]}.{ps[2]}.255")
            if send_wol_magic_packet(mac, local_ip=teacher_ip, extra_broadcasts=extra):
                sent_names.append(f"{card.student_name}({mac})")
        if sent_names:
            self._log(f"已发送远程开机 (WOL) 魔术包 -> 共 {len(sent_names)} 台：{', '.join(sent_names[:5])}{' 等' if len(sent_names) > 5 else ''}")
            QMessageBox.information(
                self,
                "已发送远程开机指令",
                f"已向 {len(sent_names)} 台离线学生机发送 Wake-on-LAN 网络唤醒魔术包。\n电脑通常会在 3~15 秒内启动并自动上线。",
            )
        elif missing_mac:
            QMessageBox.warning(
                self,
                "缺少 MAC 地址",
                f"以下机器尚未记录网卡 MAC 地址，无法发送网络唤醒：\n{', '.join(missing_mac)}",
            )

    def _remove_offline_card(self, key: str):
        card = self.cards.pop(key, None)
        if not card:
            return
        self.selected_ips.discard(key)
        known = self.cfg.get("known_students") or {}
        if card.mac and card.mac in known:
            known.pop(card.mac, None)
            save_config(self.cfg)
        card.deleteLater()
        self._relayout_cards()
        self._refresh_online_label()
        self._log(f"已从列表移除离线记录：{card.student_name}")

    def _open_wol_dialog(self):
        selected_offline = [k for k in self.selected_ips if k in self.cards and not self.cards[k].online]
        if selected_offline:
            self._wake_cards(selected_offline)
            return
        online_ips = {k for k, c in self.cards.items() if c.online}
        dlg = WakeOnLanDialog(
            self.cfg,
            online_ips,
            self._resolve_student_name,
            self._log,
            self,
        )
        dlg.exec()
        # Sync any manually added or deleted offline records back to the main grid
        known = self.cfg.get("known_students") or {}
        cur_ch = int(getattr(self, "channel", self.cfg.get("channel", 1)) or 1)
        for k, card in list(self.cards.items()):
            if not card.online and card.mac and (card.mac not in known or not known_student_matches_channel(known.get(card.mac), cur_ch)):
                self.cards.pop(k, None)
                self.selected_ips.discard(k)
                card.deleteLater()
        self._load_offline_cards_from_known()
        self._relayout_cards()
        self._refresh_online_label()

    def _refresh_power_btn_badge(self):
        scheds = (getattr(self, "cfg", None) or {}).get("power_schedules") or []
        active = [s for s in scheds if isinstance(s, dict) and s.get("enabled", True)]
        act_pwr = getattr(self, "act_power", None)
        if act_pwr is not None:
            act_pwr.setText(f"关机/重启 ({len(active)}条定时)" if active else "关机/重启")
        pwr_btn = getattr(self, "power_btn", None)
        if pwr_btn is not None:
            if active:
                pwr_btn.setText(f"关机/重启 ({len(active)})")
                act_map = {"wake": "定时开机", "shutdown": "定时关机", "reboot": "定时重启"}
                lines = [
                    f"- {s.get('time', '')} {act_map.get(s.get('action', ''), '定时')} ({s.get('scope_label', '全班学生机')})"
                    for s in active[:8]
                ]
                pwr_btn.setToolTip(
                    "支持立即关机/重启与定时静默开关机（学生端无任何显示）\n当前已启用定时任务：\n" + "\n".join(lines)
                )
            else:
                pwr_btn.setText("关机/重启")
                pwr_btn.setToolTip("支持立即关机/重启、10秒倒计时关机/重启、定时静默开关机")
        self._refresh_more_tools_badge()

    def _save_power_schedules(self, schedules: list[dict]):
        self.cfg["power_schedules"] = list(schedules)
        ver = str(int(time.time() * 1000))
        self.cfg["power_schedules_ver"] = ver
        save_config(self.cfg)
        self._refresh_power_btn_badge()
        self._broadcast_power_schedules(["ALL"])
        active = sum(1 for s in schedules if s.get("enabled", True))
        if active == 0:
            self._log("[定时开关机] 已取消全部定时任务并同步清除所有有线学生端本地计划。")
        else:
            self._log(
                f"[定时开关机] 已保存并同步 {active} 条定时计划至有线台式学生端本地执行（笔记本与 Wi-Fi 设备自动豁免，学生端全程静默无显示）。"
            )

    def _broadcast_power_schedules(self, targets: list[str]):
        scheds = self.cfg.get("power_schedules") or []
        ver = str(self.cfg.get("power_schedules_ver") or "")
        # Push a compact copy to student machines so each wired desktop registers/updates/cancels its own local OS tasks
        payload = [
            {
                "id": str(s.get("id") or ""),
                "enabled": bool(s.get("enabled", True)),
                "action": str(s.get("action") or "shutdown"),
                "time": str(s.get("time") or "18:00"),
                "repeat": str(s.get("repeat") or "weekdays"),
                "days": list(s.get("days") or []),
                "scope": str(s.get("scope") or "ALL"),
                "target_keys": list(s.get("target_keys") or []),
            }
            for s in scheds
            if isinstance(s, dict)
        ]
        self.ctrl_sender.send("SYNC_POWER_SCHEDULES", targets, repeat=2, schedules=payload, ver=ver)

    def _check_power_schedules(self, now_dt: datetime | None = None):
        scheds = self.cfg.get("power_schedules")
        if not isinstance(scheds, list) or not scheds:
            return
        now = now_dt or datetime.now()
        today_str = now.strftime("%Y-%m-%d")
        hhmm = now.strftime("%H:%M")
        wday = now.weekday()  # 0=Mon .. 6=Sun
        changed = False
        to_run: list[dict] = []

        for s in scheds:
            if not isinstance(s, dict) or not s.get("enabled", True):
                continue
            if str(s.get("time") or "") != hhmm:
                continue
            if str(s.get("last_run_date") or "") == today_str:
                continue
            rep = str(s.get("repeat") or "daily")
            if rep != "once":
                raw_days = s.get("days")
                if isinstance(raw_days, list) and raw_days:
                    allowed = {int(d) for d in raw_days if isinstance(d, (int, float)) and 0 <= int(d) <= 6}
                else:
                    allowed = {0, 1, 2, 3, 4} if rep == "weekdays" else {0, 1, 2, 3, 4, 5, 6}
                if wday not in allowed:
                    continue
            s["last_run_date"] = today_str
            if rep == "once":
                s["enabled"] = False
            changed = True
            to_run.append(dict(s))

        if changed:
            if any(str(t.get("repeat") or "") == "once" for t in to_run):
                self.cfg["power_schedules_ver"] = str(int(time.time() * 1000))
            save_config(self.cfg)
            self._refresh_power_btn_badge()
        for task in to_run:
            self._execute_scheduled_power(task)

    def _is_exempt_laptop_or_wifi(self, ip: str = "", mac: str = "") -> bool:
        """True if this student is known to be a laptop or on Wi-Fi (strictly exempt from scheduled power on/off)."""
        if ip and hasattr(self, "http_srv") and self.http_srv is not None:
            st = (getattr(self.http_srv, "students", None) or {}).get(ip) or {}
            if st.get("is_laptop") or st.get("is_wifi"):
                return True
        norm_m = normalize_mac(mac) if mac else ""
        if norm_m:
            rec = (self.cfg.get("known_students") or {}).get(norm_m) or {}
            if rec.get("is_laptop") or rec.get("is_wifi"):
                return True
        return False

    def _execute_scheduled_power(self, task: dict):
        act = str(task.get("action") or "shutdown")
        scope = str(task.get("scope") or "ALL")
        target_keys = [str(k) for k in (task.get("target_keys") or [])]
        scope_label = str(task.get("scope_label") or "全班有线台式机")
        t_str = str(task.get("time") or "")

        if act == "wake":
            teacher_ip = self.cfg.get("teacher_ip", "")
            online_ips = {k for k, c in self.cards.items() if c.online}
            online_macs = {normalize_mac(c.mac) for c in self.cards.values() if c.online and c.mac}
            want_macs = {k[4:] for k in target_keys if k.startswith("MAC:")}
            want_ips = {k for k in target_keys if not k.startswith("MAC:")}

            wol_targets: dict[str, tuple[str, list[str]]] = {}  # mac -> (name, extra_broadcasts)
            for k, card in self.cards.items():
                mac = normalize_mac(card.mac)
                if not mac or card.online:
                    continue
                if self._is_exempt_laptop_or_wifi(card.ip, mac):
                    continue
                if scope == "SELECTED" and (mac not in want_macs and card.ip not in want_ips and k not in want_ips):
                    continue
                extra = []
                if card.ip and card.ip.count(".") == 3:
                    ps = card.ip.split(".")
                    extra.append(f"{ps[0]}.{ps[1]}.{ps[2]}.255")
                wol_targets[mac] = (card.student_name, extra)

            cur_ch = int(getattr(self, "channel", self.cfg.get("channel", 1)) or 1)
            for raw_mac, rec in (self.cfg.get("known_students") or {}).items():
                if not known_student_matches_channel(rec, cur_ch):
                    continue
                mac = normalize_mac(raw_mac)
                if not mac or mac in online_macs or mac in wol_targets:
                    continue
                if rec.get("is_laptop") or rec.get("is_wifi"):
                    continue
                last_ip = str(rec.get("ip") or "")
                if last_ip and last_ip in online_ips:
                    continue
                if scope == "SELECTED" and (mac not in want_macs and last_ip not in want_ips):
                    continue
                extra = []
                if last_ip and last_ip.count(".") == 3:
                    ps = last_ip.split(".")
                    extra.append(f"{ps[0]}.{ps[1]}.{ps[2]}.255")
                disp = self._resolve_student_name(last_ip, str(rec.get("name") or mac))
                wol_targets[mac] = (disp, extra)

            if not wol_targets:
                self._log(f"[定时开机 {t_str}] 目标范围（{scope_label}）当前没有需要唤醒的离线有线台式机（笔记本与 Wi-Fi 已自动跳过）。")
                return

            def _send_wol_bursts():
                for burst in range(2):
                    for mac, (_nm, extra) in list(wol_targets.items()):
                        try:
                            send_wol_magic_packet(mac, local_ip=teacher_ip, extra_broadcasts=extra)
                        except Exception:
                            pass
                    if burst == 0:
                        time.sleep(1.2)

            threading.Thread(target=_send_wol_bursts, daemon=True).start()
            names_preview = [nm for nm, _ in list(wol_targets.values())[:5]]
            self._log(
                f"[定时开机 {t_str}] 已向有线台式机静默发送网络唤醒 (WOL) 魔术包 -> 共 {len(wol_targets)} 台："
                f"{', '.join(names_preview)}{' 等' if len(wol_targets) > 5 else ''}"
            )
            return

        # Scheduled silent shutdown / reboot:
        # v7.24+ wired desktops execute locally via Windows Task Scheduler even when Teacher PC is off.
        # Teacher also sends silent POWER to eligible online wired desktops (skipping laptops & Wi-Fi!) as backup / for <v7.24 PCs.
        power_act = "reboot_now" if act == "reboot" else "shutdown_now"
        act_cn = "定时重启" if act == "reboot" else "定时关机"
        want_macs = {k[4:] for k in target_keys if k.startswith("MAC:")}
        want_ips = {k for k in target_keys if not k.startswith("MAC:")}
        send_targets = []
        for k, card in self.cards.items():
            if not card.online:
                continue
            mac = normalize_mac(card.mac)
            if self._is_exempt_laptop_or_wifi(card.ip, mac):
                continue
            if scope == "SELECTED" and not ((mac and mac in want_macs) or (card.ip in want_ips) or (k in want_ips)):
                continue
            send_targets.append(card.ip)
        if not send_targets:
            self._log(f"[{act_cn} {t_str}] 目标范围（{scope_label}）当前无在线有线台式机（笔记本与 Wi-Fi 已自动豁免）。")
            return

        self.ctrl_sender.send("POWER", send_targets, repeat=3, action=power_act, silent=True)
        self._log(f"[{act_cn} {t_str}] 已向 {len(send_targets)} 台有线台式学生机静默下发{act_cn}指令（笔记本/Wi-Fi 已跳过，学生端无显示）。")

    def _power_menu(self, targets_override: list[str] | None = None):
        targets = targets_override if isinstance(targets_override, list) else self._get_targets()
        if targets == ["ALL"]:
            scope = "全班在线学生机"
            sched_targets: list[str] = []
        else:
            if len(targets) == 1 and targets[0] in self.cards:
                scope = self.cards[targets[0]].student_name
            else:
                scope = f"{len(targets)} 台学生机"
            sched_targets = []
            for k in targets:
                c = self.cards.get(k)
                if c is not None and c.mac:
                    sched_targets.append(f"MAC:{normalize_mac(c.mac)}")
                else:
                    sched_targets.append(str(k))
        dlg = PowerControlDialog(
            scope,
            allow_wol=(targets == ["ALL"]),
            parent=self,
            schedules=self.cfg.get("power_schedules", []),
            selected_targets=sched_targets,
            on_schedules_changed=self._save_power_schedules,
        )
        if dlg.exec() != QDialog.Accepted or not dlg.chosen_action:
            return
        act = dlg.chosen_action
        if act == "open_wol":
            self._open_wol_dialog()
            return
        label_map = {
            "shutdown_now": "立即关机",
            "reboot_now": "立即重启",
            "shutdown": "10秒倒计时关机",
            "reboot": "10秒倒计时重启",
            "abort": "取消倒计时关机/重启",
        }
        if act in ("shutdown_now", "reboot_now"):
            ans = QMessageBox.warning(
                self,
                "二次确认",
                f"确定要对【{scope}】执行「{label_map[act]}」吗？\n未保存的学生作品可能会丢失！",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if ans != QMessageBox.Yes:
                return
        self.ctrl_sender.send("POWER", targets, repeat=3, action=act)
        self._log(f"已发送【{label_map.get(act, act)}】指令 -> {scope}")

    def _on_card_context_menu(self, ip: str, global_pos):
        card = self.cards.get(ip)
        name = card.student_name if card else ip
        batch_keys = list(self.selected_ips) if (ip in self.selected_ips and len(self.selected_ips) > 1) else [ip]
        move_lbl = f"将选中的 {len(batch_keys)} 台学生切到其他频道..." if len(batch_keys) > 1 else "将该学生切到其他频道..."
        menu = QMenu(self)
        menu.setStyleSheet(APPLE_MENU_STYLE)
        if card and not card.online:
            act_wol = menu.addAction(f"远程开机 (网络唤醒 {name})")
            act_chat = menu.addAction("消息会话 (保留 24 小时)...")
            act_rename = menu.addAction("重命名学生...")
            act_move_ch = menu.addAction(move_lbl)
            act_reset_ord = None
            if self.cfg.get("student_order"):
                menu.addSeparator()
                act_reset_ord = menu.addAction("恢复默认机位排序")
            menu.addSeparator()
            act_del = menu.addAction("从列表移除该离线电脑")
            chosen = menu.exec(global_pos)
            if chosen == act_wol:
                self._wake_cards([ip])
            elif chosen == act_chat:
                self._open_student_chat(ip)
            elif chosen == act_rename:
                self._rename_student(ip)
            elif chosen == act_move_ch:
                self._move_students_to_channel(batch_keys)
            elif act_reset_ord is not None and chosen == act_reset_ord:
                self._reset_student_order()
            elif chosen == act_del:
                self._remove_offline_card(ip)
            return

        act_clear_hand = None
        if card and card.hand_raised:
            act_clear_hand = menu.addAction("应答 / 放下举手")
            menu.addSeparator()
        act_rc = menu.addAction(f"远程控制 {name}（共同操作）")
        act_rc_excl = menu.addAction(f"全权控制 {name}（锁定学生键鼠）")
        act_rc_view = menu.addAction(f"观看屏幕 {name}（仅观看）")
        act_chat = menu.addAction("消息会话 / 回复学生 (24h)...")
        act_rename = menu.addAction("重命名学生...")
        act_msg = menu.addAction("单独发弹窗通知...")
        act_open = menu.addAction("帮其打开网页/目录...")
        act_snap = menu.addAction("抓取原画高清截屏")
        menu.addSeparator()
        act_lock = menu.addAction("单独黑屏安静")
        act_unlock = menu.addAction("单独解除黑屏")
        menu.addSeparator()
        act_dist = menu.addAction("单独分发文件...")
        act_hw = menu.addAction("单独向其收作业")
        act_upd = menu.addAction(f"单独更新学生端 ({APP_VERSION})")
        act_elevate = None
        if card and card.online and (getattr(card, "is_admin", None) is False):
            act_elevate = menu.addAction("请求管理员高权限 (可控安装界面)")
        act_move_ch = menu.addAction(move_lbl)
        act_pwr = menu.addAction("单独关机/重启...")
        act_reset_ord = None
        if self.cfg.get("student_order"):
            menu.addSeparator()
            act_reset_ord = menu.addAction("恢复默认机位排序")

        chosen = menu.exec(global_pos)
        if chosen is None:
            return
        if act_clear_hand is not None and chosen == act_clear_hand:
            self._clear_student_hand(ip)
        elif chosen == act_rc:
            self._open_remote_control(ip, initial_mode="shared")
        elif chosen == act_rc_excl:
            self._open_remote_control(ip, initial_mode="exclusive")
        elif chosen == act_rc_view:
            self._open_remote_control(ip, initial_mode="view")
        elif chosen == act_chat:
            self._open_student_chat(ip)
        elif chosen == act_rename:
            self._rename_student(ip)
        elif chosen == act_msg:
            self._open_send_message([ip])
        elif chosen == act_open:
            self._open_target_dialog([ip])
        elif chosen == act_snap:
            self._quick_snapshot_student(ip, name)
        elif chosen == act_lock:
            self._lock_students([ip])
        elif chosen == act_unlock:
            self._unlock_students([ip])
        elif chosen == act_dist:
            self._distribute_files([ip])
        elif chosen == act_hw:
            self._collect_homework([ip])
        elif chosen == act_upd:
            self._push_student_update([ip])
        elif act_elevate is not None and chosen == act_elevate:
            self._request_student_elevate(ip)
        elif chosen == act_move_ch:
            self._move_students_to_channel(batch_keys)
        elif chosen == act_pwr:
            self._power_menu([ip])
        elif act_reset_ord is not None and chosen == act_reset_ord:
            self._reset_student_order()

    def _move_students_to_channel(self, keys: list[str], target_channel: int | None = None):
        """Migrate specific student PC(s) to another channel (UDP multicast + HTTP heartbeat redirect)
        and immediately remove them from the current channel's canvas & known_students view."""
        valid_keys = [k for k in (keys or []) if k in self.cards]
        if not valid_keys:
            return
        cur_ch = int(getattr(self, "channel", self.cfg.get("channel", 1)) or 1)
        if target_channel is None:
            default_ch = 1 if cur_ch != 1 else 2
            prompt = (
                f"将选中的 {len(valid_keys)} 台学生迁移至目标频道（1 ~ 32）：\n"
                f"（在线学生会自动关闭当前频道投屏并切换，离线学生将同步修改归属频道）"
            )
            ch, ok = QInputDialog.getInt(self, "切换学生频道", prompt, default_ch, 1, 32, 1)
            if not ok:
                return
            target_ch = int(ch)
        else:
            target_ch = max(1, min(32, int(target_channel)))
        if target_ch == cur_ch:
            return

        online_ips: list[str] = []
        moved_names: list[str] = []
        known = self.cfg.setdefault("known_students", {})
        cfg_dirty = False
        for k in valid_keys:
            card = self.cards.get(k)
            if card is None:
                continue
            moved_names.append(card.student_name or k)
            if card.online and not k.startswith("MAC:"):
                online_ips.append(k)
            mac = normalize_mac(card.mac) if card.mac else ""
            if mac and mac in known and isinstance(known[mac], dict):
                known[mac]["channel"] = target_ch
                cfg_dirty = True
            else:
                for rec in known.values():
                    if isinstance(rec, dict) and str(rec.get("ip") or "") == k:
                        rec["channel"] = target_ch
                        cfg_dirty = True

        if online_ips:
            if hasattr(self, "http_srv") and self.http_srv is not None:
                self.http_srv.set_student_channel_redirect(online_ips, cur_ch, target_ch, duration=10.0)
            if hasattr(self, "ctrl_sender") and self.ctrl_sender is not None:
                self.ctrl_sender.send("STOP_CAST", online_ips, repeat=2)
                self.ctrl_sender.send("UNLOCK_SCREEN", online_ips, repeat=1)
                self.ctrl_sender.send("SET_CHANNEL", online_ips, repeat=3, target_channel=target_ch)

        for k in valid_keys:
            card = self.cards.pop(k, None)
            self.selected_ips.discard(k)
            self._raised_hands.discard(k)
            if hasattr(self, "http_srv") and self.http_srv is not None and isinstance(getattr(self.http_srv, "students", None), dict):
                self.http_srv.students.pop(k, None)
            if card is not None:
                card.deleteLater()

        if cfg_dirty:
            save_config(self.cfg)
        self._relayout_cards()
        self._refresh_online_label()
        preview = "、".join(moved_names[:5]) + (" 等" if len(moved_names) > 5 else "")
        self._log(f"[频道迁移] 已将 {len(valid_keys)} 台学生（{preview}）从【频道 {cur_ch}】切至【频道 {target_ch}】。")

    def _quick_snapshot_student(self, ip: str, name: str):
        port = int(self.cfg.get("remote_ctrl_port", 12346))

        def _worker():
            try:
                jpg = urllib.request.urlopen(f"http://{ip}:{port}/screen.jpg", timeout=4.0).read()
                self.homework_dir.mkdir(parents=True, exist_ok=True)
                safe = "".join(c for c in name if c not in r'\/:*?"<>|') or ip
                out = self.homework_dir / f"{safe}_截屏_{datetime.now().strftime('%Y%m%d_%H%M%S')}.jpg"
                out.write_bytes(jpg)
                self.sig.file_uploaded.emit(name, str(out))
            except Exception:
                pass

        threading.Thread(target=_worker, daemon=True).start()

    def _on_ctrl_a_shortcut(self):
        fw = QApplication.focusWidget()
        if isinstance(fw, (QLineEdit, QTextEdit, QPlainTextEdit)):
            fw.selectAll()
            return
        self._select_all()

    def _on_zoom_shortcut(self, delta_zoom: float):
        fw = QApplication.focusWidget()
        if isinstance(fw, (QLineEdit, QTextEdit, QPlainTextEdit)):
            return
        if delta_zoom == 0.0:
            self._set_canvas_zoom(1.0)
        else:
            self._set_canvas_zoom(self._canvas_zoom + delta_zoom)

    def _on_canvas_wheel_zoom(self, angle_delta: int, anchor_vp_pos=None):
        steps = float(angle_delta) / 120.0
        step_delta = steps * CANVAS_ZOOM_STEP
        if abs(step_delta) < 0.02:
            step_delta = CANVAS_ZOOM_STEP if angle_delta > 0 else -CANVAS_ZOOM_STEP
        self._set_canvas_zoom(self._canvas_zoom + step_delta, anchor_vp_pos=anchor_vp_pos)

    def _set_canvas_zoom(self, new_zoom: float, anchor_vp_pos=None, persist: bool = True):
        old_z = getattr(self, "_canvas_zoom", 1.0)
        z = _clamp_canvas_zoom(new_zoom)
        if abs(z - old_z) < 0.005:
            return
        # Capture logical content point under cursor so zooming stays anchored to mouse position
        hbar = self.scroll.horizontalScrollBar() if hasattr(self, "scroll") else None
        vbar = self.scroll.verticalScrollBar() if hasattr(self, "scroll") else None
        anchor_content = None
        if anchor_vp_pos is not None and hbar is not None and vbar is not None and old_z > 0:
            ax, ay = float(anchor_vp_pos.x()), float(anchor_vp_pos.y())
            anchor_content = ((hbar.value() + ax) / old_z, (vbar.value() + ay) / old_z, ax, ay)

        self._canvas_zoom = z
        self.cfg["canvas_zoom"] = z
        if hasattr(self, "grid_host"):
            self.grid_host.zoom_scale = z
        if hasattr(self, "btn_zoom_reset"):
            self.btn_zoom_reset.setText(f"{int(round(z * 100))}%")
            if abs(z - 1.0) > 0.005:
                self.btn_zoom_reset.setStyleSheet(
                    "QPushButton { background: #EAF3FF; color: #007AFF; border: 1px solid #007AFF; border-radius: 7px; padding: 4px 10px; font-weight: 600; }"
                    "QPushButton:hover { background: #D9EBFF; }"
                )
            else:
                self.btn_zoom_reset.setStyleSheet("")

        for card in self.cards.values():
            card.set_zoom(z)
        self._relayout_cards()

        if anchor_content is not None and hbar is not None and vbar is not None:
            cx, cy, ax, ay = anchor_content
            hbar.setValue(max(0, int(round(cx * z - ax))))
            vbar.setValue(max(0, int(round(cy * z - ay))))

        if persist:
            tmr = getattr(self, "_zoom_save_timer", None)
            if tmr is not None:
                tmr.start()
            else:
                save_config(self.cfg)

    def _is_free_layout(self) -> bool:
        return str(self.cfg.get("student_layout_mode") or "grid") == "free"

    def _refresh_layout_mode_btn(self):
        btn = getattr(self, "btn_layout_mode", None)
        if btn is None:
            return
        if self._is_free_layout():
            btn.setText("自定义布局: 开")
            btn.setToolTip("当前为自定义位置模式（不遵循网格，可自由拖放到画布任意位置；拖到他人卡片上直接互换位置）；点击切换回网格排列")
            btn.setStyleSheet(
                "QPushButton { background: #EAF3FF; color: #007AFF; border: 1px solid #007AFF; border-radius: 7px; padding: 4px 10px; font-weight: 600; }"
                "QPushButton:hover { background: #D9EBFF; }"
            )
        else:
            btn.setText("自定义布局")
            btn.setToolTip("当前为网格排列（拖拽到他人卡片上直接互换位置）；点击切换为自定义位置模式（不遵循网格）")
            btn.setStyleSheet("")

    def _toggle_layout_mode(self):
        self._set_layout_mode("grid" if self._is_free_layout() else "free")

    def _set_layout_mode(self, mode: str):
        clean = "free" if mode == "free" else "grid"
        if clean == "free":
            # Seed any cards without saved free positions from their logical 1.0x coordinates so nothing jumps!
            free_pos = self.cfg.setdefault("student_free_positions", {})
            z = getattr(self, "_canvas_zoom", 1.0) or 1.0
            cols = max(2, (self.scroll.viewport().width() - 36) // 258) if hasattr(self, "scroll") else 4
            for idx, k in enumerate(self._sorted_card_keys()):
                c = self.cards[k]
                oid = self._card_order_id(c)
                if oid not in free_pos:
                    cx, cy = int(round(c.x() / z)), int(round(c.y() / z))
                    if cx >= 10 and cy >= 10 and c.isVisible():
                        free_pos[oid] = [cx, cy]
                    else:
                        free_pos[oid] = [20 + (idx % cols) * 258, 18 + (idx // cols) * 206]
        self.cfg["student_layout_mode"] = clean
        save_config(self.cfg)
        self._refresh_layout_mode_btn()
        self._relayout_cards()
        if clean == "free":
            self._log("已切换为【自定义布局】模式：可自由拖拽到任意位置，拖到他人卡片上可直接互换位置（重启后保持不变）。")
        else:
            self._log("已切换为【网格排列】模式：拖拽到他人卡片上可直接互换位置。")

    def _align_free_positions_to_grid(self):
        free_pos = self.cfg.setdefault("student_free_positions", {})
        cols = max(2, (self.scroll.viewport().width() - 36) // 258) if hasattr(self, "scroll") else 4
        for idx, k in enumerate(self._sorted_card_keys()):
            oid = self._card_order_id(self.cards[k])
            free_pos[oid] = [20 + (idx % cols) * 258, 18 + (idx // cols) * 206]
        save_config(self.cfg)
        self._relayout_cards()
        self._log("已将自定义布局中的学生卡片按当前窗口宽度整齐对齐。")

    def _on_blank_context_menu(self, global_pos):
        menu = QMenu(self)
        menu.setStyleSheet(APPLE_MENU_STYLE)
        act_all = menu.addAction("全选学生机 (Ctrl+A)")
        act_none = menu.addAction("取消所有选择")
        menu.addSeparator()
        is_free = self._is_free_layout()
        act_toggle_mode = menu.addAction("切换为网格排列" if is_free else "切换为自定义布局（不遵循网格）")
        act_align = menu.addAction("按网格整齐对齐当前卡片位置") if is_free else None
        act_zoom_reset = None
        if abs(getattr(self, "_canvas_zoom", 1.0) - 1.0) > 0.005:
            act_zoom_reset = menu.addAction("恢复画布默认缩放 (100%)")
        act_reset = None
        if self.cfg.get("student_order"):
            act_reset = menu.addAction("恢复默认机位排序")
        chosen = menu.exec(global_pos)
        if chosen == act_all:
            self._select_all()
        elif chosen == act_none:
            self._select_none()
        elif chosen == act_toggle_mode:
            self._toggle_layout_mode()
        elif act_align is not None and chosen == act_align:
            self._align_free_positions_to_grid()
        elif act_zoom_reset is not None and chosen == act_zoom_reset:
            self._set_canvas_zoom(1.0)
        elif act_reset is not None and chosen == act_reset:
            self._reset_student_order()

    def _select_all(self):
        self.selected_ips = set(self.cards.keys())
        for c in self.cards.values():
            c.set_selected(True)
        self._refresh_online_label()

    def _select_none(self):
        if not self.selected_ips:
            return
        self.selected_ips.clear()
        for c in self.cards.values():
            c.set_selected(False)
        self._refresh_online_label()

    def _on_card_clicked(self, ip: str, modifiers=Qt.NoModifier):
        if ip not in self.cards:
            return
        is_multi = bool(modifiers & (Qt.ControlModifier | Qt.MetaModifier))
        if is_multi:
            # Ctrl+Click toggles this card while preserving other selected cards
            if ip in self.selected_ips:
                self.selected_ips.remove(ip)
                self.cards[ip].set_selected(False)
            else:
                self.selected_ips.add(ip)
                self.cards[ip].set_selected(True)
        else:
            # Default: single-select only the clicked card
            for old_k in list(self.selected_ips):
                if old_k != ip and old_k in self.cards:
                    self.cards[old_k].set_selected(False)
            self.selected_ips = {ip}
            self.cards[ip].set_selected(True)
        self._refresh_online_label()

    @staticmethod
    def _card_order_id(card: StudentCard) -> str:
        if card.mac:
            return f"MAC:{normalize_mac(card.mac) or card.mac}"
        if card.raw_name:
            return f"NAME:{card.raw_name}"
        return f"IP:{card.ip}"

    def _student_peer_key(self, ip: str, mac: str = "", raw_name: str = "") -> str:
        norm_mac = normalize_mac(mac)
        if not norm_mac and ip in self.cards and self.cards[ip].mac:
            norm_mac = normalize_mac(self.cards[ip].mac)
        if norm_mac:
            return f"MAC:{norm_mac}"
        rn = raw_name or (self.cards[ip].raw_name if ip in self.cards else "")
        if rn:
            return f"NAME:{rn}"
        return f"IP:{ip}"

    def _sorted_card_keys(self) -> list[str]:
        saved_order = self.cfg.get("student_order") or []
        order_map = {oid: i for i, oid in enumerate(saved_order)}

        def _sort_key(k: str):
            c = self.cards[k]
            oid = self._card_order_id(c)
            if oid in order_map:
                # Preserve exact teacher-customized seating order across online/offline & restarts
                return (0, order_map[oid], 0, c.student_name, k)
            if c.online and c.hand_raised:
                tier = 0
            elif c.online:
                tier = 1
            else:
                tier = 2
            return (1 if order_map else 0, 0, tier, c.student_name, k)

        return sorted(self.cards.keys(), key=_sort_key)

    def _on_card_reordered(self, src_key: str, dst_key: str):
        """Directly SWAP two student cards' positions (NOT shift/insert) in BOTH Grid mode and Free-Layout mode!"""
        if src_key == dst_key or src_key not in self.cards or dst_key not in self.cards:
            return
        src_oid = self._card_order_id(self.cards[src_key])
        dst_oid = self._card_order_id(self.cards[dst_key])

        if TeacherMainWindow._is_free_layout(self):
            free_pos = self.cfg.setdefault("student_free_positions", {})
            c_src = self.cards[src_key]
            c_dst = self.cards[dst_key]
            p_src = list(free_pos.get(src_oid) or [max(16, c_src.x()), max(16, c_src.y())])
            p_dst = list(free_pos.get(dst_oid) or [max(16, c_dst.x()), max(16, c_dst.y())])
            # Direct exact coordinate swap
            free_pos[src_oid] = [int(p_dst[0]), int(p_dst[1])]
            free_pos[dst_oid] = [int(p_src[0]), int(p_src[1])]
            save_config(self.cfg)
            self._relayout_cards()
            self._log(
                f"已直接互换自定义位置：{c_src.student_name} <-> {c_dst.student_name}（重启后保持不变）"
            )
            return

        # Grid mode: direct index swap (other cards stay strictly in place!)
        vis_keys = self._sorted_card_keys()
        vis_oids = [self._card_order_id(self.cards[k]) for k in vis_keys]
        if src_oid not in vis_oids or dst_oid not in vis_oids:
            return
        src_idx = vis_oids.index(src_oid)
        dst_idx = vis_oids.index(dst_oid)
        vis_oids[src_idx], vis_oids[dst_idx] = vis_oids[dst_idx], vis_oids[src_idx]

        # Keep any previously saved IDs that are not currently visible appended at the end
        old_saved = [x for x in (self.cfg.get("student_order") or []) if x not in vis_oids]
        self.cfg["student_order"] = vis_oids + old_saved
        save_config(self.cfg)
        self._relayout_cards()
        self._log(
            f"已直接互换机位位置：{self.cards[src_key].student_name} <-> {self.cards[dst_key].student_name}（重启后保持不变）"
        )

    def _on_card_dropped_on_canvas(self, src_key: str, x: int, y: int):
        """Free-layout mode: place dragged card at arbitrary (x, y) coordinate on canvas (stored in logical 1.0x coords)."""
        if not TeacherMainWindow._is_free_layout(self) or src_key not in self.cards:
            return
        card = self.cards[src_key]
        oid = self._card_order_id(card)
        z = getattr(self, "_canvas_zoom", 1.0) or 1.0
        lx = max(16, int(round(x / z)))
        ly = max(16, int(round(y / z)))
        free_pos = self.cfg.setdefault("student_free_positions", {})
        free_pos[oid] = [lx, ly]
        save_config(self.cfg)
        card.move(int(round(lx * z)), int(round(ly * z)))
        card.raise_()
        self._update_free_canvas_bounds()
        self._log(f"已自定义机位位置：{card.student_name} -> ({lx}, {ly})")

    def _reset_student_order(self):
        self.cfg["student_order"] = []
        save_config(self.cfg)
        self._relayout_cards()
        self._log("已恢复默认学生机位排序。")

    def _reposition_floating_popups(self):
        screen = QGuiApplication.primaryScreen()
        if not screen:
            return
        avail = screen.availableGeometry()
        y_cursor = avail.bottom() - 14
        visible_popups = [p for p in list(self._floating_hands.values()) if p.isVisible()] + [
            p for p in list(self._floating_msgs.values()) if p.isVisible()
        ]
        for pop in visible_popups:
            pop.adjustSize()
            x = avail.right() - pop.width() - 16
            y = y_cursor - pop.height()
            if y < avail.top() + 20:
                y = avail.top() + 20
            pop.move(x, y)
            y_cursor = y - 10

    def _show_hand_raise_popup(self, ip: str, disp_name: str, hand_msg: str):
        ts = time.time()
        pop = self._floating_hands.get(ip)
        if pop is None:
            pop = FloatingHandRaisePopup(ip, disp_name, hand_msg, ts)
            pop.remote_control_requested.connect(self._open_remote_control)
            pop.open_chat_requested.connect(self._open_student_chat)
            pop.clear_hand_requested.connect(self._clear_student_hand)
            pop.focus_student_requested.connect(self._focus_student_card)
            pop.dismissed.connect(self._on_floating_popup_dismissed)
            self._floating_hands[ip] = pop
        else:
            pop.update_hand(ip, disp_name, hand_msg, ts)
        pop.show()
        pop.raise_()
        self._reposition_floating_popups()

    def _dismiss_hand_raise_popup(self, ip: str):
        pop = self._floating_hands.get(ip)
        if pop is not None and pop.isVisible():
            pop.hide()
            self._reposition_floating_popups()

    def _focus_student_card(self, ip: str):
        if self.isMinimized() or not self.isVisible():
            self.showNormal()
        self.raise_()
        self.activateWindow()
        card = self.cards.get(ip)
        if card is not None:
            self._on_card_clicked(ip)
            try:
                self.scroll.ensureWidgetVisible(card, 32, 32)
            except Exception:
                pass

    def _find_card_for_peer(self, peer_key: str, ip: str) -> StudentCard | None:
        if ip and ip in self.cards:
            return self.cards[ip]
        for c in self.cards.values():
            if self._card_order_id(c) == peer_key:
                return c
        return None

    def _on_student_chat_received(self, msg: dict):
        ip = str(msg.get("ip") or "").strip()
        raw_name = str(msg.get("name") or ip).strip()
        mac = normalize_mac(str(msg.get("mac") or ""))
        text = str(msg.get("text") or "").strip()
        ts = float(msg.get("ts") or time.time())
        if not text:
            return
        if "student_note" in msg:
            self._save_student_self_note(ip, raw_name, mac, str(msg.get("student_note") or ""))
        peer_key = self._student_peer_key(ip, mac=mac, raw_name=raw_name)
        disp_name = self._resolve_student_name(ip, raw_name)
        entry = self.chat_store.append(peer_key, "student", text, ts=ts, sender_name=disp_name)
        self._log(f"[学生消息] {disp_name} ({ip})：{text}")
        if hasattr(self, "daily_archive"):
            self.daily_archive.record("student_dm", {"role": "student", "sender": disp_name, "peer": peer_key, "text": text}, ts=ts, event_id=entry["id"])

        # If full chat dialog is already open for this student, append live & clear unread
        dlg = self._chat_dlgs.get(peer_key)
        if dlg is not None and dlg.isVisible():
            dlg.ip = ip or dlg.ip
            dlg.append_message(entry)
            dlg.raise_()
            return

        # Track unread badge on student card
        self._unread_chats[peer_key] = self._unread_chats.get(peer_key, 0) + 1
        card = self._find_card_for_peer(peer_key, ip)
        if card is not None:
            card.set_unread_chat_count(self._unread_chats[peer_key])

        # Show or update non-intrusive floating notification popup (click to open dialog, or reply directly!)
        pop = self._floating_msgs.get(peer_key)
        if pop is None:
            pop = FloatingStudentMsgPopup(peer_key, ip, disp_name, text, ts)
            pop.open_chat_requested.connect(self._open_student_chat_by_peer)
            pop.reply_submitted.connect(self._send_teacher_chat_reply)
            pop.dismissed.connect(self._on_floating_popup_dismissed)
            self._floating_msgs[peer_key] = pop
        else:
            pop.update_message(ip, disp_name, text, ts)
        pop.show()
        self._reposition_floating_popups()

    def _on_floating_popup_dismissed(self, peer_key: str):
        self._reposition_floating_popups()

    def _open_student_chat(self, key: str):
        card = self.cards.get(key)
        if not card:
            return
        peer_key = self._card_order_id(card)
        self._open_student_chat_by_peer(peer_key, card.ip)

    def _open_student_chat_by_peer(self, peer_key: str, ip: str):
        # Hide floating toast if currently displayed
        pop = self._floating_msgs.get(peer_key)
        if pop is not None and pop.isVisible():
            pop.hide()
            self._reposition_floating_popups()

        # Clear unread counter & card badge
        self._unread_chats.pop(peer_key, None)
        card = self._find_card_for_peer(peer_key, ip)
        if card is not None:
            card.set_unread_chat_count(0)
            ip = card.ip
            disp_name = card.student_name
        else:
            disp_name = self._resolve_student_name(ip, ip)

        msgs = self.chat_store.get_messages(peer_key)
        dlg = self._chat_dlgs.get(peer_key)
        if dlg is not None and dlg.isVisible():
            dlg.ip = ip
            dlg.set_messages(msgs)
            dlg.raise_()
            dlg.activateWindow()
            dlg.ed_input.setFocus()
            return

        dlg = TeacherChatDialog(peer_key, ip, disp_name, msgs, self)
        dlg.reply_submitted.connect(self._send_teacher_chat_reply)
        self._chat_dlgs[peer_key] = dlg
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()
        dlg.ed_input.setFocus()

    def _send_teacher_chat_reply(self, peer_key: str, ip: str, reply_text: str):
        clean = str(reply_text or "").strip()
        if not clean:
            return
        card = self._find_card_for_peer(peer_key, ip)
        target_ip = card.ip if (card is not None and not card.ip.startswith("MAC:")) else ip
        disp_name = card.student_name if card is not None else target_ip
        now_ts = time.time()
        entry = self.chat_store.append(peer_key, "teacher", clean, ts=now_ts, sender_name="老师")
        if target_ip and not target_ip.startswith("MAC:"):
            self.ctrl_sender.send(
                "TEACHER_CHAT",
                [target_ip],
                repeat=3,
                text=clean,
                sender_name="老师",
                msg_id=entry["id"],
            )
        self._unread_chats.pop(peer_key, None)
        if card is not None:
            card.set_unread_chat_count(0)
        dlg = self._chat_dlgs.get(peer_key)
        if dlg is not None and dlg.isVisible():
            dlg.append_message(entry)
        self._log(f"[回复学生] -> {disp_name} ({target_ip})：{clean}")
        if hasattr(self, "daily_archive"):
            self.daily_archive.record("student_dm", {"role": "teacher", "sender": "老师", "peer": disp_name, "text": clean}, ts=now_ts, event_id=entry["id"])

    def _on_student_updated(self, info: dict):
        cur_ch = int(getattr(self, "channel", self.cfg.get("channel", 1)) or 1)
        raw_hb_ch = info.get("channel")
        if raw_hb_ch is not None:
            try:
                if int(raw_hb_ch) != cur_ch:
                    return
            except Exception:
                pass
        ip = info["ip"]
        raw_name = info.get("name", ip)
        hb_mac = normalize_mac(str(info.get("mac", "") or ""))
        note_changed = False
        if "student_note" in info:
            note_changed = self._save_student_self_note(ip, raw_name, hb_mac, str(info.get("student_note") or ""))
        t_note = self._get_teacher_note(ip, raw_name)
        s_note = self._get_student_note(ip, raw_name, mac=hb_mac)
        disp_name = self._resolve_student_name(ip, raw_name)
        need_relayout = False

        # If this student previously existed as an offline card under a different key (MAC:... or old DHCP IP), migrate it!
        if ip not in self.cards:
            migrated_key = None
            for old_k, old_c in list(self.cards.items()):
                if not old_c.online and ((hb_mac and old_c.mac == hb_mac) or (raw_name and old_c.raw_name == raw_name)):
                    migrated_key = old_k
                    break
            if migrated_key is not None:
                card = self.cards.pop(migrated_key)
                if migrated_key in self.selected_ips:
                    self.selected_ips.discard(migrated_key)
                    self.selected_ips.add(ip)
                card.ip = ip
                self.cards[ip] = card
                need_relayout = True
                self._log(f"学生上线：{disp_name} ({ip})")
            else:
                self._create_card(ip, disp_name, raw_name, online=True, mac=hb_mac)
                need_relayout = True
                self._log(f"学生上线：{disp_name} ({ip})")
        elif not self.cards[ip].online:
            need_relayout = True
            self._log(f"学生重新上线：{disp_name} ({ip})")

        hand_now = bool(info.get("hand_raised", False))
        hand_before = ip in self._raised_hands
        if hand_now and not hand_before:
            self._raised_hands.add(ip)
            need_relayout = True
            msg = str(info.get("hand_msg", "") or "").strip()
            msg_part = f"：{msg}" if msg else ""
            self._log(f"[举手] 学生举手提问：{disp_name} ({ip}){msg_part}")
            self._show_hand_raise_popup(ip, disp_name, msg)
            self.tray.showMessage(
                "学生举手提问",
                f"{disp_name} ({ip}) 举手了{msg_part}",
                QSystemTrayIcon.Information,
                4000,
            )
        elif hand_now and hand_before:
            pop = self._floating_hands.get(ip)
            if pop is not None and pop.isVisible():
                msg = str(info.get("hand_msg", "") or "").strip()
                if pop.student_name != disp_name or pop.hand_msg != msg:
                    pop.update_hand(ip, disp_name, msg, time.time())
                    self._reposition_floating_popups()
        elif not hand_now and hand_before:
            self._raised_hands.discard(ip)
            self._dismiss_hand_raise_popup(ip)
            need_relayout = True

        # Remember student MAC address, channel & laptop/Wi-Fi flags for Wake-on-LAN & scheduled power exemptions
        hb_laptop = bool(info.get("is_laptop", False)) if "is_laptop" in info else None
        hb_wifi = bool(info.get("is_wifi", False)) if "is_wifi" in info else None
        if hb_mac:
            self._remember_student_mac(hb_mac, ip, raw_name, is_laptop=hb_laptop, is_wifi=hb_wifi, channel=cur_ch)
        elif ip not in self._mac_resolved_ips:
            self._mac_resolved_ips.add(ip)
            threading.Thread(target=self._resolve_and_remember_mac, args=(ip, raw_name, cur_ch), daemon=True).start()

        # Auto-sync local scheduled power plans whenever a student connects with an older schedule version
        cur_pver = str(self.cfg.get("power_schedules_ver") or "")
        stu_pver = str(info.get("power_sched_ver") or "")
        if cur_pver and stu_pver != cur_pver:
            now_m = time.monotonic()
            if now_m - self._power_sched_sync_ts.get(ip, 0.0) >= 8.0:
                self._power_sched_sync_ts[ip] = now_m
                self._broadcast_power_schedules([ip])

        # Check pending remote update completion
        upd_rec = self._pending_updates.get(ip)
        if upd_rec is not None:
            cur_ver = str(info.get("ver") or "")
            if parse_version_tuple(cur_ver) >= parse_version_tuple(upd_rec["target_ver"]):
                self._pending_updates.pop(ip, None)
                self._log(f"[更新完成] {disp_name} ({ip}) 已从 {upd_rec.get('from_ver', '旧版')} 成功升级至 {cur_ver}！")

        self.cards[ip].update_info(info, display_name=disp_name, teacher_note=t_note, student_note=s_note)
        open_rc = self._open_remote_dialogs.get(ip)
        if open_rc is not None:
            try:
                open_rc._on_student_admin_state(bool(info.get("admin", False)))
            except Exception:
                pass

        # If student updated their self-remark while grouping is active, refresh Teacher console & classmates!
        if note_changed:
            if self._group_dlg is not None and self._group_dlg.isVisible():
                self._group_dlg.refresh_from_state(initial_reveal=False)
            with self._group_lock:
                _act = bool((self.cfg.get("active_grouping") or {}).get("active"))
                _sid = str((self.cfg.get("active_grouping") or {}).get("session_id") or "")
            if _act:
                self.ctrl_sender.send("GROUP_STATE_CHANGED", ["ALL"], repeat=1, session_id=_sid)

        # Keep temporary grouping badge & student state synced across reconnects / restarts
        with self._group_lock:
            grp_st = dict(self.cfg.get("active_grouping") or {})
        if grp_st.get("active"):
            oid = self._card_order_id(self.cards[ip])
            gnames = list(grp_st.get("group_names") or [])
            gcount = max(2, int(grp_st.get("group_count", len(gnames) or 4)))
            colors = [GROUP_PALETTE[i % len(GROUP_PALETTE)] for i in range(gcount)]
            assignments = grp_st.get("assignments") or {}
            sid = str(grp_st.get("session_id") or "")
            if oid in assignments:
                gi = int(assignments[oid])
                gn = gnames[gi] if 0 <= gi < len(gnames) else f"第 {gi + 1} 组"
                col = colors[gi % len(colors)]
                self.cards[ip].set_group_badge(gn, col)
                if ip not in self._group_synced_ips:
                    self._group_synced_ips.add(ip)
                    self.ctrl_sender.send(
                        "GROUP_SYNC",
                        [ip],
                        repeat=2,
                        session_id=sid,
                        group_index=gi,
                        group_name=gn,
                        group_color=col,
                        members=self._group_members_names(grp_st, gi, for_students=True),
                        mode=str(grp_st.get("mode") or "teacher_auto"),
                    )
            elif grp_st.get("mode") == "student_draw" and ip not in self._group_synced_ips:
                self._group_synced_ips.add(ip)
                self.ctrl_sender.send(
                    "GROUP_DRAW_OPEN",
                    [ip],
                    repeat=2,
                    session_id=sid,
                    group_names=gnames,
                    group_colors=colors,
                    draw_url=f"http://{self.cfg['teacher_ip']}:{self.cfg['http_port']}/api/group_draw",
                )
            elif grp_st.get("mode") == "free_team" and ip not in self._group_synced_ips:
                self._group_synced_ips.add(ip)
                base = f"http://{self.cfg['teacher_ip']}:{self.cfg['http_port']}"
                self.ctrl_sender.send(
                    "GROUP_FREE_TEAM_OPEN",
                    [ip],
                    repeat=2,
                    session_id=sid,
                    team_size_mode=str(grp_st.get("team_size_mode") or "fixed"),
                    team_min_size=int(grp_st.get("team_min_size", 2)),
                    team_max_size=int(grp_st.get("team_max_size", 0)),
                    state_url=f"{base}/api/group_state",
                    action_url=f"{base}/api/group_team_action",
                    chat_url=f"{base}/api/group_chat",
                    auto_popup=False,
                )
        else:
            self.cards[ip].set_group_badge("", "")

        if need_relayout:
            self._relayout_cards()
        self._refresh_online_label()

        # Auto-sync late-booting or rebooted students into active 60FPS cast or black-screen lock!
        # + Active anti-mirror watchdog: if demoed/remotely-controlled student ever reports "收看投屏", kill it immediately!
        st = info.get("state", "在线")
        now = time.time()
        is_excluded_cast_student = bool(
            (self._demo_student_ip and ip == self._demo_student_ip)
            or (ip in self._open_remote_dialogs)
        )
        if self.media.is_casting and is_excluded_cast_student:
            if st.startswith("收看投屏") and now - self._resync_ts.get(ip, 0.0) >= 2.0:
                self._resync_ts[ip] = now
                self.ctrl_sender.send("STOP_CAST", [ip], repeat=2)
        elif now - self._resync_ts.get(ip, 0.0) >= 6.0:
            if (
                self.media.is_casting
                and self._active_cast_targets
                and ("ALL" in self._active_cast_targets or ip in self._active_cast_targets)
                and not st.startswith("收看投屏")
                and st != "在线(已关投屏)"
            ):
                self._resync_ts[ip] = now
                self._send_start_cast(
                    [ip],
                    force_fullscreen=self.cfg["force_fullscreen"],
                    with_audio=True,
                    repeat=2,
                )
            elif (
                not self.media.is_casting
                and self._active_lock_targets
                and ("ALL" in self._active_lock_targets or ip in self._active_lock_targets)
                and st != "黑屏安静"
            ):
                self._resync_ts[ip] = now
                self.ctrl_sender.send(
                    "LOCK_SCREEN",
                    [ip],
                    repeat=2,
                    text="老师已开启黑屏安静，请专注听讲",
                    unlock_password=self.cfg.get("unlock_password", "admin"),
                )

    def _find_free_slot(self, occupied: list[tuple[int, int]], cols: int) -> tuple[int, int]:
        """Find first non-overlapping default slot (x, y) for a newly online student in free-layout mode."""
        for slot in range(max(len(occupied) + 4, 24)):
            cx = 20 + (slot % cols) * 258
            cy = 18 + (slot // cols) * 206
            clash = any(abs(cx - ox) < 220 and abs(cy - oy) < 170 for ox, oy in occupied)
            if not clash:
                return cx, cy
        return 20, 18 + (len(occupied) // max(1, cols) + 1) * 206

    def _update_free_canvas_bounds(self):
        if not hasattr(self, "grid_host") or not hasattr(self, "scroll"):
            return
        max_r = max(200, self.scroll.viewport().width())
        max_b = max(140, self.scroll.viewport().height())
        for c in self.cards.values():
            max_r = max(max_r, c.x() + c.width() + 180)
            max_b = max(max_b, c.y() + c.height() + 180)
        self.grid_host.setMinimumSize(max_r, max_b)

    def _relayout_cards(self):
        while self.grid_layout.count():
            self.grid_layout.takeAt(0)
        z = getattr(self, "_canvas_zoom", 1.0) or 1.0
        sp = max(6, int(round(16 * z)))
        mx = max(8, int(round(20 * z)))
        my = max(8, int(round(18 * z)))
        self.grid_layout.setSpacing(sp)
        self.grid_layout.setContentsMargins(mx, my, mx, my)
        card_w = max(120, int(round(242 * z)))
        vp_w = self.scroll.viewport().width() if hasattr(self, "scroll") else 1020
        cols = max(1, (vp_w - 2 * mx + sp) // (card_w + sp))
        if self._is_free_layout():
            self.grid_host.free_layout_mode = True
            self.grid_host.zoom_scale = z
            self.grid_layout.setEnabled(False)
            free_pos = self.cfg.setdefault("student_free_positions", {})
            occupied: list[tuple[int, int]] = []
            for k, c in self.cards.items():
                oid = self._card_order_id(c)
                if oid in free_pos and isinstance(free_pos[oid], (list, tuple)) and len(free_pos[oid]) == 2:
                    occupied.append((int(free_pos[oid][0]), int(free_pos[oid][1])))
            dirty = False
            logical_cols = max(2, (vp_w - 36) // 258)
            placed: list[tuple[int, int]] = []
            for ip in self._sorted_card_keys():
                card = self.cards[ip]
                oid = self._card_order_id(card)
                pos = free_pos.get(oid)
                if isinstance(pos, (list, tuple)) and len(pos) == 2:
                    lx, ly = max(16, int(pos[0])), max(16, int(pos[1]))
                    # De-overlap exact/near-exact accidental stacking so no card completely hides another
                    if any(abs(lx - ox) < 24 and abs(ly - oy) < 24 for ox, oy in placed):
                        lx, ly = self._find_free_slot(placed, logical_cols)
                        free_pos[oid] = [lx, ly]
                        dirty = True
                else:
                    lx, ly = self._find_free_slot(occupied + placed, logical_cols)
                    free_pos[oid] = [lx, ly]
                    occupied.append((lx, ly))
                    dirty = True
                placed.append((lx, ly))
                if card.parent() is not self.grid_host:
                    card.setParent(self.grid_host)
                card.move(int(round(lx * z)), int(round(ly * z)))
                card.show()
            if dirty:
                save_config(self.cfg)
            self._update_free_canvas_bounds()
            self.grid_host.update()
            return

        self.grid_host.free_layout_mode = False
        self.grid_host.zoom_scale = z
        self.grid_host.setMinimumSize(0, 0)
        self.grid_layout.setEnabled(True)
        for idx, ip in enumerate(self._sorted_card_keys()):
            self.grid_layout.addWidget(self.cards[ip], idx // cols, idx % cols)
            self.cards[ip].show()
        self.grid_host.update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_sidebar_width()
        if hasattr(self, "cards") and self.cards:
            self._relayout_cards()

    def _remember_student_mac(
        self,
        mac: str,
        ip: str,
        raw_name: str,
        is_laptop: bool | None = None,
        is_wifi: bool | None = None,
        channel: int | None = None,
    ):
        card = self.cards.get(ip)
        if card and not card.mac:
            card.mac = mac
        # Upgrade any saved custom order / chat key from NAME/IP to stable MAC key!
        mac_oid = f"MAC:{mac}"
        order = self.cfg.get("student_order")
        order_changed = False
        if isinstance(order, list) and order:
            for alt in (f"NAME:{raw_name}", f"IP:{ip}"):
                if alt in order:
                    if mac_oid in order:
                        order.remove(alt)
                    else:
                        order[order.index(alt)] = mac_oid
                    order_changed = True
        free_pos = self.cfg.get("student_free_positions")
        if isinstance(free_pos, dict) and free_pos:
            for alt in (f"NAME:{raw_name}", f"IP:{ip}"):
                if alt in free_pos:
                    if mac_oid not in free_pos:
                        free_pos[mac_oid] = free_pos.pop(alt)
                    else:
                        free_pos.pop(alt, None)
                    order_changed = True
        for alt in (f"NAME:{raw_name}", f"IP:{ip}"):
            self.chat_store.migrate_peer(alt, mac_oid)
        # Upgrade any active grouping key from NAME/IP to stable MAC key so restarts preserve group assignment!
        with self._group_lock:
            grp_st = self.cfg.get("active_grouping")
            if isinstance(grp_st, dict) and grp_st.get("active"):
                asgn = grp_st.get("assignments") or {}
                meta = grp_st.get("student_meta") or {}
                for alt in (f"NAME:{raw_name}", f"IP:{ip}"):
                    if alt in asgn and mac_oid not in asgn:
                        asgn[mac_oid] = asgn.pop(alt)
                        order_changed = True
                    if alt in meta and mac_oid not in meta:
                        meta[mac_oid] = meta.pop(alt)
                        order_changed = True
        known = self.cfg.setdefault("known_students", {})
        prev = known.get(mac) or {}
        new_laptop = prev.get("is_laptop", False) if is_laptop is None else bool(is_laptop)
        new_wifi = prev.get("is_wifi", False) if is_wifi is None else bool(is_wifi)
        ch = max(1, min(32, int(channel if channel is not None else getattr(self, "channel", self.cfg.get("channel", 1)) or 1)))
        if (
            order_changed
            or not prev
            or prev.get("ip") != ip
            or prev.get("name") != raw_name
            or prev.get("is_laptop") != new_laptop
            or prev.get("is_wifi") != new_wifi
            or prev.get("channel") != ch
        ):
            known[mac] = {
                "mac": mac,
                "ip": ip,
                "name": raw_name,
                "channel": ch,
                "is_laptop": new_laptop,
                "is_wifi": new_wifi,
            }
            save_config(self.cfg)

    def _resolve_and_remember_mac(self, ip: str, raw_name: str, channel: int | None = None):
        mac = resolve_mac_via_arp(ip)
        if mac:
            self._remember_student_mac(mac, ip, raw_name, channel=channel)

    def _refresh_online_label(self):
        online_cnt = sum(1 for c in self.cards.values() if c.online)
        offline_cnt = len(self.cards) - online_cnt
        sel = len(self.selected_ips)
        hands = len(self._raised_hands)
        self.pill_online.setText(f"在线 {online_cnt}")
        self.pill_offline.setText(f"离线 {offline_cnt}")
        self.pill_offline.setVisible(offline_cnt > 0)
        self.pill_hand.setText(f"举手 {hands}")
        self.pill_hand.setVisible(hands > 0)
        hint = f"已选中 {sel} 台学生机" if sel else "未选中时默认操作全班在线学生"
        self.online_lbl.setText(hint)
        if not getattr(self, "_sidebar_visible", True) and hasattr(self, "recorder") and hasattr(self, "media"):
            self._refresh_status_bar()

    def _on_file_uploaded(self, student: str, path_str: str):
        self._log(f"收到作业 [{student}]：{Path(path_str).name}（目录：{self.homework_dir}）")
        if hasattr(self, "daily_archive"):
            p = Path(path_str)
            try:
                sz = int(p.stat().st_size) if p.exists() else 0
            except Exception:
                sz = 0
            self.daily_archive.record("homework_upload", {"student": student, "filename": p.name, "path": str(p), "size": sz})

    def _refresh_status_bar(self):
        parts = []
        # Always put recording duration FIRST so cast bandwidth details never push it off-screen!
        if self.recorder.is_recording or self._rec_paused:
            rs = self._last_rec_stat
            dur_str = self._get_rec_elapsed_str()
            cur_bytes = self._rec_paused_bytes + (self.recorder.current_record_bytes if self.recorder.is_recording else 0)
            cur_mb = cur_bytes / (1024 * 1024)
            lim_mb = max(0, int(self.cfg.get("record_max_mb", 700)))
            sz_part = f" · {cur_mb:.1f}/{lim_mb} MB" if lim_mb > 0 else (f" · {cur_mb:.1f} MB" if cur_mb > 0 else "")
            seg_part = f" · 第{self._rec_seg_index}段" if self._rec_seg_index > 1 else ""
            rr_now = normalize_capture_region(self.cfg.get("record_region"))
            r_src = f"划区 {rr_now[2]}x{rr_now[3]}" if rr_now else f"显示器 #{self._active_rec_mon_idx}"
            if self._rec_paused:
                parts.append(f"[录屏已暂停] 累计时长 {dur_str}{seg_part} · {r_src}{sz_part}")
            elif rs:
                parts.append(f"[录屏中] 总时长 {dur_str}{seg_part} · {r_src} · {rs['fps']} FPS · {rs['bitrate']}{sz_part}")
            else:
                parts.append(f"[录屏中] 总时长 {dur_str}{seg_part} · {r_src}{sz_part}")
        if self.media.is_casting:
            cs = self._last_cast_stat
            ns = self.http_srv.get_cast_net_stats()
            viewers = f"{ns['wired']}有线" + (f"+{ns['wifi']}无线" if ns["wifi"] else "")
            pct = min(100, int(round(ns["mbps"] / 10.0)))
            net_part = f" · {viewers} 总带宽 {ns['mbps']:.0f} Mbps (千兆 {pct}%)" if (ns["wired"] + ns["wifi"]) > 0 else ""
            cr_now = normalize_capture_region(self.cfg.get("cast_region"))
            c_reg_part = f" · 划区 {cr_now[2]}x{cr_now[3]}" if (cr_now and not self._demo_student_ip) else ""
            if cs:
                parts.append(f"[60FPS 投屏中{c_reg_part}] {cs['fps']} FPS · {cs['bitrate']} · 时长 {cs['time']}{net_part}")
            else:
                parts.append(f"[60FPS 投屏中{c_reg_part}]{net_part}")
        if parts:
            self.status_lbl.setText("  |  ".join(parts))
        else:
            if not getattr(self, "_sidebar_visible", True) and hasattr(self, "cards"):
                on_n = sum(1 for c in self.cards.values() if c.online)
                h_n = len(getattr(self, "_raised_hands", set()))
                cnt_txt = f"在线 {on_n}" + (f" · 举手 {h_n}" if h_n > 0 else "")
                self.status_lbl.setText(f"{cnt_txt}  |  频道 {self.channel}  |  本机 {self.cfg['teacher_ip']}")
            else:
                self.status_lbl.setText(f"就绪  |  本机 {self.cfg['teacher_ip']}  |  频道 {self.channel}")

    def _on_rec_rotated(self, old_path_str: str, new_path_str: str, final_bytes: int):
        old_p = Path(old_path_str)
        old_name = old_p.name
        new_name = Path(new_path_str).name
        total_b = final_bytes + self._rec_paused_bytes
        if self._rec_paused_parts:
            all_parts = list(self._rec_paused_parts)
            if old_p not in all_parts:
                all_parts.append(old_p)
            merged_out = all_parts[0]
            old_name = merged_out.name
            self._rec_paused_parts = []
            self._rec_paused_bytes = 0
            spawn_concat_mp4(all_parts, merged_out)
        mb = total_b / (1024 * 1024)
        lim = int(self.cfg.get("record_max_mb", 700))
        self._rec_seg_index += 1
        self._last_rec_stat = {}
        self._refresh_recording_ui()
        self._refresh_status_bar()
        if lim > 0 and mb >= lim * 0.85:
            self._log(f"录屏已达 {lim} MB 自动分段上限，已保存：{old_name} ({mb:.1f} MB)，自动开启第 {self._rec_seg_index} 段：{new_name}")
        else:
            self._log(f"录屏分段已安全保存：{old_name} ({mb:.1f} MB)，已无缝续接第 {self._rec_seg_index} 段：{new_name}")
        if hasattr(self, "daily_archive"):
            self.daily_archive.record("recording", {"path": str(old_p), "filename": old_name, "size_bytes": int(total_b)})

    def _on_media_recovered(self, msg: str):
        self._update_keep_awake()
        self._update_media_buttons()
        self._refresh_status_bar()
        self._log(f"[自动恢复] 投屏引擎{msg}")

    def _on_rec_recovered(self, msg: str):
        self._update_keep_awake()
        self._update_media_buttons()
        self._refresh_recording_ui()
        self._refresh_status_bar()
        self._log(f"[自动恢复] 录屏引擎{msg}")

    def _on_media_stats(self, st: dict):
        self._last_cast_stat = st
        self._refresh_status_bar()

    def _on_media_stopped(self, msg: str):
        was_active_cast = self._active_cast_targets is not None
        if self._demo_student_ip:
            d_ip = self._demo_student_ip
            self._demo_student_ip = None
            dlg = self._open_remote_dialogs.get(d_ip)
            if dlg is not None:
                dlg.demo_casting = False
                dlg.demo_btn.blockSignals(True)
                dlg.demo_btn.setChecked(False)
                dlg.demo_btn.setText("投屏给全班看 (30FPS)")
                dlg.demo_btn.blockSignals(False)
        self._active_cast_targets = None
        self._last_cast_stat = {}
        # If the broadcast engine exited unexpectedly while casting, run the EXACT same cleanup as manual stop
        # so students NEVER stay trapped in forced fullscreen lock and auto-started recording stops cleanly!
        if was_active_cast and msg not in ("正常停止", "exit=0"):
            self.http_srv.close_all_ts_clients()
            self.http_srv.close_all_wifi_ts_clients()
            self.http_srv.close_all_pcm_clients()
            self.ctrl_sender.send("STOP_CAST", ["ALL"], repeat=3)
            keep_rec = bool(self.cfg.get("keep_record_on_cast_stop", True))
            if self._auto_started_rec and (self.recorder.is_recording or self._rec_paused) and not keep_rec:
                self._stop_recording_with_min_check("同步录屏已随异常退出保存")
        self._update_keep_awake()
        self._update_media_buttons()
        self._refresh_status_bar()
        if msg not in ("正常停止", "exit=0"):
            self._log(f"[警告] 投屏引擎异常退出（已自动通知学生端退出全屏）：{msg}")

    def _on_rec_stats(self, st: dict):
        self._last_rec_stat = st
        self._refresh_status_bar()

    def _on_rec_stopped(self, msg: str):
        self._last_rec_stat = {}
        if self._rec_paused:
            # Expected ffmpeg exit when entering paused state; preserve paused parts & accumulated duration
            self._update_media_buttons()
            self._refresh_recording_ui()
            self._refresh_status_bar()
            return
        self._auto_started_rec = False
        self._rec_start_mono = None
        self._update_keep_awake()
        self._update_media_buttons()
        self._refresh_recording_ui()
        self._refresh_status_bar()
        if msg not in ("正常停止", "exit=0"):
            self._log(f"[警告] 录屏引擎异常退出：{msg}")

    def _tick(self):
        self._update_keep_awake()
        self._check_power_schedules()
        # Announce teacher HTTP address so newly booted student PCs auto-discover teacher IP
        self.ctrl_sender.send(
            "TEACHER_HELLO",
            ["ALL"],
            repeat=1,
            http_url=f"http://{self.cfg['teacher_ip']}:{self.cfg['http_port']}",
        )
        now = time.time()
        dead = [ip for ip, info in list(self.http_srv.students.items()) if now - info.get("last_seen", 0) > 15]
        for ip in dead:
            self.http_srv.students.pop(ip, None)
            self._raised_hands.discard(ip)
            self._dismiss_hand_raise_popup(ip)
            card = self.cards.get(ip)
            if card:
                card.set_offline()
                self._log(f"学生离线：{card.student_name} ({ip})，已保留在列表中可远程开机")
        if dead:
            self._relayout_cards()
            self._refresh_online_label()

    def _force_quit(self):
        self._quitting = True
        self._active_cast_targets = None
        for brd in (self._cast_region_border, self._rec_region_border):
            try:
                brd.close()
            except Exception:
                pass
        for pop in list(self._floating_hands.values()):
            try:
                pop.close()
            except Exception:
                pass
        for pop in list(self._floating_msgs.values()):
            try:
                pop.close()
            except Exception:
                pass
        for dlg in list(self._open_remote_dialogs.values()):
            try:
                dlg.close()
            except Exception:
                pass
        for dlg in list(self._chat_dlgs.values()):
            try:
                dlg.close()
            except Exception:
                pass
        self.media.stop()
        if self.recorder.is_recording or self._rec_paused:
            self._stop_recording_with_min_check("退出前录屏已保存")
        else:
            self.recorder.stop()
        wait_pending_finalizers(timeout_sec=10.0)
        self.ctrl_sender.send("STOP_CAST", ["ALL"], repeat=2)
        self.ctrl_sender.close()
        self.http_srv.stop()
        self.tray.hide()
        QApplication.quit()

    def closeEvent(self, event):
        if not self._quitting and (self.recorder.is_recording or self._rec_paused or self.media.is_casting):
            box = QMessageBox(self)
            box.setWindowTitle("正在投屏或录屏中")
            box.setText("当前正在投屏或录屏中，关闭窗口要如何处理？")
            btn_tray = box.addButton("最小化到托盘（继续运行）", QMessageBox.AcceptRole)
            btn_quit = box.addButton("停止并退出程序", QMessageBox.DestructiveRole)
            box.addButton("取消", QMessageBox.RejectRole)
            box.exec()
            clicked = box.clickedButton()
            if clicked == btn_tray:
                self.hide()
                self.tray.showMessage("ClassCast Pro 教师端", "已在后台继续投屏/录屏，双击右下角图标可恢复窗口。", QSystemTrayIcon.Information, 3000)
                event.ignore()
                return
            if clicked != btn_quit:
                event.ignore()
                return
        self._force_quit()
        event.accept()


def main():
    # Record native Python fatal fault tracebacks on disk for zero-guesswork post-mortem diagnostics
    try:
        _crash_log = get_config_path().parent / "teacher_crash.log"
        _crash_log.parent.mkdir(parents=True, exist_ok=True)
        _crash_fh = open(_crash_log, "a", encoding="utf-8")
        faulthandler.enable(file=_crash_fh, all_threads=True)
    except Exception:
        pass
    # Cross-platform single-instance lock so Teacher port 12345 is never opened twice
    if IS_WIN:
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("ClassCast.Pro.Teacher.4")
        except Exception:
            pass
    mutex = acquire_single_instance("ClassCastProTeacherSingleInstance")
    if mutex is None:
        app = QApplication(sys.argv)
        QMessageBox.information(None, "ClassCast Pro 教师端", "教师端已经在运行中，请检查任务栏或菜单栏/托盘图标。")
        sys.exit(0)
    app = QApplication(sys.argv)
    ico_path = get_app_icon_path("teacher.ico")
    if ico_path.exists():
        app.setWindowIcon(QIcon(str(ico_path)))
    app.setQuitOnLastWindowClosed(False)
    win = TeacherMainWindow()
    win._single_mutex = mutex
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
