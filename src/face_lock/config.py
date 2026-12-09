"""Configuration & biometric owner profile persistence for FaceLock AI (Apple Face ID lifecycle)."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
import json
from pathlib import Path
from typing import Any

from .integrity import compute_config_mac, verify_config_mac
from .paths import app_root, data_root
from .security import hash_pin, verify_pin


@dataclass
class FaceLockConfig:
    camera_index: int = 0
    flip_horizontal: bool = True
    # High-security SFace 128-D cosine threshold (OpenCV baseline = 0.363; 0.46 = hardened)
    match_threshold: float = 0.46
    # Liveness mode: "random_challenge" (anti-video + anti-photo), "blink", "blink_or_turn", "quick"
    liveness_mode: str = "random_challenge"
    # Adaptive AI photometric restoration for dim rooms & soft/blurry webcams (0ms cost when bright!)
    low_light_boost: bool = True

    # --- Apple Face ID On-Demand Camera Lifecycle ---
    scan_timeout_sec: int = 10
    preview_off_by_default: bool = True
    # --- Apple Dynamic Island Studio (v1.6.1 — 165 FPS Crystal Liquid Glass) ---
    island_config_version: int = 2
    use_dynamic_island: bool = True
    island_auto_hide: bool = False
    island_auto_hide_sec: int = 4
    show_island_when_idle: bool = True
    island_edge_lip_autohide: bool = False        # Tuck into whisper-thin top edge lip when hidden
    island_hover_expand: bool = True              # Hover pill to liquid-morph expand
    island_glass_preset: str = "liquid"           # "liquid" | "crystal" | "frosted" | "smoked"
    island_glass_opacity: int = 72                # Glass tint opacity [35..95]
    island_ambient_glow: bool = True              # Adaptive dominant album-art / status color glow
    island_media_enabled: bool = True             # Universal WinRT SMTC Media (Spotify/YouTube/Chrome)
    island_lyrics_enabled: bool = True            # Live Synced Lyrics (LRCLIB + disk cache)
    island_lyrics_offset_ms: int = 0              # Lyric timing offset [-5000..+5000 ms]
    island_web_filter_shorts: bool = True         # Ignore short <60s social clips / Reels / Shorts
    island_scroll_volume: bool = True             # Scroll mouse wheel over Island -> Master Volume HUD
    island_show_clock: bool = True                # Crisp clock inside compact pill
    island_show_battery: bool = True              # Pixel-snapped laptop battery indicator
    island_show_privacy_dots: bool = True         # iOS green (Cam) / orange (Mic) privacy dots
    island_fullscreen_autohide: bool = True       # Auto-hide in <1ms during fullscreen games/videos
    island_ghost_mode: bool = False               # WDA_EXCLUDEFROMCAPTURE (hide from OBS/screenshots)
    island_magnetic_snap: bool = True             # Magnetic auto-snap drag (hold Shift to bypass)
    island_pos_x: int = 0                         # Saved horizontal offset from top-center
    # Stealth scan: hide ugly webcam selfie inside Island (show pure Apple Face ID glyph!)
    stealth_scan_island: bool = True
    # Pure floating Liquid Glass Island (NEVER darkens or covers the desktop!)
    frosted_privacy_shield: bool = False
    # Auto-escalate to native Windows Lock (Win+L) after 3 wrong PINs or sustained intruder attempt
    escalate_to_windows_lock: bool = True

    # --- Windows System Lifecycle Triggers ---
    # Keep OFF by default when Win+L Credential Provider is installed so you NEVER scan twice!
    lock_on_boot: bool = False
    lock_on_wake: bool = False
    lock_on_display_wake: bool = False
    lock_on_session_unlock: bool = False

    # --- Zero-Camera Idle Auto-Lock + Apple Attention-Aware 1.5s Glance ---
    idle_lock_enabled: bool = True
    idle_timeout_sec: int = 180  # 3 minutes with 0% camera usage!
    # Before locking after idle, peek for 1.5s: if owner is watching a movie/reading, DON'T lock!
    attention_check_enabled: bool = True
    idle_lock_action: str = "facelock"  # "facelock" or "windows_lock"

    # Legacy compatibility flags (kept for backwards compatibility)
    auto_lock_enabled: bool = False
    auto_lock_timeout_sec: int = 20
    auto_lock_mode: str = "facelock"
    lock_on_startup: bool = False

    # Intruder capture (only during active FaceID scan bursts on lock screen)
    capture_intruders: bool = True

    # --- Anti-Shoulder-Surfing & Privacy Display (PrivacyScreen + Galaxy S26 style) ---
    privacy_guard_enabled: bool = False
    privacy_guard_action: str = "island_alert"  # "apple_blur", "island_alert", or "windows_lock"
    privacy_blur_enabled: bool = True           # Independent Apple Privacy Blur toggle!
    privacy_blur_style: str = "apple_acrylic"   # "apple_acrylic" | "frosted_dim" | "s26_blackout"
    privacy_blur_shape: str = "fullscreen"      # "fullscreen" | "zone_rect" | "zone_square" | "zone_circle"
    privacy_zone_rect: list[int] = field(default_factory=lambda: [320, 180, 560, 360])
    privacy_blur_intensity: int = 85            # Privacy blur / dim intensity [40..100]
    privacy_gaze_blur_enabled: bool = False     # Progressive blur when looking away (mladjan/PrivacyScreen)
    privacy_gaze_tolerance_deg: int = 16        # Safe viewing cone tolerance (+/- deg)
    privacy_guard_capture: bool = True
    privacy_guard_sound: bool = True
    privacy_guard_delay_ms: int = 650

    # --- Ergonomic Wellness: Anti-Drowsiness, Neck-Shoulder Posture & Sit-Break (ALL toggleable!) ---
    drowsiness_alert_enabled: bool = False      # Microsleep, head-nod & frequent yawning wake alerts
    drowsiness_sound_enabled: bool = True       # Urgent gentle wake chime on drowsiness
    posture_alert_enabled: bool = False         # Slouching, forward-head too close & neck-tilt alerts
    break_reminder_enabled: bool = False        # Prolonged sitting ergonomic stretch/break reminder
    break_interval_min: int = 45                # Sit-break interval in minutes [15..90]
    posture_calibrated: bool = False
    posture_base_yaw: float = 0.0
    posture_base_pitch: float = 0.0
    posture_base_roll: float = 0.0
    posture_base_cy: float = 0.48
    posture_base_scale: float = 0.22

    # --- Fused Smart Control: Eye Analytics & Air-Swipe Slide Gestures (ALL independently toggleable!) ---
    eye_analytics_enabled: bool = False         # Real-time eye analytics (BPM, gaze, PERCLOS)
    eye_fatigue_alerts: bool = True             # Subtle Dynamic Island dry-eye / fatigue reminders
    eye_wink_slide_enabled: bool = False        # Optional intentional wink Left/Right -> Prev/Next Slide
    hand_gestures_enabled: bool = False         # Master switch for Hand Gestures (Ctrl+Alt+G)
    gesture_slide_swipe_enabled: bool = True    # Wave/Swipe hand Left/Right -> Prev/Next Slide
    gesture_slide_invert: bool = False          # Invert Left/Right slide swipe direction
    gesture_swipe_threshold: float = 0.19       # Swipe sensitivity threshold [0.12..0.32]
    gesture_media_enabled: bool = True          # Basic gestures: Open-Palm Play/Pause + Thumb Volume
    gesture_scroll_enabled: bool = False        # Basic 2-finger vertical page scroll
    gesture_island_feedback: bool = True        # Show sleek 165 FPS Dynamic Island toast on gesture

    # Owner biometric profile
    owner_name: str = "Chủ nhân"
    owner_enrolled_at: str = ""
    owner_embeddings: list[list[float]] = field(default_factory=list)

    # Backup PIN (PBKDF2-HMAC-SHA256 hashed, never plaintext)
    pin_salt: str = ""
    pin_hash: str = ""

    # Hardware-backed DPAPI HMAC-SHA256 seal protecting security-critical fields from tampering
    integrity_mac: str = ""

    @property
    def is_enrolled(self) -> bool:
        return len(self.owner_embeddings) >= 1

    @property
    def has_pin(self) -> bool:
        return bool(self.pin_salt and self.pin_hash)

    def set_pin(self, pin: str) -> None:
        self.pin_salt, self.pin_hash = hash_pin(pin)

    def check_pin(self, pin: str) -> bool:
        return verify_pin(pin, self.pin_salt, self.pin_hash)

    def set_owner_embeddings(self, embeddings: list[list[float]], owner_name: str = "") -> None:
        self.owner_embeddings = [[float(x) for x in emb] for emb in embeddings]
        if owner_name.strip():
            self.owner_name = owner_name.strip()
        self.owner_enrolled_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    def clear_owner(self) -> None:
        self.owner_embeddings = []
        self.owner_enrolled_at = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "FaceLockConfig":
        valid = set(cls.__dataclass_fields__.keys())
        filtered = {k: v for k, v in data.items() if k in valid}
        # One-time UX migration from v1.5.x / v1.6.0 so upgraders get the always-floating DynamicRust Island
        raw_ver = int(data.get("island_config_version", 1) or 1)
        if raw_ver < 2:
            filtered["island_config_version"] = 2
            filtered["island_auto_hide"] = False
            filtered["show_island_when_idle"] = True
            filtered["island_edge_lip_autohide"] = False
            filtered["island_ghost_mode"] = False
        return cls(**filtered)


def project_root() -> Path:
    return app_root()


def default_config_path() -> Path:
    return data_root() / "facelock_config.json"


def intruder_logs_dir() -> Path:
    d = data_root() / "intruder_logs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def load_config(path: Path | None = None) -> FaceLockConfig:
    target = path or default_config_path()
    if not target.exists():
        return FaceLockConfig()
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return FaceLockConfig.from_dict(data)
    except (OSError, json.JSONDecodeError):
        pass
    return FaceLockConfig()


def verify_config_integrity(
    config: FaceLockConfig,
    *,
    key: bytes | None = None,
    vault_dir: Path | None = None,
) -> tuple[bool, str]:
    return verify_config_mac(config.to_dict(), key=key, vault_dir=vault_dir)


def save_config(
    config: FaceLockConfig,
    path: Path | None = None,
    *,
    seal_key: bytes | None = None,
    vault_dir: Path | None = None,
) -> None:
    target = path or default_config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    data = config.to_dict()
    try:
        mac = compute_config_mac(data, key=seal_key, vault_dir=vault_dir)
        config.integrity_mac = mac
        data["integrity_mac"] = mac
    except Exception:
        pass
    tmp_path = target.with_suffix(target.suffix + ".tmp")
    payload = json.dumps(data, ensure_ascii=False, indent=2)
    tmp_path.write_text(payload, encoding="utf-8")
    for attempt in range(3):
        try:
            tmp_path.replace(target)
            return
        except PermissionError:
            if attempt == 2:
                # Fallback direct overwrite if atomic rename is temporarily locked by AV/indexer
                target.write_text(payload, encoding="utf-8")
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
                return
            import time as _t
            _t.sleep(0.03)
