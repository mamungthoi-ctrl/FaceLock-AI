"""Standalone SYSTEM service launcher for FaceLockAuthServer (works in BOTH Dev & Frozen EXE)."""

from __future__ import annotations

from datetime import datetime
import os
from pathlib import Path
import sys
import traceback

if not getattr(sys, "frozen", False):
    _SRC_DIR = str(Path(__file__).resolve().parents[1])
    if _SRC_DIR not in sys.path:
        sys.path.insert(0, _SRC_DIR)

from face_lock.paths import data_root  # noqa: E402

LOG_DIR = data_root() / "logs"
LOG_DIR.mkdir(parents=True, exist_ok=True)
LOG_FILE = LOG_DIR / "auth_service.log"

# Keep caches inside FaceLock logs dir (clean under NT AUTHORITY\SYSTEM)
os.environ.setdefault("MPLCONFIGDIR", str(LOG_DIR / "mpl"))
os.environ.setdefault("GLOG_minloglevel", "2")
os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "2")


def _log(msg: str) -> None:
    try:
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with LOG_FILE.open("a", encoding="utf-8") as f:
            f.write(f"[{ts}] {msg}\n")
    except Exception:
        pass


def run() -> int:
    if "--check" in sys.argv[1:]:
        import numpy as np
        from face_lock.face_engine import BiometricFaceEngine
        from face_lock.model_manager import (
            FACE_LANDMARKER_MODEL,
            SFACE_MODEL,
            YUNET_MODEL,
            model_path,
        )

        print("FaceLockAuthService OK")
        print("YuNet:", model_path(YUNET_MODEL).exists())
        print("SFace:", model_path(SFACE_MODEL).exists())
        print("FaceLandmarker:", model_path(FACE_LANDMARKER_MODEL).exists())
        eng = BiometricFaceEngine()
        res = eng.analyze(np.zeros((480, 640, 3), dtype=np.uint8), owner_embeddings=[], run_liveness=True)
        eng.close()
        print("EngineSmoke:", res.face_found is False)
        return 0

    _log(f"Khoi dong FaceLockAuthService (args={sys.argv[1:]})...")
    try:
        from face_lock.auth_service import DEFAULT_PIPE_NAME, FaceLockAuthServer

        strict = "--strict-acl" in sys.argv
        server = FaceLockAuthServer(strict_acl=strict, logger=_log)
        _log(f"Dang lang nghe tren {DEFAULT_PIPE_NAME} (strict_acl={strict})")
        server.serve_forever()
        return 0
    except Exception:
        _log("LOI NGHIEM TRONG:\n" + traceback.format_exc())
        return 1


if __name__ == "__main__":
    raise SystemExit(run())
