"""macOS 26 Tahoe Dark Vibrancy stylesheet for FaceLock AI Control Center."""

from __future__ import annotations

from PySide6.QtGui import QColor, QPalette


def apply_dark_theme(app) -> None:
    """Apply cohesive macOS 26 Tahoe dark Fusion palette + stylesheet (crisp arrows & tabs!)."""
    app.setStyle("Fusion")
    pal = QPalette()
    pal.setColor(QPalette.ColorRole.Window, QColor("#0B0C10"))
    pal.setColor(QPalette.ColorRole.WindowText, QColor("#F5F5F7"))
    pal.setColor(QPalette.ColorRole.Base, QColor("#14161D"))
    pal.setColor(QPalette.ColorRole.AlternateBase, QColor("#1A1D26"))
    pal.setColor(QPalette.ColorRole.ToolTipBase, QColor("#1A1D26"))
    pal.setColor(QPalette.ColorRole.ToolTipText, QColor("#F5F5F7"))
    pal.setColor(QPalette.ColorRole.Text, QColor("#F5F5F7"))
    pal.setColor(QPalette.ColorRole.Button, QColor("#1E212C"))
    pal.setColor(QPalette.ColorRole.ButtonText, QColor("#F5F5F7"))
    pal.setColor(QPalette.ColorRole.BrightText, QColor("#FFFFFF"))
    pal.setColor(QPalette.ColorRole.Highlight, QColor("#0A84FF"))
    pal.setColor(QPalette.ColorRole.HighlightedText, QColor("#FFFFFF"))
    pal.setColor(QPalette.ColorRole.PlaceholderText, QColor(235, 235, 245, 110))
    app.setPalette(pal)
    app.setStyleSheet(APP_STYLESHEET)


APP_STYLESHEET = """
QMainWindow, QDialog {
    background-color: #0B0C10;
    color: #F5F5F7;
    font-family: "Segoe UI", sans-serif;
    font-size: 13px;
}

QWidget {
    color: #F5F5F7;
    font-family: "Segoe UI", sans-serif;
}

QFrame#Card {
    background-color: #14161D;
    border: 1px solid rgba(255, 255, 255, 0.08);
    border-radius: 16px;
}

QFrame#HeaderBar {
    background-color: #111319;
    border-bottom: 1px solid rgba(255, 255, 255, 0.08);
}

QLabel#TitleLabel {
    font-family: "Segoe UI", sans-serif;
    font-size: 17px;
    font-weight: 600;
    color: #F5F5F7;
}

QLabel#MutedLabel {
    color: rgba(235, 235, 245, 0.62);
    font-size: 12px;
}

QPushButton {
    background-color: rgba(255, 255, 255, 0.08);
    color: #F5F5F7;
    border: 1px solid rgba(255, 255, 255, 0.10);
    border-radius: 10px;
    padding: 7px 14px;
    font-weight: 600;
}

QPushButton:hover {
    background-color: rgba(255, 255, 255, 0.14);
    border-color: rgba(255, 255, 255, 0.18);
}

QPushButton#PrimaryBtn {
    background-color: #0A84FF;
    border: none;
    color: #FFFFFF;
}

QPushButton#PrimaryBtn:hover {
    background-color: #2997FF;
}

QPushButton#LockBtn {
    background-color: #30D158;
    border: none;
    color: #041509;
}

QPushButton#LockBtn:hover {
    background-color: #3CE36A;
}

QPushButton#DangerBtn {
    background-color: rgba(255, 69, 58, 0.18);
    border: 1px solid rgba(255, 69, 58, 0.45);
    color: #FF6961;
}

QPushButton#DangerBtn:hover {
    background-color: #FF453A;
    color: #FFFFFF;
}

QLineEdit, QComboBox, QSpinBox {
    background-color: rgba(255, 255, 255, 0.07);
    color: #F5F5F7;
    border: 1px solid rgba(255, 255, 255, 0.11);
    border-radius: 9px;
    padding: 6px 10px;
}

QComboBox QAbstractItemView {
    background-color: #1A1D26;
    color: #F5F5F7;
    border: 1px solid rgba(255, 255, 255, 0.14);
    border-radius: 8px;
    selection-background-color: #0A84FF;
    selection-color: #FFFFFF;
    outline: none;
    padding: 4px;
}

QLineEdit:focus, QComboBox:focus, QSpinBox:focus {
    border-color: #0A84FF;
}

QGroupBox {
    background-color: #14161D;
    border: 1px solid rgba(255, 255, 255, 0.08);
    border-radius: 14px;
    margin-top: 14px;
    padding: 16px 14px 12px 14px;
    font-weight: 600;
    color: #F5F5F7;
}

QGroupBox::title {
    subcontrol-origin: margin;
    left: 14px;
    padding: 0 6px;
    color: rgba(235, 235, 245, 0.85);
}

QSlider::groove:horizontal {
    height: 5px;
    background: rgba(255, 255, 255, 0.12);
    border-radius: 2.5px;
}

QSlider::sub-page:horizontal {
    background: #0A84FF;
    border-radius: 2.5px;
}

QSlider::handle:horizontal {
    background: #F5F5F7;
    border: 1px solid rgba(0, 0, 0, 0.25);
    width: 16px;
    height: 16px;
    margin: -6px 0;
    border-radius: 8px;
}

QCheckBox {
    spacing: 8px;
}

QCheckBox::indicator {
    width: 18px;
    height: 18px;
    border-radius: 5px;
    border: 1px solid rgba(255, 255, 255, 0.22);
    background: rgba(255, 255, 255, 0.06);
}

QCheckBox::indicator:checked {
    background: #0A84FF;
    border-color: #0A84FF;
}

QTabWidget::pane {
    border: 1px solid rgba(255, 255, 255, 0.08);
    background-color: #111319;
    border-radius: 14px;
    top: -1px;
}

QTabBar {
    background-color: #0B0C10;
}

QTabBar::tab {
    background-color: transparent;
    color: rgba(235, 235, 245, 0.60);
    border: none;
    border-radius: 9px;
    padding: 7px 14px;
    margin-right: 4px;
    margin-bottom: 6px;
    font-weight: 600;
}

QTabBar::tab:hover {
    background-color: rgba(255, 255, 255, 0.06);
    color: #F5F5F7;
}

QTabBar::tab:selected {
    background-color: rgba(255, 255, 255, 0.12);
    color: #FFFFFF;
}

QTabBar QToolButton {
    background-color: #1A1D26;
    color: #F5F5F7;
    border: 1px solid rgba(255, 255, 255, 0.10);
    border-radius: 6px;
}

QScrollArea {
    border: none;
    background: transparent;
}

QScrollArea > QWidget > QWidget {
    background: transparent;
}

QScrollBar:vertical {
    background: transparent;
    width: 7px;
    margin: 4px 1px;
}

QScrollBar:horizontal {
    background: transparent;
    height: 7px;
    margin: 1px 4px;
}

QScrollBar::handle:vertical, QScrollBar::handle:horizontal {
    background: rgba(255, 255, 255, 0.18);
    border-radius: 3px;
    min-height: 28px;
    min-width: 28px;
}

QScrollBar::handle:vertical:hover, QScrollBar::handle:horizontal:hover {
    background: rgba(255, 255, 255, 0.30);
}

QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical,
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal,
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {
    background: none;
    height: 0px;
    width: 0px;
}
"""
