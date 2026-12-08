"""Apple Face ID-style on-demand biometric worker.

Camera hardware stays 100% OFF (LED off, 0% webcam lock, 0% CPU) during normal work
and during Lock Screen Standby. Models stay warm in RAM so FaceID wakes and unlocks
in < 1 second, then immediately shuts the camera back off.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
import math
import threading
import time

import cv2
import numpy as np
from PySide6.QtCore import QThread, Signal

from .camera import FaceCamera
from .config import FaceLockConfig, intruder_logs_dir
from .face_engine import (
    BiometricFaceEngine,
    FaceAnalysis,
    LivenessSession,
    PrivacyGuardTracker,
)
from .security import is_ctrl_alt_g_pressed, is_ctrl_alt_l_pressed, is_ctrl_alt_p_pressed
from .smart_control import (
    EyeAnalyticsSnapshot,
    FaceLockEyeAnalytics,
    HandGestureTracker,
    SmartGestureController,
)
from .system_events import get_system_idle_seconds
from .ui.privacy_blur import compute_gaze_privacy_intensity
from .wellness import WellnessMonitor, WellnessSample, WellnessSnapshot


class WorkerMode(str, Enum):
    SLEEP = "sleep"                  # Camera OFF (normal desktop work — 0% camera usage)
    PRIVACY_GUARD = "privacy_guard"  # Lightweight ~4.5 FPS anti-shoulder-surfing guard (opt-in!)
    SMART_ASSIST = "smart_assist"    # Active Eye Analytics / Hand Gestures / Slide Swipe (+ optional Privacy Guard)
    PREVIEW = "preview"              # Camera ON only when user explicitly tests camera
    ENROLL = "enroll"                # Camera ON during 5-angle owner enrollment
    LOCKED_SCAN = "locked_scan"      # Camera ON for short FaceID burst (e.g. 10s) -> auto-sleep!
    LOCKED_STANDBY = "locked_standby"  # Screen locked, Camera OFF waiting for mouse/key wake!
    ATTENTION_PEEK = "attention_peek"  # Camera ON for 1.8s glance before idle auto-lock


@dataclass
class BiometricPacket:
    frame_bgr: np.ndarray
    analysis: FaceAnalysis
    mode: WorkerMode
    liveness_progress: float = 0.0
    liveness_text: str = ""
    scan_remaining_sec: float = 0.0


class FaceLockWorker(QThread):
    """Thread-safe on-demand FaceID worker with strict camera auto-off discipline."""

    packet_ready = Signal(object)             # BiometricPacket
    unlock_verified = Signal(str)             # reason / confidence text
    scan_timed_out = Signal()                 # FaceID burst timed out -> enter Standby (cam OFF)
    idle_lock_triggered = Signal(str)         # reason ("idle_away" / "idle_timeout")
    attention_kept_awake = Signal()           # owner seen during 1.8s peek -> stayed awake!
    camera_power_changed = Signal(bool, str)  # (is_on, human_status)
    intruder_captured = Signal(str, int)      # (filepath, similarity_pct)
    peeker_detected = Signal(str, str, int)   # (reason, snapshot_path, num_faces)
    peeker_updated = Signal(str)              # (updated_reason)
    peeker_cleared = Signal()                 # peeker walked away -> auto-hide alert
    eye_analytics_updated = Signal(object)    # EyeAnalyticsSnapshot
    wellness_updated = Signal(object)         # WellnessSnapshot
    gaze_privacy_changed = Signal(float)      # progressive [0.0..1.0] blur intensity
    posture_calibrated_ready = Signal(float, float, float, float, float)  # yaw,pitch,roll,cy,scale
    smart_action_triggered = Signal(str, str, str)  # (action_key, title, subtitle)
    lock_hotkey_pressed = Signal()            # global Ctrl+Alt+L
    privacy_guard_hotkey_pressed = Signal()   # global Ctrl+Alt+P
    smart_gestures_hotkey_pressed = Signal()  # global Ctrl+Alt+G
    error_occurred = Signal(str)
    status_message = Signal(str)

    def __init__(self, config: FaceLockConfig, parent=None) -> None:
        super().__init__(parent)
        self.config = config
        self._lock = threading.Lock()
        self._stop_flag = False
        self._mode: WorkerMode = WorkerMode.SLEEP
        self._mode_changed = True
        self._camera_restart = False
        self._prev_hotkey = False
        self._prev_pg_hotkey = False
        self._prev_gest_hotkey = False

        self._liveness = LivenessSession(config.liveness_mode)
        self._pg_tracker = PrivacyGuardTracker(
            confirm_delay_sec=max(0.25, config.privacy_guard_delay_ms / 1000.0)
        )
        self._eye_analytics = FaceLockEyeAnalytics()
        self._wellness = WellnessMonitor()
        if config.posture_calibrated:
            self._wellness.set_baseline(
                config.posture_base_yaw,
                config.posture_base_pitch,
                config.posture_base_roll,
                config.posture_base_cy,
                config.posture_base_scale,
            )
        self._calibrate_posture_req = False
        self._reset_break_req = False
        self._gesture_ctrl = SmartGestureController(
            config=config,
            on_action=self._on_smart_action,
        )
        self._last_pg_reason: str = ""
        self._last_pg_id_check_ts: float = 0.0
        self._last_pg_run_ts: float = 0.0
        self._last_eye_emit_ts: float = 0.0
        self._last_wellness_emit_ts: float = 0.0
        self._last_gaze_level: float = 0.0
        self._last_peeker_save_ts: float = -100.0
        self._scan_deadline: float = 0.0
        self._peek_deadline: float = 0.0
        self._idle_snooze_until: float = 0.0
        self._stranger_start_ts: float | None = None
        self._last_intruder_save_ts: float = -100.0
        self._cam_reported_on: bool = False

    def set_mode(self, mode: WorkerMode) -> None:
        with self._lock:
            self._mode = mode
            self._mode_changed = True

    def trigger_faceid_scan(self) -> None:
        """Wake camera immediately for a fresh FaceID burst on the lock screen."""
        self.set_mode(WorkerMode.LOCKED_SCAN)

    def enter_lock_standby(self) -> None:
        """Keep screen locked while shutting camera hardware completely OFF."""
        self.set_mode(WorkerMode.LOCKED_STANDBY)

    def get_mode(self) -> WorkerMode:
        with self._lock:
            return self._mode

    def request_camera_restart(self) -> None:
        with self._lock:
            self._camera_restart = True

    def request_stop(self) -> None:
        with self._lock:
            self._stop_flag = True

    def sync_liveness_mode(self) -> None:
        with self._lock:
            self._liveness.mode = self.config.liveness_mode
            self._liveness.reset()

    def sync_privacy_guard_settings(self) -> None:
        with self._lock:
            self._pg_tracker.confirm_delay_sec = max(
                0.25, float(self.config.privacy_guard_delay_ms) / 1000.0
            )

    def request_calibrate_posture(self) -> None:
        with self._lock:
            self._calibrate_posture_req = True

    def request_reset_break_timer(self) -> None:
        with self._lock:
            self._reset_break_req = True

    def _on_smart_action(self, key: str, title: str, subtitle: str) -> None:
        self.smart_action_triggered.emit(key, title, subtitle)

    def _run_smart_assist_pass(
        self,
        frame_bgr: np.ndarray,
        engine: BiometricFaceEngine,
        hand_tracker: HandGestureTracker | None,
        *,
        now: float,
        want_cal_posture: bool,
        run_privacy_guard: bool = True,
    ) -> tuple[HandGestureTracker | None, bool]:
        """Run active Privacy Guard, Eye Analytics, Gaze Blur, Ergonomic Wellness & Hand Gestures.

        Each sub-stage is individually fault-isolated so a hiccup in one detector can NEVER
        crash or stop the rest of FaceLockWorker. Returns (hand_tracker, user_present).
        """
        user_present = False

        # 1) Optional Privacy Guard (adaptive burst 5->15 Hz when confirming peeker!)
        pg_interval = 0.075 if self._pg_tracker.is_confirming else 0.20
        if run_privacy_guard and self.config.privacy_guard_enabled and (now - self._last_pg_run_ts) >= pg_interval:
            self._last_pg_run_ts = now
            try:
                do_id_check = (
                    self._pg_tracker.is_alert_active
                    or (now - self._last_pg_id_check_ts) >= 0.90
                )
                pg = engine.analyze_privacy_guard(
                    frame_bgr,
                    owner_embeddings=self.config.owner_embeddings,
                    threshold=self.config.match_threshold,
                    check_identity=do_id_check,
                    low_light_boost=self.config.low_light_boost,
                )
                if do_id_check:
                    self._last_pg_id_check_ts = now
                if pg.owner_present and not pg.peeker_detected:
                    user_present = True

                event, reason = self._pg_tracker.update(pg, now=now)
                if event == "alert_started":
                    self._last_pg_reason = reason
                    snap = self._save_peeker_snapshot(frame_bgr, pg.peeker_bbox, reason)
                    self.peeker_detected.emit(reason, snap, pg.num_faces)
                elif event == "alert_active" and reason and reason != self._last_pg_reason:
                    self._last_pg_reason = reason
                    self.peeker_updated.emit(reason)
                elif event == "alert_cleared":
                    self._last_pg_reason = ""
                    self.peeker_cleared.emit()
            except Exception as exc:
                self.error_occurred.emit(f"Lỗi Chống nhìn trộm: {exc}")

        # 2) Shared FaceLandmarker pass for Eye Analytics + Gaze Privacy + Ergonomic Wellness!
        any_wellness = (
            self.config.drowsiness_alert_enabled
            or self.config.posture_alert_enabled
            or self.config.break_reminder_enabled
        )
        need_face_mesh = (
            self.config.eye_analytics_enabled
            or self.config.privacy_gaze_blur_enabled
            or any_wellness
            or want_cal_posture
        )
        eye_sample = None
        if need_face_mesh:
            try:
                eye_sample = engine.analyze_eyes_fast(
                    frame_bgr,
                    is_mirrored=self.config.flip_horizontal,
                    low_light_boost=self.config.low_light_boost,
                )
            except Exception as exc:
                self.error_occurred.emit(f"Lỗi phân tích Mắt & Sức khỏe: {exc}")
                eye_sample = None

        if eye_sample is not None and eye_sample.detected:
            user_present = True

        if want_cal_posture and eye_sample is not None and eye_sample.detected:
            self._wellness.set_baseline(
                eye_sample.yaw_deg,
                eye_sample.pitch_deg,
                eye_sample.roll_deg,
                eye_sample.face_cy,
                eye_sample.face_scale,
            )
            self.posture_calibrated_ready.emit(
                eye_sample.yaw_deg,
                eye_sample.pitch_deg,
                eye_sample.roll_deg,
                eye_sample.face_cy,
                eye_sample.face_scale,
            )

        # 2a) Gaze-Based Progressive Privacy Display (mladjan/PrivacyScreen + Privacy-Display!)
        if self.config.privacy_gaze_blur_enabled and eye_sample is not None:
            if eye_sample.detected:
                g_lvl = compute_gaze_privacy_intensity(
                    eye_sample.yaw_deg,
                    eye_sample.pitch_deg,
                    baseline_yaw=self._wellness.base_yaw,
                    baseline_pitch=self._wellness.base_pitch,
                    tolerance_deg=float(self.config.privacy_gaze_tolerance_deg),
                )
            else:
                g_lvl = 0.95
            if abs(g_lvl - self._last_gaze_level) >= 0.025 or (g_lvl == 0.0 and self._last_gaze_level > 0.0):
                self._last_gaze_level = g_lvl
                self.gaze_privacy_changed.emit(g_lvl)
        elif self._last_gaze_level > 0.0:
            self._last_gaze_level = 0.0
            self.gaze_privacy_changed.emit(0.0)

        # 2b) Eye Analytics (BPM, gaze, openness, dry-eye & optional wink slide)
        if self.config.eye_analytics_enabled and eye_sample is not None:
            eye_snap = self._eye_analytics.update(
                eye_sample,
                enabled=True,
                fatigue_alerts_enabled=self.config.eye_fatigue_alerts,
                wink_slide_enabled=self.config.eye_wink_slide_enabled,
                now=now,
            )
            if eye_snap.wink_event:
                self._gesture_ctrl.handle_eye_wink(eye_snap.wink_event)
            if eye_snap.fatigue_alert_msg:
                self.smart_action_triggered.emit(
                    "eye_fatigue",
                    "Chăm sóc mắt",
                    eye_snap.fatigue_alert_msg,
                )
            if (now - self._last_eye_emit_ts) >= 0.22:
                self._last_eye_emit_ts = now
                self.eye_analytics_updated.emit(eye_snap)
        elif not self.config.eye_analytics_enabled and (now - self._last_eye_emit_ts) >= 0.80:
            self._last_eye_emit_ts = now
            self.eye_analytics_updated.emit(EyeAnalyticsSnapshot(enabled=False))

        # 2c) Ergonomic Wellness (Anti-Drowsiness, Neck-Shoulder Posture & Sit-Break!)
        if any_wellness and eye_sample is not None:
            w_sample = WellnessSample(
                detected=eye_sample.detected,
                blink_left=eye_sample.blink_left,
                blink_right=eye_sample.blink_right,
                jaw_open=eye_sample.jaw_open,
                yaw_deg=eye_sample.yaw_deg,
                pitch_deg=eye_sample.pitch_deg,
                roll_deg=eye_sample.roll_deg,
                face_cy=eye_sample.face_cy,
                face_scale=eye_sample.face_scale,
            )
            w_snap = self._wellness.update(
                w_sample,
                drowsiness_enabled=self.config.drowsiness_alert_enabled,
                posture_enabled=self.config.posture_alert_enabled,
                break_reminder_enabled=self.config.break_reminder_enabled,
                break_interval_min=self.config.break_interval_min,
                now=now,
            )
            if w_snap.alert_kind:
                key_tag = (
                    f"wellness_urgent_{w_snap.alert_kind}"
                    if w_snap.alert_urgent
                    else f"wellness_{w_snap.alert_kind}"
                )
                self.smart_action_triggered.emit(key_tag, w_snap.alert_title, w_snap.alert_msg)
            if (now - self._last_wellness_emit_ts) >= 0.30:
                self._last_wellness_emit_ts = now
                self.wellness_updated.emit(w_snap)
        elif not any_wellness and (now - self._last_wellness_emit_ts) >= 0.85:
            self._last_wellness_emit_ts = now
            self.wellness_updated.emit(WellnessSnapshot(any_enabled=False))

        # 3) Optional Hand Gestures / Air-Swipe Slide (lazy-loaded ONLY when enabled!)
        if self.config.hand_gestures_enabled:
            if hand_tracker is None:
                try:
                    hand_tracker = HandGestureTracker()
                except Exception as exc:
                    self.error_occurred.emit(
                        f"Không thể nạp mô hình cử chỉ tay: {exc}"
                    )
                    hand_tracker = None
            if hand_tracker is not None:
                try:
                    h_obs = hand_tracker.process(frame_bgr, int(now * 1000.0))
                    if h_obs.detected:
                        user_present = True
                    self._gesture_ctrl.process_hand(h_obs, now=now)
                except Exception as exc:
                    self.error_occurred.emit(f"Lỗi nhận diện cử chỉ tay: {exc}")
        elif hand_tracker is not None:
            hand_tracker.close()
            hand_tracker = None
            self._gesture_ctrl.reset()

        return hand_tracker, user_present

    def _save_peeker_snapshot(
        self, frame_bgr: np.ndarray, peeker_bbox: tuple[int, int, int, int], reason: str
    ) -> str:
        if not self.config.privacy_guard_capture:
            return ""
        now = time.monotonic()
        if now - self._last_peeker_save_ts < 6.0:
            return ""
        self._last_peeker_save_ts = now

        out = frame_bgr.copy()
        x, y, w, h = peeker_bbox
        if w > 0 and h > 0:
            cv2.rectangle(out, (x, y), (x + w, y + h), (58, 69, 255), 3)
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        cv2.putText(
            out,
            f"SHOULDER SURFING {stamp}",
            (14, 32),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.70,
            (58, 69, 255),
            2,
            cv2.LINE_AA,
        )
        fname = f"peeker_{datetime.now().strftime('%Y%m%d_%H%M%S')}.jpg"
        fpath = intruder_logs_dir() / fname
        ok, buf = cv2.imencode(".jpg", out, [int(cv2.IMWRITE_JPEG_QUALITY), 88])
        if ok:
            fpath.write_bytes(buf.tobytes())
            return str(fpath)
        return ""

    def _emit_cam_state(self, is_on: bool, reason: str) -> None:
        if is_on != self._cam_reported_on:
            self._cam_reported_on = is_on
            self.camera_power_changed.emit(is_on, reason)

    def _ensure_camera_off(self, camera: FaceCamera, reason: str = "Chế độ ngủ FaceID") -> None:
        if camera.is_running:
            camera.stop()
        self._emit_cam_state(False, reason)

    def _save_intruder_snapshot(self, frame_bgr: np.ndarray, analysis: FaceAnalysis) -> None:
        if not self.config.capture_intruders:
            return
        now = time.monotonic()
        if now - self._last_intruder_save_ts < 8.0:
            return
        self._last_intruder_save_ts = now

        out = frame_bgr.copy()
        x, y, w, h = analysis.bbox
        if w > 0 and h > 0:
            cv2.rectangle(out, (x, y), (x + w, y + h), (40, 40, 235), 2)
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        cv2.putText(
            out,
            f"INTRUDER {stamp} ({analysis.confidence_pct}%)",
            (14, 34),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.75,
            (60, 60, 255),
            2,
            cv2.LINE_AA,
        )
        fname = f"intruder_{datetime.now().strftime('%Y%m%d_%H%M%S')}.jpg"
        fpath = intruder_logs_dir() / fname
        ok, buf = cv2.imencode(".jpg", out, [int(cv2.IMWRITE_JPEG_QUALITY), 88])
        if ok:
            fpath.write_bytes(buf.tobytes())
            self.intruder_captured.emit(str(fpath), analysis.confidence_pct)

    def run(self) -> None:
        engine: BiometricFaceEngine | None = None
        camera: FaceCamera | None = None
        hand_tracker: HandGestureTracker | None = None

        try:
            self.status_message.emit(
                "Đang nạp sẵn AI sinh trắc 128-D vào RAM (Camera vẫn TẮT cho đến khi cần quét)..."
            )
            engine = BiometricFaceEngine()
            camera = FaceCamera(
                camera_index=self.config.camera_index,
                flip_horizontal=self.config.flip_horizontal,
            )
            self.camera_power_changed.emit(False, "Chế độ ngủ — Sẵn sàng đánh thức < 1s")
            self.status_message.emit(
                "✓ Sẵn sàng FaceID! Camera đang TẮT hoàn toàn và chỉ tự bật đúng lúc mở khóa."
            )

            last_frame_id = -1
            last_error: str | None = None
            last_loop_exc_ts: float = -100.0

            while True:
                try:
                    with self._lock:
                        if self._stop_flag:
                            break
                        mode = self._mode
                        changed = self._mode_changed
                        self._mode_changed = False
                        need_restart = self._camera_restart
                        self._camera_restart = False
                        want_cal_posture = self._calibrate_posture_req
                        self._calibrate_posture_req = False
                        want_reset_break = self._reset_break_req
                        self._reset_break_req = False

                    if want_reset_break:
                        self._wellness.reset_break_timer()

                    now = time.monotonic()

                    # Global Ctrl+Alt+L (lock), Ctrl+Alt+P (privacy guard) & Ctrl+Alt+G (gestures)
                    if mode not in (WorkerMode.LOCKED_SCAN, WorkerMode.LOCKED_STANDBY):
                        hk = is_ctrl_alt_l_pressed()
                        if hk and not self._prev_hotkey:
                            self.lock_hotkey_pressed.emit()
                        self._prev_hotkey = hk

                        pg_hk = is_ctrl_alt_p_pressed()
                        if pg_hk and not self._prev_pg_hotkey:
                            self.privacy_guard_hotkey_pressed.emit()
                        self._prev_pg_hotkey = pg_hk

                        g_hk = is_ctrl_alt_g_pressed()
                        if g_hk and not self._prev_gest_hotkey:
                            self.smart_gestures_hotkey_pressed.emit()
                        self._prev_gest_hotkey = g_hk
                    else:
                        self._prev_hotkey = False
                        self._prev_pg_hotkey = False
                        self._prev_gest_hotkey = False

                    if changed:
                        self._liveness.mode = self.config.liveness_mode
                        self._liveness.reset()
                        self._pg_tracker.confirm_delay_sec = max(
                            0.25, float(self.config.privacy_guard_delay_ms) / 1000.0
                        )
                        self._pg_tracker.reset()
                        self._gesture_ctrl.reset()
                        self._last_pg_reason = ""
                        self._last_pg_id_check_ts = 0.0
                        self._last_pg_run_ts = 0.0
                        self._last_eye_emit_ts = 0.0
                        self._last_wellness_emit_ts = 0.0
                        engine.reset_temporal()
                        self._stranger_start_ts = None
                        last_error = None
                        if mode == WorkerMode.LOCKED_SCAN:
                            burst = max(5, int(self.config.scan_timeout_sec))
                            self._scan_deadline = now + float(burst)
                        elif mode == WorkerMode.ATTENTION_PEEK:
                            self._peek_deadline = now + 1.8

                    # ----------------------------------------------------------
                    # 1. SLEEP & LOCKED_STANDBY: CAMERA 100% OFF!
                    # ----------------------------------------------------------
                    if mode in (WorkerMode.SLEEP, WorkerMode.LOCKED_STANDBY):
                        if hand_tracker is not None and not self.config.hand_gestures_enabled:
                            hand_tracker.close()
                            hand_tracker = None
                        if self._last_gaze_level > 0.0:
                            self._last_gaze_level = 0.0
                            self.gaze_privacy_changed.emit(0.0)
                        reason = (
                            "Màn hình khóa đang ngủ (chạm phím/chuột để quét)"
                            if mode == WorkerMode.LOCKED_STANDBY
                            else "Chế độ ngủ FaceID — Camera TẮT"
                        )
                        self._ensure_camera_off(camera, reason)

                        # Zero-camera Windows idle auto-lock watcher (only in SLEEP)
                        if (
                            mode == WorkerMode.SLEEP
                            and self.config.idle_lock_enabled
                            and (self.config.is_enrolled or self.config.has_pin)
                            and now >= self._idle_snooze_until
                        ):
                            idle_sec = get_system_idle_seconds()
                            limit_sec = max(15, int(self.config.idle_timeout_sec))
                            if idle_sec >= limit_sec:
                                if self.config.attention_check_enabled and self.config.is_enrolled:
                                    # Apple Attention-Aware 1.8s glance before locking!
                                    self.set_mode(WorkerMode.ATTENTION_PEEK)
                                    continue
                                else:
                                    self._idle_snooze_until = now + 15.0
                                    self.idle_lock_triggered.emit("idle_timeout")
                                    time.sleep(0.25)
                                    continue

                        time.sleep(0.05)
                        continue

                    # ----------------------------------------------------------
                    # 2. ON-DEMAND CAMERA MODES
                    # ----------------------------------------------------------
                    if need_restart:
                        self._ensure_camera_off(camera, "Đang khởi động lại camera...")
                        camera.camera_index = self.config.camera_index
                        camera.flip_horizontal = self.config.flip_horizontal
                        last_frame_id = -1
                        last_error = None

                    camera.flip_horizontal = self.config.flip_horizontal
                    if not camera.is_running:
                        camera.camera_index = self.config.camera_index
                        if not camera.start():
                            err = camera.error or "Không thể mở camera."
                            if err != last_error:
                                last_error = err
                                self.error_occurred.emit(err)
                            # If attention peek couldn't open cam (e.g., CamControl/Zoom is using it!),
                            # snooze cleanly instead of fighting!
                            if mode == WorkerMode.ATTENTION_PEEK:
                                self._idle_snooze_until = now + max(30.0, float(self.config.idle_timeout_sec))
                                self.set_mode(WorkerMode.SLEEP)
                            elif mode == WorkerMode.LOCKED_SCAN and now >= self._scan_deadline:
                                self.set_mode(WorkerMode.LOCKED_STANDBY)
                                self.scan_timed_out.emit()
                            time.sleep(0.25)
                            continue
                        last_error = None
                        on_label = {
                            WorkerMode.LOCKED_SCAN: "Đang quét FaceID mở khóa",
                            WorkerMode.PRIVACY_GUARD: "Chống nhìn trộm phía sau (5→15 FPS)",
                            WorkerMode.SMART_ASSIST: "Mắt, Sức khỏe, Privacy Display / Cử chỉ tay",
                            WorkerMode.ATTENTION_PEEK: "Đang liếc kiểm tra chú ý (1.8s)",
                            WorkerMode.ENROLL: "Đang đăng ký 5 góc khuôn mặt",
                            WorkerMode.PREVIEW: "Đang xem thử nhận diện",
                        }.get(mode, "Camera đang hoạt động")
                        self._emit_cam_state(True, on_label)

                    pkt = camera.wait_for_frame(last_frame_id, timeout=0.05)
                    if pkt is None:
                        # Still enforce timeouts even if frames pause briefly
                        if mode == WorkerMode.ATTENTION_PEEK and now >= self._peek_deadline:
                            self._ensure_camera_off(camera)
                            self._idle_snooze_until = now + 15.0
                            self.set_mode(WorkerMode.SLEEP)
                            self.idle_lock_triggered.emit("idle_away")
                        elif mode == WorkerMode.LOCKED_SCAN and now >= self._scan_deadline:
                            self._ensure_camera_off(camera, "Hết nhịp quét — Camera đã TẮT")
                            self.set_mode(WorkerMode.LOCKED_STANDBY)
                            self.scan_timed_out.emit()
                        continue
                    last_frame_id = pkt.frame_id

                    # --- SMART_ASSIST: Shared-camera Privacy Display + Eye + Wellness + Hand Gestures ---
                    if mode == WorkerMode.SMART_ASSIST:
                        hand_tracker, user_present = self._run_smart_assist_pass(
                            pkt.frame_bgr,
                            engine,
                            hand_tracker,
                            now=now,
                            want_cal_posture=want_cal_posture,
                            run_privacy_guard=True,
                        )

                        # Keep idle auto-lock working seamlessly when user walks away
                        if (
                            self.config.idle_lock_enabled
                            and (self.config.is_enrolled or self.config.has_pin)
                            and now >= self._idle_snooze_until
                        ):
                            idle_sec = get_system_idle_seconds()
                            limit_sec = max(15, int(self.config.idle_timeout_sec))
                            if idle_sec >= limit_sec:
                                if user_present:
                                    self._idle_snooze_until = now + max(30.0, float(limit_sec) * 0.75)
                                else:
                                    self._idle_snooze_until = now + 15.0
                                    self.idle_lock_triggered.emit("idle_away")

                        time.sleep(0.032)
                        continue

                    # --- PRIVACY_GUARD: Adaptive 5->15 FPS shoulder-surfing watcher ---
                    if mode == WorkerMode.PRIVACY_GUARD:
                        do_id_check = (
                            self._pg_tracker.is_alert_active
                            or (now - self._last_pg_id_check_ts) >= 0.90
                        )
                        pg = engine.analyze_privacy_guard(
                            pkt.frame_bgr,
                            owner_embeddings=self.config.owner_embeddings,
                            threshold=self.config.match_threshold,
                            check_identity=do_id_check,
                            low_light_boost=self.config.low_light_boost,
                        )
                        if do_id_check:
                            self._last_pg_id_check_ts = now

                        if want_cal_posture:
                            eye_cal = engine.analyze_eyes_fast(
                                pkt.frame_bgr,
                                is_mirrored=self.config.flip_horizontal,
                                low_light_boost=self.config.low_light_boost,
                            )
                            if eye_cal is not None and eye_cal.detected:
                                self._wellness.set_baseline(
                                    eye_cal.yaw_deg,
                                    eye_cal.pitch_deg,
                                    eye_cal.roll_deg,
                                    eye_cal.face_cy,
                                    eye_cal.face_scale,
                                )
                                self.posture_calibrated_ready.emit(
                                    eye_cal.yaw_deg,
                                    eye_cal.pitch_deg,
                                    eye_cal.roll_deg,
                                    eye_cal.face_cy,
                                    eye_cal.face_scale,
                                )

                        event, reason = self._pg_tracker.update(pg, now=now)
                        if event == "alert_started":
                            self._last_pg_reason = reason
                            snap = self._save_peeker_snapshot(pkt.frame_bgr, pg.peeker_bbox, reason)
                            self.peeker_detected.emit(reason, snap, pg.num_faces)
                        elif event == "alert_active" and reason and reason != self._last_pg_reason:
                            self._last_pg_reason = reason
                            self.peeker_updated.emit(reason)
                        elif event == "alert_cleared":
                            self._last_pg_reason = ""
                            self.peeker_cleared.emit()

                        # Keep idle auto-lock working seamlessly without redundant Attention-Peek
                        if (
                            self.config.idle_lock_enabled
                            and (self.config.is_enrolled or self.config.has_pin)
                            and now >= self._idle_snooze_until
                        ):
                            idle_sec = get_system_idle_seconds()
                            limit_sec = max(15, int(self.config.idle_timeout_sec))
                            if idle_sec >= limit_sec:
                                if pg.owner_present and not pg.peeker_detected:
                                    self._idle_snooze_until = now + max(30.0, float(limit_sec) * 0.75)
                                else:
                                    self._idle_snooze_until = now + 15.0
                                    self.idle_lock_triggered.emit("idle_away")

                        time.sleep(0.065 if self._pg_tracker.is_confirming else 0.19)
                        continue

                    # --- ATTENTION_PEEK: 1.8s glance (if owner is watching video -> stay awake!) ---
                    if mode == WorkerMode.ATTENTION_PEEK:
                        analysis = engine.analyze(
                            pkt.frame_bgr,
                            owner_embeddings=self.config.owner_embeddings,
                            threshold=self.config.match_threshold,
                            run_liveness=False,
                            low_light_boost=self.config.low_light_boost,
                        )
                        if analysis.face_found and analysis.is_owner:
                            # Owner is still sitting here watching/reading -> immediately shut cam OFF!
                            self._ensure_camera_off(camera, "Chủ nhân vẫn đang ngồi — Camera TẮT")
                            self._idle_snooze_until = now + max(
                                30.0, float(self.config.idle_timeout_sec) * 0.75
                            )
                            self.set_mode(WorkerMode.SLEEP)
                            self.attention_kept_awake.emit()
                        elif now >= self._peek_deadline:
                            # Owner walked away -> shut cam OFF and lock!
                            self._ensure_camera_off(camera, "Đã rời bàn — Chuyển sang khóa máy")
                            self._idle_snooze_until = now + 15.0
                            self.set_mode(WorkerMode.SLEEP)
                            self.idle_lock_triggered.emit("idle_away")
                        continue

                    # --- LOCKED_SCAN: Short FaceID burst -> instant unlock or auto-sleep ---
                    if mode == WorkerMode.LOCKED_SCAN:
                        analysis = engine.analyze(
                            pkt.frame_bgr,
                            owner_embeddings=self.config.owner_embeddings,
                            threshold=self.config.match_threshold,
                            run_liveness=True,
                            low_light_boost=self.config.low_light_boost,
                        )
                        unlocked, prog, msg = self._liveness.update(analysis)

                        # If owner is actively completing liveness (blink/turn), extend deadline slightly
                        if analysis.face_found and analysis.is_owner and prog > 0.3:
                            self._scan_deadline = max(self._scan_deadline, now + 3.5)

                        if analysis.face_found and (not analysis.is_owner or analysis.spoof_suspected):
                            if self._stranger_start_ts is None:
                                self._stranger_start_ts = now
                            else:
                                wait_sec = 0.55 if analysis.spoof_suspected else 2.0
                                if now - self._stranger_start_ts >= wait_sec:
                                    self._save_intruder_snapshot(pkt.frame_bgr, analysis)
                        else:
                            self._stranger_start_ts = None

                        rem = max(0.0, self._scan_deadline - now)
                        self.packet_ready.emit(
                            BiometricPacket(
                                frame_bgr=pkt.frame_bgr,
                                analysis=analysis,
                                mode=mode,
                                liveness_progress=prog,
                                liveness_text=msg,
                                scan_remaining_sec=rem,
                            )
                        )

                        if unlocked:
                            # INSTANTLY SHUT CAMERA OFF ON UNLOCK (just like Apple Face ID!)
                            self._ensure_camera_off(camera, "Đã mở khóa — Camera TẮT ngay")
                            self._idle_snooze_until = now + 20.0
                            self.set_mode(WorkerMode.SLEEP)
                            self.unlock_verified.emit(
                                f"Đã mở khóa FaceID cho {self.config.owner_name} ({analysis.confidence_pct}%)"
                            )
                        elif now >= self._scan_deadline:
                            # Auto-sleep camera so LED never stays on when nobody is at PC!
                            self._ensure_camera_off(camera, "Hết nhịp quét — Cảm biến đang ngủ")
                            self.set_mode(WorkerMode.LOCKED_STANDBY)
                            self.scan_timed_out.emit()

                        continue

                    # --- PREVIEW / ENROLL (explicit user test or enrollment) ---
                    need_liveness = mode == WorkerMode.PREVIEW
                    analysis = engine.analyze(
                        pkt.frame_bgr,
                        owner_embeddings=self.config.owner_embeddings,
                        threshold=self.config.match_threshold,
                        run_liveness=need_liveness,
                        low_light_boost=self.config.low_light_boost,
                    )
                    self.packet_ready.emit(
                        BiometricPacket(
                            frame_bgr=pkt.frame_bgr,
                            analysis=analysis,
                            mode=mode,
                        )
                    )
                    # While previewing camera, ALSO run active Smart Assist (Eye/Wellness/Gaze/Hand/Guard)
                    # so users can test every toggle LIVE while viewing themselves on camera!
                    if mode == WorkerMode.PREVIEW:
                        any_assist = (
                            self.config.privacy_guard_enabled
                            or self.config.privacy_gaze_blur_enabled
                            or self.config.eye_analytics_enabled
                            or self.config.hand_gestures_enabled
                            or self.config.drowsiness_alert_enabled
                            or self.config.posture_alert_enabled
                            or self.config.break_reminder_enabled
                            or want_cal_posture
                        )
                        if any_assist:
                            hand_tracker, _ = self._run_smart_assist_pass(
                                pkt.frame_bgr,
                                engine,
                                hand_tracker,
                                now=now,
                                want_cal_posture=want_cal_posture,
                                run_privacy_guard=True,
                            )
                    time.sleep(0.040)
                except Exception as loop_exc:
                    # Isolate per-frame errors so FaceLockWorker NEVER permanently dies!
                    err_now = time.monotonic()
                    if err_now - last_loop_exc_ts >= 3.0:
                        last_loop_exc_ts = err_now
                        self.error_occurred.emit(f"Cảnh báo động cơ sinh trắc (đang tự phục hồi): {loop_exc}")
                    time.sleep(0.20)

        except Exception as exc:
            self.error_occurred.emit(f"Lỗi động cơ sinh trắc học: {exc}")
        finally:
            if hand_tracker is not None:
                hand_tracker.close()
            if camera is not None:
                self._ensure_camera_off(camera, "Đã dừng")
            if engine is not None:
                engine.close()
