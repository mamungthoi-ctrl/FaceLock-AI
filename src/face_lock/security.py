"""Security utilities: PBKDF2-HMAC-SHA256 PIN hashing, Win32 LockWorkStation & optional Startup."""

from __future__ import annotations

import base64
import ctypes
import hashlib
import hmac
import os
from pathlib import Path
import sys
import winreg

from .paths import is_frozen

PBKDF2_ITERATIONS = 200_000
STARTUP_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
STARTUP_VALUE_NAME = "FaceLockAI"


def hash_pin(pin: str) -> tuple[str, str]:
    """Hash a backup PIN using PBKDF2-HMAC-SHA256 + 16-byte cryptographic salt."""
    clean = pin.strip()
    if len(clean) < 4:
        raise ValueError("Mã PIN phải có ít nhất 4 ký tự.")
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", clean.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return (
        base64.b64encode(salt).decode("ascii"),
        base64.b64encode(dk).decode("ascii"),
    )


def verify_pin(pin: str, salt_b64: str, hash_b64: str) -> bool:
    """Constant-time verification of backup PIN."""
    if not salt_b64 or not hash_b64:
        return False
    try:
        salt = base64.b64decode(salt_b64.encode("ascii"))
        expected = base64.b64decode(hash_b64.encode("ascii"))
        actual = hashlib.pbkdf2_hmac("sha256", pin.strip().encode("utf-8"), salt, PBKDF2_ITERATIONS)
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


def lock_windows_workstation() -> bool:
    """Call standard Windows LockWorkStation API (Win+L equivalent)."""
    try:
        return bool(ctypes.windll.user32.LockWorkStation())
    except Exception:
        return False


def enable_dpi_awareness() -> None:
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass


def is_startup_enabled() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, STARTUP_REG_PATH, 0, winreg.KEY_READ) as key:
            winreg.QueryValueEx(key, STARTUP_VALUE_NAME)
            return True
    except OSError:
        return False


def set_startup_enabled(enabled: bool, project_root: Path) -> bool:
    """Add or remove FaceLock AI from current user's Windows Startup (silent --startup boot)."""
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, STARTUP_REG_PATH, 0, winreg.KEY_SET_VALUE
        ) as key:
            if enabled:
                if is_frozen():
                    exe = Path(sys.executable).resolve()
                    cmd = f'"{exe}" --startup'
                else:
                    pythonw = project_root / ".venv" / "Scripts" / "pythonw.exe"
                    exe = pythonw if pythonw.exists() else Path(sys.executable)
                    launcher = project_root / "src" / "face_lock" / "run_startup.py"
                    cmd = f'"{exe}" "{launcher}" --startup'
                winreg.SetValueEx(key, STARTUP_VALUE_NAME, 0, winreg.REG_SZ, cmd)
            else:
                try:
                    winreg.DeleteValue(key, STARTUP_VALUE_NAME)
                except FileNotFoundError:
                    pass
        return True
    except OSError:
        return False


def is_ctrl_alt_l_pressed() -> bool:
    """Check global Ctrl+Alt+L shortcut via Win32 GetAsyncKeyState."""
    u32 = ctypes.windll.user32
    ctrl = bool(u32.GetAsyncKeyState(0x11) & 0x8000)
    alt = bool(u32.GetAsyncKeyState(0x12) & 0x8000)
    key_l = bool(u32.GetAsyncKeyState(0x4C) & 0x8000)
    return ctrl and alt and key_l


def is_ctrl_alt_p_pressed() -> bool:
    """Check global Ctrl+Alt+P shortcut to toggle Privacy Guard (Chống nhìn trộm)."""
    u32 = ctypes.windll.user32
    ctrl = bool(u32.GetAsyncKeyState(0x11) & 0x8000)
    alt = bool(u32.GetAsyncKeyState(0x12) & 0x8000)
    key_p = bool(u32.GetAsyncKeyState(0x50) & 0x8000)
    return ctrl and alt and key_p


def is_ctrl_alt_g_pressed() -> bool:
    """Check global Ctrl+Alt+G shortcut to toggle Hand Gestures / Slide Swipe."""
    u32 = ctypes.windll.user32
    ctrl = bool(u32.GetAsyncKeyState(0x11) & 0x8000)
    alt = bool(u32.GetAsyncKeyState(0x12) & 0x8000)
    key_g = bool(u32.GetAsyncKeyState(0x47) & 0x8000)
    return ctrl and alt and key_g
