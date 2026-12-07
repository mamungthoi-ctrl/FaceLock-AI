@echo off
chcp 65001 >nul
setlocal
set "ROOT=%~dp0"
set "PYTHONPATH=%ROOT%src"

if not exist "%ROOT%.venv\Scripts\python.exe" (
    echo [FaceLock AI] Khong tim thay moi truong ao .venv!
    pause
    exit /b 1
)

echo [FaceLock AI] Dang khoi dong ung dung nhan dien khuon mat...
"%ROOT%.venv\Scripts\python.exe" -m face_lock.main --replace %*
if errorlevel 1 (
    echo.
    echo [FaceLock AI] Ung dung ket thuc voi ma loi %errorlevel%.
    pause
)
