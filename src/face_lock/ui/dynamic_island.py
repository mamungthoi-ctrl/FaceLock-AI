"""165 FPS Crystal Liquid Glass Dynamic Island for FaceLock AI (inspired by DynamicRust / iOS 26).

Combines authentic luminous translucent Liquid Glass rendering (4 presets: Liquid, Crystal,
Frosted, Smoked + adaptive Album-Art ambient glow + razor-sharp specular rim + interactive
cursor hover lensing) with full FaceLock AI biometric controls AND DynamicRust desktop
superpowers:
  - Universal WinRT SMTC Media Player (Spotify, YouTube/Chrome, Edge, Apple Music, VLC)
    with rounded Album Art, interactive drag-to-seek timeline, live 4-bar EQ & Volume Slider
  - Native Live Synced Lyrics (LRCLIB + disk cache) in both compact pill & 3-line expanded stage
  - Master Volume Scroll-Wheel Flyout (CoreAudio COM 0ms latency)
  - FaceLock AI Hub (1-click Face ID Scan, Privacy Display, Hand Gestures, Settings)
  - Focus Pomodoro Timer (5 / 15 / 25 / 45 min presets + countdown in compact pill)
  - Drag & Drop File Shelf (drop files onto Island, click to open, drag back out to any app)
  - Live System Monitor (CPU %, RAM %, Battery %) + iOS Camera (green) & Mic (orange) Privacy Dots
  - Fullscreen Auto-Hide, Ghost Mode (WDA_EXCLUDEFROMCAPTURE), Auto-Hide Top Edge Lip &
    Magnetic Auto-Snap drag (hold Shift to bypass)
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
import math
import os
from pathlib import Path
import time
import winsound

from PySide6.QtCore import QMimeData, QPointF, QRectF, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QColor,
    QConicalGradient,
    QCursor,
    QDrag,
    QDragEnterEvent,
    QDropEvent,
    QFont,
    QImage,
    QKeyEvent,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRegion,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLineEdit,
    QPushButton,
    QWidget,
)

from ..config import FaceLockConfig
from ..island_services import (
    IslandServicesWorker,
    MediaSnapshot,
    SystemTelemetry,
    lookup_active_lyrics,
)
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
    draw_sf_symbol,
    ensure_window_topmost,
    get_monitor_refresh_hz,
    is_foreground_fullscreen,
    set_window_ghost_mode,
    step_apple_spring,
    target_frame_interval_ms,
)


class IslandState(str, Enum):
    HIDDEN = "hidden"
    IDLE = "idle"
    MENU = "menu"
    VOLUME_HUD = "volume_hud"
    SCANNING = "scanning"
    SCANNING_PIN = "scanning_pin"
    STANDBY = "standby"
    ATTENTION = "attention"
    VERIFIED = "verified"
    ALERT = "alert"


# Authentic iPhone 16 Pro / DynamicRust Liquid Glass proportions (width, height, radius)
_STATE_DIMS: dict[IslandState, tuple[float, float, float]] = {
    IslandState.HIDDEN: (110.0, 14.0, 7.0),
    IslandState.IDLE: (172.0, 36.0, 18.0),
    IslandState.MENU: (456.0, 152.0, 26.0),
    IslandState.VOLUME_HUD: (264.0, 42.0, 21.0),
    IslandState.SCANNING: (168.0, 168.0, 36.0),
    IslandState.SCANNING_PIN: (294.0, 214.0, 32.0),
    IslandState.STANDBY: (286.0, 74.0, 28.0),
    IslandState.ATTENTION: (242.0, 40.0, 20.0),
    IslandState.VERIFIED: (288.0, 46.0, 23.0),
    IslandState.ALERT: (342.0, 56.0, 28.0),
}


def _fmt_mmss(sec: float) -> str:
    s = max(0, int(round(sec)))
    return f"{s // 60}:{s % 60:02d}"


class DynamicIslandWindow(QWidget):
    """Floating 165 FPS Crystal Liquid Glass Dynamic Island (FaceLock AI + DynamicRust Engine)."""

    unlocked = Signal(str)
    wake_scan_requested = Signal()
    lock_requested = Signal()
    privacy_guard_toggle_requested = Signal()
    gestures_toggle_requested = Signal()
    open_settings_requested = Signal()
    hide_requested = Signal()
    position_saved = Signal(int)

    CANVAS_W = 540
    CANVAS_H = 272
    TOP_MARGIN = 0

    def __init__(self, config: FaceLockConfig, parent=None) -> None:
        super().__init__(parent)
        self.config = config
        self._state: IslandState = IslandState.HIDDEN
        self._page: str = "facelock"  # "media" | "facelock" | "timer" | "shelf" | "sysmon"
        self._show_lyrics_stage: bool = False
        self._is_locked: bool = False
        self._in_standby: bool = False
        self._fullscreen_suppressed: bool = False

        # Transient toast / alert state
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

        # Media, Synced Lyrics, Volume & System Telemetry state
        self._media = MediaSnapshot()
        self._art_pixmap: QPixmap | None = None
        self._art_key: str = ""
        self._lyrics_key: str = ""
        self._lyrics_lines: list[tuple[float, str]] = []
        self._volume_level: float = 0.5
        self._volume_muted: bool = False
        self._telemetry = SystemTelemetry()

        # Focus Pomodoro Timer state
        self._timer_total_sec: float = 25 * 60.0
        self._timer_rem_sec: float = 25 * 60.0
        self._timer_running: bool = False
        self._timer_last_t: float = time.monotonic()

        # Drag & Drop File Shelf state (stores local file Paths)
        self._shelf_files: list[Path] = []
        self._shelf_drag_start_pos: QPointF | None = None
        self._shelf_drag_file: Path | None = None

        # Pure QPainter interactive hit zones (zero opaque Qt widget boxes over Liquid Glass!)
        self._hit_rects: dict[str, QRectF] = {}
        self._hovered_id: str = ""
        self._scrubbing_seek: bool = False
        self._scrubbing_vol: bool = False
        self._scrub_seek_frac: float = 0.0
        self._hover_open_since: float | None = None
        self._hover_leave_since: float | None = None

        # Stealth scan state
        self._face_found: bool = False
        self._is_owner: bool = False
        self._liveness_progress: float = 0.0
        self._smooth_progress: float = 0.0
        self._phase: float = 0.0

        # Interactive Liquid Glass hover lensing + live desktop refraction
        self._hover_pos: QPointF | None = None
        self._hover_strength: float = 0.0
        self._hover_target: float = 0.0
        self._backdrop: QPixmap | None = None
        self._last_backdrop_ts: float = 0.0

        # Horizontal "Nope" shake
        self._shake_started_at: float = -10.0
        self._last_stranger_shake_at: float = -10.0

        # PIN security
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

        # Position & Magnetic Drag
        self._edge_hover_since: float | None = None
        self._x_offset: int = int(getattr(config, "island_pos_x", 0) or 0)
        self._drag_origin_x: int | None = None
        self._drag_start_offset: int = 0
        self._did_drag_move: bool = False

        self.setWindowTitle("FaceLock Liquid Glass Dynamic Island")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedSize(self.CANVAS_W, self.CANVAS_H)
        self.setMouseTracking(True)
        self.setAcceptDrops(True)

        self._build_lock_controls()
        self._position_top_center()
        self._update_hit_mask()

        self._revert_timer = QTimer(self)
        self._revert_timer.setSingleShot(True)
        self._revert_timer.timeout.connect(self._on_transient_done)

        # True 165 FPS+ PreciseTimer (demand-driven: stops completely when hidden!)
        self._anim_timer = QTimer(self)
        self._anim_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._anim_timer.timeout.connect(self._tick)

        # Lightweight cursor edge-peek + hover-expand + fullscreen auto-hide poller
        self._edge_timer = QTimer(self)
        self._edge_timer.timeout.connect(self._poll_cursor_and_fullscreen)
        self._edge_timer.start(40)
        self._last_fs_check_ts: float = 0.0
        self._last_topmost_ts: float = 0.0

        # Background WinRT SMTC Media + Synced Lyrics + CoreAudio Volume + Telemetry worker
        self._services = IslandServicesWorker(self.config, parent=self)
        self._services.media_updated.connect(self._on_media_updated)
        self._services.lyrics_updated.connect(self._on_lyrics_updated)
        self._services.volume_changed.connect(self._on_volume_changed)
        self._services.telemetry_updated.connect(self._on_telemetry_updated)
        self._services.start()

    # ------------------------------------------------------------------
    # Lock-Screen PIN & Wake Controls (only shown during Face ID Lock!)
    # ------------------------------------------------------------------
    def _build_lock_controls(self) -> None:
        capsule_style = """
            QPushButton {
                background-color: rgba(255, 255, 255, 28);
                color: #F5F5F7;
                border: 1px solid rgba(255, 255, 255, 36);
                border-radius: 12px;
                padding: 2px 13px;
                font-family: "Segoe UI", sans-serif;
                font-size: 11px;
                font-weight: 600;
            }
            QPushButton:hover { background-color: rgba(255, 255, 255, 48); }
            QPushButton#PrimaryCapsule {
                background-color: #0A84FF;
                border: none;
                color: #FFFFFF;
            }
            QPushButton#PrimaryCapsule:hover { background-color: #2997FF; }
            QPushButton#MicroCapsule {
                background-color: rgba(255, 255, 255, 24);
                color: rgba(245, 245, 247, 228);
                border: none;
                border-radius: 11px;
                padding: 2px 12px;
                font-size: 10.5px;
                font-weight: 600;
            }
            QPushButton#MicroCapsule:hover {
                background-color: rgba(255, 255, 255, 46);
                color: #FFFFFF;
            }
        """

        self._scan_bar = QWidget(self)
        self._scan_bar.setStyleSheet(capsule_style)
        slay = QHBoxLayout(self._scan_bar)
        slay.setContentsMargins(0, 0, 0, 0)
        slay.setSpacing(6)

        self._btn_wake_small = QPushButton("Quét lại")
        self._btn_wake_small.setObjectName("PrimaryCapsule")
        self._btn_wake_small.setFixedHeight(24)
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
                background-color: rgba(255, 255, 255, 26);
                color: #F5F5F7;
                border: 1px solid rgba(255, 255, 255, 44);
                border-radius: 15px;
                padding: 4px 12px;
                font-family: "Segoe UI", sans-serif;
                font-size: 12px;
            }
            QLineEdit:focus {
                background-color: rgba(255, 255, 255, 36);
                border: 1px solid rgba(10, 132, 255, 220);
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
            QPushButton:hover { background-color: #2997FF; }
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
    # Service Callbacks (WinRT SMTC, Lyrics, Volume, System Telemetry)
    # ------------------------------------------------------------------
    def _on_media_updated(self, snap: MediaSnapshot) -> None:
        was_playing = self._media.has_media and self._media.is_playing
        self._media = snap
        if snap.has_media and snap.track_key != self._art_key:
            self._art_key = snap.track_key
            if snap.artwork is not None and not snap.artwork.isNull():
                self._art_pixmap = QPixmap.fromImage(snap.artwork)
            else:
                self._art_pixmap = None
            if self._lyrics_key != snap.track_key:
                self._lyrics_lines = []
        elif not snap.has_media:
            self._art_key = ""
            self._art_pixmap = None
            self._lyrics_lines = []
            self._lyrics_key = ""

        # Auto-wake & keep compact pill visible whenever music is playing!
        if snap.has_media and snap.is_playing:
            if not was_playing and self._page == "facelock":
                self._page = "media"
            if (
                self.config.use_dynamic_island
                and self.config.island_media_enabled
                and not self._is_locked
                and not self._fullscreen_suppressed
            ):
                if self._state == IslandState.HIDDEN:
                    self._revert_timer.stop()
                    self._set_state(IslandState.IDLE)
                elif self._state == IslandState.IDLE:
                    self._revert_timer.stop()

        if self._state == IslandState.IDLE:
            self._recompute_dynamic_dims()
            self._ensure_anim_running()
        elif self.isVisible():
            self.update()

    def _on_lyrics_updated(self, track_key: str, lines: list[tuple[float, str]]) -> None:
        self._lyrics_key = track_key
        if track_key == self._media.track_key:
            self._lyrics_lines = list(lines or [])
            if self._state in (IslandState.IDLE, IslandState.MENU):
                self._recompute_dynamic_dims()
                self._ensure_anim_running()

    def _on_volume_changed(self, level: float, is_muted: bool, from_os_key: bool) -> None:
        self._volume_level = max(0.0, min(1.0, float(level)))
        self._volume_muted = bool(is_muted)
        if (
            from_os_key
            and self.config.use_dynamic_island
            and self.config.island_scroll_volume
            and not self._is_locked
            and not self._fullscreen_suppressed
            and self._state not in (IslandState.MENU, IslandState.ALERT)
        ):
            self._revert_timer.stop()
            self._set_state(IslandState.VOLUME_HUD)
            self._revert_timer.start(1450)
        elif self.isVisible():
            self.update()

    def _on_telemetry_updated(self, tel: SystemTelemetry) -> None:
        self._telemetry = tel
        if self.isVisible() and self._state in (IslandState.IDLE, IslandState.MENU):
            if self._state == IslandState.IDLE:
                self._recompute_dynamic_dims()
            self.update()

    # ------------------------------------------------------------------
    # Properties, Live Settings Sync & Geometry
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

    def _has_live_activity(self) -> bool:
        """True while music is playing, Focus Timer is counting, or Camera/Privacy Guard is active."""
        return bool(
            (self.config.island_media_enabled and self._media.has_media and self._media.is_playing)
            or self._timer_running
            or self._camera_on
            or self._privacy_guard_on
        )

    def apply_visual_settings(self, flash_preview: bool = False) -> None:
        """Immediately apply Liquid Glass preset, opacity, Ghost Mode, and layout changes."""
        if self.isVisible():
            set_window_ghost_mode(int(self.winId()), bool(self.config.island_ghost_mode))
            self._refresh_localized_backdrop(force=True, allow_hide=True)
            ensure_window_topmost(int(self.winId()), no_activate=(self._state != IslandState.SCANNING_PIN))
        self._recompute_dynamic_dims()
        if flash_preview and self.config.use_dynamic_island and not self._is_locked:
            if self._state == IslandState.HIDDEN:
                self._set_state(IslandState.IDLE)
        self.update()

    def reset_position(self) -> None:
        self._x_offset = 0
        self.config.island_pos_x = 0
        self._position_top_center()
        if self.isVisible():
            self._refresh_localized_backdrop(force=True, allow_hide=True)
            ensure_window_topmost(int(self.winId()), no_activate=(self._state != IslandState.SCANNING_PIN))
            self.update()
        self.position_saved.emit(0)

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

    def _refresh_localized_backdrop(self, force: bool = False, allow_hide: bool = False) -> None:
        """Capture blurred desktop refraction behind the Island WITHOUT flickering visible windows!"""
        now = time.monotonic()
        if not force and (now - self._last_backdrop_ts) < 0.85:
            return
        scr = QApplication.primaryScreen()
        if scr is None:
            return
        was_vis = self.isVisible()
        # NEVER hide/show an already visible window during hover/morph (causes blink + hover drop!)
        if was_vis and not allow_hide:
            if self._backdrop is not None and not self._backdrop.isNull():
                return
        if was_vis and allow_hide:
            self.hide()
        self._backdrop = capture_localized_glass_backdrop(
            scr,
            self.x(),
            self.y(),
            self.CANVAS_W,
            self.CANVAS_H,
            preset=str(getattr(self.config, "island_glass_preset", "liquid")),
        )
        self._last_backdrop_ts = now
        if was_vis and allow_hide:
            self.show()
            set_window_ghost_mode(int(self.winId()), bool(self.config.island_ghost_mode))
            ensure_window_topmost(int(self.winId()), no_activate=(self._state != IslandState.SCANNING_PIN))
            self.raise_()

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

    def _active_lyric_tuple(self) -> tuple[str, str, str, float]:
        if not self.config.island_lyrics_enabled or not self._media.has_media or not self._lyrics_lines:
            return "", "", "", 0.0
        pos = self._media.interpolated_position()
        off = float(getattr(self.config, "island_lyrics_offset_ms", 0)) / 1000.0
        return lookup_active_lyrics(self._lyrics_lines, pos, offset_sec=off)

    def _recompute_dynamic_dims(self) -> None:
        st = self._state
        w, h, r = _STATE_DIMS[st]

        if st == IslandState.HIDDEN and self.config.island_edge_lip_autohide and self.config.use_dynamic_island and not self._fullscreen_suppressed:
            # Crisp smoked-crystal top-edge lip (clearly visible on BOTH light Chrome & dark desktop!)
            self._tgt_w, self._tgt_h, self._tgt_r = 104.0, 6.0, 3.0
            self._tgt_y = 2.0
            self._tgt_alpha = 0.88
            return

        if st == IslandState.IDLE:
            has_dots = self.config.island_show_privacy_dots and (
                self._telemetry.cam_in_use or self._telemetry.mic_in_use or self._camera_on
            )
            dots_w = 18.0 if has_dots else 0.0
            if self._media.has_media:
                _, cur_lrc, _, _ = self._active_lyric_tuple()
                if cur_lrc and self._media.is_playing:
                    est = min(225.0, max(96.0, len(cur_lrc) * 6.8 + 18.0))
                    w = 88.0 + est + dots_w
                else:
                    w = (158.0 if self.config.island_show_clock else 112.0) + dots_w
            elif self._timer_running:
                w = 182.0 + dots_w
            else:
                batt_w = 40.0 if (self.config.island_show_battery and self._telemetry.has_battery) else 0.0
                w = 136.0 + batt_w + dots_w
            h, r = 36.0, 18.0
        elif st == IslandState.MENU:
            if self._page == "media":
                has_lrc = self._show_lyrics_stage and bool(self._lyrics_lines)
                w = 460.0
                h = 194.0 if has_lrc else 150.0
                r = 26.0
            elif self._page == "facelock":
                w, h, r = 456.0, 124.0, 26.0
            elif self._page == "timer":
                w, h, r = 416.0, 136.0, 26.0
            elif self._page == "shelf":
                w, h, r = 456.0, 148.0, 26.0
            else:
                # sysmon
                w, h, r = 456.0, 148.0, 26.0
        elif st == IslandState.ALERT:
            est_w = max(len(self._alert_text) * 8.2, len(self._alert_sub) * 6.8) + 78.0
            w = max(332.0, min(float(self.CANVAS_W - 24), est_w))
        elif st == IslandState.VERIFIED:
            est_w = (len(self._verified_title) + len(self._verified_sub)) * 7.6 + 86.0
            w = max(284.0, min(float(self.CANVAS_W - 24), est_w))

        self._tgt_w, self._tgt_h, self._tgt_r = w, h, r

    def _set_state(self, new_state: IslandState) -> None:
        was_hidden = not self.isVisible() or self._state == IslandState.HIDDEN
        self._state = new_state
        self._recompute_dynamic_dims()

        if new_state == IslandState.HIDDEN:
            self._spring = APPLE_SPRING_SMOOTH
            if (
                self.config.island_edge_lip_autohide
                and self.config.use_dynamic_island
                and not self._fullscreen_suppressed
            ):
                self._tgt_y = 2.0
                self._tgt_alpha = 0.88
                if not self.isVisible():
                    self._position_top_center()
                    self._refresh_localized_backdrop(force=True, allow_hide=False)
                    self.show()
                    set_window_ghost_mode(int(self.winId()), bool(self.config.island_ghost_mode))
                    ensure_window_topmost(int(self.winId()), no_activate=True)
            else:
                self._tgt_y = -48.0
                self._tgt_alpha = 0.0
            self._hover_target = 0.0
        else:
            self._spring = (
                APPLE_SPRING_BOUNCY if new_state == IslandState.VERIFIED else APPLE_SPRING_SNAPPY
            )
            self._tgt_y = 10.0
            self._tgt_alpha = 1.0
            if not self.isVisible():
                self._position_top_center()
                self._refresh_localized_backdrop(force=True, allow_hide=False)
                self._cur_y = -36.0
                self._cur_alpha = 0.0
                self.show()
                set_window_ghost_mode(int(self.winId()), bool(self.config.island_ghost_mode))
            elif was_hidden and (self._backdrop is None or self._backdrop.isNull()):
                self._refresh_localized_backdrop(force=True, allow_hide=False)
            ensure_window_topmost(
                int(self.winId()),
                no_activate=(new_state != IslandState.SCANNING_PIN),
            )
            self.raise_()

        self._ensure_anim_running()
        self._sync_child_visibility()
        self._layout_children()
        self._update_hit_mask()
        self.update()

    def _sync_child_visibility(self) -> None:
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
    # Public FaceLock Lifecycle API (100% Backwards-Compatible!)
    # ------------------------------------------------------------------
    def sync_idle_visibility(self, flash_briefly: bool = False) -> None:
        if self._is_locked:
            return
        self._revert_timer.stop()
        if not self.config.use_dynamic_island or self._fullscreen_suppressed:
            self._set_state(IslandState.HIDDEN)
            return
        if not self.config.island_auto_hide or self._has_live_activity():
            self._set_state(IslandState.IDLE)
            return
        if flash_briefly:
            self._set_state(IslandState.IDLE)
            ms = max(1600, int(self.config.island_auto_hide_sec) * 1000)
            self._revert_timer.start(ms)
        else:
            self._set_state(IslandState.HIDDEN)

    def flash_unlocked_banner(self, text: str = "Đã mở khóa") -> None:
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
        self._revert_timer.start(1500)

    def set_camera_power(self, is_on: bool) -> None:
        self._camera_on = is_on
        if self.isVisible():
            self.update()

    def engage(self, start_scan: bool = True) -> None:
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

    def set_privacy_guard_active(self, active: bool, announce: bool = False) -> None:
        self._privacy_guard_on = bool(active)
        if announce and self.config.use_dynamic_island and not self._is_locked:
            self._revert_timer.stop()
            self._verified_title = "Chống nhìn trộm"
            self._verified_sub = "Đang bật" if active else "Đã tắt"
            self._verified_started_at = time.perf_counter()
            self._set_state(IslandState.VERIFIED)
            self._revert_timer.start(1450)
        elif self.isVisible():
            self.update()

    def set_smart_gestures_active(self, active: bool, announce: bool = False) -> None:
        self._gestures_on = bool(active)
        if announce and self.config.use_dynamic_island and not self._is_locked:
            self.show_smart_toast(
                "Cử chỉ & Slide tay",
                "Đang bật (Vuốt Trái/Phải)" if active else "Đã tắt",
                duration_ms=1550,
            )
        elif self.isVisible():
            self.update()

    def show_smart_toast(
        self,
        title: str,
        subtitle: str = "",
        *,
        is_warning: bool = False,
        duration_ms: int = 1600,
    ) -> None:
        if not self.config.use_dynamic_island or self._is_locked:
            return
        if self._state == IslandState.ALERT and not is_warning:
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
            self._recompute_dynamic_dims()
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
    # Hover Auto-Expand, Top-Edge Peek & Fullscreen Auto-Hide
    # ------------------------------------------------------------------
    def _open_expanded_menu(self, preferred_page: str | None = None) -> None:
        if preferred_page is not None:
            self._page = preferred_page
        elif self._media.has_media and self._page not in ("media", "timer", "shelf", "sysmon"):
            self._page = "media"
        elif not self._media.has_media and self._page == "media":
            self._page = "facelock"
        self._revert_timer.stop()
        self._set_state(IslandState.MENU)

    def _poll_cursor_and_fullscreen(self) -> None:
        now = time.monotonic()

        # 1) Focus Pomodoro Timer tick
        if self._timer_running:
            dt_t = max(0.0, min(1.0, now - self._timer_last_t))
            self._timer_last_t = now
            self._timer_rem_sec = max(0.0, self._timer_rem_sec - dt_t)
            if self._timer_rem_sec <= 0.0:
                self._timer_running = False
                try:
                    winsound.Beep(880, 140)
                    winsound.Beep(1175, 220)
                except Exception:
                    pass
                self.show_smart_toast("Hoàn thành Focus Timer!", "Hãy nghỉ ngơi & vươn vai nhé", duration_ms=4200)
            elif self.isVisible() and self._state in (IslandState.IDLE, IslandState.MENU):
                self.update()
        else:
            self._timer_last_t = now

        if not self.config.use_dynamic_island or self._is_locked:
            self._edge_hover_since = None
            return

        # 2) Fullscreen Auto-Hide (~320ms check, <0.2ms cost!)
        if self.config.island_fullscreen_autohide and (now - self._last_fs_check_ts) >= 0.32:
            self._last_fs_check_ts = now
            fs = is_foreground_fullscreen()
            if fs != self._fullscreen_suppressed:
                self._fullscreen_suppressed = fs
                if fs and self._state not in (IslandState.ALERT, IslandState.SCANNING):
                    self._set_state(IslandState.HIDDEN)
                elif not fs:
                    self._collapse_to_rest()

        if self._fullscreen_suppressed:
            return

        # 2b) Periodically re-assert HWND_TOPMOST (NOACTIVATE) so opening ANY Windows app never buries the Island!
        if self.isVisible() and (now - self._last_topmost_ts) >= 0.65:
            self._last_topmost_ts = now
            ensure_window_topmost(
                int(self.winId()),
                no_activate=(self._state != IslandState.SCANNING_PIN),
            )

        scr = QApplication.primaryScreen()
        if scr is None:
            return
        geo = scr.geometry()
        pos = QCursor.pos()
        center_x = geo.center().x() + self._x_offset
        local_pt = QPointF(pos.x() - self.x(), pos.y() - self.y())

        in_top_bezel = abs(pos.x() - center_x) <= 160 and geo.top() <= pos.y() <= geo.top() + 12
        in_island = (
            self.isVisible()
            and self.geometry().contains(pos)
            and self._island_rect().adjusted(-12, -12, 12, 16).contains(local_pt)
        )

        # In MENU, include BOTH current & target expanded bounds + top bezel so hovering while animating NEVER slams shut!
        menu_w = max(self._cur_w, self._tgt_w)
        menu_h = max(self._cur_h, self._tgt_h)
        menu_x = (self.CANVAS_W - menu_w) * 0.5
        target_menu_box = QRectF(menu_x - 16.0, 0.0, menu_w + 32.0, self._tgt_y + menu_h + 22.0)
        in_menu_zone = (
            in_island
            or in_top_bezel
            or (self.isVisible() and self.geometry().contains(pos) and target_menu_box.contains(local_pt))
        )

        if self._state == IslandState.HIDDEN:
            if in_top_bezel or in_island:
                if self._edge_hover_since is None:
                    self._edge_hover_since = now
                elif now - self._edge_hover_since >= 0.07:
                    self._edge_hover_since = None
                    self._open_expanded_menu()
            else:
                self._edge_hover_since = None
        elif self._state == IslandState.IDLE:
            if in_island and self.config.island_hover_expand and self._drag_origin_x is None:
                self._revert_timer.stop()
                if self._hover_open_since is None:
                    self._hover_open_since = now
                elif (now - self._hover_open_since) >= 0.12:
                    self._hover_open_since = None
                    self._open_expanded_menu()
            else:
                self._hover_open_since = None
                if self._has_live_activity():
                    if self._revert_timer.isActive():
                        self._revert_timer.stop()
                elif self.config.island_auto_hide and not self._revert_timer.isActive():
                    self._revert_timer.start(max(1800, int(self.config.island_auto_hide_sec) * 1000))
        elif self._state == IslandState.MENU:
            if in_menu_zone or self._drag_origin_x is not None or self._scrubbing_seek or self._scrubbing_vol:
                self._hover_leave_since = None
            else:
                if self._hover_leave_since is None:
                    self._hover_leave_since = now
                elif (now - self._hover_leave_since) >= 0.36:
                    self._hover_leave_since = None
                    self._collapse_to_rest()

    def _collapse_to_rest(self) -> None:
        if self._is_locked:
            return
        self._hovered_id = ""
        if self._fullscreen_suppressed or not self.config.use_dynamic_island:
            self._set_state(IslandState.HIDDEN)
        elif not self.config.island_auto_hide or self._has_live_activity():
            self._set_state(IslandState.IDLE)
        else:
            self._set_state(IslandState.HIDDEN)

    def _on_transient_done(self) -> None:
        if not self._is_locked:
            self._collapse_to_rest()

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
    # True 165 FPS Apple Gen-3 Spring Physics Loop (0% Idle CPU!)
    # ------------------------------------------------------------------
    def _tick(self) -> None:
        now = time.perf_counter()
        dt = max(0.001, min(0.025, now - self._last_tick_t))
        self._last_tick_t = now

        if self._state == IslandState.IDLE and self._media.has_media and self._media.is_playing:
            self._recompute_dynamic_dims()

        old = (self._cur_w, self._cur_h, self._cur_r, self._cur_y)
        self._cur_w, self._vel_w = step_apple_spring(self._cur_w, self._vel_w, self._tgt_w, dt, self._spring)
        self._cur_h, self._vel_h = step_apple_spring(self._cur_h, self._vel_h, self._tgt_h, dt, self._spring)
        self._cur_r, self._vel_r = step_apple_spring(self._cur_r, self._vel_r, self._tgt_r, dt, self._spring)
        self._cur_y, self._vel_y = step_apple_spring(self._cur_y, self._vel_y, self._tgt_y, dt, self._spring)

        alpha_k = 1.0 - math.exp(-18.0 * dt)
        self._cur_alpha += (self._tgt_alpha - self._cur_alpha) * alpha_k
        if abs(self._tgt_alpha - self._cur_alpha) < 0.01:
            self._cur_alpha = self._tgt_alpha

        prog_k = 1.0 - math.exp(-14.0 * dt)
        self._smooth_progress += (self._liveness_progress - self._smooth_progress) * prog_k

        hover_k = 1.0 - math.exp(-14.0 * dt)
        self._hover_strength += (self._hover_target - self._hover_strength) * hover_k

        shaking = abs(self._shake_dx()) > 0.12
        moving = (
            shaking
            or abs(self._cur_w - old[0]) > 0.04
            or abs(self._cur_h - old[1]) > 0.04
            or abs(self._cur_r - old[2]) > 0.04
            or abs(self._cur_y - old[3]) > 0.04
            or abs(self._cur_alpha - self._tgt_alpha) > 0.008
        )
        if moving:
            self._layout_children()
            self._update_hit_mask()

        is_edge_lip = (
            self._state == IslandState.HIDDEN
            and self.config.island_edge_lip_autohide
            and self.config.use_dynamic_island
            and not self._fullscreen_suppressed
        )
        if self._state == IslandState.HIDDEN and not is_edge_lip and self._cur_alpha <= 0.02 and self._cur_y <= -36.0:
            self.hide()
            self._backdrop = None
            self._anim_timer.stop()
            return

        # Demand-driven frame pacing (165Hz when morphing/scanning; gentle 30Hz for steady EQ/clock; 0Hz idle lip!)
        deg_per_sec = (
            260.0
            if self._state in (IslandState.SCANNING, IslandState.SCANNING_PIN, IslandState.ATTENTION)
            else 140.0
        )
        self._phase = (self._phase + deg_per_sec * dt) % 360.0

        need_continuous = (
            moving
            or self._state in (IslandState.SCANNING, IslandState.SCANNING_PIN, IslandState.ATTENTION, IslandState.VERIFIED)
            or (self._media.has_media and self._media.is_playing)
            or self._hover_strength > 0.02
            or self._timer_running
        )
        if is_edge_lip and not moving:
            self._anim_timer.stop()
        elif not need_continuous:
            if self._anim_timer.interval() != 250:
                self._anim_timer.setInterval(250)
        elif moving or self._state in (IslandState.SCANNING, IslandState.SCANNING_PIN, IslandState.VERIFIED):
            fast_ms = target_frame_interval_ms()
            if self._anim_timer.interval() != fast_ms:
                self._anim_timer.setInterval(fast_ms)
        else:
            # Smooth 45 FPS live EQ / lyric shimmer when geometry is settled
            if self._anim_timer.interval() != 22:
                self._anim_timer.setInterval(22)

        if self.isVisible():
            self.update()

    # ------------------------------------------------------------------
    # Drag & Drop File Shelf Support
    # ------------------------------------------------------------------
    def dragEnterEvent(self, event: QDragEnterEvent) -> None:  # noqa: N802
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            if not self._is_locked:
                self._open_expanded_menu(preferred_page="shelf")
        else:
            event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:  # noqa: N802
        urls = event.mimeData().urls()
        added = 0
        for u in urls:
            if u.isLocalFile():
                p = Path(u.toLocalFile())
                if p.exists() and p not in self._shelf_files:
                    self._shelf_files.insert(0, p)
                    added += 1
        if len(self._shelf_files) > 6:
            self._shelf_files = self._shelf_files[:6]
        if added > 0:
            self._open_expanded_menu(preferred_page="shelf")
            self.update()
        event.acceptProposedAction()

    # ------------------------------------------------------------------
    # Mouse, Wheel (Volume Flyout!), Interactive Hit-Zones & Magnetic Drag
    # ------------------------------------------------------------------
    def _hit_test(self, pt: QPointF) -> str:
        for hid, rect in self._hit_rects.items():
            if rect.contains(pt):
                return hid
        return ""

    def wheelEvent(self, event: QWheelEvent) -> None:  # noqa: N802
        if self._is_locked or not self.config.island_scroll_volume:
            return
        dy = event.angleDelta().y()
        if dy == 0:
            return
        step = 0.04 if dy > 0 else -0.04
        self._volume_level = max(0.0, min(1.0, self._volume_level + step))
        self._volume_muted = self._volume_level <= 0.005
        self._services.set_volume(self._volume_level)
        if self._state != IslandState.MENU:
            self._revert_timer.stop()
            self._set_state(IslandState.VOLUME_HUD)
            self._revert_timer.start(1450)
        self.update()
        event.accept()

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hover_target = 0.0
        self._hovered_id = ""
        super().leaveEvent(event)

    def _apply_seek_at_x(self, x: float) -> None:
        r = self._hit_rects.get("seek_bar")
        if r is None or r.width() <= 1.0 or self._media.duration_sec <= 0.0:
            return
        frac = max(0.0, min(1.0, (x - r.left()) / r.width()))
        self._scrub_seek_frac = frac
        self.update()

    def _apply_vol_at_x(self, x: float) -> None:
        r = self._hit_rects.get("vol_bar")
        if r is None or r.width() <= 1.0:
            return
        frac = max(0.0, min(1.0, (x - r.left()) / r.width()))
        self._volume_level = frac
        self._volume_muted = frac <= 0.005
        self._services.set_volume(frac)
        self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        pt = event.position()
        ir = self._island_rect()
        if not ir.contains(pt):
            if self._state == IslandState.MENU:
                self._collapse_to_rest()
            event.ignore()
            return

        if event.button() == Qt.MouseButton.MiddleButton and self._media.has_media:
            self._services.play_pause()
            event.accept()
            return

        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return

        if self._state == IslandState.STANDBY:
            self._request_wake_scan()
            event.accept()
            return

        if self._state == IslandState.MENU:
            hit = self._hit_test(pt)
            if hit == "seek_bar":
                self._scrubbing_seek = True
                self._apply_seek_at_x(pt.x())
                event.accept()
                return
            if hit == "vol_bar":
                self._scrubbing_vol = True
                self._apply_vol_at_x(pt.x())
                event.accept()
                return
            if hit.startswith("shelf_item_"):
                idx = int(hit.split("_")[-1])
                if 0 <= idx < len(self._shelf_files):
                    self._shelf_drag_start_pos = pt
                    self._shelf_drag_file = self._shelf_files[idx]
                event.accept()
                return
            if hit:
                self._handle_menu_click(hit)
                event.accept()
                return

        if self._state == IslandState.IDLE:
            self._drag_origin_x = int(event.globalPosition().x())
            self._drag_start_offset = self._x_offset
            self._did_drag_move = False
            event.accept()
            return

        self._drag_origin_x = int(event.globalPosition().x())
        self._drag_start_offset = self._x_offset
        self._did_drag_move = False
        event.accept()

    def _handle_menu_click(self, hid: str) -> None:
        if hid == "tab_media":
            self._page = "media"
            self._recompute_dynamic_dims()
            self._ensure_anim_running()
        elif hid == "tab_facelock":
            self._page = "facelock"
            self._recompute_dynamic_dims()
            self._ensure_anim_running()
        elif hid == "tab_timer":
            self._page = "timer"
            self._recompute_dynamic_dims()
            self._ensure_anim_running()
        elif hid == "tab_shelf":
            self._page = "shelf"
            self._recompute_dynamic_dims()
            self._ensure_anim_running()
        elif hid == "tab_sysmon":
            self._page = "sysmon"
            self._recompute_dynamic_dims()
            self._ensure_anim_running()
        elif hid == "btn_settings":
            self._collapse_to_rest()
            self.open_settings_requested.emit()
        elif hid == "btn_lyrics":
            self._show_lyrics_stage = not self._show_lyrics_stage
            self._recompute_dynamic_dims()
            self._ensure_anim_running()
        elif hid == "btn_prev":
            self._services.prev_track()
        elif hid == "btn_play":
            self._services.play_pause()
        elif hid == "btn_next":
            self._services.next_track()
        elif hid == "btn_mute":
            self._services.toggle_mute()
        elif hid == "art_cycle":
            if self._media.session_count > 1:
                self._services.cycle_session()
            else:
                self._services.play_pause()
        elif hid == "fl_lock":
            self._revert_timer.stop()
            self.lock_requested.emit()
        elif hid == "fl_guard":
            self.privacy_guard_toggle_requested.emit()
        elif hid == "fl_gestures":
            self.gestures_toggle_requested.emit()
        elif hid == "fl_hide":
            self._set_state(IslandState.HIDDEN)
        elif hid == "tm_toggle":
            if self._timer_rem_sec <= 0.5:
                self._timer_rem_sec = self._timer_total_sec
            self._timer_running = not self._timer_running
            self._timer_last_t = time.monotonic()
            self._ensure_anim_running()
        elif hid == "tm_reset":
            self._timer_running = False
            self._timer_rem_sec = self._timer_total_sec
        elif hid.startswith("tm_preset_"):
            mins = int(hid.split("_")[-1])
            self._timer_running = False
            self._timer_total_sec = mins * 60.0
            self._timer_rem_sec = self._timer_total_sec
        elif hid == "shelf_clear":
            self._shelf_files.clear()
        self.update()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        pt = event.position()
        if self._island_rect().contains(pt):
            self._hover_pos = pt
            self._hover_target = 1.0
            self._ensure_anim_running()
        else:
            self._hover_target = 0.0

        if self._scrubbing_seek:
            self._apply_seek_at_x(pt.x())
            event.accept()
            return
        if self._scrubbing_vol:
            self._apply_vol_at_x(pt.x())
            event.accept()
            return

        # Start native OS file drag-out from File Drop Shelf!
        if self._shelf_drag_start_pos is not None and self._shelf_drag_file is not None:
            if math.hypot(pt.x() - self._shelf_drag_start_pos.x(), pt.y() - self._shelf_drag_start_pos.y()) >= 10.0:
                fpath = self._shelf_drag_file
                self._shelf_drag_start_pos = None
                self._shelf_drag_file = None
                if fpath.exists():
                    drag = QDrag(self)
                    mime = QMimeData()
                    mime.setUrls([QUrl.fromLocalFile(str(fpath))])
                    drag.setMimeData(mime)
                    drag.exec(Qt.DropAction.CopyAction)
                event.accept()
                return

        if self._drag_origin_x is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            dx = int(event.globalPosition().x()) - self._drag_origin_x
            if abs(dx) >= 4:
                self._did_drag_move = True
            scr = QApplication.primaryScreen()
            max_off = int(scr.geometry().width() * 0.42) if scr is not None else 560
            raw_off = max(-max_off, min(max_off, self._drag_start_offset + dx))
            # Magnetic Auto-Snap (Top-Center, Top-Left, Top-Right; hold Shift to bypass!)
            bypass = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
            if self.config.island_magnetic_snap and not bypass:
                for snap_pt in (0, -int(max_off * 0.85), int(max_off * 0.85)):
                    if abs(raw_off - snap_pt) <= 32:
                        raw_off = snap_pt
                        break
            self._x_offset = raw_off
            self._position_top_center()
            event.accept()
            return

        if self._state == IslandState.MENU:
            new_h = self._hit_test(pt)
            if new_h != self._hovered_id:
                self._hovered_id = new_h
                self.setCursor(
                    Qt.CursorShape.PointingHandCursor if new_h else Qt.CursorShape.ArrowCursor
                )
                self.update()
        else:
            self.setCursor(Qt.CursorShape.ArrowCursor)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._scrubbing_seek:
            self._scrubbing_seek = False
            if self._media.duration_sec > 0.0:
                target_sec = self._scrub_seek_frac * self._media.duration_sec
                self._media.position_sec = target_sec
                self._media.position_anchor_ts = time.monotonic()
                self._services.seek_to(target_sec)
            self.update()
            event.accept()
            return
        if self._scrubbing_vol:
            self._scrubbing_vol = False
            event.accept()
            return
        if self._shelf_drag_file is not None:
            fp = self._shelf_drag_file
            self._shelf_drag_file = None
            self._shelf_drag_start_pos = None
            if fp.exists():
                try:
                    os.startfile(str(fp))
                except Exception:
                    pass
            event.accept()
            return
        if self._drag_origin_x is not None:
            self._drag_origin_x = None
            if self._did_drag_move:
                self.config.island_pos_x = int(self._x_offset)
                self.position_saved.emit(int(self._x_offset))
                self._refresh_localized_backdrop(force=True, allow_hide=True)
            elif self._state == IslandState.IDLE:
                self._open_expanded_menu()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._island_rect().contains(event.position()):
            if self._x_offset != 0:
                self.reset_position()
            elif not self._is_locked:
                self.open_settings_requested.emit()
            event.accept()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if self._state == IslandState.STANDBY and event.key() == Qt.Key.Key_Space:
            self._request_wake_scan()
            event.accept()
            return
        if event.key() == Qt.Key.Key_Escape and self._state == IslandState.MENU:
            self._collapse_to_rest()
            event.accept()
            return
        super().keyPressEvent(event)

    def closeEvent(self, event) -> None:  # noqa: N802
        self._services.request_stop()
        self._services.wait(1200)
        super().closeEvent(event)

    # ------------------------------------------------------------------
    # 165 FPS Crystal Liquid Glass Master Renderer
    # ------------------------------------------------------------------
    def _draw_eq_bars(self, p: QPainter, x: float, cy: float, color: QColor, active: bool) -> None:
        p.save()
        p.setPen(Qt.PenStyle.NoPen)
        for i in range(4):
            if active:
                w1 = abs(math.sin(math.radians(self._phase * 2.4 + i * 62.0)))
                w2 = abs(math.cos(math.radians(self._phase * 1.5 + i * 95.0)))
                bh = 3.5 + (0.25 + 0.75 * (0.65 * w1 + 0.35 * w2)) * 10.5
                col = QColor(color.red(), color.green(), color.blue(), 235 if i % 2 == 0 else 175)
            else:
                bh = 4.0
                col = QColor(235, 235, 245, 110)
            p.setBrush(col)
            p.drawRoundedRect(QRectF(x + i * 4.4, cy - bh * 0.5, 2.5, bh), 1.25, 1.25)
        p.restore()

    def _draw_privacy_dots(self, p: QPainter, x: float, cy: float) -> float:
        """Draw authentic iOS green (Camera) & orange (Mic) indicators. Returns width consumed."""
        if not self.config.island_show_privacy_dots:
            return 0.0
        cam_on = self._camera_on or self._telemetry.cam_in_use
        mic_on = self._telemetry.mic_in_use
        if not cam_on and not mic_on:
            return 0.0
        p.save()
        p.setPen(Qt.PenStyle.NoPen)
        dx = 0.0
        if cam_on:
            p.setBrush(QColor(48, 209, 88, 70))
            p.drawEllipse(QPointF(x + dx + 4.0, cy), 5.6, 5.6)
            p.setBrush(AppleColors.SYSTEM_GREEN)
            p.drawEllipse(QPointF(x + dx + 4.0, cy), 3.1, 3.1)
            dx += 10.0
        if mic_on:
            p.setBrush(QColor(255, 159, 10, 70))
            p.drawEllipse(QPointF(x + dx + 4.0, cy), 5.6, 5.6)
            p.setBrush(AppleColors.SYSTEM_ORANGE)
            p.drawEllipse(QPointF(x + dx + 4.0, cy), 3.1, 3.1)
            dx += 10.0
        p.restore()
        return dx + 2.0

    def _draw_glass_icon_btn(
        self,
        p: QPainter,
        hid: str,
        rect: QRectF,
        icon: str,
        *,
        active: bool = False,
        primary: bool = False,
        icon_size: float = 13.0,
    ) -> None:
        self._hit_rects[hid] = rect
        hovered = self._hovered_id == hid
        p.save()
        if primary:
            bg = QColor("#2997FF") if hovered else QColor("#0A84FF")
            border = QColor(255, 255, 255, 110)
        elif active:
            bg = QColor(255, 255, 255, 72 if hovered else 54)
            border = QColor(255, 255, 255, 125)
        else:
            bg = QColor(255, 255, 255, 50 if hovered else 24)
            border = QColor(255, 255, 255, 76 if hovered else 42)
        p.setBrush(bg)
        p.setPen(QPen(border, 1.0))
        p.drawEllipse(rect)
        ic_col = QColor("#FFFFFF") if (primary or active or hovered) else QColor(245, 245, 247, 215)
        draw_sf_symbol(p, icon, rect.center().x(), rect.center().y(), icon_size, ic_col)
        p.restore()

    def _draw_glass_capsule_btn(
        self,
        p: QPainter,
        hid: str,
        rect: QRectF,
        text: str,
        *,
        primary: bool = False,
        active_green: bool = False,
    ) -> None:
        self._hit_rects[hid] = rect
        hovered = self._hovered_id == hid
        p.save()
        if primary:
            bg = QColor("#2997FF") if hovered else QColor("#0A84FF")
            border = QColor(255, 255, 255, 95)
            fg = QColor("#FFFFFF")
        elif active_green:
            bg = QColor(48, 209, 88, 130 if hovered else 96)
            border = QColor(48, 209, 88, 195)
            fg = QColor("#FFFFFF")
        else:
            bg = QColor(255, 255, 255, 52 if hovered else 26)
            border = QColor(255, 255, 255, 80 if hovered else 44)
            fg = QColor("#F5F5F7")
        rad = rect.height() * 0.5
        p.setBrush(bg)
        p.setPen(QPen(border, 1.0))
        p.drawRoundedRect(rect, rad, rad)
        p.setFont(apple_font(8.9, QFont.Weight.DemiBold, tracking=0.06))
        p.setPen(fg)
        p.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)
        p.restore()

    def paintEvent(self, event) -> None:  # noqa: N802
        if self._cur_alpha <= 0.01:
            return
        self._hit_rects.clear()

        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        p.setOpacity(max(0.0, min(1.0, self._cur_alpha)))

        ir = self._island_rect()
        rad = min(self._cur_r, ir.height() * 0.5, ir.width() * 0.5)

        # Edge-lip mode: crisp smoked-crystal bar clearly visible on BOTH light Chrome & dark wallpapers!
        if (
            self._state == IslandState.HIDDEN
            and self.config.island_edge_lip_autohide
            and self._cur_h <= 10.0
        ):
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 0, 0, 58))
            p.drawRoundedRect(ir.adjusted(-2.0, 0.5, 2.0, 2.5), rad + 1.0, rad + 1.0)
            p.setPen(QPen(QColor(255, 255, 255, 165), 1.0))
            p.setBrush(QColor(18, 22, 36, 208))
            p.drawRoundedRect(ir, rad, rad)
            p.end()
            return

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

        accent_tint: QColor | None = None
        if is_denied:
            accent_tint = AppleColors.SYSTEM_RED
        elif is_verified:
            accent_tint = AppleColors.SYSTEM_GREEN

        ambient_col: QColor | None = None
        if self._media.has_media and self._media.ambient_color is not None:
            ambient_col = self._media.ambient_color
        elif self._privacy_guard_on:
            ambient_col = AppleColors.SYSTEM_TEAL
        elif self._gestures_on:
            ambient_col = AppleColors.SYSTEM_BLUE

        inner_clip = draw_liquid_glass_surface(
            p=p,
            ir=ir,
            rad=rad,
            backdrop=self._backdrop,
            canvas_size=(self.CANVAS_W, self.CANVAS_H),
            accent_tint=accent_tint,
            hover_pos=self._hover_pos,
            hover_strength=self._hover_strength,
            preset=str(getattr(self.config, "island_glass_preset", "liquid")),
            opacity_pct=int(getattr(self.config, "island_glass_opacity", 72)),
            ambient_color=ambient_col,
            show_glow=bool(getattr(self.config, "island_ambient_glow", True)),
        )
        p.setClipPath(inner_clip)

        if self._state == IslandState.IDLE:
            self._paint_idle_compact(p, ir)
        elif self._state == IslandState.MENU:
            self._paint_expanded_stage(p, ir)
        elif self._state == IslandState.VOLUME_HUD:
            self._paint_volume_hud(p, ir)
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

    # --- Compact Idle Pill (Matching DynamicRust `island-collapsed.jpg`!) ---
    def _paint_idle_compact(self, p: QPainter, ir: QRectF) -> None:
        cy = ir.center().y()
        left_x = ir.left() + 10.0

        if self._media.has_media:
            # Circular Album Art (22×22)
            art_r = QRectF(left_x, cy - 11.0, 22.0, 22.0)
            p.save()
            clip_c = QPainterPath()
            clip_c.addEllipse(art_r)
            p.setClipPath(clip_c)
            if self._art_pixmap is not None and not self._art_pixmap.isNull():
                p.drawPixmap(art_r, self._art_pixmap, QRectF(self._art_pixmap.rect()))
            else:
                p.fillRect(art_r, QColor(40, 60, 100, 180))
                draw_sf_symbol(p, "music", art_r.center().x(), art_r.center().y(), 11.0, QColor("#FFFFFF"))
            p.restore()
            p.setPen(QPen(QColor(255, 255, 255, 90), 0.9))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(art_r)

            eq_col = self._media.ambient_color or QColor("#F5F5F7")
            self._draw_eq_bars(p, left_x + 29.0, cy, eq_col, active=self._media.is_playing)

            _, cur_lrc, _, _ = self._active_lyric_tuple()
            text_x = left_x + 52.0
            dots_pad = 22.0 if (self.config.island_show_privacy_dots and (self._camera_on or self._telemetry.cam_in_use or self._telemetry.mic_in_use)) else 0.0
            avail_w = max(34.0, ir.right() - 12.0 - dots_pad - text_x)

            if cur_lrc and self._media.is_playing:
                p.setFont(apple_font(8.8, QFont.Weight.DemiBold, tracking=0.04))
                p.setPen(QColor("#FFFFFF"))
                txt = p.fontMetrics().elidedText(cur_lrc, Qt.TextElideMode.ElideRight, int(avail_w))
                p.drawText(
                    QRectF(text_x, ir.top(), avail_w, ir.height()),
                    Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                    txt,
                )
            elif self.config.island_show_clock:
                p.setFont(apple_font(9.2, QFont.Weight.DemiBold, tracking=0.06))
                p.setPen(QColor(245, 245, 247, 232))
                p.drawText(
                    QRectF(text_x, ir.top(), avail_w, ir.height()),
                    Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                    datetime.now().strftime("%H:%M"),
                )
            if dots_pad > 0.0:
                self._draw_privacy_dots(p, ir.right() - 8.0 - dots_pad, cy)
            return

        # Idle without active music: Face ID glyph / Focus Timer + Clock + Battery + Privacy Dots
        if self._timer_running:
            draw_sf_symbol(p, "timer", left_x + 11.0, cy, 14.0, AppleColors.SYSTEM_ORANGE)
            p.setFont(apple_font(9.2, QFont.Weight.Bold, tracking=0.08))
            p.setPen(QColor("#FFFFFF"))
            p.drawText(
                QRectF(left_x + 26.0, ir.top(), 62.0, ir.height()),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                _fmt_mmss(self._timer_rem_sec),
            )
        else:
            glyph_col = (
                AppleColors.SYSTEM_BLUE
                if self._camera_on
                else (AppleColors.SYSTEM_GREEN if (self._privacy_guard_on or self._gestures_on) else AppleColors.LABEL_PRIMARY)
            )
            draw_sf_faceid(p, left_x + 11.0, cy, 7.6, glyph_col, kinetic=False)
            p.setFont(apple_font(9.0, QFont.Weight.DemiBold, tracking=0.08))
            p.setPen(AppleColors.LABEL_PRIMARY)
            p.drawText(
                QRectF(left_x + 25.0, ir.top(), 66.0, ir.height()),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                "FaceLock",
            )

        right_cursor = ir.right() - 12.0
        if self.config.island_show_privacy_dots and (self._camera_on or self._telemetry.cam_in_use or self._telemetry.mic_in_use):
            dw = 20.0 if ((self._camera_on or self._telemetry.cam_in_use) and self._telemetry.mic_in_use) else 12.0
            self._draw_privacy_dots(p, right_cursor - dw, cy)
            right_cursor -= dw + 4.0

        if self.config.island_show_battery and self._telemetry.has_battery:
            b_txt = f"{self._telemetry.battery_pct}%"
            b_col = AppleColors.SYSTEM_GREEN if self._telemetry.battery_charging else (
                AppleColors.SYSTEM_RED if self._telemetry.battery_pct <= 20 else QColor(235, 235, 245, 190)
            )
            p.setFont(apple_font(8.4, QFont.Weight.DemiBold))
            p.setPen(b_col)
            p.drawText(
                QRectF(right_cursor - 36.0, ir.top(), 36.0, ir.height()),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                b_txt,
            )
            right_cursor -= 38.0

        if self.config.island_show_clock:
            p.setFont(apple_font(9.1, QFont.Weight.DemiBold))
            p.setPen(QColor(245, 245, 247, 230))
            p.drawText(
                QRectF(right_cursor - 44.0, ir.top(), 44.0, ir.height()),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                datetime.now().strftime("%H:%M"),
            )

    # --- Expanded Multi-Stage Liquid Glass Surface (Matching `island-expanded.jpg`!) ---
    def _paint_expanded_stage(self, p: QPainter, ir: QRectF) -> None:
        # Don't draw interior until capsule expanded enough to avoid text squish
        if ir.width() < 280.0 or ir.height() < 80.0:
            self._paint_idle_compact(p, ir)
            return

        # Top-right circular glass mode switcher pills (Media, FaceLock, Timer, Shelf, SysMon, Settings)
        btn_sz = 26.0
        gap = 5.0
        tabs = [
            ("tab_media", "music", self._page == "media"),
            ("tab_facelock", "shield", self._page == "facelock"),
            ("tab_timer", "timer", self._page == "timer"),
            ("tab_shelf", "shelf", self._page == "shelf"),
            ("tab_sysmon", "sysmon", self._page == "sysmon"),
            ("btn_settings", "settings", False),
        ]
        bx = ir.right() - 14.0 - btn_sz
        by = ir.top() + 14.0
        for hid, ic, is_act in reversed(tabs):
            self._draw_glass_icon_btn(p, hid, QRectF(bx, by, btn_sz, btn_sz), ic, active=is_act, icon_size=12.0)
            bx -= (btn_sz + gap)
        tabs_left_edge = bx + btn_sz + gap - 6.0

        if self._page == "media":
            self._paint_stage_media(p, ir, tabs_left_edge)
        elif self._page == "timer":
            self._paint_stage_timer(p, ir, tabs_left_edge)
        elif self._page == "shelf":
            self._paint_stage_shelf(p, ir, tabs_left_edge)
        elif self._page == "sysmon":
            self._paint_stage_sysmon(p, ir, tabs_left_edge)
        else:
            self._paint_stage_facelock(p, ir, tabs_left_edge)

    def _paint_stage_media(self, p: QPainter, ir: QRectF, tabs_left_edge: float) -> None:
        m = self._media
        pad_x = ir.left() + 16.0
        top_y = ir.top() + 14.0

        # 1. Rounded Album Art (52×52) with soft specular outline (EXACT DynamicRust style!)
        art_rect = QRectF(pad_x, top_y, 52.0, 52.0)
        self._hit_rects["art_cycle"] = art_rect
        p.save()
        art_clip = continuous_squircle_path(art_rect, 12.0)
        p.setClipPath(art_clip)
        if self._art_pixmap is not None and not self._art_pixmap.isNull():
            p.drawPixmap(art_rect, self._art_pixmap, QRectF(self._art_pixmap.rect()))
        else:
            g = QLinearGradient(art_rect.topLeft(), art_rect.bottomRight())
            g.setColorAt(0.0, QColor(42, 68, 122, 220))
            g.setColorAt(1.0, QColor(18, 28, 56, 230))
            p.fillRect(art_rect, g)
            draw_sf_symbol(p, "music", art_rect.center().x(), art_rect.center().y(), 22.0, QColor(255, 255, 255, 220))
        p.restore()
        p.setPen(QPen(QColor(255, 255, 255, 85), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(art_clip)

        # 2. Source Badge + Bold Title + Artist
        tx = art_rect.right() + 12.0
        tw = max(70.0, tabs_left_edge - tx - 6.0)

        src_txt = m.source_app or "MEDIA"
        if m.session_count > 1:
            src_txt = f"{src_txt}  {m.session_index + 1}/{m.session_count}"
        p.setFont(apple_font(7.2, QFont.Weight.Bold, tracking=0.55))
        sw = min(tw, p.fontMetrics().horizontalAdvance(src_txt) + 14.0)
        src_r = QRectF(tx, top_y + 1.0, sw, 16.0)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 36))
        p.drawRoundedRect(src_r, 8.0, 8.0)
        p.setPen(QColor(245, 245, 247, 232))
        p.drawText(src_r, Qt.AlignmentFlag.AlignCenter, src_txt)

        title_txt = m.title if m.has_media else "Chưa phát nhạc"
        p.setFont(apple_font(10.6, QFont.Weight.Bold, tracking=0.06, display=True))
        p.setPen(QColor("#FFFFFF"))
        el_title = p.fontMetrics().elidedText(title_txt, Qt.TextElideMode.ElideRight, int(tw))
        p.drawText(QRectF(tx, top_y + 19.0, tw, 18.0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, el_title)

        art_txt = m.artist if m.has_media else "Mở Spotify, YouTube, Chrome hoặc Apple Music"
        p.setFont(apple_font(8.6, QFont.Weight.Normal, tracking=0.04))
        p.setPen(QColor(235, 235, 245, 178))
        el_art = p.fontMetrics().elidedText(art_txt, Qt.TextElideMode.ElideRight, int(tw))
        p.drawText(QRectF(tx, top_y + 37.0, tw, 16.0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, el_art)

        # Optional 3-Line Synced Lyrics Stage!
        cur_y = top_y + 62.0
        if self._show_lyrics_stage and self._lyrics_lines:
            prev_l, cur_l, next_l, _ = self._active_lyric_tuple()
            ly_box = QRectF(pad_x, cur_y - 2.0, ir.width() - 32.0, 44.0)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(255, 255, 255, 16))
            p.drawRoundedRect(ly_box, 10.0, 10.0)
            lw = int(ly_box.width() - 20.0)
            p.setFont(apple_font(7.6, QFont.Weight.Normal))
            p.setPen(QColor(235, 235, 245, 105))
            p.drawText(QRectF(ly_box.left() + 10, ly_box.top() + 2, lw, 13), Qt.AlignmentFlag.AlignCenter, p.fontMetrics().elidedText(prev_l, Qt.TextElideMode.ElideRight, lw))
            p.setFont(apple_font(9.0, QFont.Weight.Bold))
            p.setPen(QColor("#FFFFFF"))
            p.drawText(QRectF(ly_box.left() + 10, ly_box.top() + 15, lw, 15), Qt.AlignmentFlag.AlignCenter, p.fontMetrics().elidedText(cur_l or "♪  ♪  ♪", Qt.TextElideMode.ElideRight, lw))
            p.setFont(apple_font(7.6, QFont.Weight.Normal))
            p.setPen(QColor(235, 235, 245, 105))
            p.drawText(QRectF(ly_box.left() + 10, ly_box.top() + 30, lw, 13), Qt.AlignmentFlag.AlignCenter, p.fontMetrics().elidedText(next_l, Qt.TextElideMode.ElideRight, lw))
            cur_y += 48.0

        # 3. Interactive Seek Timeline (EXACT match to `island-expanded.jpg`!)
        pos_sec = (
            self._scrub_seek_frac * m.duration_sec
            if self._scrubbing_seek
            else m.interpolated_position()
        )
        dur_sec = m.duration_sec
        frac = (pos_sec / dur_sec) if dur_sec > 0.5 else 0.0
        frac = max(0.0, min(1.0, frac))

        p.setFont(apple_font(8.0, QFont.Weight.Medium))
        p.setPen(QColor(235, 235, 245, 188))
        p.drawText(QRectF(pad_x, cur_y, 34.0, 16.0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, _fmt_mmss(pos_sec))
        p.drawText(QRectF(ir.right() - 16.0 - 34.0, cur_y, 34.0, 16.0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, _fmt_mmss(dur_sec))

        bar_x = pad_x + 38.0
        bar_w = max(60.0, ir.width() - 32.0 - 76.0)
        bar_cy = cur_y + 8.0
        self._hit_rects["seek_bar"] = QRectF(bar_x - 4.0, bar_cy - 10.0, bar_w + 8.0, 20.0)

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 48))
        p.drawRoundedRect(QRectF(bar_x, bar_cy - 2.0, bar_w, 4.0), 2.0, 2.0)
        if frac > 0.002:
            p.setBrush(QColor("#FFFFFF"))
            p.drawRoundedRect(QRectF(bar_x, bar_cy - 2.0, bar_w * frac, 4.0), 2.0, 2.0)
        knob_r = 5.8 if (self._scrubbing_seek or self._hovered_id == "seek_bar") else 4.5
        p.setBrush(QColor("#FFFFFF"))
        p.drawEllipse(QPointF(bar_x + bar_w * frac, bar_cy), knob_r, knob_r)

        # 4. Bottom Controls Row: Prev · Play/Pause · Next · EQ · Lyrics  |  Volume + Slider
        bot_cy = ir.bottom() - 28.0
        self._draw_glass_icon_btn(p, "btn_prev", QRectF(pad_x, bot_cy - 15.0, 30.0, 30.0), "prev", icon_size=12.0)
        self._draw_glass_icon_btn(
            p,
            "btn_play",
            QRectF(pad_x + 36.0, bot_cy - 17.5, 35.0, 35.0),
            "pause" if m.is_playing else "play",
            active=True,
            icon_size=14.0,
        )
        self._draw_glass_icon_btn(p, "btn_next", QRectF(pad_x + 77.0, bot_cy - 15.0, 30.0, 30.0), "next", icon_size=12.0)

        eq_col = m.ambient_color or QColor("#FFFFFF")
        self._draw_eq_bars(p, pad_x + 116.0, bot_cy, eq_col, active=m.is_playing)

        if self._lyrics_lines:
            self._draw_glass_icon_btn(
                p,
                "btn_lyrics",
                QRectF(pad_x + 144.0, bot_cy - 13.0, 26.0, 26.0),
                "lyrics",
                active=self._show_lyrics_stage,
                icon_size=12.0,
            )

        # Right: Mute Icon + Interactive Master Volume Slider (EXACT match to `island-expanded.jpg`!)
        vol_w = 104.0
        vol_x = ir.right() - 16.0 - vol_w
        self._draw_glass_icon_btn(
            p,
            "btn_mute",
            QRectF(vol_x - 34.0, bot_cy - 13.5, 27.0, 27.0),
            "volume_mute" if self._volume_muted else "volume",
            icon_size=12.5,
        )
        self._hit_rects["vol_bar"] = QRectF(vol_x - 4.0, bot_cy - 11.0, vol_w + 8.0, 22.0)
        v_eff = 0.0 if self._volume_muted else self._volume_level
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 48))
        p.drawRoundedRect(QRectF(vol_x, bot_cy - 2.0, vol_w, 4.0), 2.0, 2.0)
        if v_eff > 0.002:
            p.setBrush(QColor("#FFFFFF"))
            p.drawRoundedRect(QRectF(vol_x, bot_cy - 2.0, vol_w * v_eff, 4.0), 2.0, 2.0)
        vr = 5.5 if (self._scrubbing_vol or self._hovered_id == "vol_bar") else 4.4
        p.setBrush(QColor("#FFFFFF"))
        p.drawEllipse(QPointF(vol_x + vol_w * v_eff, bot_cy), vr, vr)

    def _paint_stage_facelock(self, p: QPainter, ir: QRectF, tabs_left_edge: float) -> None:
        pad_x = ir.left() + 16.0
        top_y = ir.top() + 14.0

        # Icon badge
        badge_r = QRectF(pad_x, top_y, 44.0, 44.0)
        p.setPen(QPen(QColor(255, 255, 255, 72), 1.0))
        p.setBrush(QColor(10, 132, 255, 58) if self._camera_on else QColor(255, 255, 255, 24))
        p.drawRoundedRect(badge_r, 12.0, 12.0)
        draw_sf_faceid(
            p,
            badge_r.center().x(),
            badge_r.center().y(),
            12.0,
            AppleColors.SYSTEM_BLUE if self._camera_on else QColor("#FFFFFF"),
            kinetic=False,
        )

        tx = badge_r.right() + 12.0
        tw = max(70.0, tabs_left_edge - tx - 4.0)
        p.setFont(apple_font(10.5, QFont.Weight.Bold, display=True))
        p.setPen(QColor("#FFFFFF"))
        p.drawText(QRectF(tx, top_y + 2.0, tw, 19.0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, "FaceLock AI")

        st_parts = []
        st_parts.append("Cam BẬT" if self._camera_on else "Cam TẮT (0%)")
        if self._privacy_guard_on:
            st_parts.append("Đang canh trộm")
        if self._gestures_on:
            st_parts.append("Cử chỉ BẬT")
        p.setFont(apple_font(8.4, QFont.Weight.Normal))
        p.setPen(QColor(235, 235, 245, 185))
        p.drawText(
            QRectF(tx, top_y + 23.0, tw, 16.0),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            p.fontMetrics().elidedText(" • ".join(st_parts), Qt.TextElideMode.ElideRight, int(tw)),
        )

        # Bottom concentric Liquid Glass action capsules
        by = ir.bottom() - 44.0
        bh = 30.0
        avail = ir.width() - 32.0
        gap = 8.0
        w_lock = 114.0
        w_guard = 112.0
        w_gest = 104.0
        w_hide = max(56.0, avail - w_lock - w_guard - w_gest - gap * 3.0)

        self._draw_glass_capsule_btn(p, "fl_lock", QRectF(pad_x, by, w_lock, bh), "Quét Face ID", primary=True)
        self._draw_glass_capsule_btn(
            p,
            "fl_guard",
            QRectF(pad_x + w_lock + gap, by, w_guard, bh),
            "Đang canh" if self._privacy_guard_on else "Chống nhìn",
            active_green=self._privacy_guard_on,
        )
        self._draw_glass_capsule_btn(
            p,
            "fl_gestures",
            QRectF(pad_x + w_lock + w_guard + gap * 2, by, w_gest, bh),
            "Cử chỉ: Bật" if self._gestures_on else "Cử chỉ tay",
            active_green=self._gestures_on,
        )
        self._draw_glass_capsule_btn(
            p,
            "fl_hide",
            QRectF(pad_x + w_lock + w_guard + w_gest + gap * 3, by, w_hide, bh),
            "Ẩn",
        )

    def _paint_stage_timer(self, p: QPainter, ir: QRectF, tabs_left_edge: float) -> None:
        pad_x = ir.left() + 16.0
        top_y = ir.top() + 14.0
        p.setFont(apple_font(9.0, QFont.Weight.DemiBold))
        p.setPen(QColor(235, 235, 245, 195))
        p.drawText(QRectF(pad_x, top_y + 4.0, tabs_left_edge - pad_x, 18.0), Qt.AlignmentFlag.AlignVCenter, "Focus Timer (Pomodoro)")

        # Big crisp tabular countdown
        p.setFont(apple_font(22.0, QFont.Weight.Bold, tracking=0.5, display=True))
        p.setPen(AppleColors.SYSTEM_ORANGE if self._timer_running else QColor("#FFFFFF"))
        p.drawText(QRectF(pad_x, top_y + 26.0, 140.0, 40.0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, _fmt_mmss(self._timer_rem_sec))

        # Preset pills on right of countdown
        px = pad_x + 142.0
        py = top_y + 34.0
        for mins in (5, 15, 25, 45):
            act = abs(self._timer_total_sec - mins * 60.0) < 1.0
            self._draw_glass_capsule_btn(p, f"tm_preset_{mins}", QRectF(px, py, 52.0, 26.0), f"{mins}p", active_green=act)
            px += 58.0

        # Start/Pause & Reset buttons
        by = ir.bottom() - 42.0
        self._draw_glass_capsule_btn(
            p,
            "tm_toggle",
            QRectF(pad_x, by, 136.0, 28.0),
            "Tạm dừng" if self._timer_running else "Bắt đầu tập trung",
            primary=not self._timer_running,
            active_green=self._timer_running,
        )
        self._draw_glass_capsule_btn(p, "tm_reset", QRectF(pad_x + 144.0, by, 84.0, 28.0), "Đặt lại")

    def _paint_stage_shelf(self, p: QPainter, ir: QRectF, tabs_left_edge: float) -> None:
        pad_x = ir.left() + 16.0
        top_y = ir.top() + 14.0
        p.setFont(apple_font(9.2, QFont.Weight.DemiBold))
        p.setPen(QColor("#FFFFFF"))
        p.drawText(
            QRectF(pad_x, top_y + 4.0, tabs_left_edge - pad_x, 18.0),
            Qt.AlignmentFlag.AlignVCenter,
            f"Kệ kéo-thả tệp ({len(self._shelf_files)}/6)",
        )

        area = QRectF(pad_x, top_y + 34.0, ir.width() - 32.0, ir.height() - 62.0)
        if not self._shelf_files:
            p.setPen(QPen(QColor(255, 255, 255, 65), 1.2, Qt.PenStyle.DashLine))
            p.setBrush(QColor(255, 255, 255, 14))
            p.drawRoundedRect(area, 12.0, 12.0)
            p.setFont(apple_font(8.8, QFont.Weight.Normal))
            p.setPen(QColor(235, 235, 245, 180))
            p.drawText(area, Qt.AlignmentFlag.AlignCenter, "Kéo thả tệp bất kỳ vào đây để ghim tạm\n(Bấm để mở • Kéo ra ứng dụng khác để thả)")
            return

        cw = (area.width() - 12.0) / 3.0
        ch = 34.0
        for idx, fp in enumerate(self._shelf_files[:6]):
            col = idx % 3
            row = idx // 3
            cr = QRectF(area.left() + col * (cw + 6.0), area.top() + row * (ch + 6.0), cw, ch)
            hid = f"shelf_item_{idx}"
            self._hit_rects[hid] = cr
            hov = self._hovered_id == hid
            p.setPen(QPen(QColor(255, 255, 255, 95 if hov else 48), 1.0))
            p.setBrush(QColor(255, 255, 255, 48 if hov else 24))
            p.drawRoundedRect(cr, 10.0, 10.0)
            p.setFont(apple_font(8.2, QFont.Weight.Medium))
            p.setPen(QColor("#FFFFFF"))
            el = p.fontMetrics().elidedText(fp.name, Qt.TextElideMode.ElideMiddle, int(cr.width() - 14.0))
            p.drawText(cr.adjusted(7, 0, -7, 0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, el)

        self._draw_glass_capsule_btn(p, "shelf_clear", QRectF(ir.right() - 88.0, ir.bottom() - 34.0, 72.0, 22.0), "Xóa hết")

    def _paint_stage_sysmon(self, p: QPainter, ir: QRectF, tabs_left_edge: float) -> None:
        pad_x = ir.left() + 16.0
        top_y = ir.top() + 14.0
        tel = self._telemetry
        hz = int(round(get_monitor_refresh_hz()))

        p.setFont(apple_font(9.2, QFont.Weight.DemiBold))
        p.setPen(QColor("#FFFFFF"))
        p.drawText(
            QRectF(pad_x, top_y + 4.0, tabs_left_edge - pad_x, 18.0),
            Qt.AlignmentFlag.AlignVCenter,
            f"Hệ thống • {hz} Hz Liquid Glass",
        )

        rows = [
            ("CPU", tel.cpu_pct / 100.0, f"{tel.cpu_pct:.0f}%", AppleColors.SYSTEM_BLUE),
            ("RAM", tel.ram_pct / 100.0, f"{tel.ram_pct}% ({tel.ram_used_gb:.1f}/{tel.ram_total_gb:.0f} GB)", AppleColors.SYSTEM_INDIGO),
            (
                "Pin" if tel.has_battery else "Nguồn",
                (tel.battery_pct / 100.0) if tel.has_battery else 1.0,
                f"{tel.battery_pct}% {'⚡ Sạc' if tel.battery_charging else ''}".strip() if tel.has_battery else "Nguồn AC",
                AppleColors.SYSTEM_GREEN if (tel.battery_charging or tel.battery_pct > 25) else AppleColors.SYSTEM_RED,
            ),
        ]
        y = top_y + 38.0
        bar_x = pad_x + 48.0
        bar_w = ir.width() - 32.0 - 48.0 - 118.0
        for label, frac, val_txt, col in rows:
            p.setFont(apple_font(8.6, QFont.Weight.DemiBold))
            p.setPen(QColor(235, 235, 245, 200))
            p.drawText(QRectF(pad_x, y - 2, 44, 16), Qt.AlignmentFlag.AlignVCenter, label)

            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(255, 255, 255, 36))
            p.drawRoundedRect(QRectF(bar_x, y + 3, bar_w, 6.0), 3.0, 3.0)
            fw = max(0.0, min(1.0, frac)) * bar_w
            if fw > 1.0:
                p.setBrush(col)
                p.drawRoundedRect(QRectF(bar_x, y + 3, fw, 6.0), 3.0, 3.0)

            p.setPen(QColor("#FFFFFF"))
            p.drawText(
                QRectF(bar_x + bar_w + 8, y - 2, 110, 16),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                val_txt,
            )
            y += 24.0

        # Bottom live privacy indicators
        cam_on = self._camera_on or tel.cam_in_use
        mic_on = tel.mic_in_use
        p.setFont(apple_font(8.2, QFont.Weight.Medium))
        p.setPen(AppleColors.SYSTEM_GREEN if cam_on else QColor(235, 235, 245, 140))
        p.drawText(QRectF(pad_x, ir.bottom() - 28.0, 160.0, 18.0), Qt.AlignmentFlag.AlignVCenter, f"● Camera: {'Đang dùng' if cam_on else 'Đang tắt'}")
        p.setPen(AppleColors.SYSTEM_ORANGE if mic_on else QColor(235, 235, 245, 140))
        p.drawText(QRectF(pad_x + 170.0, ir.bottom() - 28.0, 160.0, 18.0), Qt.AlignmentFlag.AlignVCenter, f"● Mic: {'Đang dùng' if mic_on else 'Đang tắt'}")

    # --- Floating Master Volume Flyout ---
    def _paint_volume_hud(self, p: QPainter, ir: QRectF) -> None:
        cy = ir.center().y()
        draw_sf_symbol(
            p,
            "volume_mute" if self._volume_muted else "volume",
            ir.left() + 24.0,
            cy,
            15.0,
            AppleColors.SYSTEM_RED if self._volume_muted else QColor("#FFFFFF"),
        )
        bar_x = ir.left() + 44.0
        bar_w = ir.width() - 96.0
        v = 0.0 if self._volume_muted else self._volume_level
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 48))
        p.drawRoundedRect(QRectF(bar_x, cy - 3.0, bar_w, 6.0), 3.0, 3.0)
        if v > 0.002:
            p.setBrush(QColor("#FFFFFF"))
            p.drawRoundedRect(QRectF(bar_x, cy - 3.0, bar_w * v, 6.0), 3.0, 3.0)
        p.setFont(apple_font(9.0, QFont.Weight.Bold))
        p.setPen(QColor("#FFFFFF"))
        pct_txt = "Tắt" if self._volume_muted else f"{int(round(v * 100))}%"
        p.drawText(QRectF(ir.right() - 48.0, ir.top(), 38.0, ir.height()), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, pct_txt)

    # --- Existing FaceLock Biometric Views (Preserved & Upgraded!) ---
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
        cx = ir.center().x()
        glyph_cy = ir.top() + 62.0
        ring_r = 39.0
        p.setPen(QPen(AppleColors.FILL_TRACK, 2.4))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QPointF(cx, glyph_cy), ring_r, ring_r)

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

        draw_sf_faceid(p, cx, glyph_cy, 20.5, glyph_col, phase=self._phase, kinetic=True)
        st_col = (
            AppleColors.SYSTEM_GREEN
            if (self._face_found and self._is_owner)
            else (AppleColors.SYSTEM_RED if (self._face_found and not self._is_owner) else AppleColors.LABEL_SECONDARY)
        )
        p.setFont(apple_font(9.2, QFont.Weight.Medium, tracking=0.12))
        p.setPen(st_col)
        p.drawText(QRectF(ir.left() + 12.0, ir.top() + 107.0, ir.width() - 24.0, 20.0), Qt.AlignmentFlag.AlignCenter, self._status_text)

        if self._state == IslandState.SCANNING_PIN and self._pin_error_text:
            p.setFont(apple_font(8.2, QFont.Weight.DemiBold, tracking=0.1))
            p.setPen(AppleColors.SYSTEM_RED)
            p.drawText(QRectF(ir.left() + 14.0, ir.top() + 191.0, ir.width() - 28.0, 17.0), Qt.AlignmentFlag.AlignCenter, self._pin_error_text)

    def _paint_verified(self, p: QPainter, ir: QRectF) -> None:
        cy = ir.center().y()
        cx = ir.left() + 25.0
        elapsed = max(0.0, time.perf_counter() - self._verified_started_at)
        draw_sf_checkmark_badge(p, cx, cy, 11.5, elapsed)
        p.setFont(apple_font(9.5, QFont.Weight.DemiBold, tracking=0.08))
        p.setPen(AppleColors.LABEL_PRIMARY)
        title_w = p.fontMetrics().horizontalAdvance(self._verified_title)
        p.drawText(QRectF(ir.left() + 45.0, ir.top(), title_w + 8.0, ir.height()), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self._verified_title)
        p.setFont(apple_font(9.2, QFont.Weight.Normal, tracking=0.05))
        p.setPen(AppleColors.LABEL_SECONDARY)
        sub_w = max(40.0, ir.width() - (60.0 + title_w))
        sub_txt = p.fontMetrics().elidedText(f"•  {self._verified_sub}", Qt.TextElideMode.ElideRight, int(sub_w))
        p.drawText(QRectF(ir.left() + 45.0 + title_w + 7.0, ir.top(), sub_w, ir.height()), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, sub_txt)

    def _paint_attention(self, p: QPainter, ir: QRectF) -> None:
        cy = ir.center().y()
        draw_sf_faceid(p, ir.left() + 24.0, cy, 8.6, AppleColors.SYSTEM_BLUE, phase=self._phase, kinetic=True)
        p.setFont(apple_font(9.2, QFont.Weight.Medium, tracking=0.1))
        p.setPen(AppleColors.LABEL_PRIMARY)
        p.drawText(QRectF(ir.left() + 42.0, ir.top(), ir.width() - 54.0, ir.height()), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self._status_text)

    def _paint_alert(self, p: QPainter, ir: QRectF) -> None:
        cy = ir.center().y()
        draw_sf_alert_badge(p, ir.left() + 26.0, cy, 11.5)
        txt_w = max(60.0, ir.width() - 60.0)
        if self._alert_sub:
            p.setFont(apple_font(9.4, QFont.Weight.DemiBold, tracking=0.06))
            p.setPen(AppleColors.LABEL_PRIMARY)
            t1 = p.fontMetrics().elidedText(self._alert_text, Qt.TextElideMode.ElideRight, int(txt_w))
            p.drawText(QRectF(ir.left() + 47.0, ir.top() + 9.0, txt_w, 19.0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, t1)
            p.setFont(apple_font(8.3, QFont.Weight.Normal, tracking=0.06))
            p.setPen(AppleColors.LABEL_SECONDARY)
            t2 = p.fontMetrics().elidedText(self._alert_sub, Qt.TextElideMode.ElideRight, int(txt_w))
            p.drawText(QRectF(ir.left() + 47.0, ir.top() + 29.0, txt_w, 17.0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, t2)
        else:
            p.setFont(apple_font(9.2, QFont.Weight.DemiBold, tracking=0.08))
            p.setPen(AppleColors.LABEL_PRIMARY)
            p.drawText(QRectF(ir.left() + 47.0, ir.top() + 6.0, txt_w, ir.height() - 12.0), Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextWordWrap, self._alert_text)
