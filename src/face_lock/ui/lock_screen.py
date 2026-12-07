"""Multi-monitor fullscreen Apple Face ID-style Lock Screen with Camera-Off Standby."""

from __future__ import annotations

from datetime import datetime
import math
import time

import cv2
import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QImage,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..config import FaceLockConfig
from ..worker import BiometricPacket


class _SecondaryCover(QWidget):
    """Dark lock cover for secondary monitors while primary monitor shows FaceID Lock Screen."""

    wake_requested = Signal()

    def __init__(self, geo, parent=None) -> None:
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setGeometry(geo)
        self.setStyleSheet("background-color: #040812;")
        lay = QVBoxLayout(self)
        lbl = QLabel("🔒 FaceLock AI — Màn hình đang được khóa")
        lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl.setStyleSheet("color: #475569; font-size: 18px; font-weight: 600;")
        lay.addWidget(lbl)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        self.wake_requested.emit()
        event.accept()


class _FaceIDOrb(QWidget):
    """Apple Face ID-inspired circular orb: Standby Glyph (Cam OFF) <-> Live Scanner <-> Checkmark."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setFixedSize(310, 310)
        self._img: QImage | None = None
        self._progress: float = 0.0
        self._is_owner: bool = False
        self._face_found: bool = False
        self._scanning: bool = False
        self._verified: bool = False
        self._phase: float = 0.0

    def set_standby(self) -> None:
        self._scanning = False
        self._verified = False
        self._face_found = False
        self._is_owner = False
        self._progress = 0.0
        self._img = None
        self.update()

    def set_scanning_started(self) -> None:
        self._scanning = True
        self._verified = False
        self._progress = 0.0
        self.update()

    def set_verified(self) -> None:
        self._verified = True
        self._scanning = False
        self._progress = 1.0
        self._img = None
        self.update()

    def update_scan(
        self, frame_bgr: np.ndarray, face_found: bool, is_owner: bool, progress: float
    ) -> None:
        rgb = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)
        h, w, ch = rgb.shape
        side = min(w, h)
        x0 = (w - side) // 2
        y0 = (h - side) // 2
        sq = np.ascontiguousarray(rgb[y0 : y0 + side, x0 : x0 + side])
        sh, sw, sch = sq.shape
        self._img = QImage(sq.data, sw, sh, sch * sw, QImage.Format.Format_RGB888).copy()
        self._scanning = True
        self._face_found = face_found
        self._is_owner = is_owner
        self._progress = progress
        self.update()

    def advance_anim(self) -> None:
        self._phase = (self._phase + (5.5 if self._scanning else 1.5)) % 360.0
        self.update()

    def _draw_faceid_glyph(self, p: QPainter, cx: float, cy: float, col: QColor) -> None:
        """Draw crisp minimalist Apple Face ID bracket glyph in standby mode."""
        s = 38.0
        c = 13.0
        p.setPen(QPen(col, 3.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.setBrush(Qt.BrushStyle.NoBrush)
        # 4 rounded corner brackets
        for sx, sy in ((-1, -1), (1, -1), (-1, 1), (1, 1)):
            x0, y0 = cx + sx * s, cy + sy * s
            p.drawLine(QPointF(x0, y0), QPointF(x0 - sx * c, y0))
            p.drawLine(QPointF(x0, y0), QPointF(x0, y0 - sy * c))
        # Minimal eyes & smile
        p.drawLine(QPointF(cx - 13, cy - 11), QPointF(cx - 13, cy - 4))
        p.drawLine(QPointF(cx + 13, cy - 11), QPointF(cx + 13, cy - 4))
        p.drawLine(QPointF(cx, cy - 9), QPointF(cx, cy + 5))
        smile = QRectF(cx - 14, cy + 4, 28, 14)
        p.drawArc(smile, 200 * 16, 140 * 16)

    def _draw_checkmark(self, p: QPainter, cx: float, cy: float) -> None:
        p.setPen(QPen(QColor("#34D399"), 7.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.drawLine(QPointF(cx - 28, cy + 2), QPointF(cx - 7, cy + 23))
        p.drawLine(QPointF(cx - 7, cy + 23), QPointF(cx + 32, cy - 22))

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        cx, cy = self.width() * 0.5, self.height() * 0.5
        inner_r = 124.0
        outer_r = 140.0

        # Circular inner core
        clip = QPainterPath()
        clip.addEllipse(QPointF(cx, cy), inner_r, inner_r)
        p.save()
        p.setClipPath(clip)
        p.fillRect(self.rect(), QColor("#091122"))

        if self._verified:
            p.fillRect(self.rect(), QColor(6, 78, 59, 170))
            self._draw_checkmark(p, cx, cy)
        elif self._scanning and self._img is not None:
            p.drawImage(
                QRectF(cx - inner_r, cy - inner_r, inner_r * 2, inner_r * 2),
                self._img,
            )
        elif self._scanning:
            self._draw_faceid_glyph(p, cx, cy, QColor("#38BDF8"))
        else:
            # Standby mode (Camera 100% OFF) — gentle breathing FaceID glyph
            pulse = 0.65 + 0.35 * math.sin(math.radians(self._phase * 2.0))
            col = QColor(148, 163, 184, int(170 * pulse + 55))
            self._draw_faceid_glyph(p, cx, cy, col)
        p.restore()

        # Outer track ring
        p.setPen(QPen(QColor(30, 41, 59, 210), 4.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QPointF(cx, cy), outer_r, outer_r)

        arc_rect = QRectF(cx - outer_r, cy - outer_r, outer_r * 2, outer_r * 2)
        if self._verified:
            p.setPen(QPen(QColor("#10B981"), 6.5))
            p.drawEllipse(QPointF(cx, cy), outer_r, outer_r)
        elif not self._scanning:
            # Subtle sleeping ring
            p.setPen(QPen(QColor(71, 85, 105, 160), 2.5, Qt.PenStyle.DashLine))
            p.drawEllipse(QPointF(cx, cy), outer_r, outer_r)
        elif not self._face_found:
            p.setPen(QPen(QColor("#38BDF8"), 4.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawArc(arc_rect, int(-self._phase * 16), 90 * 16)
        elif not self._is_owner:
            p.setPen(QPen(QColor("#EF4444"), 5.0))
            p.drawEllipse(QPointF(cx, cy), outer_r, outer_r)
        else:
            p.setPen(QPen(QColor("#10B981"), 6.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            span = int(-round(max(0.08, self._progress) * 360.0 * 16))
            p.drawArc(arc_rect, 90 * 16, span)

        p.setPen(QPen(QColor(255, 255, 255, 35), 1.4))
        p.drawEllipse(QPointF(cx, cy), inner_r, inner_r)
        p.end()


class LockScreenWindow(QWidget):
    """Fullscreen Apple Face ID-style lock screen with Camera-Off Standby & Wake-on-Interact."""

    unlocked = Signal(str)
    wake_scan_requested = Signal()

    def __init__(self, config: FaceLockConfig, parent=None) -> None:
        super().__init__(parent)
        self.config = config
        self._covers: list[_SecondaryCover] = []
        self._is_locked = False
        self._in_standby = False
        self._standby_entered_at: float = 0.0
        self._last_mouse_pos: tuple[int, int] | None = None
        self._pin_fail_count = 0
        self._pin_cooldown_until = 0.0

        self.setMouseTracking(True)
        self.setWindowTitle("FaceLock AI — Đã khóa")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setStyleSheet(
            """
            QWidget {
                background-color: #040812;
                color: #F8FAFC;
                font-family: "Segoe UI", sans-serif;
            }
            QLineEdit {
                background-color: #0F172A;
                border: 2px solid #334155;
                border-radius: 12px;
                padding: 10px 16px;
                font-size: 16px;
                color: #F8FAFC;
            }
            QLineEdit:focus {
                border-color: #38BDF8;
            }
            QPushButton {
                background-color: #0284C7;
                color: #FFFFFF;
                border: none;
                border-radius: 12px;
                padding: 10px 20px;
                font-size: 14px;
                font-weight: 700;
            }
            QPushButton:hover {
                background-color: #0EA5E9;
            }
            QPushButton#WakeBtn {
                background-color: #059669;
                border: 1px solid #34D399;
                padding: 10px 26px;
                font-size: 15px;
            }
            QPushButton#WakeBtn:hover {
                background-color: #10B981;
            }
            """
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(40, 44, 40, 34)
        root.setSpacing(12)

        # Clock & Date
        self.lbl_clock = QLabel("00:00")
        self.lbl_clock.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_clock.setStyleSheet("font-size: 66px; font-weight: 300; color: #F8FAFC;")

        self.lbl_date = QLabel("")
        self.lbl_date.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_date.setStyleSheet("font-size: 16px; color: #94A3B8;")

        root.addWidget(self.lbl_clock)
        root.addWidget(self.lbl_date)
        root.addStretch(1)

        # Camera hardware status pill (transparently confirms Cam ON vs OFF!)
        self.lbl_cam_pill = QLabel("⚪ Camera đang TẮT")
        self.lbl_cam_pill.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_cam_pill.setStyleSheet("font-size: 12px; font-weight: 600; color: #94A3B8;")
        root.addWidget(self.lbl_cam_pill)

        # Center FaceID Orb
        self.orb = _FaceIDOrb()
        orb_row = QHBoxLayout()
        orb_row.addStretch(1)
        orb_row.addWidget(self.orb)
        orb_row.addStretch(1)
        root.addLayout(orb_row)

        self.lbl_owner = QLabel(f"🔒 {self.config.owner_name}")
        self.lbl_owner.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_owner.setStyleSheet("font-size: 20px; font-weight: 700; color: #E2E8F0;")
        root.addWidget(self.lbl_owner)

        self.lbl_status = QLabel("Đang khởi động FaceID...")
        self.lbl_status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_status.setStyleSheet("font-size: 15px; font-weight: 600; color: #38BDF8;")
        root.addWidget(self.lbl_status)

        # Prominent Wake-FaceID button (shown in Standby mode when camera is OFF)
        wake_row = QHBoxLayout()
        wake_row.addStretch(1)
        self.btn_wake = QPushButton("🔓 Quét FaceID ngay (Space)")
        self.btn_wake.setObjectName("WakeBtn")
        self.btn_wake.clicked.connect(self._request_wake_scan)
        wake_row.addWidget(self.btn_wake)
        wake_row.addStretch(1)
        root.addLayout(wake_row)

        root.addStretch(1)

        # Backup PIN Unlock Box
        pin_box = QHBoxLayout()
        pin_box.addStretch(1)
        self.pin_input = QLineEdit()
        self.pin_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.pin_input.setPlaceholderText("Hoặc nhập mã PIN dự phòng...")
        self.pin_input.setFixedWidth(290)
        self.pin_input.returnPressed.connect(self._on_pin_submit)

        self.btn_pin = QPushButton("Mở khóa PIN")
        self.btn_pin.clicked.connect(self._on_pin_submit)

        pin_box.addWidget(self.pin_input)
        pin_box.addWidget(self.btn_pin)
        pin_box.addStretch(1)
        root.addLayout(pin_box)

        self.lbl_pin_err = QLabel("")
        self.lbl_pin_err.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_pin_err.setStyleSheet("font-size: 13px; color: #F87171; min-height: 20px;")
        root.addWidget(self.lbl_pin_err)

        self._anim_timer = QTimer(self)
        self._anim_timer.timeout.connect(self._tick_ui)
        self._anim_timer.start(45)

    @property
    def is_locked(self) -> bool:
        return self._is_locked

    @property
    def is_standby(self) -> bool:
        return self._in_standby

    def engage(self, start_scan: bool = True) -> None:
        self._is_locked = True
        self._pin_fail_count = 0
        self._last_mouse_pos = None
        self.pin_input.clear()
        self.lbl_pin_err.setText("")
        self.lbl_owner.setText(f"🔒 {self.config.owner_name}")

        if start_scan:
            self.enter_scanning_ui()
        else:
            self.enter_standby_ui()

        self._clear_covers()
        primary = QApplication.primaryScreen()
        for scr in QApplication.screens():
            if scr != primary:
                cov = _SecondaryCover(scr.geometry())
                cov.wake_requested.connect(self._request_wake_scan)
                cov.showFullScreen()
                self._covers.append(cov)

        if primary is not None:
            self.setGeometry(primary.geometry())
        self.showFullScreen()
        self.activateWindow()
        self.raise_()

    def enter_scanning_ui(self) -> None:
        self._in_standby = False
        self.orb.set_scanning_started()
        self.btn_wake.hide()
        self.lbl_cam_pill.setText("🔵 Camera: ĐANG QUÉT FACEID")
        self.lbl_cam_pill.setStyleSheet("font-size: 12px; font-weight: 700; color: #38BDF8;")
        self.lbl_status.setText("Hãy nhìn vào camera để mở khóa...")
        self.lbl_status.setStyleSheet("font-size: 15px; font-weight: 600; color: #38BDF8;")

    def enter_standby_ui(self) -> None:
        self._in_standby = True
        self._standby_entered_at = time.monotonic()
        self._last_mouse_pos = None
        self.orb.set_standby()
        self.btn_wake.show()
        self.lbl_cam_pill.setText("⚪ Camera: ĐANG TẮT (Chế độ ngủ tiết kiệm & riêng tư)")
        self.lbl_cam_pill.setStyleSheet("font-size: 12px; font-weight: 600; color: #94A3B8;")
        self.lbl_status.setText("Di chuyển chuột, nhấn phím Space hoặc bấm nút bên dưới để quét FaceID")
        self.lbl_status.setStyleSheet("font-size: 14px; font-weight: 500; color: #94A3B8;")

    def celebrate_and_unlock(self, reason: str) -> None:
        """Show crisp Apple Face ID green checkmark briefly before revealing desktop."""
        if not self._is_locked:
            return
        self.orb.set_verified()
        self.btn_wake.hide()
        self.lbl_cam_pill.setText("🟢 Đã xác thực — Camera ĐÃ TẮT ngay")
        self.lbl_cam_pill.setStyleSheet("font-size: 12px; font-weight: 700; color: #34D399;")
        self.lbl_status.setText(f"✓ {reason}")
        self.lbl_status.setStyleSheet("font-size: 16px; font-weight: 700; color: #34D399;")
        QTimer.singleShot(380, lambda: self.disengage(reason))

    def disengage(self, reason: str = "") -> None:
        if not self._is_locked:
            return
        self._is_locked = False
        self._in_standby = False
        self._clear_covers()
        self.hide()
        self.unlocked.emit(reason)

    def _clear_covers(self) -> None:
        for cov in self._covers:
            cov.close()
        self._covers.clear()

    def _request_wake_scan(self) -> None:
        if not self._is_locked or not self._in_standby:
            return
        self.enter_scanning_ui()
        self.wake_scan_requested.emit()

    def feed_packet(self, pkt: BiometricPacket) -> None:
        if not self._is_locked or self._in_standby:
            return
        a = pkt.analysis
        self.orb.update_scan(pkt.frame_bgr, a.face_found, a.is_owner, pkt.liveness_progress)
        rem = int(math.ceil(pkt.scan_remaining_sec))
        self.lbl_cam_pill.setText(f"🔵 Camera: ĐANG QUÉT FACEID (tự tắt sau {rem}s nếu không có người)")
        if pkt.liveness_text:
            self.lbl_status.setText(pkt.liveness_text)
            if a.face_found and a.is_owner:
                self.lbl_status.setStyleSheet("font-size: 15px; font-weight: 700; color: #34D399;")
            elif a.face_found and not a.is_owner:
                self.lbl_status.setStyleSheet("font-size: 15px; font-weight: 700; color: #F87171;")
            else:
                self.lbl_status.setStyleSheet("font-size: 15px; font-weight: 600; color: #38BDF8;")

    def _on_pin_submit(self) -> None:
        now = time.monotonic()
        if now < self._pin_cooldown_until:
            rem = int(math.ceil(self._pin_cooldown_until - now))
            self.lbl_pin_err.setText(f"Thử sai quá nhiều lần. Vui lòng chờ {rem} giây...")
            return
        if not self.config.has_pin:
            self.lbl_pin_err.setText("Chưa đặt mã PIN dự phòng. Hãy dùng FaceID.")
            return
        if self.config.check_pin(self.pin_input.text()):
            self.disengage("Đã mở khóa bằng mã PIN dự phòng")
        else:
            self._pin_fail_count += 1
            self.pin_input.clear()
            if self._pin_fail_count >= 5:
                self._pin_cooldown_until = now + 15.0
                self._pin_fail_count = 0
                self.lbl_pin_err.setText("Sai mã PIN 5 lần — tạm khóa nhập PIN 15 giây.")
            else:
                self.lbl_pin_err.setText(f"Mã PIN không đúng ({self._pin_fail_count}/5).")

    def _tick_ui(self) -> None:
        if not self._is_locked:
            return
        now_dt = datetime.now()
        self.lbl_clock.setText(now_dt.strftime("%H:%M:%S"))
        self.lbl_date.setText(now_dt.strftime("Ngày %d/%m/%Y"))
        self.orb.advance_anim()

    # Wake FaceID naturally when user returns and touches mouse or presses Space!
    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._is_locked and self._in_standby:
            if time.monotonic() - self._standby_entered_at > 1.2:
                pos = (int(event.position().x()), int(event.position().y()))
                if self._last_mouse_pos is None:
                    self._last_mouse_pos = pos
                elif math.hypot(pos[0] - self._last_mouse_pos[0], pos[1] - self._last_mouse_pos[1]) >= 24.0:
                    self._request_wake_scan()
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._is_locked and self._in_standby:
            if not self.pin_input.geometry().contains(event.position().toPoint()):
                self._request_wake_scan()
        super().mousePressEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Escape:
            event.accept()
            return
        if self._is_locked and self._in_standby:
            if event.key() == Qt.Key.Key_Space and not self.pin_input.hasFocus():
                self._request_wake_scan()
                event.accept()
                return
        super().keyPressEvent(event)

    def closeEvent(self, event) -> None:  # noqa: N802
        if self._is_locked:
            event.ignore()
            return
        self._clear_covers()
        event.accept()
