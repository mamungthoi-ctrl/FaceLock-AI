"""Ergonomic Wellness & Anti-Drowsiness Engine (100% offline, fully toggleable).

Monitors three real-world desk health & safety signals using MediaPipe FaceLandmarker:
1. Anti-Drowsiness / Microsleep / Head-Nod / Frequent Yawning (`drowsiness_enabled`)
2. Neck & Shoulder Posture / Slouch / Too-Close / Tilt Guard (`posture_enabled`)
3. Continuous Sitting Break Reminder (`break_reminder_enabled`, configurable minutes)

Every detector is independently toggleable ON/OFF and supports 1-click neutral posture
calibration (shared with Gaze-Away Privacy Display).
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import time


@dataclass
class WellnessSample:
    """Normalized per-frame biometric cues extracted from MediaPipe FaceLandmarker."""

    detected: bool = False
    blink_left: float = 0.0
    blink_right: float = 0.0
    jaw_open: float = 0.0
    yaw_deg: float = 0.0
    pitch_deg: float = 0.0
    roll_deg: float = 0.0
    face_cy: float = 0.48       # vertical center of face in frame [0..1] (larger = slouched lower)
    face_scale: float = 0.22    # inter-eye / face width ratio [0..1] (larger = leaning closer)


@dataclass
class WellnessSnapshot:
    """Live ergonomic & alertness telemetry emitted for UI cards & Dynamic Island alerts."""

    any_enabled: bool = False
    face_detected: bool = False
    calibrated: bool = False
    drowsiness_state: str = "Tỉnh táo"    # "Tỉnh táo" | "Ngáp nhiều" | "Buồn ngủ!" | "Đã tắt"
    posture_state: str = "Chuẩn"          # "Chuẩn" | "Gù lưng / Mỏi vai" | "Quá sát" | "Nghiêng cổ" | "Đã tắt"
    sit_minutes: float = 0.0
    break_interval_min: int = 45
    yawns_recent: int = 0
    alert_kind: str = ""                  # "microsleep" | "head_nod" | "yawn_drowsy" | "posture_*" | "sit_break" | ""
    alert_title: str = ""
    alert_msg: str = ""
    alert_urgent: bool = False            # True for microsleep / head-nod (triggers wake chime!)


class WellnessMonitor:
    """Stateful scientific detector for drowsiness, neck-shoulder strain, and prolonged sitting."""

    def __init__(
        self,
        *,
        microsleep_sec: float = 1.15,
        head_nod_sec: float = 0.85,
        posture_hold_sec: float = 10.0,
        drowsy_cooldown_sec: float = 12.0,
        posture_cooldown_sec: float = 45.0,
        break_repeat_sec: float = 600.0,
        away_reset_sec: float = 180.0,
    ) -> None:
        self.microsleep_sec = microsleep_sec
        self.head_nod_sec = head_nod_sec
        self.posture_hold_sec = posture_hold_sec
        self.drowsy_cooldown_sec = drowsy_cooldown_sec
        self.posture_cooldown_sec = posture_cooldown_sec
        self.break_repeat_sec = break_repeat_sec
        self.away_reset_sec = away_reset_sec

        # Neutral upright calibration baseline (auto-learned or explicitly calibrated)
        self.calibrated: bool = False
        self.base_yaw: float = 0.0
        self.base_pitch: float = 0.0
        self.base_roll: float = 0.0
        self.base_cy: float = 0.48
        self.base_scale: float = 0.22
        self._cal_samples: list[tuple[float, float, float, float, float]] = []

        # Drowsiness timers
        self._closed_since: float | None = None
        self._nod_since: float | None = None
        self._yawn_since: float | None = None
        self._yawn_counted: bool = False
        self._last_yawn_ts: float = -100.0
        self._yawn_times: deque[float] = deque()
        self._last_drowsy_alert_ts: float = -999.0

        # Posture strain timers
        self._bad_posture_kind: str = ""
        self._bad_posture_since: float | None = None
        self._last_posture_alert_ts: float = -999.0

        # Prolonged sitting tracker
        self._sit_active_sec: float = 0.0
        self._last_seen_ts: float | None = None
        self._away_since: float | None = None
        self._last_break_alert_ts: float = -999.0
        self._last_update_ts: float | None = None

    def set_baseline(
        self,
        yaw: float,
        pitch: float,
        roll: float,
        face_cy: float,
        face_scale: float,
    ) -> None:
        self.base_yaw = float(yaw)
        self.base_pitch = float(pitch)
        self.base_roll = float(roll)
        self.base_cy = float(face_cy)
        self.base_scale = max(0.05, float(face_scale))
        self.calibrated = True
        self._cal_samples.clear()
        self._bad_posture_since = None
        self._bad_posture_kind = ""

    def calibrate_from_sample(self, sample: WellnessSample | None) -> bool:
        if sample is None or not sample.detected:
            return False
        self.set_baseline(
            sample.yaw_deg,
            sample.pitch_deg,
            sample.roll_deg,
            sample.face_cy,
            sample.face_scale,
        )
        return True

    def reset_break_timer(self) -> None:
        self._sit_active_sec = 0.0
        self._last_break_alert_ts = -999.0

    def reset(self) -> None:
        self._closed_since = None
        self._nod_since = None
        self._yawn_since = None
        self._yawn_counted = False
        self._yawn_times.clear()
        self._bad_posture_kind = ""
        self._bad_posture_since = None
        self._last_update_ts = None

    def update(
        self,
        sample: WellnessSample | None,
        *,
        drowsiness_enabled: bool = False,
        posture_enabled: bool = False,
        break_reminder_enabled: bool = False,
        break_interval_min: int = 45,
        now: float | None = None,
    ) -> WellnessSnapshot:
        any_on = bool(drowsiness_enabled or posture_enabled or break_reminder_enabled)
        if not any_on:
            return WellnessSnapshot(
                any_enabled=False,
                face_detected=False,
                calibrated=self.calibrated,
                drowsiness_state="Đã tắt",
                posture_state="Đã tắt",
                sit_minutes=round(self._sit_active_sec / 60.0, 1),
                break_interval_min=int(break_interval_min),
            )

        t = time.monotonic() if now is None else float(now)
        dt = 0.0 if self._last_update_ts is None else max(0.0, min(1.0, t - self._last_update_ts))
        self._last_update_ts = t

        if sample is None or not sample.detected:
            self._closed_since = None
            self._nod_since = None
            self._yawn_since = None
            self._yawn_counted = False
            self._bad_posture_since = None
            self._bad_posture_kind = ""
            if break_reminder_enabled:
                if self._away_since is None:
                    self._away_since = t
                elif (t - self._away_since) >= self.away_reset_sec:
                    # User genuinely left the desk >= 3 min -> auto-reset break timer!
                    self._sit_active_sec = 0.0
                    self._last_break_alert_ts = -999.0
            return WellnessSnapshot(
                any_enabled=True,
                face_detected=False,
                calibrated=self.calibrated,
                drowsiness_state="Đang chờ" if drowsiness_enabled else "Đã tắt",
                posture_state="Đang chờ" if posture_enabled else "Đã tắt",
                sit_minutes=round(self._sit_active_sec / 60.0, 1),
                break_interval_min=int(break_interval_min),
                yawns_recent=len(self._yawn_times),
            )

        self._away_since = None
        self._last_seen_ts = t

        # Auto-learn calm upright baseline over first 12 normal frames if not explicitly calibrated yet
        avg_blink = 0.5 * (max(0.0, min(1.0, sample.blink_left)) + max(0.0, min(1.0, sample.blink_right)))
        if not self.calibrated and avg_blink < 0.35 and abs(sample.yaw_deg) < 18.0 and abs(sample.pitch_deg) < 18.0:
            self._cal_samples.append(
                (sample.yaw_deg, sample.pitch_deg, sample.roll_deg, sample.face_cy, sample.face_scale)
            )
            if len(self._cal_samples) >= 12:
                arr_len = float(len(self._cal_samples))
                self.set_baseline(
                    sum(x[0] for x in self._cal_samples) / arr_len,
                    sum(x[1] for x in self._cal_samples) / arr_len,
                    sum(x[2] for x in self._cal_samples) / arr_len,
                    sum(x[3] for x in self._cal_samples) / arr_len,
                    sum(x[4] for x in self._cal_samples) / arr_len,
                )

        alert_kind = ""
        alert_title = ""
        alert_msg = ""
        alert_urgent = False

        # ------------------------------------------------------------------
        # 1. Anti-Drowsiness / Microsleep / Head-Nod / Frequent Yawning
        # ------------------------------------------------------------------
        drowsy_state = "Đã tắt"
        if drowsiness_enabled:
            drowsy_state = "Tỉnh táo"
            while self._yawn_times and (t - self._yawn_times[0]) > 180.0:
                self._yawn_times.popleft()

            # 1a) Yawn detection (jawOpen >= 0.56 sustained >= 0.70s)
            if sample.jaw_open >= 0.56:
                if self._yawn_since is None:
                    self._yawn_since = t
                    self._yawn_counted = False
                elif not self._yawn_counted and (t - self._yawn_since) >= 0.70:
                    if (t - self._last_yawn_ts) >= 4.0:
                        self._yawn_counted = True
                        self._last_yawn_ts = t
                        self._yawn_times.append(t)
            else:
                self._yawn_since = None
                self._yawn_counted = False

            # 1b) Microsleep (both eyes closed heavily >= 1.15s)
            eyes_heavy = sample.blink_left >= 0.66 and sample.blink_right >= 0.66
            if eyes_heavy:
                if self._closed_since is None:
                    self._closed_since = t
                elif (t - self._closed_since) >= self.microsleep_sec:
                    drowsy_state = "Ngủ gật!"
                    if (t - self._last_drowsy_alert_ts) >= self.drowsy_cooldown_sec:
                        self._last_drowsy_alert_ts = t
                        alert_kind = "microsleep"
                        alert_title = "Cảnh báo ngủ gật!"
                        alert_msg = "Bạn đang nhắm mắt quá lâu — Hãy mở mắt & đứng dậy thư giãn!"
                        alert_urgent = True
            else:
                self._closed_since = None

            # 1c) Head-Drop Nod (pitch drops sharply + drowsy lids >= 0.85s)
            dpitch = sample.pitch_deg - self.base_pitch
            if dpitch >= 14.0 and avg_blink >= 0.42:
                if self._nod_since is None:
                    self._nod_since = t
                elif (t - self._nod_since) >= self.head_nod_sec:
                    drowsy_state = "Gục đầu ngủ gật!"
                    if not alert_kind and (t - self._last_drowsy_alert_ts) >= self.drowsy_cooldown_sec:
                        self._last_drowsy_alert_ts = t
                        alert_kind = "head_nod"
                        alert_title = "Phát hiện ngủ gật!"
                        alert_msg = "Đầu đang gục xuống — Hãy vươn vai hoặc rửa mặt cho tỉnh táo!"
                        alert_urgent = True
            else:
                self._nod_since = None

            # 1d) Frequent Yawning (>= 2 yawns in 3 min)
            if len(self._yawn_times) >= 2 and drowsy_state == "Tỉnh táo":
                drowsy_state = "Buồn ngủ (ngáp)"
                if not alert_kind and (t - self._last_drowsy_alert_ts) >= max(35.0, self.drowsy_cooldown_sec * 3.0):
                    self._last_drowsy_alert_ts = t
                    alert_kind = "yawn_drowsy"
                    alert_title = "Dấu hiệu buồn ngủ"
                    alert_msg = f"Bạn vừa ngáp {len(self._yawn_times)} lần — Hãy uống nước hoặc nghỉ 3 phút!"
                    alert_urgent = False

        # ------------------------------------------------------------------
        # 2. Neck & Shoulder Posture Guard (Slouch / Too Close / Neck Tilt)
        # ------------------------------------------------------------------
        posture_state = "Đã tắt"
        if posture_enabled:
            posture_state = "Chuẩn"
            if self.calibrated:
                dy_drop = sample.face_cy - self.base_cy
                dpitch = sample.pitch_deg - self.base_pitch
                droll = abs(sample.roll_deg - self.base_roll)
                scale_ratio = sample.face_scale / max(0.05, self.base_scale)

                cur_bad = ""
                if dy_drop >= 0.080 or dpitch >= 11.5:
                    cur_bad = "slouch"
                    posture_state = "Gù lưng / Mỏi vai"
                elif scale_ratio >= 1.24:
                    cur_bad = "close"
                    posture_state = "Quá sát màn hình"
                elif droll >= 13.0:
                    cur_bad = "tilt"
                    posture_state = "Nghiêng cổ lệch vai"

                if cur_bad:
                    if self._bad_posture_kind != cur_bad:
                        self._bad_posture_kind = cur_bad
                        self._bad_posture_since = t
                    elif (
                        self._bad_posture_since is not None
                        and (t - self._bad_posture_since) >= self.posture_hold_sec
                        and not alert_kind
                        and (t - self._last_posture_alert_ts) >= self.posture_cooldown_sec
                    ):
                        self._last_posture_alert_ts = t
                        if cur_bad == "slouch":
                            alert_kind = "posture_slouch"
                            alert_title = "Chỉnh tư thế vai cổ"
                            alert_msg = "Đang cúi gù lưng — Ngồi thẳng lưng & thả lỏng hai vai!"
                        elif cur_bad == "close":
                            alert_kind = "posture_close"
                            alert_title = "Ngồi quá sát màn hình"
                            alert_msg = "Hãy lùi nhẹ ra sau 10–15 cm để đỡ mỏi cổ vai & mắt!"
                        else:
                            alert_kind = "posture_tilt"
                            alert_title = "Cổ đang nghiêng lệch"
                            alert_msg = "Giữ thẳng cổ vai để tránh đau mỏi vai gáy!"
                else:
                    self._bad_posture_kind = ""
                    self._bad_posture_since = None
            else:
                posture_state = "Đang học tư thế..."

        # ------------------------------------------------------------------
        # 3. Prolonged Sitting Break Reminder (Ngồi lâu giải lao)
        # ------------------------------------------------------------------
        limit_min = max(10, min(120, int(break_interval_min)))
        if break_reminder_enabled:
            self._sit_active_sec += dt
            sit_min = self._sit_active_sec / 60.0
            if (
                sit_min >= float(limit_min)
                and not alert_kind
                and (t - self._last_break_alert_ts) >= self.break_repeat_sec
            ):
                self._last_break_alert_ts = t
                alert_kind = "sit_break"
                alert_title = f"Giải lao ({int(sit_min)} phút)"
                alert_msg = "Bạn đã ngồi lâu — Hãy đứng dậy vươn vai, nhìn xa 6m & uống nước!"

        return WellnessSnapshot(
            any_enabled=True,
            face_detected=True,
            calibrated=self.calibrated,
            drowsiness_state=drowsy_state,
            posture_state=posture_state,
            sit_minutes=round(self._sit_active_sec / 60.0, 1),
            break_interval_min=limit_min,
            yawns_recent=len(self._yawn_times),
            alert_kind=alert_kind,
            alert_title=alert_title,
            alert_msg=alert_msg,
            alert_urgent=alert_urgent,
        )
