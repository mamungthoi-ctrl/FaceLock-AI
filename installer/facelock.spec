# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller shared-runtime multi-EXE spec for FaceLock AI Setup.

Produces ONE clean folder dist/FaceLockAI containing:
  - FaceLockAI.exe           (Apple Liquid Glass GUI + Dynamic Island)
  - FaceLockAuthService.exe  (NT AUTHORITY\\SYSTEM Win+L Named Pipe Service)
  - _internal/               (shared Python 3.12 + PySide6 + OpenCV + MediaPipe runtime)
  - models/                  (YuNet + SFace 128-D + MediaPipe FaceLandmarker)
  - credential_provider/     (compiled x64 FaceLockCredentialProvider.dll + scripts)

ZERO personal data (facelock_config.json, vault/, logs/, intruder_logs/) is ever bundled!
"""

from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules

ROOT = Path(SPECPATH).resolve().parent
SRC = ROOT / "src"
ICON_FILE = str(Path(SPECPATH) / "facelock.ico")

mp_datas = collect_data_files("mediapipe") + collect_data_files("onnxruntime")
mp_bins = collect_dynamic_libs("mediapipe") + collect_dynamic_libs("onnxruntime")
mp_hidden = (
    [m for m in collect_submodules("mediapipe.tasks") if ".test." not in m and not m.endswith(".test")]
    + ["onnxruntime", "onnxruntime.capi._pybind_state"]
)

# Native WinRT SMTC Media projections (include _table.pywinrt projection tables + modules!)
winrt_pkgs = [
    "winrt.windows.foundation",
    "winrt.windows.foundation.collections",
    "winrt.windows.media.control",
    "winrt.windows.storage.streams",
]
winrt_datas = []
for _wp in winrt_pkgs:
    try:
        winrt_datas += collect_data_files(_wp)
    except Exception:
        pass
winrt_hidden = [
    "winrt",
    "winrt._winrt",
    "winrt.runtime",
    "winrt.runtime._internals",
    "winrt.runtime.interop",
    "winrt.system",
    "winrt.system.hresult",
    *winrt_pkgs,
]

# Explicitly exclude ONLY heavy unused third-party / Qt modules (never strip stdlib!)
EXCLUDES = [
    "tkinter",
    "pytest",
    "scipy",
    "pandas",
    "IPython",
    "PySide6.QtWebEngine",
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
    "PySide6.QtQuick",
    "PySide6.QtQuickWidgets",
    "PySide6.QtQml",
    "PySide6.Qt3DCore",
    "PySide6.Qt3DRender",
    "PySide6.Qt3DInput",
    "PySide6.Qt3DLogic",
    "PySide6.Qt3DExtras",
    "PySide6.QtMultimedia",
    "PySide6.QtMultimediaWidgets",
    "PySide6.QtCharts",
    "PySide6.QtDataVisualization",
    "PySide6.QtDesigner",
    "PySide6.QtHelp",
    "PySide6.QtSql",
    "PySide6.QtTest",
    "PySide6.QtPdf",
    "PySide6.QtPdfWidgets",
    "PySide6.QtPositioning",
    "PySide6.QtSensors",
    "PySide6.QtBluetooth",
    "PySide6.QtNfc",
    "PySide6.QtNetwork",
    "PySide6.QtOpenGL",
    "PySide6.QtOpenGLWidgets",
    "PySide6.QtPrintSupport",
    "PySide6.QtWebChannel",
    "PySide6.QtWebSockets",
]

a_gui = Analysis(
    [str(Path(SPECPATH) / "entry_gui.py")],
    pathex=[str(SRC)],
    binaries=mp_bins,
    datas=mp_datas + winrt_datas,
    hiddenimports=[
        "face_lock",
        "face_lock.main",
        "face_lock.paths",
        "face_lock.config",
        "face_lock.integrity",
        "face_lock.island_services",
        "face_lock.camera",
        "face_lock.face_engine",
        "face_lock.model_manager",
        "face_lock.cred_vault",
        "face_lock.auth_service",
        "face_lock.security",
        "face_lock.smart_control",
        "face_lock.system_events",
        "face_lock.wellness",
        "face_lock.worker",
        "face_lock.ui.apple_tokens",
        "face_lock.ui.dynamic_island",
        "face_lock.ui.main_window",
        "face_lock.ui.lock_screen",
        "face_lock.ui.enroll_dialog",
        "face_lock.ui.privacy_blur",
        "face_lock.ui.theme",
        *mp_hidden,
        *winrt_hidden,
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=EXCLUDES,
    noarchive=False,
    optimize=1,
)

a_svc = Analysis(
    [str(Path(SPECPATH) / "entry_service.py")],
    pathex=[str(SRC)],
    binaries=mp_bins,
    datas=mp_datas,
    hiddenimports=[
        "face_lock",
        "face_lock.run_auth_service",
        "face_lock.auth_service",
        "face_lock.paths",
        "face_lock.config",
        "face_lock.integrity",
        "face_lock.camera",
        "face_lock.face_engine",
        "face_lock.model_manager",
        "face_lock.cred_vault",
        "face_lock.security",
        *mp_hidden,
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=EXCLUDES + ["PySide6"],
    noarchive=False,
    optimize=1,
)

# Deduplicate shared runtime between GUI and SYSTEM service into ONE _internal folder!
MERGE((a_gui, "FaceLockAI", "FaceLockAI"), (a_svc, "FaceLockAuthService", "FaceLockAuthService"))

pyz_gui = PYZ(a_gui.pure)
exe_gui = EXE(
    pyz_gui,
    a_gui.scripts,
    [],
    exclude_binaries=True,
    name="FaceLockAI",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    icon=ICON_FILE,
)

pyz_svc = PYZ(a_svc.pure)
exe_svc = EXE(
    pyz_svc,
    a_svc.scripts,
    [],
    exclude_binaries=True,
    name="FaceLockAuthService",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    icon=ICON_FILE,
)

# Bundle ONLY read-only models + compiled C++ DLL + Win+L scripts (ZERO personal data!)
EXTRA_ASSETS = [
    (
        str(ROOT / "models" / "face_detection_yunet_2023mar.onnx"),
        "models",
    ),
    (
        str(ROOT / "models" / "face_recognition_sface_2021dec.onnx"),
        "models",
    ),
    (
        str(ROOT / "models" / "face_landmarker.task"),
        "models",
    ),
    (
        str(ROOT / "models" / "hand_landmarker.task"),
        "models",
    ),
    (
        str(ROOT / "models" / "MiniFASNetV2.onnx"),
        "models",
    ),
    (
        str(ROOT / "models" / "MiniFASNetV1SE.onnx"),
        "models",
    ),
    (
        str(ROOT / "credential_provider" / "build" / "Release" / "FaceLockCredentialProvider.dll"),
        "credential_provider",
    ),
    (
        str(Path(SPECPATH) / "scripts" / "setup_winlogon_service.ps1"),
        "credential_provider/scripts",
    ),
    (
        str(Path(SPECPATH) / "scripts" / "remove_winlogon_service.ps1"),
        "credential_provider/scripts",
    ),
]

# Filter EXTRA_ASSETS cleanly into TOC format (dest, src, 'DATA') — placed in root install dir, not _internal
# Note: we copy EXTRA_ASSETS cleanly in our build step right into dist/FaceLockAI/ so app_root()/models works directly!
coll = COLLECT(
    exe_gui,
    a_gui.binaries,
    a_gui.datas,
    exe_svc,
    a_svc.binaries,
    a_svc.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="FaceLockAI",
)
