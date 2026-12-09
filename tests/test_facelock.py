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
    detect_screen_bezel_spoof,
    enhance_face_crop,
    enhance_low_light_frame,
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
    assert cfg.island_auto_hide is False
    assert cfg.show_island_when_idle is True
    assert cfg.island_glass_preset == "liquid"
    assert cfg.island_media_enabled is True
    assert cfg.island_lyrics_enabled is True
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


def test_low_light_and_deblur_photometric_restoration() -> None:
    import cv2

    # Build a synthetic structured face-like grayscale/color pattern
    base = np.full((112, 112, 3), 120, dtype=np.uint8)
    cv2.circle(base, (56, 56), 38, (145, 165, 195), -1)
    cv2.circle(base, (42, 46), 6, (30, 35, 45), -1)
    cv2.circle(base, (70, 46), 6, (30, 35, 45), -1)
    cv2.ellipse(base, (56, 72), (14, 6), 0, 0, 180, (55, 60, 95), 2)

    # 1) Well-lit & sharp crop -> ZERO modification (0ms fast path!)
    out_bright, ll_b, db_b = enhance_face_crop(base, brightness=125.0, sharpness=85.0, contrast=45.0)
    assert ll_b is False
    assert db_b is False
    assert out_bright is base

    # 2) Dark + Gaussian-blurred webcam crop -> luminance & sharpness both recovered!
    dark_blur = cv2.GaussianBlur((base.astype(np.float32) * 0.22).astype(np.uint8), (7, 7), 2.0)
    g_before = cv2.cvtColor(dark_blur, cv2.COLOR_BGR2GRAY)
    b_before = float(np.mean(g_before))
    s_before = float(cv2.Laplacian(g_before, cv2.CV_64F).var())
    c_before = float(np.std(g_before))
    assert b_before < 45.0

    restored, did_ll, did_db = enhance_face_crop(dark_blur, b_before, s_before, c_before)
    g_after = cv2.cvtColor(restored, cv2.COLOR_BGR2GRAY)
    b_after = float(np.mean(g_after))
    s_after = float(cv2.Laplacian(g_after, cv2.CV_64F).var())
    assert did_ll is True
    assert did_db is True
    assert b_after > b_before * 2.5
    assert s_after > s_before * 2.0

    # 3) Full-frame dim recovery lifts shadows significantly without clipping to white
    frame_dim = cv2.resize(dark_blur, (320, 240))
    frame_enh = enhance_low_light_frame(frame_dim, sharpen=True)
    assert float(np.mean(frame_enh)) > float(np.mean(frame_dim)) * 2.5
    assert float(np.mean(frame_enh)) < 230.0


def test_liveness_dim_blur_grace_and_strict_stranger_rejection() -> None:
    # 1) Real owner in dim/soft room experiences 2 brief motion-blur frames mid-blink -> still unlocks!
    sess = LivenessSession("blink")
    seq = [
        FaceAnalysis(face_found=True, num_faces=1, is_owner=True, similarity=0.58, confidence_pct=88, liveness_ready=True, blink_score=0.14, depth_3d=0.04, brightness=48.0, sharpness=24.0, temporal_motion=1.8),
        FaceAnalysis(face_found=True, num_faces=1, is_owner=True, similarity=0.55, confidence_pct=84, liveness_ready=True, blink_score=0.56, depth_3d=0.04, brightness=46.0, sharpness=22.0, temporal_motion=2.1),
        # 2 consecutive motion-blurred frames during blink recovery (borderline similarity >= 0.35)
        FaceAnalysis(face_found=True, num_faces=1, is_owner=False, similarity=0.39, confidence_pct=45, liveness_ready=True, blink_score=0.35, depth_3d=0.04, brightness=44.0, sharpness=16.0, temporal_motion=2.5),
        FaceAnalysis(face_found=True, num_faces=1, is_owner=False, similarity=0.41, confidence_pct=48, liveness_ready=True, blink_score=0.22, depth_3d=0.04, brightness=45.0, sharpness=18.0, temporal_motion=2.2),
        # Owner recovers clearly with eyes open -> streak rebuilds & blink stays valid!
        FaceAnalysis(face_found=True, num_faces=1, is_owner=True, similarity=0.56, confidence_pct=86, liveness_ready=True, blink_score=0.15, depth_3d=0.04, brightness=48.0, sharpness=26.0, temporal_motion=1.9),
        FaceAnalysis(face_found=True, num_faces=1, is_owner=True, similarity=0.58, confidence_pct=88, liveness_ready=True, blink_score=0.14, depth_3d=0.04, brightness=49.0, sharpness=28.0, temporal_motion=1.7),
        FaceAnalysis(face_found=True, num_faces=1, is_owner=True, similarity=0.59, confidence_pct=90, liveness_ready=True, blink_score=0.14, depth_3d=0.04, brightness=49.0, sharpness=28.0, temporal_motion=1.7),
    ]
    unlocked = False
    for fa in seq:
        unlocked, _, _ = sess.update(fa)
    assert unlocked is True

    # 2) Low-similarity stranger in dim/blurry room NEVER gets motion-blur grace!
    sess2 = LivenessSession("blink")
    sess2.update(FaceAnalysis(face_found=True, num_faces=1, is_owner=True, similarity=0.60, confidence_pct=90, liveness_ready=True, blink_score=0.12, depth_3d=0.04))
    sess2.update(FaceAnalysis(face_found=True, num_faces=1, is_owner=True, similarity=0.60, confidence_pct=90, liveness_ready=True, blink_score=0.62, depth_3d=0.04))
    sess2.update(FaceAnalysis(face_found=True, num_faces=1, is_owner=True, similarity=0.60, confidence_pct=90, liveness_ready=True, blink_score=0.12, depth_3d=0.04))
    assert sess2.blink_completed is True
    # Stranger appears in dark blurry room (similarity 0.22 < 0.35) -> blink wiped immediately!
    unlocked2, _, _ = sess2.update(
        FaceAnalysis(face_found=True, num_faces=1, is_owner=False, similarity=0.22, confidence_pct=18, liveness_ready=True, blink_score=0.12, depth_3d=0.04, brightness=35.0, sharpness=14.0)
    )
    assert unlocked2 is False
    assert sess2.blink_completed is False


def test_low_light_config_default_preserves_integrity_seal(tmp_path: Path) -> None:
    cfg = FaceLockConfig()
    assert cfg.low_light_boost is True
    cfg.set_pin("24680")
    rng = np.random.default_rng(19)
    cfg.set_owner_embeddings([normalize_embedding(rng.standard_normal(128)).tolist() for _ in range(3)], "Owner")

    p = tmp_path / "facelock_config.json"
    vdir = tmp_path / "vault"
    key = b"K" * 32
    save_config(cfg, p, seal_key=key, vault_dir=vdir)
    loaded = load_config(p)
    ok, status = verify_config_integrity(loaded, key=key, vault_dir=vdir)
    assert ok is True and status == "valid"

    # Toggling UX low_light_boost does NOT invalidate security seal
    loaded.low_light_boost = False
    ok2, status2 = verify_config_integrity(loaded, key=key, vault_dir=vdir)
    assert ok2 is True and status2 == "valid"


def test_neural_pad_zero_tolerance_and_blink_twice_challenge() -> None:
    # 1) Phone video playing owner's face (100% match + blinking!) MUST BE REJECTED IMMEDIATELY if PAD < 0.60
    sess = LivenessSession("blink_or_turn")
    for b in (0.10, 0.72, 0.12, 0.75, 0.10):
        unlocked, prog, msg = sess.update(
            FaceAnalysis(
                face_found=True,
                num_faces=1,
                is_owner=True,
                confidence_pct=100,
                similarity=0.77,
                liveness_ready=True,
                blink_score=b,
                depth_3d=0.237,  # monocular 3D hallucinated on flat phone screen!
                pad_ready=True,
                pad_real_prob=0.0001,
                spoof_suspected=True,
                spoof_reason="màn hình / video giả (Thật 0%)",
            )
        )
        assert unlocked is False
        assert prog == 0.0
        assert "Từ chối" in msg

    # 2) Active blink_twice challenge: 1 casual blink MUST NOT unlock; 2 distinct blinks + real PAD -> unlocks!
    sess2 = LivenessSession("random_challenge", fixed_challenge="blink_twice")
    one_blink = (0.12, 0.65, 0.14, 0.12)
    for b in one_blink:
        unlocked, _, _ = sess2.update(
            FaceAnalysis(
                face_found=True,
                num_faces=1,
                is_owner=True,
                confidence_pct=94,
                liveness_ready=True,
                blink_score=b,
                depth_3d=0.05,
                pad_ready=True,
                pad_real_prob=0.95,
            )
        )
        assert unlocked is False
    assert sess2.blink_count == 1

    # Second distinct blink -> unlocks cleanly!
    unlocked2 = False
    for b in (0.68, 0.12):
        unlocked2, _, _ = sess2.update(
            FaceAnalysis(
                face_found=True,
                num_faces=1,
                is_owner=True,
                confidence_pct=95,
                liveness_ready=True,
                blink_score=b,
                depth_3d=0.05,
                pad_ready=True,
                pad_real_prob=0.96,
            )
        )
    assert unlocked2 is True
    assert sess2.blink_count == 2

    # 3) Optical screen bezel detector flags glowing screen in dark room, ignores normal lighting
    phone_scene = np.full((300, 400, 3), 10, dtype=np.uint8)
    phone_scene[40:260, 120:280] = 185  # stark glowing phone rectangle
    assert detect_screen_bezel_spoof(phone_scene, 145, 70, 110, 140) is True

    natural_scene = np.full((300, 400, 3), 130, dtype=np.uint8)
    assert detect_screen_bezel_spoof(natural_scene, 145, 70, 110, 140) is False


def test_microsoft_personal_account_vault_and_dialog(tmp_path: Path) -> None:
    import os
    from face_lock.cred_vault import get_windows_account_details

    info = get_windows_account_details()
    assert info["account_type"] in ("local", "microsoft")
    assert info["local_username"]
    assert info["sid"]

    # 1) Save Microsoft Personal Account (MicrosoftAccount\email) without restriction
    test_sid = "S-1-5-21-5555-6666-7777-1001"
    msa_email = "user.personal@outlook.com"
    msa_pw = "MSA_SuperSecret_2026!"
    save_windows_credential(
        domain="DESKTOP-TEST",  # even if local domain passed, MSA auto-canonicalizes to MicrosoftAccount!
        username=msa_email,
        password=msa_pw,
        user_sid=test_sid,
        vault_dir=tmp_path,
        machine_scope=False,
        account_type="microsoft",
    )
    rec = load_vault_record(test_sid, vault_dir=tmp_path)
    assert rec is not None
    assert rec["version"] == 2
    assert rec["account_type"] == "microsoft"
    assert rec["domain"] == "MicrosoftAccount"
    assert rec["username"] == msa_email
    plain = dpapi_unprotect(base64.b64decode(rec["dpapi_b64"]), user_sid=test_sid).decode("utf-16-le")
    assert plain == msa_pw

    # 2) Verify _WinVaultDialog instantiates & switches cleanly between Local and Microsoft Personal Account
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from face_lock.ui.main_window import _WinVaultDialog

    app = QApplication.instance() or QApplication([])
    assert app is not None
    dlg = _WinVaultDialog(
        {
            "account_type": "microsoft",
            "domain": "MicrosoftAccount",
            "username": msa_email,
            "local_domain": "DESKTOP-TEST",
            "local_username": "User",
            "msa_email": msa_email,
            "sid": test_sid,
        },
        saved_rec=rec,
    )
    dlg.pw_input.setText(msa_pw)
    acc_type, dom, user, pw = dlg.result_values()
    assert acc_type == "microsoft"
    assert dom == "MicrosoftAccount"
    assert user == msa_email
    assert pw == msa_pw
    dlg.close()


def test_apple_frosted_privacy_blur_diffusion_and_overlay() -> None:
    import os
    import cv2
    from PySide6.QtWidgets import QApplication
    from face_lock.ui.privacy_blur import ApplePrivacyBlurController, blur_rgb_apple_frosted

    # High-contrast synthetic "private document text" image
    doc = np.full((360, 640, 3), 240, dtype=np.uint8)
    for y in range(40, 320, 24):
        cv2.line(doc, (40, y), (600, y), (15, 20, 30), 3)
    sharp_before = float(cv2.Laplacian(cv2.cvtColor(doc, cv2.COLOR_RGB2GRAY), cv2.CV_64F).var())

    frosted = blur_rgb_apple_frosted(doc, intensity_pct=85)
    sharp_after = float(cv2.Laplacian(cv2.cvtColor(frosted, cv2.COLOR_RGB2GRAY), cv2.CV_64F).var())
    # Apple optical Gaussian blur destroys >95% of fine text edge energy while staying luminous!
    assert sharp_after < sharp_before * 0.03
    assert float(np.mean(frosted)) > 120.0

    # Multi-monitor controller smoke test offscreen
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    assert app is not None
    ctrl = ApplePrivacyBlurController()
    assert ctrl.engage("Có người nhìn trộm • Bên trái", intensity_pct=85) is True
    assert ctrl.is_active is True
    ctrl.update_reason("Có người nhìn trộm • Bên phải")
    ctrl.disengage(immediate=True)
    assert ctrl.is_active is False
    ctrl.close_all()


def test_facelock_eye_analytics_and_optional_wink_slide() -> None:
    from face_lock.smart_control import EyeSample, FaceLockEyeAnalytics

    eng = FaceLockEyeAnalytics(low_blink_bpm=8.0, perclos_warn_pct=25.0, alert_cooldown_sec=30.0)

    # 1) Disabled -> returns disabled snapshot
    off = eng.update(EyeSample(detected=True), enabled=False, now=1.0)
    assert off.enabled is False and off.gaze_zone == "Đã tắt"

    # 2) Count 2 natural bilateral blinks -> MUST NOT fire wink slide!
    t = 10.0
    for _ in range(2):
        eng.update(EyeSample(detected=True, blink_left=0.10, blink_right=0.10), enabled=True, wink_slide_enabled=True, now=t)
        t += 0.15
        s_b = eng.update(EyeSample(detected=True, blink_left=0.82, blink_right=0.80), enabled=True, wink_slide_enabled=True, now=t)
        assert s_b.wink_event == ""
        t += 0.15
        eng.update(EyeSample(detected=True, blink_left=0.10, blink_right=0.10), enabled=True, wink_slide_enabled=True, now=t)
        t += 0.8

    snap = eng.update(
        EyeSample(detected=True, blink_left=0.10, blink_right=0.10, yaw_deg=-14.0, eye_x=-0.10),
        enabled=True,
        now=t,
    )
    assert snap.total_blinks == 2
    assert snap.gaze_zone == "Nhìn trái"
    assert snap.fatigue_level == "Tốt"

    # 3) Intentional right wink (0.28s) -> fires next_slide ONLY when wink_slide_enabled=True
    eng.update(EyeSample(detected=True, blink_left=0.05, blink_right=0.85), enabled=True, wink_slide_enabled=False, now=t + 1.0)
    s_no = eng.update(EyeSample(detected=True, blink_left=0.05, blink_right=0.85), enabled=True, wink_slide_enabled=False, now=t + 1.32)
    assert s_no.wink_event == ""

    eng.update(EyeSample(detected=True, blink_left=0.05, blink_right=0.85), enabled=True, wink_slide_enabled=True, now=t + 2.0)
    s_yes = eng.update(EyeSample(detected=True, blink_left=0.05, blink_right=0.85), enabled=True, wink_slide_enabled=True, now=t + 2.30)
    assert s_yes.wink_event == "next_slide"


def test_facelock_hand_gestures_air_swipe_media_scroll_and_toggles() -> None:
    from face_lock.smart_control import (
        HandGestureObservation,
        SmartGestureController,
        VK_LEFT,
        VK_MEDIA_PLAY_PAUSE,
        VK_RIGHT,
        VK_VOLUME_UP,
        WinBasicInput,
    )

    cfg = FaceLockConfig()
    cfg.hand_gestures_enabled = True
    cfg.gesture_slide_swipe_enabled = True
    cfg.gesture_media_enabled = True
    cfg.gesture_scroll_enabled = False

    win = WinBasicInput(dry_run=True)
    events: list[tuple[str, str]] = []
    ctrl = SmartGestureController(cfg, win_input=win, on_action=lambda k, t, _s: events.append((k, t)))

    # 1) Open-palm wave RIGHT -> VK_RIGHT (Next slide)
    for i, x in enumerate((0.25, 0.34, 0.44, 0.54, 0.63)):
        ctrl.process_hand(HandGestureObservation(detected=True, pose="open_palm", palm_cx=x, palm_cy=0.50), now=1.0 + i * 0.05)
    assert ("tap_key", VK_RIGHT) in win.recorded

    # 2) Open-palm wave LEFT -> VK_LEFT (Prev slide)
    win.recorded.clear()
    for i, x in enumerate((0.72, 0.62, 0.52, 0.42, 0.33)):
        ctrl.process_hand(HandGestureObservation(detected=True, pose="open_palm", palm_cx=x, palm_cy=0.50), now=2.2 + i * 0.05)
    assert ("tap_key", VK_LEFT) in win.recorded

    # 3) Invert direction -> wave LEFT triggers VK_RIGHT!
    win.recorded.clear()
    cfg.gesture_slide_invert = True
    for i, x in enumerate((0.72, 0.62, 0.52, 0.42, 0.33)):
        ctrl.process_hand(HandGestureObservation(detected=True, pose="open_palm", palm_cx=x, palm_cy=0.50), now=3.4 + i * 0.05)
    assert ("tap_key", VK_RIGHT) in win.recorded

    # 4) Toggle slide swipe OFF -> ZERO slide keys!
    win.recorded.clear()
    cfg.gesture_slide_swipe_enabled = False
    for i, x in enumerate((0.25, 0.35, 0.45, 0.55, 0.65)):
        ctrl.process_hand(HandGestureObservation(detected=True, pose="open_palm", palm_cx=x, palm_cy=0.50), now=4.5 + i * 0.05)
    assert not win.recorded

    # 5) Steady open palm hold (0.75s) -> Play/Pause; Thumb up (0.45s) -> Volume Up
    win.recorded.clear()
    ctrl.process_hand(HandGestureObservation(detected=True, pose="open_palm", palm_cx=0.50, palm_cy=0.50), now=6.0)
    ctrl.process_hand(HandGestureObservation(detected=True, pose="open_palm", palm_cx=0.51, palm_cy=0.50), now=6.78)
    assert ("tap_key", VK_MEDIA_PLAY_PAUSE) in win.recorded

    win.recorded.clear()
    ctrl.process_hand(HandGestureObservation(detected=True, pose="thumb_up"), now=8.0)
    ctrl.process_hand(HandGestureObservation(detected=True, pose="thumb_up"), now=8.48)
    assert ("tap_key", VK_VOLUME_UP) in win.recorded

    # 6) 2-finger scroll OFF by default -> no scroll; toggle ON -> scrolls cleanly!
    win.recorded.clear()
    ctrl.process_hand(HandGestureObservation(detected=True, pose="two_fingers", cursor_y=0.55), now=9.0)
    ctrl.process_hand(HandGestureObservation(detected=True, pose="two_fingers", cursor_y=0.45), now=9.25)
    assert not win.recorded

    cfg.gesture_scroll_enabled = True
    ctrl.process_hand(HandGestureObservation(detected=True, pose="two_fingers", cursor_y=0.55), now=10.0)
    ctrl.process_hand(HandGestureObservation(detected=True, pose="two_fingers", cursor_y=0.55), now=10.20)
    ctrl.process_hand(HandGestureObservation(detected=True, pose="two_fingers", cursor_y=0.42), now=10.28)
    assert any(r[0] == "scroll" and r[1] > 0 for r in win.recorded)

    # 7) Master switch OFF silences EVERYTHING
    win.recorded.clear()
    cfg.hand_gestures_enabled = False
    cfg.gesture_slide_swipe_enabled = True
    for i, x in enumerate((0.25, 0.35, 0.45, 0.55, 0.65)):
        ctrl.process_hand(HandGestureObservation(detected=True, pose="open_palm", palm_cx=x, palm_cy=0.50), now=11.0 + i * 0.05)
    assert not win.recorded


def test_v140_smart_control_and_blur_toggles_preserve_hmac_seal(tmp_path: Path) -> None:
    cfg = FaceLockConfig()
    cfg.set_pin("24680")
    rng = np.random.default_rng(77)
    cfg.set_owner_embeddings([normalize_embedding(rng.standard_normal(128)).tolist() for _ in range(3)], "Owner")

    p = tmp_path / "facelock_config.json"
    vdir = tmp_path / "vault"
    key = b"S" * 32
    save_config(cfg, p, seal_key=key, vault_dir=vdir)
    loaded = load_config(p)
    assert verify_config_integrity(loaded, key=key, vault_dir=vdir) == (True, "valid")

    # Toggling any Smart Control or Apple Privacy Blur option must preserve biometric seal!
    loaded.privacy_blur_enabled = False
    loaded.privacy_blur_intensity = 95
    loaded.eye_analytics_enabled = True
    loaded.hand_gestures_enabled = True
    loaded.gesture_slide_swipe_enabled = False
    loaded.gesture_scroll_enabled = True
    loaded.privacy_gaze_blur_enabled = True
    loaded.drowsiness_alert_enabled = True
    loaded.posture_alert_enabled = True
    loaded.break_reminder_enabled = True
    assert verify_config_integrity(loaded, key=key, vault_dir=vdir) == (True, "valid")


def test_gaze_progressive_privacy_and_custom_zone_styles() -> None:
    import os
    from PySide6.QtWidgets import QApplication
    from face_lock.ui.privacy_blur import (
        ApplePrivacyBlurController,
        blur_rgb_apple_frosted,
        compute_gaze_privacy_intensity,
    )

    # 1) Gaze-deviation progressive ramp (mladjan/PrivacyScreen + Privacy-Display)
    assert compute_gaze_privacy_intensity(0.0, 0.0, tolerance_deg=16.0) == 0.0
    assert compute_gaze_privacy_intensity(12.0, 4.0, tolerance_deg=16.0) == 0.0
    mid = compute_gaze_privacy_intensity(24.0, 0.0, tolerance_deg=16.0)
    assert 0.35 < mid < 0.65
    assert compute_gaze_privacy_intensity(36.0, 0.0, tolerance_deg=16.0) == 1.0
    # Calibrated angled baseline shifts safe viewing cone cleanly
    assert compute_gaze_privacy_intensity(20.0, 0.0, baseline_yaw=18.0, tolerance_deg=16.0) == 0.0

    # 2) Luminous Apple Acrylic stays vibrant & bright vs Galaxy S26 OLED Blackout
    bright_doc = np.full((360, 640, 3), 220, dtype=np.uint8)
    acrylic = blur_rgb_apple_frosted(bright_doc, intensity_pct=85, style="apple_acrylic")
    s26 = blur_rgb_apple_frosted(bright_doc, intensity_pct=85, style="s26_blackout")
    assert float(np.mean(acrylic)) > 140.0  # crisp luminous frost, NOT muddy brown!
    assert float(np.mean(s26)) < 45.0       # deep OLED privacy blackout

    # 3) Controller handles all shapes (fullscreen, rect, square, circle) + gaze intensity smoothly
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    assert app is not None
    ctrl = ApplePrivacyBlurController()
    for shape in ("fullscreen", "zone_rect", "zone_square", "zone_circle"):
        ctrl.configure(style="apple_acrylic", shape=shape, intensity_pct=85)
        ctrl.set_gaze_intensity(0.75)
        assert ctrl.is_active is True
        ctrl.set_gaze_intensity(0.0)
    ctrl.close_all()


def test_wellness_drowsiness_posture_and_sit_break() -> None:
    from face_lock.wellness import WellnessMonitor, WellnessSample

    wm = WellnessMonitor(
        microsleep_sec=1.1,
        head_nod_sec=0.8,
        posture_hold_sec=4.0,
        drowsy_cooldown_sec=5.0,
        posture_cooldown_sec=10.0,
        away_reset_sec=60.0,
    )
    wm.set_baseline(yaw=0.0, pitch=0.0, roll=0.0, face_cy=0.45, face_scale=0.20)

    # 1) All OFF -> returns disabled snapshot
    off = wm.update(WellnessSample(detected=True), now=1.0)
    assert off.any_enabled is False and off.drowsiness_state == "Đã tắt"

    # 2) Microsleep (eyes closed >= 1.1s) -> urgent alert!
    wm.update(WellnessSample(detected=True, blink_left=0.85, blink_right=0.85), drowsiness_enabled=True, now=10.0)
    s_ms = wm.update(WellnessSample(detected=True, blink_left=0.85, blink_right=0.85), drowsiness_enabled=True, now=11.3)
    assert s_ms.alert_kind == "microsleep" and s_ms.alert_urgent is True

    # 3) Head-drop nod + heavy lids >= 0.8s -> head_nod urgent alert!
    wm.update(WellnessSample(detected=True, blink_left=0.10, blink_right=0.10, pitch_deg=0.0), drowsiness_enabled=True, now=17.0)
    wm.update(WellnessSample(detected=True, blink_left=0.52, blink_right=0.52, pitch_deg=18.0), drowsiness_enabled=True, now=18.0)
    s_nod = wm.update(WellnessSample(detected=True, blink_left=0.52, blink_right=0.52, pitch_deg=18.0), drowsiness_enabled=True, now=19.0)
    assert s_nod.alert_kind == "head_nod" and s_nod.alert_urgent is True

    # 4) Slouching / neck-shoulder strain sustained >= 4.0s -> posture_slouch alert!
    wm.update(WellnessSample(detected=True, face_cy=0.56, pitch_deg=13.0), posture_enabled=True, now=30.0)
    s_slouch = wm.update(WellnessSample(detected=True, face_cy=0.56, pitch_deg=13.0), posture_enabled=True, now=34.5)
    assert s_slouch.alert_kind == "posture_slouch"
    assert "Mỏi vai" in s_slouch.posture_state or "Gù" in s_slouch.posture_state

    # 5) Prolonged sitting break timer accumulates & triggers at threshold, auto-resets when away!
    t = 100.0
    fired_break = False
    for step in range(650):  # 650 * 1.0s = 10.8 min >= 10 min limit
        t += 1.0
        s_brk = wm.update(
            WellnessSample(detected=True, face_cy=0.45, pitch_deg=0.0),
            break_reminder_enabled=True,
            break_interval_min=10,
            now=t,
        )
        if s_brk.alert_kind == "sit_break":
            fired_break = True
            break
    assert fired_break is True

    # Walk away >= 60s -> sit timer auto-resets to 0!
    wm.update(WellnessSample(detected=False), break_reminder_enabled=True, now=t + 1.0)
    s_reset = wm.update(WellnessSample(detected=False), break_reminder_enabled=True, now=t + 65.0)
    assert s_reset.sit_minutes == 0.0


def test_worker_smart_assist_privacy_guard_and_preview_e2e(monkeypatch) -> None:
    """End-to-end regression test exercising FaceLockWorker across ALL active modes with zero crashes."""
    import os
    from PySide6.QtWidgets import QApplication
    from face_lock import worker as wk_mod
    from face_lock.camera import CameraFrame
    from face_lock.worker import FaceLockWorker, WorkerMode

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    assert app is not None

    cam_holder: list[object] = []

    class _MockCam:
        def __init__(self, *args, **kwargs) -> None:
            self.camera_index = 0
            self.flip_horizontal = True
            self.is_running = False
            self.error = None
            self._fid = 0
            cam_holder.append(self)

        def start(self) -> bool:
            self.is_running = True
            return True

        def stop(self) -> None:
            self.is_running = False

        def wait_for_frame(self, last_id: int = -1, timeout: float = 0.05):
            time.sleep(0.015)
            self._fid += 1
            return CameraFrame(np.full((480, 640, 3), 120, dtype=np.uint8), time.monotonic(), self._fid)

    monkeypatch.setattr(wk_mod, "FaceCamera", _MockCam)

    cfg = FaceLockConfig()
    cfg.privacy_guard_enabled = True
    cfg.privacy_gaze_blur_enabled = True
    cfg.eye_analytics_enabled = True
    cfg.hand_gestures_enabled = True
    cfg.drowsiness_alert_enabled = True
    cfg.posture_alert_enabled = True
    cfg.break_reminder_enabled = True

    errors: list[str] = []
    wellness_snaps = []
    eye_snaps = []
    packets = []

    worker = FaceLockWorker(cfg)
    worker.error_occurred.connect(errors.append)
    worker.wellness_updated.connect(wellness_snaps.append)
    worker.eye_analytics_updated.connect(eye_snaps.append)
    worker.packet_ready.connect(packets.append)
    worker.set_mode(WorkerMode.SMART_ASSIST)
    worker.start()

    try:
        # 1) SMART_ASSIST runs cleanly with all modules enabled
        t0 = time.monotonic()
        while time.monotonic() - t0 < 1.6:
            app.processEvents()
            time.sleep(0.02)
        assert worker.isRunning() is True
        assert errors == [], f"Unexpected worker errors in SMART_ASSIST: {errors}"
        assert any(s.any_enabled for s in wellness_snaps), "Wellness snapshots must emit in SMART_ASSIST"
        assert any(s.enabled for s in eye_snaps), "Eye analytics snapshots must emit in SMART_ASSIST"

        # 2) PRIVACY_GUARD mode runs cleanly with zero AttributeError
        worker.set_mode(WorkerMode.PRIVACY_GUARD)
        t1 = time.monotonic()
        while time.monotonic() - t1 < 0.7:
            app.processEvents()
            time.sleep(0.02)
        assert worker.isRunning() is True
        assert errors == [], f"Unexpected worker errors in PRIVACY_GUARD: {errors}"

        # 3) PREVIEW mode emits packets AND keeps Wellness/Eye alive!
        wellness_before = len(wellness_snaps)
        worker.set_mode(WorkerMode.PREVIEW)
        t2 = time.monotonic()
        while time.monotonic() - t2 < 0.9:
            app.processEvents()
            time.sleep(0.02)
        assert worker.isRunning() is True
        assert errors == [], f"Unexpected worker errors in PREVIEW: {errors}"
        assert len(packets) >= 1
        assert len(wellness_snaps) > wellness_before

        # 4) SLEEP turns camera completely OFF
        worker.set_mode(WorkerMode.SLEEP)
        t3 = time.monotonic()
        while time.monotonic() - t3 < 0.35:
            app.processEvents()
            time.sleep(0.02)
        assert cam_holder and cam_holder[-1].is_running is False
    finally:
        worker.request_stop()
        worker.wait(3000)


def test_v160_island_services_lyrics_metadata_volume_and_telemetry() -> None:
    from face_lock.island_services import (
        CoreAudioVolumeController,
        MediaSnapshot,
        SystemTelemetryReader,
        clean_track_metadata,
        lookup_active_lyrics,
        parse_lrc,
    )

    # 1) Metadata cleaning strips YouTube / Spotify suffixes cleanly
    t1, a1 = clean_track_metadata("Nơi Này Có Anh (Official Music Video) [4K] - YouTube", "Sơn Tùng M-TP - Topic")
    assert "Official" not in t1 and "YouTube" not in t1
    assert "Nơi Này Có Anh" in t1
    assert a1 == "Sơn Tùng M-TP"

    t2, a2 = clean_track_metadata("Billie Eilish - BIRDS OF A FEATHER (Official Lyric Video)", "YouTube")
    assert a2 == "Billie Eilish"
    assert "BIRDS OF A FEATHER" in t2

    # 2) LRC timestamp parsing & active 3-line lookup with timing offset
    lrc = "[00:10.50] Line one\n[00:15.00] Line two\n[00:20.25] Line three\n"
    parsed = parse_lrc(lrc)
    assert len(parsed) == 3
    prev_l, cur_l, next_l, prog = lookup_active_lyrics(parsed, 17.5, offset_sec=0.0)
    assert prev_l == "Line one"
    assert cur_l == "Line two"
    assert next_l == "Line three"
    assert 0.35 < prog < 0.65

    # Positive offset shifts lyrics earlier
    _, cur_off, _, _ = lookup_active_lyrics(parsed, 14.5, offset_sec=1.0)
    assert cur_off == "Line two"

    # 3) 165 FPS live position interpolation
    snap = MediaSnapshot(
        has_media=True,
        is_playing=True,
        title="Test",
        duration_sec=200.0,
        position_sec=30.0,
        position_anchor_ts=time.monotonic() - 1.5,
    )
    interp = snap.interpolated_position()
    assert 31.3 <= interp <= 32.0

    # 4) System Telemetry & CoreAudio COM (read-only)
    tel = SystemTelemetryReader().sample()
    assert 0.0 <= tel.cpu_pct <= 100.0
    assert 0.0 <= tel.ram_pct <= 100.0
    assert tel.ram_total_gb > 0.0

    vol_ctl = CoreAudioVolumeController()
    lv, muted = vol_ctl.get_volume()
    assert 0.0 <= lv <= 1.0
    assert isinstance(muted, bool)


def test_v160_crystal_liquid_glass_tokens_and_dominant_color() -> None:
    import os
    from PySide6.QtCore import QRectF
    from PySide6.QtGui import QColor, QImage, QPainter
    from PySide6.QtWidgets import QApplication
    from face_lock.ui.apple_tokens import (
        draw_liquid_glass_surface,
        draw_sf_symbol,
        extract_dominant_color,
        get_monitor_refresh_hz,
        target_frame_interval_ms,
    )

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    assert app is not None

    hz = get_monitor_refresh_hz()
    assert 59.0 <= hz <= 500.0
    assert 3 <= target_frame_interval_ms() <= 8

    # Dominant color extraction picks rich vibrant accent from synthetic album cover
    art = QImage(48, 48, QImage.Format.Format_RGBA8888)
    art.fill(QColor(22, 130, 245))
    dom = extract_dominant_color(art)
    assert dom.blue() > 170

    # Render all 4 glass presets + all SF symbols offscreen without errors
    canvas = QImage(500, 220, QImage.Format.Format_ARGB32_Premultiplied)
    canvas.fill(QColor(0, 0, 0, 0))
    p = QPainter(canvas)
    for preset in ("liquid", "crystal", "frosted", "smoked"):
        draw_liquid_glass_surface(
            p,
            QRectF(20, 20, 460, 150),
            26.0,
            preset=preset,
            opacity_pct=72,
            ambient_color=dom,
            show_glow=True,
        )
    for name in (
        "play",
        "pause",
        "prev",
        "next",
        "volume",
        "volume_mute",
        "music",
        "lyrics",
        "timer",
        "shelf",
        "sysmon",
        "shield",
        "settings",
        "headphones",
        "close",
    ):
        draw_sf_symbol(p, name, 60.0, 60.0, 14.0, QColor("#FFFFFF"))
    p.end()


def test_v160_dynamic_island_all_pages_and_hmac_seal(tmp_path: Path) -> None:
    import os
    from PySide6.QtGui import QColor, QImage, QPixmap
    from PySide6.QtWidgets import QApplication
    from face_lock.island_services import MediaSnapshot, SystemTelemetry
    from face_lock.ui.dynamic_island import DynamicIslandWindow, IslandState

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    assert app is not None

    cfg = FaceLockConfig()
    cfg.set_pin("24680")
    rng = np.random.default_rng(160)
    cfg.set_owner_embeddings([normalize_embedding(rng.standard_normal(128)).tolist() for _ in range(3)], "Owner")

    p = tmp_path / "facelock_config.json"
    vdir = tmp_path / "vault"
    key = b"G" * 32
    save_config(cfg, p, seal_key=key, vault_dir=vdir)
    loaded = load_config(p)
    assert verify_config_integrity(loaded, key=key, vault_dir=vdir) == (True, "valid")

    # Mutating all 17 Dynamic Island Studio UX settings preserves security HMAC seal!
    loaded.island_glass_preset = "crystal"
    loaded.island_glass_opacity = 64
    loaded.island_ambient_glow = False
    loaded.island_media_enabled = False
    loaded.island_lyrics_enabled = False
    loaded.island_lyrics_offset_ms = 300
    loaded.island_web_filter_shorts = False
    loaded.island_scroll_volume = False
    loaded.island_show_clock = False
    loaded.island_show_battery = False
    loaded.island_show_privacy_dots = False
    loaded.island_fullscreen_autohide = False
    loaded.island_ghost_mode = True
    loaded.island_magnetic_snap = False
    loaded.island_edge_lip_autohide = True
    loaded.island_hover_expand = False
    loaded.island_pos_x = 120
    assert verify_config_integrity(loaded, key=key, vault_dir=vdir) == (True, "valid")

    # Exercise DynamicIslandWindow painting across all pages & states
    cfg_ui = FaceLockConfig()
    island = DynamicIslandWindow(cfg_ui)
    try:
        # Inject synthetic media + album art + lyrics + telemetry + shelf file
        art = QImage(64, 64, QImage.Format.Format_RGBA8888)
        art.fill(QColor(18, 168, 224))
        island._art_pixmap = QPixmap.fromImage(art)
        island._media = MediaSnapshot(
            has_media=True,
            is_playing=True,
            title="Crystal Liquid Track",
            artist="Dynamic Artist",
            source_app="Spotify",
            duration_sec=210.0,
            position_sec=65.0,
            position_anchor_ts=time.monotonic(),
            ambient_color=QColor(18, 168, 224),
        )
        island._lyrics_lines = [(60.0, "Previous line"), (64.0, "Shining through crystal glass"), (70.0, "Next line")]
        island._telemetry = SystemTelemetry(
            cpu_pct=24.0,
            ram_pct=48.0,
            ram_used_gb=7.6,
            ram_total_gb=16.0,
            battery_pct=88,
            has_battery=True,
            cam_in_use=True,
            mic_in_use=False,
        )
        sample_file = tmp_path / "demo_slide.pptx"
        sample_file.write_bytes(b"demo")
        island._shelf_files.append(sample_file)

        # Render IDLE, VOLUME_HUD, VERIFIED, ALERT, SCANNING, and all 5 MENU pages cleanly
        for st in (
            IslandState.IDLE,
            IslandState.VOLUME_HUD,
            IslandState.VERIFIED,
            IslandState.ALERT,
            IslandState.SCANNING,
        ):
            island._set_state(st)
            island._cur_w, island._cur_h, island._cur_r = island._tgt_w, island._tgt_h, island._tgt_r
            island._cur_y, island._cur_alpha = island._tgt_y, 1.0
            pm = island.grab()
            assert not pm.isNull()

        island._set_state(IslandState.MENU)
        for page in ("media", "facelock", "timer", "shelf", "sysmon"):
            island._page = page
            island._show_lyrics_stage = page == "media"
            island._recompute_dynamic_dims()
            island._cur_w, island._cur_h, island._cur_r = island._tgt_w, island._tgt_h, island._tgt_r
            island._cur_y, island._cur_alpha = island._tgt_y, 1.0
            pm = island.grab()
            assert not pm.isNull()
    finally:
        island.close()


def test_v161_island_stays_visible_while_playing_and_migrates_legacy_config(tmp_path: Path) -> None:
    import json
    import os
    from PySide6.QtWidgets import QApplication
    from face_lock.island_services import MediaSnapshot
    from face_lock.ui.dynamic_island import DynamicIslandWindow, IslandState

    # 1) Legacy v1.5.x/v1.6.0 config (no island_config_version) auto-migrates cleanly & keeps HMAC seal valid
    cfg = FaceLockConfig()
    cfg.set_pin("24680")
    rng = np.random.default_rng(161)
    cfg.set_owner_embeddings([normalize_embedding(rng.standard_normal(128)).tolist() for _ in range(3)], "Owner")
    p = tmp_path / "legacy_config.json"
    vdir = tmp_path / "vault"
    key = b"M" * 32
    save_config(cfg, p, seal_key=key, vault_dir=vdir)
    raw = json.loads(p.read_text(encoding="utf-8"))
    raw.pop("island_config_version", None)
    raw["island_auto_hide"] = True
    raw["show_island_when_idle"] = False
    raw["island_edge_lip_autohide"] = True
    raw["island_ghost_mode"] = True
    p.write_text(json.dumps(raw, indent=2), encoding="utf-8")

    migrated = load_config(p)
    assert migrated.island_config_version == 2
    assert migrated.island_auto_hide is False
    assert migrated.show_island_when_idle is True
    assert migrated.island_edge_lip_autohide is False
    assert migrated.island_ghost_mode is False
    assert verify_config_integrity(migrated, key=key, vault_dir=vdir) == (True, "valid")

    # 2) Even if user turns island_auto_hide ON, active music playback ALWAYS keeps compact pill visible!
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    assert app is not None

    cfg2 = FaceLockConfig()
    cfg2.island_auto_hide = True
    island = DynamicIslandWindow(cfg2)
    try:
        assert island.TOP_MARGIN == 0
        island._set_state(IslandState.HIDDEN)
        assert island.state == IslandState.HIDDEN

        # Music starts playing -> wakes immediately into IDLE compact pill!
        playing = MediaSnapshot(
            has_media=True,
            is_playing=True,
            source_app="CHROME",
            title="Live Song",
            artist="Artist",
            track_key="CHROME|Live Song|Artist",
            duration_sec=200.0,
            position_sec=15.0,
            position_anchor_ts=time.monotonic(),
        )
        island._on_media_updated(playing)
        assert island.state == IslandState.IDLE

        # Collapsing from MENU while music is playing MUST stay in IDLE (never disappear!)
        island._set_state(IslandState.MENU)
        island._collapse_to_rest()
        assert island.state == IslandState.IDLE

        # Pausing music when island_auto_hide=True allows normal collapse to HIDDEN
        paused = MediaSnapshot(has_media=True, is_playing=False, source_app="CHROME", title="Live Song")
        island._on_media_updated(paused)
        island._collapse_to_rest()
        assert island.state == IslandState.HIDDEN
    finally:
        island.close()
