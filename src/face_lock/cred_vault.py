"""Windows DPAPI Credential Vault for FaceLock Credential Provider V2.

Encrypts the owner's Windows logon credential using official Win32 DPAPI
(CryptProtectData with CRYPTPROTECT_LOCAL_MACHINE + SID-bound SHA-256 entropy)
and validates credentials via LogonUserW before saving so typos never lock users out.
"""

from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes
import getpass
import hashlib
import json
import os
from pathlib import Path

from .paths import data_root

CRYPTPROTECT_UI_FORBIDDEN = 0x01
CRYPTPROTECT_LOCAL_MACHINE = 0x04

LOGON32_LOGON_NETWORK = 3
LOGON32_PROVIDER_DEFAULT = 0

ENTROPY_PREFIX = b"FaceLockAI::WinLogonVault::v1::"


class DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


_crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)

_crypt32.CryptProtectData.argtypes = (
    ctypes.POINTER(DATA_BLOB),
    wintypes.LPCWSTR,
    ctypes.POINTER(DATA_BLOB),
    ctypes.c_void_p,
    ctypes.c_void_p,
    wintypes.DWORD,
    ctypes.POINTER(DATA_BLOB),
)
_crypt32.CryptProtectData.restype = wintypes.BOOL

_crypt32.CryptUnprotectData.argtypes = (
    ctypes.POINTER(DATA_BLOB),
    ctypes.POINTER(wintypes.LPWSTR),
    ctypes.POINTER(DATA_BLOB),
    ctypes.c_void_p,
    ctypes.c_void_p,
    wintypes.DWORD,
    ctypes.POINTER(DATA_BLOB),
)
_crypt32.CryptUnprotectData.restype = wintypes.BOOL

_kernel32.LocalFree.argtypes = (wintypes.HLOCAL,)
_kernel32.LocalFree.restype = wintypes.HLOCAL

_advapi32.LogonUserW.argtypes = (
    wintypes.LPCWSTR,
    wintypes.LPCWSTR,
    wintypes.LPCWSTR,
    wintypes.DWORD,
    wintypes.DWORD,
    ctypes.POINTER(wintypes.HANDLE),
)
_advapi32.LogonUserW.restype = wintypes.BOOL

_advapi32.LookupAccountNameW.argtypes = (
    wintypes.LPCWSTR,
    wintypes.LPCWSTR,
    ctypes.c_void_p,
    ctypes.POINTER(wintypes.DWORD),
    wintypes.LPWSTR,
    ctypes.POINTER(wintypes.DWORD),
    ctypes.POINTER(wintypes.DWORD),
)
_advapi32.LookupAccountNameW.restype = wintypes.BOOL

_advapi32.ConvertSidToStringSidW.argtypes = (ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR))
_advapi32.ConvertSidToStringSidW.restype = wintypes.BOOL

_kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
_kernel32.CloseHandle.restype = wintypes.BOOL


def get_current_windows_identity() -> tuple[str, str, str]:
    """Return (domain_or_computer, username, sid_string) for the current Windows user."""
    username = getpass.getuser()
    domain = os.environ.get("USERDOMAIN", os.environ.get("COMPUTERNAME", "."))
    sid_str = lookup_user_sid(username)
    return domain, username, sid_str


def lookup_user_sid(username: str) -> str:
    """Resolve Windows SID string (e.g. S-1-5-21-...) for a local/domain username."""
    sid_size = wintypes.DWORD(0)
    dom_size = wintypes.DWORD(0)
    sid_type = wintypes.DWORD(0)
    _advapi32.LookupAccountNameW(
        None, username, None, ctypes.byref(sid_size), None, ctypes.byref(dom_size), ctypes.byref(sid_type)
    )
    if sid_size.value == 0:
        return ""
    sid_buf = ctypes.create_string_buffer(sid_size.value)
    dom_buf = ctypes.create_unicode_buffer(max(1, dom_size.value))
    ok = _advapi32.LookupAccountNameW(
        None,
        username,
        sid_buf,
        ctypes.byref(sid_size),
        dom_buf,
        ctypes.byref(dom_size),
        ctypes.byref(sid_type),
    )
    if not ok:
        return ""
    str_ptr = wintypes.LPWSTR()
    if not _advapi32.ConvertSidToStringSidW(sid_buf, ctypes.byref(str_ptr)):
        return ""
    try:
        return str(str_ptr.value or "")
    finally:
        _kernel32.LocalFree(str_ptr)


def verify_windows_password(username: str, password: str, domain: str = ".") -> bool:
    """Verify a Windows user's password via documented Win32 LogonUserW API."""
    token = wintypes.HANDLE()
    ok = _advapi32.LogonUserW(
        username,
        domain or ".",
        password,
        LOGON32_LOGON_NETWORK,
        LOGON32_PROVIDER_DEFAULT,
        ctypes.byref(token),
    )
    if ok and token.value:
        _kernel32.CloseHandle(token)
        return True
    return False


def _build_entropy(user_sid: str) -> bytes:
    """Deterministic SID-bound entropy shared identically by Python Vault & C++ DLL."""
    return hashlib.sha256(ENTROPY_PREFIX + user_sid.upper().encode("utf-8")).digest()


def dpapi_protect(plaintext: bytes, user_sid: str, machine_scope: bool = True) -> bytes:
    """Encrypt bytes with Windows DPAPI + SID-bound SHA-256 entropy."""
    entropy = _build_entropy(user_sid)
    in_buf = ctypes.create_string_buffer(plaintext, len(plaintext))
    ent_buf = ctypes.create_string_buffer(entropy, len(entropy))
    in_blob = DATA_BLOB(len(plaintext), in_buf)
    ent_blob = DATA_BLOB(len(entropy), ent_buf)
    out_blob = DATA_BLOB()

    flags = CRYPTPROTECT_UI_FORBIDDEN | (CRYPTPROTECT_LOCAL_MACHINE if machine_scope else 0)
    ok = _crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        "FaceLockAI WinLogon Credential",
        ctypes.byref(ent_blob),
        None,
        None,
        flags,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise OSError(f"CryptProtectData thất bại (Win32 error {ctypes.get_last_error()}).")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        _kernel32.LocalFree(out_blob.pbData)


def dpapi_unprotect(ciphertext: bytes, user_sid: str) -> bytes:
    """Decrypt DPAPI bytes using matching SID-bound SHA-256 entropy."""
    entropy = _build_entropy(user_sid)
    in_buf = ctypes.create_string_buffer(ciphertext, len(ciphertext))
    ent_buf = ctypes.create_string_buffer(entropy, len(entropy))
    in_blob = DATA_BLOB(len(ciphertext), in_buf)
    ent_blob = DATA_BLOB(len(entropy), ent_buf)
    out_blob = DATA_BLOB()

    ok = _crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        ctypes.byref(ent_blob),
        None,
        None,
        CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise OSError(f"CryptUnprotectData thất bại (Win32 error {ctypes.get_last_error()}).")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        _kernel32.LocalFree(out_blob.pbData)


def default_vault_dir() -> Path:
    """Store DPAPI vault cleanly inside shared FaceLock data directory (accessible by SYSTEM Service)."""
    return data_root() / "vault"


def vault_file_for_sid(user_sid: str, vault_dir: Path | None = None) -> Path:
    safe_sid = "".join(c if (c.isalnum() or c in "-_") else "_" for c in user_sid) or "default"
    base = vault_dir or default_vault_dir()
    base.mkdir(parents=True, exist_ok=True)
    return base / f"{safe_sid}.json"


def save_windows_credential(
    domain: str,
    username: str,
    password: str,
    user_sid: str,
    vault_dir: Path | None = None,
    machine_scope: bool = True,
) -> Path:
    """Encrypt & persist Windows password as a DPAPI blob (UTF-16LE for direct C++ Win32 use)."""
    if not user_sid:
        raise ValueError("Không xác định được Windows SID của tài khoản.")
    # Encode password as UTF-16LE so C++ Credential Provider gets a native wchar_t buffer immediately
    raw_pw = password.encode("utf-16-le")
    blob = dpapi_protect(raw_pw, user_sid=user_sid, machine_scope=machine_scope)
    record = {
        "version": 1,
        "domain": domain,
        "username": username,
        "sid": user_sid,
        "dpapi_b64": base64.b64encode(blob).decode("ascii"),
    }
    path = vault_file_for_sid(user_sid, vault_dir=vault_dir)
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def load_vault_record(user_sid: str, vault_dir: Path | None = None) -> dict | None:
    path = vault_file_for_sid(user_sid, vault_dir=vault_dir)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("dpapi_b64"):
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return None


def has_saved_vault(user_sid: str, vault_dir: Path | None = None) -> bool:
    return load_vault_record(user_sid, vault_dir=vault_dir) is not None


def delete_vault_record(user_sid: str, vault_dir: Path | None = None) -> None:
    path = vault_file_for_sid(user_sid, vault_dir=vault_dir)
    path.unlink(missing_ok=True)
