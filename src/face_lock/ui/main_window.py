"""Main Control Center dashboard for FaceLock AI with native Windows Power/Session hooks."""

from __future__ import annotations

from datetime import datetime
import os
from pathlib import Path
import time
import winreg
import winsound

import cv2
from PySide6.QtCore import QEvent, QObject, QRectF, Qt, QTimer
from PySide6.QtGui import QAction, QCloseEvent, QColor, QFont, QIcon, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QSplitter,
    QSystemTrayIcon,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .. import __author__, __version__
from ..auth_service import is_auth_service_reachable
from ..config import FaceLockConfig, intruder_logs_dir, project_root, save_config, verify_config_integrity
from ..cred_vault import (
    delete_vault_record,
    get_current_windows_identity,
    get_windows_account_details,
    has_saved_vault,
    load_vault_record,
    save_windows_credential,
    verify_windows_password,
)
from ..face_engine import FaceAnalysis
from ..security import is_startup_enabled, lock_windows_workstation, set_startup_enabled
from ..smart_control import EyeAnalyticsSnapshot
from ..system_events import WindowsEventHook
from ..wellness import WellnessSnapshot
from ..worker import BiometricPacket, FaceLockWorker, WorkerMode
from .apple_tokens import AppleColors, AppleToggleRow
from .dynamic_island import DynamicIslandWindow, IslandState
from .enroll_dialog import EnrollDialog
from .lock_screen import LockScreenWindow
from .privacy_blur import ApplePrivacyBlurController


class _NoScrollWheelFilter(QObject):
    """Prevents mouse-wheel scrolling inside Settings from accidentally changing ComboBox/SpinBox values."""

    def eventFilter(self, obj, event):  # noqa: N802
        if event.type() == QEvent.Type.Wheel and not obj.hasFocus():
            event.ignore()
            return True
        return super().eventFilter(obj, event)


class _WinVaultDialog(QDialog):
    """Clean dialog supporting BOTH Microsoft Personal Account (MSA) and Local Windows accounts."""

    def __init__(self, acct_info: dict[str, str], saved_rec: dict | None = None, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Lưu kho mật khẩu Win+L (DPAPI)")
        self.setMinimumWidth(520)
        self._info = acct_info

        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(12)

        title = QLabel("Thiết lập tài khoản mở khóa màn hình gốc Windows (Win+L)")
        title.setStyleSheet("font-size: 14px; font-weight: 700; color: #F5F5F7;")
        lay.addWidget(title)

        form = QFormLayout()
        form.setSpacing(10)

        self.type_combo = QComboBox()
        self.type_combo.addItem("Tài khoản Microsoft cá nhân (MicrosoftAccount)", "microsoft")
        self.type_combo.addItem("Tài khoản cục bộ Windows (Local)", "local")

        init_type = (
            str(saved_rec.get("account_type", ""))
            if isinstance(saved_rec, dict) and saved_rec.get("account_type")
            else acct_info.get("account_type", "local")
        )
        t_idx = self.type_combo.findData(init_type)
        if t_idx >= 0:
            self.type_combo.setCurrentIndex(t_idx)
        self.type_combo.currentIndexChanged.connect(self._on_type_changed)
        form.addRow("Loại tài khoản:", self.type_combo)

        self.user_input = QLineEdit()
        saved_user = str(saved_rec.get("username", "")) if isinstance(saved_rec, dict) else ""
        if init_type == "microsoft":
            self.user_input.setText(saved_user if "@" in saved_user else acct_info.get("msa_email", ""))
            self.user_input.setPlaceholderText("Ví dụ: tenban@gmail.com hoặc tenban@outlook.com")
        else:
            self.user_input.setText(acct_info.get("local_username", ""))
            self.user_input.setPlaceholderText("Tên tài khoản Windows cục bộ")
        self.lbl_user = QLabel("Email Microsoft:" if init_type == "microsoft" else "Tên tài khoản:")
        form.addRow(self.lbl_user, self.user_input)

        self.pw_input = QLineEdit()
        self.pw_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.pw_input.setPlaceholderText("Nhập mật khẩu tài khoản Microsoft hoặc mật khẩu Windows...")
        form.addRow("Mật khẩu:", self.pw_input)

        self.chk_show_pw = QCheckBox("Hiện mật khẩu khi gõ")
        self.chk_show_pw.toggled.connect(
            lambda show: self.pw_input.setEchoMode(
                QLineEdit.EchoMode.Normal if show else QLineEdit.EchoMode.Password
            )
        )
        form.addRow("", self.chk_show_pw)
        lay.addLayout(form)

        note = QLabel(
            "• <b>Tài khoản Microsoft cá nhân:</b> Nhập đúng Email & <b>mật khẩu tài khoản Microsoft</b> "
            "(không dùng mã PIN 4 số Windows Hello). Hệ thống tự gắn miền <code>MicrosoftAccount</code> "
            "và mã hóa phần cứng DPAPI gắn riêng với Windows SID.<br>"
            "• <b>Lưu ý Windows 11:</b> Nếu máy đang bật <i>Only allow Windows Hello sign-in for Microsoft accounts</i> "
            "trong Windows Settings → Sign-in options, hãy tắt tùy chọn đó để Windows cho phép mở khóa bằng FaceLock AI."
        )
        note.setWordWrap(True)
        note.setTextFormat(Qt.TextFormat.RichText)
        note.setStyleSheet(
            "background-color: #11141E; border: 1px solid rgba(255,255,255,0.09); "
            "border-radius: 10px; padding: 10px; color: rgba(235,235,245,0.75); font-size: 11.5px; line-height: 1.45;"
        )
        lay.addWidget(note)

        btns = QHBoxLayout()
        btns.addStretch(1)
        btn_cancel = QPushButton("Hủy")
        btn_cancel.clicked.connect(self.reject)
        btn_ok = QPushButton("Lưu && Mã hóa DPAPI")
        btn_ok.setObjectName("PrimaryBtn")
        btn_ok.clicked.connect(self._on_submit)
        btns.addWidget(btn_cancel)
        btns.addWidget(btn_ok)
        lay.addLayout(btns)
        self.adjustSize()

    def _on_type_changed(self, _idx: int) -> None:
        is_msa = self.type_combo.currentData() == "microsoft"
        if is_msa:
            self.lbl_user.setText("Email Microsoft:")
            self.user_input.setPlaceholderText("Ví dụ: tenban@gmail.com hoặc tenban@outlook.com")
            if "@" not in self.user_input.text():
                self.user_input.setText(self._info.get("msa_email", ""))
        else:
            self.lbl_user.setText("Tên tài khoản:")
            self.user_input.setPlaceholderText("Tên tài khoản Windows cục bộ")
            if "@" in self.user_input.text() or not self.user_input.text().strip():
                self.user_input.setText(self._info.get("local_username", ""))

    def _on_submit(self) -> None:
        is_msa = self.type_combo.currentData() == "microsoft"
        user = self.user_input.text().strip()
        pw = self.pw_input.text()
        if is_msa and ("@" not in user or "." not in user.split("@", 1)[-1]):
            QMessageBox.warning(
                self,
                "Thiếu Email Microsoft",
                "Vui lòng nhập đúng địa chỉ Email tài khoản Microsoft cá nhân của bạn (ví dụ: tenban@gmail.com).",
            )
            return
        if not user:
            QMessageBox.warning(self, "Thiếu tên tài khoản", "Vui lòng nhập tên tài khoản Windows.")
            return
        if not pw:
            QMessageBox.warning(self, "Thiếu mật khẩu", "Vui lòng nhập mật khẩu đăng nhập.")
            return
        self.accept()

    def result_values(self) -> tuple[str, str, str, str]:
        acc_type = str(self.type_combo.currentData() or "local")
        user = self.user_input.text().strip()
        if "@" in user:
            acc_type = "microsoft"
        domain = "MicrosoftAccount" if acc_type == "microsoft" else self._info.get("local_domain", ".")
        return acc_type, domain, user, self.pw_input.text()


def create_facelock_icon(camera_active: bool = False) -> QIcon:
    pm = QPixmap(64, 64)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#064E3B") if not camera_active else QColor("#075985"))
    p.drawRoundedRect(2, 2, 60, 60, 16, 16)
    p.setPen(QPen(QColor("#34D399") if not camera_active else QColor("#38BDF8"), 4.0))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(14, 14, 36, 36, 10, 10)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#34D399") if not camera_active else QColor("#38BDF8"))
    p.drawEllipse(24, 24, 16, 16)
    p.end()
    return QIcon(pm)


class LiveFacePreview(QWidget):
    """On-demand biometric test preview (stays OFF by default so camera LED stays off!)."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setMinimumSize(520, 340)
        self._img: QImage | None = None
        self._analysis = FaceAnalysis()
        self._message = (
            "⚪ Camera đang TẮT (Chế độ ngủ Apple Face ID)\n\n"
            "Đèn webcam tắt hoàn toàn khi bạn làm việc bình thường.\n"
            "Camera chỉ tự bật đúng lúc mở khóa (hoặc khi bạn bấm 'Thử nhận diện Cam')."
        )
        self._error: str | None = None

    def set_message(self, msg: str) -> None:
        self._message = msg
        self._error = None
        self._img = None
        self.update()

    def set_error(self, err: str) -> None:
        self._error = err
        self.update()

    def update_packet(self, pkt: BiometricPacket) -> None:
        rgb = cv2.cvtColor(pkt.frame_bgr, cv2.COLOR_BGR2RGB)
        h, w, ch = rgb.shape
        self._img = QImage(rgb.data, w, h, ch * w, QImage.Format.Format_RGB888).copy()
        self._analysis = pkt.analysis
        self._error = None
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        r = self.rect()
        p.fillRect(r, QColor("#040812"))

        if self._img is None:
            p.setPen(QColor("#FCA5A5") if self._error else QColor("#94A3B8"))
            p.setFont(QFont("Segoe UI", 12, QFont.Weight.DemiBold))
            p.drawText(
                QRectF(r).adjusted(32, 32, -32, -32),
                Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                self._error or self._message,
            )
            p.end()
            return

        iw, ih = self._img.width(), self._img.height()
        scale = min(r.width() / max(1, iw), r.height() / max(1, ih))
        dw, dh = iw * scale, ih * scale
        ox, oy = (r.width() - dw) * 0.5, (r.height() - dh) * 0.5
        p.drawImage(QRectF(ox, oy, dw, dh), self._img)

        a = self._analysis
        if a.face_found:
            bx, by, bw, bh = a.bbox
            fr = QRectF(ox + bx * scale, oy + by * scale, bw * scale, bh * scale)
            if a.spoof_suspected:
                col = QColor("#FF453A")
                tag = f"⚠ TỪ CHỐI GIẢ MẠO • {a.spoof_reason or 'Màn hình / Video'}"
            elif a.is_owner:
                col = QColor("#10B981")
                tag = f"✓ CHỦ NHÂN • {a.confidence_pct}% (sim {a.similarity:.2f})"
            else:
                col = QColor("#EF4444")
                tag = f"⚠ NGƯỜI LẠ • {a.confidence_pct}% (sim {a.similarity:.2f})"

            p.setPen(QPen(col, 2.8 if a.spoof_suspected else 2.5))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(fr, 10, 10)

            p.setFont(QFont("Segoe UI", 10, QFont.Weight.Bold))
            tw = min(dw - 20.0, p.fontMetrics().horizontalAdvance(tag) + 20)
            tag_x = max(ox + 8.0, min(ox + dw - tw - 8.0, fr.left()))
            tag_rect = QRectF(tag_x, max(oy + 8, fr.top() - 32), tw, 26)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(col.red(), col.green(), col.blue(), 228))
            p.drawRoundedRect(tag_rect, 8, 8)
            p.setPen(QColor("#FFFFFF"))
            p.drawText(tag_rect, Qt.AlignmentFlag.AlignCenter, tag)

            if a.liveness_ready or a.pad_ready:
                modes: list[str] = []
                if a.low_light_enhanced:
                    modes.append("Bù sáng")
                if a.blur_compensated:
                    modes.append("Khử mờ")
                if a.temporal_fused:
                    modes.append("Đa khung")
                mode_sfx = f"  •  AI: {'+'.join(modes)}" if modes else ""
                pad_txt = f"AI Thật: {int(round(a.pad_real_prob * 100))}%  •  " if a.pad_ready else ""
                live_txt = (
                    f"{pad_txt}Mắt: {a.blink_score:.2f}  •  "
                    f"Sáng: {a.brightness:.0f}  •  Nét: {a.sharpness:.0f}{mode_sfx}"
                )
                p.setFont(QFont("Segoe UI", 9))
                lw = min(dw - 24.0, p.fontMetrics().horizontalAdvance(live_txt) + 22)
                lr = QRectF(ox + 12, oy + dh - 36, lw, 26)
                p.setBrush(QColor(127, 29, 29, 215) if a.spoof_suspected else QColor(15, 23, 42, 200))
                p.drawRoundedRect(lr, 8, 8)
                p.setPen(QColor("#FEE2E2") if a.spoof_suspected else QColor("#CBD5E1"))
                p.drawText(lr, Qt.AlignmentFlag.AlignCenter, live_txt)

        if self._error:
            err_rect = QRectF(16, r.height() - 68, r.width() - 32, 52)
            p.setBrush(QColor(127, 29, 29, 220))
            p.setPen(QPen(QColor("#EF4444"), 1.5))
            p.drawRoundedRect(err_rect, 10, 10)
            p.setPen(QColor("#FEE2E2"))
            p.drawText(
                err_rect.adjusted(10, 4, -10, -4),
                Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                self._error,
            )

        p.end()


class MainWindow(QMainWindow):
    """FaceLock AI Control Center, System Lifecycle Listener & Tray Daemon."""

    def __init__(
        self,
        config: FaceLockConfig,
        startup_mode: bool = False,
        lock_immediately: bool = False,
    ) -> None:
        super().__init__()
        self.config = config
        self._startup_mode = startup_mode
        self._force_quit = False
        self._preview_on = False
        self._last_system_wake_ts: float = 0.0
        self._ignore_wake_until: float = 0.0
        self._last_breach_mtime: float = self._latest_winlogon_breach_mtime()

        self._icon_idle = create_facelock_icon(camera_active=False)
        self._icon_active = create_facelock_icon(camera_active=True)
        self.setWindowTitle(f"FaceLock AI v{__version__} — by {__author__}")
        self.setWindowIcon(self._icon_idle)
        self.resize(1240, 780)
        self.setMinimumSize(1020, 660)

        self._enroll_dialog: EnrollDialog | None = None
        self._wheel_guard = _NoScrollWheelFilter(self)
        self._win_hook = WindowsEventHook()
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(300)
        self._save_timer.timeout.connect(self._save)

        # Primary Apple Dynamic Island (non-fullscreen morphing notch at top-center!)
        self._island = DynamicIslandWindow(self.config)
        self._island.unlocked.connect(self._on_screen_unlocked)
        self._island.wake_scan_requested.connect(self._on_lock_screen_wake_scan)
        self._island.lock_requested.connect(self._on_lock_now)
        self._island.privacy_guard_toggle_requested.connect(self._on_toggle_privacy_guard)
        self._island.gestures_toggle_requested.connect(self._on_toggle_hand_gestures)
        self._island.open_settings_requested.connect(self._restore_window)
        self._island.position_saved.connect(self._on_island_pos_saved)

        # Apple Vision / Galaxy S26 Live GPU Privacy Display (toggleable ON/OFF!)
        self._privacy_blur = ApplePrivacyBlurController(parent=self)
        self._privacy_blur.configure(
            style=self.config.privacy_blur_style,
            shape=self.config.privacy_blur_shape,
            intensity_pct=int(self.config.privacy_blur_intensity),
            zone_rect=tuple(self.config.privacy_zone_rect[:4]) if len(self.config.privacy_zone_rect) == 4 else None,
        )
        self._privacy_blur.snoozed.connect(
            lambda sec: self._append_log(f"👁 Tạm hiện rõ màn hình trong {sec:.0f}s (Esc).")
        )
        self._privacy_blur.zone_saved.connect(self._on_privacy_zone_saved)

        # Optional legacy fullscreen lock screen (only used if user turns OFF Dynamic Island)
        self._fullscreen_lock = LockScreenWindow(self.config)
        self._fullscreen_lock.unlocked.connect(self._on_screen_unlocked)
        self._fullscreen_lock.wake_scan_requested.connect(self._on_lock_screen_wake_scan)

        self._worker = FaceLockWorker(self.config, parent=self)
        self._worker.packet_ready.connect(self._on_packet_ready)
        self._worker.unlock_verified.connect(self._on_face_unlock_verified)
        self._worker.scan_timed_out.connect(self._on_scan_timed_out)
        self._worker.idle_lock_triggered.connect(self._on_idle_lock_triggered)
        self._worker.attention_kept_awake.connect(self._on_attention_kept_awake)
        self._worker.camera_power_changed.connect(self._on_camera_power_changed)
        self._worker.intruder_captured.connect(self._on_intruder_captured)
        self._worker.peeker_detected.connect(self._on_peeker_detected)
        self._worker.peeker_updated.connect(self._on_peeker_updated)
        self._worker.peeker_cleared.connect(self._on_peeker_cleared)
        self._worker.eye_analytics_updated.connect(self._on_eye_analytics_updated)
        self._worker.wellness_updated.connect(self._on_wellness_updated)
        self._worker.gaze_privacy_changed.connect(self._on_gaze_privacy_changed)
        self._worker.posture_calibrated_ready.connect(self._on_posture_calibrated)
        self._worker.smart_action_triggered.connect(self._on_smart_action_triggered)
        self._worker.lock_hotkey_pressed.connect(self._on_lock_now)
        self._worker.privacy_guard_hotkey_pressed.connect(self._on_toggle_privacy_guard)
        self._worker.smart_gestures_hotkey_pressed.connect(self._on_toggle_hand_gestures)
        self._worker.error_occurred.connect(self._on_worker_error)
        self._worker.status_message.connect(self._on_worker_status)

        self._build_ui()
        # Guard every QComboBox & QSpinBox from accidental mouse-wheel changes while scrolling
        for w in (*self.findChildren(QComboBox), *self.findChildren(QSpinBox)):
            w.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            w.installEventFilter(self._wheel_guard)
        self._build_tray()
        self._refresh_profile_status()
        self._refresh_intruder_list()

        # Register native Windows Power, Monitor-On & Session hooks on our HWND
        self._win_hook.register(int(self.winId()))
        if self._win_hook.is_registered:
            self._append_log("✓ Đã kết nối sự kiện hệ thống Windows (Sleep/Wake, Bật màn hình, Phiên làm việc).")

        # Start in PRIVACY_GUARD only if user explicitly left it enabled; otherwise SLEEP (Camera 100% OFF!)
        self._worker.set_mode(self._default_idle_worker_mode())
        self._worker.start()

        # Flash the Dynamic Island briefly (3s) on open, then smoothly auto-vanish!
        self._island.sync_idle_visibility(flash_briefly=not startup_mode)

        should_lock_now = lock_immediately or (
            startup_mode
            and self.config.lock_on_boot
            and (self.config.is_enrolled or self.config.has_pin)
        )
        if should_lock_now:
            QTimer.singleShot(450, lambda: self._engage_lock(start_scan=True, source="Khởi động máy"))

    @property
    def _active_lock_ui(self):
        return self._island if self.config.use_dynamic_island else self._fullscreen_lock

    # ------------------------------------------------------------------
    # Native Windows OS Event Interceptor (Sleep / Wake / Monitor On / Unlock)
    # ------------------------------------------------------------------
    def nativeEvent(self, eventType, message):  # noqa: N802
        try:
            self._win_hook.parse_native_event(
                bytes(eventType),
                int(message),
                on_system_sleep=self._handle_os_sleep,
                on_system_wake=self._handle_os_wake,
                on_display_on=self._handle_os_display_on,
                on_display_off=self._handle_os_display_off,
                on_session_unlock=self._handle_os_session_unlock,
            )
        except Exception:
            pass
        return super().nativeEvent(eventType, message)

    def _can_lock(self) -> bool:
        return self.config.is_enrolled or self.config.has_pin

    def _default_idle_worker_mode(self) -> WorkerMode:
        if (
            self.config.eye_analytics_enabled
            or self.config.hand_gestures_enabled
            or self.config.privacy_gaze_blur_enabled
            or self.config.drowsiness_alert_enabled
            or self.config.posture_alert_enabled
            or self.config.break_reminder_enabled
        ):
            return WorkerMode.SMART_ASSIST
        if self.config.privacy_guard_enabled:
            return WorkerMode.PRIVACY_GUARD
        return WorkerMode.SLEEP

    def _handle_os_sleep(self) -> None:
        self._append_log("🌙 Windows đang vào chế độ Sleep — đảm bảo Camera TẮT hoàn toàn.")
        self._preview_on = False
        self.btn_toggle_cam.setText("▶ Thử nhận diện Cam")
        if self._active_lock_ui.is_locked:
            self._active_lock_ui.enter_standby_ui()
            self._worker.enter_lock_standby()
        else:
            self._worker.set_mode(WorkerMode.SLEEP)

    def _handle_os_wake(self, _reason: str) -> None:
        now = time.monotonic()
        if now < self._ignore_wake_until or now - self._last_system_wake_ts < 3.0:
            return
        self._last_system_wake_ts = now
        self._append_log("⚡ Máy tính vừa thức dậy từ Sleep/Hibernate.")
        if self._active_lock_ui.is_locked:
            self._active_lock_ui.enter_scanning_ui()
            self._worker.trigger_faceid_scan()
        elif self.config.lock_on_wake and self._can_lock():
            QTimer.singleShot(
                350, lambda: self._engage_lock(start_scan=True, source="Thức dậy từ Sleep")
            )

    def _handle_os_display_off(self) -> None:
        if self._active_lock_ui.is_locked:
            self._active_lock_ui.enter_standby_ui()
            self._worker.enter_lock_standby()

    def _handle_os_display_on(self) -> None:
        now = time.monotonic()
        if now < self._ignore_wake_until or now - self._last_system_wake_ts < 2.5:
            return
        self._last_system_wake_ts = now
        self._append_log("💡 Màn hình vừa bật sáng lại.")
        if self._active_lock_ui.is_locked:
            self._active_lock_ui.enter_scanning_ui()
            self._worker.trigger_faceid_scan()
        elif self.config.lock_on_display_wake and self._can_lock():
            QTimer.singleShot(
                300, lambda: self._engage_lock(start_scan=True, source="Màn hình bật sáng")
            )

    def _latest_winlogon_breach_mtime(self) -> float:
        latest = 0.0
        try:
            for fp in intruder_logs_dir().glob("winlogon_intruder_*.jpg"):
                latest = max(latest, fp.stat().st_mtime)
        except OSError:
            pass
        return latest

    def _check_winlogon_breach_on_return(self) -> bool:
        newest = self._latest_winlogon_breach_mtime()
        if newest > self._last_breach_mtime + 0.5:
            self._last_breach_mtime = newest
            self._refresh_intruder_list()
            self._island.show_peeker_alert("Phát hiện kẻ lạ thử mở Win+L", saved_photo=True)
            self._append_log("⚠ CẢNH BÁO: Có kẻ lạ/ảnh giả đã thử mở khóa Win+L khi bạn vắng mặt — xem tab Nhật ký!")
            return True
        return False

    def _handle_os_session_unlock(self) -> None:
        now = time.monotonic()
        # Suppress any trailing wake/display-on events for 8s right after Win+L unlock
        self._ignore_wake_until = now + 8.0
        self._last_system_wake_ts = now

        if not self.config.lock_on_session_unlock:
            if self._active_lock_ui.is_locked:
                self._active_lock_ui.disengage("Đã mở khóa phiên Windows")
            elif not self._check_winlogon_breach_on_return():
                self._island.flash_unlocked_banner("FaceID ✓  •  Đã mở khóa")
            self._worker.set_mode(self._default_idle_worker_mode())
            self._append_log("🔓 Đã mở khóa Windows — bỏ qua quét lặp.")
            return

        self._append_log("🔓 Phiên Windows vừa mở khóa — chạy lớp quét bổ sung.")
        if self._active_lock_ui.is_locked:
            self._active_lock_ui.enter_scanning_ui()
            self._worker.trigger_faceid_scan()
        elif self._can_lock():
            QTimer.singleShot(
                300, lambda: self._engage_lock(start_scan=True, source="Mở khóa phiên Windows")
            )

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        root = QWidget()
        self.setCentralWidget(root)
        main_lay = QVBoxLayout(root)
        main_lay.setContentsMargins(0, 0, 0, 0)
        main_lay.setSpacing(0)

        main_lay.addWidget(self._build_header())

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setContentsMargins(14, 12, 14, 12)
        splitter.setHandleWidth(8)

        left = QWidget()
        left_lay = QVBoxLayout(left)
        left_lay.setContentsMargins(0, 0, 0, 0)
        left_lay.setSpacing(10)

        self.preview = LiveFacePreview()
        left_lay.addWidget(self.preview, 1)
        left_lay.addWidget(self._build_status_card())

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_system_tab(), "⚡ Hệ thống")
        self.tabs.addTab(self._build_winlogon_tab(), "🪟 Win+L")
        self.tabs.addTab(self._build_security_tab(), "🛡 Bảo mật 3D")
        self.tabs.addTab(self._build_smart_control_tab(), "🖐 Cử chỉ && Mắt")
        self.tabs.addTab(self._build_intruder_tab(), "📸 Nhật ký")

        splitter.addWidget(left)
        splitter.addWidget(self.tabs)
        splitter.setSizes([560, 640])
        main_lay.addWidget(splitter, 1)

    def _build_header(self) -> QFrame:
        bar = QFrame()
        bar.setObjectName("HeaderBar")
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(16, 10, 16, 10)
        lay.setSpacing(10)

        col = QVBoxLayout()
        col.setSpacing(1)
        t = QLabel(f"FaceLock AI v{__version__}  •  by {__author__}")
        t.setObjectName("TitleLabel")
        s = QLabel("Camera TẮT khi nghỉ • Khóa: Ctrl+Alt+L • Chống nhìn: Ctrl+Alt+P • Cử chỉ: Ctrl+Alt+G")
        s.setObjectName("MutedLabel")
        col.addWidget(t)
        col.addWidget(s)
        lay.addLayout(col)
        lay.addStretch(1)

        self.btn_toggle_cam = QPushButton("▶ Thử nhận diện Cam")
        self.btn_toggle_cam.setToolTip("Bật tạm webcam để kiểm tra độ khớp khuôn mặt (tắt đi để camera nghỉ)")
        self.btn_toggle_cam.clicked.connect(self._on_toggle_preview)
        lay.addWidget(self.btn_toggle_cam)

        self.btn_enroll = QPushButton("👤 Đăng ký khuôn mặt")
        self.btn_enroll.setObjectName("PrimaryBtn")
        self.btn_enroll.clicked.connect(self._on_open_enroll)
        lay.addWidget(self.btn_enroll)

        self.btn_pin = QPushButton("🔑 Đặt mã PIN")
        self.btn_pin.clicked.connect(self._on_set_pin)
        lay.addWidget(self.btn_pin)

        self.btn_lock = QPushButton("🏝 Quét FaceID (Ctrl+Alt+L)")
        self.btn_lock.setObjectName("LockBtn")
        self.btn_lock.setMinimumWidth(195)
        self.btn_lock.clicked.connect(self._on_lock_now)
        lay.addWidget(self.btn_lock)
        return bar

    def _build_status_card(self) -> QFrame:
        card = QFrame()
        card.setObjectName("Card")
        lay = QHBoxLayout(card)
        lay.setContentsMargins(14, 10, 14, 10)
        lay.setSpacing(18)

        def _item(title: str) -> QLabel:
            c = QVBoxLayout()
            c.setSpacing(2)
            tl = QLabel(title)
            tl.setObjectName("MutedLabel")
            vl = QLabel("—")
            vl.setStyleSheet("font-weight: 700; font-size: 13px;")
            c.addWidget(tl)
            c.addWidget(vl)
            lay.addLayout(c)
            return vl

        self.lbl_cam_hw = _item("Trạng thái Camera thực")
        self.lbl_cam_hw.setText("⚪ ĐANG TẮT (Chế độ ngủ)")
        self.lbl_cam_hw.setStyleSheet("font-weight: 700; color: #34D399;")

        self.lbl_owner_badge = _item("Khuôn mặt chủ nhân")
        self.lbl_pin_badge = _item("Mã PIN dự phòng")
        self.lbl_sys_badge = _item("Kết nối Windows")
        lay.addStretch(1)
        return card

    def _build_system_tab(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        inner = QWidget()
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(10, 10, 10, 16)
        lay.setSpacing(12)

        # Group 0: Dynamic Island Studio • Crystal Liquid Glass (165 FPS)
        g_di = QGroupBox("🏝 Dynamic Island Studio • Crystal Liquid Glass (165 FPS)")
        v_di = QVBoxLayout(g_di)
        v_di.setSpacing(8)

        self.chk_dynamic_island = AppleToggleRow(
            "Dùng Dynamic Island nổi 165 FPS Crystal Liquid Glass",
            "Kính lỏng trong suốt nổi mép trên: Nhạc, Lời đồng bộ, Volume, Hẹn giờ, Kệ File & Face ID",
            checked=self.config.use_dynamic_island,
            on_toggled=self._on_dynamic_island_toggled,
        )
        v_di.addWidget(self.chk_dynamic_island)

        f_di = QFormLayout()
        f_di.setSpacing(8)

        self.island_preset_combo = QComboBox()
        self.island_preset_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.island_preset_combo.setMinimumContentsLength(14)
        self.island_preset_combo.addItem("Liquid Glass (Trong sáng chuẩn DynamicRust)", "liquid")
        self.island_preset_combo.addItem("Crystal (Pha lê siêu trong suốt)", "crystal")
        self.island_preset_combo.addItem("Frosted (Kính mờ mịn Apple)", "frosted")
        self.island_preset_combo.addItem("Smoked (Kính tối Obsidian)", "smoked")
        p_idx = self.island_preset_combo.findData(self.config.island_glass_preset)
        if p_idx >= 0:
            self.island_preset_combo.setCurrentIndex(p_idx)
        self.island_preset_combo.currentIndexChanged.connect(self._on_island_preset_changed)
        f_di.addRow("Chất liệu kính:", self.island_preset_combo)

        op_row = QHBoxLayout()
        self.sl_island_opacity = QSlider(Qt.Orientation.Horizontal)
        self.sl_island_opacity.setRange(35, 95)
        self.sl_island_opacity.setValue(int(self.config.island_glass_opacity))
        self.lbl_island_opacity = QLabel(f"{int(self.config.island_glass_opacity)}%")
        self.lbl_island_opacity.setStyleSheet("color: #64D2FF; font-weight: 700; min-width: 40px;")
        self.sl_island_opacity.valueChanged.connect(self._on_island_opacity_changed)
        op_row.addWidget(self.sl_island_opacity, 1)
        op_row.addWidget(self.lbl_island_opacity)
        f_di.addRow("Độ đục kính:", op_row)

        self.spin_lyrics_offset = QSpinBox()
        self.spin_lyrics_offset.setRange(-5000, 5000)
        self.spin_lyrics_offset.setSingleStep(100)
        self.spin_lyrics_offset.setSuffix(" ms")
        self.spin_lyrics_offset.setValue(int(self.config.island_lyrics_offset_ms))
        self.spin_lyrics_offset.valueChanged.connect(self._on_island_lyrics_offset_changed)
        f_di.addRow("Chỉnh lệch lời hát:", self.spin_lyrics_offset)

        self.spin_island_sec = QSpinBox()
        self.spin_island_sec.setRange(2, 15)
        self.spin_island_sec.setSuffix(" giây")
        self.spin_island_sec.setValue(self.config.island_auto_hide_sec)
        self.spin_island_sec.valueChanged.connect(self._on_island_sec_changed)
        f_di.addRow("Tự thu/ẩn sau:", self.spin_island_sec)
        v_di.addLayout(f_di)

        self.sw_island_glow = AppleToggleRow(
            "Hào quang màu theo bìa nhạc & trạng thái",
            "Kính lỏng tự chiết xuất màu chủ đạo từ bìa bài hát (Spotify / YouTube / Chrome)",
            checked=self.config.island_ambient_glow,
            on_toggled=lambda v: self._on_island_visual_toggle("island_ambient_glow", v),
            accent=AppleColors.SYSTEM_INDIGO,
        )
        self.sw_island_media = AppleToggleRow(
            "Trình phát nhạc hệ thống (WinRT SMTC)",
            "Hiện bìa nhạc, thanh tua kéo trực tiếp, EQ sóng âm và điều khiển bài hát",
            checked=self.config.island_media_enabled,
            on_toggled=lambda v: self._on_island_visual_toggle("island_media_enabled", v),
            accent=AppleColors.SYSTEM_BLUE,
        )
        self.sw_island_lyrics = AppleToggleRow(
            "Lời bài hát đồng bộ trực tiếp (Live Synced Lyrics)",
            "Tự tải lời LRCLIB + lưu cache máy, chạy mượt ở cả thanh gọn lẫn sân khấu 3 dòng",
            checked=self.config.island_lyrics_enabled,
            on_toggled=lambda v: self._on_island_visual_toggle("island_lyrics_enabled", v),
            accent=AppleColors.SYSTEM_TEAL,
        )
        self.sw_island_web_filter = AppleToggleRow(
            "Lọc clip ngắn Web (TikTok / Shorts / Reels)",
            "Bỏ qua video ngắn < 55 giây trên trình duyệt để không làm rối Island",
            checked=self.config.island_web_filter_shorts,
            on_toggled=lambda v: self._set_cfg("island_web_filter_shorts", v),
        )
        self.sw_island_scroll_vol = AppleToggleRow(
            "Cuộn chuột trên Island chỉnh âm lượng (Volume Flyout)",
            "Lăn con lăn chuột trực tiếp lên viên thuốc hoặc bấm phím loa Windows",
            checked=self.config.island_scroll_volume,
            on_toggled=lambda v: self._set_cfg("island_scroll_volume", v),
        )
        self.sw_island_hover_exp = AppleToggleRow(
            "Di chuột lên viên thuốc để bung mở rộng",
            "Tự mở bảng Media / FaceLock / Hẹn giờ / Kệ File / Hệ thống khi rê chuột vào",
            checked=self.config.island_hover_expand,
            on_toggled=lambda v: self._set_cfg("island_hover_expand", v),
        )
        self.sw_island_dots = AppleToggleRow(
            "Chấm bảo mật Camera (xanh) / Mic (cam) & Pin",
            "Hiển thị chấm trạng thái chuẩn iOS và % Pin ngay trên thanh gọn",
            checked=self.config.island_show_privacy_dots,
            on_toggled=self._on_island_dots_toggled,
        )
        self.chk_island_auto = AppleToggleRow(
            "Tự động ẩn khi thật sự rảnh (không có nhạc)",
            "Tắt để Island luôn nổi gọn mép trên; bật để tự ẩn lúc không phát nhạc / không bấm giờ",
            checked=self.config.island_auto_hide,
            on_toggled=self._on_island_autohide_toggled,
        )
        self.sw_island_edge_lip = AppleToggleRow(
            "Thu gọn thành thanh mép trên mảnh khi ẩn",
            "Chừa lại dải kính 6px siêu mảnh ở mép trên để chạm gọi ra ngay",
            checked=self.config.island_edge_lip_autohide,
            on_toggled=lambda v: self._on_island_visual_toggle("island_edge_lip_autohide", v),
        )
        self.sw_island_fs_hide = AppleToggleRow(
            "Tự ẩn khi chơi Game / xem video toàn màn hình",
            "Phát hiện ứng dụng Fullscreen để không che khuất tầm nhìn",
            checked=self.config.island_fullscreen_autohide,
            on_toggled=lambda v: self._on_island_visual_toggle("island_fullscreen_autohide", v),
        )
        self.sw_island_ghost = AppleToggleRow(
            "Ghost Mode (Ẩn khỏi OBS & quay màn hình)",
            "WDA_EXCLUDEFROMCAPTURE: chỉ mắt bạn thấy (TẮT nếu bạn muốn quay video / chụp thấy Island)",
            checked=self.config.island_ghost_mode,
            on_toggled=lambda v: self._on_island_visual_toggle("island_ghost_mode", v),
            accent=AppleColors.SYSTEM_ORANGE,
        )
        self.sw_island_snap = AppleToggleRow(
            "Hút nam châm khi kéo di chuyển (giữ Shift để tự do)",
            "Kéo ngang thanh Island để di chuyển, tự hút về giữa hoặc 2 bên mép",
            checked=self.config.island_magnetic_snap,
            on_toggled=lambda v: self._set_cfg("island_magnetic_snap", v),
        )
        self.chk_escalate_win = AppleToggleRow(
            "Bảo mật cao: đẩy sang khóa Windows (Win+L)",
            "Tự động khóa gốc Windows nếu nhập sai PIN 3 lần hoặc có kẻ lạ",
            checked=self.config.escalate_to_windows_lock,
            on_toggled=lambda v: self._set_cfg("escalate_to_windows_lock", v),
            accent=AppleColors.SYSTEM_RED,
        )

        for row_w in (
            self.sw_island_glow,
            self.sw_island_media,
            self.sw_island_lyrics,
            self.sw_island_web_filter,
            self.sw_island_scroll_vol,
            self.sw_island_hover_exp,
            self.sw_island_dots,
            self.chk_island_auto,
            self.sw_island_edge_lip,
            self.sw_island_fs_hide,
            self.sw_island_ghost,
            self.sw_island_snap,
            self.chk_escalate_win,
        ):
            v_di.addWidget(row_w)

        di_btns = QHBoxLayout()
        di_btns.setSpacing(8)
        btn_di_preview = QPushButton("✨ Mở rộng Island ngay")
        btn_di_preview.clicked.connect(self._on_island_preview_clicked)
        btn_di_center = QPushButton("⌖ Đặt về giữa màn hình")
        btn_di_center.clicked.connect(self._on_island_reset_pos)
        di_btns.addWidget(btn_di_preview, 1)
        di_btns.addWidget(btn_di_center, 1)
        v_di.addLayout(di_btns)
        lay.addWidget(g_di)

        # Group 1: Windows Boot / Wake / Display Triggers (Apple Face ID triggers!)
        g_trig = QGroupBox("🚀 Tự động bật FaceID theo sự kiện Windows")
        v_trig = QVBoxLayout(g_trig)
        v_trig.setSpacing(8)

        self.chk_startup = AppleToggleRow(
            "Tự khởi động ngầm cùng Windows",
            "Chạy nền gọn nhẹ ngay khi mở máy, không hiện cửa sổ CMD",
            checked=is_startup_enabled(),
            on_toggled=self._on_startup_toggled,
        )
        self.chk_lock_boot = AppleToggleRow(
            "Quét bổ sung khi vừa vào desktop",
            "Nên TẮT nếu bạn đã dùng mở khóa màn hình gốc Win+L",
            checked=self.config.lock_on_boot,
            on_toggled=lambda v: self._set_cfg("lock_on_boot", v),
        )
        self.chk_lock_wake = AppleToggleRow(
            "Quét bổ sung khi thức dậy từ Sleep",
            "Nên TẮT để tránh quét 2 lần sau khi mở khóa Win+L",
            checked=self.config.lock_on_wake,
            on_toggled=lambda v: self._set_cfg("lock_on_wake", v),
        )
        self.chk_lock_disp = AppleToggleRow(
            "Quét bổ sung khi màn hình bật sáng lại",
            "Nên TẮT để tránh quét lặp không cần thiết",
            checked=self.config.lock_on_display_wake,
            on_toggled=lambda v: self._set_cfg("lock_on_display_wake", v),
        )
        self.chk_lock_sess = AppleToggleRow(
            "Quét bổ sung ngay sau khi mở khóa Win+L",
            "Nên TẮT — mặc định chỉ báo nhẹ FaceID ✓ rồi ẩn",
            checked=self.config.lock_on_session_unlock,
            on_toggled=lambda v: self._set_cfg("lock_on_session_unlock", v),
        )
        for trig_w in (
            self.chk_startup,
            self.chk_lock_boot,
            self.chk_lock_wake,
            self.chk_lock_disp,
            self.chk_lock_sess,
        ):
            v_trig.addWidget(trig_w)
        lay.addWidget(g_trig)

        # Group 2: On-Demand Camera Auto-Off & Idle Attention-Aware Lock
        g_cam = QGroupBox("📷 Điều phối Camera thông minh (Apple Face ID)")
        v_cam = QVBoxLayout(g_cam)
        v_cam.setSpacing(8)

        self.chk_idle_lock = AppleToggleRow(
            "Tự khóa khi rảnh chuột & phím",
            "Theo dõi 0% camera — chỉ kích hoạt khi hết thời gian chờ",
            checked=self.config.idle_lock_enabled,
            on_toggled=lambda v: self._set_cfg("idle_lock_enabled", v),
        )
        self.chk_attention = AppleToggleRow(
            "Apple Attention-Aware (chống khóa nhầm)",
            "Liếc camera 1.8s trước khi khóa — đang xem phim sẽ KHÔNG khóa",
            checked=self.config.attention_check_enabled,
            on_toggled=lambda v: self._set_cfg("attention_check_enabled", v),
            accent=AppleColors.SYSTEM_BLUE,
        )
        v_cam.addWidget(self.chk_idle_lock)
        v_cam.addWidget(self.chk_attention)

        f_cam = QFormLayout()
        f_cam.setSpacing(8)

        self.spin_scan_timeout = QSpinBox()
        self.spin_scan_timeout.setRange(5, 30)
        self.spin_scan_timeout.setSuffix(" giây")
        self.spin_scan_timeout.setValue(self.config.scan_timeout_sec)
        self.spin_scan_timeout.valueChanged.connect(lambda v: self._set_cfg("scan_timeout_sec", v))
        f_cam.addRow("Tự tắt Cam khóa sau:", self.spin_scan_timeout)

        self.spin_idle_sec = QSpinBox()
        self.spin_idle_sec.setRange(15, 1800)
        self.spin_idle_sec.setSingleStep(15)
        self.spin_idle_sec.setSuffix(" giây")
        self.spin_idle_sec.setValue(self.config.idle_timeout_sec)
        self.spin_idle_sec.valueChanged.connect(lambda v: self._set_cfg("idle_timeout_sec", v))
        f_cam.addRow("Khóa sau khi rảnh:", self.spin_idle_sec)

        self.idle_action_combo = QComboBox()
        self.idle_action_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.idle_action_combo.setMinimumContentsLength(14)
        self.idle_action_combo.addItem("Khóa bằng FaceLock AI (màn hình ngủ)", "facelock")
        self.idle_action_combo.addItem("Khóa màn hình Windows chuẩn (Win+L)", "windows_lock")
        idx = self.idle_action_combo.findData(self.config.idle_lock_action)
        if idx >= 0:
            self.idle_action_combo.setCurrentIndex(idx)
        self.idle_action_combo.currentIndexChanged.connect(self._on_idle_action_changed)
        f_cam.addRow("Hành động khi rảnh:", self.idle_action_combo)

        self.cam_combo = QComboBox()
        self.cam_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.cam_combo.setMinimumContentsLength(10)
        for i in range(4):
            self.cam_combo.addItem(f"Camera #{i}", i)
        cidx = self.cam_combo.findData(self.config.camera_index)
        if cidx >= 0:
            self.cam_combo.setCurrentIndex(cidx)
        self.cam_combo.currentIndexChanged.connect(self._on_camera_changed)
        f_cam.addRow("Thiết bị camera:", self.cam_combo)
        v_cam.addLayout(f_cam)

        btn_hide_tray = QPushButton("🗕 Thu gọn chạy ngầm ở Khay hệ thống (Tắt hẳn Camera)")
        btn_hide_tray.clicked.connect(self._hide_to_tray)
        v_cam.addWidget(btn_hide_tray)
        lay.addWidget(g_cam)

        note = QLabel(
            "<b>💡 Crystal Liquid Glass Dynamic Island (165 FPS):</b><br>"
            "• <b>Đa chức năng ngay mép trên:</b> Phát &amp; tua nhạc trực tiếp (Spotify/YouTube/Chrome), xem Lời bài hát đồng bộ (LRCLIB), cuộn chuột chỉnh Volume, Hẹn giờ tập trung Pomodoro, Kéo-thả Kệ File tạm, Theo dõi CPU/RAM/Pin và bảng tắt/bật nhanh FaceLock AI.<br>"
            "• <b>Mở khóa Win+L thông minh:</b> Sau khi mở khóa Windows xong, FaceLock chỉ hiện nhẹ hiệu ứng <b>FaceID ✓</b> mà không quét lặp lại (Camera TẮT 100%).<br>"
            "• <b>Kéo thả tự do:</b> Kéo ngang thanh Island để đặt vị trí (hút nam châm về giữa/mép, giữ <code>Shift</code> để bỏ hút; bấm đúp để về chính giữa)."
        )
        note.setWordWrap(True)
        note.setTextFormat(Qt.TextFormat.RichText)
        note.setStyleSheet(
            "background-color: #0B1224; border: 1px solid #1E293B; border-radius: 10px; "
            "padding: 10px; color: #94A3B8; font-size: 12px; line-height: 1.45;"
        )
        lay.addWidget(note)
        lay.addStretch(1)
        scroll.setWidget(inner)
        return scroll

    def _build_winlogon_tab(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        inner = QWidget()
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(12, 12, 12, 16)
        lay.setSpacing(12)

        g_st = QGroupBox("🪟 Trạng thái tích hợp Windows Credential Provider V2 (Win+L)")
        form = QFormLayout(g_st)
        form.setSpacing(9)

        self.lbl_wl_user = QLabel("—")
        self.lbl_wl_user.setStyleSheet("font-weight: 600;")
        self.lbl_wl_vault = QLabel("—")
        self.lbl_wl_dll = QLabel("—")
        self.lbl_wl_reg = QLabel("—")
        self.lbl_wl_pipe = QLabel("—")

        form.addRow("Tài khoản Windows:", self.lbl_wl_user)
        form.addRow("Kho mật khẩu DPAPI:", self.lbl_wl_vault)
        form.addRow("File C++ DLL (x64):", self.lbl_wl_dll)
        form.addRow("Đăng ký LogonUI:", self.lbl_wl_reg)
        form.addRow("Dịch vụ Named Pipe:", self.lbl_wl_pipe)
        lay.addWidget(g_st)

        # Vault & Diagnostic Actions
        g_act = QGroupBox("🔐 Thiết lập && Thao tác")
        v_act = QVBoxLayout(g_act)
        v_act.setSpacing(8)

        row1 = QHBoxLayout()
        btn_save_vault = QPushButton("🔐 Lưu mật khẩu Windows / Microsoft (DPAPI)")
        btn_save_vault.setObjectName("PrimaryBtn")
        btn_save_vault.clicked.connect(self._on_save_win_vault)

        btn_del_vault = QPushButton("🗑 Xóa kho DPAPI")
        btn_del_vault.setObjectName("DangerBtn")
        btn_del_vault.clicked.connect(self._on_delete_win_vault)
        row1.addWidget(btn_save_vault, 1)
        row1.addWidget(btn_del_vault)
        v_act.addLayout(row1)

        row2 = QHBoxLayout()
        btn_refresh_wl = QPushButton("↻ Kiểm tra trạng thái Win+L && Pipe")
        btn_refresh_wl.clicked.connect(self._refresh_winlogon_status)

        btn_open_cp = QPushButton("📂 Mở thư mục C++ && Script cài đặt")
        btn_open_cp.clicked.connect(self._on_open_cp_dir)
        row2.addWidget(btn_refresh_wl)
        row2.addWidget(btn_open_cp)
        v_act.addLayout(row2)
        lay.addWidget(g_act)

        steps = QLabel(
            "<b>📋 Hướng dẫn sử dụng mở khóa màn hình gốc Windows (<code>Win+L</code>):</b><br>"
            "1. Nhấn <b>Đăng ký khuôn mặt</b> ở thanh trên (quét đủ 5 góc mặt) + đặt <b>Mã PIN dự phòng</b>.<br>"
            "2. Nhấn <b>Lưu mật khẩu Windows (Mã hóa DPAPI)</b> ở trên — mật khẩu được mã hóa phần cứng gắn với SID tài khoản của riêng bạn.<br>"
            "3. Nếu bạn cài từ bộ cài <b>FaceLockAI_Setup.exe</b> và đã tick mục <i>Tích hợp Win+L</i>, cả DLL và dịch vụ nền SYSTEM đã sẵn sàng tự động!<br>"
            "4. Nhấn <b>Win + L</b> → chọn <i>Sign-in options</i> → chọn <b>FaceLock AI</b> để mở khóa. Ô Password gốc của Windows luôn được giữ nguyên làm dự phòng an toàn."
        )
        steps.setWordWrap(True)
        steps.setTextFormat(Qt.TextFormat.RichText)
        steps.setStyleSheet(
            "background-color: #0B1224; border: 1px solid #1E293B; border-radius: 10px; "
            "padding: 10px; color: #CBD5E1; font-size: 12px; line-height: 1.5;"
        )
        lay.addWidget(steps)
        lay.addStretch(1)

        self._refresh_winlogon_status()
        scroll.setWidget(inner)
        return scroll

    def _build_security_tab(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        inner = QWidget()
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(10, 10, 10, 16)
        lay.setSpacing(12)

        g_bio = QGroupBox("🛡 Nhận diện 128-D && Liveness 3D")
        f_bio = QFormLayout(g_bio)
        f_bio.setSpacing(10)

        self.liveness_combo = QComboBox()
        self.liveness_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.liveness_combo.setMinimumContentsLength(14)
        self.liveness_combo.addItem(
            "Bảo mật tối đa: Thử thách ngẫu nhiên (chống video)",
            "random_challenge",
        )
        self.liveness_combo.addItem("Cân bằng: Nháy mắt hoặc xoay nhẹ đầu", "blink_or_turn")
        self.liveness_combo.addItem("Nghiêm ngặt: Bắt buộc nháy mắt", "blink")
        self.liveness_combo.addItem("Nhanh nhất: Khuôn mặt + Chiều sâu 3D", "quick")
        lidx = self.liveness_combo.findData(self.config.liveness_mode)
        if lidx >= 0:
            self.liveness_combo.setCurrentIndex(lidx)
        self.liveness_combo.currentIndexChanged.connect(self._on_liveness_changed)
        f_bio.addRow("Chống giả mạo:", self.liveness_combo)

        th_row = QHBoxLayout()
        self.sl_thresh = QSlider(Qt.Orientation.Horizontal)
        self.sl_thresh.setRange(35, 56)
        self.sl_thresh.setValue(int(round(self.config.match_threshold * 100)))
        self.lbl_thresh = QLabel(f"{self.config.match_threshold:.2f}")
        self.lbl_thresh.setStyleSheet("color: #34D399; font-weight: 700; min-width: 38px;")
        self.sl_thresh.valueChanged.connect(self._on_thresh_changed)
        th_row.addWidget(self.sl_thresh, 1)
        th_row.addWidget(self.lbl_thresh)
        f_bio.addRow("Ngưỡng khớp mặt:", th_row)

        self.chk_low_light_boost = AppleToggleRow(
            "AI bù thiếu sáng & khử mờ camera",
            "Tự kích hoạt khi phòng tối/mờ (LAB CLAHE + đa khung hình, giữ nguyên bảo mật)",
            checked=self.config.low_light_boost,
            on_toggled=lambda v: self._set_cfg("low_light_boost", v),
        )
        f_bio.addRow(self.chk_low_light_boost)

        self.chk_intruder = AppleToggleRow(
            "Chụp ảnh người lạ trên màn hình khóa",
            "Tự lưu ảnh vào Nhật ký nếu người lạ đứng trước camera > 2 giây",
            checked=self.config.capture_intruders,
            on_toggled=lambda v: self._set_cfg("capture_intruders", v),
        )
        f_bio.addRow(self.chk_intruder)

        btn_clear = QPushButton("🗑 Xóa dữ liệu khuôn mặt đã đăng ký")
        btn_clear.setObjectName("DangerBtn")
        btn_clear.clicked.connect(self._on_clear_owner)
        f_bio.addRow(btn_clear)
        lay.addWidget(g_bio)

        # Group 2: Anti-Shoulder-Surfing + Apple Vision / Galaxy S26 Live GPU Privacy Display
        g_pg = QGroupBox("👁 Chống nhìn trộm && Privacy Display")
        v_pg = QVBoxLayout(g_pg)
        v_pg.setSpacing(8)

        self.chk_privacy_guard = AppleToggleRow(
            "Bật Chống nhìn trộm phía sau (Ctrl+Alt+P)",
            "Quét thông minh 5→15 FPS, phát hiện người đứng sau hoặc người lạ nhìn màn hình",
            checked=self.config.privacy_guard_enabled,
            on_toggled=self._on_privacy_guard_toggled,
        )
        v_pg.addWidget(self.chk_privacy_guard)

        self.chk_privacy_blur = AppleToggleRow(
            "Làm mờ trực tiếp khi có người nhìn trộm",
            "Kính mờ GPU Live Acrylic mượt 165 FPS, tự động làm rõ lại ngay khi người lạ đi",
            checked=self.config.privacy_blur_enabled,
            on_toggled=self._on_privacy_blur_toggled,
            accent=AppleColors.SYSTEM_BLUE,
        )
        v_pg.addWidget(self.chk_privacy_blur)

        self.chk_gaze_blur = AppleToggleRow(
            "Làm mờ tăng dần khi nhìn khỏi màn hình",
            "Chuẩn PrivacyScreen: quay đầu đi màn hình tự mờ dần, nhìn lại là trong veo (0.18s)",
            checked=self.config.privacy_gaze_blur_enabled,
            on_toggled=self._on_gaze_blur_toggled,
            accent=AppleColors.SYSTEM_INDIGO,
        )
        v_pg.addWidget(self.chk_gaze_blur)

        f_pg = QFormLayout()
        f_pg.setSpacing(8)

        self.pg_style_combo = QComboBox()
        self.pg_style_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.pg_style_combo.setMinimumContentsLength(14)
        self.pg_style_combo.addItem("Kính mờ GPU chuẩn Apple (Live Acrylic)", "apple_acrylic")
        self.pg_style_combo.addItem("Kính mờ GPU + Tối dịu (Frosted Dim)", "frosted_dim")
        self.pg_style_combo.addItem("Tối đen OLED góc nghiêng (Galaxy S26)", "s26_blackout")
        sidx = self.pg_style_combo.findData(self.config.privacy_blur_style)
        if sidx >= 0:
            self.pg_style_combo.setCurrentIndex(sidx)
        self.pg_style_combo.currentIndexChanged.connect(self._on_blur_style_changed)
        f_pg.addRow("Kiểu làm mờ:", self.pg_style_combo)

        self.pg_shape_combo = QComboBox()
        self.pg_shape_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.pg_shape_combo.setMinimumContentsLength(14)
        self.pg_shape_combo.addItem("Toàn màn hình (tất cả màn hình)", "fullscreen")
        self.pg_shape_combo.addItem("Vùng chữ nhật kéo-thả (Che app riêng)", "zone_rect")
        self.pg_shape_combo.addItem("Vùng hình vuông kéo-thả", "zone_square")
        self.pg_shape_combo.addItem("Vùng hình tròn kéo-thả", "zone_circle")
        shidx = self.pg_shape_combo.findData(self.config.privacy_blur_shape)
        if shidx >= 0:
            self.pg_shape_combo.setCurrentIndex(shidx)
        self.pg_shape_combo.currentIndexChanged.connect(self._on_blur_shape_changed)
        f_pg.addRow("Vùng che:", self.pg_shape_combo)

        blur_row = QHBoxLayout()
        self.sl_blur_intensity = QSlider(Qt.Orientation.Horizontal)
        self.sl_blur_intensity.setRange(40, 100)
        self.sl_blur_intensity.setValue(int(self.config.privacy_blur_intensity))
        self.lbl_blur_intensity = QLabel(f"{int(self.config.privacy_blur_intensity)}%")
        self.lbl_blur_intensity.setStyleSheet("color: #64D2FF; font-weight: 700; min-width: 40px;")
        self.sl_blur_intensity.valueChanged.connect(self._on_blur_intensity_changed)
        blur_row.addWidget(self.sl_blur_intensity, 1)
        blur_row.addWidget(self.lbl_blur_intensity)
        f_pg.addRow("Độ mờ / tối:", blur_row)

        gaze_row = QHBoxLayout()
        self.sl_gaze_tol = QSlider(Qt.Orientation.Horizontal)
        self.sl_gaze_tol.setRange(10, 30)
        self.sl_gaze_tol.setValue(int(self.config.privacy_gaze_tolerance_deg))
        self.lbl_gaze_tol = QLabel(f"±{int(self.config.privacy_gaze_tolerance_deg)}°")
        self.lbl_gaze_tol.setStyleSheet("color: #A5B4FC; font-weight: 700; min-width: 40px;")
        self.sl_gaze_tol.valueChanged.connect(self._on_gaze_tol_changed)
        gaze_row.addWidget(self.sl_gaze_tol, 1)
        gaze_row.addWidget(self.lbl_gaze_tol)
        f_pg.addRow("Góc nhìn chuẩn:", gaze_row)

        self.pg_action_combo = QComboBox()
        self.pg_action_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.pg_action_combo.setMinimumContentsLength(14)
        self.pg_action_combo.addItem(
            "Làm mờ Apple + Dynamic Island (Khuyên dùng)",
            "apple_blur",
        )
        self.pg_action_combo.addItem(
            "Chỉ cảnh báo Dynamic Island (Không làm mờ)",
            "island_alert",
        )
        self.pg_action_combo.addItem(
            "Làm mờ + Khóa Windows (Win+L)",
            "windows_lock",
        )
        eff_action = (
            "apple_blur"
            if (self.config.privacy_guard_action == "island_alert" and self.config.privacy_blur_enabled)
            else self.config.privacy_guard_action
        )
        pidx = self.pg_action_combo.findData(eff_action)
        if pidx >= 0:
            self.pg_action_combo.setCurrentIndex(pidx)
        self.pg_action_combo.currentIndexChanged.connect(self._on_pg_action_changed)
        f_pg.addRow("Phản ứng:", self.pg_action_combo)

        self.spin_pg_delay = QSpinBox()
        self.spin_pg_delay.setRange(300, 2000)
        self.spin_pg_delay.setSingleStep(100)
        self.spin_pg_delay.setSuffix(" ms")
        self.spin_pg_delay.setValue(self.config.privacy_guard_delay_ms)
        self.spin_pg_delay.valueChanged.connect(self._on_pg_delay_changed)
        f_pg.addRow("Lọc đi lướt qua:", self.spin_pg_delay)
        v_pg.addLayout(f_pg)

        self.chk_pg_capture = AppleToggleRow(
            "Tự động chụp ảnh người nhìn trộm lưu Nhật ký",
            checked=self.config.privacy_guard_capture,
            on_toggled=lambda v: self._set_cfg("privacy_guard_capture", v),
        )
        self.chk_pg_sound = AppleToggleRow(
            "Phát âm báo nhẹ khi phát hiện người nhìn trộm",
            checked=self.config.privacy_guard_sound,
            on_toggled=lambda v: self._set_cfg("privacy_guard_sound", v),
        )
        v_pg.addWidget(self.chk_pg_capture)
        v_pg.addWidget(self.chk_pg_sound)

        pg_btns = QHBoxLayout()
        pg_btns.setSpacing(8)
        btn_test_blur = QPushButton("👁 Xem thử làm mờ (3.5s)")
        btn_test_blur.clicked.connect(self._on_preview_apple_blur)
        btn_edit_zone = QPushButton("📐 Đặt vùng che")
        btn_edit_zone.clicked.connect(self._on_edit_privacy_zone)
        pg_btns.addWidget(btn_test_blur, 1)
        pg_btns.addWidget(btn_edit_zone, 1)
        v_pg.addLayout(pg_btns)

        lay.addWidget(g_pg)

        # Group 3: Cryptographic & Anti-Replay Hardening Status (v1.4)
        g_hard = QGroupBox("🔐 Gia cố Bảo mật && Chống Video Giả")
        v_hard = QVBoxLayout(g_hard)
        v_hard.setSpacing(6)
        self.lbl_seal_status = QLabel("—")
        self.lbl_seal_status.setWordWrap(True)
        v_hard.addWidget(self.lbl_seal_status)
        lbl_layers = QLabel(
            "• AI Chống Giả Mạo Neural PAD (MiniFASNetV2 2.7× + MiniFASNetV1SE 4.0×): chặn trực tiếp video/ảnh điện thoại & ảnh in 100% offline.\n"
            "• Thử thách chủ động ngẫu nhiên mật mã trên CẢ App lẫn Win+L (Xoay Trái / Xoay Phải / Nháy mắt 2 lần) + phát hiện khung viền màn hình.\n"
            "• Con dấu toàn vẹn HMAC-SHA256 + DPAPI + Named Pipe NT AUTHORITY\\SYSTEM + Nonce 128-bit chống phát lại.\n"
            "• Chặn ngay kẻ giả mạo trên Win+L, chụp ảnh bằng chứng và khóa tạm chống dò (15s / 120s)."
        )
        lbl_layers.setWordWrap(True)
        lbl_layers.setObjectName("MutedLabel")
        v_hard.addWidget(lbl_layers)
        lay.addWidget(g_hard)

        lay.addStretch(1)
        scroll.setWidget(inner)
        return scroll

    def _build_smart_control_tab(self) -> QWidget:
        """Tab gộp từ CamControl AI: Phân tích Mắt & Cử chỉ tay / Vuốt chuyển Slide (100% tắt/bật độc lập)."""
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        inner = QWidget()
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(10, 10, 10, 16)
        lay.setSpacing(12)

        # Live Eye Analytics Status Card
        eye_card = QFrame()
        eye_card.setObjectName("Card")
        ec_lay = QHBoxLayout(eye_card)
        ec_lay.setContentsMargins(12, 9, 12, 9)
        ec_lay.setSpacing(10)

        def _eye_metric(title: str, init_val: str = "Đã tắt") -> QLabel:
            col = QVBoxLayout()
            col.setSpacing(2)
            t = QLabel(title)
            t.setObjectName("MutedLabel")
            v = QLabel(init_val)
            v.setStyleSheet("font-weight: 700; font-size: 12.5px; color: #64D2FF;")
            col.addWidget(t)
            col.addWidget(v)
            ec_lay.addLayout(col, 1)
            return v

        self.lbl_eye_bpm = _eye_metric("Chớp mắt")
        self.lbl_eye_open = _eye_metric("Độ mở")
        self.lbl_eye_gaze = _eye_metric("Hướng nhìn")
        self.lbl_eye_health = _eye_metric("Tình trạng")
        lay.addWidget(eye_card)

        # Group 1: Eye Analytics (Phân tích mắt)
        g_eye = QGroupBox("👀 Phân tích Mắt")
        v_eye = QVBoxLayout(g_eye)
        v_eye.setSpacing(8)

        self.sw_eye_analytics = AppleToggleRow(
            "Phân tích mắt thời gian thực",
            "Đo chớp mắt/phút, hướng nhìn, độ mở mắt & PERCLOS (dùng chung FaceLandmarker)",
            checked=self.config.eye_analytics_enabled,
            on_toggled=self._on_eye_analytics_toggled,
        )
        self.sw_eye_fatigue = AppleToggleRow(
            "Cảnh báo mỏi mắt / khô mắt",
            "Nhắc nhẹ trên Dynamic Island khi ít chớp mắt hoặc mắt mệt mỏi",
            checked=self.config.eye_fatigue_alerts,
            on_toggled=lambda v: self._set_cfg("eye_fatigue_alerts", v),
        )
        self.sw_eye_wink_slide = AppleToggleRow(
            "Nháy mắt chuyển Slide (← / →)",
            "Nháy mắt trái ← / phải → giữ 0.26s (tắt mặc định để tránh nhầm)",
            checked=self.config.eye_wink_slide_enabled,
            on_toggled=lambda v: self._set_cfg("eye_wink_slide_enabled", v),
            accent=AppleColors.SYSTEM_BLUE,
        )
        v_eye.addWidget(self.sw_eye_analytics)
        v_eye.addWidget(self.sw_eye_fatigue)
        v_eye.addWidget(self.sw_eye_wink_slide)
        lay.addWidget(g_eye)

        # Group 2: Hand Gestures & Air-Swipe Slide Control
        g_hand = QGroupBox("🖐 Cử chỉ tay && Vuốt Slide")
        v_hand = QVBoxLayout(g_hand)
        v_hand.setSpacing(8)

        self.sw_hand_gestures = AppleToggleRow(
            "Bật điều khiển cử chỉ tay (Ctrl+Alt+G)",
            "Nạp mô hình bàn tay khi BẬT — tắt đi sẽ giải phóng RAM & tắt camera",
            checked=self.config.hand_gestures_enabled,
            on_toggled=self._on_hand_gestures_toggled,
        )
        self.sw_slide_swipe = AppleToggleRow(
            "Vuốt tay Trái / Phải chuyển Slide",
            "Xòe bàn tay hoặc 3 ngón vẫy ngang để chuyển PowerPoint, PDF, Slides",
            checked=self.config.gesture_slide_swipe_enabled,
            on_toggled=lambda v: self._set_cfg("gesture_slide_swipe_enabled", v),
            accent=AppleColors.SYSTEM_BLUE,
        )
        self.sw_slide_invert = AppleToggleRow(
            "Đảo chiều vuốt Slide (Trái ↔ Phải)",
            "Đổi hướng vẫy tay theo thói quen thuyết trình của bạn",
            checked=self.config.gesture_slide_invert,
            on_toggled=lambda v: self._set_cfg("gesture_slide_invert", v),
        )
        self.sw_media_gestures = AppleToggleRow(
            "Điều khiển Media cơ bản",
            "Xòe tay giữ 0.7s: Play/Pause • Ngón cái Lên/Xuống: Tăng/Giảm âm lượng",
            checked=self.config.gesture_media_enabled,
            on_toggled=lambda v: self._set_cfg("gesture_media_enabled", v),
        )
        self.sw_scroll_gesture = AppleToggleRow(
            "Cuộn trang cơ bản bằng 2 ngón",
            "Giơ 2 ngón (Trỏ + Giữa) đưa lên/xuống để cuộn tài liệu hoặc web",
            checked=self.config.gesture_scroll_enabled,
            on_toggled=lambda v: self._set_cfg("gesture_scroll_enabled", v),
        )
        self.sw_gesture_island = AppleToggleRow(
            "Phản hồi cử chỉ trên Dynamic Island",
            "Hiện thông báo Liquid Glass 165 FPS khi vuốt Slide hoặc chỉnh Media",
            checked=self.config.gesture_island_feedback,
            on_toggled=lambda v: self._set_cfg("gesture_island_feedback", v),
        )

        for sw in (
            self.sw_hand_gestures,
            self.sw_slide_swipe,
            self.sw_slide_invert,
            self.sw_media_gestures,
            self.sw_scroll_gesture,
            self.sw_gesture_island,
        ):
            v_hand.addWidget(sw)

        f_sw = QFormLayout()
        f_sw.setSpacing(8)
        sw_row = QHBoxLayout()
        self.sl_swipe_th = QSlider(Qt.Orientation.Horizontal)
        self.sl_swipe_th.setRange(12, 32)
        self.sl_swipe_th.setValue(int(round(self.config.gesture_swipe_threshold * 100)))
        self.lbl_swipe_th = QLabel(f"{self.config.gesture_swipe_threshold:.2f}")
        self.lbl_swipe_th.setStyleSheet("color: #34D399; font-weight: 700; min-width: 38px;")
        self.sl_swipe_th.valueChanged.connect(self._on_swipe_thresh_changed)
        sw_row.addWidget(self.sl_swipe_th, 1)
        sw_row.addWidget(self.lbl_swipe_th)
        f_sw.addRow("Ngưỡng vuốt Slide:", sw_row)
        v_hand.addLayout(f_sw)
        lay.addWidget(g_hand)

        # Group 3: Ergonomic Wellness (Anti-Drowsiness, Neck-Shoulder Posture & Prolonged Sitting)
        g_well = QGroupBox("💚 Ngủ gật, Mỏi vai && Giải lao")
        v_well = QVBoxLayout(g_well)
        v_well.setSpacing(8)

        # Live Wellness 3-metric bar
        w_bar = QFrame()
        w_bar.setObjectName("Card")
        w_lay = QHBoxLayout(w_bar)
        w_lay.setContentsMargins(10, 8, 10, 8)
        w_lay.setSpacing(10)

        def _well_metric(title: str, init_val: str = "Đã tắt") -> QLabel:
            c = QVBoxLayout()
            c.setSpacing(2)
            t = QLabel(title)
            t.setObjectName("MutedLabel")
            v = QLabel(init_val)
            v.setStyleSheet("font-weight: 700; font-size: 12.5px; color: #94A3B8;")
            c.addWidget(t)
            c.addWidget(v)
            w_lay.addLayout(c, 1)
            return v

        self.lbl_well_drowsy = _well_metric("Tỉnh táo")
        self.lbl_well_posture = _well_metric("Vai & Cổ")
        self.lbl_well_sit = _well_metric("Ngồi liên tục")
        v_well.addWidget(w_bar)

        self.sw_drowsiness = AppleToggleRow(
            "Chống buồn ngủ / Ngủ gật & Ngáp",
            "Cảnh báo ngay khi nhắm mắt lâu > 1.15s, gục đầu hoặc ngáp liên tục",
            checked=self.config.drowsiness_alert_enabled,
            on_toggled=lambda v: self._on_wellness_toggle("drowsiness_alert_enabled", v),
            accent=AppleColors.SYSTEM_ORANGE,
        )
        self.sw_drowsy_sound = AppleToggleRow(
            "Phát âm báo đánh thức khi ngủ gật",
            "Kêu 2 tiếng bíp thanh rõ khi phát hiện nhắm mắt / gục đầu ngủ gật",
            checked=self.config.drowsiness_sound_enabled,
            on_toggled=lambda v: self._set_cfg("drowsiness_sound_enabled", v),
        )
        self.sw_posture = AppleToggleRow(
            "Chống mỏi vai / Gù lưng / Ngồi quá sát",
            "Nhắc chỉnh tư thế khi cúi gù lưng, rướn cổ sát màn hình hoặc nghiêng lệch vai",
            checked=self.config.posture_alert_enabled,
            on_toggled=lambda v: self._on_wellness_toggle("posture_alert_enabled", v),
            accent=AppleColors.SYSTEM_BLUE,
        )
        self.sw_break_rem = AppleToggleRow(
            "Nhắc giải lao khi ngồi lâu",
            "Tự đếm thời gian ngồi liên tục (tự reset khi bạn đứng dậy rời máy ≥ 3 phút)",
            checked=self.config.break_reminder_enabled,
            on_toggled=lambda v: self._on_wellness_toggle("break_reminder_enabled", v),
        )
        for w_sw in (self.sw_drowsiness, self.sw_drowsy_sound, self.sw_posture, self.sw_break_rem):
            v_well.addWidget(w_sw)

        f_well = QFormLayout()
        f_well.setSpacing(8)
        self.spin_break_min = QSpinBox()
        self.spin_break_min.setRange(15, 90)
        self.spin_break_min.setSingleStep(5)
        self.spin_break_min.setSuffix(" phút")
        self.spin_break_min.setValue(int(self.config.break_interval_min))
        self.spin_break_min.valueChanged.connect(self._on_break_min_changed)
        f_well.addRow("Nhắc giải lao sau:", self.spin_break_min)
        v_well.addLayout(f_well)

        well_btns = QHBoxLayout()
        well_btns.setSpacing(8)
        btn_cal_posture = QPushButton("🎯 Tư thế chuẩn")
        btn_cal_posture.setToolTip("Ngồi thẳng lưng thoải mái rồi bấm để lưu góc chuẩn cho Tư thế & Privacy Display")
        btn_cal_posture.clicked.connect(self._on_calibrate_posture)
        btn_reset_sit = QPushButton("↻ Reset ngồi")
        btn_reset_sit.clicked.connect(self._on_reset_break_timer)
        well_btns.addWidget(btn_cal_posture, 1)
        well_btns.addWidget(btn_reset_sit, 1)
        v_well.addLayout(well_btns)
        lay.addWidget(g_well)

        tip = QLabel(
            "• <b>Tối ưu pin &amp; Camera:</b> Khi tắt hết Chống nhìn trộm, Phân tích mắt, Cử chỉ tay và Sức khỏe, "
            "webcam tự TẮT 100% và chỉ bật đúng lúc quét Face ID.<br>"
            "• <b>Phím tắt:</b> <code>Ctrl+Alt+P</code> Chống nhìn trộm • <code>Ctrl+Alt+G</code> Cử chỉ tay &amp; Vuốt Slide."
        )
        tip.setWordWrap(True)
        tip.setMinimumWidth(0)
        tip.setTextFormat(Qt.TextFormat.RichText)
        tip.setObjectName("MutedLabel")
        lay.addWidget(tip)

        lay.addStretch(1)
        scroll.setWidget(inner)
        return scroll

    def _build_intruder_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(10)

        top_btns = QHBoxLayout()
        btn_refresh = QPushButton("↻ Làm mới")
        btn_refresh.clicked.connect(self._refresh_intruder_list)
        btn_open_dir = QPushButton("📂 Mở thư mục ảnh")
        btn_open_dir.clicked.connect(self._on_open_intruder_dir)
        btn_clear_logs = QPushButton("Xóa ảnh cũ")
        btn_clear_logs.clicked.connect(self._on_clear_intruders)
        top_btns.addWidget(btn_refresh)
        top_btns.addWidget(btn_open_dir)
        top_btns.addWidget(btn_clear_logs)
        top_btns.addStretch(1)
        lay.addLayout(top_btns)

        self.intruder_list = QListWidget()
        self.intruder_list.setMaximumHeight(150)
        self.intruder_list.currentItemChanged.connect(self._on_intruder_selected)
        lay.addWidget(self.intruder_list)

        self.intruder_preview = QLabel("Chọn một ảnh trong danh sách để xem trước")
        self.intruder_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.intruder_preview.setMinimumHeight(170)
        self.intruder_preview.setStyleSheet(
            "background-color: #040812; border: 1px solid #1E293B; border-radius: 10px; color: #64748B;"
        )
        lay.addWidget(self.intruder_preview)

        lbl_log = QLabel("Nhật ký hệ thống & FaceID:")
        lbl_log.setStyleSheet("font-weight: 600;")
        lay.addWidget(lbl_log)

        self.log_box = QPlainTextEdit()
        self.log_box.setReadOnly(True)
        self.log_box.setMaximumBlockCount(180)
        self.log_box.setStyleSheet(
            "background-color: #060B16; border: 1px solid #1E293B; border-radius: 8px; "
            "font-family: Consolas, monospace; font-size: 12px; color: #CBD5E1;"
        )
        lay.addWidget(self.log_box, 1)
        return w

    def _build_tray(self) -> None:
        self._tray = QSystemTrayIcon(self._icon_idle, self)
        self._tray.setToolTip("FaceLock AI — Camera ĐANG TẮT (Sẵn sàng FaceID)")
        menu = QMenu()

        act_show = QAction("Mở bảng điều khiển FaceLock", self)
        act_show.triggered.connect(self._restore_window)
        menu.addAction(act_show)

        act_island = QAction("🏝 Hiện / Ẩn Dynamic Island", self)
        act_island.triggered.connect(self._toggle_island_visibility)
        menu.addAction(act_island)

        act_lock = QAction("🔒 Quét FaceID ngay (Ctrl+Alt+L)", self)
        act_lock.triggered.connect(self._on_lock_now)
        menu.addAction(act_lock)

        self._act_tray_guard = QAction("👁 Bật Chống nhìn trộm (Ctrl+Alt+P)", self)
        self._act_tray_guard.triggered.connect(self._on_toggle_privacy_guard)
        menu.addAction(self._act_tray_guard)

        self._act_tray_gestures = QAction("🖐 Bật Cử chỉ && Slide tay (Ctrl+Alt+G)", self)
        self._act_tray_gestures.triggered.connect(self._on_toggle_hand_gestures)
        menu.addAction(self._act_tray_gestures)
        self._sync_privacy_guard_ui()
        self._sync_smart_control_ui()

        act_lock_sleep = QAction("🌙 Khóa ở chế độ Ngủ (Tắt hẳn Camera)", self)
        act_lock_sleep.triggered.connect(
            lambda: self._engage_lock(start_scan=False, source="Khóa chế độ ngủ")
        )
        menu.addAction(act_lock_sleep)

        menu.addSeparator()
        act_quit = QAction("Thoát hoàn toàn FaceLock AI", self)
        act_quit.triggered.connect(self._quit_app)
        menu.addAction(act_quit)

        self._tray.setContextMenu(menu)
        self._tray.activated.connect(self._on_tray_activated)
        self._tray.show()

    # ------------------------------------------------------------------
    # State Helpers & Actions
    # ------------------------------------------------------------------
    def _save(self) -> None:
        try:
            save_config(self.config)
        except Exception:
            pass

    def _save_debounced(self) -> None:
        self._save_timer.start()

    def _set_cfg(self, attr: str, value) -> None:
        setattr(self.config, attr, value)
        self._save()
        self._refresh_profile_status()

    def _append_log(self, msg: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        self.log_box.appendPlainText(f"[{ts}] {msg}")

    def _refresh_profile_status(self) -> None:
        if self.config.is_enrolled:
            self.lbl_owner_badge.setText(
                f"✓ {self.config.owner_name} ({len(self.config.owner_embeddings)} góc)"
            )
            self.lbl_owner_badge.setStyleSheet("font-weight: 700; color: #34D399;")
        else:
            self.lbl_owner_badge.setText("Chưa đăng ký")
            self.lbl_owner_badge.setStyleSheet("font-weight: 700; color: #FBBF24;")

        if self.config.has_pin:
            self.lbl_pin_badge.setText("✓ Đã đặt (PBKDF2)")
            self.lbl_pin_badge.setStyleSheet("font-weight: 700; color: #34D399;")
        else:
            self.lbl_pin_badge.setText("Chưa đặt (Khuyên đặt!)")
            self.lbl_pin_badge.setStyleSheet("font-weight: 700; color: #F59E0B;")

        hooks = []
        if is_startup_enabled():
            hooks.append("Khởi động")
        if self.config.lock_on_wake:
            hooks.append("Sleep/Wake")
        if self.config.idle_lock_enabled:
            hooks.append(f"Rảnh {self.config.idle_timeout_sec}s")
        if self.config.privacy_guard_enabled or self.config.privacy_gaze_blur_enabled:
            hooks.append("Privacy Display")
        if self.config.eye_analytics_enabled:
            hooks.append("Mắt")
        if self.config.hand_gestures_enabled:
            hooks.append("Cử chỉ")
        if (
            self.config.drowsiness_alert_enabled
            or self.config.posture_alert_enabled
            or self.config.break_reminder_enabled
        ):
            hooks.append("Sức khỏe")
        self.lbl_sys_badge.setText(" + ".join(hooks) if hooks else "Chỉ khóa thủ công")
        self.lbl_sys_badge.setStyleSheet("font-weight: 700; color: #38BDF8;")

        if hasattr(self, "lbl_seal_status"):
            mac_ok, mac_st = verify_config_integrity(self.config)
            if mac_ok:
                self.lbl_seal_status.setText("✓ Con dấu toàn vẹn HMAC-SHA256 + DPAPI: HỢP LỆ (chống sửa trộm cấu hình)")
                self.lbl_seal_status.setStyleSheet("font-weight: 700; color: #30D158;")
            elif mac_st == "missing":
                self.lbl_seal_status.setText("⚡ Chưa đóng dấu toàn vẹn — sẽ tự động ký bảo vệ ngay khi lưu cài đặt")
                self.lbl_seal_status.setStyleSheet("font-weight: 600; color: #FF9F0A;")
            else:
                self.lbl_seal_status.setText("⚠ CẢNH BÁO: Cấu hình bị thay đổi bên ngoài — hãy kiểm tra & lưu lại!")
                self.lbl_seal_status.setStyleSheet("font-weight: 700; color: #FF453A;")

    def _on_camera_power_changed(self, is_on: bool, desc: str) -> None:
        self._island.set_camera_power(is_on)
        if is_on and "chú ý" in desc.lower():
            self._island.show_attention_peek(active=True)
        if is_on:
            self.lbl_cam_hw.setText(f"🔵 ĐANG BẬT ({desc})")
            self.lbl_cam_hw.setStyleSheet("font-weight: 700; color: #38BDF8;")
            self._tray.setIcon(self._icon_active)
            self._tray.setToolTip(f"FaceLock AI — Camera ĐANG BẬT: {desc}")
        else:
            self.lbl_cam_hw.setText(f"⚪ ĐANG TẮT ({desc})")
            self.lbl_cam_hw.setStyleSheet("font-weight: 700; color: #34D399;")
            self._tray.setIcon(self._icon_idle)
            self._tray.setToolTip(f"FaceLock AI — Camera ĐANG TẮT ({desc})")

    def _on_dynamic_island_toggled(self, checked: bool) -> None:
        self.config.use_dynamic_island = checked
        self._save()
        self._island.sync_idle_visibility(flash_briefly=checked)

    def _on_island_autohide_toggled(self, checked: bool) -> None:
        self.config.island_auto_hide = checked
        self.config.show_island_when_idle = not checked
        self._save()
        self._island.sync_idle_visibility(flash_briefly=True)

    def _on_island_sec_changed(self, val: int) -> None:
        self.config.island_auto_hide_sec = val
        self._save_debounced()

    def _on_island_preset_changed(self, _idx: int) -> None:
        preset = str(self.island_preset_combo.currentData() or "liquid")
        self.config.island_glass_preset = preset
        self._save()
        self._island.apply_visual_settings(flash_preview=True)

    def _on_island_opacity_changed(self, val: int) -> None:
        self.config.island_glass_opacity = int(val)
        self.lbl_island_opacity.setText(f"{int(val)}%")
        self._island.apply_visual_settings(flash_preview=False)
        self._save_debounced()

    def _on_island_lyrics_offset_changed(self, val: int) -> None:
        self.config.island_lyrics_offset_ms = int(val)
        self._island.update()
        self._save_debounced()

    def _on_island_visual_toggle(self, attr: str, checked: bool) -> None:
        setattr(self.config, attr, bool(checked))
        self._save()
        self._island.apply_visual_settings(flash_preview=False)
        if attr == "island_edge_lip_autohide":
            self._island.sync_idle_visibility(flash_briefly=False)

    def _on_island_dots_toggled(self, checked: bool) -> None:
        self.config.island_show_privacy_dots = bool(checked)
        self.config.island_show_battery = bool(checked)
        self._save()
        self._island.apply_visual_settings(flash_preview=False)

    def _on_island_pos_saved(self, x_off: int) -> None:
        self.config.island_pos_x = int(x_off)
        self._save_debounced()

    def _on_island_preview_clicked(self) -> None:
        if not self.config.use_dynamic_island:
            self.chk_dynamic_island.setChecked(True)
        self._island._open_expanded_menu()

    def _on_island_reset_pos(self) -> None:
        self._island.reset_position()
        self._append_log("⌖ Đã đặt Dynamic Island về chính giữa mép trên màn hình.")

    def _toggle_island_visibility(self) -> None:
        if self._island.isVisible() and self._island.state != IslandState.HIDDEN and not self._island.is_locked:
            self._island._set_state(IslandState.HIDDEN)
        else:
            self._island._open_expanded_menu()
            if self.config.island_auto_hide:
                self._island._revert_timer.start(max(2500, int(self.config.island_auto_hide_sec) * 1000))

    def _idle_preview_message(self) -> str:
        mode = self._default_idle_worker_mode()
        if mode == WorkerMode.SMART_ASSIST:
            return (
                "🔵 Camera đang chạy nền cho Phân tích Mắt / Sức khỏe / Privacy Display / Cử chỉ tay.\n\n"
                "Nhấn '▶ Thử nhận diện Cam' để xem trực tiếp hình ảnh webcam, hoặc tắt hết các công tắc để TẮT 100% camera."
            )
        if mode == WorkerMode.PRIVACY_GUARD:
            return (
                "👁 Chế độ Chống nhìn trộm phía sau đang hoạt động (5→15 FPS).\n\n"
                "Nhấn Ctrl+Alt+P để tắt khi không cần."
            )
        return (
            "⚪ Camera đang TẮT (Chế độ ngủ Apple Face ID)\n\n"
            "Đèn webcam tắt hoàn toàn — chỉ tự bật đúng lúc mở khóa."
        )

    def _on_toggle_preview(self) -> None:
        self._preview_on = not self._preview_on
        if self._preview_on:
            self.btn_toggle_cam.setText("⏸ Tắt xem thử Cam")
            self.preview.set_message("Đang bật tạm camera để kiểm tra nhận diện...")
            self._worker.set_mode(WorkerMode.PREVIEW)
        else:
            self.btn_toggle_cam.setText("▶ Thử nhận diện Cam")
            self._worker.set_mode(self._default_idle_worker_mode())
            self.preview.set_message(self._idle_preview_message())

    def _on_open_enroll(self) -> None:
        dlg = EnrollDialog(self.config.owner_name, parent=self)
        self._enroll_dialog = dlg
        self._worker.set_mode(WorkerMode.ENROLL)
        accepted = dlg.exec() == EnrollDialog.DialogCode.Accepted
        self._enroll_dialog = None

        if accepted and dlg.captured_embeddings:
            self.config.set_owner_embeddings(dlg.captured_embeddings, dlg.owner_name)
            self._save()
            self._refresh_profile_status()
            self._append_log(
                f"✓ Đã đăng ký khuôn mặt chủ nhân '{self.config.owner_name}' "
                f"({len(dlg.captured_embeddings)} góc 128-D)."
            )
            if not self.config.has_pin:
                QMessageBox.information(
                    self,
                    "Đăng ký thành công!",
                    "Đã lưu 5 góc khuôn mặt chủ nhân thành công!\n\n"
                    "Khuyên bạn nhấn '🔑 Đặt mã PIN' để có mã dự phòng khi phòng tối.",
                )

        # Immediately restore idle mode (SLEEP or PRIVACY_GUARD) after enrollment
        self._worker.set_mode(WorkerMode.PREVIEW if self._preview_on else self._default_idle_worker_mode())

    def _on_set_pin(self) -> None:
        pin1, ok1 = QInputDialog.getText(
            self,
            "Đặt mã PIN dự phòng",
            "Nhập mã PIN dự phòng (tối thiểu 4 ký tự):",
            QLineEdit.EchoMode.Password,
        )
        if not ok1 or not pin1:
            return
        if len(pin1.strip()) < 4:
            QMessageBox.warning(self, "PIN quá ngắn", "Mã PIN cần ít nhất 4 ký tự.")
            return
        pin2, ok2 = QInputDialog.getText(
            self,
            "Xác nhận mã PIN",
            "Nhập lại mã PIN để xác nhận:",
            QLineEdit.EchoMode.Password,
        )
        if not ok2 or pin1.strip() != pin2.strip():
            QMessageBox.warning(self, "Không khớp", "Mã PIN nhập lại không trùng khớp.")
            return
        self.config.set_pin(pin1)
        self._save()
        self._refresh_profile_status()
        self._append_log("✓ Đã lưu mã PIN dự phòng (mã hóa PBKDF2-SHA256).")

    def _on_lock_now(self) -> None:
        if not self._can_lock():
            QMessageBox.warning(
                self,
                "Chưa thiết lập bảo mật",
                "Bạn cần đăng ký khuôn mặt chủ nhân (hoặc đặt mã PIN dự phòng) trước khi khóa!",
            )
            return
        if not self.config.has_pin:
            ans = QMessageBox.question(
                self,
                "Chưa có mã PIN dự phòng",
                "Bạn chưa đặt mã PIN dự phòng. Nên đặt thêm mã PIN phòng khi phòng quá tối.\n"
                "Bạn có muốn đặt mã PIN ngay bây giờ không?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if ans == QMessageBox.StandardButton.Yes:
                self._on_set_pin()
                if not self.config.has_pin:
                    return
        self._engage_lock(start_scan=True, source="Khóa thủ công")

    def _engage_lock(self, start_scan: bool = True, source: str = "") -> None:
        ui = self._active_lock_ui
        if not self._can_lock() or ui.is_locked:
            return
        self._privacy_blur.disengage(immediate=True)
        self._preview_on = False
        self.btn_toggle_cam.setText("▶ Thử nhận diện Cam")
        tag = f" ({source})" if source else ""
        if start_scan:
            self._append_log(f"🏝 Kích hoạt FaceID{tag} — nhịp quét {self.config.scan_timeout_sec}s.")
            self._worker.trigger_faceid_scan()
            ui.engage(start_scan=True)
        else:
            self._append_log(f"🌙 Chế độ Ngủ{tag} — Camera TẮT hoàn toàn.")
            self._worker.enter_lock_standby()
            ui.engage(start_scan=False)

    def _on_lock_screen_wake_scan(self) -> None:
        self._append_log("👁 Đánh thức cảm biến FaceID — đang quét mở khóa...")
        self._worker.trigger_faceid_scan()

    def _on_scan_timed_out(self) -> None:
        if self._active_lock_ui.is_locked:
            self._active_lock_ui.enter_standby_ui()
            self._append_log("⚪ Hết nhịp quét FaceID — đã TẮT camera, chờ chạm chuột/phím.")

    def _on_face_unlock_verified(self, reason: str) -> None:
        self._active_lock_ui.celebrate_and_unlock(reason)

    def _on_screen_unlocked(self, reason: str) -> None:
        self._append_log(f"🔓 {reason or 'Đã mở khóa'}.")
        self._preview_on = False
        self.btn_toggle_cam.setText("▶ Thử nhận diện Cam")
        self._worker.set_mode(self._default_idle_worker_mode())
        self.preview.set_message(self._idle_preview_message())

    def _on_attention_kept_awake(self) -> None:
        self._island.show_attention_peek(active=False, kept_awake=True)
        self._append_log("👀 Attention-Aware: Phát hiện bạn vẫn ngồi trước máy → giữ sáng & TẮT camera ngay.")

    def _on_idle_lock_triggered(self, reason: str) -> None:
        if self._active_lock_ui.is_locked:
            return
        self._append_log(f"🚶 Không có thao tác & không thấy chủ nhân ({reason}) → tự khóa máy!")
        if self.config.idle_lock_action == "windows_lock":
            lock_windows_workstation()
        else:
            self._engage_lock(start_scan=False, source="Tự khóa khi rời máy")

    def _on_intruder_captured(self, path: str, pct: int) -> None:
        self._island.show_stranger_alert(pct)
        self._append_log(f"📸 Phát hiện người lạ ({pct}%) — đã lưu ảnh: {Path(path).name}")
        self._refresh_intruder_list()

    def _sync_privacy_guard_ui(self) -> None:
        on = bool(self.config.privacy_guard_enabled)
        if hasattr(self, "chk_privacy_guard"):
            self.chk_privacy_guard.blockSignals(True)
            self.chk_privacy_guard.setChecked(on)
            self.chk_privacy_guard.blockSignals(False)
        if hasattr(self, "_act_tray_guard"):
            self._act_tray_guard.setText(
                "👁 Tắt Chống nhìn trộm (Ctrl+Alt+P)" if on else "👁 Bật Chống nhìn trộm (Ctrl+Alt+P)"
            )
        self._island.set_privacy_guard_active(on, announce=False)

    def _on_toggle_privacy_guard(self) -> None:
        self._on_privacy_guard_toggled(not self.config.privacy_guard_enabled)

    def _on_privacy_guard_toggled(self, enabled: bool) -> None:
        self.config.privacy_guard_enabled = bool(enabled)
        self._save()
        self._sync_privacy_guard_ui()
        self._refresh_profile_status()
        if not self._active_lock_ui.is_locked and not self._preview_on:
            self._worker.set_mode(self._default_idle_worker_mode())
        if not enabled:
            self._island.clear_peeker_alert()
            self._privacy_blur.disengage()
        self._island.set_privacy_guard_active(enabled, announce=True)
        self._append_log(
            "👁 Đã BẬT chế độ Chống nhìn trộm (kèm Làm mờ chuẩn Apple)."
            if (enabled and self.config.privacy_blur_enabled)
            else (
                "👁 Đã BẬT chế độ Chống nhìn trộm phía sau (~4.5 FPS, cảnh báo Liquid Glass)."
                if enabled
                else "⚪ Đã TẮT chế độ Chống nhìn trộm."
            )
        )

    def _on_privacy_blur_toggled(self, enabled: bool) -> None:
        self.config.privacy_blur_enabled = bool(enabled)
        if enabled and self.config.privacy_guard_action == "island_alert":
            self.config.privacy_guard_action = "apple_blur"
        elif not enabled and self.config.privacy_guard_action == "apple_blur":
            self.config.privacy_guard_action = "island_alert"
        if hasattr(self, "pg_action_combo"):
            idx = self.pg_action_combo.findData(self.config.privacy_guard_action)
            if idx >= 0:
                self.pg_action_combo.blockSignals(True)
                self.pg_action_combo.setCurrentIndex(idx)
                self.pg_action_combo.blockSignals(False)
        if not enabled:
            self._privacy_blur.disengage()
        self._save()
        self._append_log(
            "🫧 Đã BẬT chuẩn Làm mờ chống nhìn trộm Apple (Frosted Liquid Glass)."
            if enabled
            else "⚪ Đã TẮT làm mờ màn hình khi nhìn trộm (chỉ giữ cảnh báo Dynamic Island)."
        )

    def _on_blur_intensity_changed(self, val: int) -> None:
        self.config.privacy_blur_intensity = int(val)
        self.lbl_blur_intensity.setText(f"{int(val)}%")
        self._privacy_blur.configure(
            style=self.config.privacy_blur_style,
            shape=self.config.privacy_blur_shape,
            intensity_pct=int(val),
        )
        self._save_debounced()

    def _on_blur_style_changed(self, _idx: int) -> None:
        val = self.pg_style_combo.currentData()
        if isinstance(val, str):
            self.config.privacy_blur_style = val
            self._privacy_blur.configure(
                style=val,
                shape=self.config.privacy_blur_shape,
                intensity_pct=int(self.config.privacy_blur_intensity),
            )
            self._save()

    def _on_blur_shape_changed(self, _idx: int) -> None:
        val = self.pg_shape_combo.currentData()
        if isinstance(val, str):
            self.config.privacy_blur_shape = val
            self._privacy_blur.configure(
                style=self.config.privacy_blur_style,
                shape=val,
                intensity_pct=int(self.config.privacy_blur_intensity),
            )
            self._save()

    def _on_gaze_blur_toggled(self, enabled: bool) -> None:
        self.config.privacy_gaze_blur_enabled = bool(enabled)
        self._save()
        self._refresh_profile_status()
        if not self._active_lock_ui.is_locked and not self._preview_on:
            self._worker.set_mode(self._default_idle_worker_mode())
        if not enabled:
            self._privacy_blur.set_gaze_intensity(0.0)
        self._append_log(
            "🫧 Đã BẬT Làm mờ tự động theo góc nhìn rời màn hình (PrivacyScreen)."
            if enabled
            else "⚪ Đã TẮT Làm mờ theo góc nhìn."
        )

    def _on_gaze_tol_changed(self, val: int) -> None:
        self.config.privacy_gaze_tolerance_deg = int(val)
        self.lbl_gaze_tol.setText(f"±{int(val)}°")
        self._save_debounced()

    def _on_gaze_privacy_changed(self, level: float) -> None:
        if self._active_lock_ui.is_locked:
            return
        self._privacy_blur.set_gaze_intensity(level)
        if level > 0.05:
            self._island.raise_()

    def _on_preview_apple_blur(self) -> None:
        self._privacy_blur.preview_blur(
            seconds=3.5,
            intensity_pct=int(self.config.privacy_blur_intensity),
            style=self.config.privacy_blur_style,
            shape=self.config.privacy_blur_shape,
        )
        self._island.raise_()

    def _on_edit_privacy_zone(self) -> None:
        if self._privacy_blur.is_editing_zone:
            self._privacy_blur._on_snooze()
            self._append_log("✓ Đã lưu vị trí vùng che Privacy Display.")
            return
        shape = self.config.privacy_blur_shape
        if shape == "fullscreen":
            shape = "zone_rect"
            self.config.privacy_blur_shape = shape
            if hasattr(self, "pg_shape_combo"):
                idx = self.pg_shape_combo.findData(shape)
                if idx >= 0:
                    self.pg_shape_combo.blockSignals(True)
                    self.pg_shape_combo.setCurrentIndex(idx)
                    self.pg_shape_combo.blockSignals(False)
            self._save()
        self._privacy_blur.start_zone_editor(shape=shape)
        self._append_log("📐 Đang chỉnh vị trí vùng che — kéo để di chuyển, kéo góc xanh để đổi cỡ, bấm 'Lưu vùng' hoặc nhấn Esc để lưu.")

    def _on_privacy_zone_saved(self, x: int, y: int, w: int, h: int) -> None:
        self.config.privacy_zone_rect = [int(x), int(y), int(w), int(h)]
        self._save()

    def _on_wellness_toggle(self, attr: str, enabled: bool) -> None:
        setattr(self.config, attr, bool(enabled))
        self._save()
        self._refresh_profile_status()
        if not self._active_lock_ui.is_locked and not self._preview_on:
            self._worker.set_mode(self._default_idle_worker_mode())
            self.preview.set_message(self._idle_preview_message())
        any_w = (
            self.config.drowsiness_alert_enabled
            or self.config.posture_alert_enabled
            or self.config.break_reminder_enabled
        )
        if not any_w:
            self._on_wellness_updated(WellnessSnapshot(any_enabled=False))
        else:
            self._on_wellness_updated(
                WellnessSnapshot(
                    any_enabled=True,
                    face_detected=False,
                    drowsiness_state="Đang bật..." if self.config.drowsiness_alert_enabled else "Đã tắt",
                    posture_state="Đang bật..." if self.config.posture_alert_enabled else "Đã tắt",
                    sit_minutes=0.0,
                    break_interval_min=int(self.config.break_interval_min),
                )
            )
        label_map = {
            "drowsiness_alert_enabled": "Chống buồn ngủ / Ngủ gật",
            "posture_alert_enabled": "Chống mỏi vai / Gù lưng",
            "break_reminder_enabled": "Nhắc giải lao ngồi lâu",
        }
        self._append_log(
            f"{'💚 Đã BẬT' if enabled else '⚪ Đã TẮT'} {label_map.get(attr, attr)}."
        )

    def _on_break_min_changed(self, val: int) -> None:
        self.config.break_interval_min = int(val)
        self._save()

    def _on_calibrate_posture(self) -> None:
        if self._worker.get_mode() == WorkerMode.SLEEP:
            self._append_log("🎯 Hãy bật ít nhất 1 chế độ (Tư thế vai cổ, Làm mờ theo góc nhìn hoặc Thử Cam) rồi bấm Tư thế chuẩn.")
            self._island.show_smart_toast("Tư thế chuẩn", "Hãy bật Tư thế hoặc Thử Cam trước", duration_ms=2200)
            return
        self._worker.request_calibrate_posture()
        self._append_log("🎯 Đang hiệu chỉnh góc nhìn & tư thế ngồi thẳng chuẩn...")

    def _on_posture_calibrated(self, yaw: float, pitch: float, roll: float, cy: float, scale: float) -> None:
        self.config.posture_calibrated = True
        self.config.posture_base_yaw = round(yaw, 2)
        self.config.posture_base_pitch = round(pitch, 2)
        self.config.posture_base_roll = round(roll, 2)
        self.config.posture_base_cy = round(cy, 4)
        self.config.posture_base_scale = round(scale, 4)
        self._save()
        self._island.show_smart_toast("Đã lưu tư thế chuẩn", "Áp dụng cho Tư thế & Privacy Display", duration_ms=2000)
        self._append_log(f"✓ Đã lưu tư thế chuẩn (yaw={yaw:+.1f}°, pitch={pitch:+.1f}°, scale={scale:.3f}).")

    def _on_reset_break_timer(self) -> None:
        self._worker.request_reset_break_timer()
        if hasattr(self, "lbl_well_sit"):
            self.lbl_well_sit.setText(f"0p / {int(self.config.break_interval_min)}p")
        self._island.show_smart_toast("Đã reset giờ ngồi", "Chúc bạn tiếp tục làm việc hiệu quả!", duration_ms=1600)
        self._append_log("↻ Đã đặt lại đồng hồ thời gian ngồi liên tục về 0 phút.")

    def _on_wellness_updated(self, snap: WellnessSnapshot) -> None:
        if not hasattr(self, "lbl_well_drowsy"):
            return
        if not snap.any_enabled:
            for lbl in (self.lbl_well_drowsy, self.lbl_well_posture, self.lbl_well_sit):
                lbl.setText("Đã tắt")
                lbl.setStyleSheet("font-weight: 700; font-size: 12.5px; color: #94A3B8;")
            return
        if snap.drowsiness_state in ("Đã tắt", "Đang chờ", "Đang bật..."):
            d_col = "#94A3B8" if snap.drowsiness_state == "Đã tắt" else "#64D2FF"
        elif snap.drowsiness_state == "Tỉnh táo":
            d_col = "#30D158"
        elif "Ngủ" in snap.drowsiness_state or "Gục" in snap.drowsiness_state:
            d_col = "#FF453A"
        else:
            d_col = "#FF9F0A"
        self.lbl_well_drowsy.setText(snap.drowsiness_state)
        self.lbl_well_drowsy.setStyleSheet(f"font-weight: 700; font-size: 12.5px; color: {d_col};")

        if snap.posture_state == "Chuẩn":
            p_col = "#30D158"
        elif snap.posture_state == "Đã tắt":
            p_col = "#94A3B8"
        elif snap.posture_state in ("Đang chờ", "Đang bật...", "Đang học tư thế..."):
            p_col = "#64D2FF"
        else:
            p_col = "#FF9F0A"
        self.lbl_well_posture.setText(snap.posture_state)
        self.lbl_well_posture.setStyleSheet(f"font-weight: 700; font-size: 12.5px; color: {p_col};")

        if self.config.break_reminder_enabled:
            s_col = "#FF9F0A" if snap.sit_minutes >= snap.break_interval_min else "#64D2FF"
            self.lbl_well_sit.setText(f"{int(snap.sit_minutes)}p / {snap.break_interval_min}p")
            self.lbl_well_sit.setStyleSheet(f"font-weight: 700; font-size: 12.5px; color: {s_col};")
        else:
            self.lbl_well_sit.setText("Đã tắt")
            self.lbl_well_sit.setStyleSheet("font-weight: 700; font-size: 12.5px; color: #94A3B8;")

    def _on_pg_action_changed(self, _idx: int) -> None:
        val = self.pg_action_combo.currentData()
        if isinstance(val, str):
            self.config.privacy_guard_action = val
            if val == "apple_blur":
                self.config.privacy_blur_enabled = True
            elif val == "island_alert":
                self.config.privacy_blur_enabled = False
                self._privacy_blur.disengage()
            if hasattr(self, "chk_privacy_blur"):
                self.chk_privacy_blur.blockSignals(True)
                self.chk_privacy_blur.setChecked(self.config.privacy_blur_enabled)
                self.chk_privacy_blur.blockSignals(False)
            self._save()

    def _on_pg_delay_changed(self, val: int) -> None:
        self.config.privacy_guard_delay_ms = int(val)
        self._worker.sync_privacy_guard_settings()
        self._save()

    def _on_peeker_detected(self, reason: str, snap_path: str, _num_faces: int) -> None:
        should_blur = (
            self.config.privacy_blur_enabled
            or self.config.privacy_guard_action == "apple_blur"
        )
        if should_blur:
            self._privacy_blur.engage(
                reason,
                intensity_pct=int(self.config.privacy_blur_intensity),
            )
        self._island.show_peeker_alert(reason, saved_photo=bool(snap_path))
        self._island.raise_()
        if self.config.privacy_guard_sound:
            try:
                winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
            except Exception:
                pass
        extra = f" — đã lưu {Path(snap_path).name}" if snap_path else ""
        self._append_log(f"👁 CẢNH BÁO NHÌN TRỘM: {reason}{extra}")
        if snap_path:
            self._refresh_intruder_list()
        if self.config.privacy_guard_action == "windows_lock":
            QTimer.singleShot(350, lock_windows_workstation)

    def _on_peeker_updated(self, reason: str) -> None:
        self._island.update_peeker_alert(reason)
        self._privacy_blur.update_reason(reason)

    def _on_peeker_cleared(self) -> None:
        self._privacy_blur.disengage()
        self._island.clear_peeker_alert()
        self._append_log("✓ Khu vực phía sau đã an toàn — tự làm rõ màn hình & ẩn cảnh báo.")

    # --- Smart Control (Eye Analytics & Hand Gestures / Slide Swipe) ---
    def _sync_smart_control_ui(self) -> None:
        g_on = bool(self.config.hand_gestures_enabled)
        e_on = bool(self.config.eye_analytics_enabled)
        if hasattr(self, "sw_hand_gestures"):
            self.sw_hand_gestures.blockSignals(True)
            self.sw_hand_gestures.setChecked(g_on)
            self.sw_hand_gestures.blockSignals(False)
        if hasattr(self, "sw_eye_analytics"):
            self.sw_eye_analytics.blockSignals(True)
            self.sw_eye_analytics.setChecked(e_on)
            self.sw_eye_analytics.blockSignals(False)
        if hasattr(self, "_act_tray_gestures"):
            self._act_tray_gestures.setText(
                "🖐 Tắt Cử chỉ && Slide tay (Ctrl+Alt+G)"
                if g_on
                else "🖐 Bật Cử chỉ && Slide tay (Ctrl+Alt+G)"
            )
        self._island.set_smart_gestures_active(g_on, announce=False)

    def _on_eye_analytics_toggled(self, enabled: bool) -> None:
        self.config.eye_analytics_enabled = bool(enabled)
        self._save()
        self._sync_smart_control_ui()
        self._refresh_profile_status()
        if not self._active_lock_ui.is_locked and not self._preview_on:
            self._worker.set_mode(self._default_idle_worker_mode())
            self.preview.set_message(self._idle_preview_message())
        if not enabled:
            self._on_eye_analytics_updated(EyeAnalyticsSnapshot(enabled=False))
        else:
            self.lbl_eye_bpm.setText("Đang bật...")
            self.lbl_eye_open.setText("—")
            self.lbl_eye_gaze.setText("Đang bật...")
            self.lbl_eye_health.setText("Đang chờ")
            for lbl in (self.lbl_eye_bpm, self.lbl_eye_open, self.lbl_eye_gaze, self.lbl_eye_health):
                lbl.setStyleSheet("font-weight: 700; font-size: 12.5px; color: #64D2FF;")
        self._append_log(
            "👀 Đã BẬT Phân tích mắt thời gian thực (BPM, hướng nhìn, sức khỏe mắt)."
            if enabled
            else "⚪ Đã TẮT Phân tích mắt."
        )

    def _on_toggle_hand_gestures(self) -> None:
        self._on_hand_gestures_toggled(not self.config.hand_gestures_enabled)

    def _on_hand_gestures_toggled(self, enabled: bool) -> None:
        self.config.hand_gestures_enabled = bool(enabled)
        self._save()
        self._sync_smart_control_ui()
        self._refresh_profile_status()
        if not self._active_lock_ui.is_locked and not self._preview_on:
            self._worker.set_mode(self._default_idle_worker_mode())
            self.preview.set_message(self._idle_preview_message())
        self._island.set_smart_gestures_active(enabled, announce=True)
        self._append_log(
            "🖐 Đã BẬT Cử chỉ tay & Vuốt chuyển Slide Trái/Phải (Ctrl+Alt+G)."
            if enabled
            else "⚪ Đã TẮT Cử chỉ tay (giải phóng mô hình bàn tay)."
        )

    def _on_swipe_thresh_changed(self, val: int) -> None:
        fval = val / 100.0
        self.config.gesture_swipe_threshold = fval
        self.lbl_swipe_th.setText(f"{fval:.2f}")
        self._save_debounced()

    def _on_eye_analytics_updated(self, snap: EyeAnalyticsSnapshot) -> None:
        if not hasattr(self, "lbl_eye_bpm"):
            return
        if not snap.enabled:
            for lbl in (self.lbl_eye_bpm, self.lbl_eye_open, self.lbl_eye_gaze, self.lbl_eye_health):
                lbl.setText("Đã tắt")
                lbl.setStyleSheet("font-weight: 700; font-size: 13px; color: #94A3B8;")
            return
        if not snap.face_detected:
            self.lbl_eye_bpm.setText(f"{snap.blinks_per_min:.0f}/phút")
            self.lbl_eye_open.setText("—")
            self.lbl_eye_gaze.setText("Chờ mặt")
            self.lbl_eye_health.setText("Đang chờ")
            return
        self.lbl_eye_bpm.setText(f"{snap.blinks_per_min:.0f}/phút ({snap.total_blinks})")
        self.lbl_eye_bpm.setStyleSheet("font-weight: 700; font-size: 13px; color: #64D2FF;")
        self.lbl_eye_open.setText(f"{snap.openness_avg_pct}% (T {snap.openness_left_pct}% / P {snap.openness_right_pct}%)")
        self.lbl_eye_open.setStyleSheet("font-weight: 700; font-size: 13px; color: #F5F5F7;")
        self.lbl_eye_gaze.setText(f"{snap.gaze_zone} ({snap.attention_pct}%)")
        self.lbl_eye_gaze.setStyleSheet("font-weight: 700; font-size: 13px; color: #A5B4FC;")
        h_col = "#30D158" if snap.fatigue_level == "Tốt" else ("#FF9F0A" if snap.fatigue_level == "Khô mắt" else "#FF453A")
        self.lbl_eye_health.setText(snap.fatigue_level)
        self.lbl_eye_health.setStyleSheet(f"font-weight: 700; font-size: 13px; color: {h_col};")

    def _on_smart_action_triggered(self, key: str, title: str, subtitle: str) -> None:
        self._append_log(f"✨ [{key}] {title} — {subtitle}")
        if key.startswith("wellness_urgent_"):
            self._island.show_smart_toast(title, subtitle, is_warning=True, duration_ms=4200)
            if self.config.drowsiness_sound_enabled:
                try:
                    winsound.Beep(980, 150)
                    winsound.Beep(1240, 220)
                except Exception:
                    try:
                        winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
                    except Exception:
                        pass
        elif key.startswith("wellness_") or key == "eye_fatigue":
            self._island.show_smart_toast(title, subtitle, is_warning=True, duration_ms=3600)
        elif self.config.gesture_island_feedback:
            self._island.show_smart_toast(title, subtitle, is_warning=False, duration_ms=1450)

    def _on_packet_ready(self, pkt: BiometricPacket) -> None:
        if pkt.mode == WorkerMode.LOCKED_SCAN:
            self._active_lock_ui.feed_packet(pkt)
        elif pkt.mode == WorkerMode.ENROLL and self._enroll_dialog is not None:
            self._enroll_dialog.feed_packet(pkt)
        elif pkt.mode == WorkerMode.PREVIEW and self._preview_on:
            self.preview.update_packet(pkt)

    def _on_worker_error(self, msg: str) -> None:
        self.preview.set_error(msg)
        self._append_log(f"⚠ {msg}")
        if "camera" in msg.lower():
            err_css = "font-weight: 700; font-size: 12.5px; color: #FF453A;"
            if hasattr(self, "lbl_eye_health") and self.config.eye_analytics_enabled:
                self.lbl_eye_health.setText("Lỗi Camera")
                self.lbl_eye_health.setStyleSheet(err_css)
            if hasattr(self, "lbl_well_drowsy") and self.config.drowsiness_alert_enabled:
                self.lbl_well_drowsy.setText("Lỗi Camera")
                self.lbl_well_drowsy.setStyleSheet(err_css)
            if hasattr(self, "lbl_well_posture") and self.config.posture_alert_enabled:
                self.lbl_well_posture.setText("Lỗi Camera")
                self.lbl_well_posture.setStyleSheet(err_css)

    def _on_worker_status(self, msg: str) -> None:
        if not self._preview_on:
            self.preview.set_message(
                f"{msg}\n\nNhấn '▶ Thử nhận diện Cam' nếu muốn kiểm tra trực tiếp."
            )
        self._append_log(msg)

    # --- Settings Handlers ---
    def _on_liveness_changed(self, _idx: int) -> None:
        val = self.liveness_combo.currentData()
        if isinstance(val, str):
            self.config.liveness_mode = val
            self._worker.sync_liveness_mode()
            self._save()

    def _on_thresh_changed(self, val: int) -> None:
        fval = val / 100.0
        self.config.match_threshold = fval
        self.lbl_thresh.setText(f"{fval:.2f}")
        self._save_debounced()

    def _on_idle_action_changed(self, _idx: int) -> None:
        val = self.idle_action_combo.currentData()
        if isinstance(val, str):
            self.config.idle_lock_action = val
            self._save()

    def _on_camera_changed(self, _idx: int) -> None:
        val = self.cam_combo.currentData()
        if isinstance(val, int) and val != self.config.camera_index:
            self.config.camera_index = val
            self._save()
            self._worker.request_camera_restart()

    def _on_clear_owner(self) -> None:
        ans = QMessageBox.question(
            self,
            "Xóa khuôn mặt",
            "Bạn có chắc muốn xóa dữ liệu khuôn mặt chủ nhân đã đăng ký?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if ans == QMessageBox.StandardButton.Yes:
            self.config.clear_owner()
            self._save()
            self._refresh_profile_status()
            self._append_log("Đã xóa dữ liệu khuôn mặt chủ nhân.")

    def _on_startup_toggled(self, checked: bool) -> None:
        ok = set_startup_enabled(checked, project_root())
        if not ok:
            QMessageBox.warning(
                self, "Lỗi Registry", "Không thể cập nhật thiết lập khởi động cùng Windows."
            )
            self.chk_startup.blockSignals(True)
            self.chk_startup.setChecked(is_startup_enabled())
            self.chk_startup.blockSignals(False)
        else:
            self._refresh_profile_status()
            self._append_log(
                "✓ Đã bật tự khởi động ngầm cùng Windows."
                if checked
                else "Đã tắt tự khởi động cùng Windows."
            )

    def _refresh_winlogon_status(self) -> None:
        info_acct = get_windows_account_details()
        sid = info_acct["sid"]
        saved_rec = load_vault_record(sid) if sid else None

        if saved_rec:
            disp_dom = saved_rec.get("domain", info_acct["domain"])
            disp_user = saved_rec.get("username", info_acct["username"])
            is_msa = (
                saved_rec.get("account_type") == "microsoft"
                or str(disp_dom).lower() == "microsoftaccount"
                or "@" in str(disp_user)
            )
            tag = "Tài khoản Microsoft cá nhân" if is_msa else "Tài khoản cục bộ"
            self.lbl_wl_user.setText(f"{disp_dom}\\{disp_user}  ({tag})")
            self.lbl_wl_vault.setText(f"✓ Đã lưu an toàn (DPAPI + SID • {tag})")
            self.lbl_wl_vault.setStyleSheet("font-weight: 700; color: #34D399;")
        else:
            tag = "Microsoft cá nhân" if info_acct["account_type"] == "microsoft" else "Cục bộ"
            self.lbl_wl_user.setText(f"{info_acct['domain']}\\{info_acct['username']}  ({tag})")
            self.lbl_wl_vault.setText("⚠ Chưa lưu mật khẩu Windows / Microsoft")
            self.lbl_wl_vault.setStyleSheet("font-weight: 700; color: #FBBF24;")

        built_dll_dev = project_root() / "credential_provider" / "build" / "Release" / "FaceLockCredentialProvider.dll"
        built_dll_pkg = project_root() / "credential_provider" / "FaceLockCredentialProvider.dll"
        sys_dll = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "FaceLockCredentialProvider.dll"
        if sys_dll.exists():
            self.lbl_wl_dll.setText("✓ Đã cài trong System32")
            self.lbl_wl_dll.setStyleSheet("font-weight: 700; color: #34D399;")
        elif built_dll_dev.exists() or built_dll_pkg.exists():
            self.lbl_wl_dll.setText("⚡ Đã sẵn sàng — chạy script cài đặt Win+L")
            self.lbl_wl_dll.setStyleSheet("font-weight: 700; color: #38BDF8;")
        else:
            self.lbl_wl_dll.setText("Chưa có file DLL (cài lại Setup với mục Win+L)")
            self.lbl_wl_dll.setStyleSheet("font-weight: 600; color: #94A3B8;")

        reg_ok = False
        try:
            clsid = "{7A4D8F21-9B63-4C5E-A281-5F3C1E8D4209}"
            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                rf"SOFTWARE\Microsoft\Windows\CurrentVersion\Authentication\Credential Providers\{clsid}",
            ):
                reg_ok = True
        except OSError:
            reg_ok = False
        if reg_ok:
            self.lbl_wl_reg.setText("✓ Đã đăng ký vào LogonUI (Win+L)")
            self.lbl_wl_reg.setStyleSheet("font-weight: 700; color: #34D399;")
        else:
            self.lbl_wl_reg.setText("Chưa đăng ký (chạy install_provider.ps1 với quyền Admin)")
            self.lbl_wl_reg.setStyleSheet("font-weight: 600; color: #94A3B8;")

        pipe_ok, info = is_auth_service_reachable()
        if pipe_ok:
            if info.get("acl_protected"):
                self.lbl_wl_pipe.setText("✓ Đang chạy (Bảo mật quyền SYSTEM/Admin — Camera TẮT)")
            else:
                cam_txt = "ĐANG QUÉT" if info.get("camera_on") else "ĐANG TẮT"
                self.lbl_wl_pipe.setText(f"✓ Đang kết nối (Camera: {cam_txt})")
            self.lbl_wl_pipe.setStyleSheet("font-weight: 700; color: #34D399;")
        else:
            self.lbl_wl_pipe.setText("⚪ Dịch vụ nền chưa chạy")
            self.lbl_wl_pipe.setStyleSheet("font-weight: 600; color: #94A3B8;")

    def _on_save_win_vault(self) -> None:
        acct_info = get_windows_account_details()
        sid = acct_info["sid"]
        if not sid:
            QMessageBox.warning(self, "Lỗi SID", "Không đọc được Windows SID của tài khoản hiện tại.")
            return

        saved_rec = load_vault_record(sid)
        dlg = _WinVaultDialog(acct_info, saved_rec=saved_rec, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return

        acc_type, dom, user, pw = dlg.result_values()
        verified = verify_windows_password(user, pw, dom)

        # For Microsoft Personal Accounts, NEVER block or show scary warnings if Windows Hello/CloudAP
        # doesn't cache NTLM locally — allow saving directly so MSA sign-in works seamlessly!
        if not verified and acc_type != "microsoft":
            ans = QMessageBox.question(
                self,
                "Xác nhận mật khẩu cục bộ",
                f"Windows chưa khớp ngay mật khẩu cục bộ cho '{dom}\\{user}' "
                "(hoặc tài khoản này liên kết Microsoft Account).\n\n"
                "Bạn vẫn muốn lưu mật khẩu này vào kho DPAPI không?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if ans != QMessageBox.StandardButton.Yes:
                return

        try:
            save_windows_credential(
                dom,
                user,
                pw,
                sid,
                machine_scope=True,
                account_type=acc_type,
            )
            self._refresh_winlogon_status()
            tag = "Tài khoản Microsoft cá nhân" if acc_type == "microsoft" else "Tài khoản cục bộ"
            if verified:
                ver_txt = " (đã xác thực Windows)"
            elif acc_type == "microsoft":
                ver_txt = " (chế độ Microsoft Account / CloudAP)"
            else:
                ver_txt = " (đã lưu trực tiếp vào kho DPAPI)"
            self._append_log(f"✓ Đã mã hóa & lưu kho DPAPI cho {tag}: {dom}\\{user}{ver_txt}.")
            QMessageBox.information(
                self,
                "Đã lưu thành công!",
                f"Đã mã hóa an toàn bằng Windows DPAPI cho:\n"
                f"• {tag}: {dom}\\{user}{ver_txt}\n\n"
                "Bạn có thể khóa Win + L để thử mở khóa khuôn mặt ngay!",
            )
        except Exception as exc:
            QMessageBox.critical(self, "Lỗi DPAPI", f"Không thể lưu kho mật khẩu: {exc}")

    def _on_delete_win_vault(self) -> None:
        _, user, sid = get_current_windows_identity()
        if not sid or not has_saved_vault(sid):
            QMessageBox.information(self, "Kho DPAPI trống", "Hiện chưa có mật khẩu Windows nào được lưu.")
            return
        ans = QMessageBox.question(
            self,
            "Xóa kho mật khẩu DPAPI",
            f"Xóa mật khẩu Windows đã mã hóa cho tài khoản '{user}'?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if ans == QMessageBox.StandardButton.Yes:
            delete_vault_record(sid)
            self._refresh_winlogon_status()
            self._append_log("Đã xóa kho mật khẩu DPAPI của màn hình khóa Win+L.")

    def _on_open_cp_dir(self) -> None:
        cp_scripts = project_root() / "credential_provider" / "scripts"
        if cp_scripts.exists():
            os.startfile(str(cp_scripts))
        elif (project_root() / "credential_provider").exists():
            os.startfile(str(project_root() / "credential_provider"))

    # --- Intruder Logs ---
    def _refresh_intruder_list(self) -> None:
        self.intruder_list.clear()
        d = intruder_logs_dir()
        files = sorted(
            [
                *d.glob("intruder_*.jpg"),
                *d.glob("peeker_*.jpg"),
                *d.glob("winlogon_intruder_*.jpg"),
            ],
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )[:50]
        for fp in files:
            item = QListWidgetItem(fp.name)
            item.setData(Qt.ItemDataRole.UserRole, str(fp))
            self.intruder_list.addItem(item)

    def _on_intruder_selected(self, current: QListWidgetItem | None, _prev) -> None:
        if current is None:
            return
        fp = current.data(Qt.ItemDataRole.UserRole)
        if isinstance(fp, str) and Path(fp).exists():
            pm = QPixmap(fp)
            if not pm.isNull():
                self.intruder_preview.setPixmap(
                    pm.scaled(
                        self.intruder_preview.size(),
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                )

    def _on_open_intruder_dir(self) -> None:
        os.startfile(str(intruder_logs_dir()))

    def _on_clear_intruders(self) -> None:
        for pat in ("intruder_*.jpg", "peeker_*.jpg", "winlogon_intruder_*.jpg"):
            for fp in intruder_logs_dir().glob(pat):
                fp.unlink(missing_ok=True)
        self._refresh_intruder_list()
        self.intruder_preview.setPixmap(QPixmap())
        self.intruder_preview.setText("Đã xóa toàn bộ ảnh nhật ký.")

    # --- Tray & Window Lifecycle ---
    def _hide_to_tray(self) -> None:
        self._preview_on = False
        self.btn_toggle_cam.setText("▶ Thử nhận diện Cam")
        if not self._active_lock_ui.is_locked:
            self._worker.set_mode(self._default_idle_worker_mode())
        self.hide()
        self._island.sync_idle_visibility(flash_briefly=True)
        self._tray.showMessage(
            "FaceLock AI đang chạy ngầm",
            f"Dynamic Island sẽ tự biến mất sau {self.config.island_auto_hide_sec} giây. Chạm mép trên giữa màn hình hoặc nhấn Ctrl+Alt+L để gọi lại!",
            QSystemTrayIcon.MessageIcon.Information,
            3500,
        )

    def _restore_window(self) -> None:
        self.showNormal()
        self.activateWindow()
        self.raise_()

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self._restore_window()

    def _quit_app(self) -> None:
        self._force_quit = True
        self._fullscreen_lock._is_locked = False
        self._fullscreen_lock.close()
        self._island.close()
        self.close()

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if self.isMinimized() and not self._active_lock_ui.is_locked:
            self._preview_on = False
            self.btn_toggle_cam.setText("▶ Thử nhận diện Cam")
            self._worker.set_mode(self._default_idle_worker_mode())

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        if not self._force_quit and self._tray.isVisible():
            self._hide_to_tray()
            event.ignore()
            return

        if self._save_timer.isActive():
            self._save_timer.stop()
        self._save()
        self._win_hook.unregister()
        self._privacy_blur.close_all()
        self._fullscreen_lock._is_locked = False
        self._fullscreen_lock.close()
        self._island.close()
        self._worker.request_stop()
        self._worker.wait(3000)
        self._tray.hide()
        event.accept()
