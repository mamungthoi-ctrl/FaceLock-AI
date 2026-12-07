# FaceLock AI Setup - Install Win+L Credential Provider V2 & SYSTEM Auth Service
# Pure 7-bit ASCII for Windows PowerShell 5.1 safety.
param(
    [Parameter(Mandatory = $true)]
    [string]$InstallDir
)

$ErrorActionPreference = "Stop"

$Clsid = "{7A4D8F21-9B63-4C5E-A281-5F3C1E8D4209}"
$TaskName = "FaceLockAI_AuthService"
$SrcDll = Join-Path $InstallDir "credential_provider\FaceLockCredentialProvider.dll"
$DstDll = Join-Path $env:SystemRoot "System32\FaceLockCredentialProvider.dll"
$SvcExe = Join-Path $InstallDir "FaceLockAuthService.exe"
$DataDir = Join-Path $env:ProgramData "FaceLockAI"

# 1. Ensure shared ProgramData directory exists with Users Modify access (GUI + SYSTEM)
if (-not (Test-Path $DataDir)) {
    New-Item -ItemType Directory -Path $DataDir -Force | Out-Null
}
& icacls.exe $DataDir /grant "*S-1-5-32-545:(OI)(CI)M" /grant "SYSTEM:(OI)(CI)F" /grant "Administrators:(OI)(CI)F" /Q 2>$null | Out-Null

# 2. Best-effort System Restore Point before touching System32 / HKLM
try {
    Enable-ComputerRestore -Drive "$($env:SystemDrive)\" -ErrorAction SilentlyContinue
    Checkpoint-Computer -Description "Before FaceLock AI Win+L Setup" -RestorePointType "MODIFY_SETTINGS" -ErrorAction SilentlyContinue
} catch {}

# 3. Copy compiled C++ Credential Provider V2 DLL into System32
if (-not (Test-Path $SrcDll)) {
    throw "Missing FaceLockCredentialProvider.dll at $SrcDll"
}
try {
    Copy-Item -Path $SrcDll -Destination $DstDll -Force -ErrorAction Stop
} catch {
    if (-not (Test-Path $DstDll)) {
        throw
    }
}

# 4. Register COM CLSID + Windows Credential Provider V2 (never disables Windows Password!)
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

# 5. Stop any older FaceLockAuthService instance & register SYSTEM AtStartup Scheduled Task
$existingTask = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($existingTask) {
    Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
}
Get-Process -Name "FaceLockAuthService" -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue

$action = New-ScheduledTaskAction -Execute $SvcExe -Argument "--strict-acl" -WorkingDirectory $InstallDir
$trigger = New-ScheduledTaskTrigger -AtStartup
$principalSys = New-ScheduledTaskPrincipal -UserId "NT AUTHORITY\SYSTEM" -LogonType ServiceAccount -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1)

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Principal $principalSys -Settings $settings -Force | Out-Null
Start-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
exit 0
