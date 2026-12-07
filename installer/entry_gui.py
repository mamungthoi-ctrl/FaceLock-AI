"""PyInstaller entry point for FaceLockAI.exe (GUI + Apple Liquid Glass Dynamic Island)."""

from __future__ import annotations

import os
import sys

os.environ.setdefault("GLOG_minloglevel", "2")
os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "2")

from face_lock.main import main

if __name__ == "__main__":
    raise SystemExit(main())
