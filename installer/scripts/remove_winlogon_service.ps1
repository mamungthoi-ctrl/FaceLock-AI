# FaceLock AI Uninstaller - Cleanly remove Win+L Credential Provider V2, SYSTEM Task & Startup
# Pure 7-bit ASCII for Windows PowerShell 5.1 safety.
$ErrorActionPreference = "SilentlyContinue"

$Clsid = "{7A4D8F21-9B63-4C5E-A281-5F3C1E8D4209}"
$TaskName = "FaceLockAI_AuthService"
$DstDll = Join-Path $env:SystemRoot "System32\FaceLockCredentialProvider.dll"

# 1. Stop running FaceLock GUI & Auth Service processes
Get-Process -Name "FaceLockAI" -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
Get-Process -Name "FaceLockAuthService" -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue

# 2. Remove Scheduled Task
$existingTask = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($existingTask) {
    Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
}

# 3. Remove Credential Provider V2 & COM Registry keys (Windows Password stays untouched)
Remove-Item -Path "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Authentication\Credential Providers\$Clsid" -Recurse -Force -ErrorAction SilentlyContinue
Remove-Item -Path "HKLM:\SOFTWARE\Classes\CLSID\$Clsid" -Recurse -Force -ErrorAction SilentlyContinue

# 4. Remove HKCU Windows Startup entry
Remove-ItemProperty -Path "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run" -Name "FaceLockAI" -ErrorAction SilentlyContinue

# 5. Remove DLL from System32 (or schedule safe removal on next reboot if LogonUI locked it)
if (Test-Path $DstDll) {
    try {
        Remove-Item -Path $DstDll -Force -ErrorAction Stop
    } catch {
        $sig = '[DllImport("kernel32.dll", CharSet=CharSet.Unicode, SetLastError=true)] public static extern bool MoveFileExW(string lpExistingFileName, string lpNewFileName, int dwFlags);'
        $k32 = Add-Type -MemberDefinition $sig -Name "K32DelReboot" -Namespace "FaceLockUninst" -PassThru
        $null = $k32::MoveFileExW($DstDll, $null, 4)
    }
}
exit 0
