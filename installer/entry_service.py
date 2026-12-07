"""PyInstaller entry point for FaceLockAuthService.exe (SYSTEM Named Pipe Service for Win+L)."""

from __future__ import annotations

from face_lock.run_auth_service import run

if __name__ == "__main__":
    raise SystemExit(run())
