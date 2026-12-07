"""Windows Named Pipe Biometric Authentication Service for FaceLock Credential Provider V2.

Protocol (UTF-8 newline-delimited JSON over \\\\.\\pipe\\FaceLockAuthPipe):
  Request from C++ LogonUI DLL:
    {"cmd": "ping"}
    {"cmd": "scan", "sid": "S-1-5-21-...", "username": "Administrator", "timeout": 10}
    {"cmd": "cancel"}

  Response from Service:
    {"ok": true, "status": "ready", "enrolled": true, "camera_on": false}
    {"ok": true, "verified": true, "confidence": 94, "domain": ".", "username": "...", "dpapi_b64": "..."}
    {"ok": false, "verified": false, "reason": "Hết thời gian quét hoặc không khớp chủ nhân"}

Security & Apple Face ID Camera Discipline:
  - Pipe DACL restricts access to SYSTEM & Administrators when run elevated (falls back to current user in dev tests).
  - Camera hardware stays 100% OFF until a "scan" request arrives from LogonUI.exe, and shuts OFF immediately
    the millisecond verification completes, fails, times out, or is cancelled!
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from datetime import datetime
import json
import os
from pathlib import Path
import sys
import threading
import time
from typing import Callable

import cv2

from .camera import FaceCamera
from .config import (
    FaceLockConfig,
    intruder_logs_dir,
    load_config,
    verify_config_integrity,
)
from .cred_vault import default_vault_dir, load_vault_record
from .integrity import SEAL_KEY_FILENAME
from .face_engine import CHALLENGE_PROMPTS, BiometricFaceEngine, LivenessSession

DEFAULT_PIPE_NAME = r"\\.\pipe\FaceLockAuthPipe"

PIPE_ACCESS_DUPLEX = 0x00000003
PIPE_TYPE_BYTE = 0x00000000
PIPE_READMODE_BYTE = 0x00000000
PIPE_WAIT = 0x00000000
PIPE_REJECT_REMOTE_CLIENTS = 0x00000008
PIPE_UNLIMITED_INSTANCES = 255
MIN_WINLOGON_THRESHOLD = 0.42
INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value
ERROR_PIPE_CONNECTED = 535
ERROR_BROKEN_PIPE = 109
GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
OPEN_EXISTING = 3
SDDL_REVISION_1 = 1


class SECURITY_ATTRIBUTES(ctypes.Structure):
    _fields_ = [
        ("nLength", wintypes.DWORD),
        ("lpSecurityDescriptor", ctypes.c_void_p),
        ("bInheritHandle", wintypes.BOOL),
    ]


_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)

_kernel32.CreateNamedPipeW.argtypes = (
    wintypes.LPCWSTR,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.DWORD,
    ctypes.POINTER(SECURITY_ATTRIBUTES),
)
_kernel32.CreateNamedPipeW.restype = wintypes.HANDLE

_kernel32.ConnectNamedPipe.argtypes = (wintypes.HANDLE, ctypes.c_void_p)
_kernel32.ConnectNamedPipe.restype = wintypes.BOOL

_kernel32.DisconnectNamedPipe.argtypes = (wintypes.HANDLE,)
_kernel32.DisconnectNamedPipe.restype = wintypes.BOOL

_kernel32.ReadFile.argtypes = (
    wintypes.HANDLE,
    ctypes.c_void_p,
    wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD),
    ctypes.c_void_p,
)
_kernel32.ReadFile.restype = wintypes.BOOL

_kernel32.WriteFile.argtypes = (
    wintypes.HANDLE,
    ctypes.c_void_p,
    wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD),
    ctypes.c_void_p,
)
_kernel32.WriteFile.restype = wintypes.BOOL

_kernel32.FlushFileBuffers.argtypes = (wintypes.HANDLE,)
_kernel32.FlushFileBuffers.restype = wintypes.BOOL

_kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
_kernel32.CloseHandle.restype = wintypes.BOOL

_kernel32.CreateFileW.argtypes = (
    wintypes.LPCWSTR,
    wintypes.DWORD,
    wintypes.DWORD,
    ctypes.c_void_p,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.HANDLE,
)
_kernel32.CreateFileW.restype = wintypes.HANDLE

_kernel32.WaitNamedPipeW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD)
_kernel32.WaitNamedPipeW.restype = wintypes.BOOL

_advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = (
    wintypes.LPCWSTR,
    wintypes.DWORD,
    ctypes.POINTER(ctypes.c_void_p),
    ctypes.POINTER(wintypes.DWORD),
)
_advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = wintypes.BOOL

_kernel32.LocalFree.argtypes = (wintypes.HLOCAL,)
_kernel32.LocalFree.restype = wintypes.HLOCAL


def _make_pipe_security(strict_system_admin: bool = True) -> tuple[SECURITY_ATTRIBUTES | None, int]:
    """Create strict DACL permitting only SYSTEM and Built-in Administrators."""
    if not strict_system_admin:
        return None, 0
    # D:(A;;GA;;;SY)(A;;GA;;;BA) -> Full access ONLY to SYSTEM and Administrators!
    sddl = "D:(A;;GA;;;SY)(A;;GA;;;BA)"
    sd = ctypes.c_void_p()
    ok = _advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(
        sddl, SDDL_REVISION_1, ctypes.byref(sd), None
    )
    if not ok or not sd.value:
        return None, 0
    sa = SECURITY_ATTRIBUTES()
    sa.nLength = ctypes.sizeof(SECURITY_ATTRIBUTES)
    sa.lpSecurityDescriptor = sd.value
    sa.bInheritHandle = False
    return sa, int(sd.value)


def send_pipe_request(
    payload: dict,
    pipe_name: str = DEFAULT_PIPE_NAME,
    timeout_ms: int = 2500,
) -> dict:
    """Client helper to send 1 JSON command to FaceLockAuthPipe and read the JSON response."""
    _kernel32.WaitNamedPipeW(pipe_name, int(timeout_ms))
    handle = _kernel32.CreateFileW(
        pipe_name,
        GENERIC_READ | GENERIC_WRITE,
        0,
        None,
        OPEN_EXISTING,
        0,
        None,
    )
    if handle == INVALID_HANDLE_VALUE:
        raise ConnectionError(f"Không kết nối được {pipe_name} (error {ctypes.get_last_error()}).")
    try:
        raw = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        written = wintypes.DWORD(0)
        if not _kernel32.WriteFile(handle, raw, len(raw), ctypes.byref(written), None):
            raise ConnectionError("Gửi dữ liệu qua Named Pipe thất bại.")

        chunks = bytearray()
        buf = ctypes.create_string_buffer(4096)
        read = wintypes.DWORD(0)
        while True:
            ok = _kernel32.ReadFile(handle, buf, 4096, ctypes.byref(read), None)
            if not ok or read.value == 0:
                break
            chunks.extend(buf.raw[: read.value])
            if b"\n" in chunks:
                break
        text = chunks.decode("utf-8", errors="replace").strip()
        return json.loads(text) if text else {"ok": False, "reason": "Empty response"}
    finally:
        _kernel32.CloseHandle(handle)


def is_auth_service_reachable(pipe_name: str = DEFAULT_PIPE_NAME) -> tuple[bool, dict]:
    """Check if FaceLockAuthPipe is alive.

    Returns (True, info) if ping succeeded OR if Win32 returned ERROR_ACCESS_DENIED (5),
    which proves the strict-ACL SYSTEM pipe is actively running and protecting access.
    """
    try:
        resp = send_pipe_request({"cmd": "ping"}, pipe_name=pipe_name, timeout_ms=400)
        return bool(resp.get("ok")), resp
    except ConnectionError as exc:
        if "(error 5)" in str(exc):
            return True, {"ok": True, "status": "protected", "acl_protected": True}
        return False, {}
    except Exception:
        return False, {}


class FaceLockAuthServer:
    """On-demand Named Pipe biometric authentication server for LogonUI Credential Provider V2."""

    def __init__(
        self,
        pipe_name: str = DEFAULT_PIPE_NAME,
        config_path: Path | None = None,
        vault_dir: Path | None = None,
        strict_acl: bool = False,
        scan_handler: Callable[[dict, threading.Event], dict] | None = None,
        logger: Callable[[str], None] | None = None,
    ) -> None:
        self.pipe_name = pipe_name
        self.config_path = config_path
        self.vault_dir = vault_dir or default_vault_dir()
        self.strict_acl = strict_acl
        self._custom_scan_handler = scan_handler
        self._logger = logger

        self._stop_evt = threading.Event()
        self._cancel_scan_evt = threading.Event()
        self._scan_lock = threading.Lock()
        self._engine: BiometricFaceEngine | None = None
        self._camera_on = False
        self._thread: threading.Thread | None = None
        # Brute-force / anti-hammering protection per Windows SID
        self._failed_attempts: dict[str, int] = {}
        self._lockout_until: dict[str, float] = {}
        self._last_intruder_snap_ts: float = -100.0

    def _log(self, msg: str) -> None:
        if self._logger:
            try:
                self._logger(msg)
            except Exception:
                pass

    def _get_engine(self) -> BiometricFaceEngine:
        if self._engine is None:
            self._engine = BiometricFaceEngine()
        return self._engine

    def start_background(self) -> None:
        self._stop_evt.clear()
        self._thread = threading.Thread(target=self.serve_forever, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_evt.set()
        self._cancel_scan_evt.set()
        # Poke listening pipe so ConnectNamedPipe unblocks cleanly
        try:
            send_pipe_request({"cmd": "ping"}, pipe_name=self.pipe_name, timeout_ms=200)
        except Exception:
            pass
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        if self._engine is not None:
            self._engine.close()
            self._engine = None

    def serve_forever(self) -> None:
        # Pre-warm AI models in RAM when real scan handler is used (Camera stays 100% OFF!)
        if self._custom_scan_handler is None:
            try:
                self._get_engine()
            except Exception as exc:
                print(f"[FaceLockAuthService] Canh bao nap model: {exc}", file=sys.stderr)

        while not self._stop_evt.is_set():
            sa, sd_ptr = _make_pipe_security(strict_system_admin=self.strict_acl)
            pipe = _kernel32.CreateNamedPipeW(
                self.pipe_name,
                PIPE_ACCESS_DUPLEX,
                PIPE_TYPE_BYTE | PIPE_READMODE_BYTE | PIPE_WAIT | PIPE_REJECT_REMOTE_CLIENTS,
                PIPE_UNLIMITED_INSTANCES,
                16384,
                16384,
                0,
                ctypes.byref(sa) if sa is not None else None,
            )
            if sd_ptr:
                _kernel32.LocalFree(ctypes.c_void_p(sd_ptr))

            if pipe == INVALID_HANDLE_VALUE:
                time.sleep(0.25)
                continue

            connected = _kernel32.ConnectNamedPipe(pipe, None)
            if not connected and ctypes.get_last_error() != ERROR_PIPE_CONNECTED:
                _kernel32.CloseHandle(pipe)
                continue

            if self._stop_evt.is_set():
                _kernel32.DisconnectNamedPipe(pipe)
                _kernel32.CloseHandle(pipe)
                break

            # Handle each client connection on a lightweight thread so "cancel" works concurrently!
            threading.Thread(target=self._handle_client, args=(pipe,), daemon=True).start()

    def _handle_client(self, pipe: int) -> None:
        try:
            chunks = bytearray()
            buf = ctypes.create_string_buffer(4096)
            read = wintypes.DWORD(0)
            while True:
                ok = _kernel32.ReadFile(pipe, buf, 4096, ctypes.byref(read), None)
                if not ok or read.value == 0:
                    break
                chunks.extend(buf.raw[: read.value])
                if b"\n" in chunks:
                    break

            raw_text = chunks.decode("utf-8", errors="replace").strip()
            if not raw_text:
                return
            try:
                req = json.loads(raw_text)
            except json.JSONDecodeError:
                req = {}

            resp = self._dispatch(req)
            out = (json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8")
            written = wintypes.DWORD(0)
            _kernel32.WriteFile(pipe, out, len(out), ctypes.byref(written), None)
            _kernel32.FlushFileBuffers(pipe)
        finally:
            _kernel32.DisconnectNamedPipe(pipe)
            _kernel32.CloseHandle(pipe)

    def _dispatch(self, req: dict) -> dict:
        cmd = str(req.get("cmd", "")).lower()
        cfg = load_config(self.config_path)

        if cmd == "ping":
            return {
                "ok": True,
                "status": "ready",
                "enrolled": cfg.is_enrolled,
                "camera_on": self._camera_on,
                "owner_name": cfg.owner_name,
            }

        if cmd == "cancel":
            self._cancel_scan_evt.set()
            self._log("Nhan lenh CANCEL tu LogonUI -> dung quet & tat camera.")
            return {"ok": True, "cancelled": True}

        if cmd == "scan":
            self._cancel_scan_evt.clear()
            nonce = str(req.get("nonce", ""))[:64]
            self._log(
                f"Nhan lenh SCAN (user={req.get('username', '?')}, timeout={req.get('timeout', 10)}s)"
            )
            with self._scan_lock:
                if self._custom_scan_handler is not None:
                    res = dict(self._custom_scan_handler(req, self._cancel_scan_evt))
                else:
                    res = self._run_biometric_scan(req, cfg)
                if nonce:
                    res["nonce"] = nonce
                if res.get("verified"):
                    ms = res.get("elapsed_ms", 0)
                    self._log(
                        f"XAC THUC THANH CONG (confidence={res.get('confidence', 0)}%, {ms}ms) -> da tat camera."
                    )
                else:
                    self._log(f"Ket thuc quet (chua mo khoa): {res.get('reason', '')}")
                return res

        return {"ok": False, "reason": f"Lệnh không hợp lệ: {cmd}"}

    def _save_winlogon_intruder(self, frame_bgr, bbox: tuple[int, int, int, int], pct: int, tag: str) -> None:
        now = time.monotonic()
        if now - self._last_intruder_snap_ts < 8.0:
            return
        self._last_intruder_snap_ts = now
        try:
            out = frame_bgr.copy()
            x, y, w, h = bbox
            if w > 0 and h > 0:
                cv2.rectangle(out, (x, y), (x + w, y + h), (58, 69, 255), 3)
            stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            cv2.putText(
                out,
                f"WINLOGON {tag} {stamp} ({pct}%)",
                (14, 34),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.70,
                (58, 69, 255),
                2,
                cv2.LINE_AA,
            )
            fname = f"winlogon_intruder_{datetime.now().strftime('%Y%m%d_%H%M%S')}.jpg"
            fpath = intruder_logs_dir() / fname
            ok, buf = cv2.imencode(".jpg", out, [int(cv2.IMWRITE_JPEG_QUALITY), 88])
            if ok:
                fpath.write_bytes(buf.tobytes())
                self._log(f"DA CHUP ANH KE LA TREN WIN+L: {fname} ({tag}, {pct}%)")
        except Exception:
            pass

    def _record_failed_attempt(self, sid_key: str) -> str:
        cnt = self._failed_attempts.get(sid_key, 0) + 1
        self._failed_attempts[sid_key] = cnt
        now = time.monotonic()
        if cnt >= 5:
            self._lockout_until[sid_key] = now + 120.0
            self._log(f"BAO MAT: Khoa tam FaceID 120s do {cnt} lan that bai lien tiep!")
            return "Thất bại 5 lần — Tạm khóa FaceID 120 giây. Hãy nhập mật khẩu Windows!"
        if cnt >= 3:
            self._lockout_until[sid_key] = now + 15.0
            self._log(f"BAO MAT: Khoa tam FaceID 15s do {cnt} lan that bai lien tiep.")
            return f"Thất bại {cnt} lần — Chờ 15 giây hoặc nhập mật khẩu Windows."
        return "Hết nhịp quét FaceID — hãy bấm Quét lại hoặc dùng mật khẩu"

    def _run_biometric_scan(self, req: dict, cfg: FaceLockConfig) -> dict:
        sid = str(req.get("sid", "")).strip()
        sid_key = sid or "default"
        now = time.monotonic()

        # 1. Anti-brute-force lockout check BEFORE touching camera!
        lock_until = self._lockout_until.get(sid_key, 0.0)
        if now < lock_until:
            rem = int(lock_until - now) + 1
            return {
                "ok": False,
                "verified": False,
                "reason": f"FaceID tạm khóa chống dò ({rem}s) — Hãy nhập mật khẩu Windows",
            }

        if not cfg.is_enrolled:
            return {"ok": False, "verified": False, "reason": "Chưa đăng ký khuôn mặt chủ nhân"}

        # 2. Cryptographic HMAC-DPAPI integrity check (also blocks MAC-strip downgrade attacks!)
        seal_key_exists = (self.vault_dir / SEAL_KEY_FILENAME).exists()
        if cfg.integrity_mac or seal_key_exists:
            mac_ok, mac_status = verify_config_integrity(cfg, vault_dir=self.vault_dir)
            if not mac_ok:
                self._log(f"CANH BAO BAO MAT: Tu choi Win+L vi config integrity={mac_status}!")
                return {
                    "ok": False,
                    "verified": False,
                    "reason": "Cấu hình sinh trắc bị thay đổi trái phép — Hãy nhập mật khẩu Windows & đăng ký lại!",
                }

        vault = load_vault_record(sid, vault_dir=self.vault_dir) if sid else None
        if vault is None:
            return {
                "ok": False,
                "verified": False,
                "reason": "Chưa thiết lập kho mật khẩu Win+L (DPAPI) cho tài khoản này",
            }

        timeout_sec = float(req.get("timeout", cfg.scan_timeout_sec or 10))
        timeout_sec = max(4.0, min(25.0, timeout_sec))

        # 3. Hard security floor on Win+L: NEVER allow weak threshold or loose blink_or_turn / quick!
        effective_threshold = max(MIN_WINLOGON_THRESHOLD, float(cfg.match_threshold))
        req_challenge = str(req.get("challenge", "")).strip()
        if req_challenge in CHALLENGE_PROMPTS:
            # Cryptographically random interactive challenge displayed live on Win+L tile!
            liveness = LivenessSession("random_challenge", fixed_challenge=req_challenge)
        elif cfg.liveness_mode in ("random_challenge", "quick"):
            # Legacy Win+L client fallback: still require 2 distinct blinks (defeats casual videos!)
            liveness = LivenessSession("random_challenge", fixed_challenge="blink_twice")
        else:
            liveness = LivenessSession(cfg.liveness_mode)

        t_start = time.perf_counter()
        engine = self._get_engine()
        engine.reset_temporal()
        cam = FaceCamera(
            camera_index=cfg.camera_index,
            flip_horizontal=cfg.flip_horizontal,
        )

        # ON-DEMAND CAMERA: open ONLY for this scan burst, ALWAYS stop in finally!
        if not cam.start():
            return {
                "ok": False,
                "verified": False,
                "reason": cam.error or "Không thể mở camera trên màn hình khóa",
            }
        self._camera_on = True
        try:
            deadline = time.monotonic() + timeout_sec
            last_id = -1
            best_pct = 0
            stranger_since: float | None = None
            saw_stranger_or_spoof = False
            spoof_frames = 0
            last_spoof_reason = ""
            while not self._stop_evt.is_set() and not self._cancel_scan_evt.is_set():
                now_loop = time.monotonic()
                if now_loop >= deadline:
                    if saw_stranger_or_spoof:
                        reason = self._record_failed_attempt(sid_key)
                    else:
                        reason = "Hết nhịp quét FaceID — nhích chuột hoặc bấm Quét FaceID để quét lại"
                    return {
                        "ok": False,
                        "verified": False,
                        "reason": reason,
                        "empty_timeout": not saw_stranger_or_spoof,
                    }
                # Event-driven 0ms wakeup when the next camera frame arrives!
                pkt = cam.wait_for_frame(last_id, timeout=0.06)
                if pkt is None:
                    continue
                last_id = pkt.frame_id

                analysis = engine.analyze(
                    pkt.frame_bgr,
                    owner_embeddings=cfg.owner_embeddings,
                    threshold=effective_threshold,
                    run_liveness=True,
                    low_light_boost=cfg.low_light_boost,
                )
                best_pct = max(best_pct, analysis.confidence_pct)
                unlocked, prog, _ = liveness.update(analysis)
                if analysis.face_found and analysis.is_owner and prog > 0.3:
                    deadline = max(deadline, time.monotonic() + 3.0)

                # Track real stranger/spoof attempts separately from empty-chair timeouts
                if analysis.face_found and analysis.spoof_suspected:
                    saw_stranger_or_spoof = True
                    spoof_frames += 1
                    last_spoof_reason = analysis.spoof_reason or "màn hình / video giả"
                    # Fast fail on confirmed phone/video/photo presentation attack (4 frames ~0.25s)!
                    if spoof_frames >= 4:
                        if cfg.capture_intruders:
                            self._save_winlogon_intruder(
                                pkt.frame_bgr, analysis.bbox, analysis.confidence_pct, "SPOOF"
                            )
                        self._log(
                            f"CANH BAO BAO MAT: Chan gia mao tren Win+L ({last_spoof_reason}, real={analysis.pad_real_prob:.3f})!"
                        )
                        lock_msg = self._record_failed_attempt(sid_key)
                        reason_out = (
                            lock_msg
                            if "Tạm khóa" in lock_msg or "Chờ 15 giây" in lock_msg
                            else f"⚠ Từ chối giả mạo ({last_spoof_reason}) — Đã lưu ảnh!"
                        )
                        return {
                            "ok": False,
                            "verified": False,
                            "reason": reason_out,
                            "spoof_blocked": True,
                            "empty_timeout": False,
                        }
                elif analysis.face_found and not analysis.is_owner:
                    spoof_frames = max(0, spoof_frames - 1)
                    saw_stranger_or_spoof = True
                    if cfg.capture_intruders:
                        if stranger_since is None:
                            stranger_since = now_loop
                        elif (now_loop - stranger_since) >= 1.5:
                            self._save_winlogon_intruder(
                                pkt.frame_bgr, analysis.bbox, analysis.confidence_pct, "INTRUDER"
                            )
                else:
                    spoof_frames = max(0, spoof_frames - 1)
                    stranger_since = None

                if unlocked:
                    self._failed_attempts[sid_key] = 0
                    self._lockout_until.pop(sid_key, None)
                    elapsed_ms = int(round((time.perf_counter() - t_start) * 1000.0))
                    return {
                        "ok": True,
                        "verified": True,
                        "confidence": analysis.confidence_pct,
                        "elapsed_ms": elapsed_ms,
                        "low_light_enhanced": analysis.low_light_enhanced,
                        "blur_compensated": analysis.blur_compensated,
                        "domain": vault.get("domain", "."),
                        "username": vault.get("username", ""),
                        "sid": vault.get("sid", sid),
                        "dpapi_b64": vault.get("dpapi_b64", ""),
                    }

            return {"ok": False, "verified": False, "reason": "Đã hủy quét FaceID"}
        finally:
            cam.stop()
            self._camera_on = False


def main() -> int:
    strict = "--strict-acl" in sys.argv
    print(f"[FaceLockAuthService] Dang lang nghe tren {DEFAULT_PIPE_NAME} (strict_acl={strict})...")
    server = FaceLockAuthServer(strict_acl=strict)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
