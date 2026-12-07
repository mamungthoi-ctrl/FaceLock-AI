"""Hardware-backed DPAPI HMAC-SHA256 integrity sealing for biometric configuration.

Prevents offline tampering with facelock_config.json (e.g., an attacker editing
owner_embeddings, lowering match_threshold, disabling liveness, or swapping PIN hashes).
The 256-bit HMAC key itself is randomly generated once and encrypted via Windows DPAPI
(CRYPTPROTECT_LOCAL_MACHINE + dedicated entropy) so both the logged-in GUI and
NT AUTHORITY\\SYSTEM Win+L service verify the exact same cryptographic seal.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
from pathlib import Path
from typing import Any

from .cred_vault import default_vault_dir, dpapi_protect, dpapi_unprotect

SEAL_KEY_SID_TAG = "FACELOCK_CONFIG_INTEGRITY_SEAL_V1"
SEAL_KEY_FILENAME = "config_seal.dpapi"


def _seal_key_path(vault_dir: Path | None = None) -> Path:
    base = vault_dir or default_vault_dir()
    base.mkdir(parents=True, exist_ok=True)
    return base / SEAL_KEY_FILENAME


def load_or_create_seal_key(
    vault_dir: Path | None = None,
    machine_scope: bool = True,
) -> bytes:
    """Load the 32-byte DPAPI-protected HMAC key, creating it once if absent."""
    kp = _seal_key_path(vault_dir)
    if kp.exists():
        try:
            raw = dpapi_unprotect(kp.read_bytes(), user_sid=SEAL_KEY_SID_TAG)
            if len(raw) == 32:
                return raw
        except OSError:
            pass

    key = os.urandom(32)
    blob = dpapi_protect(key, user_sid=SEAL_KEY_SID_TAG, machine_scope=machine_scope)
    kp.write_bytes(blob)
    return key


def canonical_security_payload(cfg_dict: dict[str, Any]) -> bytes:
    """Serialize all security-critical configuration fields deterministically."""
    # Round float embeddings to 6 decimals so JSON float formatting stays 100% deterministic
    embs = [
        [round(float(v), 6) for v in row]
        for row in (cfg_dict.get("owner_embeddings") or [])
    ]
    payload = {
        "v": 1,
        "owner_name": str(cfg_dict.get("owner_name", "")),
        "owner_embeddings": embs,
        "match_threshold": round(float(cfg_dict.get("match_threshold", 0.46)), 4),
        "liveness_mode": str(cfg_dict.get("liveness_mode", "random_challenge")),
        "pin_salt": str(cfg_dict.get("pin_salt", "")),
        "pin_hash": str(cfg_dict.get("pin_hash", "")),
        "escalate_to_windows_lock": bool(cfg_dict.get("escalate_to_windows_lock", True)),
    }
    return json.dumps(payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True).encode("utf-8")


def compute_config_mac(
    cfg_dict: dict[str, Any],
    *,
    key: bytes | None = None,
    vault_dir: Path | None = None,
) -> str:
    secret = key if key is not None else load_or_create_seal_key(vault_dir=vault_dir)
    msg = canonical_security_payload(cfg_dict)
    return hmac.new(secret, msg, hashlib.sha256).hexdigest()


def verify_config_mac(
    cfg_dict: dict[str, Any],
    *,
    key: bytes | None = None,
    vault_dir: Path | None = None,
) -> tuple[bool, str]:
    """Verify HMAC-SHA256 integrity seal on security-critical config fields.

    Returns (valid, status_reason):
      - (True, "valid")    : cryptographic MAC verified cleanly
      - (False, "missing") : no seal present (legacy unsealed or stripped MAC)
      - (False, "tampered"): MAC mismatch — config was modified outside FaceLock AI!
    """
    expected = str(cfg_dict.get("integrity_mac", "")).strip().lower()
    if not expected:
        return False, "missing"
    try:
        actual = compute_config_mac(cfg_dict, key=key, vault_dir=vault_dir).lower()
    except Exception:
        return False, "key_error"
    if hmac.compare_digest(actual, expected):
        return True, "valid"
    return False, "tampered"
