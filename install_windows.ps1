# One-time (and re-runnable) install for Windows.
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File install_windows.ps1
#   powershell -NoProfile -ExecutionPolicy Bypass -File install_windows.ps1 -Recreate
#   powershell -NoProfile -ExecutionPolicy Bypass -File install_windows.ps1 -Test
#
# Or double-click install_windows.bat (same flags, for example: install_windows.bat -Test).
#
# Requires Python 3.11 or newer from python.org. Tick "Add python.exe to PATH"
# or leave the py launcher installed. Also registers the IST scheduled tasks
# unless -NoSchedule is passed. The PC clock must be India Standard Time.
# See docs/INSTALL.md.

[CmdletBinding()]
param(
    [switch]$Recreate,
    [switch]$Test,
    [switch]$NoSchedule,
    [switch]$Help
)

$ErrorActionPreference = "Stop"
$Root = $PSScriptRoot
Set-Location $Root

function Show-Usage {
    Write-Host @"
Usage: install_windows.bat [-Recreate] [-Test] [-NoSchedule] [-Help]
       powershell -NoProfile -ExecutionPolicy Bypass -File install_windows.ps1 [-Recreate] [-Test] [-NoSchedule]

  Creates .venv with Python 3.11 or newer, installs requirements.txt, and
  copies .env.example to .env when .env is absent. Then registers the IST
  scheduled tasks (docs/INSTALL.md). Safe to re-run.

  -Recreate     Delete the existing .venv and build it again.
  -Test         Run python -m pytest -q after the install.
  -NoSchedule   Skip Task Scheduler. The venv install still runs.
  -Help         Show this help.
"@
}

if ($Help) {
    Show-Usage
    exit 0
}

# BaseFlag is "" or a single launcher token such as -3.12. An empty array
# cannot be stored and read back: PowerShell turns it into $null, and splatting
# that inserts a blank argument Python treats as a script path.
$script:BaseExe = $null
$script:BaseFlag = ""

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
            $script:BaseExe = $candidate.Exe
            $script:BaseFlag = [string]$candidate.Flag
            return
        }
    }
    throw "Python 3.11 or newer was not found. Install it from https://www.python.org/downloads/ and tick Add python.exe to PATH."
}

function Get-BaseLaunchArgs {
    # Comma-wrap so the caller receives one array, not one string per element.
    param(
        [Parameter(Mandatory = $true, ValueFromRemainingArguments = $true)]
        [string[]]$More
    )
    if ($script:BaseFlag) {
        return ,(@($script:BaseFlag) + $More)
    }
    return ,$More
}

function Invoke-Checked {
    param(
        [string]$Exe,
        [string[]]$ArgumentList,
        [string]$What
    )
    & $Exe @ArgumentList
    if ($LASTEXITCODE -ne 0) {
        throw "$What failed (exit $LASTEXITCODE)"
    }
}

Find-BasePython
$versionArgs = Get-BaseLaunchArgs "-c" "import sys; print(sys.executable, sys.version.split()[0])"
$versionLine = & $script:BaseExe @versionArgs
if ($LASTEXITCODE -ne 0) {
    throw "Could not read the base Python version."
}
Write-Host "Base Python: $versionLine"

$venvDir = Join-Path $Root ".venv"
$venvPython = Join-Path $venvDir "Scripts\python.exe"

if ($Recreate -and (Test-Path $venvDir)) {
    Write-Host "Removing $venvDir"
    Remove-Item -Recurse -Force $venvDir
}

if (-not (Test-Path $venvPython)) {
    Write-Host "Creating $venvDir"
    $createArgs = Get-BaseLaunchArgs "-m" "venv" $venvDir
    Invoke-Checked -Exe $script:BaseExe -ArgumentList $createArgs -What "virtualenv creation"
} else {
    Write-Host "Reusing $venvDir (pass -Recreate to rebuild it)"
}

Invoke-Checked -Exe $venvPython -ArgumentList @("-m", "pip", "install", "--upgrade", "pip") -What "pip upgrade"
Invoke-Checked -Exe $venvPython -ArgumentList @("-m", "pip", "install", "-r", (Join-Path $Root "requirements.txt")) -What "requirements install"

$envFile = Join-Path $Root ".env"
$example = Join-Path $Root ".env.example"
if (-not (Test-Path $envFile)) {
    Copy-Item $example $envFile
    Write-Host "Created .env from .env.example."
    Write-Host "Fill in DHAN_CLIENT_ID and DHAN_ACCESS_TOKEN before a live session."
} else {
    Write-Host ".env already present; left it unchanged."
}

New-Item -ItemType Directory -Force -Path (Join-Path $Root "logs") | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $Root "data\journal") | Out-Null

Write-Host "Checking the installed stack..."
$smoke = @'
import config
import dotenv  # noqa: F401
import fastapi  # noqa: F401
import numpy  # noqa: F401
import pandas  # noqa: F401
import uvicorn  # noqa: F401
import yaml  # noqa: F401

if config.DEALER_SIGN_MODEL != "short_call_short_put":
    raise SystemExit(
        "sign model is %s; this install expects short_call_short_put" % config.DEALER_SIGN_MODEL
    )
parts = ["%s lot %s" % (key, config.INDICES[key].lot_size) for key in ("NIFTY", "BANKNIFTY", "SENSEX")]
print("ready:", ", ".join(parts))
print("sign: short_call_short_put")
'@
Invoke-Checked -Exe $venvPython -ArgumentList @("-c", $smoke) -What "import check"

if ($Test) {
    Write-Host "Running tests..."
    Invoke-Checked -Exe $venvPython -ArgumentList @("-m", "pytest", "-q") -What "pytest"
}

if (-not $NoSchedule) {
    Write-Host "Registering the data-collection scheduled tasks..."
    & (Join-Path $Root "scripts\install_schedule_windows.ps1")
    if ($LASTEXITCODE -ne 0) {
        throw "Scheduled-task install failed (exit $LASTEXITCODE). See docs/INSTALL.md."
    }
} else {
    Write-Host "Skipped Task Scheduler (-NoSchedule). Register later with: scripts\install_schedule_windows.ps1"
}

Write-Host @"

Install finished.
  Start the cockpit:  run_prod.bat     http://localhost:8640
  Dev cockpit:         run_dev.bat      http://localhost:8650
  Offline sanity:      .venv\Scripts\python.exe cli.py --demo
  Schedule:            Get-ScheduledTask | Where-Object TaskName -like 'CuberaGEX-*'
  Guide:               docs\INSTALL.md

Launchers use .venv when it is present. The cockpit is not a scheduled task.
"@
