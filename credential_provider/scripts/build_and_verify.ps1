#Requires -Version 5.1
<#
.SYNOPSIS
    Bien dich nhanh FaceLockCredentialProvider.dll (64-bit Release) truc tiep bang MSVC cl.exe.
    Khong phu thuoc vswhere.exe hay CMake, bien dich chi mat ~2 giay.
#>
$ErrorActionPreference = "Stop"

$CpRoot = Split-Path -Parent $PSScriptRoot
$BuildDir = Join-Path $CpRoot "build"
$ObjDir = Join-Path $BuildDir "obj"
$OutReleaseDir = Join-Path $BuildDir "Release"

Write-Host "=== FaceLock AI - Bien dich Windows Credential Provider V2 (x64) ===" -ForegroundColor Cyan

# 1. Tim thu muc Visual Studio co VC\Auxiliary\Build\vcvars64.bat
$vsPath = $null
$vswhere = "${env:ProgramFiles(x86)}\Microsoft Visual Studio\Installer\vswhere.exe"
if (Test-Path $vswhere) {
    $cand = & $vswhere -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath 2>$null
    if ($cand -and (Test-Path (Join-Path $cand "VC\Auxiliary\Build\vcvars64.bat"))) {
        $vsPath = $cand
    }
}

if (-not $vsPath) {
    $candidates = @(
        "${env:ProgramFiles(x86)}\Microsoft Visual Studio\2022\BuildTools",
        "${env:ProgramFiles}\Microsoft Visual Studio\2022\Community",
        "${env:ProgramFiles}\Microsoft Visual Studio\2022\Professional",
        "${env:ProgramFiles}\Microsoft Visual Studio\2022\Enterprise",
        "${env:ProgramFiles(x86)}\Microsoft Visual Studio\2019\BuildTools",
        "${env:ProgramFiles(x86)}\Microsoft Visual Studio\2019\Community"
    )
    foreach ($c in $candidates) {
        if (Test-Path (Join-Path $c "VC\Auxiliary\Build\vcvars64.bat")) {
            $vsPath = $c
            break
        }
    }
}

if (-not $vsPath) {
    Write-Host ""
    Write-Host "[CHUA CAI C++ BUILD TOOLS]" -ForegroundColor Yellow
    Write-Host "Khong tim thay VC\Auxiliary\Build\vcvars64.bat." -ForegroundColor Yellow
    Write-Host "Hay mo Visual Studio Installer -> Modify -> chon 'Desktop development with C++'." -ForegroundColor White
    exit 1
}

$vcvars = Join-Path $vsPath "VC\Auxiliary\Build\vcvars64.bat"
Write-Host "Tim thay MSVC tai: $vsPath" -ForegroundColor Green

# 2. Nap bien moi truong MSVC x64 truc tiep vao tien trinh PowerShell
Write-Host "Dang nap moi truong bien dich MSVC x64..." -ForegroundColor Gray
$envDump = cmd.exe /d /c "`"$vcvars`" >nul 2>&1 && set"
if ($LASTEXITCODE -ne 0) {
    throw "Khong the nap vcvars64.bat (ma loi $LASTEXITCODE)."
}
foreach ($line in $envDump) {
    $eq = $line.IndexOf("=")
    if ($eq -gt 0) {
        $k = $line.Substring(0, $eq)
        $v = $line.Substring($eq + 1)
        [System.Environment]::SetEnvironmentVariable($k, $v, "Process")
    }
}

New-Item -ItemType Directory -Force -Path $ObjDir | Out-Null
New-Item -ItemType Directory -Force -Path $OutReleaseDir | Out-Null

$finalDll = Join-Path $OutReleaseDir "FaceLockCredentialProvider.dll"

# 3. Bien dich & lien ket truc tiep bang cl.exe x64 (dung duong dan tuong doi de tranh loi dau cach / Unicode!)
Write-Host "Dang bien dich 5 file C++20..." -ForegroundColor Yellow
Push-Location $CpRoot
try {
    $clArgs = @(
        "/nologo",
        "/O2",
        "/MT",
        "/std:c++20",
        "/W4",
        "/EHsc",
        "/guard:cf",
        "/utf-8",
        "/LD",
        "/DUNICODE",
        "/D_UNICODE",
        "/DWIN32_LEAN_AND_MEAN",
        "/DNOMINMAX",
        "/Iinclude",
        "/Fobuild/obj/",
        "src/dll.cpp",
        "src/helpers.cpp",
        "src/pipe_client.cpp",
        "src/FaceLockCredential.cpp",
        "src/FaceLockProvider.cpp",
        "/Febuild/Release/FaceLockCredentialProvider.dll",
        "/link",
        "/DEF:FaceLockCP.def",
        "/DYNAMICBASE",
        "/NXCOMPAT",
        "/HIGHENTROPYVA",
        "/GUARD:CF",
        "credui.lib",
        "secur32.lib",
        "shlwapi.lib",
        "crypt32.lib",
        "bcrypt.lib",
        "advapi32.lib",
        "user32.lib",
        "gdi32.lib",
        "ole32.lib",
        "oleaut32.lib",
        "uuid.lib"
    )

    & cl.exe @clArgs
    if ($LASTEXITCODE -ne 0) {
        throw "Bien dich C++ that bai (ma loi $LASTEXITCODE)."
    }
} finally {
    Pop-Location
}

if (-not (Test-Path $finalDll)) {
    throw "Khong tim thay file DLL dau ra tai $finalDll"
}

$info = Get-Item $finalDll
Write-Host ""
Write-Host "BIEN DICH THANH CONG!" -ForegroundColor Green
Write-Host "File DLL: $($info.FullName) ($($info.Length) bytes)" -ForegroundColor Green
Write-Host "Buoc tiep theo: Mo PowerShell (Run as Administrator) va chay .\install_provider.ps1" -ForegroundColor Cyan
