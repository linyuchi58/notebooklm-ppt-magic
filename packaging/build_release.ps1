# Build the Windows installer for 圖文拆剪師.
# All heavy build output goes to %LOCALAPPDATA%\nb_ppt_magic_build (never into the Google Drive folder).
#
#   powershell -ExecutionPolicy Bypass -File packaging\build_release.ps1
#
param(
    [string]$Python = "$env:LOCALAPPDATA\nb_ppt_magic_venvs\all_in_one\Scripts\python.exe",
    [string]$Iscc = ""
)
$ErrorActionPreference = "Stop"

$Project = Split-Path -Parent $PSScriptRoot
$BuildRoot = Join-Path $env:LOCALAPPDATA "nb_ppt_magic_build"
$WorkDir = Join-Path $BuildRoot "work"
$DistDir = Join-Path $BuildRoot "dist"
$OutDir = Join-Path $BuildRoot "release"

$Version = (& $Python -c "import sys; sys.path.insert(0, r'$Project'); import app; print(app.__version__)").Trim()
Write-Host "Building version $Version"

if (-not (& $Python -m PyInstaller --version 2>$null)) {
    & $Python -m pip install pyinstaller
}

New-Item -ItemType Directory -Force $BuildRoot, $OutDir | Out-Null
& $Python -m PyInstaller --noconfirm --clean `
    --workpath $WorkDir --distpath $DistDir `
    (Join-Path $PSScriptRoot "slidecut.spec")
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }

if (-not $Iscc) {
    $candidates = @(
        "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe",
        "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
        "$env:ProgramFiles\Inno Setup 6\ISCC.exe"
    )
    $Iscc = $candidates | Where-Object { Test-Path $_ } | Select-Object -First 1
}
if (-not $Iscc) { throw "Inno Setup 6 (ISCC.exe) not found. Install it from https://jrsoftware.org/isinfo.php" }

& $Iscc "/DAppVersion=$Version" "/DSourceDir=$DistDir\SlideCutStudio" "/DOutputDir=$OutDir" (Join-Path $PSScriptRoot "installer.iss")
if ($LASTEXITCODE -ne 0) { throw "Inno Setup failed" }

# Portable ZIP (unzip and double-click SlideCutStudio.exe)
$Zip = Join-Path $OutDir "SlideCutStudio-Portable-$Version.zip"
if (Test-Path $Zip) { Remove-Item $Zip -Force }
Compress-Archive -Path (Join-Path $DistDir "SlideCutStudio") -DestinationPath $Zip -CompressionLevel Optimal

# Version-free copies so README can use the fixed .../releases/latest/download/<name> links
Copy-Item (Join-Path $OutDir "SlideCutStudio-Setup-$Version.exe") (Join-Path $OutDir "SlideCutStudio-Setup.exe") -Force
Copy-Item $Zip (Join-Path $OutDir "SlideCutStudio-Portable.zip") -Force

Get-ChildItem $OutDir | Select-Object Name, @{n = "MB"; e = { [math]::Round($_.Length / 1MB, 1) } }
