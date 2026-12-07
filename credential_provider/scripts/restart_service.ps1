# FaceLock AI - Reload Win+L SYSTEM Auth Service (Run as Administrator)
$ErrorActionPreference = "Stop"

$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator
)
if (-not $isAdmin) {
    Write-Host "[YEU CAU QUYEN ADMIN] Hay mo PowerShell bang 'Run as Administrator' roi chay lai script nay." -ForegroundColor Red
    exit 1
}

$TaskName = "FaceLockAI_AuthService"
Write-Host "=== Dang nap lai dich vu Win+L ($TaskName) voi dong co FaceID moi ===" -ForegroundColor Cyan

$existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($null -eq $existing) {
    Write-Host "[LOI] Chua cai dat $TaskName. Hay chay .\install_provider.ps1 truoc." -ForegroundColor Red
    exit 1
}

Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
Get-CimInstance Win32_Process | Where-Object {
    ($_.Name -match '^pythonw?\.exe$') -and ($_.CommandLine -match 'run_auth_service\.py')
} | ForEach-Object {
    Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
}

Start-Sleep -Milliseconds 600
Start-ScheduledTask -TaskName $TaskName
Start-Sleep -Seconds 3

$PyExe = Join-Path (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path ".venv\Scripts\python.exe"
$SrcDir = Join-Path (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path "src"
$env:PYTHONPATH = $SrcDir
$pingOut = & $PyExe -c "from face_lock.auth_service import is_auth_service_reachable; ok, info = is_auth_service_reachable(); print('OK' if ok else 'FAIL', info)"
Write-Host "Trang thai Named Pipe: $pingOut" -ForegroundColor Green
Write-Host "XONG! Ban co the nhan Win+L de thu toc do mo khoa FaceID sieu nhay ngay." -ForegroundColor Green
