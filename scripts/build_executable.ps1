# Build the one-file cockpit binary on Windows: dist\CuberaGEX.exe
# PyInstaller cannot cross-compile. Run this on the Windows machine.
# Requires Python 3.11 or newer.

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

function Find-BasePython {
    $candidates = @(
        @{ Exe = "py"; Flag = "-3.13" },
        @{ Exe = "py"; Flag = "-3.12" },
        @{ Exe = "py"; Flag = "-3.11" },
        @{ Exe = "py"; Flag = "-3" },
        @{ Exe = "python"; Flag = "" },
        @{ Exe = "python3"; Flag = "" }
    )
    foreach ($candidate in $candidates) {
        if (-not (Get-Command $candidate.Exe -ErrorAction SilentlyContinue)) {
            continue
        }
        if ($candidate.Flag) {
            & $candidate.Exe $candidate.Flag -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)"
        } else {
            & $candidate.Exe -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)"
        }
        if ($LASTEXITCODE -eq 0) {
            return $candidate
        }
    }
    throw "Python 3.11 or newer is required. Install it from https://www.python.org/downloads/ and tick Add python.exe to PATH."
}

$base = Find-BasePython
$venv = Join-Path $Root "exe_pack\.build-venv"
$venvPython = Join-Path $venv "Scripts\python.exe"
if (-not (Test-Path $venvPython)) {
    Write-Host "Creating $venv"
    if ($base.Flag) {
        & $base.Exe $base.Flag -m venv $venv
    } else {
        & $base.Exe -m venv $venv
    }
    if ($LASTEXITCODE -ne 0) { throw "Could not create the build virtualenv." }
}

Write-Host "Installing build dependencies..."
& $venvPython -m pip install --upgrade pip
if ($LASTEXITCODE -ne 0) { throw "pip upgrade failed." }
& $venvPython -m pip install -r (Join-Path $Root "requirements.txt") pyinstaller
if ($LASTEXITCODE -ne 0) { throw "dependency install failed." }

Write-Host "Building dist\CuberaGEX.exe ..."
& $venvPython -m PyInstaller (Join-Path $Root "exe_pack\cubera.spec") --noconfirm --clean `
    --distpath (Join-Path $Root "dist") --workpath (Join-Path $Root "build")
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed." }

Write-Host ""
Write-Host "Built $(Join-Path $Root 'dist\CuberaGEX.exe')"
Write-Host "Put .env beside that file. Journals and logs are created in the same folder."
Write-Host "Start it with:  dist\CuberaGEX.exe"
Write-Host "The page is http://localhost:8640"
