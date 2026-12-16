"""Shared PySide6 3D FlipCard component faithfully implementing 21st.dev dudadecesaro/flip-card."""
from __future__ import annotations

import math
import time

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap, QPolygonF, QTransform
from PySide6.QtWidgets import QWidget


class FlipCardWidget(QWidget):
    """Exact PySide6 3D implementation of 21st.dev dudadecesaro/flip-card:
    - Real-time 60 FPS mouse-tracking 3D tilt (±15 deg on X and Y axes, ~250ms ease-out spring)
    - Smooth true-perspective QTransform rotateY(0 -> 180 deg) 3D flip animation
    - Exact card proportions, symmetric corner cardNumber (30% opacity), hollow hexagon emblem,
      and split back layout (top architectural banner + bottom monospace title & content).
    """

    clicked = Signal(int)  # card_index (0-based)
    flip_finished = Signal(int, bool)  # card_index, is_flipped

    def __init__(
        self,
        card_index: int,
        card_number: int = 1,
        back_title: str = "",
        back_content: str = "",
        back_badge_num: str = "",
        card_w: int = 204,
        card_h: int = 280,
        can_flip: bool = True,
        auto_toggle_on_click: bool = False,
        parent=None,
    ):
        super().__init__(parent)
        self.card_index = int(card_index)
        self.card_number = int(card_number)
        self.back_title = str(back_title or "")
        self.back_content = str(back_content or "")
        self.back_badge_num = str(back_badge_num or f"{self.card_number:02d}")
        self.card_w = int(card_w)
        self.card_h = int(card_h)
        self.pad = 24
        self.can_flip = bool(can_flip)
        self.auto_toggle_on_click = bool(auto_toggle_on_click)
        self.is_flipped = False
        self._dimmed = False

        # 3D tilt & flip animation state
        self._cur_rx: float = 0.0
        self._cur_ry: float = 0.0
        self._tgt_rx: float = 0.0
        self._tgt_ry: float = 0.0
        self._flip_deg: float = 0.0
        self._flip_start_deg: float = 0.0
        self._flip_target_deg: float = 0.0
        self._flip_start_t: float = 0.0
        self._flip_dur: float = 0.62
        self._flipping: bool = False
        self._hovering: bool = False

        self.setFixedSize(self.card_w + self.pad * 2, self.card_h + self.pad * 2)
        self.setMouseTracking(True)
        self.setCursor(Qt.PointingHandCursor if self.can_flip else Qt.ArrowCursor)
        self.setFocusPolicy(Qt.StrongFocus)

        self._front_pm: QPixmap = self._render_front_pixmap()
        self._back_pm: QPixmap = self._render_back_pixmap()

        self._timer = QTimer(self)
        self._timer.setInterval(16)  # ~60 FPS
        self._timer.timeout.connect(self._on_tick)

    def set_back_data(self, title: str, content: str, badge_num: str = ""):
        self.back_title = str(title or "")
        self.back_content = str(content or "")
        if badge_num:
            self.back_badge_num = str(badge_num)
        self._back_pm = self._render_back_pixmap()
        self.update()

    def set_can_flip(self, enabled: bool):
        self.can_flip = bool(enabled)
        self.setCursor(Qt.PointingHandCursor if self.can_flip else Qt.ArrowCursor)

    def set_dimmed(self, dimmed: bool):
        self._dimmed = bool(dimmed)
        self.update()

    def set_flipped_instant(self, flipped: bool):
        self.is_flipped = bool(flipped)
        self._flipping = False
        self._flip_deg = 180.0 if self.is_flipped else 0.0
        self._flip_start_deg = self._flip_deg
        self._flip_target_deg = self._flip_deg
        self.update()

    def flip_to(self, flipped: bool = True, duration_sec: float = 0.62):
        target = bool(flipped)
        self.is_flipped = target
        self._flip_start_deg = self._flip_deg
        self._flip_target_deg = 180.0 if self.is_flipped else 0.0
        if abs(self._flip_target_deg - self._flip_start_deg) < 0.1:
            self._flip_deg = self._flip_target_deg
            self._flipping = False
            self.update()
            self.flip_finished.emit(self.card_index, self.is_flipped)
            return
        self._flip_start_t = time.perf_counter()
        self._flip_dur = max(0.25, float(duration_sec))
        self._flipping = True
        if not self._timer.isActive():
            self._timer.start()

    def toggle_flip(self, duration_sec: float = 0.58):
        if self.can_flip:
            self.flip_to(not self.is_flipped, duration_sec=duration_sec)

    @staticmethod
    def _hex_polygon(cx: float, cy: float, r: float) -> QPolygonF:
        # Matches DefaultLogo: M24 4 L42 14 V34 L24 44 L6 34 V14 Z (pointy-top hexagon)
        pts = []
        for k in range(6):
            ang = math.radians(-90.0 + k * 60.0)
            pts.append(QPointF(cx + math.cos(ang) * r, cy + math.sin(ang) * r))
        return QPolygonF(pts)

    def _render_front_pixmap(self) -> QPixmap:
        dpr = 2
        w, h = self.card_w, self.card_h
        pm = QPixmap(w * dpr, h * dpr)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        p.scale(dpr, dpr)

        rect = QRectF(0.5, 0.5, w - 1.0, h - 1.0)
        p.setBrush(QColor(255, 255, 255, 245))
        p.setPen(QPen(QColor("#E4E4E7"), 1.0))
        p.drawRoundedRect(rect, 12.0, 12.0)

        # Symmetric corner cardNumber (font-mono text-sm opacity-30)
        num_txt = str(self.card_number)
        p.setFont(QFont("Consolas", 11, QFont.Medium))
        p.setPen(QColor(24, 24, 27, 78))
        p.drawText(QRectF(w - 42, 12, 28, 22), Qt.AlignRight | Qt.AlignTop, num_txt)
        p.drawText(QRectF(14, h - 34, 28, 22), Qt.AlignLeft | Qt.AlignBottom, num_txt)

        # Iconic center hollow hexagon emblem (exact DefaultLogo from dudadecesaro/flip-card)
        cx, cy = w / 2.0, h / 2.0
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(24, 24, 27, 232))
        p.drawPolygon(self._hex_polygon(cx, cy, 20.0))
        p.setBrush(QColor("#FFFFFF"))
        p.drawPolygon(self._hex_polygon(cx, cy, 11.5))

        p.end()
        pm.setDevicePixelRatio(dpr)
        return pm

    def _render_back_pixmap(self) -> QPixmap:
        dpr = 2
        w, h = self.card_w, self.card_h
        pm = QPixmap(w * dpr, h * dpr)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        p.scale(dpr, dpr)

        clip = QPainterPath()
        clip.addRoundedRect(QRectF(0.5, 0.5, w - 1.0, h - 1.0), 12.0, 12.0)
        p.save()
        p.setClipPath(clip)

        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#FFFFFF"))
        p.drawRect(QRectF(0, 0, w, h))

        # Top architectural visual panel (exact FlipCard backImage slot)
        top_h = round(h * 0.48)
        grad = QLinearGradient(0, 0, 0, top_h)
        grad.setColorAt(0.0, QColor("#F4F4F5"))
        grad.setColorAt(1.0, QColor("#E9E9ED"))
        p.setBrush(grad)
        p.drawRect(QRectF(0, 0, w, top_h))

        # Subtle architectural hexagon watermark inside top panel
        cx, cy = w / 2.0, top_h / 2.0
        p.setBrush(QColor(24, 24, 27, 13))
        p.drawPolygon(self._hex_polygon(cx, cy, min(w, top_h) * 0.42))
        p.setBrush(QColor("#F0F0F3"))
        p.drawPolygon(self._hex_polygon(cx, cy, min(w, top_h) * 0.25))

        # Crisp centered group number inside top panel
        p.setPen(QColor("#18181B"))
        p.setFont(QFont("Consolas", 32, QFont.DemiBold))
        p.drawText(QRectF(0, 0, w, top_h), Qt.AlignCenter, self.back_badge_num)

        # Hairline divider (border-b border-border)
        p.setPen(QPen(QColor("#E4E4E7"), 1.0))
        p.drawLine(QPointF(0, top_h), QPointF(w, top_h))

        # Bottom info area (title + word-wrapped member roster)
        bot_rect = QRectF(14, top_h + 10, w - 28, h - top_h - 18)
        p.setPen(QColor("#18181B"))
        p.setFont(QFont("Microsoft YaHei UI", 11, QFont.DemiBold))
        p.drawText(QRectF(bot_rect.left(), bot_rect.top() + 2, bot_rect.width(), 24), Qt.AlignCenter, self.back_title or f"第 {self.card_number} 组")

        p.setPen(QColor(24, 24, 27, 178))
        p.setFont(QFont("Microsoft YaHei UI", 9))
        p.drawText(
            QRectF(bot_rect.left(), bot_rect.top() + 28, bot_rect.width(), max(30.0, bot_rect.height() - 30)),
            Qt.AlignHCenter | Qt.AlignTop | Qt.TextWordWrap,
            self.back_content,
        )
        p.restore()

        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor("#E4E4E7"), 1.0))
        p.drawRoundedRect(QRectF(0.5, 0.5, w - 1.0, h - 1.0), 12.0, 12.0)

        p.end()
        pm.setDevicePixelRatio(dpr)
        return pm

    def _update_tilt_from_pos(self, pos: QPointF):
        # Exact mapRange(x, 0, w, -15, 15) and mapRange(y, 0, h, 15, -15) from dudadecesaro/flip-card
        x = max(0.0, min(float(self.card_w), pos.x() - self.pad))
        y = max(0.0, min(float(self.card_h), pos.y() - self.pad))
        self._tgt_ry = -15.0 + (x / max(1.0, float(self.card_w))) * 30.0
        self._tgt_rx = 15.0 - (y / max(1.0, float(self.card_h))) * 30.0
        if not self._timer.isActive():
            self._timer.start()

    def enterEvent(self, event):
        self._hovering = True
        self._update_tilt_from_pos(event.position())
        super().enterEvent(event)

    def mouseMoveEvent(self, event):
        self._hovering = True
        self._update_tilt_from_pos(event.position())
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        self._hovering = False
        self._tgt_rx = 0.0
        self._tgt_ry = 0.0
        if not self._timer.isActive():
            self._timer.start()
        super().leaveEvent(event)

    def _handle_activate(self):
        if not self.can_flip:
            return
        if self.auto_toggle_on_click:
            self.toggle_flip()
        self.clicked.emit(self.card_index)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and self.can_flip:
            self._handle_activate()
            event.accept()
            return
        super().mousePressEvent(event)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space) and self.can_flip:
            self._handle_activate()
            event.accept()
            return
        super().keyPressEvent(event)

    def _on_tick(self):
        lerp = 0.22
        self._cur_rx += (self._tgt_rx - self._cur_rx) * lerp
        self._cur_ry += (self._tgt_ry - self._cur_ry) * lerp

        if self._flipping:
            elapsed = time.perf_counter() - self._flip_start_t
            t = min(1.0, elapsed / self._flip_dur)
            eased = 4 * t * t * t if t < 0.5 else 1 - ((-2 * t + 2) ** 3) / 2.0
            self._flip_deg = self._flip_start_deg + (self._flip_target_deg - self._flip_start_deg) * eased
            if t >= 1.0:
                self._flip_deg = self._flip_target_deg
                self._flipping = False
                self.flip_finished.emit(self.card_index, self.is_flipped)

        self.update()
        tilt_settled = (abs(self._tgt_rx - self._cur_rx) < 0.05 and abs(self._tgt_ry - self._cur_ry) < 0.05)
        if not self._flipping and tilt_settled:
            self._cur_rx = self._tgt_rx
            self._cur_ry = self._tgt_ry
            self._timer.stop()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)

        if self._dimmed and not self.is_flipped:
            p.setOpacity(0.42)

        cx = self.width() / 2.0
        cy = self.height() / 2.0
        cos_f = abs(math.cos(math.radians(self._flip_deg)))

        # Soft ground shadow (0 10px 20px rgba(0,0,0,0.06)) reacting to flip & tilt
        sh_w = max(8.0, self.card_w * max(0.08, cos_f))
        sh_x = cx - sh_w / 2.0 - self._cur_ry * 0.45
        sh_y = self.pad + 10.0 + self._cur_rx * 0.25
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, int(18 * cos_f)))
        p.drawRoundedRect(QRectF(sh_x, sh_y, sh_w, self.card_h), 14.0, 14.0)

        showing_back = self._flip_deg >= 90.0
        eff_ry = (self._flip_deg - 180.0 + self._cur_ry) if showing_back else (self._flip_deg + self._cur_ry)
        eff_rx = self._cur_rx

        t = QTransform()
        t.translate(cx, cy)
        t.rotate(eff_rx, Qt.XAxis)
        t.rotate(eff_ry, Qt.YAxis)
        t.translate(-cx, -cy)
        p.setTransform(t)

        pm = self._back_pm if showing_back else self._front_pm
        p.drawPixmap(self.pad, self.pad, pm)

        tilt_mag = min(1.0, (abs(self._cur_rx) + abs(self._cur_ry)) / 24.0)
        if tilt_mag > 0.03:
            clip = QPainterPath()
            clip.addRoundedRect(QRectF(self.pad, self.pad, self.card_w, self.card_h), 12.0, 12.0)
            p.setClipPath(clip)
            sheen = QLinearGradient(
                self.pad + (0.5 - self._cur_ry / 30.0) * self.card_w,
                self.pad + (0.5 + self._cur_rx / 30.0) * self.card_h,
                self.pad + (0.5 + self._cur_ry / 30.0) * self.card_w,
                self.pad + (0.5 - self._cur_rx / 30.0) * self.card_h,
            )
            sheen.setColorAt(0.0, QColor(255, 255, 255, int(36 * tilt_mag)))
            sheen.setColorAt(0.55, QColor(255, 255, 255, 0))
            sheen.setColorAt(1.0, QColor(0, 0, 0, int(14 * tilt_mag)))
            p.fillRect(QRectF(self.pad, self.pad, self.card_w, self.card_h), sheen)
