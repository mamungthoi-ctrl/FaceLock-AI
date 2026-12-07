#Requires -Version 5.1
<#
.SYNOPSIS
    Cai dat an toan FaceLockCredentialProvider.dll vao man hinh khoa goc Windows (Win+L)
    va dang ky Dich vu xac thuc Named Pipe chay o quyen SYSTEM.
.NOTES
    BAT BUOC chay bang PowerShell Run as Administrator!
    Tu dong tao System Restore Point truoc khi ghi System32 va Registry.
    KHONG tat phuong thuc dang nhap Password goc cua Windows.
#>
$ErrorActionPreference = "Stop"

# 1. Kiem tra quyen Administrator
$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Host "LOI: Hay mo PowerShell bang 'Run as Administrator' de cai dat!" -ForegroundColor Red
    exit 1
}

$CpRoot = Split-Path -Parent $PSScriptRoot
$FaceLockRoot = Split-Path -Parent $CpRoot
$SrcDll = Join-Path $CpRoot "build\Release\FaceLockCredentialProvider.dll"
$DstDll = Join-Path $env:SystemRoot "System32\FaceLockCredentialProvider.dll"
$Clsid = "{7A4D8F21-9B63-4C5E-A281-5F3C1E8D4209}"
$TaskName = "FaceLockAI_AuthService"
$Pythonw = Join-Path $FaceLockRoot ".venv\Scripts\pythonw.exe"
$PythonExe = Join-Path $FaceLockRoot ".venv\Scripts\python.exe"
$ServiceScript = Join-Path $FaceLockRoot "src\face_lock\run_auth_service.py"

Write-Host "=== FaceLock AI - Cai dat tich hop Man hinh khoa goc Windows (Win+L) ===" -ForegroundColor Cyan

if (-not (Test-Path $SrcDll)) {
    Write-Host "Chua tim thay $SrcDll" -ForegroundColor Red
    Write-Host "Hay chay .\build_and_verify.ps1 truoc de bien dich DLL!" -ForegroundColor Yellow
    exit 1
}

if (-not (Test-Path $Pythonw)) {
    Write-Host "Khong tim thay moi truong Python tai $Pythonw" -ForegroundColor Red
    exit 1
}

# 2. Tao diem khoi phuc he thong an toan (System Restore Point)
Write-Host "[1/5] Dang tao System Restore Point an toan..." -ForegroundColor Yellow
try {
    Enable-ComputerRestore -Drive "$($env:SystemDrive)\" -ErrorAction SilentlyContinue
    Checkpoint-Computer -Description "Before FaceLock AI Credential Provider" -RestorePointType "MODIFY_SETTINGS" -ErrorAction Stop
    Write-Host "  -> Da tao System Restore Point thanh cong." -ForegroundColor Green
} catch {
    Write-Host "  -> Bo qua (da co Restore Point trong 24h hoac chua bat System Restore)." -ForegroundColor Gray
}

# 3. Sao chep DLL vao System32
Write-Host "[2/5] Dang chep FaceLockCredentialProvider.dll vao System32..." -ForegroundColor Yellow
try {
    Copy-Item -Path $SrcDll -Destination $DstDll -Force -ErrorAction Stop
    Write-Host "  -> Da cap nhat $DstDll." -ForegroundColor Green
} catch {
    if (Test-Path $DstDll) {
        Write-Host "  -> File DLL da co san trong System32 (dang duoc LogonUI giu)." -ForegroundColor DarkYellow
    } else {
        throw
    }
}

# 4. Dang ky COM CLSID va Windows Credential Provider V2 (giu nguyen Password provider!)
Write-Host "[3/5] Dang dang ky COM CLSID $Clsid vao Registry..." -ForegroundColor Yellow
$cpKey = "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Authentication\Credential Providers\$Clsid"
$clsidKey = "HKLM:\SOFTWARE\Classes\CLSID\$Clsid"
$inprocKey = "$clsidKey\InprocServer32"

New-Item -Path $cpKey -Force | Out-Null
Set-ItemProperty -Path $cpKey -Name "(Default)" -Value "FaceLock AI Credential Provider"

New-Item -Path $clsidKey -Force | Out-Null
Set-ItemProperty -Path $clsidKey -Name "(Default)" -Value "FaceLock AI Credential Provider"

New-Item -Path $inprocKey -Force | Out-Null
Set-ItemProperty -Path $inprocKey -Name "(Default)" -Value "FaceLockCredentialProvider.dll"
Set-ItemProperty -Path $inprocKey -Name "ThreadingModel" -Value "Apartment"
Write-Host "  -> Da dang ky COM thanh cong." -ForegroundColor Green

# 5. Dang ky Scheduled Task chay quyen SYSTEM luc bat may (khoi chay truoc khi dang nhap!)
Write-Host "[4/5] Dang dang ky dich vu nen SYSTEM ($TaskName)..." -ForegroundColor Yellow
$existingTask = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($existingTask) {
    Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
}
# Stop any stale background Python auth/GUI processes so old code cannot overwrite signed config!
Get-CimInstance Win32_Process | Where-Object {
    ($_.Name -match '^pythonw?\.exe$') -and ($_.CommandLine -match 'run_auth_service\.py|face_lock\.main|run_startup\.py')
} | ForEach-Object {
    Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
}

$action = New-ScheduledTaskAction -Execute $Pythonw -Argument "`"$ServiceScript`" --strict-acl" -WorkingDirectory $FaceLockRoot
$trigger = New-ScheduledTaskTrigger -AtStartup
$principalSys = New-ScheduledTaskPrincipal -UserId "NT AUTHORITY\SYSTEM" -LogonType ServiceAccount -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1)

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Principal $principalSys -Settings $settings -Force | Out-Null
Write-Host "  -> Da tao Task $TaskName (NT AUTHORITY\SYSTEM)." -ForegroundColor Green

# 6. Khoi chay dich vu ngay lap tuc va kiem tra ket noi Named Pipe
Write-Host "[5/5] Dang khoi chay $TaskName va kiem tra Named Pipe..." -ForegroundColor Yellow
Start-ScheduledTask -TaskName $TaskName

$pipeOk = $false
$env:PYTHONPATH = Join-Path $FaceLockRoot "src"
for ($i = 0; $i -lt 10; $i++) {
    Start-Sleep -Seconds 1
    $pingOut = & $PythonExe -c "from face_lock.auth_service import is_auth_service_reachable; ok, info = is_auth_service_reachable(); print('OK' if ok else 'WAIT')" 2>$null
    if ($pingOut -eq "OK") {
        $pipeOk = $true
        break
    }
}

Write-Host ""
if ($pipeOk) {
    Write-Host "CAI DAT HOAN TAT 100%! Dich vu Named Pipe DA SAN SANG (Camera: DANG TAT)." -ForegroundColor Green
} else {
    Write-Host "DA CAI DAT XONG! (Dich vu dang khoi dong mo hinh AI - xem log tai logs\auth_service.log)." -ForegroundColor Yellow
}
Write-Host "- Buoc tiep theo: Mo FaceLock\run.bat -> dang ky 5 goc mat + vao tab 'Win+L' luu mat khau DPAPI." -ForegroundColor Cyan
Write-Host "- Sau do nhan Win + L -> chon 'Sign-in options' -> chon 'FaceLock AI' de mo khoa khuon mat!" -ForegroundColor Cyan
Write-Host "- Khi muon go bo sach se: chay .\uninstall_provider.ps1 (Admin)." -ForegroundColor Gray
