# FaceLock AI - One-Click Release Builder (PyInstaller + Inno Setup 6)
# Produces clean standalone release\FaceLockAI_Setup_v1.0.exe with ZERO personal data!
$ErrorActionPreference = "Stop"

$InstDir = $PSScriptRoot
$RootDir = Split-Path -Parent $InstDir
$VenvPy = Join-Path $RootDir ".venv\Scripts\python.exe"
$PyInstaller = Join-Path $RootDir ".venv\Scripts\pyinstaller.exe"
$DistDir = Join-Path $RootDir "dist\FaceLockAI"

Write-Host "=== [1/4] Tao icon Apple FaceLock (.ico) ===" -ForegroundColor Cyan
$env:QT_QPA_PLATFORM = "offscreen"
& $VenvPy (Join-Path $InstDir "generate_icon.py")

Write-Host "=== [2/4] Bien dich FaceLockAI.exe + FaceLockAuthService.exe (PyInstaller) ===" -ForegroundColor Cyan
Push-Location $RootDir
try {
    & $PyInstaller --noconfirm --clean (Join-Path $InstDir "facelock.spec")
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed with exit code $LASTEXITCODE" }
} finally {
    Pop-Location
}

Write-Host "=== [3/4] Nap mo hinh AI & DLL Win+L (KHONG chep du lieu ca nhan!) ===" -ForegroundColor Cyan
$DistModels = Join-Path $DistDir "models"
$DistCp = Join-Path $DistDir "credential_provider"
$DistScripts = Join-Path $DistCp "scripts"
New-Item -ItemType Directory -Force -Path $DistModels, $DistCp, $DistScripts | Out-Null

foreach ($m in @("face_detection_yunet_2023mar.onnx", "face_recognition_sface_2021dec.onnx", "face_landmarker.task", "hand_landmarker.task", "MiniFASNetV2.onnx", "MiniFASNetV1SE.onnx")) {
    Copy-Item -Force (Join-Path $RootDir "models\$m") (Join-Path $DistModels $m)
}
Copy-Item -Force (Join-Path $RootDir "credential_provider\build\Release\FaceLockCredentialProvider.dll") (Join-Path $DistCp "FaceLockCredentialProvider.dll")
Copy-Item -Force (Join-Path $InstDir "scripts\setup_winlogon_service.ps1") (Join-Path $DistScripts "setup_winlogon_service.ps1")
Copy-Item -Force (Join-Path $InstDir "scripts\remove_winlogon_service.ps1") (Join-Path $DistScripts "remove_winlogon_service.ps1")

Write-Host "=== [4/4] Dong goi bo cai FaceLockAI_Setup_v1.6.1.exe (Inno Setup 6) ===" -ForegroundColor Cyan
$Iscc = @(
    "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe",
    "C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
    "C:\Program Files\Inno Setup 6\ISCC.exe"
) | Where-Object { Test-Path $_ } | Select-Object -First 1

if (-not $Iscc) {
    throw "Khong tim thay ISCC.exe (Inno Setup 6)!"
}

& $Iscc (Join-Path $InstDir "FaceLockAI.iss")
if ($LASTEXITCODE -ne 0) { throw "ISCC failed with exit code $LASTEXITCODE" }

Write-Host "HOAN TAT! File bo cai nam tai: $RootDir\release\FaceLockAI_Setup_v1.6.1.exe" -ForegroundColor Green
