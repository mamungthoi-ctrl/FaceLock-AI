"""Smart Control Engine fused into FaceLock AI v1.4.0 (100% offline & fully toggleable).

Provides lightweight, zero-bloat desktop control & eye health analytics:
1. FaceLockEyeAnalytics — blink rate (BPM), eye openness, PERCLOS fatigue, gaze zone,
   attention score, and optional wink-to-slide control (reuses existing FaceLandmarker!).
2. HandGestureTracker + SmartGestureController — MediaPipe HandLandmarker (lazy-loaded
   ONLY when enabled!) supporting:
   - Air-Swipe Left / Right (open palm or 3-finger wave) -> Slide Prev / Next (Left / Right)
   - Basic Media Control (steady open palm hold -> Play/Pause; Thumb Up/Down -> Volume)
   - Basic 2-Finger Vertical Scroll (Index + Middle up -> mouse wheel)
Every single feature respects an independent ON/OFF config switch.
"""

from __future__ import annotations

from collections import Counter, deque
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import math
import time
from typing import Callable

import cv2
import mediapipe as mp
from mediapipe.tasks import python as mp_python
from mediapipe.tasks.python import vision
import numpy as np

from .config import FaceLockConfig
from .model_manager import HAND_LANDMARKER_MODEL, load_model_bytes

# ---------------------------------------------------------------------------
# Lightweight native Win32 SendInput dispatcher (zero external dependencies)
# ---------------------------------------------------------------------------
ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
MOUSEEVENTF_WHEEL = 0x0800
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002

VK_LEFT = 0x25
VK_RIGHT = 0x27
VK_VOLUME_DOWN = 0xAE
VK_VOLUME_UP = 0xAF
VK_MEDIA_PLAY_PAUSE = 0xB3

_EXTENDED_VKS = {VK_LEFT, VK_RIGHT}


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT), ("hi", _HARDWAREINPUT)]


class _INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUT_UNION)]


_user32 = ctypes.WinDLL("user32", use_last_error=True)
_user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(_INPUT), ctypes.c_int)
_user32.SendInput.restype = wintypes.UINT


class WinBasicInput:
    """Minimal native Win32 keyboard/scroll dispatcher (supports dry_run for tests)."""

    def __init__(self, dry_run: bool = False) -> None:
        self.dry_run = dry_run
        self.recorded: list[tuple] = []

    def _send(self, inputs: list[_INPUT]) -> None:
        if self.dry_run or not inputs:
            return
        arr = (_INPUT * len(inputs))(*inputs)
        _user32.SendInput(len(inputs), arr, ctypes.sizeof(_INPUT))

    def tap_key(self, vk: int) -> None:
        if self.dry_run:
            self.recorded.append(("tap_key", vk))
            return
        ext = KEYEVENTF_EXTENDEDKEY if vk in _EXTENDED_VKS else 0
        self._send(
            [
                _INPUT(type=INPUT_KEYBOARD, ki=_KEYBDINPUT(wVk=vk, dwFlags=ext)),
                _INPUT(type=INPUT_KEYBOARD, ki=_KEYBDINPUT(wVk=vk, dwFlags=ext | KEYEVENTF_KEYUP)),
            ]
        )

    def scroll(self, delta_notches: float) -> None:
        if self.dry_run:
            self.recorded.append(("scroll", round(float(delta_notches), 2)))
            return
        amount = int(round(delta_notches * 120.0))
        if amount == 0:
            return
        data = ctypes.c_uint32(amount).value
        self._send([_INPUT(type=INPUT_MOUSE, mi=_MOUSEINPUT(mouseData=data, dwFlags=MOUSEEVENTF_WHEEL))])


# ---------------------------------------------------------------------------
# 1. Real-Time Eye Analytics + Optional Eye Wink Slide Control
# ---------------------------------------------------------------------------
@dataclass
class EyeSample:
    detected: bool = False
    blink_left: float = 0.0
    blink_right: float = 0.0
    jaw_open: float = 0.0
    eye_x: float = 0.0
    eye_y: float = 0.0
    yaw_deg: float = 0.0
    pitch_deg: float = 0.0
    roll_deg: float = 0.0
    face_cy: float = 0.48
    face_scale: float = 0.22


@dataclass
class EyeAnalyticsSnapshot:
    enabled: bool = False
    face_detected: bool = False
    openness_left_pct: int = 100
    openness_right_pct: int = 100
    openness_avg_pct: int = 100
    blinks_per_min: float = 0.0
    total_blinks: int = 0
    perclos_pct: float = 0.0
    gaze_zone: str = "Đã tắt"
    attention_pct: int = 100
    fatigue_level: str = "Tốt"
    fatigue_alert_msg: str = ""
    wink_event: str = ""  # "prev_slide" | "next_slide" | ""


class FaceLockEyeAnalytics:
    """Scientific eye analytics + optional intentional wink-to-slide detector."""

    def __init__(
        self,
        *,
        blink_close_thresh: float = 0.52,
        blink_open_thresh: float = 0.30,
        low_blink_bpm: float = 8.0,
        perclos_warn_pct: float = 28.0,
        alert_cooldown_sec: float = 90.0,
    ) -> None:
        self.blink_close_thresh = blink_close_thresh
        self.blink_open_thresh = blink_open_thresh
        self.low_blink_bpm = low_blink_bpm
        self.perclos_warn_pct = perclos_warn_pct
        self.alert_cooldown_sec = alert_cooldown_sec

        self._eyes_closed = False
        self._last_blink_ts = -10.0
        self._blink_ts: deque[float] = deque()
        self._total_blinks = 0
        self._closure_samples: deque[tuple[float, bool]] = deque()
        self._attention_samples: deque[tuple[float, bool]] = deque()
        self._session_start: float | None = None
        self._last_alert_ts = -999.0

        # Intentional wink state (strict bilateral blink rejection)
        self._dual_blink_until = 0.0
        self._wink_l_start: float | None = None
        self._wink_l_fired = False
        self._wink_r_start: float | None = None
        self._wink_r_fired = False
        self._last_wink_fire = -10.0

    def reset(self) -> None:
        self._eyes_closed = False
        self._last_blink_ts = -10.0
        self._blink_ts.clear()
        self._total_blinks = 0
        self._closure_samples.clear()
        self._attention_samples.clear()
        self._session_start = None
        self._last_alert_ts = -999.0
        self._dual_blink_until = 0.0
        self._wink_l_start = None
        self._wink_l_fired = False
        self._wink_r_start = None
        self._wink_r_fired = False

    def update(
        self,
        sample: EyeSample | None,
        *,
        enabled: bool,
        fatigue_alerts_enabled: bool = True,
        wink_slide_enabled: bool = False,
        now: float | None = None,
    ) -> EyeAnalyticsSnapshot:
        if not enabled:
            return EyeAnalyticsSnapshot(enabled=False, face_detected=False, gaze_zone="Đã tắt")

        t = time.monotonic() if now is None else float(now)
        if self._session_start is None:
            self._session_start = t

        if sample is None or not sample.detected:
            self._eyes_closed = False
            self._wink_l_start = None
            self._wink_r_start = None
            self._attention_samples.append((t, False))
            self._prune(t)
            return EyeAnalyticsSnapshot(
                enabled=True,
                face_detected=False,
                blinks_per_min=self._compute_bpm(t),
                total_blinks=self._total_blinks,
                perclos_pct=self._compute_perclos(),
                gaze_zone="Không thấy mặt",
                attention_pct=self._compute_attention(),
                fatigue_level="Đang chờ",
            )

        bl = max(0.0, min(1.0, float(sample.blink_left)))
        br = max(0.0, min(1.0, float(sample.blink_right)))
        avg_b = 0.5 * (bl + br)

        open_l = int(round((1.0 - bl) * 100.0))
        open_r = int(round((1.0 - br) * 100.0))
        open_avg = int(round((1.0 - avg_b) * 100.0))

        # Bilateral blink counting
        both_closed = bl >= self.blink_close_thresh and br >= self.blink_close_thresh
        both_open = bl <= self.blink_open_thresh and br <= self.blink_open_thresh
        if both_closed and not self._eyes_closed:
            self._eyes_closed = True
        elif both_open and self._eyes_closed:
            self._eyes_closed = False
            if (t - self._last_blink_ts) >= 0.16:
                self._last_blink_ts = t
                self._blink_ts.append(t)
                self._total_blinks += 1

        self._closure_samples.append((t, avg_b >= 0.68))

        gaze_zone, on_screen = self._classify_gaze(sample)
        self._attention_samples.append((t, on_screen))
        self._prune(t)

        bpm = self._compute_bpm(t)
        perclos = self._compute_perclos()
        attention = self._compute_attention()
        elapsed = t - self._session_start

        fatigue_level = "Tốt"
        alert_msg = ""
        if perclos >= self.perclos_warn_pct and len(self._closure_samples) >= 20:
            fatigue_level = "Mỏi mắt"
            if fatigue_alerts_enabled and (t - self._last_alert_ts) >= self.alert_cooldown_sec:
                self._last_alert_ts = t
                alert_msg = f"Mắt có dấu hiệu mệt mỏi (khép {perclos:.0f}%) — Hãy nghỉ mắt!"
        elif elapsed >= 45.0 and attention >= 65 and bpm < self.low_blink_bpm:
            fatigue_level = "Khô mắt"
            if fatigue_alerts_enabled and (t - self._last_alert_ts) >= self.alert_cooldown_sec:
                self._last_alert_ts = t
                alert_msg = f"Nhắc chớp mắt ({bpm:.0f} lần/phút) — Tránh khô mắt!"

        # Optional intentional wink left / right -> prev / next slide (strict pitch & bilateral guard)
        wink_ev = ""
        if wink_slide_enabled:
            pitch_comp = max(0.0, min(0.22, max(0.0, sample.pitch_deg - 4.0) * 0.015))
            wl = max(0.0, bl - pitch_comp)
            wr = max(0.0, br - pitch_comp)
            if wl >= 0.36 and wr >= 0.36:
                self._dual_blink_until = t + 0.18
                self._wink_l_start = None
                self._wink_r_start = None
            elif t >= self._dual_blink_until and (t - self._last_wink_fire) >= 0.70:
                is_left = wl >= 0.60 and wr <= 0.26 and (wl - wr) >= 0.32
                is_right = wr >= 0.60 and wl <= 0.26 and (wr - wl) >= 0.32
                if is_left:
                    self._wink_r_start = None
                    if self._wink_l_start is None:
                        self._wink_l_start = t
                        self._wink_l_fired = False
                    elif not self._wink_l_fired and (t - self._wink_l_start) >= 0.26:
                        self._wink_l_fired = True
                        self._last_wink_fire = t
                        wink_ev = "prev_slide"
                else:
                    self._wink_l_start = None
                    self._wink_l_fired = False

                if is_right:
                    self._wink_l_start = None
                    if self._wink_r_start is None:
                        self._wink_r_start = t
                        self._wink_r_fired = False
                    elif not self._wink_r_fired and (t - self._wink_r_start) >= 0.26:
                        self._wink_r_fired = True
                        self._last_wink_fire = t
                        wink_ev = "next_slide"
                else:
                    self._wink_r_start = None
                    self._wink_r_fired = False
        else:
            self._wink_l_start = None
            self._wink_r_start = None

        return EyeAnalyticsSnapshot(
            enabled=True,
            face_detected=True,
            openness_left_pct=open_l,
            openness_right_pct=open_r,
            openness_avg_pct=open_avg,
            blinks_per_min=round(bpm, 1),
            total_blinks=self._total_blinks,
            perclos_pct=round(perclos, 1),
            gaze_zone=gaze_zone,
            attention_pct=attention,
            fatigue_level=fatigue_level,
            fatigue_alert_msg=alert_msg,
            wink_event=wink_ev,
        )

    def _prune(self, now: float) -> None:
        while self._blink_ts and (now - self._blink_ts[0]) > 60.0:
            self._blink_ts.popleft()
        while self._closure_samples and (now - self._closure_samples[0][0]) > 30.0:
            self._closure_samples.popleft()
        while self._attention_samples and (now - self._attention_samples[0][0]) > 15.0:
            self._attention_samples.popleft()

    def _compute_bpm(self, now: float) -> float:
        if self._session_start is None:
            return 0.0
        span = max(12.0, min(60.0, now - self._session_start))
        return len(self._blink_ts) * (60.0 / span)

    def _compute_perclos(self) -> float:
        if not self._closure_samples:
            return 0.0
        return (sum(1 for _, c in self._closure_samples if c) / float(len(self._closure_samples))) * 100.0

    def _compute_attention(self) -> int:
        if not self._attention_samples:
            return 100
        return int(round((sum(1 for _, ok in self._attention_samples if ok) / float(len(self._attention_samples))) * 100.0))

    @staticmethod
    def _classify_gaze(sample: EyeSample) -> tuple[str, bool]:
        if abs(sample.yaw_deg) > 26.0 or abs(sample.pitch_deg) > 22.0:
            return "Rời màn hình", False
        gx = sample.eye_x + (sample.yaw_deg / 45.0)
        gy = sample.eye_y + (sample.pitch_deg / 38.0)
        if abs(gx) >= abs(gy):
            if gx < -0.18:
                return "Nhìn trái", True
            if gx > 0.18:
                return "Nhìn phải", True
        else:
            if gy < -0.17:
                return "Nhìn lên", True
            if gy > 0.17:
                return "Nhìn xuống", True
        return "Chính diện", True


# ---------------------------------------------------------------------------
# 2. Hand Pose & Air-Swipe Slide / Basic Gesture Controller
# ---------------------------------------------------------------------------
@dataclass
class HandGestureObservation:
    detected: bool = False
    pose: str = "none"  # "open_palm", "three_fingers", "two_fingers", "thumb_up", "thumb_down", "fist", "other"
    palm_cx: float = 0.5
    palm_cy: float = 0.5
    cursor_y: float = 0.5


def _dist2d(a: tuple[float, float, float], b: tuple[float, float, float]) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _joint_cos(
    p0: tuple[float, float, float],
    p1: tuple[float, float, float],
    p2: tuple[float, float, float],
) -> float:
    v1x, v1y, v1z = p1[0] - p0[0], p1[1] - p0[1], (p1[2] - p0[2]) * 0.5
    v2x, v2y, v2z = p2[0] - p1[0], p2[1] - p1[1], (p2[2] - p1[2]) * 0.5
    n1 = math.sqrt(v1x * v1x + v1y * v1y + v1z * v1z)
    n2 = math.sqrt(v2x * v2x + v2y * v2y + v2z * v2z)
    if n1 < 1e-6 or n2 < 1e-6:
        return 0.0
    return (v1x * v2x + v1y * v2y + v1z * v2z) / (n1 * n2)


class HandGestureTracker:
    """Lazy-loaded MediaPipe HandLandmarker classifier for Air-Swipe & Basic Gestures."""

    def __init__(self) -> None:
        model_bytes = load_model_bytes(HAND_LANDMARKER_MODEL)
        opts = vision.HandLandmarkerOptions(
            base_options=mp_python.BaseOptions(model_asset_buffer=model_bytes),
            running_mode=vision.RunningMode.VIDEO,
            num_hands=1,
            min_hand_detection_confidence=0.62,
            min_hand_presence_confidence=0.62,
            min_tracking_confidence=0.62,
        )
        self._landmarker = vision.HandLandmarker.create_from_options(opts)
        self._last_ts_ms = 0
        self._pose_window: deque[str] = deque(maxlen=4)
        self._stable_pose = "none"

    def close(self) -> None:
        if self._landmarker is not None:
            self._landmarker.close()
            self._landmarker = None

    def process(self, frame_bgr: np.ndarray, timestamp_ms: int) -> HandGestureObservation:
        if self._landmarker is None or frame_bgr is None or frame_bgr.size == 0:
            return HandGestureObservation(detected=False)

        h, w = frame_bgr.shape[:2]
        if w > 512:
            scale = 512.0 / float(w)
            small = cv2.resize(
                frame_bgr, (512, max(240, int(round(h * scale)))), interpolation=cv2.INTER_AREA
            )
        else:
            small = frame_bgr

        rgb = np.ascontiguousarray(cv2.cvtColor(small, cv2.COLOR_BGR2RGB))
        ts = max(int(timestamp_ms), self._last_ts_ms + 1)
        self._last_ts_ms = ts

        res = self._landmarker.detect_for_video(
            mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb), ts
        )
        if not res.hand_landmarks:
            self._pose_window.clear()
            self._stable_pose = "none"
            return HandGestureObservation(detected=False)

        pts = [(float(lm.x), float(lm.y), float(lm.z)) for lm in res.hand_landmarks[0]]
        wrist = pts[0]
        palm_size = max(_dist2d(wrist, pts[9]), _dist2d(pts[5], pts[17]), 0.055)
        palm_cx = (wrist[0] + pts[5][0] + pts[9][0] + pts[17][0]) * 0.25
        palm_cy = (wrist[1] + pts[5][1] + pts[9][1] + pts[17][1]) * 0.25
        cursor_y = 0.55 * pts[5][1] + 0.45 * pts[9][1]

        def _fstate(i_mcp: int, i_pip: int, i_dip: int, i_tip: int) -> tuple[bool, bool]:
            c1 = _joint_cos(pts[i_mcp], pts[i_pip], pts[i_dip])
            c2 = _joint_cos(pts[i_pip], pts[i_dip], pts[i_tip])
            d_tip = _dist2d(wrist, pts[i_tip])
            d_pip = _dist2d(wrist, pts[i_pip])
            d_mcp = _dist2d(wrist, pts[i_mcp])
            up = c1 >= 0.70 and c2 >= 0.65 and d_tip > d_pip * 1.12 and d_tip > d_mcp * 1.30
            curled = c1 < 0.46 or d_tip < d_pip * 1.05
            return up, curled

        idx_up, idx_c = _fstate(5, 6, 7, 8)
        mid_up, mid_c = _fstate(9, 10, 11, 12)
        rng_up, rng_c = _fstate(13, 14, 15, 16)
        pnk_up, pnk_c = _fstate(17, 18, 19, 20)
        thumb_out = (
            _joint_cos(pts[1], pts[2], pts[3]) >= 0.64
            and _dist2d(pts[17], pts[4]) > _dist2d(pts[17], pts[3]) * 1.08
            and _dist2d(pts[5], pts[4]) > palm_size * 0.50
        )

        raw_pose = "other"
        if idx_up and mid_up and rng_up and pnk_up and thumb_out:
            raw_pose = "open_palm"
        elif idx_up and mid_up and rng_up and pnk_c:
            raw_pose = "three_fingers"
        elif idx_up and mid_up and rng_c and pnk_c:
            raw_pose = "two_fingers"
        elif idx_c and mid_c and rng_c and pnk_c:
            if thumb_out:
                dy_t = pts[4][1] - pts[2][1]
                if dy_t < -palm_size * 0.44:
                    raw_pose = "thumb_up"
                elif dy_t > palm_size * 0.40:
                    raw_pose = "thumb_down"
                else:
                    raw_pose = "fist"
            else:
                raw_pose = "fist"

        self._pose_window.append(raw_pose)
        top_pose, top_cnt = Counter(self._pose_window).most_common(1)[0]
        if top_cnt >= 3 or self._stable_pose == "none":
            self._stable_pose = top_pose

        return HandGestureObservation(
            detected=True,
            pose=self._stable_pose,
            palm_cx=palm_cx,
            palm_cy=palm_cy,
            cursor_y=cursor_y,
        )


class SmartGestureController:
    """Translates basic hand poses & eye winks into Windows Slide/Media/Scroll actions."""

    def __init__(
        self,
        config: FaceLockConfig,
        win_input: WinBasicInput | None = None,
        on_action: Callable[[str, str, str], None] | None = None,
    ) -> None:
        self.config = config
        self.win_input = win_input or WinBasicInput(dry_run=False)
        self.on_action = on_action

        self._swipe_hist: deque[tuple[float, float, float]] = deque(maxlen=14)
        self._last_swipe_ts = -10.0

        self._palm_start: float | None = None
        self._palm_anchor: tuple[float, float] | None = None
        self._palm_fired = False
        self._last_media_ts = -10.0

        self._thumb_kind = ""
        self._thumb_start: float | None = None
        self._last_thumb_ts = -10.0

        self._scroll_start: float | None = None
        self._scroll_anchor_y: float | None = None

    def reset(self) -> None:
        self._swipe_hist.clear()
        self._palm_start = None
        self._palm_anchor = None
        self._palm_fired = False
        self._thumb_kind = ""
        self._thumb_start = None
        self._scroll_start = None
        self._scroll_anchor_y = None

    def _emit(self, key: str, title: str, subtitle: str) -> None:
        if self.on_action:
            self.on_action(key, title, subtitle)

    def handle_eye_wink(self, wink_event: str) -> None:
        """Execute optional eye-wink slide navigation when enabled."""
        if not self.config.eye_analytics_enabled or not self.config.eye_wink_slide_enabled:
            return
        if wink_event == "prev_slide":
            self.win_input.tap_key(VK_LEFT)
            self._emit("eye_wink_left", "Slide trước (←)", "Nháy mắt trái")
        elif wink_event == "next_slide":
            self.win_input.tap_key(VK_RIGHT)
            self._emit("eye_wink_right", "Slide tiếp (→)", "Nháy mắt phải")

    def process_hand(self, obs: HandGestureObservation | None, now: float | None = None) -> str:
        """Process one hand frame; returns triggered action key or empty string."""
        if not self.config.hand_gestures_enabled:
            self.reset()
            return ""
        if obs is None or not obs.detected:
            self._swipe_hist.clear()
            self._palm_start = None
            self._palm_anchor = None
            self._palm_fired = False
            self._thumb_kind = ""
            self._thumb_start = None
            self._scroll_start = None
            self._scroll_anchor_y = None
            return ""

        t = time.monotonic() if now is None else float(now)

        # 1) Air-Swipe Left / Right -> Slide Prev / Next (open_palm OR three_fingers)
        if self.config.gesture_slide_swipe_enabled and obs.pose in ("open_palm", "three_fingers"):
            self._swipe_hist.append((t, obs.palm_cx, obs.palm_cy))
            while self._swipe_hist and (t - self._swipe_hist[0][0]) > 0.48:
                self._swipe_hist.popleft()

            thresh = max(0.11, min(0.35, float(self.config.gesture_swipe_threshold)))
            if len(self._swipe_hist) >= 4 and (t - self._last_swipe_ts) >= 0.70:
                t0, x0, y0 = self._swipe_hist[0]
                t1, x1, y1 = self._swipe_hist[-1]
                dt = t1 - t0
                dx = x1 - x0
                dy = y1 - y0
                if 0.06 <= dt <= 0.46 and abs(dx) >= thresh and abs(dx) >= abs(dy) * 1.65:
                    self._swipe_hist.clear()
                    self._last_swipe_ts = t
                    self._palm_start = None
                    self._palm_anchor = None
                    self._palm_fired = False
                    go_right = (dx > 0) if not self.config.gesture_slide_invert else (dx < 0)
                    if go_right:
                        self.win_input.tap_key(VK_RIGHT)
                        self._emit("slide_next", "Slide tiếp (→)", "Vuốt tay sang phải")
                        return "slide_next"
                    self.win_input.tap_key(VK_LEFT)
                    self._emit("slide_prev", "Slide trước (←)", "Vuốt tay sang trái")
                    return "slide_prev"
        else:
            self._swipe_hist.clear()

        # 2) Basic Media Control: Steady Open Palm Hold -> Play/Pause; Thumb Up/Down -> Volume
        if self.config.gesture_media_enabled:
            if obs.pose == "open_palm":
                pos = (obs.palm_cx, obs.palm_cy)
                moved = (
                    self._palm_anchor is not None
                    and math.hypot(pos[0] - self._palm_anchor[0], pos[1] - self._palm_anchor[1]) > 0.045
                )
                if self._palm_start is None or moved:
                    self._palm_start = t
                    self._palm_anchor = pos
                    self._palm_fired = False
                elif (
                    not self._palm_fired
                    and (t - self._palm_start) >= 0.72
                    and (t - self._last_media_ts) >= 1.1
                ):
                    self._palm_fired = True
                    self._last_media_ts = t
                    self.win_input.tap_key(VK_MEDIA_PLAY_PAUSE)
                    self._emit("media_play_pause", "Phát / Tạm dừng", "Xòe bàn tay giữ")
                    return "media_play_pause"
            else:
                self._palm_start = None
                self._palm_anchor = None
                self._palm_fired = False

            if obs.pose in ("thumb_up", "thumb_down"):
                if self._thumb_kind != obs.pose:
                    self._thumb_kind = obs.pose
                    self._thumb_start = t
                elif self._thumb_start is not None and (t - self._thumb_start) >= 0.42:
                    if (t - self._last_thumb_ts) >= 0.45:
                        self._last_thumb_ts = t
                        if obs.pose == "thumb_up":
                            self.win_input.tap_key(VK_VOLUME_UP)
                            self._emit("volume_up", "Tăng âm lượng", "Ngón cái hướng lên")
                            return "volume_up"
                        self.win_input.tap_key(VK_VOLUME_DOWN)
                        self._emit("volume_down", "Giảm âm lượng", "Ngón cái hướng xuống")
                        return "volume_down"
            else:
                self._thumb_kind = ""
                self._thumb_start = None
        else:
            self._palm_start = None
            self._thumb_start = None

        # 3) Basic 2-Finger Vertical Scroll (Index + Middle up)
        if self.config.gesture_scroll_enabled and obs.pose == "two_fingers":
            if self._scroll_start is None:
                self._scroll_start = t
                self._scroll_anchor_y = obs.cursor_y
                return ""
            if (t - self._scroll_start) < 0.16:
                self._scroll_anchor_y = obs.cursor_y
                return ""
            if self._scroll_anchor_y is not None:
                dy = obs.cursor_y - self._scroll_anchor_y
                if abs(dy) > 0.012:
                    notches = -dy * 22.0
                    self._scroll_anchor_y = obs.cursor_y
                    self.win_input.scroll(notches)
                    return "scroll_up" if notches > 0 else "scroll_down"
        else:
            self._scroll_start = None
            self._scroll_anchor_y = None

        return ""
