"""Guided 5-angle Owner Face Enrollment Wizard for FaceLock AI."""

from __future__ import annotations

import time

import cv2
import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..face_engine import FaceAnalysis, normalize_embedding
from ..worker import BiometricPacket

ENROLL_POSES: list[tuple[str, str]] = [
    ("Bước 1/5: Nhìn thẳng vào camera", "Giữ đầu thẳng tự nhiên, đủ sáng"),
    ("Bước 2/5: Xoay nhẹ mặt sang TRÁI", "Xoay nhẹ khoảng 15° sang trái"),
    ("Bước 3/5: Xoay nhẹ mặt sang PHẢI", "Xoay nhẹ khoảng 15° sang phải"),
    ("Bước 4/5: Hơi ngẩng đầu lên", "Ngẩng nhẹ khoảng 10° và nhìn camera"),
    ("Bước 5/5: Hơi cúi đầu xuống", "Cúi nhẹ khoảng 10° và nhìn camera"),
]


class _EnrollPreview(QWidget):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setMinimumSize(480, 340)
        self._img: QImage | None = None
        self._analysis = FaceAnalysis()
        self._hold_progress: float = 0.0

    def update_view(self, frame_bgr: np.ndarray, analysis: FaceAnalysis, hold_prog: float) -> None:
        rgb = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)
        h, w, ch = rgb.shape
        self._img = QImage(rgb.data, w, h, ch * w, QImage.Format.Format_RGB888).copy()
        self._analysis = analysis
        self._hold_progress = hold_prog
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        r = self.rect()
        path = QPainterPath()
        path.addRoundedRect(QRectF(r), 14, 14)
        p.setClipPath(path)
        p.fillRect(r, QColor("#040812"))

        if self._img is None:
            p.setPen(QColor("#94A3B8"))
            p.setFont(QFont("Segoe UI", 12))
            p.drawText(r, Qt.AlignmentFlag.AlignCenter, "Đang mở camera đăng ký khuôn mặt...")
            p.end()
            return

        iw, ih = self._img.width(), self._img.height()
        scale = min(r.width() / max(1, iw), r.height() / max(1, ih))
        dw, dh = iw * scale, ih * scale
        ox, oy = (r.width() - dw) * 0.5, (r.height() - dh) * 0.5
        p.drawImage(QRectF(ox, oy, dw, dh), self._img)

        # Circular guide reticle in center
        cx, cy = r.width() * 0.5, r.height() * 0.5
        rad = min(dw, dh) * 0.36
        ring_rect = QRectF(cx - rad, cy - rad, rad * 2, rad * 2)

        ring_col = QColor("#34D399") if self._analysis.quality_ok else QColor("#F59E0B")
        p.setPen(QPen(QColor(ring_col.red(), ring_col.green(), ring_col.blue(), 110), 2.5, Qt.PenStyle.DashLine))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QPointF(cx, cy), rad, rad)

        if self._hold_progress > 0.02:
            p.setPen(QPen(QColor("#10B981"), 6.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawArc(ring_rect, 90 * 16, int(-round(self._hold_progress * 360 * 16)))

        # Face bounding box
        if self._analysis.face_found:
            bx, by, bw, bh = self._analysis.bbox
            fr = QRectF(ox + bx * scale, oy + by * scale, bw * scale, bh * scale)
            p.setPen(QPen(ring_col, 2.0))
            p.drawRoundedRect(fr, 8, 8)
        p.end()


class EnrollDialog(QDialog):
    """Captures 5 clean multi-angle 128-D embeddings for the PC owner."""

    def __init__(self, current_name: str = "Chủ nhân", parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Đăng ký khuôn mặt chủ nhân — FaceLock AI")
        self.setModal(True)
        self.resize(620, 580)

        self.captured_embeddings: list[list[float]] = []
        self.owner_name: str = current_name

        self._step = 0
        self._step_samples: list[np.ndarray] = []
        self._hold_start: float | None = None
        self._hold_req_sec: float = 0.85
        self._cooldown_until: float = 0.0
        self._running: bool = False

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(12)

        top_row = QHBoxLayout()
        lbl_name = QLabel("Tên chủ nhân:")
        self.name_input = QLineEdit(current_name)
        self.name_input.setPlaceholderText("Ví dụ: Nguyễn Văn A")
        top_row.addWidget(lbl_name)
        top_row.addWidget(self.name_input, 1)
        lay.addLayout(top_row)

        self.lbl_step = QLabel(ENROLL_POSES[0][0])
        self.lbl_step.setStyleSheet("font-size: 16px; font-weight: 700; color: #34D399;")
        self.lbl_step.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.lbl_step)

        self.lbl_hint = QLabel("Nhấn 'Bắt đầu quét' để ghi nhận 5 góc khuôn mặt.")
        self.lbl_hint.setStyleSheet("color: #CBD5E1; font-size: 13px;")
        self.lbl_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.lbl_hint)

        self.preview = _EnrollPreview()
        lay.addWidget(self.preview, 1)

        self.progress = QProgressBar()
        self.progress.setRange(0, len(ENROLL_POSES))
        self.progress.setValue(0)
        self.progress.setFormat("Tiến độ: %v / %m góc")
        lay.addWidget(self.progress)

        btn_row = QHBoxLayout()
        self.btn_start = QPushButton("▶ Bắt đầu quét 5 góc")
        self.btn_start.setObjectName("LockBtn")
        self.btn_start.clicked.connect(self._on_start)

        btn_cancel = QPushButton("Hủy")
        btn_cancel.clicked.connect(self.reject)

        btn_row.addStretch(1)
        btn_row.addWidget(self.btn_start)
        btn_row.addWidget(btn_cancel)
        lay.addLayout(btn_row)

    def _on_start(self) -> None:
        self._step = 0
        self.captured_embeddings.clear()
        self._step_samples.clear()
        self._hold_start = None
        self._cooldown_until = time.monotonic() + 0.4
        self._running = True
        self.progress.setValue(0)
        self.btn_start.setEnabled(False)
        self.lbl_step.setText(ENROLL_POSES[0][0])
        self.lbl_hint.setText(ENROLL_POSES[0][1])

    def feed_packet(self, pkt: BiometricPacket) -> None:
        now = time.monotonic()
        analysis = pkt.analysis
        hold_prog = 0.0

        if self._running and self._step < len(ENROLL_POSES):
            if now < self._cooldown_until:
                self.lbl_hint.setText(f"{ENROLL_POSES[self._step][1]} — Chuẩn bị...")
            elif analysis.face_found and analysis.quality_ok and analysis.embedding is not None:
                if self._hold_start is None:
                    self._hold_start = now
                    self._step_samples.clear()
                self._step_samples.append(analysis.embedding)
                elapsed = now - self._hold_start
                hold_prog = min(1.0, elapsed / self._hold_req_sec)
                self.lbl_hint.setText(f"{ENROLL_POSES[self._step][1]} — Giữ yên ({int(hold_prog * 100)}%)")

                if elapsed >= self._hold_req_sec and len(self._step_samples) >= 3:
                    # Average + L2-normalize multiple clean frames for this pose -> ultra-stable template!
                    mean_emb = normalize_embedding(np.mean(self._step_samples, axis=0))
                    self.captured_embeddings.append([float(x) for x in mean_emb])
                    self._step += 1
                    self.progress.setValue(self._step)
                    self._hold_start = None
                    self._step_samples.clear()
                    self._cooldown_until = now + 0.9

                    if self._step >= len(ENROLL_POSES):
                        self._running = False
                        self.owner_name = self.name_input.text().strip() or "Chủ nhân"
                        self.lbl_step.setText("✓ Đăng ký khuôn mặt hoàn tất!")
                        self.lbl_hint.setText("Đã lưu 5 góc sinh trắc học 128-D.")
                        self.accept()
                        return
                    self.lbl_step.setText(ENROLL_POSES[self._step][0])
                    self.lbl_hint.setText(ENROLL_POSES[self._step][1])
            else:
                self._hold_start = None
                self._step_samples.clear()
                self.lbl_hint.setText(analysis.quality_hint or "Hãy đưa khuôn mặt vào giữa vòng tròn")

        self.preview.update_view(pkt.frame_bgr, analysis, hold_prog)
