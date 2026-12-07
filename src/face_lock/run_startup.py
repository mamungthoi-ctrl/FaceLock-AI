"""Clean startup helper invoked when user enables 'Run FaceLock AI at Windows Startup'."""

from __future__ import annotations

from pathlib import Path
import sys

SRC_DIR = str(Path(__file__).resolve().parents[1])
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from face_lock.main import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
