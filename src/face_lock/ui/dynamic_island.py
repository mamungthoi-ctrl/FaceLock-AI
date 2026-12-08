"""Apple iOS 26 / macOS 26 Tahoe Liquid Glass Dynamic Island for FaceLock AI (165 FPS).

Applies rshankras/claude-code-apple-skills (apple-liquid-glass, apple-design-system,
apple-animation-patterns, apple-typography, apple-sf-symbols):
- ZERO fullscreen dark/blurred curtain — the desktop stays 100% crisp and bright!
- Localized Liquid Glass refraction clipped strictly inside the continuous squircle/capsule.
- Authentic Apple specular glass rim + two-tier layered shadow (zero loud neon RGB!).
- Pure vector SF-Symbol-grade Face ID glyph + interactive hover lensing + concentric capsules.
- True 165 FPS Qt.PreciseTimer with Apple Gen-3 Spring physics (.snappy / .smooth / .bouncy).
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
import math
import time

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QConicalGradient,
    QCursor,
    QFont,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPen,
    QPixmap,
    QRegion,
)
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLineEdit,
    QPushButton,
    QWidget,
)

from ..config import FaceLockConfig
from ..security import lock_windows_workstation
from ..worker import BiometricPacket
from .apple_tokens import (
    APPLE_SPRING_BOUNCY,
    APPLE_SPRING_SMOOTH,
    APPLE_SPRING_SNAPPY,
    AppleColors,
    apple_font,
    capture_localized_glass_backdrop,
    continuous_squircle_path,
    draw_liquid_glass_surface,
    draw_sf_alert_badge,
    draw_sf_checkmark_badge,
    draw_sf_faceid,
    step_apple_spring,
    target_frame_interval_ms,
)


class IslandState(str, Enum):
    HIDDEN = "hidden"
    IDLE = "idle"
    MENU = "menu"
    SCANNING = "scanning"
    SCANNING_PIN = "scanning_pin"
    STANDBY = "standby"
    ATTENTION = "attention"
    VERIFIED = "verified"
    ALERT = "alert"


# Authentic iPhone 16 Pro / macOS 26 Tahoe Liquid Glass proportions (width, height, radius)
_STATE_DIMS: dict[IslandState, tuple[float, float, float]] = {
    IslandState.HIDDEN: (126.0, 20.0, 10.0),
    IslandState.IDLE: (190.0, 36.0, 18.0),
    IslandState.MENU: (478.0, 48.0, 24.0),
    IslandState.SCANNING: (168.0, 168.0, 36.0),       # Iconic sculpted Apple Face ID squircle
    IslandState.SCANNING_PIN: (294.0, 214.0, 32.0),   # Concentric Liquid Glass PIN sheet
    IslandState.STANDBY: (286.0, 74.0, 28.0),
    IslandState.ATTENTION: (238.0, 40.0, 20.0),
    IslandState.VERIFIED: (284.0, 46.0, 23.0),
    IslandState.ALERT: (332.0, 56.0, 28.0),
}


class DynamicIslandWindow(QWidget):
    """Floating 165 FPS Apple Liquid Glass Dynamic Island — zero fullscreen darkening."""

    unlocked = Signal(str)
    wake_scan_requested = Signal()
    lock_requested = Signal()
    privacy_guard_toggle_requested = Signal()
    gestures_toggle_requested = Signal()
    open_settings_requested = Signal()
    hide_requested = Signal()

    CANVAS_W = 508
    CANVAS_H = 258
    TOP_MARGIN = 6

    def __init__(self, config: FaceLockConfig, parent=None) -> None:
        super().__init__(parent)
        self.config = config
        self._state: IslandState = IslandState.HIDDEN
        self._is_locked: bool = False
        self._in_standby: bool = False
        self._verified_title: str = "Face ID"
        self._verified_sub: str = "Đã mở khóa"
        self._verified_started_at: float = 0.0
        self._alert_text: str = "Phát hiện người lạ"
        self._alert_sub: str = ""
        self._privacy_guard_on: bool = bool(config.privacy_guard_enabled)
        self._gestures_on: bool = bool(config.hand_gestures_enabled)
        self._status_text: str = "Face ID"
        self._camera_on: bool = False
        self._scan_rem: float = 10.0

        # Stealth scan state (zero raw camera pixels shown inside Island!)
        self._face_found: bool = False
        self._is_owner: bool = False
        self._liveness_progress: float = 0.0
        self._smooth_progress: float = 0.0
        self._phase: float = 0.0

        # Interactive Liquid Glass hover lensing (.glassEffect(.regular.interactive()))
        self._hover_pos: QPointF | None = None
        self._hover_strength: float = 0.0
        self._hover_target: float = 0.0
        self._backdrop: QPixmap | None = None

        # Apple horizontal "Nope" wiggle
        self._shake_started_at: float = -10.0
        self._last_stranger_shake_at: float = -10.0

        # PIN security (3 wrong PINs -> auto-escalate to Win+L)
        self._pin_fail_count: int = 0
        self._pin_cooldown_until: float = 0.0
        self._pin_error_text: str = ""

        # 165 FPS Apple Gen-3 Spring physics
        w0, h0, r0 = _STATE_DIMS[IslandState.HIDDEN]
        self._cur_w, self._cur_h, self._cur_r = w0, h0, r0
        self._vel_w, self._vel_h, self._vel_r = 0.0, 0.0, 0.0
        self._tgt_w, self._tgt_h, self._tgt_r = w0, h0, r0

        self._cur_y, self._vel_y, self._tgt_y = -48.0, 0.0, -48.0
        self._cur_alpha, self._tgt_alpha = 0.0, 0.0
        self._spring = APPLE_SPRING_SNAPPY
        self._last_tick_t: float = time.perf_counter()

        self._edge_hover_since: float | None = None
        self._x_offset: int = 0
        self._drag_origin_x: int | None = None
        self._drag_start_offset: int = 0

        self.setWindowTitle("FaceLock Dynamic Island")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedSize(self.CANVAS_W, self.CANVAS_H)
        self.setMouseTracking(True)

        self._build_controls()
        self._position_top_center()
        self._update_hit_mask()

        self._revert_timer = QTimer(self)
        self._revert_timer.setSingleShot(True)
        self._revert_timer.timeout.connect(self._on_transient_done)

        # True 165 FPS PreciseTimer (~6ms — active ONLY while visible!)
        self._anim_timer = QTimer(self)
        self._anim_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._anim_timer.timeout.connect(self._tick)

        self._edge_timer = QTimer(self)
        self._edge_timer.timeout.connect(self._poll_top_edge_peek)
        self._edge_timer.start(35)

    def _build_controls(self) -> None:
        # WWDC25 Liquid Glass Rule: NEVER glass on glass, concentric Capsules, tint ONLY primary!
        capsule_style = """
            QPushButton {
                background-color: rgba(255, 255, 255, 26);
                color: #F5F5F7;
                border: none;
                border-radius: 14px;
                padding: 4px 13px;
                font-family: "Segoe UI", sans-serif;
                font-size: 11px;
                font-weight: 600;
            }
            QPushButton:hover {
                background-color: rgba(255, 255, 255, 48);
            }
            QPushButton:pressed {
                background-color: rgba(255, 255, 255, 64);
            }
            QPushButton#PrimaryCapsule {
                background-color: #0A84FF;
                color: #FFFFFF;
            }
            QPushButton#PrimaryCapsule:hover {
                background-color: #2997FF;
            }
            QPushButton#ActiveGuardCapsule {
                background-color: rgba(48, 209, 88, 72);
                color: #ECFDF5;
            }
            QPushButton#ActiveGuardCapsule:hover {
                background-color: rgba(48, 209, 88, 108);
            }
            QPushButton#MicroCapsule {
                background-color: rgba(255, 255, 255, 22);
                color: rgba(245, 245, 247, 215);
                border: none;
                border-radius: 11px;
                padding: 2px 12px;
                font-size: 10.5px;
                font-weight: 600;
            }
            QPushButton#MicroCapsule:hover {
                background-color: rgba(255, 255, 255, 42);
                color: #FFFFFF;
            }
        """

        self._menu_bar = QWidget(self)
        self._menu_bar.setStyleSheet(capsule_style)
        mlay = QHBoxLayout(self._menu_bar)
        mlay.setContentsMargins(0, 0, 0, 0)
        mlay.setSpacing(6)

        b_scan = QPushButton("Quét Face ID")
        b_scan.setObjectName("PrimaryCapsule")
        b_scan.setFixedHeight(28)
        b_scan.clicked.connect(self._on_menu_lock)

        self._btn_menu_guard = QPushButton("Chống nhìn")
        self._btn_menu_guard.setFixedHeight(28)
        self._btn_menu_guard.setToolTip("Bật/Tắt chế độ Chống nhìn trộm & Làm mờ Apple (Ctrl+Alt+P)")
        self._btn_menu_guard.clicked.connect(self._on_menu_privacy_guard)

        self._btn_menu_gestures = QPushButton("Cử chỉ")
        self._btn_menu_gestures.setFixedHeight(28)
        self._btn_menu_gestures.setToolTip("Bật/Tắt Cử chỉ tay & Vuốt chuyển Slide (Ctrl+Alt+G)")
        self._btn_menu_gestures.clicked.connect(self._on_menu_gestures)

        b_cfg = QPushButton("Cài đặt")
        b_cfg.setFixedHeight(28)
        b_cfg.clicked.connect(self._on_menu_settings)

        b_hide = QPushButton("Ẩn")
        b_hide.setFixedHeight(28)
        b_hide.clicked.connect(self._on_menu_collapse)

        mlay.addWidget(b_scan)
        mlay.addWidget(self._btn_menu_guard)
        mlay.addWidget(self._btn_menu_gestures)
        mlay.addWidget(b_cfg)
        mlay.addWidget(b_hide)
        self._menu_bar.hide()
        self._sync_guard_button_style()
        self._sync_gestures_button_style()

        self._scan_bar = QWidget(self)
        self._scan_bar.setStyleSheet(capsule_style)
        slay = QHBoxLayout(self._scan_bar)
        slay.setContentsMargins(0, 0, 0, 0)
        slay.setSpacing(6)

        self._btn_wake_small = QPushButton("Quét lại")
        self._btn_wake_small.setObjectName("PrimaryCapsule")
        self._btn_wake_small.setFixedHeight(24)
        self._btn_wake_small.setStyleSheet(
            "QPushButton { background-color: #0A84FF; color: #FFFFFF; border: none; "
            "border-radius: 12px; padding: 2px 14px; font-size: 11px; font-weight: 600; }"
            "QPushButton:hover { background-color: #2997FF; }"
        )
        self._btn_wake_small.clicked.connect(self._request_wake_scan)

        self._btn_pin_toggle = QPushButton("Mã PIN")
        self._btn_pin_toggle.setObjectName("MicroCapsule")
        self._btn_pin_toggle.setFixedHeight(22)
        self._btn_pin_toggle.clicked.connect(self._toggle_pin_drawer)

        slay.addWidget(self._btn_wake_small)
        slay.addWidget(self._btn_pin_toggle)
        self._scan_bar.hide()

        self._pin_box = QWidget(self)
        self._pin_box.setStyleSheet(
            """
            QLineEdit {
                background-color: rgba(255, 255, 255, 24);
                color: #F5F5F7;
                border: 1px solid rgba(255, 255, 255, 36);
                border-radius: 15px;
                padding: 4px 12px;
                font-family: "Segoe UI", sans-serif;
                font-size: 12px;
            }
            QLineEdit:focus {
                background-color: rgba(255, 255, 255, 32);
                border: 1px solid rgba(10, 132, 255, 210);
            }
            QPushButton {
                background-color: #0A84FF;
                color: #FFFFFF;
                border: none;
                border-radius: 15px;
                padding: 4px 15px;
                font-family: "Segoe UI", sans-serif;
                font-size: 11px;
                font-weight: 600;
            }
            QPushButton:hover {
                background-color: #2997FF;
            }
            """
        )
        play = QHBoxLayout(self._pin_box)
        play.setContentsMargins(0, 0, 0, 0)
        play.setSpacing(6)
        self._pin_input = QLineEdit()
        self._pin_input.setFixedHeight(30)
        self._pin_input.setEchoMode(QLineEdit.EchoMode.Password)
        self._pin_input.setPlaceholderText("Nhập mã PIN...")
        self._pin_input.returnPressed.connect(self._on_pin_submit)
        b_ok = QPushButton("Mở")
        b_ok.setFixedHeight(30)
        b_ok.clicked.connect(self._on_pin_submit)
        play.addWidget(self._pin_input, 1)
        play.addWidget(b_ok)
        self._pin_box.hide()

    # ------------------------------------------------------------------
    # Properties & Geometry
    # ------------------------------------------------------------------
    @property
    def is_locked(self) -> bool:
        return self._is_locked

    @property
    def is_standby(self) -> bool:
        return self._in_standby

    @property
    def state(self) -> IslandState:
        return self._state

    def _shake_dx(self) -> float:
        elapsed = time.perf_counter() - self._shake_started_at
        if elapsed < 0.0 or elapsed > 0.48:
            return 0.0
        return math.sin(elapsed * 46.0) * math.exp(-elapsed * 7.2) * 12.0

    def trigger_nope_shake(self) -> None:
        self._shake_started_at = time.perf_counter()
        self._ensure_anim_running()

    def _ensure_anim_running(self) -> None:
        if not self._anim_timer.isActive():
            self._last_tick_t = time.perf_counter()
            self._anim_timer.start(target_frame_interval_ms())

    def _position_top_center(self) -> None:
        scr = QApplication.primaryScreen()
        if scr is None:
            return
        geo = scr.geometry()
        x = geo.center().x() - self.CANVAS_W // 2 + self._x_offset
        y = geo.top() + self.TOP_MARGIN
        self.move(x, y)

    def _refresh_localized_backdrop(self) -> None:
        """Capture ONLY the small top-center strip behind the Island BEFORE showing it."""
        scr = QApplication.primaryScreen()
        if scr is None:
            return
        self._backdrop = capture_localized_glass_backdrop(
            scr, self.x(), self.y(), self.CANVAS_W, self.CANVAS_H
        )

    def _island_rect(self) -> QRectF:
        x = (self.CANVAS_W - self._cur_w) * 0.5 + self._shake_dx()
        return QRectF(x, self._cur_y, self._cur_w, self._cur_h)

    def _update_hit_mask(self) -> None:
        ir = self._island_rect().adjusted(-14.0, -5.0, 14.0, 16.0)
        if ir.bottom() <= 0 or self._cur_alpha <= 0.02:
            self.setMask(QRegion(0, 0, 1, 1))
            return
        r = min(self._cur_r + 6.0, ir.height() * 0.5, ir.width() * 0.5)
        path = continuous_squircle_path(ir, r)
        self.setMask(QRegion(path.toFillPolygon().toPolygon()))

    def _set_state(self, new_state: IslandState) -> None:
        was_hidden = not self.isVisible() or self._state == IslandState.HIDDEN
        self._state = new_state
        self._tgt_w, self._tgt_h, self._tgt_r = _STATE_DIMS[new_state]
        if new_state == IslandState.ALERT:
            est_w = max(len(self._alert_text) * 8.2, len(self._alert_sub) * 6.8) + 76.0
            self._tgt_w = max(332.0, min(float(self.CANVAS_W - 20), est_w))
        elif new_state == IslandState.VERIFIED:
            est_w = (len(self._verified_title) + len(self._verified_sub)) * 7.6 + 84.0
            self._tgt_w = max(284.0, min(float(self.CANVAS_W - 20), est_w))

        if new_state == IslandState.HIDDEN:
            self._spring = APPLE_SPRING_SMOOTH
            self._tgt_y = -48.0
            self._tgt_alpha = 0.0
            self._hover_target = 0.0
        else:
            self._spring = (
                APPLE_SPRING_BOUNCY if new_state == IslandState.VERIFIED else APPLE_SPRING_SNAPPY
            )
            self._tgt_y = 8.0
            self._tgt_alpha = 1.0
            if was_hidden:
                self._position_top_center()
                self._refresh_localized_backdrop()
                self._cur_y = -42.0
                self._cur_alpha = 0.0
                self.show()
            self.raise_()

        self._ensure_anim_running()
        self._sync_child_visibility()
        self._layout_children()
        self._update_hit_mask()
        self.update()

    def _sync_child_visibility(self) -> None:
        self._menu_bar.setVisible(self._state == IslandState.MENU)
        show_scan_bar = self._state in (
            IslandState.SCANNING,
            IslandState.SCANNING_PIN,
            IslandState.STANDBY,
        )
        self._scan_bar.setVisible(show_scan_bar)
        self._btn_wake_small.setVisible(self._state == IslandState.STANDBY)
        self._btn_pin_toggle.setText(
            "Đóng PIN" if self._state == IslandState.SCANNING_PIN else "Mã PIN"
        )
        self._pin_box.setVisible(self._state == IslandState.SCANNING_PIN)

    def _layout_children(self) -> None:
        ir = self._island_rect()
        cx = ir.center().x()
        if self._menu_bar.isVisible():
            w = min(int(ir.width() - 24), 448)
            self._menu_bar.setGeometry(int(cx - w / 2), int(ir.top() + 10), w, 28)

        if self._scan_bar.isVisible():
            if self._state == IslandState.STANDBY:
                w = 178
                self._scan_bar.setGeometry(int(cx - w / 2), int(ir.bottom() - 31), w, 24)
            elif self._state == IslandState.SCANNING:
                w = 78
                self._scan_bar.setGeometry(int(cx - w / 2), int(ir.bottom() - 31), w, 22)
            else:
                w = 90
                self._scan_bar.setGeometry(int(cx - w / 2), int(ir.top() + 129), w, 22)

        if self._pin_box.isVisible():
            w = 242
            self._pin_box.setGeometry(int(cx - w / 2), int(ir.top() + 158), w, 30)

    # ------------------------------------------------------------------
    # Public Lifecycle API (Zero Fullscreen Dimming!)
    # ------------------------------------------------------------------
    def sync_idle_visibility(self, flash_briefly: bool = False) -> None:
        if self._is_locked:
            return
        self._revert_timer.stop()
        if not self.config.use_dynamic_island:
            self._set_state(IslandState.HIDDEN)
            return
        if not self.config.island_auto_hide:
            self._set_state(IslandState.IDLE)
            return
        if flash_briefly:
            self._set_state(IslandState.IDLE)
            ms = max(1500, int(self.config.island_auto_hide_sec) * 1000)
            self._revert_timer.start(ms)
        else:
            self._set_state(IslandState.HIDDEN)

    def flash_unlocked_banner(self, text: str = "Đã mở khóa") -> None:
        """Show a sleek 165 FPS Apple Liquid Glass checkmark after Win+L (NO second scan!)."""
        if not self.config.use_dynamic_island or self._is_locked:
            return
        self._revert_timer.stop()
        if "•" in text:
            left, right = text.split("•", 1)
            self._verified_title = left.replace("✓", "").strip() or "Face ID"
            self._verified_sub = right.strip() or "Đã mở khóa"
        else:
            self._verified_title = "Face ID"
            self._verified_sub = text.strip() or "Đã mở khóa"
        self._verified_started_at = time.perf_counter()
        self._set_state(IslandState.VERIFIED)
        self._revert_timer.start(1450)

    def set_camera_power(self, is_on: bool) -> None:
        self._camera_on = is_on
        if self.isVisible():
            self.update()

    def engage(self, start_scan: bool = True) -> None:
        """Float pure Apple Liquid Glass Face ID Island — NEVER darkens the desktop!"""
        self._revert_timer.stop()
        self._is_locked = True
        self._pin_fail_count = 0
        self._pin_error_text = ""
        self._pin_input.clear()
        self._position_top_center()

        if start_scan:
            self.enter_scanning_ui()
        else:
            self.enter_standby_ui()
        self.raise_()
        self.activateWindow()

    def enter_scanning_ui(self) -> None:
        self._in_standby = False
        self._face_found = False
        self._is_owner = False
        self._liveness_progress = 0.0
        self._smooth_progress = 0.0
        self._status_text = "Face ID"
        self._set_state(IslandState.SCANNING)
        self.raise_()

    def enter_standby_ui(self) -> None:
        self._in_standby = True
        self._face_found = False
        self._is_owner = False
        self._liveness_progress = 0.0
        self._smooth_progress = 0.0
        self._status_text = "Camera đã tắt"
        self._set_state(IslandState.STANDBY)
        self.raise_()

    def show_attention_peek(self, active: bool = True, kept_awake: bool = False) -> None:
        if self._is_locked:
            return
        self._revert_timer.stop()
        if active:
            self._status_text = "Đang kiểm tra..."
            self._set_state(IslandState.ATTENTION)
        elif kept_awake:
            self._verified_title = "Face ID"
            self._verified_sub = "Đang sử dụng"
            self._verified_started_at = time.perf_counter()
            self._set_state(IslandState.VERIFIED)
            self._revert_timer.start(1250)
        else:
            self._collapse_to_rest()

    def _sync_guard_button_style(self) -> None:
        if self._privacy_guard_on:
            self._btn_menu_guard.setObjectName("ActiveGuardCapsule")
            self._btn_menu_guard.setText("Đang canh")
        else:
            self._btn_menu_guard.setObjectName("")
            self._btn_menu_guard.setText("Chống nhìn")
        self._btn_menu_guard.style().unpolish(self._btn_menu_guard)
        self._btn_menu_guard.style().polish(self._btn_menu_guard)

    def set_privacy_guard_active(self, active: bool, announce: bool = False) -> None:
        self._privacy_guard_on = bool(active)
        self._sync_guard_button_style()
        if announce and self.config.use_dynamic_island and not self._is_locked:
            self._revert_timer.stop()
            self._verified_title = "Chống nhìn trộm"
            self._verified_sub = "Đang bật" if active else "Đã tắt"
            self._verified_started_at = time.perf_counter()
            self._set_state(IslandState.VERIFIED)
            self._revert_timer.start(1450)

    def _sync_gestures_button_style(self) -> None:
        if self._gestures_on:
            self._btn_menu_gestures.setObjectName("ActiveGuardCapsule")
            self._btn_menu_gestures.setText("Cử chỉ: Bật")
        else:
            self._btn_menu_gestures.setObjectName("")
            self._btn_menu_gestures.setText("Cử chỉ")
        self._btn_menu_gestures.style().unpolish(self._btn_menu_gestures)
        self._btn_menu_gestures.style().polish(self._btn_menu_gestures)

    def set_smart_gestures_active(self, active: bool, announce: bool = False) -> None:
        self._gestures_on = bool(active)
        self._sync_gestures_button_style()
        if announce and self.config.use_dynamic_island and not self._is_locked:
            self.show_smart_toast(
                "Cử chỉ && Slide tay",
                "Đang bật (Vuốt Trái/Phải)" if active else "Đã tắt",
                duration_ms=1550,
            )

    def show_smart_toast(
        self,
        title: str,
        subtitle: str = "",
        *,
        is_warning: bool = False,
        duration_ms: int = 1600,
    ) -> None:
        """Show a sleek 165 FPS Liquid Glass toast for Slide Swipes, Media, or Eye Health."""
        if not self.config.use_dynamic_island or self._is_locked:
            return
        if self._state == IslandState.ALERT and not is_warning:
            # Never overwrite an active peeker alert with a minor gesture toast
            return
        self._revert_timer.stop()
        clean_title = title.replace("&&", "&")
        if is_warning:
            self._alert_text = clean_title
            self._alert_sub = subtitle
            self._set_state(IslandState.ALERT)
            self._revert_timer.start(max(1800, int(duration_ms)))
        else:
            self._verified_title = clean_title
            self._verified_sub = subtitle
            self._verified_started_at = time.perf_counter()
            self._set_state(IslandState.VERIFIED)
            self._revert_timer.start(max(1100, int(duration_ms)))

    def show_peeker_alert(self, reason: str, saved_photo: bool = False) -> None:
        """Pure floating Apple Liquid Glass shoulder-surfing alert (ZERO screen dimming!)."""
        if not self.config.use_dynamic_island or self._is_locked:
            return
        self._revert_timer.stop()
        self._alert_text = reason or "Có người nhìn trộm phía sau"
        self._alert_sub = "Đã lưu ảnh vào nhật ký" if saved_photo else "Cảnh báo nhìn trộm"
        self.trigger_nope_shake()
        self._set_state(IslandState.ALERT)

    def update_peeker_alert(self, reason: str) -> None:
        if self._state == IslandState.ALERT and not self._is_locked:
            self._alert_text = reason or self._alert_text
            self.update()

    def clear_peeker_alert(self) -> None:
        if self._state == IslandState.ALERT and not self._is_locked:
            self._revert_timer.stop()
            self._collapse_to_rest()

    def show_stranger_alert(self, pct: int) -> None:
        self.trigger_nope_shake()
        if self._is_locked:
            if self.config.escalate_to_windows_lock:
                self._status_text = "Đang khóa Windows..."
                self.update()
                QTimer.singleShot(600, lock_windows_workstation)
            return
        self._revert_timer.stop()
        self._alert_text = f"Người lạ ({pct}%)"
        self._alert_sub = "Đã chụp ảnh lưu nhật ký"
        self._set_state(IslandState.ALERT)
        self._revert_timer.start(2600)

    def celebrate_and_unlock(self, reason: str) -> None:
        self._is_locked = False
        self._in_standby = False
        self._verified_title = "Face ID"
        self._verified_sub = "Đã xác thực"
        self._verified_started_at = time.perf_counter()
        self._set_state(IslandState.VERIFIED)
        self._revert_timer.start(1300)
        self.unlocked.emit(reason)

    def disengage(self, reason: str = "") -> None:
        if not self._is_locked:
            return
        self.celebrate_and_unlock(reason or "Đã mở khóa")

    def feed_packet(self, pkt: BiometricPacket) -> None:
        """Consume biometric status silently — ZERO raw webcam pixels rendered!"""
        if not self._is_locked or self._in_standby:
            return
        self._face_found = pkt.analysis.face_found
        self._is_owner = pkt.analysis.is_owner and not pkt.analysis.spoof_suspected
        self._liveness_progress = pkt.liveness_progress
        self._scan_rem = pkt.scan_remaining_sec

        raw = pkt.liveness_text or ""
        if pkt.analysis.spoof_suspected or "giả" in raw:
            self._status_text = "Từ chối video/ảnh giả"
        elif "TRÁI" in raw:
            self._status_text = "Xoay rõ sang trái"
        elif "PHẢI" in raw:
            self._status_text = "Xoay rõ sang phải"
        elif "THÊM 1 LẦN" in raw:
            self._status_text = "Nháy thêm 1 lần"
        elif "2 LẦN" in raw:
            self._status_text = "Nháy mắt 2 lần"
        elif "NHÁY MẮT" in raw or "Nháy mắt" in raw:
            self._status_text = "Nháy mắt nhẹ"
        elif "nhiều khuôn mặt" in raw:
            self._status_text = "Chỉ 1 người"
        elif pkt.analysis.face_found and not pkt.analysis.is_owner:
            self._status_text = "Không khớp"
        elif pkt.analysis.face_found and pkt.analysis.is_owner:
            if pkt.analysis.low_light_enhanced and pkt.analysis.brightness < 55.0:
                self._status_text = f"Bù sáng • {pkt.analysis.confidence_pct}%"
            elif pkt.analysis.blur_compensated and pkt.analysis.sharpness < 26.0:
                self._status_text = f"Khử mờ • {pkt.analysis.confidence_pct}%"
            else:
                self._status_text = f"Xác thực {pkt.analysis.confidence_pct}%"
        else:
            self._status_text = "Face ID"

        now = time.perf_counter()
        if pkt.analysis.face_found and (not pkt.analysis.is_owner or pkt.analysis.spoof_suspected):
            if now - self._last_stranger_shake_at > 2.2:
                self._last_stranger_shake_at = now
                self.trigger_nope_shake()
        self.update()

    # ------------------------------------------------------------------
    # Top-Center Edge Peek + Strict Auto-Hide
    # ------------------------------------------------------------------
    def _poll_top_edge_peek(self) -> None:
        if not self.config.use_dynamic_island or self._is_locked:
            self._edge_hover_since = None
            return
        scr = QApplication.primaryScreen()
        if scr is None:
            return
        geo = scr.geometry()
        pos = QCursor.pos()
        center_x = geo.center().x() + self._x_offset

        in_top_bezel = abs(pos.x() - center_x) <= 135 and geo.top() <= pos.y() <= geo.top() + 4
        if self._state == IslandState.HIDDEN:
            if in_top_bezel:
                now = time.perf_counter()
                if self._edge_hover_since is None:
                    self._edge_hover_since = now
                elif now - self._edge_hover_since >= 0.06:
                    self._edge_hover_since = None
                    self._set_state(IslandState.MENU)
                    self._revert_timer.start(max(1800, int(self.config.island_auto_hide_sec) * 1000))
            else:
                self._edge_hover_since = None
        elif self._state in (IslandState.MENU, IslandState.IDLE) and self.config.island_auto_hide:
            inside = self.geometry().contains(pos) and self._island_rect().adjusted(-14, -10, 14, 18).contains(
                QPointF(pos.x() - self.x(), pos.y() - self.y())
            )
            if inside:
                self._revert_timer.start(max(1800, int(self.config.island_auto_hide_sec) * 1000))
            elif not self._revert_timer.isActive():
                self._revert_timer.start(max(1800, int(self.config.island_auto_hide_sec) * 1000))

    def _collapse_to_rest(self) -> None:
        if self._is_locked:
            return
        if not self.config.island_auto_hide and self.config.use_dynamic_island:
            self._set_state(IslandState.IDLE)
        else:
            self._set_state(IslandState.HIDDEN)

    def _on_transient_done(self) -> None:
        if not self._is_locked:
            self._collapse_to_rest()

    def _on_menu_lock(self) -> None:
        self._revert_timer.stop()
        self.lock_requested.emit()

    def _on_menu_privacy_guard(self) -> None:
        self._revert_timer.stop()
        self.privacy_guard_toggle_requested.emit()

    def _on_menu_gestures(self) -> None:
        self._revert_timer.stop()
        self.gestures_toggle_requested.emit()

    def _on_menu_settings(self) -> None:
        self._revert_timer.stop()
        self._collapse_to_rest()
        self.open_settings_requested.emit()

    def _on_menu_collapse(self) -> None:
        self._revert_timer.stop()
        self._set_state(IslandState.HIDDEN)

    def _request_wake_scan(self) -> None:
        if not self._is_locked or not self._in_standby:
            return
        self.enter_scanning_ui()
        self.wake_scan_requested.emit()

    def _toggle_pin_drawer(self) -> None:
        if self._state == IslandState.SCANNING_PIN:
            self._set_state(IslandState.STANDBY if self._in_standby else IslandState.SCANNING)
        else:
            self._pin_error_text = ""
            self._set_state(IslandState.SCANNING_PIN)
            self._pin_input.setFocus()

    def _on_pin_submit(self) -> None:
        now = time.monotonic()
        if now < self._pin_cooldown_until:
            rem = int(math.ceil(self._pin_cooldown_until - now))
            self._pin_error_text = f"Thử lại sau {rem}s"
            self.trigger_nope_shake()
            self.update()
            return
        if not self.config.has_pin:
            self._pin_error_text = "Chưa thiết lập mã PIN"
            self.trigger_nope_shake()
            self.update()
            return
        if self.config.check_pin(self._pin_input.text()):
            self._pin_input.clear()
            self._pin_error_text = ""
            self.celebrate_and_unlock("Đã mở khóa bằng mã PIN")
        else:
            self._pin_fail_count += 1
            self._pin_input.clear()
            self.trigger_nope_shake()
            if self._pin_fail_count >= 3:
                self._pin_cooldown_until = now + 20.0
                self._pin_fail_count = 0
                if self.config.escalate_to_windows_lock:
                    self._pin_error_text = "Sai 3 lần — Đang khóa Windows"
                    QTimer.singleShot(550, lock_windows_workstation)
                else:
                    self._pin_error_text = "Sai 3 lần — Tạm khóa 20s"
            else:
                self._pin_error_text = f"Sai mã PIN ({self._pin_fail_count}/3)"
            self.update()

    # ------------------------------------------------------------------
    # True 165 FPS Apple Gen-3 Spring Physics Loop
    # ------------------------------------------------------------------
    def _tick(self) -> None:
        now = time.perf_counter()
        dt = max(0.001, min(0.025, now - self._last_tick_t))
        self._last_tick_t = now

        old = (self._cur_w, self._cur_h, self._cur_r, self._cur_y)
        self._cur_w, self._vel_w = step_apple_spring(self._cur_w, self._vel_w, self._tgt_w, dt, self._spring)
        self._cur_h, self._vel_h = step_apple_spring(self._cur_h, self._vel_h, self._tgt_h, dt, self._spring)
        self._cur_r, self._vel_r = step_apple_spring(self._cur_r, self._vel_r, self._tgt_r, dt, self._spring)
        self._cur_y, self._vel_y = step_apple_spring(self._cur_y, self._vel_y, self._tgt_y, dt, self._spring)

        # Framerate-independent exponential smoothing (alpha, progress, hover lensing)
        alpha_k = 1.0 - math.exp(-16.5 * dt)
        self._cur_alpha += (self._tgt_alpha - self._cur_alpha) * alpha_k
        if abs(self._tgt_alpha - self._cur_alpha) < 0.012:
            self._cur_alpha = self._tgt_alpha

        prog_k = 1.0 - math.exp(-14.0 * dt)
        self._smooth_progress += (self._liveness_progress - self._smooth_progress) * prog_k

        hover_k = 1.0 - math.exp(-12.0 * dt)
        self._hover_strength += (self._hover_target - self._hover_strength) * hover_k

        shaking = abs(self._shake_dx()) > 0.12
        moving = (
            shaking
            or abs(self._cur_w - old[0]) > 0.04
            or abs(self._cur_h - old[1]) > 0.04
            or abs(self._cur_r - old[2]) > 0.04
            or abs(self._cur_y - old[3]) > 0.04
        )
        if moving:
            self._layout_children()
            self._update_hit_mask()

        if self._state == IslandState.HIDDEN and self._cur_alpha <= 0.02 and self._cur_y <= -36.0:
            self.hide()
            self._backdrop = None
            self._anim_timer.stop()
            return

        deg_per_sec = (
            260.0
            if self._state in (IslandState.SCANNING, IslandState.SCANNING_PIN, IslandState.ATTENTION)
            else 95.0
        )
        self._phase = (self._phase + deg_per_sec * dt) % 360.0
        if self.isVisible():
            self.update()

    # ------------------------------------------------------------------
    # Mouse & Keyboard Interaction (Interactive Lensing)
    # ------------------------------------------------------------------
    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hover_target = 0.0
        super().leaveEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        pt = event.position()
        ir = self._island_rect()
        if not ir.contains(pt):
            if self._state == IslandState.MENU:
                self._collapse_to_rest()
            event.ignore()
            return

        if event.button() == Qt.MouseButton.LeftButton:
            if self._state == IslandState.IDLE:
                self._set_state(IslandState.MENU)
                self._revert_timer.start(max(2200, int(self.config.island_auto_hide_sec) * 1000))
            elif self._state == IslandState.STANDBY:
                self._request_wake_scan()
            else:
                self._drag_origin_x = int(event.globalPosition().x())
                self._drag_start_offset = self._x_offset
            event.accept()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        pt = event.position()
        if self._island_rect().contains(pt):
            self._hover_pos = pt
            self._hover_target = 1.0
        else:
            self._hover_target = 0.0

        if self._drag_origin_x is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            dx = int(event.globalPosition().x()) - self._drag_origin_x
            self._x_offset = max(-520, min(520, self._drag_start_offset + dx))
            self._position_top_center()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._drag_origin_x is not None:
            self._drag_origin_x = None
            # Refresh localized glass refraction cleanly after dragging to a new spot
            self.hide()
            self._refresh_localized_backdrop()
            self.show()
            self.raise_()
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._island_rect().contains(event.position()):
            if self._x_offset != 0:
                self._x_offset = 0
                self._position_top_center()
                self.hide()
                self._refresh_localized_backdrop()
                self.show()
                self.raise_()
            elif not self._is_locked:
                self.open_settings_requested.emit()
            event.accept()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if self._state == IslandState.STANDBY and event.key() == Qt.Key.Key_Space:
            self._request_wake_scan()
            event.accept()
            return
        if self._is_locked and event.key() == Qt.Key.Key_Escape:
            # Allow Esc to dismiss floating manual preview lock cleanly when unlocked via Win+L
            event.accept()
            return
        super().keyPressEvent(event)

    # ------------------------------------------------------------------
    # Apple Liquid Glass Content Rendering
    # ------------------------------------------------------------------
    def paintEvent(self, event) -> None:  # noqa: N802
        if self._cur_alpha <= 0.01:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        p.setOpacity(max(0.0, min(1.0, self._cur_alpha)))

        ir = self._island_rect()
        rad = min(self._cur_r, ir.height() * 0.5, ir.width() * 0.5)

        is_denied = (
            self._state == IslandState.ALERT
            or (time.perf_counter() - self._shake_started_at < 0.48)
            or (
                self._state in (IslandState.SCANNING, IslandState.SCANNING_PIN)
                and self._face_found
                and not self._is_owner
            )
        )
        is_verified = self._state == IslandState.VERIFIED or (
            self._state in (IslandState.SCANNING, IslandState.SCANNING_PIN)
            and self._face_found
            and self._is_owner
        )

        # WWDC25 Rule: Tint ONLY primary semantic state (green/red) — default is pure clear Liquid Glass!
        accent_tint: QColor | None = None
        if is_denied:
            accent_tint = AppleColors.SYSTEM_RED
        elif is_verified:
            accent_tint = AppleColors.SYSTEM_GREEN

        inner_clip = draw_liquid_glass_surface(
            p=p,
            ir=ir,
            rad=rad,
            backdrop=self._backdrop,
            canvas_size=(self.CANVAS_W, self.CANVAS_H),
            accent_tint=accent_tint,
            hover_pos=self._hover_pos,
            hover_strength=self._hover_strength,
        )
        p.setClipPath(inner_clip)

        if self._state == IslandState.IDLE:
            self._paint_idle(p, ir)
        elif self._state == IslandState.STANDBY:
            self._paint_standby(p, ir)
        elif self._state in (IslandState.SCANNING, IslandState.SCANNING_PIN):
            self._paint_stealth_scanning(p, ir)
        elif self._state == IslandState.VERIFIED:
            self._paint_verified(p, ir)
        elif self._state == IslandState.ATTENTION:
            self._paint_attention(p, ir)
        elif self._state == IslandState.ALERT:
            self._paint_alert(p, ir)

        p.end()

    def _paint_idle(self, p: QPainter, ir: QRectF) -> None:
        cy = ir.center().y()
        glyph_col = AppleColors.SYSTEM_BLUE if self._camera_on else AppleColors.LABEL_PRIMARY
        draw_sf_faceid(p, ir.left() + 22.0, cy, 7.6, glyph_col, kinetic=False)

        p.setFont(apple_font(9.2, QFont.Weight.DemiBold, tracking=0.1))
        p.setPen(AppleColors.LABEL_PRIMARY)
        p.drawText(
            QRectF(ir.left() + 38.0, ir.top(), 82.0, ir.height()),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            "Face ID",
        )
        p.setFont(apple_font(9.2, QFont.Weight.Medium))
        p.setPen(AppleColors.LABEL_SECONDARY)
        p.drawText(
            QRectF(ir.right() - 56.0, ir.top(), 42.0, ir.height()),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
            datetime.now().strftime("%H:%M"),
        )

    def _paint_standby(self, p: QPainter, ir: QRectF) -> None:
        pulse = 0.68 + 0.32 * math.sin(math.radians(self._phase * 1.4))
        col = QColor(245, 245, 247, int(145 * pulse + 90))
        draw_sf_faceid(p, ir.left() + 28.0, ir.top() + 23.0, 9.0, col, kinetic=False)

        p.setFont(apple_font(9.5, QFont.Weight.DemiBold, tracking=0.08))
        p.setPen(AppleColors.LABEL_PRIMARY)
        p.drawText(
            QRectF(ir.left() + 46.0, ir.top() + 9.0, ir.width() - 60.0, 17.0),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            f"Face ID • {self.config.owner_name}",
        )
        p.setFont(apple_font(8.2, QFont.Weight.Normal, tracking=0.1))
        p.setPen(AppleColors.LABEL_SECONDARY)
        p.drawText(
            QRectF(ir.left() + 46.0, ir.top() + 25.0, ir.width() - 60.0, 15.0),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            "Camera đã tắt • Chạm để quét lại",
        )

    def _paint_stealth_scanning(self, p: QPainter, ir: QRectF) -> None:
        """Minimalist iPhone 16 Pro Liquid Glass Face ID Squircle — refined, ZERO clutter."""
        cx = ir.center().x()
        glyph_cy = ir.top() + 62.0
        ring_r = 39.0

        # Hairline glass track ring
        p.setPen(QPen(AppleColors.FILL_TRACK, 2.4))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QPointF(cx, glyph_cy), ring_r, ring_r)

        # Ultra-refined Apple progress / searching arc (NO garish purple/magenta neon!)
        arc_rect = QRectF(cx - ring_r, glyph_cy - ring_r, ring_r * 2.0, ring_r * 2.0)
        if not self._face_found:
            cg = QConicalGradient(QPointF(cx, glyph_cy), -self._phase * 1.25)
            cg.setColorAt(0.00, QColor(245, 245, 247, 235))
            cg.setColorAt(0.28, QColor(10, 132, 255, 195))
            cg.setColorAt(0.58, QColor(255, 255, 255, 0))
            cg.setColorAt(1.00, QColor(245, 245, 247, 235))
            p.setPen(QPen(cg, 2.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawArc(arc_rect, int(-self._phase * 16), 135 * 16)
            glyph_col = AppleColors.LABEL_PRIMARY
        elif not self._is_owner:
            p.setPen(QPen(AppleColors.SYSTEM_RED, 3.0))
            p.drawEllipse(QPointF(cx, glyph_cy), ring_r, ring_r)
            glyph_col = AppleColors.SYSTEM_RED
        else:
            p.setPen(QPen(AppleColors.SYSTEM_GREEN, 3.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            span = int(-round(max(0.10, self._smooth_progress) * 360.0 * 16))
            p.drawArc(arc_rect, 90 * 16, span)
            glyph_col = AppleColors.SYSTEM_GREEN

        # Crisp Apple SF-Symbol Face ID glyph
        draw_sf_faceid(p, cx, glyph_cy, 20.5, glyph_col, phase=self._phase, kinetic=True)

        # Clean Apple optical caption
        st_col = (
            AppleColors.SYSTEM_GREEN
            if (self._face_found and self._is_owner)
            else (AppleColors.SYSTEM_RED if (self._face_found and not self._is_owner) else AppleColors.LABEL_SECONDARY)
        )
        p.setFont(apple_font(9.2, QFont.Weight.Medium, tracking=0.12))
        p.setPen(st_col)
        p.drawText(
            QRectF(ir.left() + 12.0, ir.top() + 107.0, ir.width() - 24.0, 20.0),
            Qt.AlignmentFlag.AlignCenter,
            self._status_text,
        )

        if self._state == IslandState.SCANNING_PIN and self._pin_error_text:
            p.setFont(apple_font(8.2, QFont.Weight.DemiBold, tracking=0.1))
            p.setPen(AppleColors.SYSTEM_RED)
            p.drawText(
                QRectF(ir.left() + 14.0, ir.top() + 191.0, ir.width() - 28.0, 17.0),
                Qt.AlignmentFlag.AlignCenter,
                self._pin_error_text,
            )

    def _paint_verified(self, p: QPainter, ir: QRectF) -> None:
        cy = ir.center().y()
        cx = ir.left() + 25.0
        elapsed = max(0.0, time.perf_counter() - self._verified_started_at)
        draw_sf_checkmark_badge(p, cx, cy, 11.5, elapsed)

        p.setFont(apple_font(9.5, QFont.Weight.DemiBold, tracking=0.08))
        p.setPen(AppleColors.LABEL_PRIMARY)
        title_w = p.fontMetrics().horizontalAdvance(self._verified_title)
        p.drawText(
            QRectF(ir.left() + 45.0, ir.top(), title_w + 8.0, ir.height()),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            self._verified_title,
        )

        p.setFont(apple_font(9.2, QFont.Weight.Normal, tracking=0.05))
        p.setPen(AppleColors.LABEL_SECONDARY)
        sub_w = max(40.0, ir.width() - (60.0 + title_w))
        sub_txt = p.fontMetrics().elidedText(f"•  {self._verified_sub}", Qt.TextElideMode.ElideRight, int(sub_w))
        p.drawText(
            QRectF(ir.left() + 45.0 + title_w + 7.0, ir.top(), sub_w, ir.height()),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            sub_txt,
        )

    def _paint_attention(self, p: QPainter, ir: QRectF) -> None:
        cy = ir.center().y()
        draw_sf_faceid(p, ir.left() + 24.0, cy, 8.6, AppleColors.SYSTEM_BLUE, phase=self._phase, kinetic=True)
        p.setFont(apple_font(9.2, QFont.Weight.Medium, tracking=0.1))
        p.setPen(AppleColors.LABEL_PRIMARY)
        p.drawText(
            QRectF(ir.left() + 42.0, ir.top(), ir.width() - 54.0, ir.height()),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            self._status_text,
        )

    def _paint_alert(self, p: QPainter, ir: QRectF) -> None:
        cy = ir.center().y()
        draw_sf_alert_badge(p, ir.left() + 26.0, cy, 11.5)
        if self._alert_sub:
            txt_w = max(60.0, ir.width() - 60.0)
            p.setFont(apple_font(9.4, QFont.Weight.DemiBold, tracking=0.06))
            p.setPen(AppleColors.LABEL_PRIMARY)
            t1 = p.fontMetrics().elidedText(self._alert_text, Qt.TextElideMode.ElideRight, int(txt_w))
            p.drawText(
                QRectF(ir.left() + 47.0, ir.top() + 9.0, txt_w, 19.0),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                t1,
            )
            p.setFont(apple_font(8.3, QFont.Weight.Normal, tracking=0.06))
            p.setPen(AppleColors.LABEL_SECONDARY)
            t2 = p.fontMetrics().elidedText(self._alert_sub, Qt.TextElideMode.ElideRight, int(txt_w))
            p.drawText(
                QRectF(ir.left() + 47.0, ir.top() + 29.0, txt_w, 17.0),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                t2,
            )
        else:
            p.setFont(apple_font(9.2, QFont.Weight.DemiBold, tracking=0.08))
            p.setPen(AppleColors.LABEL_PRIMARY)
            p.drawText(
                QRectF(ir.left() + 47.0, ir.top() + 6.0, ir.width() - 59.0, ir.height() - 12.0),
                Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextWordWrap,
                self._alert_text,
            )
