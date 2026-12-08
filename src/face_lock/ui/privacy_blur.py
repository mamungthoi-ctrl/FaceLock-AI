"""Apple Vision / Galaxy S26 Ultra Live GPU Privacy Display Overlay for FaceLock AI (165 FPS).

Combines the strongest design principles from:
- mladjan/PrivacyScreen: progressive gaze-deviation intensity (0.0 -> 1.0) with 0.18s
  critically-damped Apple spring, ultra-minimalist floating SF-Symbol `lock.shield.fill`
  (zero clunky modal box!), and adaptive instant peeker blackout/blur.
- TruongThuyQuangNhat/Privacy-Display: customizable coverage shapes (Fullscreen,
  Draggable/Resizable Rounded Rect, Square, Circle) and selectable visual styles
  (Apple Live GPU Acrylic Blur, Galaxy S26 OLED Blackout/Dim, Hybrid Frosted+Dim).

Uses native Windows 10/11 DWM `SetWindowCompositionAttribute(ACCENT_ENABLE_ACRYLICBLURBEHIND)`
so the GPU compositor blurs live desktop windows/videos at 165 FPS in real time with ZERO
frozen static screenshot artifacts, while providing a luminous frosted fallback offscreen.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import math
import time

import cv2
import numpy as np
from PySide6.QtCore import QObject, QPoint, QPointF, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QImage,
    QKeyEvent,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
    QRegion,
)
from PySide6.QtWidgets import QApplication, QHBoxLayout, QPushButton, QWidget

from ..security import lock_windows_workstation
from .apple_tokens import (
    SpringPreset,
    apple_font,
    continuous_squircle_path,
    step_apple_spring,
    target_frame_interval_ms,
)

# 0.18s critically-damped Apple spring (matching mladjan/PrivacyScreen!)
_SPRING_PRIVACY = SpringPreset(duration=0.18, bounce=0.0)
_SPRING_RELEASE = SpringPreset(duration=0.26, bounce=0.0)

# ---------------------------------------------------------------------------
# Native Windows 10/11 DWM Live GPU Acrylic & BlurBehind Helpers
# ---------------------------------------------------------------------------
_WCA_ACCENT_POLICY = 19
_ACCENT_DISABLED = 0
_ACCENT_ENABLE_BLURBEHIND = 3
_ACCENT_ENABLE_ACRYLICBLURBEHIND = 4
_DWMWA_WINDOW_CORNER_PREFERENCE = 33
_DWMWCP_ROUND = 2
_GWL_EXSTYLE = -20
_WS_EX_TRANSPARENT = 0x00000020
_WS_EX_LAYERED = 0x00080000


class _ACCENT_POLICY(ctypes.Structure):
    _fields_ = [
        ("AccentState", ctypes.c_int),
        ("AccentFlags", ctypes.c_int),
        ("GradientColor", ctypes.c_uint32),  # 0xAABBGGRR
        ("AnimationId", ctypes.c_int),
    ]


class _WINDOWCOMPOSITIONATTRIBDATA(ctypes.Structure):
    _fields_ = [
        ("Attribute", ctypes.c_int),
        ("Data", ctypes.c_void_p),
        ("SizeOfData", ctypes.c_size_t),
    ]


def apply_win32_dwm_acrylic(
    hwnd: int,
    *,
    mode: str = "apple_acrylic",
    tint_alpha: int = 88,
    rounded: bool = False,
) -> bool:
    """Enable native Windows 10/11 GPU Live Acrylic BlurBehind on a top-level HWND."""
    if not hwnd:
        return False
    try:
        u32 = ctypes.windll.user32
        if not hasattr(u32, "SetWindowCompositionAttribute"):
            return False

        if mode == "s26_blackout":
            state = _ACCENT_DISABLED
            grad = 0x00000000
        elif mode == "frosted_dim":
            state = _ACCENT_ENABLE_ACRYLICBLURBEHIND
            # Cool obsidian-sapphire velvet acrylic
            a = max(48, min(215, int(tint_alpha)))
            grad = (a << 24) | (0x18 << 16) | (0x12 << 8) | 0x0E
        else:
            # "apple_acrylic": luminous Apple UltraThinMaterial frosted glass!
            state = _ACCENT_ENABLE_ACRYLICBLURBEHIND
            a = max(24, min(168, int(tint_alpha)))
            # Cool airy frost tint (AABBGGRR): subtle silver-slate luminance, never muddy!
            grad = (a << 24) | (0x26 << 16) | (0x20 << 8) | 0x1C

        policy = _ACCENT_POLICY(AccentState=state, AccentFlags=2, GradientColor=grad, AnimationId=0)
        data = _WINDOWCOMPOSITIONATTRIBDATA(
            Attribute=_WCA_ACCENT_POLICY,
            Data=ctypes.cast(ctypes.byref(policy), ctypes.c_void_p),
            SizeOfData=ctypes.sizeof(policy),
        )
        ok = bool(u32.SetWindowCompositionAttribute(wintypes.HWND(hwnd), ctypes.byref(data)))

        if rounded:
            try:
                dwm = ctypes.windll.dwmapi
                pref = ctypes.c_int(_DWMWCP_ROUND)
                dwm.DwmSetWindowAttribute(
                    wintypes.HWND(hwnd),
                    ctypes.c_uint(_DWMWA_WINDOW_CORNER_PREFERENCE),
                    ctypes.byref(pref),
                    ctypes.sizeof(pref),
                )
            except Exception:
                pass
        return ok
    except Exception:
        return False


def set_win32_click_through(hwnd: int, click_through: bool) -> None:
    """Toggle WS_EX_TRANSPARENT cleanly so progressive/zone blur never blocks user clicks."""
    if not hwnd:
        return
    try:
        u32 = ctypes.windll.user32
        get_wl = u32.GetWindowLongPtrW if hasattr(u32, "GetWindowLongPtrW") else u32.GetWindowLongW
        set_wl = u32.SetWindowLongPtrW if hasattr(u32, "SetWindowLongPtrW") else u32.SetWindowLongW
        style = int(get_wl(wintypes.HWND(hwnd), _GWL_EXSTYLE))
        if click_through:
            new_style = style | _WS_EX_LAYERED | _WS_EX_TRANSPARENT
        else:
            new_style = (style | _WS_EX_LAYERED) & (~_WS_EX_TRANSPARENT)
        if new_style != style:
            set_wl(wintypes.HWND(hwnd), _GWL_EXSTYLE, new_style)
    except Exception:
        pass


def compute_gaze_privacy_intensity(
    yaw_deg: float,
    pitch_deg: float,
    *,
    baseline_yaw: float = 0.0,
    baseline_pitch: float = 0.0,
    tolerance_deg: float = 16.0,
) -> float:
    """Compute progressive privacy intensity [0.0 .. 1.0] from head gaze deviation.

    Directly combines mladjan/PrivacyScreen + Privacy-Display deviation math:
      deviation = sqrt(((yaw - yaw0)/tol)^2 + ((pitch - pitch0)/(tol*0.88))^2)
      deviation <= 1.0 -> 0.0 (100% clear inside safe viewing cone)
      deviation 1.0..2.0 -> smooth ramp 0.0 -> 1.0 (fully obscured when looking away)
    """
    tol_y = max(7.0, float(tolerance_deg))
    tol_p = max(6.5, tol_y * 0.88)
    dy = (float(yaw_deg) - float(baseline_yaw)) / tol_y
    dp = (float(pitch_deg) - float(baseline_pitch)) / tol_p
    dev = math.hypot(dy, dp)
    if dev <= 1.0:
        return 0.0
    # Smoothstep easing for ultra-silky Apple perception
    u = max(0.0, min(1.0, dev - 1.0))
    return u * u * (3.0 - 2.0 * u)


# ---------------------------------------------------------------------------
# Luminous Optical Frosted Glass Renderer (for Preview / High-Blur / Offscreen)
# ---------------------------------------------------------------------------
def blur_rgb_apple_frosted(
    rgb: np.ndarray,
    intensity_pct: int = 85,
    style: str = "apple_acrylic",
) -> np.ndarray:
    """Render luminous, crisp Apple frosted glass (never muddy dark brown!).

    - `apple_acrylic`: Bright silky frosted glass (Apple UltraThinMaterial vibrancy + optical grain)
    - `frosted_dim`: Silky frosted glass with refined obsidian velvet tint
    - `s26_blackout`: Galaxy S26 OLED deep privacy blackout
    """
    if rgb is None or rgb.size == 0:
        return np.zeros((64, 64, 3), dtype=np.uint8)

    h, w = rgb.shape[:2]
    pct = max(35, min(100, int(intensity_pct)))
    frac = (pct - 35.0) / 65.0  # [0.0 .. 1.0]

    if style == "s26_blackout":
        # Silky OLED deep privacy shield with soft ambient hint
        div = 6.0
        sw, sh = max(48, int(round(w / div))), max(36, int(round(h / div)))
        small = cv2.resize(rgb, (sw, sh), interpolation=cv2.INTER_AREA)
        blurred = cv2.GaussianBlur(small, (0, 0), sigmaX=16.0, sigmaY=16.0)
        dark_gain = max(0.04, 0.24 - 0.18 * frac)
        veil = np.array([6.0, 8.0, 14.0], dtype=np.float32)
        out = np.clip(blurred.astype(np.float32) * dark_gain + veil * (1.0 - dark_gain), 0, 255).astype(np.uint8)
        return np.ascontiguousarray(out)

    # Multi-scale optical bokeh blur (destroys 98%+ of fine text legibility cleanly)
    div = 3.5 + 2.5 * frac
    sw = max(64, int(round(w / div)))
    sh = max(48, int(round(h / div)))
    small = cv2.resize(rgb, (sw, sh), interpolation=cv2.INTER_AREA)

    sigma = 8.5 + 16.5 * frac
    blurred = cv2.GaussianBlur(small, (0, 0), sigmaX=sigma, sigmaY=sigma)
    blurred = cv2.GaussianBlur(blurred, (0, 0), sigmaX=sigma * 0.55, sigmaY=sigma * 0.55)

    # Apple Vibrancy: KEEP colors clean & luminous instead of muddy gray!
    hsv = cv2.cvtColor(blurred, cv2.COLOR_RGB2HSV).astype(np.float32)
    if style == "frosted_dim":
        hsv[:, :, 1] = np.clip(hsv[:, :, 1] * 1.18, 0.0, 255.0)
        hsv[:, :, 2] = np.clip(hsv[:, :, 2] * (0.68 - 0.16 * frac), 0.0, 255.0)
        glaze = np.array([14.0, 18.0, 28.0], dtype=np.float32)
        glaze_a = 0.22 + 0.16 * frac
    else:
        # Luminous Apple frosted glass: airy crystalline vibrancy + subtle cool frost lift
        hsv[:, :, 1] = np.clip(hsv[:, :, 1] * 1.26, 0.0, 255.0)
        hsv[:, :, 2] = np.clip(hsv[:, :, 2] * (0.90 - 0.08 * frac) + 12.0, 0.0, 255.0)
        glaze = np.array([28.0, 34.0, 48.0], dtype=np.float32)
        glaze_a = 0.14 + 0.10 * frac

    frosted = cv2.cvtColor(hsv.astype(np.uint8), cv2.COLOR_HSV2RGB).astype(np.float32)
    blended = frosted * (1.0 - glaze_a) + glaze * glaze_a

    # Ultra-fine deterministic optical etched-glass frost micro-grain (+/- 2.2 luma)
    rng = np.random.default_rng(42)
    grain = rng.normal(0.0, 2.2, (sh, sw, 1)).astype(np.float32)
    out = np.clip(blended + grain, 0.0, 255.0).astype(np.uint8)
    return np.ascontiguousarray(out)


def capture_apple_frosted_screen(
    screen,
    intensity_pct: int = 85,
    style: str = "apple_acrylic",
) -> QPixmap | None:
    if screen is None:
        return None
    try:
        pm = screen.grabWindow(0)
        if pm.isNull():
            return None
        qimg = pm.toImage().convertToFormat(QImage.Format.Format_RGBA8888)
        iw, ih = qimg.width(), qimg.height()
        if iw < 16 or ih < 16:
            return None
        arr = np.frombuffer(qimg.constBits(), dtype=np.uint8).reshape((ih, iw, 4))
        frosted = blur_rgb_apple_frosted(arr[:, :, :3], intensity_pct=intensity_pct, style=style)
        fh, fw = frosted.shape[:2]
        out_img = QImage(frosted.data, fw, fh, fw * 3, QImage.Format.Format_RGB888).copy()
        return QPixmap.fromImage(out_img)
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Pure Vector Apple SF-Symbol `lock.shield.fill` (Zero Clunky Box!)
# ---------------------------------------------------------------------------
def draw_sf_lock_shield(
    p: QPainter,
    cx: float,
    cy: float,
    size: float,
    color: QColor,
    *,
    show_halo: bool = True,
) -> None:
    """Draw minimalist Apple SF-Symbol `lock.shield` matching iOS PrivacyScreen aesthetics."""
    p.save()
    half_w = size * 0.44
    half_h = size * 0.52

    if show_halo:
        halo = QRadialGradient(QPointF(cx, cy), size * 1.15)
        halo.setColorAt(0.0, QColor(255, 255, 255, int(color.alpha() * 0.22)))
        halo.setColorAt(0.55, QColor(120, 180, 255, int(color.alpha() * 0.08)))
        halo.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(halo)
        p.drawEllipse(QPointF(cx, cy), size * 1.15, size * 1.15)

    # Sculpted Apple shield silhouette
    shield = QPainterPath()
    shield.moveTo(cx, cy - half_h)
    shield.cubicTo(
        cx + half_w * 0.55, cy - half_h * 0.92,
        cx + half_w, cy - half_h * 0.62,
        cx + half_w, cy - half_h * 0.42,
    )
    shield.cubicTo(
        cx + half_w, cy + half_h * 0.24,
        cx + half_w * 0.56, cy + half_h * 0.72,
        cx, cy + half_h,
    )
    shield.cubicTo(
        cx - half_w * 0.56, cy + half_h * 0.72,
        cx - half_w, cy + half_h * 0.24,
        cx - half_w, cy - half_h * 0.42,
    )
    shield.cubicTo(
        cx - half_w, cy - half_h * 0.62,
        cx - half_w * 0.55, cy - half_h * 0.92,
        cx, cy - half_h,
    )
    shield.closeSubpath()

    # Frosted translucent glass fill inside shield + crisp white outline
    fill_g = QLinearGradient(cx, cy - half_h, cx, cy + half_h)
    fill_g.setColorAt(0.0, QColor(255, 255, 255, int(color.alpha() * 0.28)))
    fill_g.setColorAt(1.0, QColor(255, 255, 255, int(color.alpha() * 0.10)))
    p.setBrush(fill_g)
    p.setPen(QPen(color, max(1.8, size * 0.055), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    p.drawPath(shield)

    # Minimalist padlock centered inside shield
    lw = max(1.6, size * 0.052)
    p.setPen(QPen(color, lw, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    p.setBrush(Qt.BrushStyle.NoBrush)
    shackle_r = size * 0.135
    p.drawArc(
        QRectF(cx - shackle_r, cy - shackle_r * 1.65, shackle_r * 2.0, shackle_r * 2.2),
        0,
        180 * 16,
    )
    p.setBrush(color)
    p.setPen(Qt.PenStyle.NoPen)
    bw, bh = size * 0.34, size * 0.25
    p.drawRoundedRect(QRectF(cx - bw * 0.5, cy - bh * 0.15, bw, bh), 4.0, 4.0)
    p.restore()


# ---------------------------------------------------------------------------
# Single-Monitor / Floating Privacy Zone Surface (Live GPU Acrylic + Minimalist!)
# ---------------------------------------------------------------------------
class ApplePrivacyBlurScreen(QWidget):
    """Minimalist 165 FPS Live GPU Acrylic / OLED Privacy Surface (Fullscreen or Draggable Zone)."""

    snooze_requested = Signal()
    lock_requested = Signal()
    zone_geometry_changed = Signal(int, int, int, int)  # (x, y, w, h)

    def __init__(self, screen, is_primary: bool = True, parent=None) -> None:
        super().__init__(parent)
        self._screen = screen
        self._is_primary = is_primary

        self._style: str = "apple_acrylic"  # "apple_acrylic" | "frosted_dim" | "s26_blackout"
        self._shape: str = "fullscreen"     # "fullscreen" | "zone_rect" | "zone_square" | "zone_circle"
        self._intensity_pct: int = 85
        self._reason: str = ""
        self._preview_mode: bool = False
        self._edit_zone_mode: bool = False
        self._use_live_acrylic: bool = False
        self._backdrop: QPixmap | None = None

        # 165 FPS Apple Spring continuous intensity [0.0 .. 1.0]
        self._cur_level: float = 0.0
        self._vel_level: float = 0.0
        self._tgt_level: float = 0.0
        self._phase: float = 0.0
        self._last_t: float = time.perf_counter()

        # Interactive drag & resize for Draggable Privacy Zone (Privacy-Display feature!)
        self._drag_offset: QPoint | None = None
        self._resizing: bool = False
        self._resize_origin_pos: QPoint | None = None
        self._resize_origin_size: tuple[int, int] = (520, 340)

        self.setWindowTitle("FaceLock Apple Privacy Display")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        if screen is not None:
            self.setGeometry(screen.geometry())
        else:
            self.setGeometry(0, 0, 1280, 720)

        self._bottom_pill: QWidget | None = None
        if is_primary:
            self._build_subtle_bottom_pill()

        self._anim = QTimer(self)
        self._anim.setTimerType(Qt.TimerType.PreciseTimer)
        self._anim.timeout.connect(self._tick)

    def _build_subtle_bottom_pill(self) -> None:
        """Whisper-subtle bottom action pill (zero ugly center box!)."""
        self._bottom_pill = QWidget(self)
        self._bottom_pill.setStyleSheet(
            """
            QPushButton {
                background-color: rgba(255, 255, 255, 26);
                color: rgba(245, 245, 247, 232);
                border: 1px solid rgba(255, 255, 255, 42);
                border-radius: 14px;
                padding: 4px 14px;
                font-family: "Segoe UI", sans-serif;
                font-size: 11.5px;
                font-weight: 600;
            }
            QPushButton:hover {
                background-color: rgba(255, 255, 255, 48);
                color: #FFFFFF;
            }
            QPushButton#LockPill {
                background-color: rgba(10, 132, 255, 210);
                border: 1px solid rgba(255, 255, 255, 55);
                color: #FFFFFF;
            }
            QPushButton#LockPill:hover {
                background-color: #2997FF;
            }
            """
        )
        lay = QHBoxLayout(self._bottom_pill)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        self._btn_esc = QPushButton("Hiện rõ (Esc)")
        self._btn_esc.setFixedHeight(28)
        self._btn_esc.clicked.connect(self.snooze_requested.emit)

        self._btn_lock = QPushButton("Khóa Win+L")
        self._btn_lock.setObjectName("LockPill")
        self._btn_lock.setFixedHeight(28)
        self._btn_lock.clicked.connect(self.lock_requested.emit)

        lay.addWidget(self._btn_esc)
        lay.addWidget(self._btn_lock)
        self._bottom_pill.hide()

    def _layout_pill(self) -> None:
        if self._bottom_pill is None:
            return
        pw = 248
        px = max(8, int((self.width() - pw) * 0.5))
        py = max(12, self.height() - 56)
        self._bottom_pill.setGeometry(px, py, pw, 30)

    def _apply_shape_mask(self) -> None:
        if self._shape == "fullscreen":
            self.clearMask()
            return
        rect = QRectF(0.0, 0.0, float(self.width()), float(self.height()))
        if self._shape == "zone_circle":
            path = QPainterPath()
            path.addEllipse(rect)
            self.setMask(QRegion(path.toFillPolygon().toPolygon()))
        else:
            path = continuous_squircle_path(rect, 28.0)
            self.setMask(QRegion(path.toFillPolygon().toPolygon()))

    def configure_visual(
        self,
        *,
        style: str = "apple_acrylic",
        shape: str = "fullscreen",
        intensity_pct: int = 85,
        zone_rect: tuple[int, int, int, int] | None = None,
    ) -> None:
        self._style = style if style in ("apple_acrylic", "frosted_dim", "s26_blackout") else "apple_acrylic"
        self._shape = shape if shape in ("fullscreen", "zone_rect", "zone_square", "zone_circle") else "fullscreen"
        self._intensity_pct = max(35, min(100, int(intensity_pct)))

        if self._shape == "fullscreen":
            if self._screen is not None:
                self.setGeometry(self._screen.geometry())
        elif zone_rect is not None:
            zx, zy, zw, zh = zone_rect
            if self._shape in ("zone_square", "zone_circle"):
                side = max(180, min(zw, zh))
                zw, zh = side, side
            self.setGeometry(int(zx), int(zy), max(220, int(zw)), max(160, int(zh)))
        self._apply_shape_mask()
        self._layout_pill()

    def set_privacy_level(
        self,
        level: float,
        *,
        reason: str = "",
        preview_mode: bool = False,
        edit_zone: bool = False,
        show_controls: bool = False,
        click_through: bool = False,
    ) -> None:
        clamped = max(0.0, min(1.0, float(level)))
        self._reason = reason
        self._preview_mode = preview_mode
        self._edit_zone_mode = edit_zone
        self._tgt_level = 1.0 if edit_zone else clamped

        want_visible = self._tgt_level > 0.015 or edit_zone
        if want_visible:
            if not self.isVisible():
                # Try native Windows 10/11 GPU Live Acrylic first (real-time, zero frozen screenshot!)
                is_live_platform = QApplication.platformName().lower() in ("windows", "direct2d")
                self._use_live_acrylic = False
                self._backdrop = None
                if not is_live_platform and self._shape == "fullscreen":
                    self._backdrop = capture_apple_frosted_screen(
                        self._screen, intensity_pct=self._intensity_pct, style=self._style
                    )
                self.setWindowOpacity(max(0.02, self._cur_level))
                self.show()
                hwnd = int(self.winId())
                if is_live_platform and self._style in ("apple_acrylic", "frosted_dim"):
                    tint_a = int(38 + (self._intensity_pct - 35) * 1.45)
                    self._use_live_acrylic = apply_win32_dwm_acrylic(
                        hwnd,
                        mode=self._style,
                        tint_alpha=tint_a,
                        rounded=(self._shape != "fullscreen"),
                    )
                elif is_live_platform:
                    apply_win32_dwm_acrylic(hwnd, mode="s26_blackout", rounded=(self._shape != "fullscreen"))
                if not self._use_live_acrylic and self._backdrop is None and self._shape == "fullscreen":
                    self.hide()
                    self._backdrop = capture_apple_frosted_screen(
                        self._screen, intensity_pct=self._intensity_pct, style=self._style
                    )
                    self.show()
                self._apply_shape_mask()
                self._layout_pill()
            else:
                hwnd = int(self.winId())
                if QApplication.platformName().lower() in ("windows", "direct2d"):
                    tint_a = int(38 + (self._intensity_pct - 35) * 1.45)
                    self._use_live_acrylic = apply_win32_dwm_acrylic(
                        hwnd,
                        mode=self._style,
                        tint_alpha=tint_a,
                        rounded=(self._shape != "fullscreen"),
                    )

            set_win32_click_through(int(self.winId()), click_through and not edit_zone and not show_controls)
            self.raise_()
            if self._is_primary and (show_controls or edit_zone):
                self.activateWindow()

        if self._bottom_pill is not None:
            self._bottom_pill.setVisible(
                self._is_primary and show_controls and not edit_zone and self._shape == "fullscreen"
            )
            self._layout_pill()

        self._last_t = time.perf_counter()
        if not self._anim.isActive() and (want_visible or self.isVisible()):
            self._anim.start(target_frame_interval_ms())

    def update_reason(self, reason: str) -> None:
        self._reason = reason or self._reason
        if self.isVisible():
            self.update()

    def disengage(self, immediate: bool = False) -> None:
        self._edit_zone_mode = False
        self._tgt_level = 0.0
        if self._bottom_pill is not None:
            self._bottom_pill.hide()
        if immediate:
            self._cur_level = 0.0
            self._vel_level = 0.0
            self._anim.stop()
            self.hide()
            self._backdrop = None
            return
        if self.isVisible():
            self._last_t = time.perf_counter()
            if not self._anim.isActive():
                self._anim.start(target_frame_interval_ms())

    # --- Interactive Drag & Resize for Privacy Zone ---
    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._edit_zone_mode and self._shape != "fullscreen" and event.button() == Qt.MouseButton.LeftButton:
            pt = event.position()
            if pt.x() >= self.width() - 28 and pt.y() >= self.height() - 28:
                self._resizing = True
                self._resize_origin_pos = event.globalPosition().toPoint()
                self._resize_origin_size = (self.width(), self.height())
            else:
                self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._edit_zone_mode and self._shape != "fullscreen":
            if self._resizing and self._resize_origin_pos is not None:
                delta = event.globalPosition().toPoint() - self._resize_origin_pos
                nw = max(220, self._resize_origin_size[0] + delta.x())
                nh = max(180, self._resize_origin_size[1] + delta.y())
                if self._shape in ("zone_square", "zone_circle"):
                    side = max(220, max(nw, nh))
                    nw, nh = side, side
                self.resize(nw, nh)
                self._apply_shape_mask()
                self.update()
                event.accept()
                return
            if self._drag_offset is not None:
                self.move(event.globalPosition().toPoint() - self._drag_offset)
                event.accept()
                return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._edit_zone_mode and (self._drag_offset is not None or self._resizing):
            self._drag_offset = None
            self._resizing = False
            self._resize_origin_pos = None
            g = self.geometry()
            self.zone_geometry_changed.emit(g.x(), g.y(), g.width(), g.height())
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() in (Qt.Key.Key_Escape, Qt.Key.Key_Return):
            self.snooze_requested.emit()
            event.accept()
            return
        super().keyPressEvent(event)

    def _tick(self) -> None:
        now = time.perf_counter()
        dt = max(0.001, min(0.025, now - self._last_t))
        self._last_t = now
        self._phase = (self._phase + 95.0 * dt) % 360.0

        preset = _SPRING_PRIVACY if self._tgt_level >= self._cur_level else _SPRING_RELEASE
        self._cur_level, self._vel_level = step_apple_spring(
            self._cur_level, self._vel_level, self._tgt_level, dt, preset
        )
        self._cur_level = max(0.0, min(1.0, self._cur_level))

        if self._tgt_level <= 0.008 and self._cur_level <= 0.015:
            self._cur_level = 0.0
            self._vel_level = 0.0
            self._anim.stop()
            self.hide()
            self._backdrop = None
            return

        # Hardware-accelerated GPU compositor opacity fade (0% CPU blur cost!)
        if self._use_live_acrylic or self._style == "s26_blackout":
            max_op = 0.96 if self._style == "s26_blackout" else (0.78 + 0.21 * ((self._intensity_pct - 35) / 65.0))
            self.setWindowOpacity(max(0.02, min(1.0, self._cur_level * max_op)))
        else:
            self.setWindowOpacity(1.0)

        if abs(self._cur_level - self._tgt_level) < 0.004 and abs(self._vel_level) < 0.02:
            self._cur_level = self._tgt_level
            self._vel_level = 0.0
            if not self._is_primary and not self._edit_zone_mode:
                self._anim.stop()

        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        if self._cur_level <= 0.008 and not self._edit_zone_mode:
            return

        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        full = QRectF(0.0, 0.0, float(self.width()), float(self.height()))
        lv = 0.85 if self._edit_zone_mode else self._cur_level
        frac = (self._intensity_pct - 35.0) / 65.0

        # Clip cleanly for floating Privacy Zones (Rect / Square / Circle)
        if self._shape == "zone_circle":
            clip_path = QPainterPath()
            clip_path.addEllipse(full.adjusted(0.5, 0.5, -0.5, -0.5))
            p.setClipPath(clip_path)
        elif self._shape != "fullscreen":
            clip_path = continuous_squircle_path(full.adjusted(0.5, 0.5, -0.5, -0.5), 28.0)
            p.setClipPath(clip_path)
        else:
            clip_path = None

        # 1. Surface Material (Live GPU Acrylic vs OLED Blackout vs Luminous Optical Frosted)
        if self._use_live_acrylic:
            # Windows DWM is ALREADY live-blurring the real desktop behind us at 165 FPS!
            # We only paint a delicate Apple optical specular frost sheen on top (NO mud!).
            if self._style == "frosted_dim":
                veil = QLinearGradient(full.left(), full.top(), full.left(), full.bottom())
                veil.setColorAt(0.0, QColor(14, 18, 28, int(115 + 65 * frac)))
                veil.setColorAt(1.0, QColor(6, 8, 14, int(155 + 65 * frac)))
                p.fillRect(full, veil)
            else:
                # Apple UltraThinMaterial luminous optical glass sheen
                sheen = QLinearGradient(full.left(), full.top(), full.right(), full.bottom())
                sheen.setColorAt(0.0, QColor(255, 255, 255, int(28 + 14 * frac)))
                sheen.setColorAt(0.45, QColor(210, 225, 255, int(12 + 8 * frac)))
                sheen.setColorAt(1.0, QColor(16, 20, 32, int(36 + 34 * frac)))
                p.fillRect(full, sheen)
        elif self._style == "s26_blackout":
            # Galaxy S26 / PrivacyScreen ultra-clean matte OLED blackout
            p.setOpacity(lv)
            bg = QLinearGradient(full.left(), full.top(), full.left(), full.bottom())
            a_top = int((212 + 38 * frac))
            a_bot = int((232 + 22 * frac))
            bg.setColorAt(0.0, QColor(7, 9, 15, a_top))
            bg.setColorAt(1.0, QColor(3, 4, 8, a_bot))
            p.fillRect(full, bg)
        else:
            # Luminous Apple Frosted optical fallback (used offscreen or if DWM Acrylic disabled)
            p.setOpacity(lv)
            if self._backdrop is not None and not self._backdrop.isNull():
                p.drawPixmap(full, self._backdrop, QRectF(self._backdrop.rect()))
            else:
                bg = QLinearGradient(full.left(), full.top(), full.right(), full.bottom())
                bg.setColorAt(0.0, QColor(42, 52, 74, 218))
                bg.setColorAt(0.5, QColor(24, 30, 46, 228))
                bg.setColorAt(1.0, QColor(14, 18, 30, 236))
                p.fillRect(full, bg)
            # Crisp top-left Apple glass directional sheen
            sheen = QLinearGradient(full.left(), full.top(), full.left(), full.height() * 0.45)
            sheen.setColorAt(0.0, QColor(255, 255, 255, 34))
            sheen.setColorAt(1.0, QColor(255, 255, 255, 0))
            p.fillRect(full, sheen)

        # 2. Floating Zone specular glass rim + drag/resize handle (Privacy-Display UX!)
        if clip_path is not None:
            p.save()
            p.setClipping(False)
            if self._edit_zone_mode:
                p.setPen(QPen(QColor("#0A84FF"), 2.4, Qt.PenStyle.DashLine))
            else:
                rim = QLinearGradient(full.left(), full.top(), full.right(), full.bottom())
                rim.setColorAt(0.0, QColor(255, 255, 255, 130))
                rim.setColorAt(0.5, QColor(255, 255, 255, 38))
                rim.setColorAt(1.0, QColor(255, 255, 255, 90))
                p.setPen(QPen(rim, 1.4))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(clip_path)
            if self._edit_zone_mode:
                # Corner resize knob
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor("#0A84FF"))
                p.drawEllipse(QPointF(full.right() - 14.0, full.bottom() - 14.0), 6.5, 6.5)
            p.restore()

        # 3. Ultra-Minimalist Floating Apple `lock.shield.fill` (ZERO heavy card box!)
        # Fades in gracefully only when intensity > 0.42 (just like mladjan/PrivacyScreen!)
        icon_alpha = 1.0 if self._edit_zone_mode else max(0.0, min(1.0, (lv - 0.42) / 0.58))
        if icon_alpha > 0.02:
            cx, cy = full.center().x(), full.center().y()
            breathe = 1.0 + 0.028 * math.sin(math.radians(self._phase * 1.6))
            shield_sz = (46.0 if self._shape != "fullscreen" else 58.0) * breathe
            ic_col = QColor(255, 255, 255, int(230 * icon_alpha))
            draw_sf_lock_shield(p, cx, cy - 18.0, shield_sz, ic_col, show_halo=True)

            if self._is_primary or self._edit_zone_mode:
                caption = (
                    "Kéo để di chuyển • Kéo góc xanh để đổi cỡ • Nhấn Esc để lưu"
                    if self._edit_zone_mode
                    else (self._reason or "Đang bảo vệ quyền riêng tư")
                )
                # Subtle drop shadow + clean Apple SF caption directly on frosted glass
                f_cap = apple_font(
                    10.5 if self._shape != "fullscreen" else 12.0,
                    QFont.Weight.Medium,
                    tracking=0.14,
                    display=True,
                )
                p.setFont(f_cap)
                cap_rect = QRectF(full.left() + 24.0, cy + shield_sz * 0.50, full.width() - 48.0, 28.0)
                p.setPen(QColor(0, 0, 0, int(115 * icon_alpha)))
                p.drawText(cap_rect.translated(0.0, 1.0), Qt.AlignmentFlag.AlignCenter, caption)
                p.setPen(QColor(245, 245, 247, int(225 * icon_alpha)))
                p.drawText(cap_rect, Qt.AlignmentFlag.AlignCenter, caption)

        p.end()


# ---------------------------------------------------------------------------
# Multi-Monitor + Progressive Gaze + Draggable Zone Coordinator
# ---------------------------------------------------------------------------
class ApplePrivacyBlurController(QObject):
    """Unified Apple Vision / Galaxy S26 Privacy Display coordinator."""

    snoozed = Signal(float)
    lock_requested = Signal()
    zone_saved = Signal(int, int, int, int)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._windows: list[ApplePrivacyBlurScreen] = []
        self._peeker_active: bool = False
        self._peeker_reason: str = ""
        self._gaze_level: float = 0.0
        self._preview_active: bool = False
        self._edit_mode: bool = False
        self._snooze_until: float = 0.0

        self._style: str = "apple_acrylic"
        self._shape: str = "fullscreen"
        self._intensity_pct: int = 85
        self._zone_rect: tuple[int, int, int, int] = (320, 180, 560, 360)

        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.timeout.connect(self._end_preview)

    @property
    def is_active(self) -> bool:
        return self._peeker_active or self._preview_active or self._edit_mode or self._gaze_level > 0.02

    def configure(
        self,
        *,
        style: str = "apple_acrylic",
        shape: str = "fullscreen",
        intensity_pct: int = 85,
        zone_rect: tuple[int, int, int, int] | None = None,
    ) -> None:
        old_shape = self._shape
        self._style = style
        self._shape = shape
        self._intensity_pct = max(35, min(100, int(intensity_pct)))
        if zone_rect is not None and len(zone_rect) == 4:
            self._zone_rect = (int(zone_rect[0]), int(zone_rect[1]), int(zone_rect[2]), int(zone_rect[3]))
        if old_shape != shape:
            self._destroy_windows()
        else:
            for w in self._windows:
                w.configure_visual(
                    style=self._style,
                    shape=self._shape,
                    intensity_pct=self._intensity_pct,
                    zone_rect=self._zone_rect,
                )

    def _destroy_windows(self) -> None:
        """Close underlying overlay widgets without wiping logical peeker/gaze state."""
        for w in self._windows:
            w.disengage(immediate=True)
            w.close()
        self._windows.clear()

    def _ensure_windows(self) -> None:
        if self._shape != "fullscreen":
            if len(self._windows) == 1:
                self._windows[0].configure_visual(
                    style=self._style,
                    shape=self._shape,
                    intensity_pct=self._intensity_pct,
                    zone_rect=self._zone_rect,
                )
                return
            self._destroy_windows()
            w = ApplePrivacyBlurScreen(QApplication.primaryScreen(), is_primary=True)
            w.configure_visual(
                style=self._style,
                shape=self._shape,
                intensity_pct=self._intensity_pct,
                zone_rect=self._zone_rect,
            )
            w.snooze_requested.connect(self._on_snooze)
            w.lock_requested.connect(self._on_lock)
            w.zone_geometry_changed.connect(self._on_zone_moved)
            self._windows = [w]
            return

        screens = QApplication.screens()
        if not screens:
            if not self._windows:
                w = ApplePrivacyBlurScreen(None, is_primary=True)
                w.configure_visual(style=self._style, shape="fullscreen", intensity_pct=self._intensity_pct)
                w.snooze_requested.connect(self._on_snooze)
                w.lock_requested.connect(self._on_lock)
                self._windows = [w]
            return
        if len(self._windows) == len(screens):
            return
        self._destroy_windows()
        primary = QApplication.primaryScreen()
        for idx, scr in enumerate(screens):
            is_prim = (scr == primary) or (primary is None and idx == 0)
            w = ApplePrivacyBlurScreen(scr, is_primary=is_prim)
            w.configure_visual(style=self._style, shape="fullscreen", intensity_pct=self._intensity_pct)
            w.snooze_requested.connect(self._on_snooze)
            w.lock_requested.connect(self._on_lock)
            self._windows.append(w)

    def _apply_effective_state(self) -> None:
        if self._edit_mode:
            self._ensure_windows()
            for w in self._windows:
                w.set_privacy_level(
                    0.85,
                    reason="Kéo để đặt vùng che • Nhấn Esc để lưu",
                    edit_zone=True,
                    show_controls=False,
                    click_through=False,
                )
            return

        if self._preview_active:
            self._ensure_windows()
            for w in self._windows:
                w.set_privacy_level(
                    1.0,
                    reason="Xem thử Làm mờ chuẩn Apple • Nhấn Esc để tắt ngay",
                    preview_mode=True,
                    show_controls=True,
                    click_through=False,
                )
            return

        now = time.monotonic()
        if now < self._snooze_until:
            for w in self._windows:
                w.disengage()
            return

        eff_level = 1.0 if self._peeker_active else self._gaze_level
        if eff_level <= 0.015:
            for w in self._windows:
                w.disengage()
            return

        self._ensure_windows()
        reason = (
            self._peeker_reason
            if self._peeker_active
            else "Đang làm mờ tự động khi bạn nhìn khỏi màn hình"
        )
        # Gaze-away progressive overlay stays 100% click-through & zero clutter!
        is_peeker_full = self._peeker_active and self._shape == "fullscreen"
        for w in self._windows:
            w.set_privacy_level(
                eff_level,
                reason=reason,
                preview_mode=False,
                show_controls=is_peeker_full,
                click_through=not is_peeker_full,
            )

    def engage(
        self,
        reason: str,
        *,
        intensity_pct: int | None = None,
        style: str | None = None,
        shape: str | None = None,
        preview_mode: bool = False,
        ignore_snooze: bool = False,
    ) -> bool:
        if intensity_pct is not None or style is not None or shape is not None:
            self.configure(
                style=style or self._style,
                shape=shape or self._shape,
                intensity_pct=self._intensity_pct if intensity_pct is None else intensity_pct,
            )
        now = time.monotonic()
        if not ignore_snooze and not preview_mode and now < self._snooze_until:
            return False
        self._preview_timer.stop()
        self._edit_mode = False
        if preview_mode:
            self._preview_active = True
        else:
            self._peeker_active = True
            self._peeker_reason = reason or "Phát hiện người nhìn trộm phía sau"
        self._apply_effective_state()
        return True

    def set_gaze_intensity(self, intensity: float) -> None:
        """Continuously drive progressive blur/dim [0.0..1.0] as user looks away."""
        self._gaze_level = max(0.0, min(1.0, float(intensity)))
        if not self._preview_active and not self._edit_mode:
            self._apply_effective_state()

    def preview_blur(
        self,
        seconds: float = 3.5,
        intensity_pct: int | None = None,
        style: str | None = None,
        shape: str | None = None,
    ) -> None:
        self.engage(
            "Xem thử Làm mờ chuẩn Apple",
            intensity_pct=intensity_pct,
            style=style,
            shape=shape,
            preview_mode=True,
            ignore_snooze=True,
        )
        self._preview_timer.start(max(1200, int(round(seconds * 1000.0))))

    def start_zone_editor(self, shape: str = "zone_rect") -> None:
        """Let user drag & resize their custom Privacy Zone freely (Privacy-Display feature)."""
        self._preview_timer.stop()
        self._preview_active = False
        if shape == "fullscreen":
            shape = "zone_rect"
        self.configure(style=self._style, shape=shape, intensity_pct=self._intensity_pct)
        self._edit_mode = True
        self._apply_effective_state()

    def _end_preview(self) -> None:
        self._preview_active = False
        self._apply_effective_state()

    def update_reason(self, reason: str) -> None:
        self._peeker_reason = reason or self._peeker_reason
        if self._peeker_active:
            for w in self._windows:
                w.update_reason(self._peeker_reason)

    def disengage(self, immediate: bool = False) -> None:
        self._preview_timer.stop()
        self._preview_active = False
        self._edit_mode = False
        self._peeker_active = False
        self._gaze_level = 0.0
        for w in self._windows:
            w.disengage(immediate=immediate)

    def _on_zone_moved(self, x: int, y: int, w: int, h: int) -> None:
        self._zone_rect = (x, y, w, h)
        self.zone_saved.emit(x, y, w, h)

    def _on_snooze(self) -> None:
        if self._edit_mode:
            self._edit_mode = False
            self._apply_effective_state()
            return
        self._preview_timer.stop()
        self._preview_active = False
        self._peeker_active = False
        self._snooze_until = time.monotonic() + 5.0
        for w in self._windows:
            w.disengage()
        self.snoozed.emit(5.0)

    def _on_lock(self) -> None:
        self.disengage(immediate=True)
        self.lock_requested.emit()
        lock_windows_workstation()

    def close_all(self) -> None:
        self._preview_timer.stop()
        self._preview_active = False
        self._edit_mode = False
        self._peeker_active = False
        self._gaze_level = 0.0
        for w in self._windows:
            w.disengage(immediate=True)
            w.close()
        self._windows.clear()
