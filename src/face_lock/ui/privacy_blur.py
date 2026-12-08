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
import winreg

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


def is_windows_transparency_enabled() -> bool:
    """Check whether Windows 10/11 Transparency Effects are enabled for DWM Live Acrylic."""
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
        ) as k:
            val, _ = winreg.QueryValueEx(k, "EnableTransparency")
            return bool(int(val))
    except Exception:
        return True


def _get_user32():
    u32 = ctypes.WinDLL("user32", use_last_error=True)
    if hasattr(u32, "SetWindowCompositionAttribute"):
        u32.SetWindowCompositionAttribute.argtypes = (
            wintypes.HWND,
            ctypes.POINTER(_WINDOWCOMPOSITIONATTRIBDATA),
        )
        u32.SetWindowCompositionAttribute.restype = wintypes.BOOL
    if hasattr(u32, "GetWindowLongPtrW"):
        u32.GetWindowLongPtrW.argtypes = (wintypes.HWND, ctypes.c_int)
        u32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        u32.SetWindowLongPtrW.argtypes = (wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t)
        u32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
    else:
        u32.GetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int)
        u32.GetWindowLongW.restype = ctypes.c_long
        u32.SetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int, ctypes.c_long)
        u32.SetWindowLongW.restype = ctypes.c_long
    return u32


_U32 = None
_DWM = None


def apply_win32_dwm_acrylic(
    hwnd: int,
    *,
    mode: str = "apple_acrylic",
    tint_alpha: int = 88,
    rounded: bool = False,
) -> bool:
    """Enable native Windows 10/11 GPU Live Acrylic BlurBehind on a top-level HWND.

    CRITICAL: Never combine with Qt setWindowOpacity() < 1.0 on Windows 11, because
    SetLayeredWindowAttributes disables DWM Gaussian blur on WA_TranslucentBackground HWNDs.
    """
    global _U32, _DWM
    if not hwnd:
        return False
    try:
        if _U32 is None:
            _U32 = _get_user32()
        if not hasattr(_U32, "SetWindowCompositionAttribute"):
            return False

        if mode in ("s26_blackout", "disabled"):
            state = _ACCENT_DISABLED
            grad = 0x00000000
        elif mode == "frosted_dim":
            state = _ACCENT_ENABLE_ACRYLICBLURBEHIND
            # Cool obsidian-sapphire velvet acrylic (AABBGGRR)
            a = max(48, min(215, int(tint_alpha)))
            grad = (a << 24) | (0x1B << 16) | (0x14 << 8) | 0x10
        else:
            # "apple_acrylic": luminous Apple UltraThinMaterial frosted glass!
            state = _ACCENT_ENABLE_ACRYLICBLURBEHIND
            a = max(24, min(176, int(tint_alpha)))
            # Cool airy frost silver-slate luminance (AABBGGRR), never muddy!
            grad = (a << 24) | (0x34 << 16) | (0x2D << 8) | 0x28

        policy = _ACCENT_POLICY(AccentState=state, AccentFlags=2, GradientColor=grad, AnimationId=0)
        data = _WINDOWCOMPOSITIONATTRIBDATA(
            Attribute=_WCA_ACCENT_POLICY,
            Data=ctypes.cast(ctypes.byref(policy), ctypes.c_void_p),
            SizeOfData=ctypes.sizeof(policy),
        )
        ok = bool(_U32.SetWindowCompositionAttribute(wintypes.HWND(hwnd), ctypes.byref(data)))

        try:
            if _DWM is None:
                _DWM = ctypes.WinDLL("dwmapi", use_last_error=True)
                _DWM.DwmSetWindowAttribute.argtypes = (
                    wintypes.HWND,
                    wintypes.DWORD,
                    ctypes.c_void_p,
                    wintypes.DWORD,
                )
                _DWM.DwmSetWindowAttribute.restype = ctypes.c_long
            pref = ctypes.c_int(_DWMWCP_ROUND if rounded else 1)  # 1 = DWMWCP_DONOTROUND
            _DWM.DwmSetWindowAttribute(
                wintypes.HWND(hwnd),
                wintypes.DWORD(_DWMWA_WINDOW_CORNER_PREFERENCE),
                ctypes.byref(pref),
                ctypes.sizeof(pref),
            )
        except Exception:
            pass
        return ok
    except Exception:
        return False


def set_win32_click_through(hwnd: int, click_through: bool) -> None:
    """Toggle WS_EX_TRANSPARENT cleanly with proper 64-bit Win32 pointer signatures."""
    global _U32
    if not hwnd:
        return
    try:
        if _U32 is None:
            _U32 = _get_user32()
        get_wl = _U32.GetWindowLongPtrW if hasattr(_U32, "GetWindowLongPtrW") else _U32.GetWindowLongW
        set_wl = _U32.SetWindowLongPtrW if hasattr(_U32, "SetWindowLongPtrW") else _U32.SetWindowLongW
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
    crop_rect: tuple[int, int, int, int] | None = None,
) -> QPixmap | None:
    if screen is None:
        return None
    try:
        if crop_rect is not None:
            geo = screen.geometry()
            lx = max(0, int(crop_rect[0]) - geo.x())
            ly = max(0, int(crop_rect[1]) - geo.y())
            lw = max(32, int(crop_rect[2]))
            lh = max(32, int(crop_rect[3]))
            pm = screen.grabWindow(0, lx, ly, lw, lh)
        else:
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
        self._dwm_applied_sig: tuple | None = None
        self._click_through_applied: bool | None = None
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
        self._zone_save_btn: QPushButton | None = None
        if is_primary:
            self._build_subtle_bottom_pill()
            self._build_zone_save_button()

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

    def _build_zone_save_button(self) -> None:
        """Crisp floating save pill inside Zone Editor so user can NEVER get trapped."""
        self._zone_save_btn = QPushButton("✓ Lưu vùng (Esc)", self)
        self._zone_save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._zone_save_btn.setStyleSheet(
            """
            QPushButton {
                background-color: #0A84FF;
                color: #FFFFFF;
                border: 1px solid rgba(255, 255, 255, 70);
                border-radius: 14px;
                padding: 4px 16px;
                font-family: "Segoe UI", sans-serif;
                font-size: 11.5px;
                font-weight: 700;
            }
            QPushButton:hover {
                background-color: #2997FF;
            }
            """
        )
        self._zone_save_btn.clicked.connect(self.snooze_requested.emit)
        self._zone_save_btn.hide()

    def _layout_pill(self) -> None:
        if self._bottom_pill is not None:
            pw = 248
            px = max(8, int((self.width() - pw) * 0.5))
            py = max(12, self.height() - 56)
            self._bottom_pill.setGeometry(px, py, pw, 30)
        if self._zone_save_btn is not None:
            bw = min(148, max(108, self.width() - 36))
            bx = max(8, int((self.width() - bw) * 0.5))
            by = max(10, self.height() - 44)
            self._zone_save_btn.setGeometry(bx, by, bw, 28)

    def _apply_shape_mask(self) -> None:
        # Never call setMask() on Live GPU Acrylic rect/square windows — Windows 11 native
        # DWMWA_WINDOW_CORNER_PREFERENCE provides silky anti-aliased rounded corners without
        # square outer-border artifacts; circle & optical zones use clean QPainterPath clip!
        self.clearMask()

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

    def _wants_live_dwm_acrylic(self) -> bool:
        """Use native Windows 11 GPU Live Acrylic for fullscreen/rect/square frosted glass."""
        if QApplication.platformName().lower() not in ("windows", "direct2d"):
            return False
        if self._style not in ("apple_acrylic", "frosted_dim"):
            return False
        # Circular zones use anti-aliased optical frosted clipping (DWM has no circular corner mode)
        if self._shape == "zone_circle":
            return False
        # While actively dragging/resizing a zone, pause DWM Acrylic so move() stays silky 165 FPS
        if self._drag_offset is not None or self._resizing:
            return False
        return is_windows_transparency_enabled()

    def _sync_dwm_material(self, level: float, force: bool = False) -> None:
        if QApplication.platformName().lower() not in ("windows", "direct2d"):
            self._use_live_acrylic = False
            return
        hwnd = int(self.winId())
        if not hwnd:
            return
        if self._wants_live_dwm_acrylic():
            base_a = 42.0 + (self._intensity_pct - 35) * 1.45
            # Quantize to 6-step buckets so progressive gaze changes stay ultra-smooth without DWM spam
            raw_a = max(24, min(185, int(round(base_a * max(0.25, level)))))
            tint_a = int(round(raw_a / 6.0) * 6)
            rounded = self._shape != "fullscreen"
            sig = (self._style, tint_a, rounded)
            if force or sig != self._dwm_applied_sig:
                ok = apply_win32_dwm_acrylic(
                    hwnd,
                    mode=self._style,
                    tint_alpha=tint_a,
                    rounded=rounded,
                )
                self._use_live_acrylic = ok
                self._dwm_applied_sig = sig if ok else None
        else:
            sig = ("disabled", 0, False)
            if force or sig != self._dwm_applied_sig:
                apply_win32_dwm_acrylic(hwnd, mode="disabled", rounded=False)
                self._dwm_applied_sig = sig
            self._use_live_acrylic = False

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
            need_optical = not self._wants_live_dwm_acrylic() and self._style != "s26_blackout"
            if not self.isVisible():
                self._dwm_applied_sig = None
                self._click_through_applied = None
                self._use_live_acrylic = False
                self._backdrop = None
                if need_optical:
                    crop = (
                        (self.x(), self.y(), self.width(), self.height())
                        if self._shape != "fullscreen"
                        else None
                    )
                    self._backdrop = capture_apple_frosted_screen(
                        self._screen,
                        intensity_pct=self._intensity_pct,
                        style=self._style,
                        crop_rect=crop,
                    )
                # CRITICAL: ALWAYS keep windowOpacity == 1.0 so Windows 11 DWM Acrylic blur works!
                self.setWindowOpacity(1.0)
                self.show()
                self._sync_dwm_material(max(0.35, self._tgt_level), force=True)
                if not self._use_live_acrylic and self._backdrop is None and self._style != "s26_blackout":
                    self.hide()
                    crop = (
                        (self.x(), self.y(), self.width(), self.height())
                        if self._shape != "fullscreen"
                        else None
                    )
                    self._backdrop = capture_apple_frosted_screen(
                        self._screen,
                        intensity_pct=self._intensity_pct,
                        style=self._style,
                        crop_rect=crop,
                    )
                    self.show()
                self._apply_shape_mask()
                self._layout_pill()
            else:
                self._sync_dwm_material(max(0.25, self._cur_level), force=False)

            want_ct = bool(click_through and not edit_zone and not show_controls)
            if want_ct != self._click_through_applied:
                set_win32_click_through(int(self.winId()), want_ct)
                self._click_through_applied = want_ct
            if not self.isVisible() or show_controls or edit_zone:
                self.raise_()
            if self._is_primary and (show_controls or edit_zone):
                self.activateWindow()

        if self._bottom_pill is not None:
            self._bottom_pill.setVisible(
                self._is_primary and show_controls and not edit_zone and self._shape == "fullscreen"
            )
        if self._zone_save_btn is not None:
            self._zone_save_btn.setVisible(self._is_primary and edit_zone)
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
        if self._zone_save_btn is not None:
            self._zone_save_btn.hide()
        if immediate:
            self._cur_level = 0.0
            self._vel_level = 0.0
            self._dwm_applied_sig = None
            self._click_through_applied = None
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
            # Pause DWM Acrylic while dragging so move/resize runs at silky 165 FPS!
            self._sync_dwm_material(0.85, force=True)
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
                self._layout_pill()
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
            self._sync_dwm_material(0.85, force=True)
            self._layout_pill()
            self.zone_geometry_changed.emit(g.x(), g.y(), g.width(), g.height())
            self.update()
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
            self._cur_level,
            self._vel_level,
            self._tgt_level,
            dt,
            preset,
            snap_eps=0.002,
            vel_eps=0.015,
        )
        self._cur_level = max(0.0, min(1.0, self._cur_level))

        if self._tgt_level <= 0.008 and self._cur_level <= 0.015:
            self._cur_level = 0.0
            self._vel_level = 0.0
            self._dwm_applied_sig = None
            self._click_through_applied = None
            self._anim.stop()
            self.hide()
            self._backdrop = None
            return

        # Keep windowOpacity == 1.0 ALWAYS so Windows 11 DWM Acrylic blur stays 100% real!
        if self._use_live_acrylic:
            self._sync_dwm_material(self._cur_level, force=False)

        if abs(self._cur_level - self._tgt_level) < 0.003 and abs(self._vel_level) < 0.02:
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
            clip_path.addEllipse(full.adjusted(1.0, 1.0, -1.0, -1.0))
            p.setClipPath(clip_path)
        elif self._shape != "fullscreen" and not self._use_live_acrylic:
            clip_path = continuous_squircle_path(full.adjusted(1.0, 1.0, -1.0, -1.0), 18.0)
            p.setClipPath(clip_path)
        else:
            clip_path = None

        # 1. Surface Material (Live GPU Acrylic vs OLED Blackout vs Luminous Optical Frosted)
        if self._use_live_acrylic:
            # Windows 11 DWM is ALREADY live-blurring the real desktop behind us at 165 FPS!
            # Paint ONLY an airy specular frost highlight scaled cleanly by lv (ZERO mud!).
            if self._style == "frosted_dim":
                veil = QLinearGradient(full.left(), full.top(), full.left(), full.bottom())
                veil.setColorAt(0.0, QColor(12, 16, 26, int((75 + 55 * frac) * lv)))
                veil.setColorAt(1.0, QColor(6, 8, 14, int((115 + 65 * frac) * lv)))
                p.fillRect(full, veil)
            else:
                sheen = QLinearGradient(full.left(), full.top(), full.right(), full.bottom())
                sheen.setColorAt(0.0, QColor(255, 255, 255, int((26 + 16 * frac) * lv)))
                sheen.setColorAt(0.45, QColor(220, 232, 255, int((10 + 8 * frac) * lv)))
                sheen.setColorAt(1.0, QColor(18, 22, 34, int((24 + 26 * frac) * lv)))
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
            p.setOpacity(1.0)
        else:
            # Luminous Apple Frosted optical glass (circle zone, offscreen, drag preview, or no DWM)
            p.setOpacity(lv)
            if self._backdrop is not None and not self._backdrop.isNull():
                p.drawPixmap(full, self._backdrop, QRectF(self._backdrop.rect()))
            else:
                bg = QLinearGradient(full.left(), full.top(), full.right(), full.bottom())
                bg.setColorAt(0.0, QColor(42, 52, 74, 218))
                bg.setColorAt(0.5, QColor(24, 30, 46, 228))
                bg.setColorAt(1.0, QColor(14, 18, 30, 236))
                p.fillRect(full, bg)
            sheen = QLinearGradient(full.left(), full.top(), full.left(), full.height() * 0.45)
            sheen.setColorAt(0.0, QColor(255, 255, 255, 34))
            sheen.setColorAt(1.0, QColor(255, 255, 255, 0))
            p.fillRect(full, sheen)
            p.setOpacity(1.0)

        # 2. Floating Zone border & drag/resize knob
        if self._shape != "fullscreen":
            p.save()
            p.setClipping(False)
            border_path = clip_path
            if border_path is None:
                border_path = QPainterPath()
                border_path.addRoundedRect(full.adjusted(1.0, 1.0, -1.0, -1.0), 8.0, 8.0)
            if self._edit_zone_mode:
                p.setPen(QPen(QColor("#0A84FF"), 2.4, Qt.PenStyle.DashLine))
            else:
                rim = QLinearGradient(full.left(), full.top(), full.right(), full.bottom())
                rim.setColorAt(0.0, QColor(255, 255, 255, int(125 * lv)))
                rim.setColorAt(0.5, QColor(255, 255, 255, int(36 * lv)))
                rim.setColorAt(1.0, QColor(255, 255, 255, int(88 * lv)))
                p.setPen(QPen(rim, 1.25))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(border_path)
            if self._edit_zone_mode:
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

    @property
    def is_editing_zone(self) -> bool:
        return self._edit_mode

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
