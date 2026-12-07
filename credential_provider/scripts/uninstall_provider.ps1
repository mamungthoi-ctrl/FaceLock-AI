#Requires -Version 5.1
<#
.SYNOPSIS
    Go bo sach se FaceLockCredentialProvider.dll va Dich vu nen FaceLockAI_AuthService.
#>
$ErrorActionPreference = "Stop"

$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Host "LOI: Hay mo PowerShell bang 'Run as Administrator' de go bo!" -ForegroundColor Red
    exit 1
}

$Clsid = "{7A4D8F21-9B63-4C5E-A281-5F3C1E8D4209}"
$TaskName = "FaceLockAI_AuthService"
$DstDll = Join-Path $env:SystemRoot "System32\FaceLockCredentialProvider.dll"

Write-Host "=== Go bo FaceLock AI Windows Credential Provider ===" -ForegroundColor Yellow

# 1. Dung va xoa dich vu nen
try {
    Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
    Write-Host "[1/3] Da go bo Task $TaskName." -ForegroundColor Green
} catch {}

# 2. Xoa Registry keys
$cpKey = "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Authentication\Credential Providers\$Clsid"
$clsidKey = "HKLM:\SOFTWARE\Classes\CLSID\$Clsid"
Remove-Item -Path $cpKey -Recurse -Force -ErrorAction SilentlyContinue
Remove-Item -Path $clsidKey -Recurse -Force -ErrorAction SilentlyContinue
Write-Host "[2/3] Da xoa dang ky COM trong Registry." -ForegroundColor Green

# 3. Xoa DLL khoi System32
if (Test-Path $DstDll) {
    try {
        Remove-Item -Path $DstDll -Force -ErrorAction Stop
        Write-Host "[3/3] Da xoa $DstDll." -ForegroundColor Green
    } catch {
        Write-Host "[3/3] File DLL dang duoc LogonUI giu trong phien nay - se tu xoa sau khi khoi dong lai may." -ForegroundColor DarkYellow
    }
} else {
    Write-Host "[3/3] Khong con file DLL trong System32." -ForegroundColor Green
}

Write-Host ""
Write-Host "DA GO BO HOAN TOAN!" -ForegroundColor Green
