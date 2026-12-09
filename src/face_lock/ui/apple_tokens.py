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

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import math
import os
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


_CACHED_REFRESH_HZ: float | None = None


def get_monitor_refresh_hz() -> float:
    """Detect exact physical monitor refresh rate via Win32 EnumDisplaySettingsW (e.g. 165/240/360Hz)."""
    global _CACHED_REFRESH_HZ
    if _CACHED_REFRESH_HZ is not None:
        return _CACHED_REFRESH_HZ
    hz = 0.0
    try:
        class _DEVMODEW(ctypes.Structure):
            _fields_ = [
                ("dmDeviceName", wintypes.WCHAR * 32),
                ("dmSpecVersion", wintypes.WORD),
                ("dmDriverVersion", wintypes.WORD),
                ("dmSize", wintypes.WORD),
                ("dmDriverExtra", wintypes.WORD),
                ("dmFields", wintypes.DWORD),
                ("dmPositionX", wintypes.LONG),
                ("dmPositionY", wintypes.LONG),
                ("dmDisplayOrientation", wintypes.DWORD),
                ("dmDisplayFixedOutput", wintypes.DWORD),
                ("dmColor", ctypes.c_short),
                ("dmDuplex", ctypes.c_short),
                ("dmYResolution", ctypes.c_short),
                ("dmTTOption", ctypes.c_short),
                ("dmCollate", ctypes.c_short),
                ("dmFormName", wintypes.WCHAR * 32),
                ("dmLogPixels", wintypes.WORD),
                ("dmBitsPerPel", wintypes.DWORD),
                ("dmPelsWidth", wintypes.DWORD),
                ("dmPelsHeight", wintypes.DWORD),
                ("dmDisplayFlags", wintypes.DWORD),
                ("dmDisplayFrequency", wintypes.DWORD),
            ]
        dm = _DEVMODEW()
        dm.dmSize = ctypes.sizeof(dm)
        if ctypes.windll.user32.EnumDisplaySettingsW(None, -1, ctypes.byref(dm)):
            hz = float(dm.dmDisplayFrequency)
    except Exception:
        hz = 0.0
    if hz < 55.0 or hz > 540.0:
        scr = QApplication.primaryScreen()
        hz = float(scr.refreshRate()) if scr is not None else 165.0
    if hz < 55.0 or hz > 540.0:
        hz = 165.0
    _CACHED_REFRESH_HZ = hz
    return hz


def target_frame_interval_ms() -> int:
    """Match physical high-refresh monitors (165Hz -> 6ms, 240Hz -> 4ms PreciseTimer)."""
    hz = get_monitor_refresh_hz()
    target_hz = max(165.0, min(360.0, hz))
    return max(3, int(round(1000.0 / target_hz)))


def set_window_ghost_mode(hwnd: int, enabled: bool) -> bool:
    """Hide window from OBS / Discord screen-share / screenshots via WDA_EXCLUDEFROMCAPTURE."""
    if not hwnd:
        return False
    try:
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        u32.SetWindowDisplayAffinity.argtypes = (wintypes.HWND, wintypes.DWORD)
        u32.SetWindowDisplayAffinity.restype = wintypes.BOOL
        affinity = 0x00000011 if enabled else 0x00000000  # WDA_EXCLUDEFROMCAPTURE : WDA_NONE
        return bool(u32.SetWindowDisplayAffinity(wintypes.HWND(hwnd), wintypes.DWORD(affinity)))
    except Exception:
        return False


def ensure_window_topmost(hwnd: int, no_activate: bool = True) -> bool:
    """Assert HWND_TOPMOST without stealing keyboard/mouse focus from the active Windows app."""
    if not hwnd:
        return False
    try:
        u32 = ctypes.windll.user32
        GWL_EXSTYLE = -20
        WS_EX_NOACTIVATE = 0x08000000
        ex = int(u32.GetWindowLongW(wintypes.HWND(hwnd), GWL_EXSTYLE))
        if no_activate and not (ex & WS_EX_NOACTIVATE):
            u32.SetWindowLongW(wintypes.HWND(hwnd), GWL_EXSTYLE, ex | WS_EX_NOACTIVATE)
        elif not no_activate and (ex & WS_EX_NOACTIVATE):
            u32.SetWindowLongW(wintypes.HWND(hwnd), GWL_EXSTYLE, ex & ~WS_EX_NOACTIVATE)

        HWND_TOPMOST = wintypes.HWND(-1)
        SWP_NOSIZE = 0x0001
        SWP_NOMOVE = 0x0002
        SWP_NOACTIVATE = 0x0010
        return bool(
            u32.SetWindowPos(
                wintypes.HWND(hwnd),
                HWND_TOPMOST,
                0,
                0,
                0,
                0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
            )
        )
    except Exception:
        return False


_NON_FULLSCREEN_SHELL_CLASSES = frozenset(
    {
        "Progman",
        "WorkerW",
        "Shell_TrayWnd",
        "Shell_SecondaryTrayWnd",
        "Windows.UI.Core.CoreWindow",
        "XamlExplorerHostIslandWindow",
        "ForegroundStaging",
        "MultitaskingViewFrame",
        "Shell_InputSwitchTopLevelWindow",
        "TaskListThumbnailWnd",
        "NotifyIconOverflowWindow",
        "TopLevelWindowForOverflowXamlIsland",
        "ControlCenterWindow",
    }
)


def is_foreground_fullscreen() -> bool:
    """Ultra-fast (<0.2ms) check whether a REAL fullscreen game/video/presentation is active.

    Never false-triggers on maximized Chrome/apps, Start Menu, Search, or Windows 11 shell overlays.
    """
    try:
        # 1) Official Windows Shell notification state catches exclusive D3D games & presentations!
        try:
            qstate = ctypes.c_int(0)
            hr = ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(qstate))
            if hr == 0 and qstate.value in (3, 4):  # QUNS_RUNNING_D3D_FULL_SCREEN, QUNS_PRESENTATION_MODE
                return True
        except Exception:
            pass

        u32 = ctypes.windll.user32
        fg = u32.GetForegroundWindow()
        if not fg:
            return False
        pid = wintypes.DWORD(0)
        u32.GetWindowThreadProcessId(wintypes.HWND(fg), ctypes.byref(pid))
        if int(pid.value) == os.getpid():
            return False

        cls_buf = ctypes.create_unicode_buffer(64)
        u32.GetClassNameW(wintypes.HWND(fg), cls_buf, 64)
        if cls_buf.value in _NON_FULLSCREEN_SHELL_CLASSES:
            return False

        rect = wintypes.RECT()
        if not u32.GetWindowRect(wintypes.HWND(fg), ctypes.byref(rect)):
            return False

        class _MONITORINFO(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("rcMonitor", wintypes.RECT),
                ("rcWork", wintypes.RECT),
                ("dwFlags", wintypes.DWORD),
            ]

        mon = u32.MonitorFromWindow(wintypes.HWND(fg), 2)  # MONITOR_DEFAULTTONEAREST
        if not mon:
            return False
        mi = _MONITORINFO()
        mi.cbSize = ctypes.sizeof(mi)
        if not u32.GetMonitorInfoW(wintypes.HMONITOR(mon), ctypes.byref(mi)):
            return False

        mr = mi.rcMonitor
        # Must cover the ENTIRE monitor including the taskbar area (maximized windows stop above taskbar!)
        covers_all = (
            rect.left <= mr.left + 2
            and rect.top <= mr.top + 2
            and rect.right >= mr.right - 2
            and rect.bottom >= mr.bottom - 2
        )
        if not covers_all:
            return False
        style = int(u32.GetWindowLongW(wintypes.HWND(fg), -16))  # GWL_STYLE
        has_caption = bool(style & 0x00C00000) and bool(style & 0x00040000)  # WS_CAPTION & WS_THICKFRAME
        return not has_caption
    except Exception:
        return False


def extract_dominant_color(qimg: QImage | None) -> QColor | None:
    """Fast (<0.3ms) 12-hue saturation-weighted dominant color extraction for ambient glass glow."""
    if qimg is None or qimg.isNull():
        return None
    try:
        small = qimg.scaled(24, 24, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.FastTransformation)
        rgba = small.convertToFormat(QImage.Format.Format_RGBA8888)
        iw, ih = rgba.width(), rgba.height()
        if iw < 2 or ih < 2:
            return None
        arr = np.frombuffer(rgba.constBits(), dtype=np.uint8).reshape((ih, iw, 4))[:, :, :3]
        hsv = cv2.cvtColor(arr, cv2.COLOR_RGB2HSV).astype(np.float32)
        h_ch = hsv[:, :, 0]  # 0..179
        s_ch = hsv[:, :, 1] / 255.0
        v_ch = hsv[:, :, 2] / 255.0

        # Weight pixels by colorfulness & pleasant mid-to-bright luminance
        weights = (s_ch ** 1.6) * np.clip(v_ch * 1.4, 0.15, 1.0)
        bins = np.clip((h_ch / 15.0).astype(np.int32), 0, 11)
        hist = np.bincount(bins.ravel(), weights=weights.ravel(), minlength=12)
        best_bin = int(np.argmax(hist))
        if float(hist[best_bin]) < 1.5:
            # Monochrome artwork -> cool luminous sapphire-silver glow
            return QColor("#64A8FF")
        mask = (bins == best_bin) & (s_ch > 0.15)
        if not np.any(mask):
            return QColor("#64A8FF")
        mean_h = float(np.mean(h_ch[mask])) * 2.0  # 0..360
        mean_s = max(0.52, min(0.88, float(np.mean(s_ch[mask])) * 1.15))
        mean_v = max(0.68, min(0.95, float(np.mean(v_ch[mask])) * 1.25))
        return QColor.fromHsvF(mean_h / 360.0, mean_s, mean_v)
    except Exception:
        return None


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
    screen,
    global_x: int,
    global_y: int,
    width: int,
    height: int,
    preset: str = "liquid",
) -> QPixmap | None:
    """Grab ONLY the small desktop region directly behind the Island for Liquid Glass refraction.

    Tuned for DynamicRust / Apple iOS 26 luminous translucent crystal glass (< 3 ms per capture).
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
        sw, sh = max(28, iw // 3), max(24, ih // 3)
        small = cv2.resize(rgb, (sw, sh), interpolation=cv2.INTER_AREA)
        sigma = {
            "crystal": 8.0,
            "liquid": 11.5,
            "frosted": 16.5,
            "smoked": 12.0,
        }.get(preset, 11.5)
        blurred = cv2.GaussianBlur(small, (0, 0), sigmaX=sigma, sigmaY=sigma)
        hsv = cv2.cvtColor(blurred, cv2.COLOR_RGB2HSV).astype(np.float32)
        if preset == "crystal":
            hsv[:, :, 1] = np.clip(hsv[:, :, 1] * 1.32, 0, 255)
            hsv[:, :, 2] = np.clip(hsv[:, :, 2] * 1.06 + 10.0, 0, 255)
        elif preset == "frosted":
            hsv[:, :, 1] = np.clip(hsv[:, :, 1] * 1.15, 0, 255)
            hsv[:, :, 2] = np.clip(hsv[:, :, 2] * 1.02 + 18.0, 0, 255)
        elif preset == "smoked":
            hsv[:, :, 1] = np.clip(hsv[:, :, 1] * 1.18, 0, 255)
            hsv[:, :, 2] = np.clip(hsv[:, :, 2] * 0.80, 0, 255)
        else:
            # "liquid": authentic luminous Apple iOS 26 / DynamicRust translucent bloom!
            hsv[:, :, 1] = np.clip(hsv[:, :, 1] * 1.30, 0, 255)
            hsv[:, :, 2] = np.clip(hsv[:, :, 2] * 1.04 + 8.0, 0, 255)
        vibrant = np.ascontiguousarray(cv2.cvtColor(hsv.astype(np.uint8), cv2.COLOR_HSV2RGB))
        out_img = QImage(vibrant.data, sw, sh, sw * 3, QImage.Format.Format_RGB888).copy()
        return QPixmap.fromImage(out_img)
    except Exception:
        return None


# ------------------------------------------------------------------
# 7. DynamicRust / iOS 26 Crystal Liquid Glass Renderer (4 Presets!)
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
    preset: str = "liquid",
    opacity_pct: int = 72,
    ambient_color: QColor | None = None,
    show_glow: bool = True,
) -> QPainterPath:
    """Render DynamicRust / iOS 26 luminous Crystal Liquid Glass with adaptive ambient bloom.

    Presets:
      - `liquid`  : Luminous translucent crystal glass (shows vivid desktop bokeh + album aura!)
      - `crystal` : Ultra-clear airy glass with bright specular edge & high refraction
      - `frosted` : Soft satin high-diffusion milky frosted glass
      - `smoked`  : Deep obsidian smoked glass for dark minimalists
    """
    shape_path = continuous_squircle_path(ir, rad)
    op_scale = max(0.35, min(1.0, float(opacity_pct) / 72.0))

    # Layer 1: Ultra-Soft Ambient Floating Shadow + Optional Colored Album-Art Outer Glow
    p.save()
    p.setPen(Qt.PenStyle.NoPen)
    glow_src = accent_tint or (ambient_color if show_glow else None)
    if glow_src is not None and show_glow:
        for g_step in (3, 2, 1):
            pad = g_step * 4.5
            ga = int((18 if accent_tint is not None else 12) * (1.0 - (g_step - 1) * 0.30))
            p.setBrush(QColor(glow_src.red(), glow_src.green(), glow_src.blue(), ga))
            p.drawPath(continuous_squircle_path(ir.adjusted(-pad, -pad * 0.4, pad, pad * 1.15), rad + pad * 0.5))

    p.setBrush(QColor(0, 0, 0, 30))
    p.drawPath(continuous_squircle_path(ir.adjusted(-1.0, 0.5, 1.0, 2.5), rad + 1.0))
    for step in range(8, 0, -1):
        frac = step / 8.0
        pad_x = 11.0 * frac
        pad_b = 15.0 * frac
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

    # Layer 2: Clipped Liquid Glass Material Body (Live Blurred Refraction + Translucent Crystal Veil)
    p.save()
    p.setClipPath(shape_path)

    if backdrop is not None and not backdrop.isNull():
        cw, ch = canvas_size
        p.drawPixmap(QRectF(0.0, 0.0, float(cw), float(ch)), backdrop, QRectF(backdrop.rect()))
        # Adaptive contrast protection on bright/white apps (Chrome light theme, Word, Explorer!)
        bright_boost = 0
        try:
            tiny = backdrop.toImage().scaled(6, 4)
            lum_sum = 0
            cnt = max(1, tiny.width() * tiny.height())
            for ty in range(tiny.height()):
                for tx in range(tiny.width()):
                    qc = tiny.pixelColor(tx, ty)
                    lum_sum += (qc.red() * 3 + qc.green() * 6 + qc.blue()) // 10
            avg_lum = lum_sum / float(cnt)
            if avg_lum > 125.0:
                bright_boost = int(min(82.0, (avg_lum - 125.0) * 0.72))
        except Exception:
            bright_boost = 0

        # Preset-tuned translucent veil (keeps desktop bloom luminous & white text always legible!)
        if preset == "crystal":
            a_top, a_mid, a_bot = int(52 * op_scale) + bright_boost, int(68 * op_scale) + bright_boost, int(86 * op_scale) + bright_boost
            c_top, c_mid, c_bot = (55, 72, 102), (24, 34, 52), (14, 20, 34)
        elif preset == "frosted":
            a_top, a_mid, a_bot = int(112 * op_scale) + int(bright_boost * 0.75), int(126 * op_scale) + int(bright_boost * 0.75), int(142 * op_scale) + int(bright_boost * 0.75)
            c_top, c_mid, c_bot = (62, 72, 92), (34, 40, 54), (20, 24, 34)
        elif preset == "smoked":
            a_top, a_mid, a_bot = int(182 * op_scale) + int(bright_boost * 0.35), int(202 * op_scale) + int(bright_boost * 0.35), int(218 * op_scale) + int(bright_boost * 0.35)
            c_top, c_mid, c_bot = (26, 28, 36), (14, 15, 20), (8, 9, 13)
        else:
            # "liquid" — DynamicRust signature luminous translucent glass!
            a_top, a_mid, a_bot = int(84 * op_scale) + bright_boost, int(102 * op_scale) + bright_boost, int(124 * op_scale) + bright_boost
            c_top, c_mid, c_bot = (46, 62, 92), (22, 30, 48), (12, 17, 29)

        tint = QLinearGradient(ir.left(), ir.top(), ir.left(), ir.bottom())
        tint.setColorAt(0.0, QColor(c_top[0], c_top[1], c_top[2], min(232, a_top)))
        tint.setColorAt(0.45, QColor(c_mid[0], c_mid[1], c_mid[2], min(238, a_mid)))
        tint.setColorAt(1.0, QColor(c_bot[0], c_bot[1], c_bot[2], min(244, a_bot)))
        p.fillRect(ir, tint)
    else:
        # Crisp luminous fallback when offscreen / no live backdrop
        body = QLinearGradient(ir.left(), ir.top(), ir.right(), ir.bottom())
        if preset == "smoked":
            body.setColorAt(0.0, QColor(28, 30, 38, 240))
            body.setColorAt(1.0, QColor(10, 11, 16, 248))
        elif preset == "crystal":
            body.setColorAt(0.0, QColor(42, 62, 96, 205))
            body.setColorAt(0.5, QColor(24, 36, 58, 215))
            body.setColorAt(1.0, QColor(14, 22, 38, 225))
        elif preset == "frosted":
            body.setColorAt(0.0, QColor(52, 60, 78, 224))
            body.setColorAt(1.0, QColor(22, 26, 36, 236))
        else:
            body.setColorAt(0.0, QColor(36, 52, 82, 222))
            body.setColorAt(0.5, QColor(20, 28, 46, 232))
            body.setColorAt(1.0, QColor(12, 16, 28, 238))
        p.fillRect(ir, body)

    # Ambient Album-Art / Semantic Glow inside the Liquid Glass capsule!
    if ambient_color is not None and show_glow:
        am_r = max(ir.width(), ir.height()) * 0.68
        am_g = QRadialGradient(QPointF(ir.left() + ir.width() * 0.22, ir.center().y()), am_r)
        am_g.setColorAt(0.0, QColor(ambient_color.red(), ambient_color.green(), ambient_color.blue(), 64))
        am_g.setColorAt(0.55, QColor(ambient_color.red(), ambient_color.green(), ambient_color.blue(), 22))
        am_g.setColorAt(1.0, QColor(ambient_color.red(), ambient_color.green(), ambient_color.blue(), 0))
        p.fillRect(ir, am_g)

    if accent_tint is not None:
        ag = QRadialGradient(
            QPointF(ir.center().x(), ir.top() + ir.height() * 0.25),
            max(ir.width(), ir.height()) * 0.72,
        )
        ag.setColorAt(0.0, QColor(accent_tint.red(), accent_tint.green(), accent_tint.blue(), 58))
        ag.setColorAt(1.0, QColor(accent_tint.red(), accent_tint.green(), accent_tint.blue(), 0))
        p.fillRect(ir, ag)

    # Layer 3: Optical Top & Bottom Refractive Crystal Lensing Sheen
    top_h = min(38.0, ir.height() * 0.44)
    sheen_top_a = 44 if preset in ("liquid", "crystal") else (36 if preset == "frosted" else 22)
    top_sheen = QLinearGradient(ir.left(), ir.top(), ir.left(), ir.top() + top_h)
    top_sheen.setColorAt(0.0, QColor(255, 255, 255, sheen_top_a))
    top_sheen.setColorAt(0.45, QColor(255, 255, 255, int(sheen_top_a * 0.24)))
    top_sheen.setColorAt(1.0, QColor(255, 255, 255, 0))
    p.fillRect(QRectF(ir.left(), ir.top(), ir.width(), top_h), top_sheen)

    bot_h = min(18.0, ir.height() * 0.24)
    bot_sheen = QLinearGradient(ir.left(), ir.bottom() - bot_h, ir.left(), ir.bottom())
    bot_sheen.setColorAt(0.0, QColor(255, 255, 255, 0))
    bot_sheen.setColorAt(1.0, QColor(255, 255, 255, 24 if preset != "smoked" else 14))
    p.fillRect(QRectF(ir.left(), ir.bottom() - bot_h, ir.width(), bot_h), bot_sheen)

    # Interactive Cursor Lensing Shimmer (.glassEffect(.regular.interactive()))
    if hover_pos is not None and hover_strength > 0.01:
        r_glow = max(68.0, min(ir.width(), ir.height()) * 0.72)
        hg = QRadialGradient(hover_pos, r_glow)
        hg.setColorAt(0.0, QColor(255, 255, 255, int(42 * hover_strength)))
        hg.setColorAt(0.5, QColor(255, 255, 255, int(14 * hover_strength)))
        hg.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.fillRect(ir, hg)

    p.restore()

    # Layer 4: Razor-Sharp Directional Specular Crystal Glass Rim (1.25px!)
    p.save()
    rim = QLinearGradient(ir.left(), ir.top(), ir.right(), ir.bottom())
    rim_boost = 1.25 if preset in ("liquid", "crystal") else 1.0
    if accent_tint is not None:
        rim.setColorAt(0.0, QColor(255, 255, 255, 165))
        rim.setColorAt(0.35, QColor(accent_tint.red(), accent_tint.green(), accent_tint.blue(), 155))
        rim.setColorAt(0.75, QColor(255, 255, 255, 55))
        rim.setColorAt(1.0, QColor(accent_tint.red(), accent_tint.green(), accent_tint.blue(), 125))
    elif ambient_color is not None and show_glow:
        rim.setColorAt(0.00, QColor(255, 255, 255, min(255, int(148 * rim_boost))))
        rim.setColorAt(0.32, QColor(ambient_color.red(), ambient_color.green(), ambient_color.blue(), 110))
        rim.setColorAt(0.68, QColor(255, 255, 255, 52))
        rim.setColorAt(1.00, QColor(255, 255, 255, min(255, int(102 * rim_boost))))
    else:
        rim.setColorAt(0.00, QColor(255, 255, 255, min(255, int(146 * rim_boost))))
        rim.setColorAt(0.30, QColor(255, 255, 255, 52))
        rim.setColorAt(0.72, QColor(255, 255, 255, 36))
        rim.setColorAt(1.00, QColor(255, 255, 255, min(255, int(94 * rim_boost))))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(rim, 1.25))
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


def draw_sf_symbol(
    p: QPainter,
    name: str,
    cx: float,
    cy: float,
    size: float,
    col: QColor,
) -> None:
    """Pure vector SF-Symbol-grade icons for Dynamic Island controls (zero blurry emojis!)."""
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    r = size * 0.5
    lw = max(1.35, size * 0.115)
    pen = QPen(col, lw, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)

    if name == "play":
        path = QPainterPath()
        path.moveTo(cx - r * 0.42, cy - r * 0.64)
        path.lineTo(cx + r * 0.68, cy)
        path.lineTo(cx - r * 0.42, cy + r * 0.64)
        path.closeSubpath()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(col)
        p.drawPath(path)
    elif name == "pause":
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(col)
        bw = r * 0.34
        bh = r * 1.24
        p.drawRoundedRect(QRectF(cx - r * 0.50, cy - bh * 0.5, bw, bh), 1.4, 1.4)
        p.drawRoundedRect(QRectF(cx + r * 0.16, cy - bh * 0.5, bw, bh), 1.4, 1.4)
    elif name == "prev":
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(col)
        p.drawRoundedRect(QRectF(cx - r * 0.68, cy - r * 0.54, r * 0.22, r * 1.08), 1.0, 1.0)
        path = QPainterPath()
        path.moveTo(cx + r * 0.64, cy - r * 0.56)
        path.lineTo(cx - r * 0.32, cy)
        path.lineTo(cx + r * 0.64, cy + r * 0.56)
        path.closeSubpath()
        p.drawPath(path)
    elif name == "next":
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(col)
        p.drawRoundedRect(QRectF(cx + r * 0.46, cy - r * 0.54, r * 0.22, r * 1.08), 1.0, 1.0)
        path = QPainterPath()
        path.moveTo(cx - r * 0.64, cy - r * 0.56)
        path.lineTo(cx + r * 0.32, cy)
        path.lineTo(cx - r * 0.64, cy + r * 0.56)
        path.closeSubpath()
        p.drawPath(path)
    elif name in ("volume", "volume_mute"):
        # Speaker cone
        sp = QPainterPath()
        sp.moveTo(cx - r * 0.72, cy - r * 0.26)
        sp.lineTo(cx - r * 0.34, cy - r * 0.26)
        sp.lineTo(cx + r * 0.08, cy - r * 0.62)
        sp.lineTo(cx + r * 0.08, cy + r * 0.62)
        sp.lineTo(cx - r * 0.34, cy + r * 0.26)
        sp.lineTo(cx - r * 0.72, cy + r * 0.26)
        sp.closeSubpath()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(col)
        p.drawPath(sp)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        if name == "volume_mute":
            p.drawLine(QPointF(cx + r * 0.30, cy - r * 0.28), QPointF(cx + r * 0.78, cy + r * 0.28))
            p.drawLine(QPointF(cx + r * 0.78, cy - r * 0.28), QPointF(cx + r * 0.30, cy + r * 0.28))
        else:
            p.drawArc(QRectF(cx + r * 0.05, cy - r * 0.38, r * 0.52, r * 0.76), -45 * 16, 90 * 16)
            p.drawArc(QRectF(cx + r * 0.16, cy - r * 0.62, r * 0.72, r * 1.24), -45 * 16, 90 * 16)
    elif name == "music":
        p.drawLine(QPointF(cx - r * 0.22, cy + r * 0.42), QPointF(cx - r * 0.22, cy - r * 0.52))
        p.drawLine(QPointF(cx + r * 0.48, cy + r * 0.28), QPointF(cx + r * 0.48, cy - r * 0.66))
        p.drawLine(QPointF(cx - r * 0.22, cy - r * 0.52), QPointF(cx + r * 0.48, cy - r * 0.66))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(col)
        p.drawEllipse(QPointF(cx - r * 0.42, cy + r * 0.46), r * 0.24, r * 0.18)
        p.drawEllipse(QPointF(cx + r * 0.28, cy + r * 0.32), r * 0.24, r * 0.18)
    elif name == "lyrics":
        # Stylized speech/lyrics lines
        p.drawLine(QPointF(cx - r * 0.64, cy - r * 0.42), QPointF(cx + r * 0.64, cy - r * 0.42))
        p.drawLine(QPointF(cx - r * 0.64, cy), QPointF(cx + r * 0.42, cy))
        p.drawLine(QPointF(cx - r * 0.64, cy + r * 0.42), QPointF(cx + r * 0.18, cy + r * 0.42))
    elif name == "timer":
        p.drawEllipse(QPointF(cx, cy + r * 0.08), r * 0.64, r * 0.64)
        p.drawLine(QPointF(cx - r * 0.24, cy - r * 0.74), QPointF(cx + r * 0.24, cy - r * 0.74))
        p.drawLine(QPointF(cx, cy + r * 0.08), QPointF(cx, cy - r * 0.28))
        p.drawLine(QPointF(cx, cy + r * 0.08), QPointF(cx + r * 0.30, cy + r * 0.20))
    elif name == "shelf":
        p.drawRoundedRect(QRectF(cx - r * 0.66, cy - r * 0.50, r * 1.32, r * 1.06), 2.5, 2.5)
        p.drawLine(QPointF(cx - r * 0.66, cy + r * 0.05), QPointF(cx - r * 0.22, cy + r * 0.05))
        p.drawLine(QPointF(cx + r * 0.22, cy + r * 0.05), QPointF(cx + r * 0.66, cy + r * 0.05))
        p.drawArc(QRectF(cx - r * 0.22, cy - r * 0.14, r * 0.44, r * 0.38), 180 * 16, 180 * 16)
    elif name == "sysmon":
        # Mini waveform / CPU pulse
        path = QPainterPath()
        path.moveTo(cx - r * 0.72, cy + r * 0.12)
        path.lineTo(cx - r * 0.34, cy + r * 0.12)
        path.lineTo(cx - r * 0.12, cy - r * 0.56)
        path.lineTo(cx + r * 0.18, cy + r * 0.52)
        path.lineTo(cx + r * 0.38, cy + r * 0.05)
        path.lineTo(cx + r * 0.72, cy + r * 0.05)
        p.drawPath(path)
    elif name == "shield":
        sh = QPainterPath()
        sh.moveTo(cx, cy - r * 0.74)
        sh.lineTo(cx + r * 0.62, cy - r * 0.46)
        sh.cubicTo(cx + r * 0.62, cy + r * 0.22, cx + r * 0.30, cy + r * 0.58, cx, cy + r * 0.76)
        sh.cubicTo(cx - r * 0.30, cy + r * 0.58, cx - r * 0.62, cy + r * 0.22, cx - r * 0.62, cy - r * 0.46)
        sh.closeSubpath()
        p.drawPath(sh)
    elif name == "settings":
        p.drawEllipse(QPointF(cx, cy), r * 0.32, r * 0.32)
        for deg in range(0, 360, 45):
            ang = math.radians(deg)
            p.drawLine(
                QPointF(cx + math.cos(ang) * r * 0.46, cy + math.sin(ang) * r * 0.46),
                QPointF(cx + math.cos(ang) * r * 0.72, cy + math.sin(ang) * r * 0.72),
            )
    elif name == "headphones":
        p.drawArc(QRectF(cx - r * 0.64, cy - r * 0.62, r * 1.28, r * 1.18), 0, 180 * 16)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(col)
        p.drawRoundedRect(QRectF(cx - r * 0.74, cy + r * 0.02, r * 0.30, r * 0.58), 2.0, 2.0)
        p.drawRoundedRect(QRectF(cx + r * 0.44, cy + r * 0.02, r * 0.30, r * 0.58), 2.0, 2.0)
    elif name == "close":
        p.drawLine(QPointF(cx - r * 0.48, cy - r * 0.48), QPointF(cx + r * 0.48, cy + r * 0.48))
        p.drawLine(QPointF(cx + r * 0.48, cy - r * 0.48), QPointF(cx - r * 0.48, cy + r * 0.48))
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
