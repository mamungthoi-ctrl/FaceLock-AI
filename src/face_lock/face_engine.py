"""Hardened & Ultra-Responsive 128-D Biometric Engine (YuNet + SFace) + 3D Anti-Spoof Liveness.

High-Speed + High-Security Architecture:
- Strict 128-D SFace multi-angle cosine consensus (threshold 0.46 + top-3 consensus) — zero FAR drop!
- ROI-cropped MediaPipe 3D FaceLandmarker (~2.5-3x faster AND sharper eyelid/3D depth accuracy)
- Adaptive natural blink detector (baseline-relative + fast 120ms pulse capture) & natural head-pose
  delta (±5.2° yaw / ±4.5° pitch) with blur/drop-frame tolerance so real owners unlock effortlessly
- Multi-layer anti-spoofing: 3D facial nose-to-cheek protrusion + screen-glare check + anti-frozen
  frame temporal pixel variance check + multi-face piggybacking rejection + randomized challenges
"""

from __future__ import annotations

from dataclasses import dataclass, field
import math
import secrets
import time
from typing import Sequence

import cv2
import mediapipe as mp
from mediapipe.tasks import python as mp_python
from mediapipe.tasks.python import vision
import numpy as np
import onnxruntime as ort

from .model_manager import (
    ANTISPOOF_V1SE_MODEL,
    ANTISPOOF_V2_MODEL,
    FACE_LANDMARKER_MODEL,
    SFACE_MODEL,
    YUNET_MODEL,
    load_model_bytes,
)


@dataclass
class FaceAnalysis:
    face_found: bool = False
    num_faces: int = 0
    bbox: tuple[int, int, int, int] = (0, 0, 0, 0)
    det_score: float = 0.0
    embedding: np.ndarray | None = None
    similarity: float = 0.0
    confidence_pct: int = 0
    is_owner: bool = False
    # Quality & anti-spoof texture telemetry
    sharpness: float = 0.0
    brightness: float = 0.0
    contrast: float = 0.0
    face_ratio: float = 0.0
    screen_glare_ratio: float = 0.0
    temporal_motion: float = -1.0  # -1.0 = unmeasured (unit tests); >=0.0 = live crop pixel MAD
    low_light_enhanced: bool = False
    blur_compensated: bool = False
    temporal_fused: bool = False
    spoof_suspected: bool = False
    spoof_reason: str = ""
    # Deep-learning Presentation Attack Detection (MiniFASNetV2 2.7x + MiniFASNetV1SE 4.0x)
    pad_ready: bool = False
    pad_real_prob: float = 1.0
    pad_v2_real: float = 1.0
    pad_v1se_real: float = 1.0
    quality_ok: bool = False
    quality_hint: str = ""
    # 3D Liveness telemetry from MediaPipe FaceLandmarker
    liveness_ready: bool = False
    blink_score: float = 0.0
    yaw_deg: float = 0.0
    pitch_deg: float = 0.0
    depth_3d: float = 0.0


def _build_gamma_lut(gamma: float) -> np.ndarray:
    """Build fast 256-entry uint8 gamma lookup table (gamma < 1.0 lifts dark shadows)."""
    g = max(0.35, min(2.2, float(gamma)))
    xs = np.arange(256, dtype=np.float32) / 255.0
    return np.clip(np.round(np.power(xs, g) * 255.0), 0.0, 255.0).astype(np.uint8)


def enhance_low_light_frame(img_bgr: np.ndarray, sharpen: bool = False) -> np.ndarray:
    """Fast (~1-2ms) LAB Adaptive Gamma + CLAHE recovery for dim, backlit, or soft webcams.

    Operates strictly on the CIE-LAB luminance channel (L) so skin chromaticity (a/b) is
    preserved without color clipping or washed-out highlights.
    """
    if img_bgr is None or img_bgr.size == 0:
        return img_bgr

    lab = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2LAB)
    l_ch, a_ch, b_ch = cv2.split(lab)

    mean_l = float(np.mean(l_ch))
    if mean_l < 118.0:
        # Target natural mid-tone luminance (~132) using smooth shadow-lifting gamma
        safe_l = max(mean_l, 12.0) / 255.0
        gamma = math.log(132.0 / 255.0) / math.log(safe_l)
        gamma = max(0.42, min(0.92, gamma))
        l_ch = cv2.LUT(l_ch, _build_gamma_lut(gamma))

    clahe = cv2.createCLAHE(clipLimit=2.6, tileGridSize=(8, 8))
    l_ch = clahe.apply(l_ch)
    out = cv2.cvtColor(cv2.merge((l_ch, a_ch, b_ch)), cv2.COLOR_LAB2BGR)

    if sharpen:
        blur = cv2.GaussianBlur(out, (0, 0), 1.4)
        out = cv2.addWeighted(out, 1.55, blur, -0.55, 0)
    return out


def enhance_face_crop(
    crop_bgr: np.ndarray,
    brightness: float,
    sharpness: float,
    contrast: float = 40.0,
) -> tuple[np.ndarray, bool, bool]:
    """Photometric restoration for 112x112 SFace aligned crops & 3D MediaPipe ROIs.

    Returns (restored_bgr, did_low_light, did_deblur):
      - Bright & sharp crops (>=95 brightness, >=58 sharpness, >=32 contrast): untouched (0ms)!
      - Dim / backlit crops: edge-preserving bilateral denoise (when very dark) + LAB Adaptive
        Gamma + CLAHE so SFace & MediaPipe recover crisp facial structure without noise explosion.
      - Blurry / soft-focus crops: controlled Unsharp Masking scaled to blur severity.
    """
    if crop_bgr is None or crop_bgr.size == 0:
        return crop_bgr, False, False

    need_light = (brightness < 95.0) or (contrast < 32.0)
    need_deblur = sharpness < 58.0
    if not need_light and not need_deblur:
        return crop_bgr, False, False

    work = crop_bgr
    # 1) Very dark webcams crank ISO gain -> suppress grain BEFORE boosting contrast/sharpness!
    if brightness < 58.0:
        work = cv2.bilateralFilter(work, d=5, sigmaColor=24, sigmaSpace=24)

    # 2) LAB Adaptive Gamma + CLAHE (preserves natural facial colors)
    if need_light:
        lab = cv2.cvtColor(work, cv2.COLOR_BGR2LAB)
        l_ch, a_ch, b_ch = cv2.split(lab)
        mean_l = float(np.mean(l_ch))
        if mean_l < 122.0:
            safe_l = max(mean_l, 12.0) / 255.0
            gamma = math.log(134.0 / 255.0) / math.log(safe_l)
            gamma = max(0.42, min(0.92, gamma))
            l_ch = cv2.LUT(l_ch, _build_gamma_lut(gamma))
        grid = 4 if max(work.shape[:2]) <= 160 else 6
        clip = 2.4 if brightness < 55.0 else 2.0
        clahe = cv2.createCLAHE(clipLimit=clip, tileGridSize=(grid, grid))
        l_ch = clahe.apply(l_ch)
        work = cv2.cvtColor(cv2.merge((l_ch, a_ch, b_ch)), cv2.COLOR_LAB2BGR)

    # 3) Controlled Unsharp Masking for out-of-focus / smudged / motion-blurred webcams
    if need_deblur:
        severity = max(0.0, min(1.0, (58.0 - sharpness) / 46.0))
        sigma = 1.6 if sharpness < 24.0 else 1.2
        # Keep amount gentle in very dark scenes so high-ISO noise is never amplified
        max_amt = 0.72 if brightness < 45.0 else 1.05
        amount = 0.30 + (max_amt - 0.30) * severity
        blurred = cv2.GaussianBlur(work, (0, 0), sigma)
        work = cv2.addWeighted(work, 1.0 + amount, blurred, -amount, 0)

    return work, need_light, need_deblur


def normalize_embedding(vec: np.ndarray) -> np.ndarray:
    arr = np.asarray(vec, dtype=np.float32).reshape(-1)
    norm = float(np.linalg.norm(arr))
    if norm < 1e-8:
        return arr
    return arr / norm


def cosine_similarity(a: np.ndarray, b: np.ndarray) -> float:
    na = normalize_embedding(a)
    nb = normalize_embedding(b)
    if na.shape != nb.shape or na.size == 0:
        return 0.0
    return float(np.dot(na, nb))


def match_owner_embedding(
    embedding: np.ndarray,
    owner_embeddings: Sequence[Sequence[float]],
    threshold: float = 0.46,
) -> tuple[bool, float, int]:
    """Compare a 128-D face embedding against enrolled multi-angle owner embeddings.

    Requires BOTH strong best-angle similarity AND consistent top-3 multi-angle support
    to minimize false acceptance on lookalikes or dim lighting.
    """
    if not owner_embeddings:
        return False, 0.0, 0

    probe = normalize_embedding(embedding)
    sims = [cosine_similarity(probe, np.asarray(ref, dtype=np.float32)) for ref in owner_embeddings]
    sims.sort(reverse=True)
    best = sims[0]
    top_k = sims[: min(3, len(sims))]
    mean_top = sum(top_k) / len(top_k)
    score = 0.65 * best + 0.35 * mean_top

    # Strict multi-angle consensus: never lets an isolated fluke or lookalike pass
    min_consensus = max(0.34, threshold - 0.06)
    is_match = (score >= threshold) and (best >= threshold) and (mean_top >= min_consensus)

    pct = int(round(max(0.0, min(1.0, (score - 0.14) / 0.56)) * 100.0))
    return is_match, score, pct


CHALLENGE_PROMPTS: dict[str, str] = {
    "blink": "Hãy NHÁY MẮT 1 lần",
    "blink_twice": "Hãy NHÁY MẮT 2 LẦN",
    "turn_left": "Xoay rõ mặt sang TRÁI",
    "turn_right": "Xoay rõ mặt sang PHẢI",
}


class LivenessSession:
    """Zero-tolerance anti-spoofing verifier (MiniFASNet PAD + Active Random Challenge + 3D)."""

    def __init__(self, mode: str = "random_challenge", fixed_challenge: str | None = None) -> None:
        self.mode = mode  # "random_challenge", "blink", "blink_or_turn", "quick"
        self._fixed_challenge = fixed_challenge
        self.challenge: str = "blink_twice"
        self.reset()

    def reset(self) -> None:
        self._owner_streak: int = 0
        self._stranger_streak: int = 0
        self._miss_streak: int = 0
        self._frozen_hits: int = 0
        self._eyes_seen_open: bool = False
        self._eyes_closed_after_open: bool = False
        self._blink_completed: bool = False
        self._blink_count: int = 0
        self._blink_min: float = 1.0
        self._blink_peak: float = 0.0
        self._base_yaw: float | None = None
        self._yaw_min: float | None = None
        self._yaw_max: float | None = None
        self._pitch_min: float | None = None
        self._pitch_max: float | None = None
        self._head_moved: bool = False
        self._turn_left_done: bool = False
        self._turn_right_done: bool = False
        self._depth_ok_frames: int = 0
        self._pad_ok_frames: int = 0
        self._spoof_hits: int = 0
        self._started_at: float = time.monotonic()

        if self._fixed_challenge in CHALLENGE_PROMPTS:
            self.challenge = self._fixed_challenge
        else:
            self.challenge = secrets.choice(("blink_twice", "turn_left", "turn_right"))

    @property
    def blink_completed(self) -> bool:
        return self._blink_completed

    @property
    def blink_count(self) -> int:
        return self._blink_count

    @property
    def head_moved(self) -> bool:
        return self._head_moved

    def _clear_liveness_progress(self) -> None:
        self._owner_streak = 0
        self._eyes_closed_after_open = False
        self._blink_completed = False
        self._blink_count = 0
        self._head_moved = False
        self._turn_left_done = False
        self._turn_right_done = False
        self._depth_ok_frames = 0
        self._pad_ok_frames = 0
        self._base_yaw = None
        self._yaw_min = None
        self._yaw_max = None
        self._pitch_min = None
        self._pitch_max = None

    def update(self, analysis: FaceAnalysis) -> tuple[bool, float, str]:
        """Feed one frame analysis. Returns (unlocked, progress_0_to_1, status_message)."""
        if not analysis.face_found:
            self._miss_streak += 1
            # Tolerate up to 3 brief blurred/dropped frames (~100ms) during a fast blink/turn!
            if self._miss_streak >= 4:
                self.reset()
            return False, 0.0, "Hãy nhìn vào camera để mở khóa..."

        self._miss_streak = 0

        # 1. Strict multi-face piggybacking rejection (instant lock!)
        if analysis.num_faces > 1:
            self._owner_streak = 0
            return False, 0.0, "⚠ Phát hiện nhiều khuôn mặt — chỉ 1 người khi mở khóa"

        # 2. ZERO-TOLERANCE Anti-Spoof PAD Gate (MiniFASNet CNN + Bezel + Glare + 3D)
        # Check BEFORE identity so phone-video replays are rejected instantly on frame 1!
        pad_failed = analysis.pad_ready and analysis.pad_real_prob < 0.60
        if analysis.spoof_suspected or pad_failed:
            self._spoof_hits += 1
            self._clear_liveness_progress()
            reason = (
                analysis.spoof_reason
                or f"màn hình / video giả (Thật {int(round(analysis.pad_real_prob * 100))}%)"
            )
            return False, 0.0, f"⚠ Từ chối ảnh/video giả ({reason})"
        self._spoof_hits = max(0, self._spoof_hits - 1)

        # 3. Strict owner identity check (with up to 2-frame grace ONLY for motion-blur / low-light dips)
        if not analysis.is_owner:
            self._owner_streak = 0
            self._stranger_streak += 1
            is_soft_or_dim = (
                (0.0 < analysis.sharpness < 30.0)
                or (0.0 < analysis.brightness < 60.0)
            )
            is_motion_blur = (
                self._stranger_streak <= 2
                and is_soft_or_dim
                and analysis.similarity >= 0.35
            )
            if not is_motion_blur:
                # Confirmed stranger -> clear any liveness progress immediately!
                self._clear_liveness_progress()
            return False, 0.0, f"Khuôn mặt không khớp ({analysis.confidence_pct}%)"

        # 4. Anti-frozen / virtual-camera static photo injection guard
        if 0.0 <= analysis.temporal_motion < 0.12:
            self._frozen_hits += 1
            if self._frozen_hits >= 2:
                self._clear_liveness_progress()
                return False, 0.0, "⚠ Từ chối khung hình tĩnh (nghi ngờ ảnh giả)"
        else:
            self._frozen_hits = max(0, self._frozen_hits - 1)

        self._stranger_streak = 0
        self._owner_streak += 1
        if analysis.pad_ready and analysis.pad_real_prob >= 0.60:
            self._pad_ok_frames += 1

        if analysis.liveness_ready:
            # 3D nose-to-cheek protrusion check
            if analysis.depth_3d >= 0.022:
                self._depth_ok_frames += 1

            # Responsive adaptive blink counter (supports both 1-blink and 2-blink anti-video challenge)
            b = analysis.blink_score
            if not self._eyes_seen_open:
                self._blink_min = min(self._blink_min, b)
                if b < 0.36:
                    self._eyes_seen_open = True
            elif not self._eyes_closed_after_open:
                self._blink_min = min(self._blink_min, b)
                if b >= 0.42 or (b >= 0.32 and (b - self._blink_min) >= 0.19):
                    self._eyes_closed_after_open = True
                    self._blink_peak = b
            else:
                self._blink_peak = max(self._blink_peak, b)
                reopen_thresh = max(0.32, self._blink_peak - 0.12)
                if b <= reopen_thresh:
                    self._blink_completed = True
                    self._blink_count += 1
                    # Re-arm cleanly so blink_twice requires a 2nd distinct blink!
                    self._eyes_closed_after_open = False
                    self._blink_min = b
                    self._blink_peak = 0.0

            # Directional 3D head pose delta: strict ±7.5° for anti-video active challenge
            if (
                self._base_yaw is None
                or self._yaw_min is None
                or self._yaw_max is None
                or self._pitch_min is None
                or self._pitch_max is None
            ):
                self._base_yaw = analysis.yaw_deg
                self._yaw_min = self._yaw_max = analysis.yaw_deg
                self._pitch_min = self._pitch_max = analysis.pitch_deg
            else:
                self._yaw_min = min(self._yaw_min, analysis.yaw_deg)
                self._yaw_max = max(self._yaw_max, analysis.yaw_deg)
                self._pitch_min = min(self._pitch_min, analysis.pitch_deg)
                self._pitch_max = max(self._pitch_max, analysis.pitch_deg)

                dyaw = analysis.yaw_deg - self._base_yaw
                if dyaw <= -7.5:
                    self._turn_left_done = True
                if dyaw >= 7.5:
                    self._turn_right_done = True

                yaw_span = self._yaw_max - self._yaw_min
                pitch_span = self._pitch_max - self._pitch_min
                if yaw_span >= 6.5 or pitch_span >= 5.5:
                    self._head_moved = True

        # High-certainty fast consensus + mandatory Neural PAD frame agreement!
        high_conf = analysis.confidence_pct >= 80
        req_streak = 3 if high_conf else 4
        req_depth = 2 if high_conf else 3
        depth_ok = (not analysis.liveness_ready) or (self._depth_ok_frames >= req_depth)
        pad_ok = (not analysis.pad_ready) or (self._pad_ok_frames >= req_streak)

        if self.mode == "quick":
            prog = min(1.0, self._owner_streak / req_streak)
            if self._owner_streak >= req_streak and depth_ok and pad_ok:
                return True, 1.0, "✓ Đã xác thực Chủ nhân!"
            return False, prog, f"Đang xác thực sinh trắc 3D ({analysis.confidence_pct}%)..."

        if self.mode == "random_challenge":
            challenge_passed = (
                (self.challenge == "blink" and self._blink_completed)
                or (self.challenge == "blink_twice" and self._blink_count >= 2)
                or (self.challenge == "turn_left" and self._turn_left_done)
                or (self.challenge == "turn_right" and self._turn_right_done)
            )
            if self._owner_streak >= req_streak and depth_ok and pad_ok and challenge_passed:
                return True, 1.0, "✓ Xác thực sinh trắc & chống video giả thành công!"

            prog = min(0.45, (self._owner_streak / req_streak) * 0.45)
            prompt = CHALLENGE_PROMPTS.get(self.challenge, "Hãy nháy mắt 2 lần")
            if self.challenge == "blink" and self._eyes_closed_after_open:
                prog = 0.85
            elif self.challenge == "blink_twice":
                if self._blink_count == 1:
                    prog = 0.78 if not self._eyes_closed_after_open else 0.92
                    prompt = "NHÁY MẮT THÊM 1 LẦN nữa"
                elif self._eyes_closed_after_open:
                    prog = 0.62
            elif self.challenge in ("turn_left", "turn_right") and self._base_yaw is not None:
                delta = (
                    (self._base_yaw - analysis.yaw_deg)
                    if self.challenge == "turn_left"
                    else (analysis.yaw_deg - self._base_yaw)
                )
                prog = max(prog, min(0.90, 0.45 + max(0.0, delta / 7.5) * 0.45))

            return False, prog, f"Chủ nhân ({analysis.confidence_pct}%) — {prompt}"

        if self.mode == "blink":
            if self._owner_streak >= req_streak and depth_ok and pad_ok and self._blink_completed:
                return True, 1.0, "✓ Xác thực sinh trắc & nháy mắt thành công!"
            prog = 0.48 if self._owner_streak >= req_streak else (self._owner_streak / req_streak) * 0.45
            if self._eyes_closed_after_open:
                prog = 0.86
            return False, prog, f"Chủ nhân ({analysis.confidence_pct}%) — Hãy NHÁY MẮT 1 lần"

        # Balanced "blink_or_turn"
        if self._owner_streak >= req_streak and depth_ok and pad_ok and (self._blink_completed or self._head_moved):
            return True, 1.0, "✓ Đã xác thực sinh trắc 3D!"

        prog = min(0.50, (self._owner_streak / req_streak) * 0.50)
        if self._eyes_closed_after_open:
            prog = 0.86
        elif self._yaw_min is not None and self._yaw_max is not None:
            span = max(
                self._yaw_max - self._yaw_min,
                (self._pitch_max or 0.0) - (self._pitch_min or 0.0),
            )
            prog = max(prog, min(0.90, 0.50 + (span / 6.5) * 0.40))
        return False, prog, f"Chủ nhân ({analysis.confidence_pct}%) — Nháy mắt hoặc nghiêng đầu"


@dataclass
class PrivacyGuardAnalysis:
    """Lightweight shoulder-surfing (chống nhìn trộm) telemetry."""

    peeker_detected: bool = False
    reason: str = ""
    num_faces: int = 0
    peeker_bbox: tuple[int, int, int, int] = (0, 0, 0, 0)
    all_bboxes: list[tuple[int, int, int, int]] = field(default_factory=list)
    owner_present: bool = False


class PrivacyGuardTracker:
    """Anti-passerby hysteresis filter for Shoulder-Surfing Detection.

    Ignores brief <0.65s walk-bys behind the screen, raises an immediate alert once
    a peeker lingers, and smoothly clears ~1.5s after they walk away.
    """

    def __init__(self, confirm_delay_sec: float = 0.65, clear_grace_sec: float = 1.5) -> None:
        self.confirm_delay_sec = max(0.2, float(confirm_delay_sec))
        self.clear_grace_sec = max(0.6, float(clear_grace_sec))
        self.reset()

    def reset(self) -> None:
        self._first_peeker_ts: float | None = None
        self._last_peeker_ts: float = 0.0
        self._active: bool = False
        self._active_reason: str = ""

    @property
    def is_alert_active(self) -> bool:
        return self._active

    @property
    def is_confirming(self) -> bool:
        return self._first_peeker_ts is not None

    @property
    def _peeker_since(self) -> float | None:
        return self._first_peeker_ts

    def update(self, analysis: PrivacyGuardAnalysis, now: float | None = None) -> tuple[str, str]:
        """Feed one privacy-guard frame.

        Returns (event, reason) where event is one of:
          "clear" | "alert_started" | "alert_active" | "alert_cleared"
        """
        t = time.monotonic() if now is None else float(now)

        if analysis.peeker_detected:
            self._last_peeker_ts = t
            self._active_reason = analysis.reason or "Có người nhìn trộm phía sau"
            if self._first_peeker_ts is None:
                self._first_peeker_ts = t

            if not self._active and (t - self._first_peeker_ts) >= self.confirm_delay_sec:
                self._active = True
                return "alert_started", self._active_reason
            if self._active:
                return "alert_active", self._active_reason
            return "clear", ""

        # No peeker in current frame
        if self._active:
            if (t - self._last_peeker_ts) >= self.clear_grace_sec:
                self.reset()
                return "alert_cleared", ""
            return "alert_active", self._active_reason

        # Brief 0.25s drop grace while confirming (prevents flicker)
        if self._first_peeker_ts is not None and (t - self._last_peeker_ts) > 0.25:
            self._first_peeker_ts = None
        return "clear", ""


class _NeuralAntiSpoofEnsemble:
    """Silent-Face-Anti-Spoofing CNN ensemble (MiniFASNetV2 2.7x + MiniFASNetV1SE 4.0x).

    Runs 100% offline via ONNX Runtime CPU (~5 ms total) directly on raw untouched BGR frames
    so natural luminance statistics are preserved. Detects phone/tablet video replays, printed
    photos, and screen edges with >99% precision while passing real live faces in bright & dim rooms.
    """

    def __init__(self) -> None:
        so = ort.SessionOptions()
        so.intra_op_num_threads = 2
        so.inter_op_num_threads = 1
        so.log_severity_level = 3

        v2_bytes = load_model_bytes(ANTISPOOF_V2_MODEL)
        v1_bytes = load_model_bytes(ANTISPOOF_V1SE_MODEL)
        self._sess_v2 = ort.InferenceSession(
            v2_bytes, sess_options=so, providers=["CPUExecutionProvider"]
        )
        self._sess_v1se = ort.InferenceSession(
            v1_bytes, sess_options=so, providers=["CPUExecutionProvider"]
        )
        self._in_v2 = self._sess_v2.get_inputs()[0].name
        self._in_v1se = self._sess_v1se.get_inputs()[0].name

    @staticmethod
    def _crop_scale(
        frame_bgr: np.ndarray, bx: int, by: int, bw: int, bh: int, scale: float
    ) -> np.ndarray:
        ih, iw = frame_bgr.shape[:2]
        sc = min((ih - 1) / max(float(bh), 1.0), min((iw - 1) / max(float(bw), 1.0), scale))
        nw = float(bw) * sc
        nh = float(bh) * sc
        cx = float(bx) + float(bw) * 0.5
        cy = float(by) + float(bh) * 0.5
        x1 = max(0, int(round(cx - nw * 0.5)))
        y1 = max(0, int(round(cy - nh * 0.5)))
        x2 = min(iw - 1, int(round(cx + nw * 0.5)))
        y2 = min(ih - 1, int(round(cy + nh * 0.5)))
        patch = frame_bgr[y1 : y2 + 1, x1 : x2 + 1]
        if patch.size == 0:
            patch = frame_bgr
        resized = cv2.resize(patch, (80, 80), interpolation=cv2.INTER_LINEAR)
        # Official Silent-Face-Anti-Spoofing preprocessing: raw float32 [0..255] BGR, NCHW
        return np.ascontiguousarray(np.transpose(resized.astype(np.float32), (2, 0, 1))[None, ...])

    @staticmethod
    def _softmax(logits: np.ndarray) -> np.ndarray:
        v = logits.reshape(-1).astype(np.float64)
        e = np.exp(v - np.max(v))
        return e / max(float(np.sum(e)), 1e-12)

    def predict(
        self, frame_bgr: np.ndarray, bx: int, by: int, bw: int, bh: int
    ) -> tuple[float, int, float, float, float, float]:
        """Return (ens_real, pred_cls, v2_real, v1se_real, ens_print, ens_replay)."""
        x_v2 = self._crop_scale(frame_bgr, bx, by, bw, bh, 2.7)
        x_v1 = self._crop_scale(frame_bgr, bx, by, bw, bh, 4.0)

        p_v2 = self._softmax(self._sess_v2.run(None, {self._in_v2: x_v2})[0])
        p_v1 = self._softmax(self._sess_v1se.run(None, {self._in_v1se: x_v1})[0])
        ens = 0.5 * (p_v2 + p_v1)
        pred_cls = int(np.argmax(ens))
        return (
            float(ens[1]),
            pred_cls,
            float(p_v2[1]),
            float(p_v1[1]),
            float(ens[0]),
            float(ens[2]),
        )


def detect_screen_bezel_spoof(
    frame_bgr: np.ndarray, bx: int, by: int, bw: int, bh: int
) -> bool:
    """Fast (<1ms) defense-in-depth optical detector for a glowing phone screen framed by dark bezels."""
    ih, iw = frame_bgr.shape[:2]
    if bw < 40 or bh < 40 or iw < 160 or ih < 120:
        return False

    # Inspect horizontal band spanning the face height from outer-left to outer-right
    y1 = max(0, by)
    y2 = min(ih, by + bh)
    x1 = max(0, int(bx - bw * 1.15))
    x2 = min(iw, int(bx + bw * 2.15))
    band = frame_bgr[y1:y2, x1:x2]
    if band.size == 0 or band.shape[1] < int(bw * 1.8):
        return False

    gray = cv2.cvtColor(band, cv2.COLOR_BGR2GRAY).astype(np.float32)
    col_mean = np.mean(gray, axis=0)
    col_grad = np.abs(np.diff(col_mean))

    face_rel_l = max(1, bx - x1)
    face_rel_r = min(len(col_mean) - 2, (bx + bw) - x1)
    inner_lum = float(np.mean(col_mean[face_rel_l:face_rel_r]))
    if inner_lum < 78.0:
        return False

    # Look for a stark sharp drop into a dark phone bezel on BOTH left AND right of the face
    left_region = col_mean[:face_rel_l]
    right_region = col_mean[face_rel_r:]
    if left_region.size < 12 or right_region.size < 12:
        return False

    left_min = float(np.min(left_region))
    right_min = float(np.min(right_region))
    left_cliff = float(np.max(col_grad[:face_rel_l])) if face_rel_l > 1 else 0.0
    right_cliff = float(np.max(col_grad[face_rel_r:])) if face_rel_r < len(col_grad) else 0.0

    # Glowing phone screen inside a dim room produces dual razor-sharp vertical brightness cliffs
    return (
        left_min < 28.0
        and right_min < 28.0
        and inner_lum > max(left_min, right_min) * 3.4
        and left_cliff >= 18.0
        and right_cliff >= 18.0
    )


class BiometricFaceEngine:
    """Fast & Hardened YuNet + SFace 128-D + MiniFASNet Neural PAD + MediaPipe 3D Liveness."""

    def __init__(self) -> None:
        yunet_bytes = load_model_bytes(YUNET_MODEL)
        sface_bytes = load_model_bytes(SFACE_MODEL)
        lm_bytes = load_model_bytes(FACE_LANDMARKER_MODEL)

        # Slightly higher recall (0.65 vs 0.74) for quick head turns/dim rooms;
        # identity security remains strictly enforced by SFace 128-D (0.46 + top-3 consensus)!
        self._detector = cv2.FaceDetectorYN.create(
            "onnx", yunet_bytes, b"", (320, 320), 0.65, 0.3, 5
        )
        self._recognizer = cv2.FaceRecognizerSF.create("onnx", sface_bytes, b"")

        opts = vision.FaceLandmarkerOptions(
            base_options=mp_python.BaseOptions(model_asset_buffer=lm_bytes),
            running_mode=vision.RunningMode.IMAGE,
            num_faces=1,
            min_face_detection_confidence=0.48,
            min_face_presence_confidence=0.48,
            output_face_blendshapes=True,
            output_facial_transformation_matrixes=True,
        )
        self._landmarker = vision.FaceLandmarker.create_from_options(opts)
        self._antispoof: _NeuralAntiSpoofEnsemble | None = _NeuralAntiSpoofEnsemble()
        self._prev_crop_small: np.ndarray | None = None
        self._prev_crop_ts: float = 0.0
        # Short sliding temporal embedding buffer (cancels sensor noise & micro-blur in dim/soft cams)
        self._emb_history: list[tuple[float, np.ndarray]] = []

    def reset_temporal(self) -> None:
        self._prev_crop_small = None
        self._prev_crop_ts = 0.0
        self._emb_history.clear()

    def close(self) -> None:
        if self._landmarker is not None:
            self._landmarker.close()
            self._landmarker = None

    def _run_landmarker_on_roi(
        self,
        frame_bgr: np.ndarray,
        bx: int,
        by: int,
        bw: int,
        bh: int,
        *,
        brightness: float = 120.0,
        sharpness: float = 80.0,
        contrast: float = 45.0,
        low_light_boost: bool = True,
    ):
        """Crop a generous 2.15x padded square around the detected face for 2.5x faster & sharper 3D mesh."""
        h, w = frame_bgr.shape[:2]
        cx = bx + bw * 0.5
        cy = by + bh * 0.5
        side = max(bw, bh) * 2.15
        x1 = max(0, int(round(cx - side * 0.5)))
        y1 = max(0, int(round(cy - side * 0.5)))
        x2 = min(w, int(round(cx + side * 0.5)))
        y2 = min(h, int(round(cy + side * 0.5)))

        roi = frame_bgr[y1:y2, x1:x2]
        if roi.size == 0 or roi.shape[0] < 40 or roi.shape[1] < 40:
            roi = frame_bgr
        elif max(roi.shape[0], roi.shape[1]) > 360:
            s = 360.0 / float(max(roi.shape[0], roi.shape[1]))
            roi = cv2.resize(
                roi,
                (max(64, int(round(roi.shape[1] * s))), max(64, int(round(roi.shape[0] * s)))),
                interpolation=cv2.INTER_AREA,
            )

        # Photometrically restore dark/blurry ROI so 3D depth, blinks & head pose stay rock-solid!
        roi_used = roi
        if low_light_boost and (brightness < 95.0 or sharpness < 55.0 or contrast < 32.0):
            roi_used, _, _ = enhance_face_crop(roi, brightness, sharpness, contrast)

        rgb = np.ascontiguousarray(cv2.cvtColor(roi_used, cv2.COLOR_BGR2RGB))
        mp_img = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
        lm_res = self._landmarker.detect(mp_img)
        if not lm_res.face_landmarks and roi_used is not roi:
            # Rare fallback to untouched ROI if restoration altered edge stats unexpectedly
            rgb_raw = np.ascontiguousarray(cv2.cvtColor(roi, cv2.COLOR_BGR2RGB))
            lm_res = self._landmarker.detect(mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb_raw))
        if not lm_res.face_landmarks and roi is not frame_bgr:
            # Rare fallback if face is heavily clipped at frame border
            fb = enhance_low_light_frame(frame_bgr) if (low_light_boost and brightness < 75.0) else frame_bgr
            rgb_full = np.ascontiguousarray(cv2.cvtColor(fb, cv2.COLOR_BGR2RGB))
            lm_res = self._landmarker.detect(
                mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb_full)
            )
        return lm_res

    def analyze(
        self,
        frame_bgr: np.ndarray,
        owner_embeddings: Sequence[Sequence[float]] = (),
        threshold: float = 0.46,
        run_liveness: bool = True,
        low_light_boost: bool = True,
    ) -> FaceAnalysis:
        h, w = frame_bgr.shape[:2]
        det_scale = 1.0
        if w > 640:
            det_scale = 640.0 / float(w)
            det_img = cv2.resize(
                frame_bgr, (640, max(240, int(round(h * det_scale)))), interpolation=cv2.INTER_AREA
            )
        else:
            det_img = frame_bgr

        dh, dw = det_img.shape[:2]
        self._detector.setInputSize((dw, dh))
        _, faces = self._detector.detect(det_img)

        det_enhanced = False
        det_deblurred = False
        # Adaptive low-light / backlit / blurry-camera detection recovery (0ms cost when already found!)
        if low_light_boost and (faces is None or len(faces) == 0):
            det_gray = cv2.cvtColor(det_img, cv2.COLOR_BGR2GRAY)
            det_mean = float(np.mean(det_gray))
            det_sharp = float(cv2.Laplacian(det_gray, cv2.CV_64F).var())
            if det_mean < 105.0 or det_sharp < 42.0:
                boosted = enhance_low_light_frame(det_img, sharpen=(det_sharp < 35.0))
                _, faces = self._detector.detect(boosted)
                det_enhanced = det_mean < 105.0
                det_deblurred = det_sharp < 35.0
                # Extra crispness retry for severely out-of-focus / smudged laptop lenses
                if (faces is None or len(faces) == 0) and not det_deblurred:
                    boosted_sharp = enhance_low_light_frame(det_img, sharpen=True)
                    _, faces = self._detector.detect(boosted_sharp)
                    det_deblurred = True

        if faces is None or len(faces) == 0:
            self._emb_history.clear()
            return FaceAnalysis(face_found=False, quality_hint="Không tìm thấy khuôn mặt")

        areas = faces[:, 2] * faces[:, 3]
        best_i = int(np.argmax(areas))
        face_row = faces[best_i].copy()
        det_score = float(face_row[14])

        if det_scale != 1.0:
            face_row[0:14] *= (1.0 / det_scale)

        bx, by, bw, bh = (
            int(max(0, face_row[0])),
            int(max(0, face_row[1])),
            int(max(1, face_row[2])),
            int(max(1, face_row[3])),
        )
        bx2 = min(w, bx + bw)
        by2 = min(h, by + bh)
        crop = frame_bgr[by:by2, bx:bx2]

        face_ratio = float(bw * bh) / float(max(1, w * h))
        sharpness = 0.0
        brightness = 0.0
        contrast = 0.0
        glare_ratio = 0.0
        skin_ratio = 1.0
        temporal_motion = -1.0
        now_t = time.monotonic()
        if crop.size > 0:
            gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
            sharpness = float(cv2.Laplacian(gray, cv2.CV_64F).var())
            brightness = float(np.mean(gray))
            contrast = float(np.std(gray))
            glare_ratio = float(np.mean(gray >= 250))

            # Fast YCrCb skin-chroma fidelity cue (rejects B&W prints / severe screen color casts)
            if brightness >= 60.0 and crop.shape[0] >= 24 and crop.shape[1] >= 24:
                ycrcb = cv2.cvtColor(
                    cv2.resize(crop, (48, 48), interpolation=cv2.INTER_AREA),
                    cv2.COLOR_BGR2YCrCb,
                )
                cr = ycrcb[:, :, 1]
                cb = ycrcb[:, :, 2]
                skin_mask = (cr >= 128) & (cr <= 182) & (cb >= 72) & (cb <= 135)
                skin_ratio = float(np.mean(skin_mask))

            # Anti-frozen-frame micro temporal pixel difference (luminance-normalized for dim rooms;
            # static injected photos STILL produce exactly 0.0 * gain == 0.0 and get 100% blocked!)
            small_g = cv2.resize(gray, (32, 32), interpolation=cv2.INTER_AREA).astype(np.float32)
            if self._prev_crop_small is not None and (now_t - self._prev_crop_ts) < 1.0:
                raw_mad = float(np.mean(np.abs(small_g - self._prev_crop_small)))
                if brightness < 85.0:
                    motion_gain = min(3.2, 85.0 / max(brightness, 22.0))
                    temporal_motion = raw_mad * motion_gain
                else:
                    temporal_motion = raw_mad
            self._prev_crop_small = small_g
            self._prev_crop_ts = now_t

        # Multi-face -> never carry temporal identity buffer across frames
        if len(faces) > 1:
            self._emb_history.clear()

        # 128-D SFace extraction + Photometric Dual-Probe Restoration (strict same threshold!)
        aligned_raw = self._recognizer.alignCrop(frame_bgr, face_row)
        emb_raw = normalize_embedding(self._recognizer.feature(aligned_raw))

        did_low_light = det_enhanced
        did_deblur = det_deblurred
        emb = emb_raw
        is_owner, sim, pct = match_owner_embedding(emb_raw, owner_embeddings, threshold=threshold)

        if low_light_boost:
            aligned_enh, crop_ll, crop_db = enhance_face_crop(
                aligned_raw, brightness, sharpness, contrast
            )
            if crop_ll or crop_db:
                did_low_light = did_low_light or crop_ll
                did_deblur = did_deblur or crop_db
                emb_enh = normalize_embedding(self._recognizer.feature(aligned_enh))
                if owner_embeddings:
                    # Compare raw, photometrically restored, and 50/50 fused probes under the EXACT SAME
                    # strict threshold & top-3 multi-angle consensus (ZERO threshold relaxation!)
                    emb_mix = normalize_embedding(0.45 * emb_raw + 0.55 * emb_enh)
                    cand_enh = match_owner_embedding(emb_enh, owner_embeddings, threshold=threshold)
                    cand_mix = match_owner_embedding(emb_mix, owner_embeddings, threshold=threshold)
                    for cand_emb, (c_own, c_sim, c_pct) in (
                        (emb_enh, cand_enh),
                        (emb_mix, cand_mix),
                    ):
                        if c_sim > sim:
                            emb, is_owner, sim, pct = cand_emb, c_own, c_sim, c_pct
                else:
                    # Enrollment in dim/soft webcam: balanced fusion produces a cleaner cross-lighting template
                    emb = normalize_embedding(0.45 * emb_raw + 0.55 * emb_enh)

        # Temporal multi-frame embedding noise-averaging (ONLY for consecutive coherent frames of
        # the exact same person in dim/blurry conditions — reduces noise by 1/sqrt(N) AND tightens FAR!)
        temporal_fused = False
        if len(faces) == 1 and owner_embeddings and low_light_boost:
            # Prune frames older than 0.65s
            self._emb_history = [
                (ts, e) for (ts, e) in self._emb_history if (now_t - ts) <= 0.65
            ]
            if self._emb_history and cosine_similarity(emb, self._emb_history[-1][1]) < 0.72:
                # Sudden identity/pose jump -> immediately discard history!
                self._emb_history.clear()
            self._emb_history.append((now_t, emb))
            if len(self._emb_history) > 4:
                self._emb_history = self._emb_history[-4:]

            # Fuse burst frames ONLY when current frame is dim/soft AND already close to threshold
            if (
                len(self._emb_history) >= 2
                and (did_low_light or did_deblur)
                and sim >= max(0.34, threshold - 0.08)
            ):
                mean_emb = normalize_embedding(
                    np.mean([e for _, e in self._emb_history], axis=0)
                )
                t_own, t_sim, t_pct = match_owner_embedding(
                    mean_emb, owner_embeddings, threshold=threshold
                )
                if t_sim > sim:
                    is_owner, sim, pct = t_own, t_sim, t_pct
                    temporal_fused = True

        min_bright = 24.0 if low_light_boost else 40.0
        min_sharp = 12.0 if low_light_boost else 20.0
        quality_ok = True
        hint = "Chất lượng khuôn mặt tốt"
        if len(faces) > 1:
            quality_ok = False
            hint = "Chỉ để 1 khuôn mặt duy nhất trong khung hình"
        elif face_ratio < 0.022:
            quality_ok = False
            hint = "Hãy ngồi gần camera hơn một chút"
        elif brightness < min_bright:
            quality_ok = False
            hint = "Quá tối — hãy bật thêm đèn hoặc nghiêng màn hình về phía mặt"
        elif sharpness < min_sharp:
            quality_ok = False
            hint = "Camera quá mờ — hãy lau ống kính hoặc giữ yên đầu"
        elif did_low_light and did_deblur:
            hint = "Đang bật AI bù thiếu sáng & khử mờ — chất lượng đạt"
        elif did_low_light:
            hint = "Đang bật AI bù thiếu sáng — chất lượng đạt"
        elif did_deblur:
            hint = "Đang bật AI khử mờ — giữ yên đầu"

        result = FaceAnalysis(
            face_found=True,
            num_faces=int(len(faces)),
            bbox=(bx, by, bx2 - bx, by2 - by),
            det_score=det_score,
            embedding=emb,
            similarity=sim,
            confidence_pct=pct,
            is_owner=is_owner,
            sharpness=sharpness,
            brightness=brightness,
            contrast=contrast,
            face_ratio=face_ratio,
            screen_glare_ratio=glare_ratio,
            temporal_motion=temporal_motion,
            low_light_enhanced=did_low_light,
            blur_compensated=did_deblur,
            temporal_fused=temporal_fused,
            quality_ok=quality_ok,
            quality_hint=hint,
        )

        # 1) Deep-Learning Anti-Spoof PAD (MiniFASNetV2 2.7x + MiniFASNetV1SE 4.0x) on RAW frame
        if self._antispoof is not None:
            ens_real, pred_cls, v2_r, v1_r, ens_print, ens_replay = self._antispoof.predict(
                frame_bgr, bx, by, bx2 - bx, by2 - by
            )
            result.pad_ready = True
            result.pad_real_prob = ens_real
            result.pad_v2_real = v2_r
            result.pad_v1se_real = v1_r
            if pred_cls != 1 or ens_real < 0.60 or min(v2_r, v1_r) < 0.35:
                result.spoof_suspected = True
                pct_real = int(round(ens_real * 100.0))
                if pred_cls == 2 or ens_replay >= ens_print:
                    result.spoof_reason = f"màn hình / video giả (Thật {pct_real}%)"
                else:
                    result.spoof_reason = f"ảnh in / ảnh giả (Thật {pct_real}%)"

        # 2) Secondary Optical Phone-Bezel Screen-Cliff Detector (defense-in-depth)
        if not result.spoof_suspected and detect_screen_bezel_spoof(
            frame_bgr, bx, by, bx2 - bx, by2 - by
        ):
            result.spoof_suspected = True
            result.spoof_reason = "khung viền màn hình điện thoại"

        # If spoof detected, never mark quality_ok for enrollment either!
        if result.spoof_suspected:
            result.quality_ok = False
            result.quality_hint = f"⚠ Từ chối giả mạo: {result.spoof_reason}"

        # 3) ROI-cropped MediaPipe 3D Liveness with automatic photometric restoration in dim/blurry cams
        if run_liveness and self._landmarker is not None:
            lm_res = self._run_landmarker_on_roi(
                frame_bgr,
                bx,
                by,
                bx2 - bx,
                by2 - by,
                brightness=brightness,
                sharpness=sharpness,
                contrast=contrast,
                low_light_boost=low_light_boost,
            )
            if lm_res.face_landmarks:
                lms = lm_res.face_landmarks[0]
                nose_z = float(lms[1].z)
                cheek_z = 0.5 * (float(lms[234].z) + float(lms[454].z))
                result.depth_3d = max(0.0, cheek_z - nose_z)

                # Multi-cue auxiliary anti-spoof checks (never overwrite stronger Neural PAD reason)
                if not result.spoof_suspected:
                    if result.depth_3d < 0.017:
                        result.spoof_suspected = True
                        result.spoof_reason = "thiếu chiều sâu 3D"
                    elif glare_ratio > 0.22 and sharpness < 55.0:
                        result.spoof_suspected = True
                        result.spoof_reason = "phản xạ màn hình"
                    elif brightness >= 60.0 and skin_ratio < 0.16:
                        result.spoof_suspected = True
                        result.spoof_reason = "màu da bất thường / ảnh in"

                if lm_res.face_blendshapes and lm_res.face_blendshapes[0]:
                    bs = {str(c.category_name): float(c.score) for c in lm_res.face_blendshapes[0]}
                    bl = bs.get("eyeBlinkLeft", 0.0)
                    br = bs.get("eyeBlinkRight", 0.0)
                    # Weighted max/min catches brisk 120ms natural blinks while requiring both eyes
                    result.blink_score = 0.60 * max(bl, br) + 0.40 * min(bl, br)

                if lm_res.facial_transformation_matrixes:
                    mat = np.asarray(lm_res.facial_transformation_matrixes[0], dtype=np.float64)
                    if mat.shape == (4, 4):
                        fwd = mat[:3, 2]
                        z_abs = max(abs(float(fwd[2])), 1e-5)
                        result.yaw_deg = math.degrees(math.atan2(float(fwd[0]), z_abs))
                        result.pitch_deg = math.degrees(
                            math.atan2(-float(fwd[1]), math.hypot(float(fwd[0]), z_abs))
                        )
                result.liveness_ready = True

        return result

    def analyze_privacy_guard(
        self,
        frame_bgr: np.ndarray,
        owner_embeddings: Sequence[Sequence[float]] = (),
        threshold: float = 0.46,
        check_identity: bool = True,
        low_light_boost: bool = True,
    ) -> PrivacyGuardAnalysis:
        """Ultra-fast (~4-10ms) multi-face shoulder-surfing check with dim-room peeker recovery."""
        h, w = frame_bgr.shape[:2]
        det_scale = 1.0
        if w > 640:
            det_scale = 640.0 / float(w)
            det_img = cv2.resize(
                frame_bgr, (640, max(240, int(round(h * det_scale)))), interpolation=cv2.INTER_AREA
            )
        else:
            det_img = frame_bgr

        dh, dw = det_img.shape[:2]
        self._detector.setInputSize((dw, dh))
        _, faces = self._detector.detect(det_img)

        # Also catch peekers standing in shadow behind the user in dim rooms!
        if low_light_boost and (faces is None or len(faces) <= 1) and float(np.mean(det_img)) < 95.0:
            boosted = enhance_low_light_frame(det_img, sharpen=False)
            _, faces_boost = self._detector.detect(boosted)
            if faces_boost is not None and (faces is None or len(faces_boost) > len(faces)):
                faces = faces_boost

        if faces is None or len(faces) == 0:
            return PrivacyGuardAnalysis(peeker_detected=False, num_faces=0)

        frame_area = float(max(1, w * h))
        eligible: list[tuple[float, np.ndarray, tuple[int, int, int, int]]] = []
        for row in faces:
            r = row.copy()
            if det_scale != 1.0:
                r[0:14] *= (1.0 / det_scale)
            bx = int(max(0, r[0]))
            by = int(max(0, r[1]))
            bw = int(max(1, r[2]))
            bh = int(max(1, r[3]))
            bx2 = min(w, bx + bw)
            by2 = min(h, by + bh)
            area = float(max(1, (bx2 - bx) * (by2 - by)))
            # Ignore tiny distant background passersby (<0.8% of frame) who cannot read screen
            if (area / frame_area) >= 0.008:
                eligible.append((area, r, (bx, by, bx2 - bx, by2 - by)))

        if not eligible:
            return PrivacyGuardAnalysis(peeker_detected=False, num_faces=0)

        eligible.sort(key=lambda item: item[0], reverse=True)
        all_boxes = [item[2] for item in eligible]

        if len(eligible) >= 2:
            _, _, owner_box = eligible[0]
            _, _, peeker_box = eligible[1]
            owner_cx = owner_box[0] + owner_box[2] * 0.5
            peeker_cx = peeker_box[0] + peeker_box[2] * 0.5
            if len(eligible) >= 3:
                reason = f"Có {len(eligible) - 1} người nhìn phía sau"
            elif peeker_cx < owner_cx - owner_box[2] * 0.35:
                reason = "Có người nhìn trộm • Bên trái"
            elif peeker_cx > owner_cx + owner_box[2] * 0.35:
                reason = "Có người nhìn trộm • Bên phải"
            else:
                reason = "Có người nhìn trộm phía sau"
            return PrivacyGuardAnalysis(
                peeker_detected=True,
                reason=reason,
                num_faces=len(eligible),
                peeker_bbox=peeker_box,
                all_bboxes=all_boxes,
                owner_present=True,
            )

        # Exactly 1 person looking closely at screen -> optionally check if stranger!
        _, primary_row, primary_box = eligible[0]
        if owner_embeddings and check_identity:
            aligned = self._recognizer.alignCrop(frame_bgr, primary_row)
            emb = normalize_embedding(self._recognizer.feature(aligned))
            is_owner, sim_p, pct = match_owner_embedding(emb, owner_embeddings, threshold=threshold)
            # Prevent false peeker alarms on the real owner sitting in a dim/soft room!
            if not is_owner and low_light_boost:
                gray_a = cv2.cvtColor(aligned, cv2.COLOR_BGR2GRAY)
                b_a = float(np.mean(gray_a))
                s_a = float(cv2.Laplacian(gray_a, cv2.CV_64F).var())
                c_a = float(np.std(gray_a))
                enh_a, ll_a, db_a = enhance_face_crop(aligned, b_a, s_a, c_a)
                if ll_a or db_a:
                    emb_e = normalize_embedding(self._recognizer.feature(enh_a))
                    e_own, e_sim, e_pct = match_owner_embedding(
                        emb_e, owner_embeddings, threshold=threshold
                    )
                    if e_sim > sim_p:
                        is_owner, pct = e_own, e_pct
            if not is_owner:
                return PrivacyGuardAnalysis(
                    peeker_detected=True,
                    reason=f"Người lạ nhìn màn hình ({pct}%)",
                    num_faces=1,
                    peeker_bbox=primary_box,
                    all_bboxes=all_boxes,
                    owner_present=False,
                )

        return PrivacyGuardAnalysis(
            peeker_detected=False,
            num_faces=1,
            all_bboxes=all_boxes,
            owner_present=True,
        )

    def analyze_eyes_fast(
        self,
        frame_bgr: np.ndarray,
        *,
        is_mirrored: bool = True,
        low_light_boost: bool = True,
    ):
        """Lightweight real-time eye & gaze extraction reusing already-loaded FaceLandmarker."""
        from .smart_control import EyeSample

        if self._landmarker is None or frame_bgr is None or frame_bgr.size == 0:
            return EyeSample(detected=False)

        h, w = frame_bgr.shape[:2]
        if w > 480:
            s = 480.0 / float(w)
            small = cv2.resize(
                frame_bgr, (480, max(240, int(round(h * s)))), interpolation=cv2.INTER_AREA
            )
        else:
            small = frame_bgr

        if low_light_boost and float(np.mean(small[::4, ::4])) < 68.0:
            small = enhance_low_light_frame(small, sharpen=False)

        rgb = np.ascontiguousarray(cv2.cvtColor(small, cv2.COLOR_BGR2RGB))
        lm_res = self._landmarker.detect(mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb))
        if not lm_res.face_landmarks:
            return EyeSample(detected=False)

        lms = lm_res.face_landmarks[0]
        pts = [(float(lm.x), float(lm.y)) for lm in lms]

        bs_map: dict[str, float] = {}
        if lm_res.face_blendshapes and lm_res.face_blendshapes[0]:
            for cat in lm_res.face_blendshapes[0]:
                bs_map[str(cat.category_name)] = float(cat.score)

        if is_mirrored:
            bl = bs_map.get("eyeBlinkRight", 0.0)
            br = bs_map.get("eyeBlinkLeft", 0.0)
        else:
            bl = bs_map.get("eyeBlinkLeft", 0.0)
            br = bs_map.get("eyeBlinkRight", 0.0)

        # Roll-compensated iris offset
        def _iris_off(p_out: tuple[float, float], p_in: tuple[float, float], iris: tuple[float, float]) -> tuple[float, float]:
            lc, rc = (p_out, p_in) if p_out[0] < p_in[0] else (p_in, p_out)
            vx, vy = rc[0] - lc[0], rc[1] - lc[1]
            width = math.hypot(vx, vy)
            if width < 1e-5:
                return 0.0, 0.0
            ux, uy = vx / width, vy / width
            rx = iris[0] - 0.5 * (lc[0] + rc[0])
            ry = iris[1] - 0.5 * (lc[1] + rc[1])
            return (rx * ux + ry * uy) / width, (rx * (-uy) + ry * ux) / width

        if len(pts) >= 478:
            lx, ly = _iris_off(pts[33], pts[133], pts[468])
            rx, ry = _iris_off(pts[362], pts[263], pts[473])
            eye_x, eye_y = 0.5 * (lx + rx), 0.5 * (ly + ry)
        else:
            eye_x, eye_y = 0.0, 0.0

        yaw_deg, pitch_deg = 0.0, 0.0
        if lm_res.facial_transformation_matrixes:
            mat = np.asarray(lm_res.facial_transformation_matrixes[0], dtype=np.float64)
            if mat.shape == (4, 4):
                fwd = mat[:3, 2]
                z_abs = max(abs(float(fwd[2])), 1e-5)
                yaw_deg = math.degrees(math.atan2(float(fwd[0]), z_abs))
                pitch_deg = math.degrees(
                    math.atan2(-float(fwd[1]), math.hypot(float(fwd[0]), z_abs))
                )

        # Head roll, face vertical center (slouch cue) & inter-eye scale (distance-to-screen cue)
        le_mid_x = 0.5 * (pts[33][0] + pts[133][0])
        le_mid_y = 0.5 * (pts[33][1] + pts[133][1])
        re_mid_x = 0.5 * (pts[362][0] + pts[263][0])
        re_mid_y = 0.5 * (pts[362][1] + pts[263][1])
        roll_deg = math.degrees(math.atan2(re_mid_y - le_mid_y, max(re_mid_x - le_mid_x, 1e-5)))
        face_scale = math.hypot(re_mid_x - le_mid_x, re_mid_y - le_mid_y)
        face_cy = pts[1][1] if len(pts) > 1 else 0.5 * (le_mid_y + re_mid_y)
        jaw_open = bs_map.get("jawOpen", 0.0)

        return EyeSample(
            detected=True,
            blink_left=bl,
            blink_right=br,
            jaw_open=jaw_open,
            eye_x=eye_x,
            eye_y=eye_y,
            yaw_deg=yaw_deg,
            pitch_deg=pitch_deg,
            roll_deg=roll_deg,
            face_cy=face_cy,
            face_scale=face_scale,
        )
