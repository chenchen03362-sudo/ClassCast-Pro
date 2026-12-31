import copy
import csv
import math
import os
import random
import sys
import time
import uuid
import webbrowser
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QPoint, QRect, QRectF, Qt, QTime, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QGuiApplication, QPainter, QPen, QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGraphicsDropShadowEffect,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSpinBox,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)

from common.checkin_store import (
    DEFAULT_CHECKIN_DURATION_SEC,
    DEFAULT_UNSIGNED_STATUS,
    ZHIMA_ATTENDANCE_URL,
)

from common.daily_archive import get_default_notes_dir
from common.flip_card import FlipCardWidget
from common.platform_utils import IS_MAC, open_path_in_os
from common.protocol import (
    APP_VERSION,
    DEFAULT_OPEN_TARGET_PRESETS,
    DEFAULT_POLL_PRESETS,
    GROUP_PALETTE,
    channel_to_multicast_ip,
    detect_command_shell,
    get_app_root,
    known_student_matches_channel,
    normalize_mac,
    prepare_student_command,
    save_config,
    send_wol_magic_packet,
)
from common.win_integration import (
    TEACHER_TASK_NAME,
    is_admin,
    is_autostart_registered,
    register_autostart_task,
    relaunch_as_admin,
    unregister_autostart_task,
)
from teacher.apple_theme import APPLE_DIALOG_STYLE as DARK_DIALOG_STYLE
from teacher.media_engine import (
    RECORD_NAME_MODES,
    RECORD_QUALITY_PRESETS,
    build_record_path,
    get_default_record_dir,
    list_audio_devices,
)


class UnifiedSettingsDialog(QDialog):
    """All Teacher settings unified into one clean 4-tab dialog."""

    def __init__(
        self,
        cfg: dict,
        homework_dir: Path,
        online_students: dict[str, dict],
        on_elevate_quit,
        parent=None,
    ):
        super().__init__(parent)
        self.cfg = cfg
        self.orig_channel = int(cfg.get("channel", 1))
        self.homework_dir = homework_dir
        self.online_students = online_students
        self.on_elevate_quit = on_elevate_quit
        self.sync_students_to_new_channel = False
        self.new_homework_dir = homework_dir

        self.setWindowTitle(f"ClassCast Pro 系统设置 ({APP_VERSION})")
        self.resize(670, 560)
        self.setStyleSheet(DARK_DIALOG_STYLE)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(12)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_general_tab(), "班级频道与常规")
        self.tabs.addTab(self._build_record_tab(), "录屏设置")
        self.tabs.addTab(self._build_mcp_tab(), "AI 笔记 MCP")
        self.tabs.addTab(self._build_system_tab(), "权限与开机自启")
        self.tabs.addTab(self._build_av_tab(), "macOS 权限与音频指引" if IS_MAC else "防误报指引")
        root.addWidget(self.tabs, 1)

        btns = QHBoxLayout()
        btns.addStretch()
        btn_cancel = QPushButton("取消")
        btn_cancel.clicked.connect(self.reject)
        btn_save = QPushButton("保存全部设置")
        btn_save.setObjectName("PrimaryBtn")
        btn_save.clicked.connect(self._save_and_accept)
        btns.addWidget(btn_cancel)
        btns.addWidget(btn_save)
        root.addLayout(btns)

        self._reload_audio_devices(initial=True)
        self._on_mode_changed()
        self._on_audio_mode_changed()
        self._refresh_auto_label()

    def _build_general_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(14)

        form = QFormLayout()
        form.setSpacing(12)
        form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)

        # Channel selector (1-32)
        self.cmb_channel = QComboBox()
        cur_ch = max(1, min(32, int(self.cfg.get("channel", 1))))
        for ch in range(1, 33):
            mip = channel_to_multicast_ip(ch)
            tag = "（默认教室）" if ch == 1 else ""
            self.cmb_channel.addItem(f"频道 {ch}{tag}  [{mip}]", ch)
        self.cmb_channel.setCurrentIndex(cur_ch - 1)
        form.addRow("班级频道（防串台）：", self.cmb_channel)

        self.chk_sync_ch = QCheckBox("同时将当前在线学生一并迁移到新频道（切去管理其他班级请勿勾选）")
        self.chk_sync_ch.setChecked(False)
        self.chk_sync_ch.setToolTip(
            "默认不勾选：仅切换教师端自身所在频道，不会改动任何学生机的频道。\n"
            "仅当你确实要把当前频道的在线学生整班搬迁到新频道时再勾选。"
        )
        form.addRow("", self.chk_sync_ch)

        # Default broadcast monitor
        self.cmb_def_mon = QComboBox()
        screens = QGuiApplication.screens()
        primary = QGuiApplication.primaryScreen()
        if not screens:
            self.cmb_def_mon.addItem("显示器 #0 (默认)", 0)
        else:
            for i, sc in enumerate(screens):
                g = sc.geometry()
                tag = " [主屏]" if sc == primary else ""
                self.cmb_def_mon.addItem(f"显示器 #{i} ({g.width()}x{g.height()}){tag}", i)
            saved_m = int(self.cfg.get("monitor_index", 0))
            if 0 <= saved_m < self.cmb_def_mon.count():
                self.cmb_def_mon.setCurrentIndex(saved_m)
        form.addRow("默认投屏显示器：", self.cmb_def_mon)

        # Homework save directory
        hw_row = QHBoxLayout()
        self.ed_hw_dir = QLineEdit(str(self.homework_dir))
        btn_hw_br = QPushButton("浏览...")
        btn_hw_br.clicked.connect(self._browse_hw_dir)
        btn_hw_open = QPushButton("打开")
        btn_hw_open.clicked.connect(self._open_hw_dir)
        hw_row.addWidget(self.ed_hw_dir, 1)
        hw_row.addWidget(btn_hw_br)
        hw_row.addWidget(btn_hw_open)
        form.addRow("学生作业保存目录：", hw_row)

        # Emergency unlock password
        self.ed_unlock_pwd = QLineEdit(str(self.cfg.get("unlock_password", "admin")))
        self.ed_unlock_pwd.setPlaceholderText("学生机黑屏时按 Ctrl+Alt+Shift+U 输入此密码解锁")
        form.addRow("学生端紧急解锁密码：", self.ed_unlock_pwd)

        lay.addLayout(form)

        tip = QLabel(
            "<b>防串台说明：</b>同校区多个教室共用一个局域网时，只需给不同教室分别设置不同频道"
            "（例如 1 班用频道 1、2 班用频道 2），教师端与学生端将自动隔离组播组与心跳通道，彻底互不干扰。"
        )
        tip.setWordWrap(True)
        tip.setStyleSheet("color: #6E6E73; background: #F5F5F7; border: 1px solid #E5E5EA; border-radius: 8px; padding: 10px; font-size: 12px;")
        lay.addWidget(tip)
        lay.addStretch()
        return w

    def _build_record_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        form = QFormLayout()
        form.setSpacing(9)
        form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)

        dir_row = QHBoxLayout()
        self.ed_rec_dir = QLineEdit(str(get_default_record_dir(self.cfg)))
        self.ed_rec_dir.textChanged.connect(self._update_preview)
        btn_br = QPushButton("浏览...")
        btn_br.clicked.connect(self._browse_rec_dir)
        btn_op = QPushButton("打开")
        btn_op.clicked.connect(self._open_rec_dir)
        dir_row.addWidget(self.ed_rec_dir, 1)
        dir_row.addWidget(btn_br)
        dir_row.addWidget(btn_op)
        form.addRow("录屏保存位置：", dir_row)

        self.cmb_mode = QComboBox()
        saved_mode = self.cfg.get("record_name_mode", "prefix_datetime")
        sel_m = 0
        for i, (key, label) in enumerate(RECORD_NAME_MODES):
            self.cmb_mode.addItem(label, key)
            if key == saved_mode:
                sel_m = i
        self.cmb_mode.setCurrentIndex(sel_m)
        self.cmb_mode.currentIndexChanged.connect(self._on_mode_changed)
        form.addRow("命名方式：", self.cmb_mode)

        self.ed_prefix = QLineEdit(self.cfg.get("record_prefix", "课堂录屏"))
        self.ed_prefix.textChanged.connect(self._update_preview)
        form.addRow("文件名前缀：", self.ed_prefix)

        self.ed_tpl = QLineEdit(self.cfg.get("record_custom_pattern", "{前缀}_{日期}_{时间}"))
        self.ed_tpl.setPlaceholderText("支持：{前缀}  {日期}  {时间}  {序号}")
        self.ed_tpl.textChanged.connect(self._update_preview)
        form.addRow("自定义模板：", self.ed_tpl)

        self.lbl_preview = QLabel("")
        self.lbl_preview.setWordWrap(True)
        self.lbl_preview.setStyleSheet(
            "color: #1D8F44; background: #F0FAF4; border: 1px solid #C6ECD3; "
            "border-radius: 8px; padding: 6px 10px; font-size: 12px; font-weight: 600;"
        )
        form.addRow("文件名预览：", self.lbl_preview)

        self.cmb_qual = QComboBox()
        saved_q = self.cfg.get("record_quality", "1080p_hd")
        sel_q = 0
        for i, (q_key, info) in enumerate(RECORD_QUALITY_PRESETS.items()):
            self.cmb_qual.addItem(info["label"], q_key)
            if q_key == saved_q:
                sel_q = i
        self.cmb_qual.setCurrentIndex(sel_q)
        form.addRow("录屏清晰度：", self.cmb_qual)

        self.cmb_fps = QComboBox()
        fps_items = [(24, "24 FPS（最省磁盘空间）"), (30, "30 FPS（常规网课推荐）"), (60, "60 FPS（高帧率超流畅）")]
        saved_fps = int(self.cfg.get("record_fps", 60))
        sel_f = 2
        for i, (val, label) in enumerate(fps_items):
            self.cmb_fps.addItem(label, val)
            if val == saved_fps:
                sel_f = i
        self.cmb_fps.setCurrentIndex(sel_f)
        form.addRow("录屏帧率：", self.cmb_fps)

        self.cmb_rec_mon = QComboBox()
        self.cmb_rec_mon.addItem("跟随默认投屏显示器", -1)
        screens_rec = QGuiApplication.screens()
        primary_rec = QGuiApplication.primaryScreen()
        saved_rm = int(self.cfg.get("record_monitor_index", -1))
        sel_rm = 0
        for i, sc in enumerate(screens_rec):
            g = sc.geometry()
            tag = " [主屏]" if sc == primary_rec else ""
            self.cmb_rec_mon.addItem(f"固定录制 显示器 #{i} ({g.width()}x{g.height()}){tag}", i)
            if i == saved_rm:
                sel_rm = i + 1
        self.cmb_rec_mon.setCurrentIndex(sel_rm)
        self.cmb_rec_mon.setToolTip("指定录屏专用显示器：即使关闭投屏或切换投屏屏幕，录屏依然始终录制该显示器")
        form.addRow("录屏显示器：", self.cmb_rec_mon)

        self.chk_keep_rec_on_stop = QCheckBox("关闭投屏时不关闭录屏（保持原设定显示器继续录制，直到手动停止）")
        self.chk_keep_rec_on_stop.setChecked(bool(self.cfg.get("keep_record_on_cast_stop", True)))
        form.addRow("投屏联动：", self.chk_keep_rec_on_stop)

        self.spn_rec_max_mb = QSpinBox()
        self.spn_rec_max_mb.setRange(0, 10240)
        self.spn_rec_max_mb.setSingleStep(50)
        self.spn_rec_max_mb.setSuffix(" MB")
        self.spn_rec_max_mb.setSpecialValueText("不限制（单文件连续录制）")
        self.spn_rec_max_mb.setValue(max(0, int(self.cfg.get("record_max_mb", 700))))
        self.spn_rec_max_mb.setToolTip("单个录屏文件达到此上限时自动保存并无缝开启新录屏（默认 700 MB，设 0 为不限制）")
        form.addRow("单文件自动分段：", self.spn_rec_max_mb)

        self.spn_rec_min_sec = QSpinBox()
        self.spn_rec_min_sec.setRange(0, 300)
        self.spn_rec_min_sec.setSingleStep(5)
        self.spn_rec_min_sec.setSuffix(" 秒")
        self.spn_rec_min_sec.setSpecialValueText("不限制（全部保存）")
        self.spn_rec_min_sec.setValue(max(0, int(self.cfg.get("record_min_seconds", 15))))
        self.spn_rec_min_sec.setToolTip("录屏总时长不超过此秒数时自动丢弃不保存（默认 15 秒，防误触；设 0 为全部保存）")
        form.addRow("最短保存时长：", self.spn_rec_min_sec)

        self.cmb_rec_audio = QComboBox()
        rec_aud_items = [
            ("both", "电脑声音 + 麦克风（双轨混音，推荐）"),
            ("loopback", "仅电脑声音（系统播放）"),
            ("mic", "仅教师麦克风"),
            ("none", "静音（仅录画面）"),
        ]
        saved_aud = self.cfg.get("record_audio_mode", "both")
        sel_a = 0
        for i, (val, label) in enumerate(rec_aud_items):
            self.cmb_rec_audio.addItem(label, val)
            if val == saved_aud:
                sel_a = i
        self.cmb_rec_audio.setCurrentIndex(sel_a)
        self.cmb_rec_audio.currentIndexChanged.connect(self._on_audio_mode_changed)
        form.addRow("录屏声音：", self.cmb_rec_audio)

        lb_row = QHBoxLayout()
        self.cmb_lb_dev = QComboBox()
        btn_ref = QPushButton("刷新设备")
        btn_ref.clicked.connect(self._reload_audio_devices)
        lb_row.addWidget(self.cmb_lb_dev, 1)
        lb_row.addWidget(btn_ref)
        form.addRow("电脑声音设备：", lb_row)

        self.cmb_mic_dev = QComboBox()
        form.addRow("麦克风设备：", self.cmb_mic_dev)

        self.chk_mic_denoise = QCheckBox("启用麦克风智能降电流声与人声增强（消除 50Hz 嗡嗡声并自动提亮人声）")
        self.chk_mic_denoise.setChecked(bool(self.cfg.get("mic_denoise_boost", True)))
        form.addRow("人声优化：", self.chk_mic_denoise)

        lay.addLayout(form)
        lay.addStretch()
        return w

    def _build_mcp_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(12)

        form = QFormLayout()
        form.setSpacing(12)
        form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)

        self.chk_mcp_enabled = QCheckBox("开启内置 Streamable HTTP MCP 接口（供外部 Agent 一键读取课堂内容与录屏）")
        self.chk_mcp_enabled.setChecked(bool(self.cfg.get("mcp_enabled", True)))
        form.addRow("MCP 接口：", self.chk_mcp_enabled)

        port = int(self.cfg.get("http_port", 12345))
        http_url = f"http://127.0.0.1:{port}/mcp"
        url_row = QHBoxLayout()
        self.ed_mcp_url = QLineEdit(http_url)
        self.ed_mcp_url.setReadOnly(True)
        btn_cp_url = QPushButton("复制地址")
        btn_cp_url.clicked.connect(lambda: self._copy_text_feedback(http_url, "已复制 HTTP MCP 地址"))
        url_row.addWidget(self.ed_mcp_url, 1)
        url_row.addWidget(btn_cp_url)
        form.addRow("HTTP 地址：", url_row)

        notes_row = QHBoxLayout()
        self.ed_mcp_notes_dir = QLineEdit(str(get_default_notes_dir(self.cfg)))
        btn_n_browse = QPushButton("浏览...")
        btn_n_browse.clicked.connect(self._browse_mcp_notes_dir)
        btn_n_open = QPushButton("打开目录")
        btn_n_open.clicked.connect(self._open_mcp_notes_dir)
        notes_row.addWidget(self.ed_mcp_notes_dir, 1)
        notes_row.addWidget(btn_n_browse)
        notes_row.addWidget(btn_n_open)
        form.addRow("笔记目录：", notes_row)

        self.cmb_mcp_whisper = QComboBox()
        for m_key, m_lbl in [
            ("small", "small（推荐 · 中文精准与速度平衡，本地免费转写）"),
            ("base", "base（极速模式 · 转写最快，体积小）"),
            ("medium", "medium（高精度模式 · 适合专业术语密集课程）"),
        ]:
            self.cmb_mcp_whisper.addItem(m_lbl, m_key)
        cur_wm = str(self.cfg.get("mcp_whisper_model", "small") or "small")
        w_idx = self.cmb_mcp_whisper.findData(cur_wm)
        self.cmb_mcp_whisper.setCurrentIndex(w_idx if w_idx >= 0 else 0)
        form.addRow("语音转写模型：", self.cmb_mcp_whisper)

        lay.addLayout(form)

        card = QFrame()
        card.setObjectName("Card")
        cl = QVBoxLayout(card)
        cl.setSpacing(8)
        info = QLabel(
            "<b>极简低 Token 接入说明（仅 4 个核心工具，2 步即可生成当天知识笔记）：</b><br>"
            "1. <b>get_day_brief</b>：一次拉取某天消息、问答、网址、投票、发送文件正文摘录与录屏缓存文稿。<br>"
            "2. <b>read_recording / read_sent_file</b>：本地免费 Whisper 语音转写并永久缓存（较直传视频省 95%+ Token）。<br>"
            "3. <b>save_knowledge_note</b>：直接将生成的 Markdown 笔记落盘到上方「笔记目录」。"
        )
        info.setWordWrap(True)
        info.setStyleSheet("font-size: 12px; line-height: 1.55;")
        cl.addWidget(info)

        cp_row = QHBoxLayout()
        btn_cp_http = QPushButton("复制 HTTP 接入配置 JSON")
        btn_cp_http.setObjectName("PrimaryBtn")
        btn_cp_http.clicked.connect(self._copy_mcp_http_snippet)
        btn_cp_stdio = QPushButton("复制离线 Stdio 配置 JSON")
        btn_cp_stdio.clicked.connect(self._copy_mcp_stdio_snippet)
        cp_row.addWidget(btn_cp_http)
        cp_row.addWidget(btn_cp_stdio)
        cp_row.addStretch()
        cl.addLayout(cp_row)
        lay.addWidget(card)
        lay.addStretch()
        return w

    def _copy_text_feedback(self, text: str, title: str):
        cb = QGuiApplication.clipboard()
        if cb is not None:
            cb.setText(text)
        QMessageBox.information(self, title, "已复制到剪贴板，可直接粘贴到其他 Agent 的 mcp_config.json 中使用。")

    def _copy_mcp_http_snippet(self):
        import json as _json
        port = int(self.cfg.get("http_port", 12345))
        snippet = _json.dumps(
            {"mcpServers": {"classcast-pro": {"url": f"http://127.0.0.1:{port}/mcp"}}},
            ensure_ascii=False,
            indent=2,
        )
        self._copy_text_feedback(snippet, "已复制 HTTP MCP 配置")

    def _copy_mcp_stdio_snippet(self):
        import json as _json
        mcp_py = str((Path(__file__).resolve().parent.parent / "mcp_server.py"))
        py_exe = sys.executable if not getattr(sys, "frozen", False) else "python"
        snippet = _json.dumps(
            {"mcpServers": {"classcast-pro": {"command": py_exe, "args": [mcp_py]}}},
            ensure_ascii=False,
            indent=2,
        )
        self._copy_text_feedback(snippet, "已复制离线 Stdio MCP 配置")

    def _browse_mcp_notes_dir(self):
        d = QFileDialog.getExistingDirectory(self, "选择课堂知识笔记保存目录", self.ed_mcp_notes_dir.text().strip() or str(Path.home()))
        if d:
            self.ed_mcp_notes_dir.setText(d)

    def _open_mcp_notes_dir(self):
        p = Path(self.ed_mcp_notes_dir.text().strip() or str(get_default_notes_dir(self.cfg)))
        p.mkdir(parents=True, exist_ok=True)
        open_path_in_os(p)

    def _build_system_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(12)

        c1 = QFrame()
        c1.setObjectName("Card")
        l1 = QVBoxLayout(c1)
        if IS_MAC:
            l1.addWidget(QLabel("<b>macOS 系统权限快速入口：</b>投屏、远程控制与音频需要以下系统授权"))
            mac_btns = QHBoxLayout()
            for title, uri in [
                ("打开屏幕录制权限", "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture"),
                ("打开辅助功能权限", "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility"),
                ("打开麦克风权限", "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone"),
            ]:
                b = QPushButton(title)
                b.clicked.connect(lambda _=False, u=uri: open_path_in_os(u))
                mac_btns.addWidget(b)
            mac_btns.addStretch()
            l1.addLayout(mac_btns)
        else:
            admin_now = is_admin()
            priv_str = "管理员高权限（支持系统计划任务与防火墙配置）" if admin_now else "标准桌面权限（日常投屏/录屏/控制已完全可用）"
            l1.addWidget(QLabel(f"<b>当前教师端权限：</b>{priv_str}"))
            if not admin_now:
                btn_elev = QPushButton("一键以管理员身份重新启动教师端")
                btn_elev.setObjectName("PrimaryBtn")
                btn_elev.clicked.connect(self._do_elevate)
                l1.addWidget(btn_elev)
        lay.addWidget(c1)

        c2 = QFrame()
        c2.setObjectName("Card")
        l2 = QVBoxLayout(c2)
        self.lbl_auto = QLabel("")
        l2.addWidget(self.lbl_auto)

        row_auto = QHBoxLayout()
        btn_on = QPushButton("开启教师端开机自启（macOS LaunchAgent）" if IS_MAC else "开启教师端开机自启（管理员计划任务）")
        btn_on.setObjectName("PrimaryBtn")
        btn_on.clicked.connect(self._enable_autostart)
        btn_off = QPushButton("关闭开机自启")
        btn_off.clicked.connect(self._disable_autostart)
        row_auto.addWidget(btn_on)
        row_auto.addWidget(btn_off)
        row_auto.addStretch()
        l2.addLayout(row_auto)

        total_stu = len(self.online_students)
        adm_stu = sum(1 for v in self.online_students.values() if v.get("admin"))
        if IS_MAC:
            lbl_stu = QLabel(
                f"macOS 开机自启采用系统原生 LaunchAgents（~/Library/LaunchAgents）。"
                f"当前在线 {total_stu} 台学生机（支持 Windows 与 macOS 混合教室互联）。"
            )
        else:
            lbl_stu = QLabel(
                f"学生端开机自启：采用 Windows 官方计划任务机制（无时间上限，不写注册表 Run 键）。"
                f"当前在线 {total_stu} 台学生机中，{adm_stu} 台处于管理员高权限。"
            )
        lbl_stu.setWordWrap(True)
        lbl_stu.setStyleSheet("color: #94a3b8; font-size: 12px;")
        l2.addWidget(lbl_stu)
        lay.addWidget(c2)
        lay.addStretch()
        return w

    def _build_av_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(12)

        c3 = QFrame()
        c3.setObjectName("Card")
        l3 = QVBoxLayout(c3)
        app_dir = str(get_app_root())
        if IS_MAC:
            guide = QLabel(
                f"<b>macOS (Apple Silicon / Intel) 权限与电脑内录声音配置指南 ({APP_VERSION})：</b><br><br>"
                f"1. <b>屏幕录制（必需）：</b>系统设置 -&gt; 隐私与安全性 -&gt; 屏幕录制，勾选 ClassCast Pro 后重启应用。<br><br>"
                f"2. <b>辅助功能（学生端被远程控制时必需）：</b>系统设置 -&gt; 隐私与安全性 -&gt; 辅助功能，勾选 ClassCast Pro 学生端。<br><br>"
                f"3. <b>采集 Mac 电脑系统内录声音：</b>macOS 原生不开放扬声器内录，推荐安装开源虚拟声卡 "
                f"<code>brew install blackhole-2ch</code>，并在「音频 MIDI 设置」创建「多输出设备」（勾选 扬声器 + BlackHole 2ch）设为系统默认输出，然后在录屏设置中选择 BlackHole 2ch 即可。<br><br>"
                f"4. <b>硬件加速：</b>本机自动启用 Apple <b>VideoToolbox</b>（<code>h264_videotoolbox</code> / <code>hevc_videotoolbox</code>）硬件编解码，支持与 Windows 教师端/学生端完全互通。"
            )
            guide.setWordWrap(True)
            guide.setStyleSheet("font-size: 12px;")
            l3.addWidget(guide)
        else:
            guide = QLabel(
                f"<b>360 安全卫士 / 杀毒软件防误报说明：</b><br><br>"
                f"1. 本软件 {APP_VERSION} 采用未加壳（<code>--noupx</code>）原生目录架构、完整 Windows PE 数字版本信息、"
                f"标准安装目录与 Windows 计划任务自启，已消除常规注册表启动项与命令行误报。<br><br>"
                f"2. 若学生机或教师机装有 360 安全卫士，建议将其安装目录加入<b>信任区</b>一次即可永久免打扰：<br>"
                f"   打开 <b>360 安全卫士 -&gt; 木马查杀 -&gt; 左下角「信任区」-&gt; 添加信任目录</b>：<br>"
                f"   - 教师端目录：<code>{app_dir}</code><br>"
                f"   - 学生端目录：<code>C:\\Program Files\\ClassCastPro\\Student</code>（或 <code>C:\\Program Files (x86)\\ClassCastPro\\Student</code>）<br><br>"
                f"3. <b>与腾讯会议同时使用：</b>全程使用 DXGI 并发抓屏与 WASAPI 共享音频模式，可与腾讯会议同时远程共享屏幕与声音，互不抢占。"
            )
            guide.setWordWrap(True)
            guide.setStyleSheet("font-size: 12px;")
            l3.addWidget(guide)

            row_cp = QHBoxLayout()
            btn_cp_t = QPushButton("复制教师端目录")
            btn_cp_t.clicked.connect(lambda: QGuiApplication.clipboard().setText(app_dir))
            btn_cp_s = QPushButton("复制学生端目录")
            btn_cp_s.clicked.connect(lambda: QGuiApplication.clipboard().setText(r"C:\Program Files (x86)\ClassCastPro\Student"))
            row_cp.addWidget(btn_cp_t)
            row_cp.addWidget(btn_cp_s)
            row_cp.addStretch()
            l3.addLayout(row_cp)
        lay.addWidget(c3)
        lay.addStretch()
        return w

    def _browse_hw_dir(self):
        d = QFileDialog.getExistingDirectory(self, "选择学生作业保存目录", self.ed_hw_dir.text().strip() or str(Path.home() / "Desktop"))
        if d:
            self.ed_hw_dir.setText(d)

    def _open_hw_dir(self):
        d = Path(self.ed_hw_dir.text().strip() or str(Path.home() / "Desktop" / "学生提交作业"))
        d.mkdir(parents=True, exist_ok=True)
        open_path_in_os(d)

    def _browse_rec_dir(self):
        d = QFileDialog.getExistingDirectory(self, "选择录屏保存目录", self.ed_rec_dir.text().strip() or str(Path.home() / "Desktop"))
        if d:
            self.ed_rec_dir.setText(d)

    def _open_rec_dir(self):
        d = Path(self.ed_rec_dir.text().strip() or str(Path.home() / "Desktop" / "课堂录屏"))
        d.mkdir(parents=True, exist_ok=True)
        open_path_in_os(d)

    def _on_mode_changed(self):
        self.ed_tpl.setEnabled(self.cmb_mode.currentData() == "custom")
        self._update_preview()

    def _reload_audio_devices(self, initial: bool = False):
        cur_lb = self.cfg.get("loopback_device", "") if initial else (self.cmb_lb_dev.currentData() or "")
        cur_mic = self.cfg.get("mic_device", "") if initial else (self.cmb_mic_dev.currentData() or "")
        lbs, mics = list_audio_devices()

        self.cmb_lb_dev.clear()
        sel_lb = 0
        for i, (key, label) in enumerate(lbs):
            self.cmb_lb_dev.addItem(label, key)
            if key == cur_lb:
                sel_lb = i
        self.cmb_lb_dev.setCurrentIndex(sel_lb)

        self.cmb_mic_dev.clear()
        sel_mic = 0
        for i, (key, label) in enumerate(mics):
            self.cmb_mic_dev.addItem(label, key)
            if key == cur_mic:
                sel_mic = i
        self.cmb_mic_dev.setCurrentIndex(sel_mic)

    def _on_audio_mode_changed(self):
        am = self.cmb_rec_audio.currentData()
        self.cmb_lb_dev.setEnabled(am in ("both", "loopback"))
        self.cmb_mic_dev.setEnabled(am in ("both", "mic"))

    def _draft_rec_cfg(self) -> dict:
        d = dict(self.cfg)
        d["record_dir"] = self.ed_rec_dir.text().strip()
        d["record_name_mode"] = self.cmb_mode.currentData()
        d["record_prefix"] = self.ed_prefix.text().strip() or "课堂录屏"
        d["record_custom_pattern"] = self.ed_tpl.text().strip() or "{前缀}_{日期}_{时间}"
        d["record_quality"] = self.cmb_qual.currentData()
        d["record_fps"] = int(self.cmb_fps.currentData())
        d["record_audio_mode"] = self.cmb_rec_audio.currentData()
        d["loopback_device"] = self.cmb_lb_dev.currentData() or ""
        d["mic_device"] = self.cmb_mic_dev.currentData() or ""
        return d

    def _update_preview(self):
        try:
            p = build_record_path(self._draft_rec_cfg(), ensure_dir=False)
            self.lbl_preview.setText(str(p))
        except Exception as e:
            self.lbl_preview.setText(f"预览失败：{e}")

    def _refresh_auto_label(self):
        reg, desc = is_autostart_registered(TEACHER_TASK_NAME)
        color = "#1D8F44" if reg else "#C96A00"
        self.lbl_auto.setText(f"<b>教师端开机自动启动：</b><span style='color:{color};'>{desc}</span>")

    def _enable_autostart(self):
        if getattr(sys, "frozen", False):
            target = Path(sys.executable)
        elif IS_MAC:
            target = Path("/Applications/ClassCast Pro 教师端.app/Contents/MacOS/ClassCastTeacher")
            if not target.exists():
                target = Path(sys.executable)
        else:
            target = get_app_root() / "dist" / "ClassCast教师端" / "ClassCast教师端.exe"
        ok, desc = register_autostart_task(TEACHER_TASK_NAME, target, highest=True, interactive_elevate=True)
        if ok:
            QMessageBox.information(self, "设置成功", f"已开启教师端开机自动启动：\n{desc}")
        else:
            QMessageBox.warning(self, "设置失败", desc)
        self._refresh_auto_label()

    def _disable_autostart(self):
        unregister_autostart_task(TEACHER_TASK_NAME, interactive_elevate=True)
        self._refresh_auto_label()

    def _do_elevate(self):
        if relaunch_as_admin():
            self.accept()
            if self.on_elevate_quit:
                self.on_elevate_quit()

    def _save_and_accept(self):
        draft = self._draft_rec_cfg()
        rec_dir = get_default_record_dir(draft)
        hw_dir = Path(self.ed_hw_dir.text().strip() or str(Path.home() / "Desktop" / "学生提交作业"))
        try:
            rec_dir.mkdir(parents=True, exist_ok=True)
            hw_dir.mkdir(parents=True, exist_ok=True)
        except Exception as e:
            QMessageBox.warning(self, "目录无效", f"无法创建或访问目录：\n{e}")
            return

        new_ch = int(self.cmb_channel.currentData())
        want_sync = (new_ch != self.orig_channel and self.chk_sync_ch.isChecked())
        if want_sync:
            n_on = len(self.online_students)
            ans = QMessageBox.question(
                self,
                "确认迁移在线学生频道",
                f"您已勾选「同时将当前在线学生一并迁移到新频道」。\n\n"
                f"确定将【频道 {self.orig_channel}】当前在线的 {n_on} 台学生全部切到【频道 {new_ch}】吗？\n"
                f"（如果只是想切去管理另一间教室，请点「否」并取消该勾选。）",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if ans != QMessageBox.Yes:
                return
        self.sync_students_to_new_channel = want_sync
        self.new_homework_dir = hw_dir

        self.cfg["channel"] = new_ch
        self.cfg["multicast_ip"] = channel_to_multicast_ip(new_ch)
        self.cfg["monitor_index"] = int(self.cmb_def_mon.currentData() or 0)
        self.cfg["homework_dir"] = str(hw_dir)
        self.cfg["unlock_password"] = self.ed_unlock_pwd.text().strip() or "admin"
        self.cfg["record_dir"] = str(rec_dir)
        self.cfg["record_name_mode"] = draft["record_name_mode"]
        self.cfg["record_prefix"] = draft["record_prefix"]
        self.cfg["record_custom_pattern"] = draft["record_custom_pattern"]
        self.cfg["record_quality"] = draft["record_quality"]
        self.cfg["record_fps"] = draft["record_fps"]
        self.cfg["record_monitor_index"] = int(self.cmb_rec_mon.currentData() if self.cmb_rec_mon.currentData() is not None else -1)
        self.cfg["keep_record_on_cast_stop"] = bool(self.chk_keep_rec_on_stop.isChecked())
        self.cfg["record_max_mb"] = int(self.spn_rec_max_mb.value())
        self.cfg["record_min_seconds"] = int(self.spn_rec_min_sec.value())
        self.cfg["record_audio_mode"] = draft["record_audio_mode"]
        self.cfg["loopback_device"] = draft["loopback_device"]
        self.cfg["mic_device"] = draft["mic_device"]
        self.cfg["mic_denoise_boost"] = bool(self.chk_mic_denoise.isChecked())
        self.cfg["mcp_enabled"] = bool(self.chk_mcp_enabled.isChecked())
        self.cfg["mcp_notes_dir"] = self.ed_mcp_notes_dir.text().strip()
        self.cfg["mcp_whisper_model"] = str(self.cmb_mcp_whisper.currentData() or "small")
        save_config(self.cfg)
        self.accept()


class PollDialog(QDialog):
    """Custom classroom poll creator with editable persistent presets + real-time live voting results."""

    def __init__(self, on_launch_poll, on_close_poll, total_students: int, alias_resolver, parent=None, cfg: dict | None = None):
        super().__init__(parent)
        self.on_launch_poll = on_launch_poll
        self.on_close_poll = on_close_poll
        self.total_students = max(1, total_students)
        self.alias_resolver = alias_resolver
        self.cfg: dict = cfg if isinstance(cfg, dict) else {}
        self.active_poll_id: str | None = None
        self.options_list: list[str] = []
        self.votes: dict[str, tuple[str, list[int]]] = {}  # ip -> (display_name, [choice_indices])
        self.option_edits: list[QLineEdit] = []
        self.result_bars: list[tuple[QProgressBar, QLabel]] = []
        self._init_presets()

        self.setWindowTitle("课堂自定义投票")
        self.resize(620, 620)
        self.setStyleSheet(DARK_DIALOG_STYLE)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        # Editable Preset Selector Bar
        preset_card = QFrame()
        preset_card.setObjectName("Card")
        play = QVBoxLayout(preset_card)
        play.setContentsMargins(12, 10, 12, 10)
        play.setSpacing(8)

        prow1 = QHBoxLayout()
        prow1.setSpacing(8)
        prow1.addWidget(QLabel("<b>常用预设：</b>"))
        self.cmb_preset = QComboBox()
        self.cmb_preset.currentIndexChanged.connect(self._on_preset_selected)
        prow1.addWidget(self.cmb_preset, 1)

        self.btn_set_def = QPushButton("设为默认")
        self.btn_set_def.setToolTip("将当前选中的预设设为打开课堂投票时的默认预填项")
        self.btn_set_def.clicked.connect(self._on_set_default_preset)
        prow1.addWidget(self.btn_set_def)
        play.addLayout(prow1)

        prow2 = QHBoxLayout()
        prow2.setSpacing(6)
        self.btn_upd_preset = QPushButton("保存修改到当前预设")
        self.btn_upd_preset.setToolTip("将下方修改后的题目、单多选与选项覆盖保存到当前选中的预设")
        self.btn_upd_preset.clicked.connect(self._on_update_preset_clicked)
        prow2.addWidget(self.btn_upd_preset)

        self.btn_new_preset = QPushButton("另存为新预设...")
        self.btn_new_preset.clicked.connect(self._on_save_new_preset_clicked)
        prow2.addWidget(self.btn_new_preset)

        self.btn_del_preset = QPushButton("删除预设")
        self.btn_del_preset.clicked.connect(self._on_delete_preset_clicked)
        prow2.addWidget(self.btn_del_preset)

        self.btn_rst_preset = QPushButton("恢复默认预设")
        self.btn_rst_preset.clicked.connect(self._on_reset_presets_clicked)
        prow2.addWidget(self.btn_rst_preset)
        prow2.addStretch()
        play.addLayout(prow2)
        root.addWidget(preset_card)

        # Composer section
        comp = QFrame()
        comp.setObjectName("Card")
        clay = QVBoxLayout(comp)
        clay.setSpacing(8)

        clay.addWidget(QLabel("<b>投票题目：</b>"))
        self.ed_q = QLineEdit()
        self.ed_q.setPlaceholderText("例如：大家当前案例的完成进度如何？")
        clay.addWidget(self.ed_q)

        mode_row = QHBoxLayout()
        self.rb_single = QRadioButton("单选")
        self.rb_single.setChecked(True)
        self.rb_multi = QRadioButton("多选")
        mode_row.addWidget(QLabel("投票类型："))
        mode_row.addWidget(self.rb_single)
        mode_row.addWidget(self.rb_multi)
        mode_row.addStretch()
        btn_add_opt = QPushButton("+ 添加选项")
        btn_add_opt.clicked.connect(lambda: self._add_option_row(""))
        btn_rm_opt = QPushButton("- 删除末尾")
        btn_rm_opt.clicked.connect(self._remove_last_option)
        mode_row.addWidget(btn_add_opt)
        mode_row.addWidget(btn_rm_opt)
        clay.addLayout(mode_row)

        self.opt_box = QVBoxLayout()
        self.opt_box.setSpacing(6)
        clay.addLayout(self.opt_box)

        act_row = QHBoxLayout()
        self.btn_start = QPushButton("向学生发起投票")
        self.btn_start.setObjectName("PrimaryBtn")
        self.btn_start.clicked.connect(self._start_poll)
        self.btn_stop = QPushButton("结束当前投票")
        self.btn_stop.setObjectName("DangerBtn")
        self.btn_stop.setEnabled(False)
        self.btn_stop.clicked.connect(self._stop_poll)
        self.btn_copy = QPushButton("复制统计")
        self.btn_copy.clicked.connect(self._copy_results)
        act_row.addWidget(self.btn_start)
        act_row.addWidget(self.btn_stop)
        act_row.addWidget(self.btn_copy)
        clay.addLayout(act_row)
        root.addWidget(comp)

        # Live results section
        self.lbl_summary = QLabel("<b>实时投票统计：</b>尚未发起投票")
        root.addWidget(self.lbl_summary)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet("QScrollArea { border: 1px solid #E5E5EA; border-radius: 10px; background: #FBFBFD; }")
        self.res_host = QWidget()
        self.res_lay = QVBoxLayout(self.res_host)
        self.res_lay.setAlignment(Qt.AlignTop)
        self.res_lay.setSpacing(8)
        scroll.setWidget(self.res_host)
        root.addWidget(scroll, 1)

        # Populate presets & auto-load the configured default preset
        self._refresh_preset_combo(select_idx=self.default_preset_idx)
        self.load_preset(self.default_preset_idx)

    def _init_presets(self):
        raw = self.cfg.get("poll_presets")
        if isinstance(raw, list) and raw:
            valid = []
            for p in raw:
                if isinstance(p, dict) and p.get("question") and isinstance(p.get("options"), list) and len(p["options"]) >= 2:
                    valid.append({
                        "title": str(p.get("title") or p["question"][:14]),
                        "question": str(p["question"]),
                        "multi": bool(p.get("multi", False)),
                        "options": [str(o) for o in p["options"][:8]],
                    })
            self.presets: list[dict] = valid if valid else copy.deepcopy(DEFAULT_POLL_PRESETS)
        else:
            self.presets = copy.deepcopy(DEFAULT_POLL_PRESETS)
        idx = int(self.cfg.get("default_poll_preset_idx", 0) or 0)
        self.default_preset_idx: int = idx if 0 <= idx < len(self.presets) else 0

    def _persist_presets(self):
        self.cfg["poll_presets"] = copy.deepcopy(self.presets)
        self.cfg["default_poll_preset_idx"] = self.default_preset_idx
        if self.cfg:
            try:
                save_config(self.cfg)
            except Exception:
                pass

    def _refresh_preset_combo(self, select_idx: int | None = None):
        target_idx = self.cmb_preset.currentIndex() if select_idx is None else select_idx
        self.cmb_preset.blockSignals(True)
        self.cmb_preset.clear()
        for i, p in enumerate(self.presets):
            tag = " [默认]" if i == self.default_preset_idx else ""
            kind = "多选" if p.get("multi") else "单选"
            self.cmb_preset.addItem(f"{p['title']} ({kind}){tag}")
        if 0 <= target_idx < len(self.presets):
            self.cmb_preset.setCurrentIndex(target_idx)
        elif self.presets:
            self.cmb_preset.setCurrentIndex(0)
        self.cmb_preset.blockSignals(False)
        self.btn_del_preset.setEnabled(len(self.presets) > 1)

    def _on_preset_selected(self, idx: int):
        if 0 <= idx < len(self.presets):
            self.load_preset(idx)

    def load_preset(self, idx: int):
        if not (0 <= idx < len(self.presets)):
            return
        p = self.presets[idx]
        self.ed_q.setText(str(p.get("question", "")))
        if p.get("multi"):
            self.rb_multi.setChecked(True)
        else:
            self.rb_single.setChecked(True)
        # Clear current option rows & rebuild exactly matching preset options
        while self.option_edits:
            ed = self.option_edits.pop()
            self.opt_box.removeWidget(ed)
            ed.deleteLater()
        for opt in (p.get("options") or ["选项 A", "选项 B"])[:8]:
            self._add_option_row(str(opt))

    def _collect_current_form(self) -> tuple[str, bool, list[str]] | None:
        q = self.ed_q.text().strip()
        opts = [ed.text().strip() for ed in self.option_edits if ed.text().strip()]
        if not q or len(opts) < 2:
            return None
        return q, self.rb_multi.isChecked(), opts

    def update_current_preset(self) -> bool:
        idx = self.cmb_preset.currentIndex()
        data = self._collect_current_form()
        if not (0 <= idx < len(self.presets)) or data is None:
            return False
        q, multi, opts = data
        self.presets[idx]["question"] = q
        self.presets[idx]["multi"] = multi
        self.presets[idx]["options"] = opts
        self._persist_presets()
        self._refresh_preset_combo(select_idx=idx)
        return True

    def save_as_new_preset(self, title: str) -> bool:
        clean_title = str(title or "").strip()
        data = self._collect_current_form()
        if not clean_title or data is None:
            return False
        q, multi, opts = data
        self.presets.append({"title": clean_title, "question": q, "multi": multi, "options": opts})
        new_idx = len(self.presets) - 1
        self._persist_presets()
        self._refresh_preset_combo(select_idx=new_idx)
        return True

    def set_default_preset(self, idx: int) -> bool:
        if not (0 <= idx < len(self.presets)):
            return False
        self.default_preset_idx = idx
        self._persist_presets()
        self._refresh_preset_combo(select_idx=idx)
        return True

    def delete_current_preset(self) -> bool:
        idx = self.cmb_preset.currentIndex()
        if len(self.presets) <= 1 or not (0 <= idx < len(self.presets)):
            return False
        self.presets.pop(idx)
        if self.default_preset_idx >= len(self.presets):
            self.default_preset_idx = 0
        elif idx < self.default_preset_idx:
            self.default_preset_idx -= 1
        next_idx = min(idx, len(self.presets) - 1)
        self._persist_presets()
        self._refresh_preset_combo(select_idx=next_idx)
        self.load_preset(next_idx)
        return True

    def _on_update_preset_clicked(self):
        if not self.update_current_preset():
            QMessageBox.information(self, "提示", "请先填写完整的投票题目及至少 2 个有效选项。")
            return
        idx = self.cmb_preset.currentIndex()
        QMessageBox.information(self, "预设已更新", f"已将当前修改保存到预设「{self.presets[idx]['title']}」。")

    def _on_save_new_preset_clicked(self):
        data = self._collect_current_form()
        if data is None:
            QMessageBox.information(self, "提示", "请先填写投票题目及至少 2 个有效选项。")
            return
        suggested = data[0][:14]
        title, ok = QInputDialog.getText(self, "另存为新投票预设", "请输入新预设名称：", text=suggested)
        if not ok or not title.strip():
            return
        if self.save_as_new_preset(title.strip()):
            QMessageBox.information(self, "预设已保存", f"已新增投票预设「{title.strip()}」。")

    def _on_set_default_preset(self):
        idx = self.cmb_preset.currentIndex()
        if self.set_default_preset(idx):
            QMessageBox.information(self, "默认预设已更新", f"下次打开「课堂投票」时将默认加载「{self.presets[idx]['title']}」。")

    def _on_delete_preset_clicked(self):
        if len(self.presets) <= 1:
            return
        idx = self.cmb_preset.currentIndex()
        name = self.presets[idx]["title"]
        ans = QMessageBox.question(self, "删除预设", f"确定要删除投票预设「{name}」吗？", QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if ans == QMessageBox.Yes:
            self.delete_current_preset()

    def _on_reset_presets_clicked(self):
        ans = QMessageBox.question(
            self, "恢复默认预设", "确定恢复为系统内置的 4 套课堂投票预设吗？（自定义预设将被替换）",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if ans == QMessageBox.Yes:
            self.presets = copy.deepcopy(DEFAULT_POLL_PRESETS)
            self.default_preset_idx = 0
            self._persist_presets()
            self._refresh_preset_combo(select_idx=0)
            self.load_preset(0)

    def _add_option_row(self, text: str):
        if len(self.option_edits) >= 8:
            return
        idx = len(self.option_edits) + 1
        ed = QLineEdit(text)
        ed.setPlaceholderText(f"选项 {chr(64 + idx)} 内容...")
        self.option_edits.append(ed)
        self.opt_box.addWidget(ed)

    def _remove_last_option(self):
        if len(self.option_edits) <= 2:
            return
        ed = self.option_edits.pop()
        self.opt_box.removeWidget(ed)
        ed.deleteLater()

    def _start_poll(self):
        q = self.ed_q.text().strip()
        if not q:
            QMessageBox.information(self, "提示", "请先输入投票题目。")
            return
        opts = [ed.text().strip() for ed in self.option_edits if ed.text().strip()]
        if len(opts) < 2:
            QMessageBox.information(self, "提示", "请至少填写 2 个有效选项。")
            return
        self.active_poll_id = uuid.uuid4().hex[:10]
        self.poll_closed = False
        self.options_list = opts
        self.votes.clear()
        self._rebuild_result_widgets()
        self.btn_stop.setEnabled(True)
        self.on_launch_poll(self.active_poll_id, q, opts, self.rb_multi.isChecked())
        self._refresh_results()

    def _stop_poll(self):
        if self.active_poll_id:
            self.poll_closed = True
            self.on_close_poll(self.active_poll_id)
            self.lbl_summary.setText(f"<b>投票已结束：</b>共 {len(self.votes)} 人参与")
            self.btn_stop.setEnabled(False)

    def _rebuild_result_widgets(self):
        while self.res_lay.count():
            item = self.res_lay.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self.result_bars.clear()
        for i, opt in enumerate(self.options_list):
            lbl_opt = QLabel(f"<b>{chr(65 + i)}. {opt}</b>")
            bar = QProgressBar()
            bar.setRange(0, 100)
            bar.setValue(0)
            bar.setFormat("0 票 (0%)")
            lbl_voters = QLabel("投票人：暂无")
            lbl_voters.setWordWrap(True)
            lbl_voters.setStyleSheet("color: #94a3b8; font-size: 12px;")
            self.res_lay.addWidget(lbl_opt)
            self.res_lay.addWidget(bar)
            self.res_lay.addWidget(lbl_voters)
            self.result_bars.append((bar, lbl_voters))

    def record_vote(self, vote: dict):
        if getattr(self, "poll_closed", False):
            return
        if not self.active_poll_id or vote.get("poll_id") != self.active_poll_id:
            return
        ip = str(vote.get("ip", ""))
        raw_name = str(vote.get("name", ip))
        disp = self.alias_resolver(ip, raw_name)
        choices = [int(c) for c in (vote.get("choices") or []) if 0 <= int(c) < len(self.options_list)]
        if not choices:
            return
        self.votes[ip] = (disp, choices)
        self._refresh_results()

    def _refresh_results(self):
        total_voted = len(self.votes)
        self.lbl_summary.setText(f"<b>实时投票统计：</b>已投票 <span style='color:#4ade80;'>{total_voted}</span> / {self.total_students} 人")
        for i, (bar, lbl_voters) in enumerate(self.result_bars):
            voters = [name for _ip, (name, chs) in self.votes.items() if i in chs]
            cnt = len(voters)
            pct = int(round(cnt * 100.0 / max(1, total_voted))) if total_voted else 0
            bar.setValue(pct)
            bar.setFormat(f"{cnt} 票 ({pct}%)")
            lbl_voters.setText("投票人：" + ("、".join(voters) if voters else "暂无"))

    def _copy_results(self):
        if not self.options_list:
            return
        lines = [f"【课堂投票统计】{self.ed_q.text().strip()}（共 {len(self.votes)} 人参与）"]
        total_voted = len(self.votes)
        for i, opt in enumerate(self.options_list):
            voters = [name for _ip, (name, chs) in self.votes.items() if i in chs]
            pct = int(round(len(voters) * 100.0 / max(1, total_voted))) if total_voted else 0
            lines.append(f"{chr(65 + i)}. {opt}：{len(voters)} 票 ({pct}%) — {'、'.join(voters) if voters else '无'}")
        QGuiApplication.clipboard().setText("\n".join(lines))
        QMessageBox.information(self, "已复制", "投票统计结果已复制到剪贴板。")


class SendMessageDialog(QDialog):
    """Send an instant pop-up message to selected students or the entire class."""

    def __init__(self, scope_text: str, parent=None):
        super().__init__(parent)
        self.message_text = ""
        self.setWindowTitle(f"发送消息给【{scope_text}】")
        self.resize(480, 300)
        self.setStyleSheet(DARK_DIALOG_STYLE)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        root.addWidget(QLabel(f"发送对象：<b>{scope_text}</b>（将在学生桌面置顶弹窗提醒）"))

        quick_row = QHBoxLayout()
        for label, content in [
            ("交作业提醒", "同学们请保存当前作品，准备提交本节课作业！"),
            ("看大屏提醒", "请暂停操作，集中注意力看老师演示！"),
            ("休息提醒", "大家先休息 10 分钟，注意保存工程文件。"),
        ]:
            b = QPushButton(label)
            b.clicked.connect(lambda _=False, t=content: self.ed_msg.setPlainText(t))
            quick_row.addWidget(b)
        root.addLayout(quick_row)

        self.ed_msg = QPlainTextEdit()
        self.ed_msg.setPlaceholderText("输入要发给学生的通知或辅导消息...")
        root.addWidget(self.ed_msg, 1)

        btns = QHBoxLayout()
        btns.addStretch()
        b_cancel = QPushButton("取消")
        b_cancel.clicked.connect(self.reject)
        b_send = QPushButton("立即发送")
        b_send.setObjectName("PrimaryBtn")
        b_send.clicked.connect(self._on_send)
        btns.addWidget(b_cancel)
        btns.addWidget(b_send)
        root.addLayout(btns)

    def _on_send(self):
        txt = self.ed_msg.toPlainText().strip()
        if not txt:
            QMessageBox.information(self, "提示", "请输入要发送的消息内容。")
            return
        self.message_text = txt
        self.accept()


class OpenTargetDialog(QDialog):
    """Help students open a website URL, local/LAN folder, or run CMD/PowerShell commands with categorized editable presets."""

    _TAB_URL = 0
    _TAB_FOLDER = 1
    _TAB_CMD = 2

    def __init__(self, scope_text: str, parent=None, cfg: dict | None = None):
        super().__init__(parent)
        self.cfg: dict = cfg if isinstance(cfg, dict) else {}
        self.mode = "url"  # "url" | "folder" | "cmd"
        self.value = ""
        self.cmd_shell = "auto"  # "auto" | "powershell" | "cmd"
        self.show_window = False
        self.exec_cmdline = ""
        self._selected_preset_idx: int = -1
        self._init_presets()

        self.setWindowTitle(f"开网页 / 文件夹 / CMD 【{scope_text}】")
        self.resize(620, 460)
        self.setStyleSheet(
            DARK_DIALOG_STYLE
            + """
            QTabWidget#OpenTargetTabs QTabBar::tab:last {
                background-color: #FF9F0A;
                color: #FFFFFF;
                font-weight: 700;
            }
            QTabWidget#OpenTargetTabs QTabBar::tab:last:hover:!selected {
                background-color: #F59E0B;
                color: #FFFFFF;
            }
            QTabWidget#OpenTargetTabs QTabBar::tab:last:selected {
                background-color: #EA580C;
                color: #FFFFFF;
            }
            """
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        # ---- Top Categorized Editable Preset Bar ----
        preset_card = QFrame()
        preset_card.setObjectName("Card")
        play = QVBoxLayout(preset_card)
        play.setContentsMargins(12, 10, 12, 10)
        play.setSpacing(8)

        prow1 = QHBoxLayout()
        prow1.setSpacing(8)
        prow1.addWidget(QLabel("<b>常用预设：</b>"))
        self.cmb_preset = QComboBox()
        self.cmb_preset.setMaxVisibleItems(18)
        self.cmb_preset.currentIndexChanged.connect(self._on_preset_combo_changed)
        prow1.addWidget(self.cmb_preset, 1)
        play.addLayout(prow1)

        prow2 = QHBoxLayout()
        prow2.setSpacing(6)
        prow2.addWidget(QLabel("名称："))
        self.ed_preset_name = QLineEdit()
        self.ed_preset_name.setPlaceholderText("简短名称（可直接修改或作为新预设名）")
        prow2.addWidget(self.ed_preset_name, 1)

        self.btn_upd_preset = QPushButton("保存修改")
        self.btn_upd_preset.setToolTip("保存对当前预设名称、分类或内容的修改")
        self.btn_upd_preset.clicked.connect(self._on_update_preset_clicked)
        prow2.addWidget(self.btn_upd_preset)

        self.btn_save_new_preset = QPushButton("+ 新增预设")
        self.btn_save_new_preset.setToolTip("将当前名称与下方内容另存为新预设（按当前标签页自动分类）")
        self.btn_save_new_preset.clicked.connect(self._on_save_new_preset_clicked)
        prow2.addWidget(self.btn_save_new_preset)

        self.btn_del_preset = QPushButton("删除")
        self.btn_del_preset.clicked.connect(self._on_delete_preset_clicked)
        prow2.addWidget(self.btn_del_preset)

        self.btn_rst_preset = QPushButton("恢复默认")
        self.btn_rst_preset.clicked.connect(self._on_reset_presets_clicked)
        prow2.addWidget(self.btn_rst_preset)
        play.addLayout(prow2)
        root.addWidget(preset_card)

        # ---- Tabs in exact order: 1. 打开网页  2. 打开文件夹  3. CMD (orange-yellow) ----
        self.tabs = QTabWidget()
        self.tabs.setObjectName("OpenTargetTabs")

        # Tab 0: 打开网页
        w_url = QWidget()
        lu = QVBoxLayout(w_url)
        lu.setContentsMargins(12, 10, 12, 10)
        lu.setSpacing(8)
        lu.addWidget(QLabel("输入要帮学生用默认浏览器打开的网址："))
        self.ed_url = QLineEdit()
        self.ed_url.setPlaceholderText("例如：https://cg.wangshijiaoyujituan.cn/ 或 https://liblib.art")
        lu.addWidget(self.ed_url)
        lu.addStretch()
        self.tabs.addTab(w_url, "打开网页")

        # Tab 1: 打开文件夹
        w_dir = QWidget()
        ld = QVBoxLayout(w_dir)
        ld.setContentsMargins(12, 10, 12, 10)
        ld.setSpacing(8)
        ld.addWidget(QLabel("输入要帮学生打开的本地文件夹路径或局域网共享盘："))
        self.ed_dir = QLineEdit()
        self.ed_dir.setPlaceholderText(r"例如：\\jj 或 \\aijj 或 Desktop\教师分发文件 或 D:\素材")
        ld.addWidget(self.ed_dir)

        qrow = QHBoxLayout()
        qrow.setSpacing(6)
        for lbl, val in [
            (r"共享盘 \\jj", r"\\jj"),
            (r"桌面\教师分发文件", r"Desktop\教师分发文件"),
            ("桌面", "Desktop"),
        ]:
            b = QPushButton(lbl)
            b.clicked.connect(lambda _=False, v=val: self.ed_dir.setText(v))
            qrow.addWidget(b)
        qrow.addStretch()
        ld.addLayout(qrow)
        ld.addStretch()
        self.tabs.addTab(w_dir, "打开文件夹")

        # Tab 2: CMD (orange-yellow highlight tab; supports both CMD & PowerShell)
        w_cmd = QWidget()
        lc = QVBoxLayout(w_cmd)
        lc.setContentsMargins(12, 10, 12, 10)
        lc.setSpacing(8)

        sh_row = QHBoxLayout()
        sh_row.setSpacing(10)
        sh_row.addWidget(QLabel("执行环境："))
        self.rb_shell_auto = QRadioButton("自动识别 (推荐)")
        self.rb_shell_ps = QRadioButton("PowerShell")
        self.rb_shell_cmd = QRadioButton("CMD")
        self.rb_shell_auto.setChecked(True)
        for rb in (self.rb_shell_auto, self.rb_shell_ps, self.rb_shell_cmd):
            rb.toggled.connect(self._refresh_cmd_hint)
            sh_row.addWidget(rb)
        sh_row.addStretch()
        self.chk_show_win = QCheckBox("显示命令窗口")
        self.chk_show_win.setChecked(False)
        self.chk_show_win.setToolTip("默认后台静默执行不弹黑框；如需在学生机弹出可见窗口请勾选")
        self.chk_show_win.toggled.connect(self._refresh_cmd_hint)
        sh_row.addWidget(self.chk_show_win)
        lc.addLayout(sh_row)

        self.ed_cmd = QPlainTextEdit()
        self.ed_cmd.setMinimumHeight(110)
        self.ed_cmd.setFont(QFont("Consolas", 10))
        self.ed_cmd.setPlaceholderText(
            "直接粘贴 CMD 或 PowerShell 命令即可运行，支持多行与中文路径，例如：\n"
            "$s=(New-Object -ComObject WScript.Shell).CreateShortcut(([Environment]::GetFolderPath('Desktop') + '\\王氏教育.url')); "
            "$s.TargetPath='https://cg.wangshijiaoyujituan.cn/'; $s.Save()\n"
            "或 CMD：start cmd.exe / notepad.exe / ipconfig /flushdns"
        )
        self.ed_cmd.textChanged.connect(self._refresh_cmd_hint)
        lc.addWidget(self.ed_cmd, 1)

        self.lbl_cmd_hint = QLabel("提示：自动识别支持直接粘贴 PowerShell 脚本（含 $ 变量与中文）和经典 CMD 命令。")
        self.lbl_cmd_hint.setWordWrap(True)
        self.lbl_cmd_hint.setStyleSheet("color: #6E6E73; font-size: 12px;")
        lc.addWidget(self.lbl_cmd_hint)
        self.tabs.addTab(w_cmd, "CMD")

        last_tab = int(self.cfg.get("open_target_last_tab_v2", 0) or 0)
        self.tabs.setCurrentIndex(last_tab if 0 <= last_tab < 3 else 0)
        root.addWidget(self.tabs, 1)

        btns = QHBoxLayout()
        btns.addStretch()
        b_cancel = QPushButton("取消")
        b_cancel.clicked.connect(self.reject)
        self.btn_go = QPushButton("立即运行")
        self.btn_go.setObjectName("PrimaryBtn")
        self.btn_go.setDefault(True)
        self.btn_go.clicked.connect(self._on_go)
        btns.addWidget(b_cancel)
        btns.addWidget(self.btn_go)
        root.addLayout(btns)

        self._refresh_preset_combo(select_preset_idx=-1)
        self._refresh_cmd_hint()

    def _init_presets(self):
        raw = self.cfg.get("open_target_presets")
        if isinstance(raw, list) and raw:
            valid = []
            for p in raw:
                if isinstance(p, dict) and p.get("title") and p.get("value"):
                    m = str(p.get("mode") or "cmd").strip().lower()
                    if m not in ("url", "folder", "cmd"):
                        m = "cmd"
                    sh = str(p.get("shell") or "auto").strip().lower()
                    if sh not in ("auto", "powershell", "cmd"):
                        sh = "auto"
                    valid.append({
                        "title": str(p["title"]).strip()[:48],
                        "mode": m,
                        "value": str(p["value"]),
                        "shell": sh,
                        "show_window": bool(p.get("show_window", False)),
                    })
            self.presets: list[dict] = valid if valid else copy.deepcopy(DEFAULT_OPEN_TARGET_PRESETS)
        else:
            self.presets = copy.deepcopy(DEFAULT_OPEN_TARGET_PRESETS)

    def _persist_presets(self):
        self.cfg["open_target_presets"] = copy.deepcopy(self.presets)
        if self.cfg:
            try:
                save_config(self.cfg)
            except Exception:
                pass

    def _refresh_preset_combo(self, select_preset_idx: int = -1):
        """Populate categorized QComboBox grouped into 打开网页 / 打开文件夹 / CMD with concise preset names."""
        model = QStandardItemModel(self.cmb_preset)
        self.cmb_preset.blockSignals(True)
        self.cmb_preset.setModel(model)

        placeholder = QStandardItem("请选择常用预设...")
        placeholder.setData(-1, Qt.UserRole)
        placeholder.setForeground(QColor("#86868B"))
        model.appendRow(placeholder)

        hdr_font = QFont()
        hdr_font.setBold(True)
        hdr_font.setPointSize(9)

        selected_combo_row = 0
        categories = [
            ("url", "打开网页"),
            ("folder", "打开文件夹"),
            ("cmd", "CMD"),
        ]
        for mode_key, cat_title in categories:
            cat_items = [(idx, p) for idx, p in enumerate(self.presets) if p.get("mode", "cmd") == mode_key]
            hdr_item = QStandardItem(f"— {cat_title} —")
            hdr_item.setFlags(Qt.NoItemFlags)
            hdr_item.setFont(hdr_font)
            hdr_item.setForeground(QColor("#D97706" if mode_key == "cmd" else "#6E6E73"))
            hdr_item.setData(-2, Qt.UserRole)
            model.appendRow(hdr_item)

            if not cat_items:
                empty_item = QStandardItem("    暂无预设")
                empty_item.setFlags(Qt.NoItemFlags)
                empty_item.setForeground(QColor("#AEAEB2"))
                empty_item.setData(-2, Qt.UserRole)
                model.appendRow(empty_item)
                continue

            for p_idx, p in cat_items:
                it = QStandardItem(f"  {p['title']}")
                it.setData(p_idx, Qt.UserRole)
                it.setToolTip(f"{p['title']}（{cat_title}）\n{p.get('value', '')}")
                model.appendRow(it)
                if p_idx == select_preset_idx:
                    selected_combo_row = model.rowCount() - 1

        self.cmb_preset.setCurrentIndex(selected_combo_row)
        self.cmb_preset.blockSignals(False)
        self._selected_preset_idx = select_preset_idx if selected_combo_row > 0 else -1
        has_sel = 0 <= self._selected_preset_idx < len(self.presets)
        self.btn_upd_preset.setEnabled(has_sel)
        self.btn_del_preset.setEnabled(has_sel)

    def _on_preset_combo_changed(self, combo_row: int):
        p_idx = self.cmb_preset.itemData(combo_row, Qt.UserRole)
        if isinstance(p_idx, int) and 0 <= p_idx < len(self.presets):
            self.load_preset(p_idx)
        else:
            self._selected_preset_idx = -1
            self.btn_upd_preset.setEnabled(False)
            self.btn_del_preset.setEnabled(False)

    def _current_shell_mode(self) -> str:
        if self.rb_shell_ps.isChecked():
            return "powershell"
        if self.rb_shell_cmd.isChecked():
            return "cmd"
        return "auto"

    def _set_shell_mode(self, sh: str):
        if sh == "powershell":
            self.rb_shell_ps.setChecked(True)
        elif sh == "cmd":
            self.rb_shell_cmd.setChecked(True)
        else:
            self.rb_shell_auto.setChecked(True)

    def _refresh_cmd_hint(self, *_args):
        raw = self.ed_cmd.toPlainText().strip()
        sh = self._current_shell_mode()
        show_w = self.chk_show_win.isChecked()
        if not raw:
            self.lbl_cmd_hint.setText("提示：可直接粘贴 PowerShell 脚本（含 $ 变量与中文）或经典 CMD 命令。")
            return
        resolved = detect_command_shell(raw) if sh == "auto" else sh
        vis_txt = "显示窗口" if show_w else "后台静默"
        if resolved == "powershell":
            self.lbl_cmd_hint.setText(f"执行方式：PowerShell（UTF-16 编码防乱码 · {vis_txt}执行）")
        elif resolved == "explorer":
            self.lbl_cmd_hint.setText("执行方式：Windows 资源管理器（直接打开该局域网共享路径）")
        else:
            self.lbl_cmd_hint.setText(f"执行方式：Windows CMD（{vis_txt}执行）")

    def load_preset(self, idx: int) -> bool:
        if not (0 <= idx < len(self.presets)):
            return False
        p = self.presets[idx]
        m = p.get("mode", "cmd")
        val = str(p.get("value", ""))
        self._selected_preset_idx = idx
        self.ed_preset_name.setText(str(p.get("title", "")))
        if m == "url":
            self.tabs.setCurrentIndex(self._TAB_URL)
            self.ed_url.setText(val)
        elif m == "folder":
            self.tabs.setCurrentIndex(self._TAB_FOLDER)
            self.ed_dir.setText(val)
        else:
            self.tabs.setCurrentIndex(self._TAB_CMD)
            self._set_shell_mode(str(p.get("shell", "auto")))
            self.chk_show_win.setChecked(bool(p.get("show_window", False)))
            self.ed_cmd.setPlainText(val)
            self._refresh_cmd_hint()
        # Sync combo selection without re-triggering load_preset
        self.cmb_preset.blockSignals(True)
        for row in range(self.cmb_preset.count()):
            if self.cmb_preset.itemData(row, Qt.UserRole) == idx:
                self.cmb_preset.setCurrentIndex(row)
                break
        self.cmb_preset.blockSignals(False)
        self.btn_upd_preset.setEnabled(True)
        self.btn_del_preset.setEnabled(True)
        return True

    def _collect_current_form(self) -> dict | None:
        idx = self.tabs.currentIndex()
        if idx == self._TAB_URL:
            v = self.ed_url.text().strip()
            if not v:
                return None
            if not v.startswith(("http://", "https://")):
                v = "https://" + v
            return {"mode": "url", "value": v, "shell": "auto", "show_window": False}
        if idx == self._TAB_FOLDER:
            v = self.ed_dir.text().strip()
            if not v:
                return None
            return {"mode": "folder", "value": v, "shell": "auto", "show_window": False}
        v = self.ed_cmd.toPlainText().strip()
        if not v:
            return None
        return {
            "mode": "cmd",
            "value": v,
            "shell": self._current_shell_mode(),
            "show_window": bool(self.chk_show_win.isChecked()),
        }

    def save_as_new_preset(self, title: str = "") -> bool:
        clean_title = str(title or self.ed_preset_name.text() or "").strip()[:48]
        form = self._collect_current_form()
        if not clean_title or form is None:
            return False
        self.presets.append({"title": clean_title, **form})
        new_idx = len(self.presets) - 1
        self._persist_presets()
        self._refresh_preset_combo(select_preset_idx=new_idx)
        self.ed_preset_name.setText(clean_title)
        return True

    def update_selected_preset(self, new_title: str = "") -> bool:
        idx = self._selected_preset_idx
        form = self._collect_current_form()
        if not (0 <= idx < len(self.presets)) or form is None:
            return False
        clean_title = str(new_title or self.ed_preset_name.text() or self.presets[idx]["title"]).strip()[:48]
        if not clean_title:
            return False
        self.presets[idx].update({"title": clean_title, **form})
        self._persist_presets()
        self._refresh_preset_combo(select_preset_idx=idx)
        self.ed_preset_name.setText(clean_title)
        return True

    def delete_selected_preset(self) -> bool:
        idx = self._selected_preset_idx
        if not (0 <= idx < len(self.presets)):
            return False
        self.presets.pop(idx)
        self._persist_presets()
        self.ed_preset_name.clear()
        self._refresh_preset_combo(select_preset_idx=-1)
        return True

    def reset_default_presets(self) -> None:
        self.presets = copy.deepcopy(DEFAULT_OPEN_TARGET_PRESETS)
        self._persist_presets()
        self.ed_preset_name.clear()
        self._refresh_preset_combo(select_preset_idx=-1)

    def _on_save_new_preset_clicked(self):
        form = self._collect_current_form()
        if form is None:
            QMessageBox.information(self, "提示", "请先在下方填写要运行的网址、文件夹或 CMD 命令。")
            return
        name = self.ed_preset_name.text().strip()
        if not name:
            suggested = form["value"].replace("\n", " ").strip()[:20]
            title, ok = QInputDialog.getText(self, "新增预设", "请输入简短的预设名称：", text=suggested)
            if not ok or not title.strip():
                return
            name = title.strip()
        if self.save_as_new_preset(name):
            QMessageBox.information(self, "已保存预设", f"已保存预设「{name}」，下次可直接从下拉列表选中运行。")

    def _on_update_preset_clicked(self):
        idx = self._selected_preset_idx
        if not (0 <= idx < len(self.presets)):
            QMessageBox.information(self, "提示", "请先在下拉列表选中一条要修改的预设。")
            return
        if not self.update_selected_preset():
            QMessageBox.information(self, "提示", "请先填写有效的预设名称与下方内容。")
            return
        QMessageBox.information(self, "已保存修改", f"已更新预设「{self.presets[idx]['title']}」。")

    def _on_delete_preset_clicked(self):
        idx = self._selected_preset_idx
        if not (0 <= idx < len(self.presets)):
            QMessageBox.information(self, "提示", "请先在下拉列表选中一条要删除的预设。")
            return
        name = self.presets[idx]["title"]
        ans = QMessageBox.question(self, "删除预设", f"确定删除预设「{name}」吗？", QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if ans == QMessageBox.Yes:
            self.delete_selected_preset()

    def _on_reset_presets_clicked(self):
        ans = QMessageBox.question(
            self, "恢复默认预设", "确定恢复为系统内置预设吗？（当前自定义预设将被替换）",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if ans == QMessageBox.Yes:
            self.reset_default_presets()

    def _on_go(self):
        form = self._collect_current_form()
        if form is None:
            idx = self.tabs.currentIndex()
            tips = {
                self._TAB_URL: "请输入网址。",
                self._TAB_FOLDER: "请输入文件夹路径或共享盘路径（如 \\\\jj）。",
                self._TAB_CMD: "请输入要执行的 CMD / PowerShell 命令。",
            }
            QMessageBox.information(self, "提示", tips.get(idx, "请输入有效内容。"))
            return
        self.mode = form["mode"]
        self.value = form["value"]
        self.cmd_shell = form["shell"]
        self.show_window = bool(form["show_window"])
        if self.mode == "cmd":
            self.exec_cmdline, _ = prepare_student_command(
                self.value, shell_mode=self.cmd_shell, show_window=self.show_window
            )
        else:
            self.exec_cmdline = self.value
        if self.cfg:
            self.cfg["open_target_last_tab_v2"] = self.tabs.currentIndex()
            try:
                save_config(self.cfg)
            except Exception:
                pass
        self.accept()


class PowerControlDialog(QDialog):
    """Classroom power actions: immediate/10s shutdown/reboot, WOL, and teacher-side silent scheduled power on/off."""

    def __init__(
        self,
        scope_text: str,
        allow_wol: bool = True,
        parent=None,
        schedules: list[dict] | None = None,
        selected_targets: list[str] | None = None,
        on_schedules_changed=None,
    ):
        super().__init__(parent)
        self.chosen_action: str = ""
        self._scope_text = scope_text
        self._selected_targets = list(selected_targets or [])
        self._on_schedules_changed = on_schedules_changed
        self.schedules: list[dict] = copy.deepcopy(schedules) if isinstance(schedules, list) else []

        self.setWindowTitle(f"电源控制与定时开关机 - {scope_text}")
        self.resize(600, 510)
        self.setStyleSheet(DARK_DIALOG_STYLE)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)

        # ---- Tab 1: Immediate Power Control ----
        tab_now = QWidget()
        now_lay = QVBoxLayout(tab_now)
        now_lay.setContentsMargins(12, 12, 12, 12)
        now_lay.setSpacing(10)

        lbl = QLabel(f"目标范围：<b>{scope_text}</b><br>请选择要执行的即时电源操作（立即执行将强制关闭未保存程序）：")
        lbl.setWordWrap(True)
        now_lay.addWidget(lbl)

        row_now = QHBoxLayout()
        btn_shut_now = QPushButton("立即关机")
        btn_shut_now.setObjectName("DangerBtn")
        btn_shut_now.clicked.connect(lambda: self._pick("shutdown_now"))
        btn_reb_now = QPushButton("立即重启")
        btn_reb_now.setObjectName("DangerBtn")
        btn_reb_now.clicked.connect(lambda: self._pick("reboot_now"))
        row_now.addWidget(btn_shut_now)
        row_now.addWidget(btn_reb_now)
        now_lay.addLayout(row_now)

        row_10s = QHBoxLayout()
        btn_shut_10 = QPushButton("10秒倒计时关机")
        btn_shut_10.clicked.connect(lambda: self._pick("shutdown"))
        btn_reb_10 = QPushButton("10秒倒计时重启")
        btn_reb_10.clicked.connect(lambda: self._pick("reboot"))
        row_10s.addWidget(btn_shut_10)
        row_10s.addWidget(btn_reb_10)
        now_lay.addLayout(row_10s)

        btn_abort = QPushButton("取消倒计时关机 / 重启")
        btn_abort.clicked.connect(lambda: self._pick("abort"))
        now_lay.addWidget(btn_abort)

        if allow_wol:
            btn_wol = QPushButton("远程开机 (网络唤醒 WOL)...")
            btn_wol.setObjectName("PrimaryBtn")
            btn_wol.clicked.connect(lambda: self._pick("open_wol"))
            now_lay.addWidget(btn_wol)

        now_lay.addStretch()
        self.tabs.addTab(tab_now, "即时开关机")

        # ---- Tab 2: Student-Local Silent Scheduled Power On/Off ----
        tab_sched = QWidget()
        sc_lay = QVBoxLayout(tab_sched)
        sc_lay.setContentsMargins(12, 12, 12, 12)
        sc_lay.setSpacing(10)

        hint = QLabel(
            "计划将自动同步至「有线台式学生端」本地执行（教师机离线也能按时生效），学生端全程静默无任何弹窗或显示。"
            "笔记本电脑与 Wi-Fi 无线设备自动豁免，不受定时开关机影响；随时可勾选暂停或取消删除。"
        )
        hint.setWordWrap(True)
        hint.setStyleSheet(
            "QLabel { background: #F5F5F7; color: #515154; border: 1px solid #E5E5EA; "
            "border-radius: 8px; padding: 8px 10px; font-size: 12px; }"
        )
        sc_lay.addWidget(hint)

        add_box = QFrame()
        add_box.setObjectName("SchedAddBox")
        add_box.setStyleSheet(
            "QFrame#SchedAddBox { background: #FFFFFF; border: 1px solid #E5E5EA; border-radius: 10px; }"
        )
        ab_lay = QVBoxLayout(add_box)
        ab_lay.setContentsMargins(10, 10, 10, 10)
        ab_lay.setSpacing(8)

        row_f1 = QHBoxLayout()
        row_f1.setSpacing(8)
        self.cmb_sched_act = QComboBox()
        self.cmb_sched_act.addItem("定时开机 (本地唤醒+WOL)", "wake")
        self.cmb_sched_act.addItem("定时关机 (学生端静默)", "shutdown")
        self.cmb_sched_act.addItem("定时重启 (学生端静默)", "reboot")
        row_f1.addWidget(self.cmb_sched_act, 2)

        self.time_edit = QTimeEdit()
        self.time_edit.setDisplayFormat("HH:mm")
        self.time_edit.setTime(QTime(18, 0))
        self.time_edit.setFixedWidth(92)
        self.time_edit.setStyleSheet(
            "QTimeEdit { background: #FFFFFF; color: #1D1D1F; border: 1px solid #D2D2D7; "
            "border-radius: 7px; padding: 5px 8px; font-size: 13px; font-weight: 600; }"
        )
        row_f1.addWidget(self.time_edit)

        self.cmb_sched_rep = QComboBox()
        self.cmb_sched_rep.addItem("周一至周五 (周末停用)", "weekdays")
        self.cmb_sched_rep.addItem("周一至周日 (全周生效)", "daily")
        self.cmb_sched_rep.addItem("自定义星期", "custom")
        self.cmb_sched_rep.addItem("仅执行一次", "once")
        self.cmb_sched_rep.currentIndexChanged.connect(self._on_rep_preset_changed)
        row_f1.addWidget(self.cmb_sched_rep, 2)
        ab_lay.addLayout(row_f1)

        # 7 clickable weekday pills (Mon..Sun)
        row_days = QHBoxLayout()
        row_days.setSpacing(6)
        lbl_days = QLabel("生效星期：")
        lbl_days.setStyleSheet("color: #6E6E73; font-size: 12px;")
        row_days.addWidget(lbl_days)
        self.day_btns: list[QPushButton] = []
        day_pill_qss = (
            "QPushButton { background: #F2F2F7; color: #515154; border: 1px solid #D2D2D7; "
            "border-radius: 7px; font-size: 12px; font-weight: 600; padding: 2px 0px; }"
            "QPushButton:checked { background: #007AFF; color: #FFFFFF; border: 1px solid #007AFF; }"
            "QPushButton:disabled { background: #F5F5F7; color: #AEAEB2; border: 1px solid #E5E5EA; }"
        )
        for idx, d_lbl in enumerate(("周一", "周二", "周三", "周四", "周五", "周六", "周日")):
            b = QPushButton(d_lbl)
            b.setCheckable(True)
            b.setChecked(idx < 5)  # default: Mon-Fri
            b.setFixedSize(46, 26)
            b.setStyleSheet(day_pill_qss)
            b.clicked.connect(self._on_day_pill_clicked)
            self.day_btns.append(b)
            row_days.addWidget(b)
        row_days.addStretch()
        ab_lay.addLayout(row_days)

        row_f2 = QHBoxLayout()
        row_f2.setSpacing(8)
        lbl_sc = QLabel("作用范围：")
        lbl_sc.setStyleSheet("color: #6E6E73; font-size: 12px;")
        row_f2.addWidget(lbl_sc)

        self.cmb_sched_scope = QComboBox()
        self.cmb_sched_scope.addItem("全班有线台式机", "ALL")
        if self._selected_targets:
            self.cmb_sched_scope.addItem(f"指定机位：{scope_text}", "SELECTED")
            self.cmb_sched_scope.setCurrentIndex(1)
        row_f2.addWidget(self.cmb_sched_scope, 1)

        self.btn_add_sched = QPushButton("添加并同步定时")
        self.btn_add_sched.setObjectName("PrimaryBtn")
        self.btn_add_sched.clicked.connect(self._add_schedule)
        row_f2.addWidget(self.btn_add_sched)
        ab_lay.addLayout(row_f2)

        sc_lay.addWidget(add_box)

        self.sched_scroll = QScrollArea()
        self.sched_scroll.setWidgetResizable(True)
        self.sched_scroll.setStyleSheet(
            "QScrollArea { background: #FBFBFD; border: 1px solid #E5E5EA; border-radius: 10px; }"
        )
        self.sched_host = QWidget()
        self.sched_host.setObjectName("SchedHost")
        self.sched_host.setStyleSheet("QWidget#SchedHost { background: transparent; }")
        self.sched_list_lay = QVBoxLayout(self.sched_host)
        self.sched_list_lay.setContentsMargins(8, 8, 8, 8)
        self.sched_list_lay.setSpacing(6)
        self.sched_scroll.setWidget(self.sched_host)
        sc_lay.addWidget(self.sched_scroll, 1)

        self.tabs.addTab(tab_sched, "定时开关机")
        self._render_schedules()

        row_close = QHBoxLayout()
        self.lbl_sched_summary = QLabel()
        self.lbl_sched_summary.setStyleSheet("color: #6E6E73; font-size: 12px;")
        row_close.addWidget(self.lbl_sched_summary)
        row_close.addStretch()
        self.btn_clear_all_sched = QPushButton("一键取消全部定时")
        self.btn_clear_all_sched.setStyleSheet(
            "QPushButton { background: transparent; color: #FF3B30; border: 1px solid #FFD1CE; "
            "border-radius: 7px; padding: 5px 12px; font-size: 12px; font-weight: 600; }"
            "QPushButton:hover { background: #FFECEB; }"
        )
        self.btn_clear_all_sched.clicked.connect(self._clear_all_schedules)
        row_close.addWidget(self.btn_clear_all_sched)
        btn_close = QPushButton("关闭")
        btn_close.clicked.connect(self.reject)
        row_close.addWidget(btn_close)
        root.addLayout(row_close)
        self._update_summary()

    def _on_rep_preset_changed(self):
        rep = str(self.cmb_sched_rep.currentData() or "weekdays")
        is_once = (rep == "once")
        for i, b in enumerate(self.day_btns):
            b.setEnabled(not is_once)
            if rep == "weekdays":
                b.setChecked(i < 5)
            elif rep == "daily":
                b.setChecked(True)

    def _on_day_pill_clicked(self):
        picked = [i for i, b in enumerate(self.day_btns) if b.isChecked()]
        if not picked:
            # Always keep at least one day checked in weekly mode
            sender = self.sender()
            if isinstance(sender, QPushButton):
                sender.setChecked(True)
            return
        self.cmb_sched_rep.blockSignals(True)
        if picked == [0, 1, 2, 3, 4]:
            self.cmb_sched_rep.setCurrentIndex(0)
        elif picked == [0, 1, 2, 3, 4, 5, 6]:
            self.cmb_sched_rep.setCurrentIndex(1)
        else:
            self.cmb_sched_rep.setCurrentIndex(2)
        self.cmb_sched_rep.blockSignals(False)

    @staticmethod
    def _format_days_label(sched: dict) -> str:
        rep = str(sched.get("repeat") or "daily")
        if rep == "once":
            return "仅执行一次"
        raw = sched.get("days")
        if isinstance(raw, list) and raw:
            days = sorted({int(d) for d in raw if isinstance(d, (int, float)) and 0 <= int(d) <= 6})
        else:
            days = [0, 1, 2, 3, 4] if rep == "weekdays" else [0, 1, 2, 3, 4, 5, 6]
        if days == [0, 1, 2, 3, 4]:
            return "周一至周五 (周末停用)"
        if days == [0, 1, 2, 3, 4, 5, 6]:
            return "周一至周日 (全周)"
        if days == [5, 6]:
            return "仅周末 (周六、日)"
        names = ("一", "二", "三", "四", "五", "六", "日")
        return "周" + "、".join(names[d] for d in days)

    def _emit_schedules_changed(self):
        self._update_summary()
        if callable(self._on_schedules_changed):
            try:
                self._on_schedules_changed(copy.deepcopy(self.schedules))
            except Exception:
                pass

    def _update_summary(self):
        active = sum(1 for s in self.schedules if s.get("enabled", True))
        self.lbl_sched_summary.setText(f"已启用 {active} 条定时任务（仅限有线台式，笔记本自动豁免）")
        self.tabs.setTabText(1, f"定时开关机 ({active})" if active > 0 else "定时开关机")
        if hasattr(self, "btn_clear_all_sched"):
            self.btn_clear_all_sched.setVisible(len(self.schedules) > 0)

    def _add_schedule(self):
        act = str(self.cmb_sched_act.currentData() or "shutdown")
        t_str = self.time_edit.time().toString("HH:mm")
        rep = str(self.cmb_sched_rep.currentData() or "weekdays")
        days = [] if rep == "once" else [i for i, b in enumerate(self.day_btns) if b.isChecked()]
        if rep != "once" and not days:
            days = [0, 1, 2, 3, 4]
        if rep != "once":
            if days == [0, 1, 2, 3, 4]:
                rep = "weekdays"
            elif days == [0, 1, 2, 3, 4, 5, 6]:
                rep = "daily"
            else:
                rep = "custom"
        scope = str(self.cmb_sched_scope.currentData() or "ALL")
        item = {
            "id": f"ps_{uuid.uuid4().hex[:8]}",
            "enabled": True,
            "action": act,
            "time": t_str,
            "repeat": rep,
            "days": days,
            "scope": scope,
            "target_keys": list(self._selected_targets) if scope == "SELECTED" else [],
            "scope_label": self._scope_text if scope == "SELECTED" else "全班有线台式机",
            "last_run_date": "",
        }
        self.schedules.append(item)
        self.schedules.sort(key=lambda x: (str(x.get("time") or ""), str(x.get("action") or "")))
        self._render_schedules()
        self._emit_schedules_changed()

    def _toggle_schedule(self, sid: str, checked: bool):
        for s in self.schedules:
            if s.get("id") == sid:
                s["enabled"] = bool(checked)
                if checked:
                    s["last_run_date"] = ""
                break
        self._emit_schedules_changed()

    def _delete_schedule(self, sid: str):
        self.schedules = [s for s in self.schedules if s.get("id") != sid]
        self._render_schedules()
        self._emit_schedules_changed()

    def _clear_all_schedules(self):
        if not self.schedules:
            return
        self.schedules = []
        self._render_schedules()
        self._emit_schedules_changed()

    def _render_schedules(self):
        while self.sched_list_lay.count():
            it = self.sched_list_lay.takeAt(0)
            w = it.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()

        if not self.schedules:
            empty = QLabel("暂无定时开关机任务，可在上方设置时间与生效星期后点击「添加并同步定时」。")
            empty.setAlignment(Qt.AlignCenter)
            empty.setStyleSheet("color: #8E8E93; font-size: 12px; padding: 28px 8px;")
            self.sched_list_lay.addWidget(empty)
            self.sched_list_lay.addStretch()
            return

        act_meta = {
            "wake": ("开机", "#E8F8EE", "#1B7F3A", "#B7E7C7"),
            "shutdown": ("关机", "#FFECEB", "#C82319", "#FFC6C2"),
            "reboot": ("重启", "#FFF3E0", "#B85600", "#FFD59E"),
        }

        for s in self.schedules:
            sid = str(s.get("id") or "")
            act = str(s.get("action") or "shutdown")
            lbl_txt, bg, fg, bd = act_meta.get(act, ("关机", "#FFECEB", "#C82319", "#FFC6C2"))
            days_txt = self._format_days_label(s)
            sc_lbl = str(s.get("scope_label") or "全班有线台式机")
            t_str = str(s.get("time") or "18:00")

            row_card = QFrame()
            row_card.setObjectName("SchedRowCard")
            row_card.setStyleSheet(
                "QFrame#SchedRowCard { background: #FFFFFF; border: 1px solid #E5E5EA; border-radius: 9px; }"
            )
            rl = QHBoxLayout(row_card)
            rl.setContentsMargins(10, 7, 10, 7)
            rl.setSpacing(8)

            chk = QCheckBox()
            chk.setToolTip("取消勾选可暂停此定时任务并立即从学生端移除")
            chk.setChecked(bool(s.get("enabled", True)))
            chk.toggled.connect(lambda c, _id=sid: self._toggle_schedule(_id, c))
            rl.addWidget(chk)

            badge = QLabel(lbl_txt)
            badge.setStyleSheet(
                f"background: {bg}; color: {fg}; border: 1px solid {bd}; border-radius: 6px; "
                "padding: 2px 7px; font-size: 11px; font-weight: 700;"
            )
            rl.addWidget(badge)

            lbl_time = QLabel(t_str)
            lbl_time.setStyleSheet("font-size: 14px; font-weight: 700; color: #1D1D1F; min-width: 46px;")
            rl.addWidget(lbl_time)

            lbl_desc = QLabel(f"{days_txt} · {sc_lbl}")
            lbl_desc.setStyleSheet("font-size: 12px; color: #515154;")
            rl.addWidget(lbl_desc, 1)

            btn_del = QPushButton("取消")
            btn_del.setFixedHeight(26)
            btn_del.setToolTip("彻底删除此定时任务并从所有学生端移除")
            btn_del.setStyleSheet(
                "QPushButton { background: transparent; color: #FF3B30; border: 1px solid #FFD1CE; "
                "border-radius: 6px; padding: 2px 10px; font-size: 11px; font-weight: 600; }"
                "QPushButton:hover { background: #FFECEB; }"
            )
            btn_del.clicked.connect(lambda _=False, _id=sid: self._delete_schedule(_id))
            rl.addWidget(btn_del)
            self.sched_list_lay.addWidget(row_card)

        self.sched_list_lay.addStretch()

    def _pick(self, act: str):
        self.chosen_action = act
        self.accept()


class WakeOnLanDialog(QDialog):
    """Manage remembered student MAC addresses and wake powered-off PCs via Wake-on-LAN."""

    def __init__(self, cfg: dict, online_ips: set[str], alias_resolver, on_log, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self.online_ips = online_ips
        self.alias_resolver = alias_resolver
        self.on_log = on_log

        cur_ch = max(1, min(32, int(self.cfg.get("channel", 1) or 1)))
        self.setWindowTitle(f"远程开机 (网络唤醒 WOL · 频道 {cur_ch})")
        self.resize(620, 460)
        self.setStyleSheet(DARK_DIALOG_STYLE)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        info = QLabel(
            "学生机只要上线过一次，教师端就会自动记住其网卡 MAC 地址。"
            "勾选离线机器或点击「一键唤醒全部离线学生机」即可通过局域网魔术包远程开机。"
        )
        info.setWordWrap(True)
        info.setStyleSheet("color: #94a3b8; font-size: 12px;")
        root.addWidget(info)

        self.lst = QListWidget()
        root.addWidget(self.lst, 1)

        row_act = QHBoxLayout()
        btn_wake_off = QPushButton("一键唤醒全部离线学生机")
        btn_wake_off.setObjectName("PrimaryBtn")
        btn_wake_off.clicked.connect(self._wake_all_offline)

        btn_wake_sel = QPushButton("唤醒勾选的机器")
        btn_wake_sel.clicked.connect(self._wake_checked)

        btn_add = QPushButton("手动添加 MAC")
        btn_add.clicked.connect(self._add_manual)

        btn_del = QPushButton("删除选中记录")
        btn_del.clicked.connect(self._remove_selected)

        row_act.addWidget(btn_wake_off)
        row_act.addWidget(btn_wake_sel)
        row_act.addWidget(btn_add)
        row_act.addWidget(btn_del)
        root.addLayout(row_act)

        tip = QLabel(
            "提示：远程开机依赖学生机主板 BIOS 及网卡已开启 Wake-on-LAN (WOL) 功能且网线已接通电源；"
            "发送魔术包后学生机通常在 3~15 秒内启动并自动上线。"
        )
        tip.setWordWrap(True)
        tip.setStyleSheet("color: #64748b; font-size: 11px;")
        root.addWidget(tip)

        row_close = QHBoxLayout()
        row_close.addStretch()
        btn_close = QPushButton("关闭")
        btn_close.clicked.connect(self.accept)
        row_close.addWidget(btn_close)
        root.addLayout(row_close)

        self._reload_list()

    def _reload_list(self):
        self.lst.clear()
        known = self.cfg.get("known_students") or {}
        cur_ch = max(1, min(32, int(self.cfg.get("channel", 1) or 1)))
        entries = []
        for mac, rec in known.items():
            if not known_student_matches_channel(rec, cur_ch):
                continue
            ip = str(rec.get("ip", ""))
            raw = str(rec.get("name", ip or mac))
            disp = self.alias_resolver(ip, raw)
            is_on = ip in self.online_ips
            entries.append((0 if not is_on else 1, disp, ip, mac, is_on))
        entries.sort()

        if not entries:
            it = QListWidgetItem("暂无已记录的学生机 MAC 地址（学生上线后会自动记录，或点击「手动添加 MAC」）")
            it.setFlags(Qt.NoItemFlags)
            self.lst.addItem(it)
            return

        for _ord, disp, ip, mac, is_on in entries:
            tag = "[在线]" if is_on else "[离线]"
            ip_str = ip if ip else "未知IP"
            item = QListWidgetItem(f"{tag}  {disp}  |  {ip_str}  |  MAC: {mac}")
            item.setData(Qt.UserRole, (mac, disp, ip, is_on))
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Unchecked if is_on else Qt.Checked)
            self.lst.addItem(item)

    def _send_wol_batch(self, targets: list[tuple[str, str, str]]):
        if not targets:
            QMessageBox.information(self, "提示", "没有需要唤醒的机器。")
            return
        teacher_ip = self.cfg.get("teacher_ip", "")
        ok_names = []
        for mac, disp, ip in targets:
            extra = []
            if ip and ip.count(".") == 3:
                ps = ip.split(".")
                extra.append(f"{ps[0]}.{ps[1]}.{ps[2]}.255")
            if send_wol_magic_packet(mac, local_ip=teacher_ip, extra_broadcasts=extra):
                ok_names.append(f"{disp}({mac})")
        if self.on_log and ok_names:
            self.on_log(f"已发送网络唤醒魔术包 (WOL) -> 共 {len(ok_names)} 台：{', '.join(ok_names[:5])}{' 等' if len(ok_names) > 5 else ''}")
        QMessageBox.information(self, "已发送开机指令", f"已向 {len(ok_names)} 台机器发送 Wake-on-LAN 网络唤醒魔术包。\n学生机将在数秒内启动并自动上线。")

    def _wake_all_offline(self):
        targets = []
        for i in range(self.lst.count()):
            data = self.lst.item(i).data(Qt.UserRole)
            if data and not data[3]:
                targets.append((data[0], data[1], data[2]))
        self._send_wol_batch(targets)

    def _wake_checked(self):
        targets = []
        for i in range(self.lst.count()):
            it = self.lst.item(i)
            data = it.data(Qt.UserRole)
            if data and it.checkState() == Qt.Checked:
                targets.append((data[0], data[1], data[2]))
        self._send_wol_batch(targets)

    def _add_manual(self):
        mac_raw, ok = QInputDialog.getText(self, "手动添加学生机 MAC", "输入学生机网卡 MAC 地址（例如 AA:BB:CC:DD:EE:FF 或 AA-BB-CC-DD-EE-FF）：")
        if not ok or not mac_raw.strip():
            return
        mac = normalize_mac(mac_raw.strip())
        if not mac:
            QMessageBox.warning(self, "格式错误", "MAC 地址格式无效，请输入 12 位十六进制地址。")
            return
        name, ok2 = QInputDialog.getText(self, "备注名称", "输入该机器的备注姓名/机位名：", text=mac)
        if not ok2:
            return
        known = self.cfg.setdefault("known_students", {})
        cur_ch = max(1, min(32, int(self.cfg.get("channel", 1) or 1)))
        known[mac] = {"mac": mac, "ip": "", "name": name.strip() or mac, "channel": cur_ch}
        save_config(self.cfg)
        self._reload_list()

    def _remove_selected(self):
        it = self.lst.currentItem()
        if not it:
            return
        data = it.data(Qt.UserRole)
        if not data:
            return
        mac = data[0]
        known = self.cfg.get("known_students") or {}
        if mac in known:
            known.pop(mac, None)
            save_config(self.cfg)
            self._reload_list()


def format_bytes(n: int) -> str:
    val = float(max(0, int(n)))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if val < 1024.0 or unit == "TB":
            return f"{val:.2f} {unit}" if unit in ("GB", "TB") else (f"{val:.1f} {unit}" if unit != "B" else f"{int(val)} B")
        val /= 1024.0
    return f"{n} B"


class _DropListWidget(QListWidget):
    """QListWidget with drag-and-drop file/folder support and Apple highlight feedback."""

    def __init__(self, on_paths_dropped, parent=None):
        super().__init__(parent)
        self._on_paths_dropped = on_paths_dropped
        self.setAcceptDrops(True)
        self.viewport().setAcceptDrops(True)
        self._default_style = (
            "QListWidget { background: #FBFBFD; border: 2px dashed #D2D2D7; border-radius: 10px; padding: 6px; }"
        )
        self._hover_style = (
            "QListWidget { background: #EAF3FF; border: 2px dashed #007AFF; border-radius: 10px; padding: 6px; }"
        )
        self.setStyleSheet(self._default_style)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            self.setStyleSheet(self._hover_style)
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragLeaveEvent(self, event):
        self.setStyleSheet(self._default_style)
        super().dragLeaveEvent(event)

    def dropEvent(self, event):
        self.setStyleSheet(self._default_style)
        if event.mimeData().hasUrls():
            paths = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
            if paths and self._on_paths_dropped:
                self._on_paths_dropped(paths)
            event.acceptProposedAction()
        else:
            event.ignore()


class DistributeSelectDialog(QDialog):
    """Select or drag-and-drop single/multiple files (including multi-GB large files) and/or entire folders to distribute."""

    def __init__(self, scope_text: str, parent=None):
        super().__init__(parent)
        self.sources: list[Path] = []
        self.file_entries: list[tuple[str, Path]] = []
        self.empty_dirs: list[str] = []
        self.transfer_title: str = ""
        self.total_bytes: int = 0

        self.setWindowTitle(f"分发文件 / 文件夹 - {scope_text}")
        self.resize(600, 440)
        self.setAcceptDrops(True)
        self.setStyleSheet(DARK_DIALOG_STYLE)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        root.addWidget(
            QLabel(
                f"发送对象：<b>{scope_text}</b>（可直接拖拽文件或整个文件夹到下方列表，支持多 GB 大文件流式高速分发）"
            )
        )

        self.lst = _DropListWidget(self.add_dropped_paths, self)
        root.addWidget(self.lst, 1)

        row_add = QHBoxLayout()
        btn_files = QPushButton("添加文件 (支持大文件)...")
        btn_files.clicked.connect(self._add_files)
        btn_folder = QPushButton("添加整个文件夹...")
        btn_folder.clicked.connect(self._add_folder)
        btn_rm = QPushButton("移除选中")
        btn_rm.clicked.connect(self._remove_selected)
        btn_clr = QPushButton("清空")
        btn_clr.clicked.connect(self._clear_all)
        row_add.addWidget(btn_files)
        row_add.addWidget(btn_folder)
        row_add.addWidget(btn_rm)
        row_add.addWidget(btn_clr)
        root.addLayout(row_add)

        self.lbl_summary = QLabel("已选：0 项（可将文件或文件夹直接拖入上方区域）")
        self.lbl_summary.setStyleSheet("color: #007AFF; font-weight: 600;")
        root.addWidget(self.lbl_summary)

        btns = QHBoxLayout()
        btns.addStretch()
        b_cancel = QPushButton("取消")
        b_cancel.clicked.connect(self.reject)
        b_go = QPushButton("开始分发")
        b_go.setObjectName("PrimaryBtn")
        b_go.clicked.connect(self._on_start)
        btns.addWidget(b_cancel)
        btns.addWidget(b_go)
        root.addLayout(btns)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            self.lst.setStyleSheet(self.lst._hover_style)
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragLeaveEvent(self, event):
        self.lst.setStyleSheet(self.lst._default_style)
        super().dragLeaveEvent(event)

    def dropEvent(self, event):
        self.lst.setStyleSheet(self.lst._default_style)
        if event.mimeData().hasUrls():
            paths = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
            self.add_dropped_paths(paths)
            event.acceptProposedAction()
        else:
            event.ignore()

    def add_dropped_paths(self, raw_paths: list[str]) -> int:
        added = 0
        for raw in raw_paths:
            if not raw:
                continue
            p = Path(raw)
            if p.exists() and p not in self.sources:
                self.sources.append(p)
                added += 1
        if added:
            self._refresh_list()
        return added

    def _add_files(self):
        fs, _ = QFileDialog.getOpenFileNames(self, "选择要分发的文件（支持多选与大文件）")
        for f in fs:
            p = Path(f)
            if p not in self.sources and p.exists():
                self.sources.append(p)
        self._refresh_list()

    def _add_folder(self):
        d = QFileDialog.getExistingDirectory(self, "选择要分发的整个文件夹")
        if d:
            p = Path(d)
            if p not in self.sources and p.exists():
                self.sources.append(p)
            self._refresh_list()

    def _remove_selected(self):
        row = self.lst.currentRow()
        if 0 <= row < len(self.sources):
            self.sources.pop(row)
            self._refresh_list()

    def _clear_all(self):
        self.sources.clear()
        self._refresh_list()

    def _scan_source(self, src: Path) -> tuple[list[tuple[str, Path]], list[str], int]:
        entries: list[tuple[str, Path]] = []
        empties: list[str] = []
        total = 0
        if src.is_file():
            sz = src.stat().st_size
            entries.append((src.name, src))
            total = sz
        elif src.is_dir():
            base_name = src.name
            for dirpath, dirnames, filenames in os.walk(src):
                dp = Path(dirpath)
                rel_dir = dp.relative_to(src).as_posix()
                prefix = base_name if rel_dir == "." else f"{base_name}/{rel_dir}"
                if not filenames and not dirnames:
                    empties.append(prefix)
                for fn in filenames:
                    fp = dp / fn
                    try:
                        sz = fp.stat().st_size
                    except Exception:
                        sz = 0
                    entries.append((f"{prefix}/{fn}", fp))
                    total += sz
            if not entries and not empties:
                empties.append(base_name)
        return entries, empties, total

    def _refresh_list(self):
        self.lst.clear()
        total_files = 0
        total_bytes = 0
        for src in self.sources:
            if src.is_file():
                sz = src.stat().st_size
                total_files += 1
                total_bytes += sz
                self.lst.addItem(f"[文件]  {src.name}  ({format_bytes(sz)})")
            elif src.is_dir():
                entries, _emp, sz = self._scan_source(src)
                total_files += len(entries)
                total_bytes += sz
                self.lst.addItem(f"[文件夹]  {src.name}  ({len(entries)} 个文件, {format_bytes(sz)})")
        self.lbl_summary.setText(f"总计：{total_files} 个文件，总大小 {format_bytes(total_bytes)}")

    def _on_start(self):
        if not self.sources:
            QMessageBox.information(self, "提示", "请先添加至少一个文件或文件夹。")
            return
        all_entries: list[tuple[str, Path]] = []
        all_empties: list[str] = []
        total = 0
        for src in self.sources:
            ents, emps, sz = self._scan_source(src)
            all_entries.extend(ents)
            all_empties.extend(emps)
            total += sz
        if not all_entries and not all_empties:
            QMessageBox.information(self, "提示", "所选目录为空，没有可分发的内容。")
            return
        self.file_entries = all_entries
        self.empty_dirs = all_empties
        self.total_bytes = total
        if len(self.sources) == 1:
            self.transfer_title = self.sources[0].name
        else:
            self.transfer_title = f"{self.sources[0].name} 等 {len(self.sources)} 项"
        self.accept()


class FileTransferProgressDialog(QDialog):
    """Non-modal Teacher-side real-time progress monitor for file & folder distribution."""

    def __init__(
        self,
        tid: str,
        title: str,
        total_files: int,
        total_bytes: int,
        expected_students: list[tuple[str, str]],
        parent=None,
    ):
        super().__init__(parent)
        self.tid = tid
        self.title = title
        self.total_files = total_files
        self.total_bytes = total_bytes
        self._rows: dict[str, tuple[QLabel, QLabel, QProgressBar]] = {}
        self._done_ips: set[str] = set()
        self._err_ips: set[str] = set()

        self.setWindowTitle(f"文件分发实时进度 - {title}")
        self.resize(640, 480)
        self.setStyleSheet(DARK_DIALOG_STYLE)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        self.lbl_head = QLabel(
            f"<b>分发内容：</b>{title}（共 {total_files} 个文件，总大小 {format_bytes(total_bytes)}）"
        )
        self.lbl_head.setWordWrap(True)
        root.addWidget(self.lbl_head)

        self.lbl_overall = QLabel(f"总体进度：0 / {len(expected_students)} 台学生已完成")
        self.lbl_overall.setStyleSheet("color: #007AFF; font-weight: 600;")
        root.addWidget(self.lbl_overall)

        self.overall_bar = QProgressBar()
        self.overall_bar.setRange(0, 100)
        self.overall_bar.setValue(0)
        self.overall_bar.setFormat("等待学生接收...")
        root.addWidget(self.overall_bar)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet("QScrollArea { border: 1px solid #E5E5EA; border-radius: 10px; background: #FBFBFD; }")
        self.host = QWidget()
        self.rows_lay = QVBoxLayout(self.host)
        self.rows_lay.setAlignment(Qt.AlignTop)
        self.rows_lay.setSpacing(8)
        self.rows_lay.setContentsMargins(10, 10, 10, 10)
        scroll.setWidget(self.host)
        root.addWidget(scroll, 1)

        for ip, disp in expected_students:
            self._ensure_row(ip, disp)

        btns = QHBoxLayout()
        btns.addStretch()
        btn_close = QPushButton("关闭窗口（后台继续传输）")
        btn_close.clicked.connect(self.close)
        btns.addWidget(btn_close)
        root.addLayout(btns)

    def _ensure_row(self, ip: str, disp: str):
        if ip in self._rows:
            return self._rows[ip]
        card = QFrame()
        card.setObjectName("Card")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(10, 8, 10, 8)
        cl.setSpacing(4)

        top = QHBoxLayout()
        lbl_name = QLabel(f"<b>{disp}</b> ({ip})")
        lbl_stat = QLabel("等待学生开始接收...")
        lbl_stat.setStyleSheet("color: #94a3b8; font-size: 12px;")
        top.addWidget(lbl_name)
        top.addStretch()
        top.addWidget(lbl_stat)
        cl.addLayout(top)

        bar = QProgressBar()
        bar.setRange(0, 100)
        bar.setValue(0)
        bar.setFormat("0%")
        cl.addWidget(bar)

        self.rows_lay.addWidget(card)
        self._rows[ip] = (lbl_name, lbl_stat, bar)
        return self._rows[ip]

    def update_student_progress(self, prog: dict, disp_name: str):
        if prog.get("tid") != self.tid:
            return
        ip = str(prog.get("ip", ""))
        if not ip:
            return
        lbl_name, lbl_stat, bar = self._ensure_row(ip, disp_name)
        lbl_name.setText(f"<b>{disp_name}</b> ({ip})")

        done_b = int(prog.get("done_bytes", 0))
        tot_b = max(1, int(prog.get("total_bytes", self.total_bytes or 1)))
        done_f = int(prog.get("done_files", 0))
        tot_f = max(1, int(prog.get("total_files", self.total_files or 1)))
        spd = float(prog.get("speed_mbps", 0.0))
        status = str(prog.get("status", "downloading"))
        err = str(prog.get("error", ""))

        pct = 100 if status == "done" else min(99, int(done_b * 100 / tot_b))
        bar.setValue(pct)

        if status == "done":
            self._done_ips.add(ip)
            self._err_ips.discard(ip)
            bar.setFormat("100% - 已完成")
            lbl_stat.setText(f"已完成 | {format_bytes(done_b)} | {done_f}/{tot_f} 文件")
            lbl_stat.setStyleSheet("color: #1D8F44; font-size: 12px; font-weight: 600;")
        elif status == "error":
            self._err_ips.add(ip)
            bar.setFormat("传输失败")
            lbl_stat.setText(f"失败：{err}")
            lbl_stat.setStyleSheet("color: #FF3B30; font-size: 12px; font-weight: 600;")
        else:
            bar.setFormat(f"{pct}%")
            lbl_stat.setText(
                f"{format_bytes(done_b)} / {format_bytes(tot_b)} | {spd:.1f} MB/s | {done_f}/{tot_f} 文件"
            )
            lbl_stat.setStyleSheet("color: #007AFF; font-size: 12px;")

        total_stu = max(1, len(self._rows))
        done_cnt = len(self._done_ips)
        err_cnt = len(self._err_ips)
        overall_pct = int(round(sum(r[2].value() for r in self._rows.values()) / total_stu))
        self.overall_bar.setValue(overall_pct)
        err_part = f"（失败 {err_cnt} 台）" if err_cnt else ""
        self.lbl_overall.setText(f"总体进度：{done_cnt} / {total_stu} 台学生已完成{err_part}")
        self.overall_bar.setFormat(f"总体 {overall_pct}% ({done_cnt}/{total_stu} 台完成)")


def _fmt_chat_time(ts: float) -> str:
    try:
        dt = datetime.fromtimestamp(float(ts))
        now = datetime.now()
        if dt.date() == now.date():
            return dt.strftime("%H:%M:%S")
        return dt.strftime("%m-%d %H:%M")
    except Exception:
        return ""


class FloatingStudentMsgPopup(QFrame):
    """Apple-style translucent floating notification toast on Teacher desktop (zero black corners):
    click body to open full 24h chat, or reply inline.
    """

    open_chat_requested = Signal(str, str)  # peer_key, ip
    reply_submitted = Signal(str, str, str)  # peer_key, ip, reply_text
    dismissed = Signal(str)  # peer_key

    SHADOW_PAD = 12

    def __init__(self, peer_key: str, ip: str, student_name: str, text: str, ts: float, parent=None):
        super().__init__(parent)
        self.peer_key = peer_key
        self.ip = ip
        self.student_name = student_name
        self.setObjectName("FloatingMsgCard")
        self.setWindowFlags(Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setAutoFillBackground(False)
        self.setFixedWidth(366 + self.SHADOW_PAD * 2)

        self.setStyleSheet(
            "QFrame#FloatingMsgCard {"
            "  background: transparent;"
            "  border: none;"
            "  font-family: 'SF Pro Text', 'PingFang SC', 'Microsoft YaHei UI';"
            "}"
            "QLabel { background: transparent; color: #1D1D1F; }"
            "QLineEdit {"
            "  background: #F2F2F7; color: #1D1D1F; border: 1px solid #D2D2D7;"
            "  border-radius: 8px; padding: 6px 10px; font-size: 12px;"
            "}"
            "QLineEdit:focus { border: 1.5px solid #007AFF; background: #FFFFFF; }"
            "QPushButton#ReplyBtn {"
            "  background: #007AFF; color: #FFFFFF; border: none; border-radius: 8px;"
            "  padding: 6px 14px; font-size: 12px; font-weight: 600;"
            "}"
            "QPushButton#ReplyBtn:hover { background: #0066D6; }"
            "QPushButton#CloseBtn {"
            "  background: transparent; color: #8E8E93; border: none; border-radius: 10px;"
            "  font-size: 14px; font-weight: 600; padding: 0px;"
            "}"
            "QPushButton#CloseBtn:hover { background: #F2F2F7; color: #1D1D1F; }"
        )

        root = QVBoxLayout(self)
        pad = self.SHADOW_PAD
        root.setContentsMargins(pad + 14, pad + 12, pad + 14, pad + 12)
        root.setSpacing(8)

        # Clickable header + message body area -> opens full 24h chat dialog
        self.click_area = QWidget(self)
        self.click_area.setStyleSheet("background: transparent;")
        self.click_area.setCursor(Qt.PointingHandCursor)
        ca_lay = QVBoxLayout(self.click_area)
        ca_lay.setContentsMargins(0, 0, 0, 0)
        ca_lay.setSpacing(5)

        hdr = QHBoxLayout()
        hdr.setSpacing(6)
        dot = QFrame()
        dot.setFixedSize(8, 8)
        dot.setStyleSheet("background: #007AFF; border-radius: 4px; border: none;")
        hdr.addWidget(dot)

        self.lbl_sender = QLabel(f"{student_name}")
        self.lbl_sender.setStyleSheet("font-size: 13px; font-weight: 700; color: #1D1D1F;")
        hdr.addWidget(self.lbl_sender, 1)

        self.lbl_time = QLabel(_fmt_chat_time(ts))
        self.lbl_time.setStyleSheet("font-size: 11px; color: #86868B;")
        hdr.addWidget(self.lbl_time)

        btn_x = QPushButton("x")
        btn_x.setObjectName("CloseBtn")
        btn_x.setFixedSize(22, 22)
        btn_x.setToolTip("关闭悬浮提示（消息仍保留 24 小时）")
        btn_x.clicked.connect(self._on_dismiss)
        hdr.addWidget(btn_x)
        ca_lay.addLayout(hdr)

        self.lbl_body = QLabel(text)
        self.lbl_body.setWordWrap(True)
        self.lbl_body.setMaximumHeight(68)
        self.lbl_body.setStyleSheet("font-size: 13px; color: #1D1D1F; padding: 2px 0px;")
        ca_lay.addWidget(self.lbl_body)

        self.lbl_hint = QLabel("单击此处打开 24 小时完整会话弹窗，或在下方直接回复")
        self.lbl_hint.setStyleSheet("font-size: 11px; color: #007AFF;")
        ca_lay.addWidget(self.lbl_hint)

        root.addWidget(self.click_area)

        # Inline quick-reply bar directly on the floating popup
        reply_row = QHBoxLayout()
        reply_row.setSpacing(6)
        self.ed_reply = QLineEdit()
        self.ed_reply.setPlaceholderText("快捷回复该学生 (Enter 发送)...")
        self.ed_reply.returnPressed.connect(self._on_reply)
        reply_row.addWidget(self.ed_reply, 1)

        self.btn_reply = QPushButton("回复")
        self.btn_reply.setObjectName("ReplyBtn")
        self.btn_reply.clicked.connect(self._on_reply)
        reply_row.addWidget(self.btn_reply)
        root.addLayout(reply_row)

        self.click_area.mousePressEvent = self._on_area_clicked
        orig_ed_press = self.ed_reply.mousePressEvent
        def _ed_press(ev):
            self.activateWindow()
            self.ed_reply.setFocus()
            orig_ed_press(ev)
        self.ed_reply.mousePressEvent = _ed_press
        self.adjustSize()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        pad = float(self.SHADOW_PAD)
        rect = QRectF(pad, pad, max(20.0, self.width() - pad * 2.0), max(20.0, self.height() - pad * 2.0))
        radius = 14.0
        # Soft translucent multi-layer Apple ambient shadow (never clips to black corners!)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(15, 23, 42, 10))
        p.drawRoundedRect(rect.adjusted(-3.0, 1.5, 3.0, 6.0), radius + 3.0, radius + 3.0)
        p.setBrush(QColor(15, 23, 42, 18))
        p.drawRoundedRect(rect.adjusted(-1.0, 0.5, 1.0, 3.0), radius + 1.0, radius + 1.0)
        # Crisp white rounded card
        p.setBrush(QColor(255, 255, 255, 252))
        p.setPen(QPen(QColor(209, 209, 214, 235), 1.0))
        p.drawRoundedRect(rect, radius, radius)

    def update_message(self, ip: str, student_name: str, text: str, ts: float):
        self.ip = ip
        self.student_name = student_name
        self.lbl_sender.setText(student_name)
        self.lbl_time.setText(_fmt_chat_time(ts))
        self.lbl_body.setText(text)
        self.lbl_hint.setText("单击此处打开 24 小时完整会话弹窗，或在下方直接回复")
        self.lbl_hint.setStyleSheet("font-size: 11px; color: #007AFF;")
        self.adjustSize()

    def _on_area_clicked(self, event):
        if event.button() == Qt.LeftButton:
            self.open_chat_requested.emit(self.peer_key, self.ip)

    def _on_reply(self):
        txt = self.ed_reply.text().strip()
        if not txt:
            return
        self.ed_reply.clear()
        self.reply_submitted.emit(self.peer_key, self.ip, txt)
        self.lbl_hint.setText(f"已回复：{txt[:24]}{'...' if len(txt) > 24 else ''}")
        self.lbl_hint.setStyleSheet("font-size: 11px; color: #1D8F44; font-weight: 600;")
        QTimer.singleShot(2600, self._on_dismiss)

    def _on_dismiss(self):
        self.hide()
        self.dismissed.emit(self.peer_key)


class FloatingHandRaisePopup(QFrame):
    """Apple-style translucent always-on-top popup on Teacher desktop when a student raises hand.
    Zero black corners, zero emoji, non-focus-stealing, with instant Remote Control / Chat / Clear Hand actions.
    """

    remote_control_requested = Signal(str)  # ip
    open_chat_requested = Signal(str)  # ip
    clear_hand_requested = Signal(str)  # ip
    focus_student_requested = Signal(str)  # ip
    dismissed = Signal(str)  # ip

    SHADOW_PAD = 12

    def __init__(self, ip: str, student_name: str, hand_msg: str, ts: float, parent=None):
        super().__init__(parent)
        self.ip = ip
        self.student_name = student_name
        self.hand_msg = str(hand_msg or "").strip()
        self.setObjectName("FloatingHandCard")
        self.setWindowFlags(Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setAutoFillBackground(False)
        self.setFixedWidth(366 + self.SHADOW_PAD * 2)

        self.setStyleSheet(
            "QFrame#FloatingHandCard {"
            "  background: transparent;"
            "  border: none;"
            "  font-family: 'SF Pro Text', 'PingFang SC', 'Microsoft YaHei UI';"
            "}"
            "QLabel { background: transparent; color: #1D1D1F; }"
            "QLabel#HandBadge {"
            "  background: #FFF3E0; color: #C25E00; border: 1px solid #FFD59E;"
            "  border-radius: 6px; padding: 2px 7px; font-size: 11px; font-weight: 700;"
            "}"
            "QPushButton#HandRemoteBtn {"
            "  background: #007AFF; color: #FFFFFF; border: none; border-radius: 8px;"
            "  padding: 6px 12px; font-size: 12px; font-weight: 600;"
            "}"
            "QPushButton#HandRemoteBtn:hover { background: #0066D6; }"
            "QPushButton#HandChatBtn {"
            "  background: #F2F2F7; color: #1D1D1F; border: 1px solid #E5E5EA; border-radius: 8px;"
            "  padding: 6px 12px; font-size: 12px; font-weight: 600;"
            "}"
            "QPushButton#HandChatBtn:hover { background: #E5E5EA; }"
            "QPushButton#HandClearBtn {"
            "  background: #FFF3E0; color: #B85600; border: 1px solid #FFD59E; border-radius: 8px;"
            "  padding: 6px 12px; font-size: 12px; font-weight: 600;"
            "}"
            "QPushButton#HandClearBtn:hover { background: #FFE6C2; }"
            "QPushButton#CloseBtn {"
            "  background: transparent; color: #8E8E93; border: none; border-radius: 10px;"
            "  font-size: 14px; font-weight: 600; padding: 0px;"
            "}"
            "QPushButton#CloseBtn:hover { background: #F2F2F7; color: #1D1D1F; }"
        )

        root = QVBoxLayout(self)
        pad = self.SHADOW_PAD
        root.setContentsMargins(pad + 14, pad + 12, pad + 14, pad + 12)
        root.setSpacing(8)

        # Clickable header + message body area -> brings Teacher window forward & selects the student
        self.click_area = QWidget(self)
        self.click_area.setObjectName("HandClickArea")
        self.click_area.setStyleSheet("QWidget#HandClickArea { background: transparent; }")
        self.click_area.setCursor(Qt.PointingHandCursor)
        ca_lay = QVBoxLayout(self.click_area)
        ca_lay.setContentsMargins(0, 0, 0, 0)
        ca_lay.setSpacing(5)

        hdr = QHBoxLayout()
        hdr.setSpacing(6)
        dot = QFrame()
        dot.setFixedSize(8, 8)
        dot.setStyleSheet("background: #FF9500; border-radius: 4px; border: none;")
        hdr.addWidget(dot)

        self.lbl_badge = QLabel("举手提问")
        self.lbl_badge.setObjectName("HandBadge")
        hdr.addWidget(self.lbl_badge)

        self.lbl_sender = QLabel(student_name)
        self.lbl_sender.setStyleSheet("font-size: 13px; font-weight: 700; color: #1D1D1F;")
        hdr.addWidget(self.lbl_sender, 1)

        self.lbl_time = QLabel(_fmt_chat_time(ts))
        self.lbl_time.setStyleSheet("font-size: 11px; color: #86868B;")
        hdr.addWidget(self.lbl_time)

        btn_x = QPushButton("x")
        btn_x.setObjectName("CloseBtn")
        btn_x.setFixedSize(22, 22)
        btn_x.setToolTip("暂时关闭提醒（学生仍保持举手状态）")
        btn_x.clicked.connect(self._on_dismiss)
        hdr.addWidget(btn_x)
        ca_lay.addLayout(hdr)

        self.lbl_body = QLabel()
        self.lbl_body.setWordWrap(True)
        self.lbl_body.setMaximumHeight(68)
        self.lbl_body.setStyleSheet("font-size: 13px; color: #1D1D1F; padding: 2px 0px;")
        ca_lay.addWidget(self.lbl_body)

        self.lbl_sub = QLabel()
        self.lbl_sub.setStyleSheet("font-size: 11px; color: #86868B;")
        ca_lay.addWidget(self.lbl_sub)

        root.addWidget(self.click_area)

        # Quick action buttons
        act_row = QHBoxLayout()
        act_row.setSpacing(7)

        self.btn_remote = QPushButton("远程协助")
        self.btn_remote.setObjectName("HandRemoteBtn")
        self.btn_remote.setCursor(Qt.PointingHandCursor)
        self.btn_remote.setFixedHeight(30)
        self.btn_remote.clicked.connect(self._on_remote)
        act_row.addWidget(self.btn_remote, 1)

        self.btn_chat = QPushButton("发消息")
        self.btn_chat.setObjectName("HandChatBtn")
        self.btn_chat.setCursor(Qt.PointingHandCursor)
        self.btn_chat.setFixedHeight(30)
        self.btn_chat.clicked.connect(self._on_chat)
        act_row.addWidget(self.btn_chat, 1)

        self.btn_clear = QPushButton("应答放下")
        self.btn_clear.setObjectName("HandClearBtn")
        self.btn_clear.setCursor(Qt.PointingHandCursor)
        self.btn_clear.setFixedHeight(30)
        self.btn_clear.clicked.connect(self._on_clear_hand)
        act_row.addWidget(self.btn_clear, 1)

        root.addLayout(act_row)

        self.click_area.mousePressEvent = self._on_area_clicked
        self.update_hand(ip, student_name, hand_msg, ts)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        pad = float(self.SHADOW_PAD)
        rect = QRectF(pad, pad, max(20.0, self.width() - pad * 2.0), max(20.0, self.height() - pad * 2.0))
        radius = 14.0
        # Soft translucent Apple ambient shadow (never clips to black corners)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(15, 23, 42, 10))
        p.drawRoundedRect(rect.adjusted(-3.0, 1.5, 3.0, 6.0), radius + 3.0, radius + 3.0)
        p.setBrush(QColor(15, 23, 42, 18))
        p.drawRoundedRect(rect.adjusted(-1.0, 0.5, 1.0, 3.0), radius + 1.0, radius + 1.0)
        # Crisp white rounded card with warm amber highlight border
        p.setBrush(QColor(255, 255, 255, 253))
        p.setPen(QPen(QColor(255, 149, 0, 170), 1.3))
        p.drawRoundedRect(rect, radius, radius)

    def update_hand(self, ip: str, student_name: str, hand_msg: str, ts: float):
        self.ip = ip
        self.student_name = student_name
        self.hand_msg = str(hand_msg or "").strip()
        self.lbl_sender.setText(student_name)
        self.lbl_time.setText(_fmt_chat_time(ts))
        if self.hand_msg:
            self.lbl_body.setText(f"留言：{self.hand_msg}")
        else:
            self.lbl_body.setText("该同学正在举手请求老师协助")
        self.lbl_sub.setText(f"{ip} · 单击定位机位，或点击下方快捷操作")
        self.adjustSize()

    def _on_area_clicked(self, event):
        if event.button() == Qt.LeftButton:
            self.focus_student_requested.emit(self.ip)

    def _on_remote(self):
        self.hide()
        self.dismissed.emit(self.ip)
        self.remote_control_requested.emit(self.ip)

    def _on_chat(self):
        self.hide()
        self.dismissed.emit(self.ip)
        self.open_chat_requested.emit(self.ip)

    def _on_clear_hand(self):
        self.hide()
        self.dismissed.emit(self.ip)
        self.clear_hand_requested.emit(self.ip)

    def _on_dismiss(self):
        self.hide()
        self.dismissed.emit(self.ip)


class TeacherChatDialog(QDialog):
    """Full 24-hour bidirectional chat dialog between Teacher and a specific Student."""

    reply_submitted = Signal(str, str, str)  # peer_key, ip, reply_text

    def __init__(self, peer_key: str, ip: str, student_name: str, messages: list[dict], parent=None):
        super().__init__(parent)
        self.peer_key = peer_key
        self.ip = ip
        self.student_name = student_name
        self.setWindowTitle(f"学生消息会话 - {student_name}（保留 24 小时）")
        self.resize(500, 560)
        self.setStyleSheet(DARK_DIALOG_STYLE)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        top = QHBoxLayout()
        self.lbl_header = QLabel(f"<b>{student_name}</b>  <span style='color:#86868B;'>({ip})</span>")
        self.lbl_header.setStyleSheet("font-size: 14px;")
        top.addWidget(self.lbl_header, 1)
        lbl_ttl = QLabel("会话记忆保留 24 小时")
        lbl_ttl.setStyleSheet(
            "background: #EAF3FF; color: #007AFF; border-radius: 9px; padding: 3px 9px; font-size: 11px; font-weight: 600;"
        )
        top.addWidget(lbl_ttl)
        root.addLayout(top)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setStyleSheet(
            "QScrollArea { background: #FBFBFD; border: 1px solid #E5E5EA; border-radius: 10px; }"
        )
        self.msg_host = QWidget()
        self.msg_host.setStyleSheet("background: #FBFBFD;")
        self.msg_lay = QVBoxLayout(self.msg_host)
        self.msg_lay.setContentsMargins(12, 12, 12, 12)
        self.msg_lay.setSpacing(10)
        self.msg_lay.addStretch()
        self.scroll.setWidget(self.msg_host)
        root.addWidget(self.scroll, 1)

        self._empty_lbl = QLabel("最近 24 小时暂无消息记录，可在下方直接向该学生发送消息。")
        self._empty_lbl.setAlignment(Qt.AlignCenter)
        self._empty_lbl.setStyleSheet("color: #86868B; font-size: 12px; padding: 20px;")
        self.msg_lay.insertWidget(0, self._empty_lbl)

        input_row = QHBoxLayout()
        input_row.setSpacing(8)
        self.ed_input = QLineEdit()
        self.ed_input.setPlaceholderText(f"回复 {student_name}（按 Enter 发送）...")
        self.ed_input.returnPressed.connect(self._on_send)
        input_row.addWidget(self.ed_input, 1)

        self.btn_send = QPushButton("发送回复")
        self.btn_send.setObjectName("PrimaryBtn")
        self.btn_send.clicked.connect(self._on_send)
        input_row.addWidget(self.btn_send)
        root.addLayout(input_row)

        self.set_messages(messages)

    def set_messages(self, messages: list[dict]):
        # Clear existing bubble widgets (keep trailing stretch)
        while self.msg_lay.count() > 1:
            item = self.msg_lay.takeAt(0)
            w = item.widget()
            if w is not None and w is not self._empty_lbl:
                w.deleteLater()
        if not messages:
            self._empty_lbl.setVisible(True)
            if self.msg_lay.indexOf(self._empty_lbl) < 0:
                self.msg_lay.insertWidget(0, self._empty_lbl)
            return
        self._empty_lbl.setVisible(False)
        for m in messages:
            self._insert_bubble(m)
        QTimer.singleShot(20, self._scroll_bottom)

    def append_message(self, entry: dict):
        self._empty_lbl.setVisible(False)
        self._insert_bubble(entry)
        QTimer.singleShot(20, self._scroll_bottom)

    def _insert_bubble(self, entry: dict):
        is_teacher = str(entry.get("sender")) == "teacher"
        txt = str(entry.get("text") or "")
        t_str = _fmt_chat_time(float(entry.get("ts") or time.time()))
        who = "我 (老师)" if is_teacher else (str(entry.get("sender_name") or "") or self.student_name)

        row_w = QWidget()
        row_w.setStyleSheet("background: transparent;")
        rl = QHBoxLayout(row_w)
        rl.setContentsMargins(0, 0, 0, 0)

        bubble = QFrame()
        bubble.setMaximumWidth(340)
        bl = QVBoxLayout(bubble)
        bl.setContentsMargins(11, 8, 11, 8)
        bl.setSpacing(3)

        meta = QLabel(f"{who} · {t_str}")
        body = QLabel(txt)
        body.setWordWrap(True)
        body.setTextInteractionFlags(Qt.TextSelectableByMouse)

        if is_teacher:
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
        self.reply_submitted.emit(self.peer_key, self.ip, txt)


class ShuffleStageWidget(QFrame):
    """Smooth custom-painted animation stage for Teacher auto-shuffle and live student-draw announcements."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(88)
        self.setStyleSheet("ShuffleStageWidget { background: #1C1C1E; border-radius: 12px; border: 1px solid #2C2C2E; }")
        self._mode = "idle"  # idle | shuffling | flash | done
        self._headline = "准备就绪：请选择「一键自动分组」或「学生自抽分组」"
        self._subline = "临时作业分组支持重启后保持状态，老师随时可一键解除"
        self._accent = QColor("#007AFF")
        self._chips: list[tuple[str, str, str]] = []  # [(name, group_name, color_hex)]
        self._tick_idx = 0
        self._total_ticks = 22
        self._flash_frame = 0
        self._flash_name = ""
        self._flash_group = ""
        self._anim_timer = QTimer(self)
        self._anim_timer.timeout.connect(self._on_anim_tick)
        self._on_shuffle_done = None
        self._shuffle_roster: list[str] = []
        self._shuffle_group_names: list[str] = []

    def set_status(self, headline: str, subline: str = "", accent_hex: str = "#007AFF"):
        self._anim_timer.stop()
        self._mode = "idle"
        self._headline = headline
        self._subline = subline
        self._accent = QColor(accent_hex)
        self._chips = []
        self.update()

    def start_auto_shuffle(self, roster_names: list[str], group_names: list[str], on_done=None):
        self._anim_timer.stop()
        self._mode = "shuffling"
        self._shuffle_roster = list(roster_names) or ["学生"]
        self._shuffle_group_names = list(group_names) or ["第 1 组", "第 2 组"]
        self._on_shuffle_done = on_done
        self._tick_idx = 0
        self._total_ticks = 20
        self._headline = "正在高速随机打乱并均衡分配小组..."
        self._step_shuffle_chips()
        self._anim_timer.start(48)

    def flash_student_draw(self, student_name: str, group_name: str, color_hex: str):
        self._anim_timer.stop()
        self._mode = "flash"
        self._flash_frame = 0
        self._flash_name = student_name
        self._flash_group = group_name
        self._accent = QColor(color_hex)
        self._anim_timer.start(28)

    def _step_shuffle_chips(self):
        rng = random.SystemRandom()
        sample = list(self._shuffle_roster)
        rng.shuffle(sample)
        chips = []
        gn = self._shuffle_group_names
        for i, nm in enumerate(sample[:4]):
            gi = rng.randrange(len(gn))
            col = GROUP_PALETTE[gi % len(GROUP_PALETTE)]
            chips.append((nm, gn[gi], col))
        self._chips = chips
        self._accent = QColor(GROUP_PALETTE[self._tick_idx % len(GROUP_PALETTE)])
        self.update()

    def _on_anim_tick(self):
        if self._mode == "shuffling":
            self._tick_idx += 1
            if self._tick_idx >= self._total_ticks:
                self._anim_timer.stop()
                self._mode = "done"
                self._accent = QColor("#34C759")
                self._headline = "随机分组已完成并同步全班"
                self._subline = "所有同学已分配到位，状态已自动保存（重启不丢失）"
                self._chips = []
                self.update()
                cb = self._on_shuffle_done
                self._on_shuffle_done = None
                if callable(cb):
                    cb()
                return
            self._step_shuffle_chips()
            # Ease-out deceleration curve (48ms -> 155ms)
            prog = self._tick_idx / float(self._total_ticks)
            interval = int(48 + (prog * prog) * 110)
            self._anim_timer.setInterval(interval)
        elif self._mode == "flash":
            self._flash_frame += 1
            if self._flash_frame >= 26:
                self._anim_timer.stop()
                self._mode = "idle"
                self._headline = f"最新抽签结果：{self._flash_name} 已加入【{self._flash_group}】"
                self._subline = "学生自抽分组进行中 · 其余同学点击屏幕转盘即可自动进组"
                self.update()
                return
            self.update()

    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        w, h = self.width(), self.height()

        # Subtle colored accent bar on left edge
        p.setPen(Qt.NoPen)
        p.setBrush(self._accent)
        p.drawRoundedRect(QRectF(0, 0, 6, h), 3, 3)

        if self._mode == "shuffling":
            f_hdr = QFont("Microsoft YaHei UI", 10, QFont.Bold)
            p.setFont(f_hdr)
            p.setPen(QColor("#E5E5EA"))
            pct = min(99, int(self._tick_idx * 100 / max(1, self._total_ticks)))
            p.drawText(QRectF(20, 10, w - 40, 22), Qt.AlignLeft | Qt.AlignVCenter, f"{self._headline} ({pct}%)")

            # Draw rolling animated student -> group pills
            x = 20.0
            y = 40.0
            f_chip = QFont("Microsoft YaHei UI", 9, QFont.Bold)
            p.setFont(f_chip)
            for nm, gname, col_hex in self._chips:
                short = (nm[:8] + "…") if len(nm) > 9 else nm
                label = f"{short}  ->  {gname}"
                cw = min(210.0, max(125.0, len(label) * 9.5 + 24.0))
                if x + cw > w - 16:
                    break
                c = QColor(col_hex)
                c.setAlpha(225)
                p.setBrush(c)
                p.setPen(Qt.NoPen)
                p.drawRoundedRect(QRectF(x, y, cw, 32), 16, 16)
                p.setPen(QColor("#FFFFFF"))
                p.drawText(QRectF(x, y, cw, 32), Qt.AlignCenter, label)
                x += cw + 10.0
            return

        if self._mode == "flash":
            t = self._flash_frame / 26.0
            pulse = math.sin(min(1.0, t * 2.0) * math.pi)
            glow = QColor(self._accent)
            glow.setAlpha(int(45 + pulse * 70))
            p.setBrush(glow)
            p.setPen(Qt.NoPen)
            p.drawRoundedRect(QRectF(14, 12, w - 28, h - 24), 10, 10)

            scale_pad = max(0.0, (1.0 - min(1.0, t * 3.0)) * 14.0)
            pill_rect = QRectF(28 + scale_pad, 20, w - 56 - scale_pad * 2, h - 40)
            p.setBrush(self._accent)
            p.drawRoundedRect(pill_rect, 14, 14)

            p.setFont(QFont("Microsoft YaHei UI", 13, QFont.Bold))
            p.setPen(QColor("#FFFFFF"))
            p.drawText(pill_rect, Qt.AlignCenter, f"抽签落位：{self._flash_name}   >>>   {self._flash_group}")
            return

        # Idle / Done banner
        p.setFont(QFont("Microsoft YaHei UI", 12, QFont.Bold))
        p.setPen(QColor("#FFFFFF"))
        p.drawText(QRectF(20, 14, w - 40, 28), Qt.AlignLeft | Qt.AlignVCenter, self._headline)

        p.setFont(QFont("Microsoft YaHei UI", 10))
        p.setPen(QColor("#AEAEB2"))
        p.drawText(QRectF(20, 46, w - 40, 24), Qt.AlignLeft | Qt.AlignVCenter, self._subline)


class GroupingDialog(QDialog):
    """Minimalist 21st.dev 3D FlipCard temporary grouping console for Teacher PC:
    - Uses the exact same FlipCardWidget component as Student PC
    - Every group card supports 3D mouse hover tilt (±15 deg) and click-to-flip (0 <-> 180 deg)
    - Supports 3 modes: Teacher Auto-Grouping, Student FlipCard Draw, and Student Free Teaming (fixed or custom size).
    """

    def __init__(
        self,
        get_state,
        get_participants,
        on_auto_group,
        on_start_student_draw,
        on_fill_remaining,
        on_disband,
        on_start_free_team=None,
        parent=None,
    ):
        super().__init__(parent)
        self.get_state = get_state
        self.get_participants = get_participants
        self.on_auto_group = on_auto_group
        self.on_start_student_draw = on_start_student_draw
        self.on_start_free_team = on_start_free_team
        self.on_fill_remaining = on_fill_remaining
        self.on_disband = on_disband
        self._custom_names_touched = False
        self.flip_cards: list[FlipCardWidget] = []

        self.setWindowTitle("课堂临时分组与自由组队")
        self.resize(960, 700)
        self.setStyleSheet(
            "QDialog { background: #FAFAFA; color: #18181B; font-family: 'Microsoft YaHei UI'; }"
            "QFrame#CtrlBar { background: #FFFFFF; border: 1px solid #E4E4E7; border-radius: 14px; }"
            "QLabel { color: #18181B; background: transparent; }"
            "QSpinBox, QLineEdit, QComboBox { background: #F4F4F5; color: #18181B; border: 1px solid #E4E4E7; border-radius: 8px; padding: 5px 10px; font-size: 12px; }"
            "QSpinBox:focus, QLineEdit:focus, QComboBox:focus { border: 1px solid #18181B; background: #FFFFFF; }"
            "QPushButton { background: #F4F4F5; color: #18181B; border: 1px solid #E4E4E7; border-radius: 9px; padding: 7px 14px; font-size: 12px; font-weight: 600; }"
            "QPushButton:hover { background: #E4E4E7; }"
            "QPushButton:disabled { color: #A1A1AA; background: #F4F4F5; }"
            "QPushButton#PrimaryBtn { background: #18181B; color: #FAFAFA; border: none; }"
            "QPushButton#PrimaryBtn:hover { background: #27272A; }"
            "QPushButton#DangerBtn { background: #FFFFFF; color: #DC2626; border: 1px solid #FECACA; }"
            "QPushButton#DangerBtn:hover { background: #FEF2F2; }"
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(12)

        # Clean minimalist control bar (no noisy banner, no blue progress bar)
        ctrl = QFrame()
        ctrl.setObjectName("CtrlBar")
        clay = QVBoxLayout(ctrl)
        clay.setContentsMargins(14, 12, 14, 12)
        clay.setSpacing(10)

        row1 = QHBoxLayout()
        row1.setSpacing(8)
        row1.addWidget(QLabel("随机组数"))
        self.spn_groups = QSpinBox()
        self.spn_groups.setRange(2, 12)
        self.spn_groups.setValue(4)
        self.spn_groups.setSuffix(" 组")
        self.spn_groups.valueChanged.connect(self._on_group_count_changed)
        row1.addWidget(self.spn_groups)

        row1.addWidget(QLabel("组名"))
        self.ed_names = QLineEdit("第 1 组, 第 2 组, 第 3 组, 第 4 组")
        self.ed_names.textEdited.connect(lambda _: setattr(self, "_custom_names_touched", True))
        row1.addWidget(self.ed_names, 1)

        self.lbl_scope = QLabel("")
        self.lbl_scope.setStyleSheet("color: #71717A; font-size: 12px; font-weight: 500;")
        row1.addWidget(self.lbl_scope)
        clay.addLayout(row1)

        # Free Teaming size rule row (fixed exact size OR custom range OR unlimited)
        row_ft = QHBoxLayout()
        row_ft.setSpacing(8)
        row_ft.addWidget(QLabel("自由组队人数"))
        self.cmb_team_rule = QComboBox()
        self.cmb_team_rule.addItem("限制固定人数", "fixed")
        self.cmb_team_rule.addItem("自定义人数范围", "custom_range")
        self.cmb_team_rule.addItem("自由人数（不限上限）", "unlimited")
        self.cmb_team_rule.currentIndexChanged.connect(self._on_team_rule_changed)
        row_ft.addWidget(self.cmb_team_rule)

        self.spn_team_min = QSpinBox()
        self.spn_team_min.setRange(1, 12)
        self.spn_team_min.setValue(2)
        self.spn_team_min.setPrefix("最少 ")
        self.spn_team_min.setSuffix(" 人")
        row_ft.addWidget(self.spn_team_min)

        self.lbl_team_sep = QLabel("~")
        self.lbl_team_sep.setStyleSheet("color: #71717A; font-weight: 600;")
        row_ft.addWidget(self.lbl_team_sep)

        self.spn_team_max = QSpinBox()
        self.spn_team_max.setRange(2, 12)
        self.spn_team_max.setValue(3)
        self.spn_team_max.setPrefix("每组 ")
        self.spn_team_max.setSuffix(" 人")
        row_ft.addWidget(self.spn_team_max)

        self.lbl_team_unlim = QLabel("（不限制上限，学生可自由互邀组队）")
        self.lbl_team_unlim.setStyleSheet("color: #71717A; font-size: 12px;")
        row_ft.addWidget(self.lbl_team_unlim)

        row_ft.addStretch()
        clay.addLayout(row_ft)
        self._on_team_rule_changed()

        row2 = QHBoxLayout()
        row2.setSpacing(8)
        self.btn_auto = QPushButton("一键自动分组")
        self.btn_auto.setObjectName("PrimaryBtn")
        self.btn_auto.clicked.connect(self._on_auto_clicked)
        row2.addWidget(self.btn_auto)

        self.btn_stu_draw = QPushButton("学生翻牌抽组")
        self.btn_stu_draw.clicked.connect(self._on_student_draw_clicked)
        row2.addWidget(self.btn_stu_draw)

        self.btn_free_team = QPushButton("发起学生自由组队")
        self.btn_free_team.clicked.connect(self._on_free_team_clicked)
        row2.addWidget(self.btn_free_team)

        self.btn_flip_open = QPushButton("全部翻开")
        self.btn_flip_open.clicked.connect(lambda: self.flip_all(True))
        row2.addWidget(self.btn_flip_open)

        self.btn_flip_close = QPushButton("全部盖回")
        self.btn_flip_close.clicked.connect(lambda: self.flip_all(False))
        row2.addWidget(self.btn_flip_close)

        self.btn_fill = QPushButton("补分未抽同学")
        self.btn_fill.setVisible(False)
        self.btn_fill.clicked.connect(self._on_fill_clicked)
        row2.addWidget(self.btn_fill)

        self.btn_copy = QPushButton("复制名单")
        self.btn_copy.clicked.connect(self._copy_groups)
        row2.addWidget(self.btn_copy)

        row2.addStretch()

        self.btn_disband = QPushButton("解除分组")
        self.btn_disband.setObjectName("DangerBtn")
        self.btn_disband.clicked.connect(self._on_disband_clicked)
        row2.addWidget(self.btn_disband)
        clay.addLayout(row2)
        root.addWidget(ctrl)

        self.lbl_progress = QLabel("")
        self.lbl_progress.setStyleSheet("color: #71717A; font-size: 12px; padding-left: 4px;")
        self.lbl_progress.setWordWrap(True)
        root.addWidget(self.lbl_progress)

        # Clean #FAFAFA 3D FlipCard gallery canvas
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setStyleSheet("QScrollArea { background: #FAFAFA; border: none; }")
        self.grid_host = QWidget()
        self.grid_host.setStyleSheet("background: #FAFAFA;")
        self.grid_lay = QGridLayout(self.grid_host)
        self.grid_lay.setAlignment(Qt.AlignCenter)
        self.grid_lay.setContentsMargins(6, 6, 6, 6)
        self.grid_lay.setSpacing(2)
        self.scroll.setWidget(self.grid_host)
        root.addWidget(self.scroll, 1)

        self.refresh_from_state(initial_reveal=True)

    def _on_team_rule_changed(self):
        rule = str(self.cmb_team_rule.currentData() or "fixed")
        if rule == "fixed":
            self.spn_team_min.setVisible(False)
            self.lbl_team_sep.setVisible(False)
            self.spn_team_max.setVisible(True)
            self.spn_team_max.setPrefix("每组 ")
            self.lbl_team_unlim.setVisible(False)
        elif rule == "custom_range":
            self.spn_team_min.setVisible(True)
            self.spn_team_min.setPrefix("最少 ")
            self.lbl_team_sep.setVisible(True)
            self.spn_team_max.setVisible(True)
            self.spn_team_max.setPrefix("最多 ")
            self.lbl_team_unlim.setVisible(False)
        else:  # unlimited
            self.spn_team_min.setVisible(True)
            self.spn_team_min.setPrefix("至少 ")
            self.lbl_team_sep.setVisible(False)
            self.spn_team_max.setVisible(False)
            self.lbl_team_unlim.setVisible(True)

    def _on_group_count_changed(self, n: int):
        if not self._custom_names_touched:
            self.ed_names.setText(", ".join(f"第 {i + 1} 组" for i in range(n)))
        st = self.get_state() or {}
        if not st.get("active"):
            self.refresh_from_state()

    def _parse_group_names(self) -> list[str]:
        n = int(self.spn_groups.value())
        raw = [s.strip() for s in self.ed_names.text().replace("，", ",").split(",") if s.strip()]
        return [raw[i] if i < len(raw) else f"第 {i + 1} 组" for i in range(n)]

    def flip_all(self, flipped: bool, stagger_ms: int = 120):
        for i, card in enumerate(self.flip_cards):
            if stagger_ms > 0:
                QTimer.singleShot(i * stagger_ms, lambda c=card, fl=flipped: c.flip_to(fl, duration_sec=0.62))
            else:
                card.flip_to(flipped, duration_sec=0.62)

    def _on_auto_clicked(self):
        parts = self.get_participants()
        if not parts:
            QMessageBox.information(self, "暂无在线学生", "当前没有在线学生机可以参与分组。")
            return
        n = int(self.spn_groups.value())
        gnames = self._parse_group_names()
        self.on_auto_group(n, gnames)
        self.refresh_from_state(initial_reveal=False)
        for c in self.flip_cards:
            c.set_flipped_instant(False)
        # Staggered 3D cascade flip revealing every group card one by one!
        self.flip_all(True, stagger_ms=190)

    def _on_student_draw_clicked(self):
        parts = self.get_participants()
        if not parts:
            QMessageBox.information(self, "暂无在线学生", "当前没有在线学生机可以发起抽组。")
            return
        n = int(self.spn_groups.value())
        gnames = self._parse_group_names()
        self.on_start_student_draw(n, gnames)
        self.refresh_from_state(initial_reveal=False)
        for c in self.flip_cards:
            c.set_flipped_instant(False)

    def _on_free_team_clicked(self):
        parts = self.get_participants()
        if not parts:
            QMessageBox.information(self, "暂无在线学生", "当前没有在线学生机可以发起自由组队。")
            return
        if self.on_start_free_team is None:
            return
        rule = str(self.cmb_team_rule.currentData() or "fixed")
        if rule == "fixed":
            sz = int(self.spn_team_max.value())
            self.on_start_free_team("fixed", sz, sz)
        elif rule == "custom_range":
            mn = int(self.spn_team_min.value())
            mx = max(mn, int(self.spn_team_max.value()))
            self.spn_team_max.setValue(mx)
            self.on_start_free_team("custom", mn, mx)
        else:
            mn = int(self.spn_team_min.value())
            self.on_start_free_team("custom", mn, 0)
        self.refresh_from_state(initial_reveal=True)

    def _on_fill_clicked(self):
        self.on_fill_remaining()
        self.refresh_from_state(initial_reveal=False)
        self.flip_all(True, stagger_ms=140)

    def _on_disband_clicked(self):
        st = self.get_state() or {}
        if not st.get("active"):
            return
        ans = QMessageBox.question(
            self,
            "解除临时分组",
            "确定要解除当前的临时分组吗？\n解除后教师端和所有学生端的分组显示都会同步清除。",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.Yes,
        )
        if ans != QMessageBox.Yes:
            return
        self.on_disband()
        self.refresh_from_state(initial_reveal=False)
        self.flip_all(False, stagger_ms=90)

    def on_live_student_drawn(self, student_name: str, group_idx: int, group_name: str, color_hex: str):
        self.refresh_from_state(initial_reveal=False)
        if 0 <= group_idx < len(self.flip_cards):
            card = self.flip_cards[group_idx]
            if not card.is_flipped:
                card.flip_to(True, duration_sec=0.62)
        self.lbl_progress.setText(f"{student_name} 已翻牌进入 {group_name}（点击任意卡片可正反翻转）")

    def _ensure_card_count(self, gcount: int, preserve_flipped: bool = True):
        if len(self.flip_cards) == gcount:
            return
        prev_states = [c.is_flipped for c in self.flip_cards] if preserve_flipped else []
        while self.grid_lay.count():
            item = self.grid_lay.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self.flip_cards.clear()

        compact = gcount > 4
        cw, ch = (176, 242) if compact else (196, 272)
        cols = min(4, max(1, gcount)) if gcount <= 4 else (3 if gcount <= 6 else 4)
        for gi in range(gcount):
            c = FlipCardWidget(
                card_index=gi,
                card_number=gi + 1,
                card_w=cw,
                card_h=ch,
                can_flip=True,
                auto_toggle_on_click=True,
                parent=self.grid_host,
            )
            if gi < len(prev_states) and prev_states[gi]:
                c.set_flipped_instant(True)
            self.flip_cards.append(c)
            self.grid_lay.addWidget(c, gi // cols, gi % cols)

    def refresh_from_state(self, initial_reveal: bool = False):
        st = self.get_state() or {}
        parts = self.get_participants()
        self.lbl_scope.setText(f"在线 {len(parts)} 人")
        active = bool(st.get("active"))
        self.btn_disband.setEnabled(active)
        self.btn_copy.setEnabled(active)

        if not active:
            gcount = int(self.spn_groups.value())
            gnames = self._parse_group_names()
            self.btn_fill.setVisible(False)
            self.lbl_progress.setText("未分组 · 可发起随机分组、翻牌抽组或学生自由组队（点击任意卡片可翻牌预览）")
            self._ensure_card_count(gcount, preserve_flipped=True)
            for gi, card in enumerate(self.flip_cards):
                card.set_back_data(title=gnames[gi], content="待分配", badge_num=f"{gi + 1:02d}")
            return

        gnames = list(st.get("group_names") or [])
        assignments: dict[str, int] = dict(st.get("assignments") or {})
        meta: dict[str, dict] = dict(st.get("student_meta") or {})
        mode = str(st.get("mode") or "teacher_auto")
        online_by_oid = {oid: disp for oid, _ip, disp in parts}

        if mode == "free_team":
            self.btn_fill.setVisible(False)
            t_mode = str(st.get("team_size_mode") or "fixed")
            t_min = int(st.get("team_min_size", 2))
            t_max = int(st.get("team_max_size", 0))
            rule_txt = (
                f"固定每组 {t_max} 人"
                if t_mode == "fixed"
                else (f"每组 {t_min}~{t_max} 人" if t_max > 0 else f"每组至少 {t_min} 人 · 不限上限")
            )
            max_idx = max([int(g) for g in assignments.values()], default=-1)
            raw_count = max(len(gnames), max_idx + 1)
            while len(gnames) < raw_count:
                gnames.append(f"第 {len(gnames) + 1} 组")
            buckets_map: dict[int, list[str]] = {}
            for oid, gi_raw in assignments.items():
                gi = int(gi_raw)
                nm = online_by_oid.get(oid) or f"{str((meta.get(oid) or {}).get('name') or oid)}(离线)"
                buckets_map.setdefault(gi, []).append(nm)
            formed_gis = sorted(buckets_map.keys())
            ungrouped = [disp for oid, _ip, disp in parts if oid not in assignments]
            ung_preview = "、".join(ungrouped[:8]) + (" 等" if len(ungrouped) > 8 else "")
            ung_txt = f" · 未组队 {len(ungrouped)} 人（{ung_preview}）" if ungrouped else " · 全员已组队"
            self.lbl_progress.setText(
                f"自由组队中（{rule_txt}）· 已成 {len(formed_gis)} 组（{len(assignments)} 人）{ung_txt}"
            )
            if not formed_gis:
                self._ensure_card_count(1, preserve_flipped=False)
                self.flip_cards[0].set_back_data(
                    title="等待学生自由组队",
                    content=f"规则：{rule_txt}\n学生可在顶部快捷栏「去组队」互相申请",
                    badge_num="00",
                )
                self.flip_cards[0].set_flipped_instant(True)
                return

            prev_count = len(self.flip_cards)
            self._ensure_card_count(len(formed_gis), preserve_flipped=not initial_reveal)
            for idx, gi in enumerate(formed_gis):
                mems = buckets_map[gi]
                cap_suffix = f"/{t_max}人" if t_max > 0 else "人"
                title = f"{gnames[gi]} · {len(mems)}{cap_suffix}"
                content = " · ".join(mems)
                card = self.flip_cards[idx]
                card.card_number = gi + 1
                card.set_back_data(title=title, content=content, badge_num=f"{gi + 1:02d}")
                if initial_reveal or idx >= prev_count:
                    card.set_flipped_instant(True)
            return

        gcount = max(2, int(st.get("group_count", len(gnames) or 4)))
        while len(gnames) < gcount:
            gnames.append(f"第 {len(gnames) + 1} 组")

        self.spn_groups.blockSignals(True)
        self.spn_groups.setValue(gcount)
        self.spn_groups.blockSignals(False)
        self.ed_names.setText(", ".join(gnames[:gcount]))

        buckets: list[list[str]] = [[] for _ in range(gcount)]
        for oid, gi in assignments.items():
            if 0 <= int(gi) < gcount:
                if oid in online_by_oid:
                    buckets[int(gi)].append(online_by_oid[oid])
                else:
                    saved_nm = str((meta.get(oid) or {}).get("name") or oid)
                    buckets[int(gi)].append(f"{saved_nm}(离线)")

        undrawn = [disp for oid, _ip, disp in parts if oid not in assignments]
        self.btn_fill.setVisible(mode == "student_draw" and len(undrawn) > 0)
        rem_txt = f" · 待抽 {len(undrawn)} 人" if undrawn else ""
        self.lbl_progress.setText(f"{gcount} 组 · 已分配 {len(assignments)} 人{rem_txt} · 点击任意卡片均可正反翻牌")

        self._ensure_card_count(gcount, preserve_flipped=not initial_reveal)
        for gi, card in enumerate(self.flip_cards):
            mems = buckets[gi]
            title = f"{gnames[gi]} · {len(mems)}人"
            content = " · ".join(mems) if mems else "等待学生翻牌加入"
            card.set_back_data(title=title, content=content, badge_num=f"{gi + 1:02d}")
            if initial_reveal and mems:
                card.set_flipped_instant(True)

    def _copy_groups(self):
        st = self.get_state() or {}
        if not st.get("active"):
            return
        gnames = list(st.get("group_names") or [])
        assignments = dict(st.get("assignments") or {})
        meta = dict(st.get("student_meta") or {})
        mode = str(st.get("mode") or "teacher_auto")
        parts = {oid: disp for oid, _ip, disp in self.get_participants()}
        if mode == "free_team":
            used_gis = sorted({int(v) for v in assignments.values()})
            lines = [f"【课堂自由组队名单（已成 {len(used_gis)} 组）】"]
            for gi in used_gis:
                gn = gnames[gi] if gi < len(gnames) else f"第 {gi + 1} 组"
                mems = [parts.get(oid) or str((meta.get(oid) or {}).get("name") or oid) for oid, idx in assignments.items() if int(idx) == gi]
                lines.append(f"{gn} ({len(mems)}人)：" + ("、".join(mems) if mems else "无"))
            ung = [disp for oid, disp in parts.items() if oid not in assignments]
            if ung:
                lines.append(f"未组队 ({len(ung)}人)：" + "、".join(ung))
        else:
            gcount = max(2, int(st.get("group_count", len(gnames) or 4)))
            lines = [f"【课堂临时分组名单（共 {gcount} 组）】"]
            for gi in range(gcount):
                gn = gnames[gi] if gi < len(gnames) else f"第 {gi + 1} 组"
                mems = [parts.get(oid) or str((meta.get(oid) or {}).get("name") or oid) for oid, idx in assignments.items() if int(idx) == gi]
                lines.append(f"{gn} ({len(mems)}人)：" + ("、".join(mems) if mems else "无"))
        QGuiApplication.clipboard().setText("\n".join(lines))
        QMessageBox.information(self, "已复制", "分组名单已复制到剪贴板。")


def logical_rect_to_physical(rect: QRect) -> list[int]:
    """Convert a global Qt logical QRect into even physical pixel coordinates [x, y, w, h] for FFmpeg."""
    r = rect.normalized()
    sc = QGuiApplication.screenAt(r.center()) or QGuiApplication.primaryScreen()
    if sc is None:
        w = max(160, r.width() - (r.width() % 2))
        h = max(120, r.height() - (r.height() % 2))
        return [r.x(), r.y(), w, h]
    g = sc.geometry()
    dpr = float(sc.devicePixelRatio() or 1.0)
    px = int(g.x() + round((r.x() - g.x()) * dpr))
    py = int(g.y() + round((r.y() - g.y()) * dpr))
    pw = int(round(r.width() * dpr))
    ph = int(round(r.height() * dpr))
    pw = max(160, pw - (pw % 2))
    ph = max(120, ph - (ph % 2))
    return [px, py, pw, ph]


def physical_rect_to_logical(region: list[int]) -> QRect:
    """Convert physical [x, y, w, h] capture region back into a global Qt logical QRect for overlay display."""
    rx, ry, rw, rh = [int(v) for v in region]
    screens = QGuiApplication.screens()
    target_sc = None
    for sc in screens:
        g = sc.geometry()
        dpr = float(sc.devicePixelRatio() or 1.0)
        pw = int(round(g.width() * dpr))
        ph = int(round(g.height() * dpr))
        if g.x() - 4 <= rx <= g.x() + pw + 4 and g.y() - 4 <= ry <= g.y() + ph + 4:
            target_sc = sc
            break
    sc = target_sc or QGuiApplication.primaryScreen()
    if sc is None:
        return QRect(rx, ry, rw, rh)
    g = sc.geometry()
    dpr = float(sc.devicePixelRatio() or 1.0)
    lx = int(g.x() + round((rx - g.x()) / dpr))
    ly = int(g.y() + round((ry - g.y()) / dpr))
    lw = max(20, int(round(rw / dpr)))
    lh = max(20, int(round(rh / dpr)))
    return QRect(lx, ly, lw, lh)


class RegionSelectorOverlay(QDialog):
    """Apple-style live full-desktop interactive region selector spanning all monitors.
    Supports drag-to-select, move box, 8-handle fine resize, Enter confirm, Esc/right-click cancel.
    """

    HANDLE_R = 6

    def __init__(self, title_hint: str = "拖动框选投屏/录屏区域", initial_region: list[int] | None = None, parent=None):
        super().__init__(parent)
        self.title_hint = title_hint
        self.selected_region: list[int] | None = None
        self._sel_rect: QRect = QRect()
        self._drag_mode: str = ""  # "", "new", "move", "tl","t","tr","r","br","b","bl","l"
        self._drag_origin: QPoint = QPoint()
        self._drag_start_rect: QRect = QRect()

        self.setWindowFlags(Qt.WindowStaysOnTopHint | Qt.FramelessWindowHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self.setMouseTracking(True)
        self.setCursor(Qt.CrossCursor)

        screens = QGuiApplication.screens()
        if screens:
            virt = QRect(screens[0].geometry())
            for sc in screens[1:]:
                virt = virt.united(sc.geometry())
        else:
            virt = QRect(0, 0, 1920, 1080)
        self._virt = virt
        self.setGeometry(virt)

        # Floating action bar shown directly beneath the drawn region
        self._bar = QFrame(self)
        self._bar.setObjectName("RegActionBar")
        self._bar.setStyleSheet(
            "QFrame#RegActionBar { background: rgba(28, 28, 30, 236); border: 1px solid rgba(255,255,255,48); "
            "border-radius: 10px; font-family: 'Microsoft YaHei UI'; }"
            "QPushButton { background: rgba(255,255,255,22); color: #F5F5F7; border: none; border-radius: 7px; "
            "padding: 5px 12px; font-size: 12px; font-weight: 600; }"
            "QPushButton:hover { background: rgba(255,255,255,40); }"
            "QPushButton#ConfirmBtn { background: #007AFF; color: #FFFFFF; }"
            "QPushButton#ConfirmBtn:hover { background: #0066D6; }"
        )
        bl = QHBoxLayout(self._bar)
        bl.setContentsMargins(8, 6, 8, 6)
        bl.setSpacing(6)

        self._lbl_size = QLabel("0 x 0", self._bar)
        self._lbl_size.setStyleSheet("background: transparent; color: #AEAEB2; font-size: 12px; padding: 0px 4px;")
        bl.addWidget(self._lbl_size)

        self.btn_confirm = QPushButton("确认区域", self._bar)
        self.btn_confirm.setObjectName("ConfirmBtn")
        self.btn_confirm.setCursor(Qt.PointingHandCursor)
        self.btn_confirm.clicked.connect(self._confirm)
        bl.addWidget(self.btn_confirm)

        self.btn_reset = QPushButton("重选", self._bar)
        self.btn_reset.setCursor(Qt.PointingHandCursor)
        self.btn_reset.clicked.connect(self._reset_selection)
        bl.addWidget(self.btn_reset)

        self.btn_cancel = QPushButton("取消", self._bar)
        self.btn_cancel.setCursor(Qt.PointingHandCursor)
        self.btn_cancel.clicked.connect(self.reject)
        bl.addWidget(self.btn_cancel)

        self._bar.adjustSize()
        self._bar.hide()

        if initial_region and len(initial_region) == 4:
            lr = physical_rect_to_logical(initial_region)
            local_r = QRect(lr.x() - virt.x(), lr.y() - virt.y(), lr.width(), lr.height())
            if local_r.width() >= 40 and local_r.height() >= 40:
                self._sel_rect = local_r.intersected(self.rect())
                self._position_bar()

    def _to_global_rect(self, local_r: QRect) -> QRect:
        r = local_r.normalized()
        return QRect(r.x() + self._virt.x(), r.y() + self._virt.y(), r.width(), r.height())

    def _handle_rects(self, r: QRect) -> dict[str, QRect]:
        cx, cy = r.center().x(), r.center().y()
        hr = self.HANDLE_R
        pts = {
            "tl": QPoint(r.left(), r.top()),
            "t": QPoint(cx, r.top()),
            "tr": QPoint(r.right(), r.top()),
            "r": QPoint(r.right(), cy),
            "br": QPoint(r.right(), r.bottom()),
            "b": QPoint(cx, r.bottom()),
            "bl": QPoint(r.left(), r.bottom()),
            "l": QPoint(r.left(), cy),
        }
        return {k: QRect(p.x() - hr, p.y() - hr, hr * 2, hr * 2) for k, p in pts.items()}

    def _hit_test(self, pos: QPoint) -> str:
        r = self._sel_rect.normalized()
        if r.width() < 8 or r.height() < 8:
            return ""
        for k, hr in self._handle_rects(r).items():
            if hr.adjusted(-3, -3, 3, 3).contains(pos):
                return k
        if r.contains(pos):
            return "move"
        return ""

    def _position_bar(self):
        r = self._sel_rect.normalized()
        if r.width() < 20 or r.height() < 20:
            self._bar.hide()
            return
        phys = logical_rect_to_physical(self._to_global_rect(r))
        self._lbl_size.setText(f"{phys[2]} x {phys[3]}")
        self._bar.adjustSize()
        bx = max(12, min(self.width() - self._bar.width() - 12, r.right() - self._bar.width() + 1))
        by = r.bottom() + 10
        if by + self._bar.height() > self.height() - 12:
            by = max(12, r.top() - self._bar.height() - 10)
        self._bar.move(bx, by)
        self._bar.show()
        self._bar.raise_()

    def _reset_selection(self):
        self._sel_rect = QRect()
        self._bar.hide()
        self.setCursor(Qt.CrossCursor)
        self.update()

    def _confirm(self):
        r = self._sel_rect.normalized()
        if r.width() < 30 or r.height() < 30:
            return
        self.selected_region = logical_rect_to_physical(self._to_global_rect(r))
        self.accept()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.reject()
            return
        if event.key() in (Qt.Key_Return, Qt.Key_Enter):
            self._confirm()
            return
        super().keyPressEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.RightButton:
            self.reject()
            return
        if event.button() != Qt.LeftButton:
            return
        pos = event.position().toPoint()
        hit = self._hit_test(pos)
        if hit:
            self._drag_mode = hit
            self._drag_origin = pos
            self._drag_start_rect = self._sel_rect.normalized()
        else:
            self._drag_mode = "new"
            self._drag_origin = pos
            self._sel_rect = QRect(pos, pos)
            self._bar.hide()
        self.update()

    def mouseMoveEvent(self, event):
        pos = event.position().toPoint()
        if not self._drag_mode:
            hit = self._hit_test(pos)
            cursor_map = {
                "tl": Qt.SizeFDiagCursor, "br": Qt.SizeFDiagCursor,
                "tr": Qt.SizeBDiagCursor, "bl": Qt.SizeBDiagCursor,
                "t": Qt.SizeVerCursor, "b": Qt.SizeVerCursor,
                "l": Qt.SizeHorCursor, "r": Qt.SizeHorCursor,
                "move": Qt.SizeAllCursor,
            }
            self.setCursor(cursor_map.get(hit, Qt.CrossCursor))
            return

        if self._drag_mode == "new":
            self._sel_rect = QRect(self._drag_origin, pos).normalized().intersected(self.rect())
        elif self._drag_mode == "move":
            dx = pos.x() - self._drag_origin.x()
            dy = pos.y() - self._drag_origin.y()
            nr = QRect(self._drag_start_rect)
            nr.translate(dx, dy)
            if nr.left() < 0:
                nr.moveLeft(0)
            if nr.top() < 0:
                nr.moveTop(0)
            if nr.right() >= self.width():
                nr.moveRight(self.width() - 1)
            if nr.bottom() >= self.height():
                nr.moveBottom(self.height() - 1)
            self._sel_rect = nr
        else:
            nr = QRect(self._drag_start_rect)
            if "l" in self._drag_mode:
                nr.setLeft(min(pos.x(), nr.right() - 40))
            if "r" in self._drag_mode:
                nr.setRight(max(pos.x(), nr.left() + 40))
            if "t" in self._drag_mode:
                nr.setTop(min(pos.y(), nr.bottom() - 40))
            if "b" in self._drag_mode:
                nr.setBottom(max(pos.y(), nr.top() + 40))
            self._sel_rect = nr.normalized().intersected(self.rect())
        self._position_bar()
        self.update()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self._drag_mode:
            self._drag_mode = ""
            self._position_bar()
            self.update()

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.LeftButton and self._sel_rect.normalized().contains(event.position().toPoint()):
            self._confirm()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        dim = QColor(15, 23, 42, 118)
        r = self._sel_rect.normalized()

        if r.width() >= 4 and r.height() >= 4:
            # Draw 4 dim bands AROUND the clear capture hole (crystal-clear live desktop inside!)
            p.fillRect(QRect(0, 0, self.width(), r.top()), dim)
            p.fillRect(QRect(0, r.bottom() + 1, self.width(), self.height() - r.bottom() - 1), dim)
            p.fillRect(QRect(0, r.top(), r.left(), r.height()), dim)
            p.fillRect(QRect(r.right() + 1, r.top(), self.width() - r.right() - 1, r.height()), dim)

            # Crisp Apple Blue selection border + subtle outer glow
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor(0, 122, 255, 245), 2.0))
            p.drawRect(r)

            # 8 white-filled Apple Blue handles
            p.setBrush(QColor("#FFFFFF"))
            p.setPen(QPen(QColor("#007AFF"), 1.6))
            for hr in self._handle_rects(r).values():
                p.drawEllipse(hr)

            # Top-left live physical coordinate pill
            phys = logical_rect_to_physical(self._to_global_rect(r))
            tag_txt = f"{phys[2]} x {phys[3]}  ({phys[0]}, {phys[1]})"
            fm = p.fontMetrics()
            tw = fm.horizontalAdvance(tag_txt) + 18
            th = 24
            tx = max(10, min(self.width() - tw - 10, r.left()))
            ty = r.top() - th - 6
            if ty < 10:
                ty = r.top() + 8
            pill = QRectF(tx, ty, tw, th)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(28, 28, 30, 224))
            p.drawRoundedRect(pill, 6.0, 6.0)
            p.setPen(QColor("#F5F5F7"))
            p.drawText(pill, Qt.AlignCenter, tag_txt)
        else:
            p.fillRect(self.rect(), dim)

        # Top-center instruction pill on primary screen
        prim = QGuiApplication.primaryScreen()
        pg = prim.geometry() if prim else self._virt
        tip_txt = f"{self.title_hint}  ·  拖动框选  ·  Enter 确认  ·  Esc / 右键取消"
        fm = p.fontMetrics()
        bw = fm.horizontalAdvance(tip_txt) + 28
        bh = 32
        bx = (pg.x() - self._virt.x()) + (pg.width() - bw) // 2
        by = (pg.y() - self._virt.y()) + 18
        tip_rect = QRectF(bx, by, bw, bh)
        p.setPen(QPen(QColor(255, 255, 255, 55), 1.0))
        p.setBrush(QColor(28, 28, 30, 232))
        p.drawRoundedRect(tip_rect, 16.0, 16.0)
        p.setPen(QColor("#F5F5F7"))
        p.drawText(tip_rect, Qt.AlignCenter, tip_txt)


class RegionBorderOverlay(QWidget):
    """Click-through outline drawn strictly OUTSIDE the active capture region so it NEVER appears inside cast/recording."""

    BORDER_W = 3

    def __init__(self, color_hex: str = "#007AFF", parent=None):
        super().__init__(parent)
        self._color = QColor(color_hex)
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

    def show_region(self, physical_region: list[int], color_hex: str | None = None):
        if color_hex:
            self._color = QColor(color_hex)
        lr = physical_rect_to_logical(physical_region)
        pad = self.BORDER_W + 2
        # Expand strictly OUTSIDE the capture region so the border pixels are NEVER inside the FFmpeg crop box!
        self.setGeometry(lr.adjusted(-pad, -pad, pad, pad))
        self.show()
        self.raise_()
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        pen = QPen(self._color, float(self.BORDER_W), Qt.DashLine)
        pen.setDashPattern([6.0, 4.0])
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        half = self.BORDER_W / 2.0 + 0.5
        p.drawRect(QRectF(half, half, max(10.0, self.width() - half * 2.0), max(10.0, self.height() - half * 2.0)))


class CheckInDialog(QDialog):
    """课堂限时签到与智麻考勤联动对话框（无 Emoji、Apple 极简风）。"""

    _UNSIGNED_CHOICES = [
        ("迟到（默认）", "迟到"),
        ("旷课", "旷课"),
        ("早退", "早退"),
        ("留空不选", ""),
    ]
    _ROW_OVERRIDE_CHOICES = [
        ("自动", "__AUTO__"),
        ("已到", "已到"),
        ("迟到", "迟到"),
        ("旷课", "旷课"),
        ("早退", "早退"),
        ("留空", ""),
    ]

    def __init__(
        self,
        checkin_mgr,
        get_online_students_cb,
        on_start_cb,
        on_finish_cb,
        on_manual_sync_cb,
        on_options_changed_cb=None,
        cfg: dict | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self.mgr = checkin_mgr
        self._get_online_students = get_online_students_cb
        self._on_start = on_start_cb
        self._on_finish = on_finish_cb
        self._on_manual_sync = on_manual_sync_cb
        self._on_options_changed = on_options_changed_cb
        self.cfg = cfg if isinstance(cfg, dict) else {}
        self._rebuilding_table = False

        self.setWindowTitle("课堂签到 · 智麻联动")
        self.resize(820, 620)
        self.setMinimumSize(640, 480)
        self.setStyleSheet(DARK_DIALOG_STYLE)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(12)

        # 1. Header: Title + Live Zhima Extension Bridge Status
        hdr = QHBoxLayout()
        hdr.setSpacing(10)
        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        lbl_title = QLabel("课堂限时签到 · 智麻考勤自动联动")
        lbl_title.setStyleSheet("font-size: 16px; font-weight: 700; color: #1D1D1F;")
        lbl_sub = QLabel("发起后全班学生电脑弹出签到窗口；倒计时结束自动按结果回填智麻考勤并提交（系统请假严格保留）")
        lbl_sub.setStyleSheet("font-size: 12px; color: #6E6E73;")
        title_col.addWidget(lbl_title)
        title_col.addWidget(lbl_sub)
        hdr.addLayout(title_col, 1)

        self.lbl_ext_pill = QLabel("智麻网页未连接")
        self.lbl_ext_pill.setStyleSheet(
            "background: #F2F2F7; color: #6E6E73; border-radius: 12px; padding: 4px 10px; font-size: 12px; font-weight: 600;"
        )
        hdr.addWidget(self.lbl_ext_pill)

        self.btn_open_zhima = QPushButton("打开智麻网页")
        self.btn_open_zhima.setCursor(Qt.PointingHandCursor)
        self.btn_open_zhima.setToolTip("在浏览器打开智麻教学系统首页（需安装并刷新智麻一键签到 v2.0 插件）")
        self.btn_open_zhima.clicked.connect(lambda: webbrowser.open(ZHIMA_ATTENDANCE_URL))
        hdr.addWidget(self.btn_open_zhima)
        root.addLayout(hdr)

        # 2. Settings & Launch Card
        ctrl_card = QFrame()
        ctrl_card.setStyleSheet(
            "QFrame { background: #FFFFFF; border: 1px solid #E5E5EA; border-radius: 12px; }"
            "QLabel { border: none; background: transparent; }"
            "QCheckBox { border: none; background: transparent; }"
        )
        ctrl_lay = QVBoxLayout(ctrl_card)
        ctrl_lay.setContentsMargins(14, 12, 14, 12)
        ctrl_lay.setSpacing(10)

        row1 = QHBoxLayout()
        row1.setSpacing(8)
        lbl_dur = QLabel("签到限时")
        lbl_dur.setStyleSheet("font-size: 12.5px; font-weight: 600; color: #1D1D1F;")
        row1.addWidget(lbl_dur)

        self.spn_duration = QSpinBox()
        self.spn_duration.setRange(10, 600)
        self.spn_duration.setSuffix(" 秒")
        init_dur = max(10, min(600, int(self.cfg.get("checkin_duration_sec", DEFAULT_CHECKIN_DURATION_SEC))))
        self.spn_duration.setValue(init_dur)
        self.spn_duration.setFixedWidth(92)
        row1.addWidget(self.spn_duration)

        for label, secs in (("30秒", 30), ("1分钟", 60), ("2分钟", 120), ("3分钟", 180)):
            b = QPushButton(label)
            b.setCursor(Qt.PointingHandCursor)
            b.setFixedHeight(28)
            b.setStyleSheet(
                "QPushButton { background: #F2F2F7; color: #1D1D1F; border: none; border-radius: 7px; padding: 2px 9px; font-size: 12px; }"
                "QPushButton:hover { background: #E5E5EA; }"
            )
            b.clicked.connect(lambda _=False, s=secs: self.spn_duration.setValue(s))
            row1.addWidget(b)

        row1.addSpacing(10)
        lbl_un = QLabel("未签到默认填")
        lbl_un.setStyleSheet("font-size: 12.5px; font-weight: 600; color: #1D1D1F;")
        row1.addWidget(lbl_un)

        self.cmb_unsigned = QComboBox()
        for disp, val in self._UNSIGNED_CHOICES:
            self.cmb_unsigned.addItem(disp, val)
        init_un = str(self.cfg.get("checkin_unsigned_status", DEFAULT_UNSIGNED_STATUS))
        idx_un = next((i for i, (_, v) in enumerate(self._UNSIGNED_CHOICES) if v == init_un), 0)
        self.cmb_unsigned.setCurrentIndex(idx_un)
        self.cmb_unsigned.currentIndexChanged.connect(self._emit_options_changed)
        row1.addWidget(self.cmb_unsigned)

        row1.addStretch()
        self.btn_start_stop = QPushButton("发起签到 (1分钟)")
        self.btn_start_stop.setCursor(Qt.PointingHandCursor)
        self.btn_start_stop.setMinimumWidth(148)
        self.btn_start_stop.setFixedHeight(34)
        self.btn_start_stop.clicked.connect(self._on_toggle_session)
        row1.addWidget(self.btn_start_stop)
        ctrl_lay.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(16)
        self.chk_auto_sync = QCheckBox("学生点签到时实时勾选智麻“已到”")
        self.chk_auto_sync.setChecked(bool(self.cfg.get("checkin_auto_sync", True)))
        self.chk_auto_sync.toggled.connect(self._emit_options_changed)
        row2.addWidget(self.chk_auto_sync)

        self.chk_auto_submit = QCheckBox("倒计时结束后自动回填未签到并点击“确认提交”")
        self.chk_auto_submit.setChecked(bool(self.cfg.get("checkin_auto_submit", True)))
        self.chk_auto_submit.toggled.connect(self._emit_options_changed)
        row2.addWidget(self.chk_auto_submit)
        row2.addStretch()
        ctrl_lay.addLayout(row2)
        root.addWidget(ctrl_card)

        # 3. Live Countdown & Progress Banner
        stat_card = QFrame()
        stat_card.setStyleSheet(
            "QFrame { background: #F8FAFC; border: 1px solid #E2E8F0; border-radius: 12px; }"
            "QLabel { border: none; background: transparent; }"
        )
        stat_lay = QVBoxLayout(stat_card)
        stat_lay.setContentsMargins(14, 10, 14, 10)
        stat_lay.setSpacing(6)

        stat_top = QHBoxLayout()
        self.lbl_countdown = QLabel("待发起")
        self.lbl_countdown.setStyleSheet("font-size: 22px; font-weight: 700; color: #007AFF;")
        stat_top.addWidget(self.lbl_countdown)

        self.lbl_stats = QLabel("已签 0 人")
        self.lbl_stats.setStyleSheet("font-size: 13px; font-weight: 600; color: #1D1D1F; padding-left: 10px;")
        stat_top.addWidget(self.lbl_stats, 1)
        stat_lay.addLayout(stat_top)

        self.prog_bar = QProgressBar()
        self.prog_bar.setFixedHeight(7)
        self.prog_bar.setTextVisible(False)
        self.prog_bar.setRange(0, 100)
        self.prog_bar.setValue(0)
        self.prog_bar.setStyleSheet(
            "QProgressBar { background: #E5E7EB; border: none; border-radius: 3px; }"
            "QProgressBar::chunk { background: #007AFF; border-radius: 3px; }"
        )
        stat_lay.addWidget(self.prog_bar)

        self.lbl_sync_note = QLabel("提示：保持浏览器已打开智麻教学系统教师首页，即可自动同步名单并提交。")
        self.lbl_sync_note.setWordWrap(True)
        self.lbl_sync_note.setStyleSheet("font-size: 12px; color: #475569;")
        stat_lay.addWidget(self.lbl_sync_note)
        root.addWidget(stat_card)

        # 4. Roster & Per-Student Status Table
        self.tbl = QTableWidget(0, 4)
        self.tbl.setHorizontalHeaderLabels(["姓名", "对应学生机", "签到状态", "智麻提交状态（可改）"])
        self.tbl.verticalHeader().setVisible(False)
        self.tbl.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tbl.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tbl.setAlternatingRowColors(True)
        self.tbl.setStyleSheet(
            "QTableWidget { background: #FFFFFF; alternate-background-color: #F9FAFB; border: 1px solid #E5E5EA; border-radius: 10px; gridline-color: #F1F5F9; font-size: 12.5px; }"
            "QHeaderView::section { background: #F2F2F7; color: #3A3A3C; font-weight: 600; border: none; padding: 6px 8px; }"
        )
        hh = self.tbl.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.Stretch)
        hh.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(3, QHeaderView.Fixed)
        self.tbl.setColumnWidth(3, 136)
        root.addWidget(self.tbl, 1)

        # 5. Footer Actions
        foot = QHBoxLayout()
        foot.setSpacing(8)
        self.btn_export = QPushButton("导出 CSV")
        self.btn_export.setCursor(Qt.PointingHandCursor)
        self.btn_export.clicked.connect(self._export_csv)
        foot.addWidget(self.btn_export)

        foot.addStretch()

        self.btn_sync_only = QPushButton("仅同步到智麻（不提交）")
        self.btn_sync_only.setCursor(Qt.PointingHandCursor)
        self.btn_sync_only.clicked.connect(lambda: self._on_manual_sync(False))
        foot.addWidget(self.btn_sync_only)

        self.btn_sync_submit = QPushButton("立即同步并提交智麻")
        self.btn_sync_submit.setCursor(Qt.PointingHandCursor)
        self.btn_sync_submit.setStyleSheet(
            "QPushButton { background: #34C759; color: #FFFFFF; border: none; border-radius: 8px; padding: 7px 14px; font-weight: 600; }"
            "QPushButton:hover { background: #28A745; }"
            "QPushButton:disabled { background: #D1D5DB; color: #6B7280; }"
        )
        self.btn_sync_submit.clicked.connect(lambda: self._on_manual_sync(True))
        foot.addWidget(self.btn_sync_submit)

        btn_close = QPushButton("关闭")
        btn_close.clicked.connect(self.hide)
        foot.addWidget(btn_close)
        root.addLayout(foot)

        self.spn_duration.valueChanged.connect(self._update_launch_btn_label)
        self._ui_timer = QTimer(self)
        self._ui_timer.setInterval(500)
        self._ui_timer.timeout.connect(self.refresh_ui)
        self._ui_timer.start()
        self.refresh_ui()

    def _emit_options_changed(self):
        un_val = str(self.cmb_unsigned.currentData() or "")
        auto_sync = bool(self.chk_auto_sync.isChecked())
        auto_sub = bool(self.chk_auto_submit.isChecked())
        self.mgr.update_options(unsigned_status=un_val, auto_sync=auto_sync, auto_submit=auto_sub)
        if callable(self._on_options_changed):
            self._on_options_changed(int(self.spn_duration.value()), un_val, auto_sync, auto_sub)
        self.refresh_ui()

    def _update_launch_btn_label(self):
        snap = self.mgr.get_state_snapshot()
        if snap["active"]:
            self.btn_start_stop.setText("提前结束并提交")
            self.btn_start_stop.setStyleSheet(
                "QPushButton { background: #FF3B30; color: #FFFFFF; border: none; border-radius: 8px; padding: 6px 14px; font-weight: 600; }"
                "QPushButton:hover { background: #D92D20; }"
            )
        else:
            sec = int(self.spn_duration.value())
            lbl_t = f"{sec // 60}分钟" if sec % 60 == 0 else f"{sec}秒"
            prefix = "重新发起签到" if snap["finished"] else "发起签到"
            self.btn_start_stop.setText(f"{prefix} ({lbl_t})")
            self.btn_start_stop.setStyleSheet(
                "QPushButton { background: #007AFF; color: #FFFFFF; border: none; border-radius: 8px; padding: 6px 14px; font-weight: 600; }"
                "QPushButton:hover { background: #0062CC; }"
            )

    def _on_toggle_session(self):
        snap = self.mgr.get_state_snapshot()
        if snap["active"]:
            self._on_finish()
        else:
            dur = int(self.spn_duration.value())
            un_val = str(self.cmb_unsigned.currentData() or "")
            auto_sync = bool(self.chk_auto_sync.isChecked())
            auto_sub = bool(self.chk_auto_submit.isChecked())
            self._on_start(dur, un_val, auto_sync, auto_sub)
        self.refresh_ui()

    def _on_row_override_changed(self, roster_name: str, combo: QComboBox):
        if self._rebuilding_table:
            return
        val = str(combo.currentData())
        self.mgr.set_manual_override(roster_name, val)
        self.refresh_ui()

    def refresh_ui(self):
        snap = self.mgr.get_state_snapshot()
        self._update_launch_btn_label()
        self.spn_duration.setEnabled(not snap["active"])

        # Extension connection badge
        if snap["zhima_connected"]:
            period = f" · {snap['zhima_period']}" if snap["zhima_period"] else ""
            sub_tag = " · 已提交" if snap["zhima_page_submitted"] else ""
            self.lbl_ext_pill.setText(f"已联动智麻{period} · {snap['roster_total']}人{sub_tag}")
            self.lbl_ext_pill.setStyleSheet(
                "background: #DCFCE7; color: #15803D; border-radius: 12px; padding: 4px 10px; font-size: 12px; font-weight: 600;"
            )
        else:
            self.lbl_ext_pill.setText("智麻网页未连接")
            self.lbl_ext_pill.setStyleSheet(
                "background: #F2F2F7; color: #6E6E73; border-radius: 12px; padding: 4px 10px; font-size: 12px; font-weight: 600;"
            )

        # Countdown & Progress
        if snap["active"]:
            rem = int(snap["remaining_sec"])
            dur = max(1, int(snap["duration_sec"]))
            self.lbl_countdown.setText(f"{rem // 60:02d}:{rem % 60:02d}")
            col = "#FF3B30" if rem <= 10 else ("#FF9500" if rem <= 20 else "#007AFF")
            self.lbl_countdown.setStyleSheet(f"font-size: 22px; font-weight: 700; color: {col};")
            pct = max(0, min(100, int(round((dur - rem) * 100.0 / dur))))
            self.prog_bar.setValue(pct)
        elif snap["finished"]:
            self.lbl_countdown.setText("已结束")
            self.lbl_countdown.setStyleSheet("font-size: 20px; font-weight: 700; color: #34C759;")
            self.prog_bar.setValue(100)
        else:
            sec = int(self.spn_duration.value())
            self.lbl_countdown.setText(f"{sec // 60:02d}:{sec % 60:02d}")
            self.lbl_countdown.setStyleSheet("font-size: 22px; font-weight: 700; color: #6E6E73;")
            self.prog_bar.setValue(0)

        rows = self.mgr.build_table_rows(self._get_online_students())
        n_signed = sum(1 for r in rows if r["signed"] and not r["unmatched_extra"])
        n_leave = sum(1 for r in rows if r["leave"])
        n_total = sum(1 for r in rows if not r["unmatched_extra"])
        n_unsigned = max(0, n_total - n_signed - n_leave)
        self.lbl_stats.setText(f"已签到 {n_signed} / {n_total}  ·  未签到 {n_unsigned}  ·  请假(锁定) {n_leave}")

        # Sync feedback message
        last_res = snap.get("zhima_last_result") or {}
        note = snap.get("last_sync_note") or ""
        if last_res.get("message"):
            self.lbl_sync_note.setText(last_res["message"])
            col_n = "#15803D" if last_res.get("ok") else "#B45309"
            self.lbl_sync_note.setStyleSheet(f"font-size: 12px; font-weight: 600; color: {col_n};")
        elif note:
            self.lbl_sync_note.setText(note)
            self.lbl_sync_note.setStyleSheet("font-size: 12px; font-weight: 500; color: #0369A1;")
        else:
            self.lbl_sync_note.setText("提示：请保持浏览器已打开智麻教学系统首页（刷新“智麻一键签到 v2.0”插件后自动连接）。")
            self.lbl_sync_note.setStyleSheet("font-size: 12px; color: #475569;")

        can_sync = bool(snap["zhima_connected"] and snap["roster_total"] > 0 and not snap["zhima_page_submitted"])
        self.btn_sync_only.setEnabled(can_sync)
        self.btn_sync_submit.setEnabled(can_sync)

        # Populate / update table rows cleanly
        self._rebuilding_table = True
        try:
            if self.tbl.rowCount() != len(rows):
                self.tbl.setRowCount(len(rows))
            for idx, r in enumerate(rows):
                self.tbl.setRowHeight(idx, 34)
                it_name = self.tbl.item(idx, 0)
                if it_name is None:
                    it_name = QTableWidgetItem()
                    self.tbl.setItem(idx, 0, it_name)
                it_name.setText(r["roster_name"])

                it_pc = self.tbl.item(idx, 1)
                if it_pc is None:
                    it_pc = QTableWidgetItem()
                    self.tbl.setItem(idx, 1, it_pc)
                it_pc.setText(r["pc_label"])

                it_st = self.tbl.item(idx, 2)
                if it_st is None:
                    it_st = QTableWidgetItem()
                    self.tbl.setItem(idx, 2, it_st)
                if r["leave"]:
                    it_st.setText("请假（系统锁定）")
                    it_st.setForeground(QColor("#6E6E73"))
                elif r["signed"]:
                    el = r.get("elapsed_sec")
                    it_st.setText(f"已签到（第 {el:.0f} 秒）" if isinstance(el, (int, float)) else "已签到")
                    it_st.setForeground(QColor("#15803D"))
                else:
                    it_st.setText("等待签到…" if snap["active"] else "未签到")
                    it_st.setForeground(QColor("#B45309") if not snap["active"] else QColor("#6E6E73"))

                # Column 3: target status (read-only label for leave/locked/extra; editable QComboBox otherwise)
                if r["leave"] or r["locked"] or r["unmatched_extra"] or not snap["roster_total"]:
                    if self.tbl.cellWidget(idx, 3) is not None:
                        self.tbl.removeCellWidget(idx, 3)
                    it_t = self.tbl.item(idx, 3)
                    if it_t is None:
                        it_t = QTableWidgetItem()
                        self.tbl.setItem(idx, 3, it_t)
                    it_t.setText(r["target_status"] or "留空")
                else:
                    cmb = self.tbl.cellWidget(idx, 3)
                    if not isinstance(cmb, QComboBox) or cmb.property("roster_name") != r["roster_name"]:
                        cmb = QComboBox()
                        cmb.setProperty("roster_name", r["roster_name"])
                        for disp, val in self._ROW_OVERRIDE_CHOICES:
                            cmb.addItem(disp, val)
                        rn_cap = r["roster_name"]
                        cmb.currentIndexChanged.connect(lambda _i, rn=rn_cap, c=cmb: self._on_row_override_changed(rn, c))
                        self.tbl.setCellWidget(idx, 3, cmb)
                    want_data = r["target_status"] if r["overridden"] else "__AUTO__"
                    want_idx = next((i for i, (_, v) in enumerate(self._ROW_OVERRIDE_CHOICES) if v == want_data), 0)
                    auto_label = f"自动({r['target_status'] or '留空'})"
                    if cmb.itemText(0) != auto_label:
                        cmb.setItemText(0, auto_label)
                    if cmb.currentIndex() != want_idx:
                        cmb.setCurrentIndex(want_idx)
        finally:
            self._rebuilding_table = False

    def _export_csv(self):
        rows = self.mgr.build_table_rows(self._get_online_students())
        default_fn = f"课堂签到_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
        path, _ = QFileDialog.getSaveFileName(
            self,
            "导出签到表",
            str(Path.home() / "Desktop" / default_fn),
            "CSV 表格 (*.csv)",
        )
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8-sig", newline="") as fp:
                w = csv.writer(fp)
                w.writerow(["姓名", "学生机", "是否签到", "签到耗时(秒)", "智麻考勤状态"])
                for r in rows:
                    w.writerow([
                        r["roster_name"],
                        r["pc_label"],
                        "请假" if r["leave"] else ("已签到" if r["signed"] else "未签到"),
                        "" if r["elapsed_sec"] is None else r["elapsed_sec"],
                        r["target_status"] or "留空",
                    ])
            QMessageBox.information(self, "导出成功", f"签到表已导出至：\n{path}")
        except Exception as e:
            QMessageBox.warning(self, "导出失败", str(e))

    def showEvent(self, event):
        super().showEvent(event)
        if not self._ui_timer.isActive():
            self._ui_timer.start()
        self.refresh_ui()

    def hideEvent(self, event):
        if self._ui_timer.isActive():
            self._ui_timer.stop()
        super().hideEvent(event)

    def closeEvent(self, event):
        # Hide rather than destroy if countdown is active, keeping session state intact
        self.hide()
        event.ignore()
