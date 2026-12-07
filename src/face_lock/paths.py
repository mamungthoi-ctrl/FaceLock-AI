"""Centralized runtime path resolution for Dev mode vs Frozen Setup EXE installs.

- In Dev mode (running from source repo): app_root == data_root == project root.
- In Frozen EXE mode (installed to C:\\Program Files\\FaceLock AI):
    * app_root()  -> Read-only install directory (models, DLL, scripts)
    * data_root() -> C:\\ProgramData\\FaceLockAI (shared writable dir for BOTH user GUI & SYSTEM service!)
"""

from __future__ import annotations

import os
from pathlib import Path
import sys


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def app_root() -> Path:
    """Read-only application root holding bundled models and installer resources."""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def data_root() -> Path:
    """Writable data directory shared between the logged-in user GUI and SYSTEM Win+L service."""
    override = os.environ.get("FACELOCK_DATA_DIR", "").strip()
    if override:
        p = Path(override)
        p.mkdir(parents=True, exist_ok=True)
        return p
    if is_frozen():
        prog_data = os.environ.get("PROGRAMDATA", r"C:\ProgramData")
        p = Path(prog_data) / "FaceLockAI"
        try:
            p.mkdir(parents=True, exist_ok=True)
            return p
        except OSError:
            fallback = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "FaceLockAI"
            fallback.mkdir(parents=True, exist_ok=True)
            return fallback
    return Path(__file__).resolve().parents[2]
