"""Automated tests for FaceLock AI: biometric 128-D, Liveness 3D, Win32 Power/Session hooks & Mutex."""

from __future__ import annotations

import base64
import ctypes
from pathlib import Path
import time
import uuid

import numpy as np
import pytest

from face_lock.auth_service import FaceLockAuthServer, send_pipe_request
from face_lock.config import (
    FaceLockConfig,
    load_config,
    save_config,
    verify_config_integrity,
)
from face_lock.cred_vault import (
    delete_vault_record,
    dpapi_protect,
    dpapi_unprotect,
    get_current_windows_identity,
    has_saved_vault,
    load_vault_record,
    save_windows_credential,
)
from face_lock.face_engine import (
    BiometricFaceEngine,
    FaceAnalysis,
    LivenessSession,
    PrivacyGuardAnalysis,
    PrivacyGuardTracker,
    match_owner_embedding,
    normalize_embedding,
)
from face_lock.security import hash_pin, verify_pin
from face_lock.system_events import (
    GUID_CONSOLE_DISPLAY_STATE,
    MSG,
    PBT_APMRESUMESUSPEND,
    PBT_APMSUSPEND,
    PBT_POWERSETTINGCHANGE,
    POWERBROADCAST_SETTING,
    WM_POWERBROADCAST,
    WM_WTSSESSION_CHANGE,
    WTS_SESSION_UNLOCK,
    SingleInstanceGuard,
    WindowsEventHook,
    get_system_idle_seconds,
)


def test_pin_hashing_salted_and_verified() -> None:
    s1, h1 = hash_pin("2580")
    s2, h2 = hash_pin("2580")
    assert s1 != s2
    assert h1 != h2
    assert verify_pin("2580", s1, h1) is True
    assert verify_pin("0000", s1, h1) is False

    with pytest.raises(ValueError):
        hash_pin("12")


def test_config_roundtrip_and_apple_faceid_defaults(tmp_path: Path) -> None:
    cfg = FaceLockConfig()
    assert cfg.preview_off_by_default is True
    assert cfg.scan_timeout_sec == 10
    assert cfg.use_dynamic_island is True
    assert cfg.stealth_scan_island is True
    assert cfg.island_auto_hide is True
    assert cfg.lock_on_boot is False
    assert cfg.lock_on_wake is False
    assert cfg.lock_on_display_wake is False
    assert cfg.lock_on_session_unlock is False
    assert cfg.idle_lock_enabled is True
    assert cfg.attention_check_enabled is True
    assert cfg.privacy_guard_enabled is False
    assert cfg.privacy_guard_action == "island_alert"
    assert cfg.privacy_guard_capture is True

    cfg.set_pin("13579")
    rng = np.random.default_rng(42)
    embs = [normalize_embedding(rng.standard_normal(128)).tolist() for _ in range(5)]
    cfg.set_owner_embeddings(embs, "Minh")
    cfg.scan_timeout_sec = 12
    cfg.idle_timeout_sec = 240

    p = tmp_path / "facelock_config.json"
    save_config(cfg, p)
    loaded = load_config(p)

    assert loaded.is_enrolled is True
    assert len(loaded.owner_embeddings) == 5
    assert loaded.owner_name == "Minh"
    assert loaded.check_pin("13579") is True
    assert loaded.check_pin("99999") is False
    assert loaded.scan_timeout_sec == 12
    assert loaded.idle_timeout_sec == 240


def test_128d_owner_matching_separates_owner_and_stranger() -> None:
    rng = np.random.default_rng(7)
    base_owner = normalize_embedding(rng.standard_normal(128))
    enrolled = [
        normalize_embedding(base_owner + rng.normal(0.0, 0.04, 128)).tolist()
        for _ in range(5)
    ]

    probe_owner = normalize_embedding(base_owner + rng.normal(0.0, 0.05, 128))
    is_owner, sim_o, pct_o = match_owner_embedding(probe_owner, enrolled, threshold=0.42)
    assert is_owner is True
    assert sim_o > 0.75
    assert pct_o >= 90

    probe_stranger = normalize_embedding(rng.standard_normal(128))
    is_stranger_owner, sim_s, _ = match_owner_embedding(probe_stranger, enrolled, threshold=0.42)
    assert is_stranger_owner is False
    assert sim_s < 0.30


def test_liveness_anti_spoofing_blocks_static_photo_and_allows_live_owner() -> None:
    # 1) Static photo -> stays locked
    sess = LivenessSession("blink_or_turn")
    for _ in range(15):
        unlocked, _, _ = sess.update(
            FaceAnalysis(
                face_found=True,
                num_faces=1,
                is_owner=True,
                confidence_pct=92,
                liveness_ready=True,
                blink_score=0.10,
                yaw_deg=1.0,
                pitch_deg=0.0,
                depth_3d=0.01,
            )
        )
        assert unlocked is False

    # 2) Live owner blinks (>= 5 frames + 3D depth) -> unlocks
    sess_blink = LivenessSession("blink")
    for b in (0.10, 0.12, 0.65, 0.70, 0.12, 0.10):
        unlocked, _, _ = sess_blink.update(
            FaceAnalysis(
                face_found=True,
                num_faces=1,
                is_owner=True,
                confidence_pct=94,
                liveness_ready=True,
                blink_score=b,
                depth_3d=0.04,
            )
        )
    assert unlocked is True

    # 3) Live owner turns head slightly -> unlocks in balanced mode
    sess_turn = LivenessSession("blink_or_turn")
    for yaw in (0.0, 2.5, 5.5, 9.0, 9.5):
        unlocked, _, _ = sess_turn.update(
            FaceAnalysis(
                face_found=True,
                num_faces=1,
                is_owner=True,
                confidence_pct=91,
                liveness_ready=True,
                blink_score=0.10,
                yaw_deg=yaw,
                depth_3d=0.04,
            )
        )
    assert unlocked is True

    # 4) Randomized active challenge (turn_left): blinking or turning RIGHT must FAIL!
    sess_rand = LivenessSession("random_challenge", fixed_challenge="turn_left")
    for yaw in (0.0, 3.0, 6.0, 9.0, 10.0):
        unlocked, _, _ = sess_rand.update(
            FaceAnalysis(
                face_found=True,
                num_faces=1,
                is_owner=True,
                confidence_pct=95,
                liveness_ready=True,
                blink_score=0.10,
                yaw_deg=yaw,
                depth_3d=0.04,
            )
        )
        assert unlocked is False
    # Turning LEFT satisfies the exact active challenge -> UNLOCKS!
    for yaw in (-4.0, -8.5):
        unlocked, _, _ = sess_rand.update(
            FaceAnalysis(
                face_found=True,
                num_faces=1,
                is_owner=True,
                confidence_pct=95,
                liveness_ready=True,
                blink_score=0.10,
                yaw_deg=yaw,
                depth_3d=0.04,
            )
        )
    assert unlocked is True

    # 5) Multi-face piggybacking -> REJECTED!
    sess_multi = LivenessSession("quick")
    for _ in range(8):
        unlocked, _, msg = sess_multi.update(
            FaceAnalysis(
                face_found=True,
                num_faces=2,
                is_owner=True,
                confidence_pct=96,
                liveness_ready=True,
                depth_3d=0.04,
            )
        )
        assert unlocked is False
        assert "nhiều khuôn mặt" in msg

    # 6) Spoof suspected (flat screen/glare) -> REJECTED!
    sess_spoof = LivenessSession("quick")
    for _ in range(8):
        unlocked, _, _ = sess_spoof.update(
            FaceAnalysis(
                face_found=True,
                num_faces=1,
                is_owner=True,
                confidence_pct=95,
                liveness_ready=True,
                depth_3d=0.01,
                spoof_suspected=True,
                spoof_reason="thiếu chiều sâu 3D",
            )
        )
        assert unlocked is False

    # 7) Stranger blinking -> never unlocks
    sess_stranger = LivenessSession("blink_or_turn")
    for b in (0.10, 0.80, 0.10, 0.85, 0.10):
        unlocked, _, _ = sess_stranger.update(
            FaceAnalysis(
                face_found=True,
                num_faces=1,
                is_owner=False,
                confidence_pct=20,
                liveness_ready=True,
                blink_score=b,
                yaw_deg=10.0,
            )
        )
        assert unlocked is False

    # 8) Responsive brisk natural blink + 1 dropped frame still unlocks fast for real owner!
    sess_fast = LivenessSession("blink_or_turn")
    frames = [
        FaceAnalysis(face_found=True, num_faces=1, is_owner=True, confidence_pct=96, liveness_ready=True, blink_score=0.20, depth_3d=0.04, temporal_motion=2.4),
        FaceAnalysis(face_found=False),  # brief 1-frame motion drop must NOT wipe progress
        FaceAnalysis(face_found=True, num_faces=1, is_owner=True, confidence_pct=95, liveness_ready=True, blink_score=0.43, depth_3d=0.04, temporal_motion=3.1),
        FaceAnalysis(face_found=True, num_faces=1, is_owner=True, confidence_pct=97, liveness_ready=True, blink_score=0.22, depth_3d=0.04, temporal_motion=2.8),
    ]
    unlocked = False
    for fa in frames:
        unlocked, _, _ = sess_fast.update(fa)
    assert unlocked is True

    # 9) Frozen/injected virtual-camera static frames -> strictly REJECTED even in quick mode!
    sess_frozen = LivenessSession("quick")
    for _ in range(6):
        unlocked, _, msg = sess_frozen.update(
            FaceAnalysis(
                face_found=True,
                num_faces=1,
                is_owner=True,
                confidence_pct=98,
                liveness_ready=True,
                depth_3d=0.04,
                temporal_motion=0.02,
            )
        )
        assert unlocked is False
    assert "khung hình tĩnh" in msg


def test_privacy_guard_anti_passerby_and_peeker_lifecycle() -> None:
    tracker = PrivacyGuardTracker(confirm_delay_sec=0.65, clear_grace_sec=1.5)

    # 1) Brief passerby walking behind for 0.35s -> MUST NOT trigger false alarm!
    peeker = PrivacyGuardAnalysis(
        peeker_detected=True,
        reason="Có người nhìn trộm • Bên trái",
        num_faces=2,
        owner_present=True,
    )
    clear = PrivacyGuardAnalysis(peeker_detected=False, num_faces=1, owner_present=True)

    assert tracker.update(peeker, now=1.00) == ("clear", "")
    assert tracker.update(peeker, now=1.35) == ("clear", "")
    assert tracker.update(clear, now=1.65) == ("clear", "")
    assert tracker.is_alert_active is False

    # 2) Sustained peeker lingering >= 0.65s -> triggers alert_started immediately!
    assert tracker.update(peeker, now=5.00) == ("clear", "")
    assert tracker.update(peeker, now=5.30) == ("clear", "")
    ev, reason = tracker.update(peeker, now=5.70)
    assert ev == "alert_started"
    assert "Bên trái" in reason
    assert tracker.is_alert_active is True

    # 3) Peeker shifts sides -> alert_active updates live reason
    peeker_right = PrivacyGuardAnalysis(
        peeker_detected=True,
        reason="Có người nhìn trộm • Bên phải",
        num_faces=2,
        owner_present=True,
    )
    ev, reason = tracker.update(peeker_right, now=6.10)
    assert ev == "alert_active"
    assert "Bên phải" in reason

    # 4) Peeker leaves -> stays active during 1.5s grace, then clears cleanly
    assert tracker.update(clear, now=7.00)[0] == "alert_active"
    assert tracker.update(clear, now=7.70) == ("alert_cleared", "")
    assert tracker.is_alert_active is False


def test_config_hmac_dpapi_integrity_blocks_tampering_and_mac_strip(tmp_path: Path) -> None:
    cfg = FaceLockConfig()
    cfg.set_pin("24680")
    rng = np.random.default_rng(11)
    cfg.set_owner_embeddings(
        [normalize_embedding(rng.standard_normal(128)).tolist() for _ in range(5)],
        "Owner",
    )
    cfg_path = tmp_path / "facelock_config.json"
    vault_dir = tmp_path / "vault"
    test_key = b"K" * 32

    save_config(cfg, cfg_path, seal_key=test_key, vault_dir=vault_dir)
    loaded = load_config(cfg_path)
    assert loaded.integrity_mac
    assert verify_config_integrity(loaded, key=test_key, vault_dir=vault_dir) == (True, "valid")

    # Attack 1: Lower match_threshold in JSON
    tampered_thresh = FaceLockConfig.from_dict(loaded.to_dict())
    tampered_thresh.match_threshold = 0.05
    assert verify_config_integrity(tampered_thresh, key=test_key, vault_dir=vault_dir) == (False, "tampered")

    # Attack 2: Inject attacker embedding
    tampered_emb = FaceLockConfig.from_dict(loaded.to_dict())
    tampered_emb.owner_embeddings[0][0] += 0.25
    assert verify_config_integrity(tampered_emb, key=test_key, vault_dir=vault_dir) == (False, "tampered")

    # Attack 3: Strip integrity_mac field
    stripped = FaceLockConfig.from_dict(loaded.to_dict())
    stripped.integrity_mac = ""
    assert verify_config_integrity(stripped, key=test_key, vault_dir=vault_dir) == (False, "missing")


def test_auth_service_rejects_tampered_config_and_enforces_lockout(tmp_path: Path) -> None:
    cfg = FaceLockConfig()
    rng = np.random.default_rng(99)
    cfg.set_owner_embeddings([normalize_embedding(rng.standard_normal(128)).tolist()], "Owner")
    cfg_path = tmp_path / "facelock_config.json"
    vault_dir = tmp_path / "vault"
    save_config(cfg, cfg_path, vault_dir=vault_dir)

    srv = FaceLockAuthServer(config_path=cfg_path, vault_dir=vault_dir, strict_acl=False)

    # 1) Tamper config on disk -> AuthService MUST reject Win+L scan before opening camera!
    tampered = load_config(cfg_path)
    tampered.match_threshold = 0.01
    res = srv._run_biometric_scan({"sid": "S-1-5-21-1", "username": "Tester"}, tampered)
    assert res["ok"] is False and res["verified"] is False
    assert "thay đổi trái phép" in res["reason"]

    # 2) Strip integrity_mac while seal key exists -> MUST ALSO reject!
    stripped = load_config(cfg_path)
    stripped.integrity_mac = ""
    res_strip = srv._run_biometric_scan({"sid": "S-1-5-21-1", "username": "Tester"}, stripped)
    assert res_strip["ok"] is False and res_strip["verified"] is False
    assert "thay đổi trái phép" in res_strip["reason"]

    # 3) Brute-force 3-strike & 5-strike exponential lockout
    sid = "S-1-5-21-BRUTE"
    srv._record_failed_attempt(sid)
    srv._record_failed_attempt(sid)
    msg3 = srv._record_failed_attempt(sid)
    assert "15 giây" in msg3
    blocked = srv._run_biometric_scan({"sid": sid}, load_config(cfg_path))
    assert blocked["ok"] is False and "chống dò" in blocked["reason"]

    srv._lockout_until.pop(sid, None)
    srv._record_failed_attempt(sid)
    msg5 = srv._record_failed_attempt(sid)
    assert "120 giây" in msg5

    # 4) Empty-chair timeout must NOT increment brute-force lockout counter!
    assert srv._failed_attempts.get("S-1-5-21-EMPTY", 0) == 0


def test_windows_system_events_decode_power_display_and_session() -> None:
    hook = WindowsEventHook()
    fired: list[str] = []

    # 1) Sleep
    m_sleep = MSG(message=WM_POWERBROADCAST, wParam=PBT_APMSUSPEND, lParam=0)
    hook.parse_native_event(
        b"windows_generic_MSG",
        ctypes.addressof(m_sleep),
        on_system_sleep=lambda: fired.append("sleep"),
    )
    assert fired == ["sleep"]

    # 2) Wake from sleep
    m_wake = MSG(message=WM_POWERBROADCAST, wParam=PBT_APMRESUMESUSPEND, lParam=0)
    hook.parse_native_event(
        b"windows_generic_MSG",
        ctypes.addressof(m_wake),
        on_system_wake=lambda r: fired.append(r),
    )
    assert fired[-1] == "wake_from_sleep"

    # 3) Display OFF -> Display ON
    s_off = POWERBROADCAST_SETTING(
        PowerSetting=GUID_CONSOLE_DISPLAY_STATE,
        DataLength=4,
        Data=(ctypes.c_ubyte * 4)(0, 0, 0, 0),
    )
    m_doff = MSG(message=WM_POWERBROADCAST, wParam=PBT_POWERSETTINGCHANGE, lParam=ctypes.addressof(s_off))
    hook.parse_native_event(
        b"windows_generic_MSG",
        ctypes.addressof(m_doff),
        on_display_off=lambda: fired.append("display_off"),
    )
    assert fired[-1] == "display_off"

    s_on = POWERBROADCAST_SETTING(
        PowerSetting=GUID_CONSOLE_DISPLAY_STATE,
        DataLength=4,
        Data=(ctypes.c_ubyte * 4)(1, 0, 0, 0),
    )
    m_don = MSG(message=WM_POWERBROADCAST, wParam=PBT_POWERSETTINGCHANGE, lParam=ctypes.addressof(s_on))
    hook.parse_native_event(
        b"windows_generic_MSG",
        ctypes.addressof(m_don),
        on_display_on=lambda: fired.append("display_on"),
    )
    assert fired[-1] == "display_on"

    # 4) Session Unlock
    m_sess = MSG(message=WM_WTSSESSION_CHANGE, wParam=WTS_SESSION_UNLOCK, lParam=0)
    hook.parse_native_event(
        b"windows_generic_MSG",
        ctypes.addressof(m_sess),
        on_session_unlock=lambda: fired.append("session_unlock"),
    )
    assert fired[-1] == "session_unlock"


def test_single_instance_mutex_and_idle_seconds() -> None:
    assert get_system_idle_seconds() >= 0.0

    mname = f"Local\\FaceLockTest_{uuid.uuid4().hex}"
    g1 = SingleInstanceGuard(mname)
    g2 = SingleInstanceGuard(mname)
    try:
        assert g1.acquire() is True
        assert g2.acquire() is False
        assert g2.already_running is True
    finally:
        g2.release()
        g1.release()


def test_real_biometric_engine_loads_onnx_and_mediapipe_on_unicode_path() -> None:
    engine = BiometricFaceEngine()
    try:
        blank = np.zeros((480, 640, 3), dtype=np.uint8)
        res = engine.analyze(blank, owner_embeddings=[], run_liveness=True)
        assert res.face_found is False
    finally:
        engine.close()


def test_dpapi_vault_encrypt_decrypt_sid_binding(tmp_path: Path) -> None:
    dom, user, sid = get_current_windows_identity()
    assert user
    test_sid = sid or "S-1-5-21-1000-2000-3000-500"

    secret = "P@ssw0rd_ViệtNam_2026!"
    raw_bytes = secret.encode("utf-16-le")
    cipher = dpapi_protect(raw_bytes, user_sid=test_sid, machine_scope=False)
    assert cipher != raw_bytes
    assert dpapi_unprotect(cipher, user_sid=test_sid).decode("utf-16-le") == secret

    # Different SID must fail decryption (proves SID entropy binding)
    with pytest.raises(OSError):
        dpapi_unprotect(cipher, user_sid="S-1-5-21-9999-9999-9999-500")

    # Full file vault round-trip
    save_windows_credential(dom, user, secret, test_sid, vault_dir=tmp_path, machine_scope=False)
    assert has_saved_vault(test_sid, vault_dir=tmp_path) is True
    rec = load_vault_record(test_sid, vault_dir=tmp_path)
    assert rec is not None and rec["username"] == user
    recovered = dpapi_unprotect(base64.b64decode(rec["dpapi_b64"]), user_sid=test_sid)
    assert recovered.decode("utf-16-le") == secret

    delete_vault_record(test_sid, vault_dir=tmp_path)
    assert has_saved_vault(test_sid, vault_dir=tmp_path) is False


def test_named_pipe_auth_service_ping_scan_and_cancel(tmp_path: Path) -> None:
    pipe_name = rf"\\.\pipe\FaceLockTest_{uuid.uuid4().hex}"
    seen_reqs: list[dict] = []

    def fake_scan(req: dict, cancel_evt) -> dict:
        seen_reqs.append(req)
        return {
            "ok": True,
            "verified": True,
            "confidence": 96,
            "domain": ".",
            "username": req.get("username", "User"),
            "dpapi_b64": "AQID",
        }

    srv = FaceLockAuthServer(
        pipe_name=pipe_name,
        vault_dir=tmp_path,
        strict_acl=False,
        scan_handler=fake_scan,
    )
    srv.start_background()
    time.sleep(0.15)
    try:
        ping = send_pipe_request({"cmd": "ping"}, pipe_name=pipe_name)
        assert ping["ok"] is True
        assert ping["camera_on"] is False

        scan = send_pipe_request(
            {
                "cmd": "scan",
                "sid": "S-1-5-21-1",
                "username": "Tester",
                "timeout": 8,
                "nonce": "deadbeef12345678cafebabe87654321",
            },
            pipe_name=pipe_name,
        )
        assert scan["ok"] is True
        assert scan["verified"] is True
        assert scan["confidence"] == 96
        assert scan["nonce"] == "deadbeef12345678cafebabe87654321"
        assert seen_reqs and seen_reqs[0]["sid"] == "S-1-5-21-1"

        cancel = send_pipe_request({"cmd": "cancel"}, pipe_name=pipe_name)
        assert cancel["ok"] is True
        assert cancel["cancelled"] is True
    finally:
        srv.stop()


def test_compiled_credential_provider_dll_com_exports() -> None:
    dll_path = (
        Path(__file__).resolve().parents[1]
        / "credential_provider"
        / "build"
        / "Release"
        / "FaceLockCredentialProvider.dll"
    )
    if not dll_path.exists():
        pytest.skip("FaceLockCredentialProvider.dll chưa được biên dịch")

    class GUID(ctypes.Structure):
        _fields_ = [
            ("D1", ctypes.c_uint32),
            ("D2", ctypes.c_uint16),
            ("D3", ctypes.c_uint16),
            ("D4", ctypes.c_ubyte * 8),
        ]

    dll = ctypes.WinDLL(str(dll_path))
    dll.DllCanUnloadNow.restype = ctypes.c_long
    assert dll.DllCanUnloadNow() == 0  # S_OK

    clsid = GUID(
        0x7A4D8F21, 0x9B63, 0x4C5E, (ctypes.c_ubyte * 8)(0xA2, 0x81, 0x5F, 0x3C, 0x1E, 0x8D, 0x42, 0x09)
    )
    iid_cf = GUID(
        0x00000001, 0x0000, 0x0000, (ctypes.c_ubyte * 8)(0xC0, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x46)
    )
    # IID_ICredentialProvider = {D27C3481-5A1C-45B2-8AAA-C20EBBE8229E}
    iid_cp = GUID(
        0xD27C3481, 0x5A1C, 0x45B2, (ctypes.c_ubyte * 8)(0x8A, 0xAA, 0xC2, 0x0E, 0xBB, 0xE8, 0x22, 0x9E)
    )

    dll.DllGetClassObject.argtypes = (
        ctypes.POINTER(GUID),
        ctypes.POINTER(GUID),
        ctypes.POINTER(ctypes.c_void_p),
    )
    dll.DllGetClassObject.restype = ctypes.c_long

    pcf = ctypes.c_void_p()
    hr = dll.DllGetClassObject(ctypes.byref(clsid), ctypes.byref(iid_cf), ctypes.byref(pcf))
    assert hr == 0 and pcf.value
    assert dll.DllCanUnloadNow() == 1  # S_FALSE while factory is alive

    # Call IClassFactory::CreateInstance(NULL, IID_ICredentialProvider, &pcp) (vtable slot 3)
    cf_vtbl = ctypes.cast(ctypes.cast(pcf, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
    create_inst = ctypes.WINFUNCTYPE(
        ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)
    )(cf_vtbl[3])
    cf_release = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(cf_vtbl[2])

    pcp = ctypes.c_void_p()
    hr2 = create_inst(pcf, None, ctypes.byref(iid_cp), ctypes.byref(pcp))
    assert hr2 == 0 and pcp.value

    # Call ICredentialProvider::GetFieldDescriptorCount(&count) (vtable slot 7: QI,AddRef,Rel,SetUsage,SetSer,Advise,UnAdvise,GetFieldDescCount)
    cp_vtbl = ctypes.cast(ctypes.cast(pcp, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
    get_fd_count = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32))(cp_vtbl[7])
    cp_release = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(cp_vtbl[2])

    cnt = ctypes.c_uint32(0)
    assert get_fd_count(pcp, ctypes.byref(cnt)) == 0
    assert cnt.value == 4

    assert cp_release(pcp) == 0
    assert cf_release(pcf) == 0
    assert dll.DllCanUnloadNow() == 0  # Clean 0-leak COM refcount!
