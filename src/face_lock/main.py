"""Entry point for FaceLock AI standalone desktop application (supports --startup, --lock, --check)."""

from __future__ import annotations

import os
import subprocess
import sys
import time

os.environ.setdefault("GLOG_minloglevel", "2")
os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "2")

from PySide6.QtWidgets import QApplication, QMessageBox

from .config import load_config
from .security import enable_dpi_awareness
from .system_events import SingleInstanceGuard
from .ui.main_window import MainWindow
from .ui.theme import apply_dark_theme


def _stop_old_gui_instances() -> None:
    """Gracefully terminate older FaceLock GUI instances (never touching auth_service or CamControl)."""
    my_pid = os.getpid()
    ps_cmd = (
        "Get-CimInstance Win32_Process | Where-Object { "
        "($_.ProcessId -ne " + str(my_pid) + ") -and ("
        "($_.Name -ieq 'FaceLockAI.exe') -or "
        "(($_.Name -match '^pythonw?\\.exe$') -and ($_.CommandLine -match 'face_lock\\.main|run_startup\\.py'))"
        ") } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
    )
    try:
        subprocess.run(
            ["powershell.exe", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps_cmd],
            timeout=5,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception:
        pass


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if "--check" in args:
        from .model_manager import FACE_LANDMARKER_MODEL, SFACE_MODEL, YUNET_MODEL, model_path
        from .island_services import CoreAudioVolumeController, SystemTelemetryReader
        import winrt.windows.media.control as _wmc  # noqa: F401
        import winrt.windows.storage.streams as _wss  # noqa: F401

        print("FaceLock AI OK")
        print("YuNet:", model_path(YUNET_MODEL).exists())
        print("SFace:", model_path(SFACE_MODEL).exists())
        print("FaceLandmarker:", model_path(FACE_LANDMARKER_MODEL).exists())
        print("WinRT SMTC:", True)
        print("CoreAudio:", CoreAudioVolumeController().get_volume()[0] >= 0.0)
        print("Telemetry:", SystemTelemetryReader().sample(check_privacy_dots=False).ram_total_gb > 0.0)
        return 0

    enable_dpi_awareness()

    app = QApplication(sys.argv)
    app.setApplicationName("FaceLock AI")
    app.setQuitOnLastWindowClosed(False)
    apply_dark_theme(app)

    is_startup = "--startup" in args
    replace_existing = ("--replace" in args) or (not is_startup)

    guard = SingleInstanceGuard()
    if not guard.acquire():
        if replace_existing:
            guard.release()
            _stop_old_gui_instances()
            for _ in range(15):
                time.sleep(0.15)
                guard = SingleInstanceGuard()
                if guard.acquire():
                    break
                guard.release()
            if guard.already_running:
                QMessageBox.warning(
                    None,
                    "FaceLock AI đang chạy",
                    "Không thể tự đóng tiến trình FaceLock cũ (có thể đang chạy ở quyền khác).\n"
                    "Hãy chuột phải biểu tượng FaceLock ở Khay hệ thống -> 'Thoát' rồi mở lại.",
                )
                return 0
        else:
            return 0

    try:
        config = load_config()
        lock_now = "--lock" in args
        window = MainWindow(config, startup_mode=is_startup, lock_immediately=lock_now)

        # In silent Windows startup mode, stay hidden in System Tray + Dynamic Island
        if not is_startup:
            window.show()
        return app.exec()
    finally:
        guard.release()


if __name__ == "__main__":
    raise SystemExit(main())
