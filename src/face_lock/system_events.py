"""Documented Win32 system integration: Power Wake, Monitor On, Session Unlock, Idle & Mutex."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import struct
from typing import Callable

# Win32 window message constants
WM_POWERBROADCAST = 0x0218
WM_WTSSESSION_CHANGE = 0x02B1

PBT_APMSUSPEND = 0x0004
PBT_APMRESUMESUSPEND = 0x0007
PBT_APMRESUMEAUTOMATIC = 0x0012
PBT_POWERSETTINGCHANGE = 0x8013

WTS_SESSION_LOCK = 0x7
WTS_SESSION_UNLOCK = 0x8
NOTIFY_FOR_THIS_SESSION = 0

DEVICE_NOTIFY_WINDOW_HANDLE = 0x00000000
ERROR_ALREADY_EXISTS = 183


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


# Official Windows GUID_CONSOLE_DISPLAY_STATE = {6fe69556-704a-47a0-8f24-c28d936fda47}
# Data: 0 = Display Off, 1 = Display On, 2 = Display Dimmed
GUID_CONSOLE_DISPLAY_STATE = GUID(
    0x6FE69556,
    0x704A,
    0x47A0,
    (ctypes.c_ubyte * 8)(0x8F, 0x24, 0xC2, 0x8D, 0x93, 0x6F, 0xDA, 0x47),
)


class POWERBROADCAST_SETTING(ctypes.Structure):
    _fields_ = [
        ("PowerSetting", GUID),
        ("DataLength", wintypes.DWORD),
        ("Data", ctypes.c_ubyte * 4),
    ]


class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("dwTime", wintypes.DWORD),
    ]


class MSG(ctypes.Structure):
    _fields_ = [
        ("hWnd", wintypes.HWND),
        ("message", wintypes.UINT),
        ("wParam", wintypes.WPARAM),
        ("lParam", wintypes.LPARAM),
        ("time", wintypes.DWORD),
        ("pt", wintypes.POINT),
    ]


_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_wtsapi32 = ctypes.WinDLL("wtsapi32", use_last_error=True)

_user32.GetLastInputInfo.argtypes = (ctypes.POINTER(LASTINPUTINFO),)
_user32.GetLastInputInfo.restype = wintypes.BOOL
_kernel32.GetTickCount64.argtypes = ()
_kernel32.GetTickCount64.restype = ctypes.c_uint64
_kernel32.GetTickCount.argtypes = ()
_kernel32.GetTickCount.restype = wintypes.DWORD

_wtsapi32.WTSRegisterSessionNotification.argtypes = (wintypes.HWND, wintypes.DWORD)
_wtsapi32.WTSRegisterSessionNotification.restype = wintypes.BOOL
_wtsapi32.WTSUnRegisterSessionNotification.argtypes = (wintypes.HWND,)
_wtsapi32.WTSUnRegisterSessionNotification.restype = wintypes.BOOL

_user32.RegisterPowerSettingNotification.argtypes = (
    wintypes.HANDLE,
    ctypes.POINTER(GUID),
    wintypes.DWORD,
)
_user32.RegisterPowerSettingNotification.restype = wintypes.HANDLE
_user32.UnregisterPowerSettingNotification.argtypes = (wintypes.HANDLE,)
_user32.UnregisterPowerSettingNotification.restype = wintypes.BOOL

_kernel32.CreateMutexW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)
_kernel32.CreateMutexW.restype = wintypes.HANDLE
_kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
_kernel32.CloseHandle.restype = wintypes.BOOL


def get_system_idle_seconds() -> float:
    """Return seconds elapsed since last keyboard/mouse input (0% camera, 0% overhead)."""
    lii = LASTINPUTINFO()
    lii.cbSize = ctypes.sizeof(LASTINPUTINFO)
    if not _user32.GetLastInputInfo(ctypes.byref(lii)):
        return 0.0
    now_tick = int(_kernel32.GetTickCount())
    # Handle 32-bit wrap-around cleanly
    elapsed_ms = (now_tick - int(lii.dwTime)) & 0xFFFFFFFF
    return elapsed_ms / 1000.0


class SingleInstanceGuard:
    """Named Win32 Mutex preventing duplicate FaceLock AI background instances."""

    def __init__(self, name: str = "Local\\FaceLockAI_SingleInstance_v1") -> None:
        self._name = name
        self._handle: int | None = None
        self.already_running: bool = False

    def acquire(self) -> bool:
        handle = _kernel32.CreateMutexW(None, False, self._name)
        err = ctypes.get_last_error()
        if not handle:
            return True  # Fallback: allow launch if mutex creation fails
        self._handle = int(handle)
        if err == ERROR_ALREADY_EXISTS:
            self.already_running = True
            return False
        return True

    def release(self) -> None:
        if self._handle is not None:
            try:
                _kernel32.CloseHandle(self._handle)
            except Exception:
                pass
            self._handle = None


class WindowsEventHook:
    """Registers an HWND to receive native Windows Power, Monitor & Session notifications."""

    def __init__(self) -> None:
        self._hwnd: int | None = None
        self._wts_registered: bool = False
        self._power_handle: int | None = None
        self._display_was_off: bool = False

    @property
    def is_registered(self) -> bool:
        return self._wts_registered or self._power_handle is not None

    def register(self, hwnd: int) -> None:
        self.unregister()
        self._hwnd = int(hwnd)
        try:
            self._wts_registered = bool(
                _wtsapi32.WTSRegisterSessionNotification(self._hwnd, NOTIFY_FOR_THIS_SESSION)
            )
        except Exception:
            self._wts_registered = False

        try:
            h = _user32.RegisterPowerSettingNotification(
                self._hwnd,
                ctypes.byref(GUID_CONSOLE_DISPLAY_STATE),
                DEVICE_NOTIFY_WINDOW_HANDLE,
            )
            self._power_handle = int(h) if h else None
        except Exception:
            self._power_handle = None

    def unregister(self) -> None:
        if self._wts_registered and self._hwnd is not None:
            try:
                _wtsapi32.WTSUnRegisterSessionNotification(self._hwnd)
            except Exception:
                pass
        self._wts_registered = False

        if self._power_handle is not None:
            try:
                _user32.UnregisterPowerSettingNotification(self._power_handle)
            except Exception:
                pass
        self._power_handle = None
        self._hwnd = None

    def parse_native_event(
        self,
        event_type: bytes,
        message_ptr: int,
        on_system_sleep: Callable[[], None] | None = None,
        on_system_wake: Callable[[str], None] | None = None,
        on_display_on: Callable[[], None] | None = None,
        on_display_off: Callable[[], None] | None = None,
        on_session_unlock: Callable[[], None] | None = None,
    ) -> None:
        """Decode Qt nativeEvent Windows MSG pointer safely."""
        if event_type not in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
            return
        try:
            msg = MSG.from_address(int(message_ptr))
        except Exception:
            return

        if msg.message == WM_POWERBROADCAST:
            wp = int(msg.wParam)
            if wp == PBT_APMSUSPEND:
                if on_system_sleep:
                    on_system_sleep()
            elif wp in (PBT_APMRESUMESUSPEND, PBT_APMRESUMEAUTOMATIC):
                if on_system_wake:
                    on_system_wake("wake_from_sleep")
            elif wp == PBT_POWERSETTINGCHANGE and msg.lParam:
                try:
                    setting = POWERBROADCAST_SETTING.from_address(int(msg.lParam))
                    if (
                        setting.PowerSetting.Data1 == GUID_CONSOLE_DISPLAY_STATE.Data1
                        and setting.PowerSetting.Data2 == GUID_CONSOLE_DISPLAY_STATE.Data2
                        and setting.DataLength >= 4
                    ):
                        state = struct.unpack("<I", bytes(setting.Data[:4]))[0]
                        if state == 0:
                            self._display_was_off = True
                            if on_display_off:
                                on_display_off()
                        elif state == 1 and self._display_was_off:
                            self._display_was_off = False
                            if on_display_on:
                                on_display_on()
                except Exception:
                    pass

        elif msg.message == WM_WTSSESSION_CHANGE:
            wp = int(msg.wParam)
            if wp == WTS_SESSION_UNLOCK:
                if on_session_unlock:
                    on_session_unlock()
