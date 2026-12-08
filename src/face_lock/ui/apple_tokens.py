"""Apple iOS 26 / macOS 26 Tahoe Liquid Glass Design System Tokens & Render Primitives.

Built strictly from Apple Human Interface Guidelines & WWDC25 Liquid Glass rules:
- Role-named semantic tokens (zero hardcoded colors/radii scattered in views)
- Concentric shape system & Apple continuous-curvature squircles
- Live desktop background refraction clipped strictly INSIDE the floating glass control
  (NEVER darkening or covering the rest of the screen!)
- Two-tier subtle layered shadows (contact + soft ambient) — no heavy fog or neon RGB
- Authentic Apple iOS 17-26 Gen-3 spring physics (.snappy, .smooth, .bouncy) at 165 FPS
- Crisp vector SF-Symbol-grade glyphs (zero tacky emojis inside floating glass controls)
"""

from __future__ import annotations

from dataclasses import dataclass
import math
import time

import cv2
import numpy as np
from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontDatabase,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)


# ------------------------------------------------------------------
# 1. Role-Named Semantic Color Tokens (Apple Dark Vibrancy Palette)
# ------------------------------------------------------------------
class AppleColors:
    # Liquid Glass smoked-obsidian vibrancy veil over live refracted desktop
    GLASS_TINT_TOP = QColor(36, 38, 46, 198)
    GLASS_TINT_MID = QColor(16, 17, 22, 214)
    GLASS_TINT_BOTTOM = QColor(8, 9, 13, 226)

    # Fallback when live screen capture is unavailable (e.g., offscreen tests)
    GLASS_FALLBACK_TOP = QColor(32, 34, 42, 240)
    GLASS_FALLBACK_MID = QColor(15, 16, 21, 246)
    GLASS_FALLBACK_BOTTOM = QColor(7, 8, 12, 250)

    # Optical specular rim refraction (directional top-left light source)
    SPECULAR_BRIGHT = QColor(255, 255, 255, 108)
    SPECULAR_SOFT = QColor(255, 255, 255, 24)
    SPECULAR_BOUNCE = QColor(255, 255, 255, 52)
    LENSING_TOP = QColor(255, 255, 255, 26)
    LENSING_BOTTOM = QColor(255, 255, 255, 14)

    # Official Apple Dark-Mode Semantic Labels (HIG 4.5:1+ contrast)
    LABEL_PRIMARY = QColor("#F5F5F7")
    LABEL_SECONDARY = QColor(235, 235, 245, 172)
    LABEL_TERTIARY = QColor(235, 235, 245, 102)

    # Official Apple Dark-Mode System Accents (tint ONLY primary actions & state!)
    SYSTEM_BLUE = QColor("#0A84FF")
    SYSTEM_GREEN = QColor("#30D158")
    SYSTEM_RED = QColor("#FF453A")
    SYSTEM_ORANGE = QColor("#FF9F0A")
    SYSTEM_INDIGO = QColor("#5E5CE6")
    SYSTEM_TEAL = QColor("#64D2FF")

    # Vibrancy Fills on Glass (Rule: NEVER stack glass on glass!)
    FILL_TRACK = QColor(255, 255, 255, 26)
    FILL_VIBRANT = QColor(255, 255, 255, 24)
    FILL_VIBRANT_HOVER = QColor(255, 255, 255, 44)


# ------------------------------------------------------------------
# 2. Spacing & Concentric Shape System
# ------------------------------------------------------------------
class AppleSpacing:
    XXS = 2.0
    XS = 4.0
    S = 8.0
    M = 12.0
    L = 16.0
    XL = 20.0


def concentric_radius(parent_radius: float, inset: float) -> float:
    """WWDC25 concentric corner rule: inner_radius = parent_radius - padding."""
    return max(6.0, parent_radius - inset)


def capsule_radius(height: float) -> float:
    """Capsule shape radius = exactly half the element height."""
    return height * 0.5


# ------------------------------------------------------------------
# 3. Typography Tokens (Optical Sizing & Clean Tracking)
# ------------------------------------------------------------------
_RESOLVED_FONT_TEXT: str | None = None
_RESOLVED_FONT_DISPLAY: str | None = None


def _resolve_apple_ui_fonts() -> tuple[str, str]:
    global _RESOLVED_FONT_TEXT, _RESOLVED_FONT_DISPLAY
    if _RESOLVED_FONT_TEXT is not None and _RESOLVED_FONT_DISPLAY is not None:
        return _RESOLVED_FONT_TEXT, _RESOLVED_FONT_DISPLAY
    families = set(QFontDatabase.families())
    # Static Segoe UI guarantees crisp Vietnamese diacritics & weights across all Windows Qt backends
    _RESOLVED_FONT_TEXT = "Segoe UI" if "Segoe UI" in families else "Segoe UI"
    _RESOLVED_FONT_DISPLAY = (
        "Segoe UI Semibold" if "Segoe UI Semibold" in families else _RESOLVED_FONT_TEXT
    )
    return _RESOLVED_FONT_TEXT, _RESOLVED_FONT_DISPLAY


def apple_font(
    pt: float,
    weight: QFont.Weight = QFont.Weight.Medium,
    tracking: float = 0.0,
    display: bool = False,
) -> QFont:
    text_fam, disp_fam = _resolve_apple_ui_fonts()
    f = QFont(disp_fam if display else text_fam)
    f.setPointSizeF(pt)
    f.setWeight(weight)
    if abs(tracking) > 1e-4:
        f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, tracking)
    return f


# ------------------------------------------------------------------
# 4. Apple Gen-3 Spring Physics (.snappy, .smooth, .bouncy) at 165 FPS
# ------------------------------------------------------------------
@dataclass(frozen=True)
class SpringPreset:
    """Apple iOS 17-26 Gen-3 Spring (duration, bounce) -> exact (stiffness, damping)."""

    duration: float
    bounce: float

    @property
    def stiffness(self) -> float:
        omega = (2.0 * math.pi) / max(0.08, self.duration)
        return omega * omega

    @property
    def damping(self) -> float:
        omega = (2.0 * math.pi) / max(0.08, self.duration)
        zeta = max(0.35, 1.0 - self.bounce)
        return 2.0 * zeta * omega


APPLE_SPRING_SNAPPY = SpringPreset(duration=0.26, bounce=0.12)
APPLE_SPRING_SMOOTH = SpringPreset(duration=0.22, bounce=0.0)
APPLE_SPRING_BOUNCY = SpringPreset(duration=0.34, bounce=0.22)


def step_apple_spring(
    cur: float,
    vel: float,
    tgt: float,
    dt: float,
    preset: SpringPreset = APPLE_SPRING_SNAPPY,
    *,
    snap_eps: float = 0.16,
    vel_eps: float = 0.9,
) -> tuple[float, float]:
    """Framerate-independent semi-implicit Euler spring integration (165+ FPS crisp)."""
    acc = (tgt - cur) * preset.stiffness - vel * preset.damping
    vel += acc * dt
    cur += vel * dt
    if abs(tgt - cur) < snap_eps and abs(vel) < vel_eps:
        return tgt, 0.0
    return cur, vel


def target_frame_interval_ms() -> int:
    """Match high-refresh monitors at >=165 FPS (~6ms PreciseTimer)."""
    scr = QApplication.primaryScreen()
    hz = float(scr.refreshRate()) if scr is not None else 165.0
    if hz < 60.0 or hz > 360.0:
        hz = 165.0
    target_hz = max(165.0, min(240.0, hz))
    return max(4, int(round(1000.0 / target_hz)))


# ------------------------------------------------------------------
# 5. Apple Continuous-Curvature Squircle Geometry
# ------------------------------------------------------------------
def continuous_squircle_path(rect: QRectF, radius: float) -> QPainterPath:
    """Draw an Apple continuous-corner rounded rect (superellipse curvature feel).

    Falls back gracefully to a true capsule when radius approaches half the minor axis.
    """
    w = rect.width()
    h = rect.height()
    if w <= 1.0 or h <= 1.0:
        return QPainterPath()

    max_r = min(w, h) * 0.5
    r = max(0.0, min(radius, max_r))
    if r >= max_r * 0.96:
        path = QPainterPath()
        path.addRoundedRect(rect, r, r)
        return path

    # Smooth Apple continuous-corner entry extension (s = 1.12 * r)
    sx = min(w * 0.5, r * 1.12)
    sy = min(h * 0.5, r * 1.12)
    # Cubic handle factor tuned for continuous curvature transition
    c = 0.45
    cx = sx * (1.0 - c)
    cy = sy * (1.0 - c)

    l, t, ri, b = rect.left(), rect.top(), rect.right(), rect.bottom()
    p = QPainterPath()
    p.moveTo(l + sx, t)
    p.lineTo(ri - sx, t)
    p.cubicTo(ri - cx, t, ri, t + cy, ri, t + sy)
    p.lineTo(ri, b - sy)
    p.cubicTo(ri, b - cy, ri - cx, b, ri - sx, b)
    p.lineTo(l + sx, b)
    p.cubicTo(l + cx, b, l, b - cy, l, b - sy)
    p.lineTo(l, t + sy)
    p.cubicTo(l, t + cy, l + cx, t, l + sx, t)
    p.closeSubpath()
    return p


# ------------------------------------------------------------------
# 6. Localized Live Desktop Refraction (ONLY inside the Island!)
# ------------------------------------------------------------------
def capture_localized_glass_backdrop(
    screen, global_x: int, global_y: int, width: int, height: int
) -> QPixmap | None:
    """Grab ONLY the small desktop region directly behind the Island for Liquid Glass refraction.

    Never darkens or covers the rest of the desktop; executes in < 3 ms once when emerging.
    """
    if screen is None or width < 16 or height < 16:
        return None
    try:
        geo = screen.geometry()
        lx = max(0, global_x - geo.x())
        ly = max(0, global_y - geo.y())
        pm = screen.grabWindow(0, lx, ly, width, height)
        if pm.isNull():
            return None
        qimg = pm.toImage().convertToFormat(QImage.Format.Format_RGBA8888)
        iw, ih = qimg.width(), qimg.height()
        if iw < 16 or ih < 16:
            return None
        arr = np.frombuffer(qimg.constBits(), dtype=np.uint8).reshape((ih, iw, 4))
        rgb = arr[:, :, :3]
        # Downscale 3x -> optical Gaussian blur -> subtle vibrancy saturation boost
        sw, sh = max(24, iw // 3), max(24, ih // 3)
        small = cv2.resize(rgb, (sw, sh), interpolation=cv2.INTER_AREA)
        blurred = cv2.GaussianBlur(small, (0, 0), sigmaX=10.5, sigmaY=10.5)
        hsv = cv2.cvtColor(blurred, cv2.COLOR_RGB2HSV).astype(np.float32)
        hsv[:, :, 1] = np.clip(hsv[:, :, 1] * 1.24, 0, 255)  # Apple vibrancy lift
        hsv[:, :, 2] = np.clip(hsv[:, :, 2] * 0.92, 0, 255)
        vibrant = np.ascontiguousarray(cv2.cvtColor(hsv.astype(np.uint8), cv2.COLOR_HSV2RGB))
        out_img = QImage(vibrant.data, sw, sh, sw * 3, QImage.Format.Format_RGB888).copy()
        return QPixmap.fromImage(out_img)
    except Exception:
        return None


# ------------------------------------------------------------------
# 7. WWDC25 Liquid Glass Surface Renderer (Pure Floating Elegance)
# ------------------------------------------------------------------
def draw_liquid_glass_surface(
    p: QPainter,
    ir: QRectF,
    rad: float,
    backdrop: QPixmap | None = None,
    canvas_size: tuple[int, int] = (440, 268),
    accent_tint: QColor | None = None,
    hover_pos: QPointF | None = None,
    hover_strength: float = 0.0,
) -> QPainterPath:
    """Render an authentic macOS 26 Tahoe / iOS 26 Liquid Glass floating surface.

    Returns the inner clip path so callers can paint crisp content strictly inside.
    """
    shape_path = continuous_squircle_path(ir, rad)

    # Layer 1: Subtle Two-Tier Apple Shadow (contact + soft ambient elevation, zero banding!)
    p.save()
    p.setPen(Qt.PenStyle.NoPen)
    # 1a) Tight contact shadow
    p.setBrush(QColor(0, 0, 0, 28))
    p.drawPath(continuous_squircle_path(ir.adjusted(-1.0, 0.5, 1.0, 2.5), rad + 1.0))
    # 1b) Ultra-soft feathered elevation shadow (8 gentle passes)
    for step in range(8, 0, -1):
        frac = step / 8.0
        pad_x = 10.5 * frac
        pad_b = 14.0 * frac
        pad_t = 2.0 * frac
        alpha = int(255 * 0.145 * ((1.0 - frac * 0.86) ** 2.2))
        if alpha <= 0:
            continue
        p.setBrush(QColor(0, 0, 0, alpha))
        p.drawPath(
            continuous_squircle_path(
                ir.adjusted(-pad_x, -pad_t, pad_x, pad_b),
                rad + pad_x * 0.5,
            )
        )
    p.restore()

    # Layer 2: Clipped Liquid Glass Material Body (Localized Refraction + Obsidian Vibrancy)
    p.save()
    p.setClipPath(shape_path)

    if backdrop is not None and not backdrop.isNull():
        cw, ch = canvas_size
        p.drawPixmap(QRectF(0.0, 0.0, float(cw), float(ch)), backdrop, QRectF(backdrop.rect()))
        tint = QLinearGradient(ir.left(), ir.top(), ir.left(), ir.bottom())
        tint.setColorAt(0.0, AppleColors.GLASS_TINT_TOP)
        tint.setColorAt(0.38, AppleColors.GLASS_TINT_MID)
        tint.setColorAt(1.0, AppleColors.GLASS_TINT_BOTTOM)
        p.fillRect(ir, tint)
    else:
        body = QLinearGradient(ir.left(), ir.top(), ir.left(), ir.bottom())
        body.setColorAt(0.0, AppleColors.GLASS_FALLBACK_TOP)
        body.setColorAt(0.38, AppleColors.GLASS_FALLBACK_MID)
        body.setColorAt(1.0, AppleColors.GLASS_FALLBACK_BOTTOM)
        p.fillRect(ir, body)

    # Optional subtle semantic state tint ONLY for Verified (green) / Alert (red)
    if accent_tint is not None:
        ag = QRadialGradient(
            QPointF(ir.center().x(), ir.top() + ir.height() * 0.25),
            max(ir.width(), ir.height()) * 0.72,
        )
        ag.setColorAt(0.0, QColor(accent_tint.red(), accent_tint.green(), accent_tint.blue(), 46))
        ag.setColorAt(1.0, QColor(accent_tint.red(), accent_tint.green(), accent_tint.blue(), 0))
        p.fillRect(ir, ag)

    # Layer 3: Optical Top & Bottom Lensing Sheen (Refractive Glass Depth)
    top_h = min(28.0, ir.height() * 0.40)
    top_sheen = QLinearGradient(ir.left(), ir.top(), ir.left(), ir.top() + top_h)
    top_sheen.setColorAt(0.0, AppleColors.LENSING_TOP)
    top_sheen.setColorAt(0.55, QColor(255, 255, 255, 6))
    top_sheen.setColorAt(1.0, QColor(255, 255, 255, 0))
    p.fillRect(QRectF(ir.left(), ir.top(), ir.width(), top_h), top_sheen)

    bot_h = min(14.0, ir.height() * 0.22)
    bot_sheen = QLinearGradient(ir.left(), ir.bottom() - bot_h, ir.left(), ir.bottom())
    bot_sheen.setColorAt(0.0, QColor(255, 255, 255, 0))
    bot_sheen.setColorAt(1.0, AppleColors.LENSING_BOTTOM)
    p.fillRect(QRectF(ir.left(), ir.bottom() - bot_h, ir.width(), bot_h), bot_sheen)

    # Interactive Lensing Highlight (.glassEffect(.regular.interactive()) hover shimmer!)
    if hover_pos is not None and hover_strength > 0.01:
        r_glow = max(62.0, min(ir.width(), ir.height()) * 0.65)
        hg = QRadialGradient(hover_pos, r_glow)
        hg.setColorAt(0.0, QColor(255, 255, 255, int(34 * hover_strength)))
        hg.setColorAt(0.5, QColor(255, 255, 255, int(10 * hover_strength)))
        hg.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.fillRect(ir, hg)

    p.restore()

    # Layer 4: Razor-Sharp Directional Specular Glass Rim (1.15px — ZERO neon RGB!)
    p.save()
    rim = QLinearGradient(ir.left(), ir.top(), ir.right(), ir.bottom())
    if accent_tint is not None:
        rim.setColorAt(0.0, QColor(255, 255, 255, 118))
        rim.setColorAt(
            0.35,
            QColor(accent_tint.red(), accent_tint.green(), accent_tint.blue(), 125),
        )
        rim.setColorAt(0.75, QColor(255, 255, 255, 28))
        rim.setColorAt(
            1.0,
            QColor(accent_tint.red(), accent_tint.green(), accent_tint.blue(), 95),
        )
    else:
        rim.setColorAt(0.00, AppleColors.SPECULAR_BRIGHT)
        rim.setColorAt(0.30, AppleColors.SPECULAR_SOFT)
        rim.setColorAt(0.72, QColor(255, 255, 255, 18))
        rim.setColorAt(1.00, AppleColors.SPECULAR_BOUNCE)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(rim, 1.15))
    p.drawPath(shape_path)
    p.restore()

    return continuous_squircle_path(ir.adjusted(1.0, 1.0, -1.0, -1.0), max(1.0, rad - 1.0))


# ------------------------------------------------------------------
# 8. Pure Vector SF-Symbol-Grade Glyphs (Zero Emojis!)
# ------------------------------------------------------------------
def draw_sf_faceid(
    p: QPainter,
    cx: float,
    cy: float,
    half: float,
    col: QColor,
    phase: float = 0.0,
    kinetic: bool = False,
) -> None:
    """Draw optical Apple SF-Symbol Face ID glyph with gentle .breathe + parallax."""
    breathe = 1.0 + (0.032 * math.sin(math.radians(phase * 1.4)) if kinetic else 0.0)
    h = half * breathe
    c = h * 0.40
    lw = max(1.65, h * 0.122)

    p.save()
    p.setPen(
        QPen(
            col,
            lw,
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
            Qt.PenJoinStyle.RoundJoin,
        )
    )
    p.setBrush(Qt.BrushStyle.NoBrush)

    corner_r = h * 0.26
    for sx, sy in ((-1, -1), (1, -1), (-1, 1), (1, 1)):
        path = QPainterPath()
        xe = cx + sx * h
        ye = cy + sy * h
        path.moveTo(xe - sx * c, ye)
        path.lineTo(xe - sx * corner_r, ye)
        path.quadTo(xe, ye, xe, ye - sy * corner_r)
        path.lineTo(xe, ye - sy * c)
        p.drawPath(path)

    # Subtle 3D optical search parallax
    ox = math.sin(math.radians(phase * 1.15)) * (h * 0.13) if kinetic else 0.0
    oy = math.sin(math.radians(phase * 2.30)) * (h * 0.055) if kinetic else 0.0

    # Eyes
    p.drawLine(
        QPointF(cx + ox - h * 0.33, cy + oy - h * 0.25),
        QPointF(cx + ox - h * 0.33, cy + oy - h * 0.06),
    )
    p.drawLine(
        QPointF(cx + ox + h * 0.33, cy + oy - h * 0.25),
        QPointF(cx + ox + h * 0.33, cy + oy - h * 0.06),
    )
    # Minimalist Apple J-nose
    nose = QPainterPath()
    nose.moveTo(cx + ox * 1.12, cy + oy - h * 0.20)
    nose.lineTo(cx + ox * 1.12, cy + oy + h * 0.08)
    nose.quadTo(
        cx + ox * 1.12,
        cy + oy + h * 0.16,
        cx + ox * 1.12 - h * 0.10,
        cy + oy + h * 0.16,
    )
    p.drawPath(nose)
    # Warm Apple smile arc
    p.drawArc(
        QRectF(cx + ox - h * 0.32, cy + oy + h * 0.10, h * 0.64, h * 0.32),
        205 * 16,
        130 * 16,
    )
    p.restore()


def draw_sf_checkmark_badge(
    p: QPainter, cx: float, cy: float, radius: float, elapsed: float
) -> None:
    """Luminous Apple System Green badge with progressive checkmark & subtle ripple."""
    p.save()
    if 0.0 <= elapsed < 0.58:
        rt = elapsed / 0.58
        ripple_r = radius + rt * 22.0
        ripple_a = int(145 * ((1.0 - rt) ** 2.2))
        p.setPen(QPen(QColor(48, 209, 88, ripple_a), 1.8))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QPointF(cx, cy), ripple_r, ripple_r)

    rg = QRadialGradient(QPointF(cx - radius * 0.25, cy - radius * 0.25), radius * 1.35)
    rg.setColorAt(0.0, QColor("#3CE36A"))
    rg.setColorAt(1.0, AppleColors.SYSTEM_GREEN)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(rg)
    p.drawEllipse(QPointF(cx, cy), radius, radius)

    t = max(0.0, min(1.0, elapsed / 0.24))
    s = radius / 12.0
    p0 = QPointF(cx - 5.2 * s, cy + 0.4 * s)
    p1 = QPointF(cx - 1.4 * s, cy + 4.2 * s)
    p2 = QPointF(cx + 5.8 * s, cy - 3.9 * s)
    p.setPen(
        QPen(
            QColor("#FFFFFF"),
            max(1.8, 2.3 * s),
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
            Qt.PenJoinStyle.RoundJoin,
        )
    )
    if t < 0.44:
        u = t / 0.44
        p.drawLine(p0, QPointF(p0.x() + (p1.x() - p0.x()) * u, p0.y() + (p1.y() - p0.y()) * u))
    else:
        u = (t - 0.44) / 0.56
        p.drawLine(p0, p1)
        p.drawLine(p1, QPointF(p1.x() + (p2.x() - p1.x()) * u, p1.y() + (p2.y() - p1.y()) * u))
    p.restore()


def draw_sf_alert_badge(p: QPainter, cx: float, cy: float, radius: float) -> None:
    """Clean Apple System Red exclamation badge."""
    p.save()
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(AppleColors.SYSTEM_RED)
    p.drawEllipse(QPointF(cx, cy), radius, radius)
    p.setPen(QPen(QColor("#FFFFFF"), max(1.8, radius * 0.19), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.drawLine(QPointF(cx, cy - radius * 0.36), QPointF(cx, cy + radius * 0.08))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#FFFFFF"))
    dot_r = max(1.1, radius * 0.12)
    p.drawEllipse(QPointF(cx, cy + radius * 0.36), dot_r, dot_r)
    p.restore()


# ------------------------------------------------------------------
# 9. macOS 26 Tahoe Animated Controls (AppleToggleSwitch & Rows)
# ------------------------------------------------------------------
class NoScrollWheelFilter(QObject):
    """Prevents scroll-wheel inside settings tabs from accidentally editing sliders/combos."""

    def eventFilter(self, obj, event):  # noqa: N802
        if event.type() == QEvent.Type.Wheel and not obj.hasFocus():
            event.ignore()
            return True
        return super().eventFilter(obj, event)


class AppleToggleSwitch(QAbstractButton):
    """Smooth 165 FPS macOS 26 Tahoe / iOS 26 pill toggle switch."""

    def __init__(self, checked: bool = False, accent: QColor | None = None, parent=None) -> None:
        super().__init__(parent)
        self.setCheckable(True)
        self.setChecked(checked)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(42, 24)
        self._accent = accent or AppleColors.SYSTEM_GREEN

        self._pos = 1.0 if checked else 0.0
        self._vel = 0.0
        self._last_t = time.perf_counter()

        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self._tick)
        self.toggled.connect(self._on_toggled)

    def sizeHint(self) -> QSize:
        return QSize(42, 24)

    def setChecked(self, checked: bool) -> None:  # noqa: N802
        super().setChecked(checked)
        if not self.isVisible():
            self._pos = 1.0 if checked else 0.0
            self._vel = 0.0
            self.update()
        else:
            self._start_anim()

    def _on_toggled(self, _checked: bool) -> None:
        self._start_anim()

    def _start_anim(self) -> None:
        self._last_t = time.perf_counter()
        if not self._timer.isActive():
            self._timer.start(target_frame_interval_ms())

    def _tick(self) -> None:
        now = time.perf_counter()
        dt = max(0.001, min(0.03, now - self._last_t))
        self._last_t = now
        tgt = 1.0 if self.isChecked() else 0.0
        self._pos, self._vel = step_apple_spring(
            self._pos, self._vel, tgt, dt, APPLE_SPRING_SNAPPY, snap_eps=0.002, vel_eps=0.015
        )
        self._pos = max(0.0, min(1.0, self._pos))
        if abs(self._pos - tgt) < 0.003 and abs(self._vel) < 0.02:
            self._pos = tgt
            self._vel = 0.0
            self._timer.stop()
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        w, h = float(self.width()), float(self.height())
        r = h * 0.5
        t = self._pos

        off_c = QColor(255, 255, 255, 34)
        on_c = self._accent
        track_col = QColor(
            int(off_c.red() + (on_c.red() - off_c.red()) * t),
            int(off_c.green() + (on_c.green() - off_c.green()) * t),
            int(off_c.blue() + (on_c.blue() - off_c.blue()) * t),
            int(off_c.alpha() + (235 - off_c.alpha()) * t),
        )
        p.setPen(QPen(QColor(255, 255, 255, int(36 * (1.0 - t) + 22)), 1.0))
        p.setBrush(track_col)
        p.drawRoundedRect(QRectF(0.5, 0.5, w - 1.0, h - 1.0), r, r)

        pad = 2.5
        d = h - pad * 2.0
        knob_x = pad + t * (w - pad * 2.0 - d)
        knob_rect = QRectF(knob_x, pad, d, d)

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(0, 0, 0, 55))
        p.drawEllipse(knob_rect.translated(0.0, 1.0))
        p.setBrush(QColor("#FFFFFF"))
        p.drawEllipse(knob_rect)
        p.end()


class AppleToggleRow(QWidget):
    """macOS System Settings toggle row (title + subtitle left, animated AppleToggleSwitch right)."""

    def __init__(
        self,
        title: str,
        subtitle: str = "",
        checked: bool = False,
        on_toggled=None,
        accent: QColor | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(2, 4, 2, 4)
        lay.setSpacing(12)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(1)

        lbl_t = QLabel(title)
        lbl_t.setWordWrap(True)
        lbl_t.setMinimumWidth(0)
        lbl_t.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        lbl_t.setStyleSheet("color: #F5F5F7; font-size: 12.5px; font-weight: 500;")
        text_col.addWidget(lbl_t)

        if subtitle:
            lbl_s = QLabel(subtitle)
            lbl_s.setWordWrap(True)
            lbl_s.setMinimumWidth(0)
            lbl_s.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            lbl_s.setStyleSheet("color: rgba(235, 235, 245, 0.58); font-size: 11px;")
            text_col.addWidget(lbl_s)

        self.switch = AppleToggleSwitch(checked=checked, accent=accent)
        if on_toggled is not None:
            self.switch.toggled.connect(on_toggled)

        lay.addLayout(text_col, 1)
        lay.addWidget(self.switch, 0, Qt.AlignmentFlag.AlignVCenter)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint()
            if not self.switch.geometry().contains(pos) and self.rect().contains(pos):
                self.switch.toggle()
                event.accept()
                return
        super().mouseReleaseEvent(event)

    def isChecked(self) -> bool:  # noqa: N802
        return self.switch.isChecked()

    def setChecked(self, checked: bool) -> None:  # noqa: N802
        self.switch.setChecked(checked)

    def blockSignals(self, block: bool) -> bool:  # noqa: N802
        return self.switch.blockSignals(block)
