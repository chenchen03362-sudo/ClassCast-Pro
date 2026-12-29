"""Unified Apple macOS (Sonoma / Sequoia) inspired QSS design system for ClassCast Pro."""

APPLE_MAIN_STYLE = """
QMainWindow {
    background-color: #F5F5F7;
    color: #1D1D1F;
    font-family: "Microsoft YaHei UI", "PingFang SC", "Segoe UI", sans-serif;
}
QWidget {
    color: #1D1D1F;
    font-family: "Microsoft YaHei UI", "PingFang SC", "Segoe UI", sans-serif;
}

/* Top macOS Unified Toolbar */
QFrame#TopToolbar {
    background-color: #FFFFFF;
    border-bottom: 1px solid #E5E5EA;
}
QFrame#SubToolbar {
    background-color: #FBFBFD;
    border-bottom: 1px solid #E5E5EA;
}
QFrame#RightSidebar {
    background-color: #FFFFFF;
    border-left: 1px solid #E5E5EA;
}
QScrollArea#ToolbarStrip {
    background: transparent;
    border: none;
}
QScrollArea#ToolbarStrip > QWidget > QWidget {
    background: transparent;
}
QScrollArea#ToolbarStrip QScrollBar:horizontal {
    height: 4px;
    background: transparent;
    margin: 0px 4px 1px 4px;
}
QScrollArea#ToolbarStrip QScrollBar::handle:horizontal {
    background: rgba(29, 29, 31, 0.22);
    border-radius: 2px;
    min-width: 28px;
}
QScrollArea#ToolbarStrip QScrollBar::handle:horizontal:hover {
    background: rgba(29, 29, 31, 0.42);
}
QScrollArea#ToolbarStrip QScrollBar::add-line:horizontal,
QScrollArea#ToolbarStrip QScrollBar::sub-line:horizontal,
QScrollArea#ToolbarStrip QScrollBar::add-page:horizontal,
QScrollArea#ToolbarStrip QScrollBar::sub-page:horizontal {
    background: transparent;
    width: 0px;
}
QPushButton#ToolbarIconBtn {
    background-color: transparent;
    color: #424245;
    border: 1px solid transparent;
    border-radius: 7px;
    padding: 0px;
}
QPushButton#ToolbarIconBtn:hover {
    background-color: #ECECF1;
    border-color: #D2D2D7;
}
QPushButton#ToolbarIconBtn:pressed {
    background-color: #E0E0E6;
}
QPushButton#MoreToolsBtn {
    background-color: #F5F5F7;
    color: #1D1D1F;
    border: 1px solid #D2D2D7;
    border-radius: 8px;
    padding: 0px;
}
QPushButton#MoreToolsBtn:hover {
    background-color: #E8E8ED;
    border-color: #AEAEB2;
}
QPushButton#MoreToolsBtn:pressed {
    background-color: #DCDCE2;
}
QPushButton#SidebarToggleBtn {
    background-color: transparent;
    color: #424245;
    border: 1px solid transparent;
    border-radius: 7px;
    padding: 0px;
}
QPushButton#SidebarToggleBtn:hover {
    background-color: #ECECF1;
    border-color: #D2D2D7;
}
QPushButton#SidebarToggleBtn:pressed {
    background-color: #E0E0E6;
}
QPushButton#SidebarToggleBtnAlert {
    background-color: #EAF3FF;
    color: #007AFF;
    border: 1px solid #99C7FF;
    border-radius: 7px;
    padding: 2px 7px;
    font-size: 11px;
    font-weight: 700;
}
QPushButton#SidebarToggleBtnAlert:hover {
    background-color: #D9EBFF;
}
QPushButton#SidebarEdgeHandle {
    background-color: #EFEFF4;
    color: #8E8E93;
    border: none;
    border-left: 1px solid #E5E5EA;
    border-radius: 0px;
    padding: 0px;
    font-size: 13px;
    font-weight: 700;
}
QPushButton#SidebarEdgeHandle:hover {
    background-color: #E2E8F0;
    color: #007AFF;
}
QFrame#SidebarSegHost {
    background-color: #F2F2F7;
    border: 1px solid #E5E5EA;
    border-radius: 10px;
}
QPushButton#SidebarSegBtn {
    background-color: transparent;
    color: #6E6E73;
    border: none;
    border-radius: 8px;
    padding: 5px 10px;
    font-size: 12px;
    font-weight: 600;
}
QPushButton#SidebarSegBtn:hover {
    color: #1D1D1F;
    background-color: rgba(0, 0, 0, 0.04);
}
QPushButton#SidebarSegBtnActive {
    background-color: #FFFFFF;
    color: #1D1D1F;
    border: 1px solid #E5E5EA;
    border-radius: 8px;
    padding: 5px 10px;
    font-size: 12px;
    font-weight: 700;
}
QPushButton#SidebarSegBtnAlert {
    background-color: #EAF3FF;
    color: #007AFF;
    border: 1px solid #C8E0FF;
    border-radius: 8px;
    padding: 5px 10px;
    font-size: 12px;
    font-weight: 700;
}
QFrame#CCReqBox {
    background-color: #F0F7FF;
    border: 1px solid #007AFF;
    border-radius: 10px;
}
QFrame#CCReqRow {
    background-color: #FFFFFF;
    border: 1px solid #DBEAFE;
    border-radius: 8px;
}
QWidget#CCHost {
    background-color: #FBFBFD;
}
QWidget#CCRow {
    background-color: transparent;
}
QFrame#CCBubbleMe {
    background-color: #18181B;
    border: none;
    border-radius: 11px;
}
QFrame#CCBubbleStu {
    background-color: #F4F4F5;
    border: 1px solid #E4E4E7;
    border-radius: 11px;
}
QFrame#CCAttachMe {
    background-color: rgba(255, 255, 255, 0.14);
    border: 1px solid rgba(255, 255, 255, 0.24);
    border-radius: 8px;
}
QFrame#CCAttachStu {
    background-color: #FFFFFF;
    border: 1px solid #D4D4D8;
    border-radius: 8px;
}
QPushButton#CCSendBtn {
    background-color: #18181B;
    color: #FFFFFF;
    border: none;
    border-radius: 8px;
    padding: 6px 12px;
    font-size: 12px;
    font-weight: 700;
}
QPushButton#CCSendBtn:hover {
    background-color: #27272A;
}
QPushButton#CCFileBtn {
    background-color: #F4F4F5;
    color: #1D1D1F;
    border: 1px solid #D2D2D7;
    border-radius: 8px;
    padding: 6px 9px;
    font-size: 12px;
    font-weight: 600;
}
QPushButton#CCFileBtn:hover {
    background-color: #E5E5EA;
}
QPushButton#CCApproveBtn {
    background-color: #007AFF;
    color: #FFFFFF;
    border: none;
    border-radius: 6px;
    padding: 3px 9px;
    font-size: 11px;
    font-weight: 700;
}
QPushButton#CCApproveBtn:hover {
    background-color: #0066D6;
}
QPushButton#CCDeclineBtn {
    background-color: #F4F4F5;
    color: #52525B;
    border: 1px solid #D4D4D8;
    border-radius: 6px;
    padding: 3px 8px;
    font-size: 11px;
    font-weight: 600;
}
QPushButton#CCDeclineBtn:hover {
    background-color: #E4E4E7;
}
QLineEdit#CCInput {
    background-color: #FFFFFF;
    color: #1D1D1F;
    border: 1px solid #D2D2D7;
    border-radius: 8px;
    padding: 6px 9px;
    font-size: 12px;
}
QLineEdit#CCInput:focus {
    border: 1.5px solid #18181B;
}
QFrame#ToolbarDivider {
    background-color: #E5E5EA;
    max-width: 1px;
    min-width: 1px;
    margin: 4px 2px;
}

/* Brand & Badges */
QLabel#BrandTitle {
    color: #1D1D1F;
    font-size: 15px;
    font-weight: 700;
    letter-spacing: -0.2px;
}
QPushButton#ChannelPill {
    background-color: #EAF3FF;
    color: #007AFF;
    border: 1px solid #C8E0FF;
    border-radius: 11px;
    padding: 3px 22px 3px 11px;
    font-size: 12px;
    font-weight: 600;
    text-align: left;
}
QPushButton#ChannelPill:hover {
    background-color: #D9EBFF;
    border-color: #99C7FF;
}
QPushButton#ChannelPill:pressed {
    background-color: #C8E0FF;
}
QLabel#RecTimerPill {
    background-color: #FFF0F0;
    color: #D70015;
    border: 1px solid #FFC9C9;
    border-radius: 11px;
    padding: 4px 11px;
    font-size: 12px;
    font-weight: 700;
}
QLabel#RecTimerPill[paused="true"] {
    background-color: #FFF7E6;
    color: #B25E00;
    border: 1px solid #FFDCA8;
}
QLabel#SectionTitle {
    color: #1D1D1F;
    font-size: 14px;
    font-weight: 700;
}
QLabel#StatPillOnline {
    background-color: #E8F8EE;
    color: #1D8F44;
    border-radius: 10px;
    padding: 3px 9px;
    font-size: 11px;
    font-weight: 600;
}
QLabel#StatPillOffline {
    background-color: #F2F2F7;
    color: #6E6E73;
    border-radius: 10px;
    padding: 3px 9px;
    font-size: 11px;
    font-weight: 600;
}
QLabel#StatPillHand {
    background-color: #FFF4E5;
    color: #C96A00;
    border-radius: 10px;
    padding: 3px 9px;
    font-size: 11px;
    font-weight: 700;
}
QLabel#MutedLabel {
    color: #6E6E73;
    font-size: 12px;
}

/* Apple Buttons */
QPushButton {
    background-color: #FFFFFF;
    color: #1D1D1F;
    border: 1px solid #D2D2D7;
    border-radius: 8px;
    padding: 6px 12px;
    font-size: 12px;
    font-weight: 500;
}
QPushButton:hover {
    background-color: #F5F5F7;
    border-color: #AEAEB2;
}
QPushButton:pressed {
    background-color: #E8E8ED;
}
QPushButton:disabled {
    background-color: #F5F5F7;
    color: #AEAEB2;
    border-color: #E5E5EA;
}

/* Primary Hero Cast Button (Apple System Blue -> Orange when active) */
QPushButton#CastBtn {
    background-color: #007AFF;
    color: #FFFFFF;
    border: none;
    border-radius: 9px;
    padding: 7px 15px;
    font-size: 13px;
    font-weight: 600;
}
QPushButton#CastBtn:hover {
    background-color: #0066D6;
}
QPushButton#CastBtn:pressed {
    background-color: #0055B8;
}
QPushButton#CastBtn[active="true"] {
    background-color: #FF9500;
}
QPushButton#CastBtn[active="true"]:hover {
    background-color: #E08200;
}

/* Primary Record Button (Apple System Red -> Deep Crimson when active) */
QPushButton#RecBtn {
    background-color: #FF3B30;
    color: #FFFFFF;
    border: none;
    border-radius: 9px;
    padding: 7px 15px;
    font-size: 13px;
    font-weight: 600;
}
QPushButton#RecBtn:hover {
    background-color: #E02B20;
}
QPushButton#RecBtn:pressed {
    background-color: #C9241B;
}
QPushButton#RecBtn[active="true"] {
    background-color: #B91C1C;
    color: #FFFFFF;
    border: 1px solid #FCA5A5;
}
QPushButton#RecBtn[active="true"]:hover {
    background-color: #991B1B;
}

/* Subtle Pill Toolbar Buttons */
QPushButton#GhostBtn {
    background-color: transparent;
    color: #424245;
    border: 1px solid transparent;
    border-radius: 7px;
    padding: 5px 10px;
    font-size: 12px;
    font-weight: 500;
}
QPushButton#GhostBtn:hover {
    background-color: #ECECF1;
    color: #1D1D1F;
}
QPushButton#GhostBtn:pressed {
    background-color: #E0E0E6;
}

/* Inputs & Combos */
QComboBox {
    background-color: #FFFFFF;
    color: #1D1D1F;
    border: 1px solid #D2D2D7;
    border-radius: 7px;
    padding: 4px 10px;
    font-size: 12px;
    min-height: 20px;
}
QComboBox:hover {
    border-color: #AEAEB2;
}
QComboBox:focus {
    border-color: #007AFF;
}
QComboBox::drop-down {
    border: none;
    width: 20px;
}
QComboBox#CompactCombo {
    padding: 3px 6px 3px 8px;
    font-size: 12px;
}
QComboBox#CompactCombo::drop-down {
    border: none;
    width: 18px;
}
QComboBox QAbstractItemView {
    background-color: #FFFFFF;
    color: #1D1D1F;
    border: 1px solid #D2D2D7;
    border-radius: 8px;
    selection-background-color: #007AFF;
    selection-color: #FFFFFF;
    padding: 4px;
    outline: none;
}

QCheckBox {
    spacing: 7px;
    font-size: 12px;
    color: #1D1D1F;
    font-weight: 500;
}
QCheckBox::indicator {
    width: 16px;
    height: 16px;
    border-radius: 5px;
    border: 1px solid #C7C7CC;
    background-color: #FFFFFF;
}
QCheckBox::indicator:hover {
    border-color: #007AFF;
}
QCheckBox::indicator:checked {
    background-color: #007AFF;
    border-color: #007AFF;
}

/* Scroll Area & Canvas */
QScrollArea#StudentScroll {
    border: none;
    background-color: #F5F5F7;
}
QWidget#GridHost {
    background-color: #F5F5F7;
}

/* Activity Log List */
QListWidget#LogList {
    background-color: #FFFFFF;
    border: none;
    font-size: 12px;
    color: #424245;
    outline: none;
}
QListWidget#LogList::item {
    padding: 7px 6px;
    border-bottom: 1px solid #F2F2F7;
    border-radius: 4px;
}
QListWidget#LogList::item:selected {
    background-color: #F0F7FF;
    color: #1D1D1F;
}

/* Status Bar */
QStatusBar {
    background-color: #FBFBFD;
    border-top: 1px solid #E5E5EA;
    color: #6E6E73;
    font-size: 12px;
}
QStatusBar::item {
    border: none;
}

/* Apple Thin Scrollbars */
QScrollBar:vertical {
    background: transparent;
    width: 8px;
    margin: 2px;
}
QScrollBar::handle:vertical {
    background: #D1D1D6;
    border-radius: 4px;
    min-height: 30px;
}
QScrollBar::handle:vertical:hover {
    background: #AEAEB2;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0px;
}
QScrollBar:horizontal {
    background: transparent;
    height: 8px;
    margin: 2px;
}
QScrollBar::handle:horizontal {
    background: #D1D1D6;
    border-radius: 4px;
    min-width: 30px;
}
QScrollBar::handle:horizontal:hover {
    background: #AEAEB2;
}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {
    width: 0px;
}
"""

APPLE_MENU_STYLE = """
QMenu {
    background-color: #FFFFFF;
    color: #1D1D1F;
    border: 1px solid #D2D2D7;
    border-radius: 10px;
    padding: 5px;
    font-family: "Microsoft YaHei UI", "PingFang SC", sans-serif;
    font-size: 12px;
}
QMenu::item {
    padding: 7px 20px;
    border-radius: 6px;
}
QMenu::item:selected {
    background-color: #007AFF;
    color: #FFFFFF;
}
QMenu::separator {
    height: 1px;
    background: #E5E5EA;
    margin: 4px 8px;
}
"""

APPLE_DIALOG_STYLE = """
QDialog {
    background-color: #F5F5F7;
    color: #1D1D1F;
    font-family: "Microsoft YaHei UI", "PingFang SC", "Segoe UI", sans-serif;
}
QWidget {
    color: #1D1D1F;
    font-family: "Microsoft YaHei UI", "PingFang SC", "Segoe UI", sans-serif;
}
QTabWidget::pane {
    border: 1px solid #E5E5EA;
    background-color: #FFFFFF;
    border-radius: 12px;
    top: -1px;
}
QTabBar::tab {
    background-color: #E8E8ED;
    color: #424245;
    border: none;
    padding: 7px 16px;
    border-radius: 8px;
    margin-right: 6px;
    margin-bottom: 6px;
    font-size: 12px;
    font-weight: 600;
}
QTabBar::tab:selected {
    background-color: #007AFF;
    color: #FFFFFF;
}
QTabBar::tab:hover:!selected {
    background-color: #DCDCE2;
    color: #1D1D1F;
}
QLabel {
    color: #1D1D1F;
    font-size: 13px;
}
QFrame#Card {
    background-color: #FFFFFF;
    border: 1px solid #E5E5EA;
    border-radius: 12px;
}
QLineEdit, QComboBox, QPlainTextEdit {
    background-color: #FFFFFF;
    color: #1D1D1F;
    border: 1px solid #D2D2D7;
    border-radius: 8px;
    padding: 6px 10px;
    font-size: 13px;
}
QLineEdit:focus, QComboBox:focus, QPlainTextEdit:focus {
    border-color: #007AFF;
}
QLineEdit:disabled, QComboBox:disabled {
    background-color: #F2F2F7;
    color: #AEAEB2;
}
QComboBox QAbstractItemView {
    background-color: #FFFFFF;
    color: #1D1D1F;
    border: 1px solid #D2D2D7;
    selection-background-color: #007AFF;
    selection-color: #FFFFFF;
    outline: none;
}
QCheckBox, QRadioButton {
    color: #1D1D1F;
    font-size: 13px;
    spacing: 7px;
}
QCheckBox::indicator {
    width: 16px;
    height: 16px;
    border-radius: 5px;
    border: 1px solid #C7C7CC;
    background-color: #FFFFFF;
}
QCheckBox::indicator:checked {
    background-color: #007AFF;
    border-color: #007AFF;
}
QListWidget {
    background-color: #FFFFFF;
    color: #1D1D1F;
    border: 1px solid #E5E5EA;
    border-radius: 10px;
    padding: 4px;
    font-size: 13px;
    outline: none;
}
QListWidget::item {
    padding: 7px 8px;
    border-bottom: 1px solid #F2F2F7;
    border-radius: 6px;
}
QListWidget::item:selected {
    background-color: #EAF3FF;
    color: #1D1D1F;
}
QScrollArea {
    border: 1px solid #E5E5EA;
    border-radius: 10px;
    background-color: #FBFBFD;
}
QPushButton {
    background-color: #FFFFFF;
    color: #1D1D1F;
    border: 1px solid #D2D2D7;
    border-radius: 8px;
    padding: 7px 14px;
    font-size: 13px;
    font-weight: 500;
}
QPushButton:hover {
    background-color: #F5F5F7;
    border-color: #AEAEB2;
}
QPushButton:pressed {
    background-color: #E8E8ED;
}
QPushButton:disabled {
    background-color: #F2F2F7;
    color: #AEAEB2;
    border-color: #E5E5EA;
}
QPushButton#PrimaryBtn {
    background-color: #007AFF;
    border: none;
    color: #FFFFFF;
    font-weight: 600;
}
QPushButton#PrimaryBtn:hover {
    background-color: #0066D6;
}
QPushButton#DangerBtn {
    background-color: #FF3B30;
    border: none;
    color: #FFFFFF;
    font-weight: 600;
}
QPushButton#DangerBtn:hover {
    background-color: #E02B20;
}
QProgressBar {
    background-color: #E5E5EA;
    border: none;
    border-radius: 6px;
    text-align: center;
    color: #1D1D1F;
    height: 20px;
    font-size: 11px;
    font-weight: 600;
}
QProgressBar::chunk {
    background-color: #007AFF;
    border-radius: 6px;
}
QScrollBar:vertical {
    background: transparent;
    width: 8px;
    margin: 2px;
}
QScrollBar::handle:vertical {
    background: #D1D1D6;
    border-radius: 4px;
    min-height: 28px;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0px;
}
"""
