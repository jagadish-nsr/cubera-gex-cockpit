# Installing Cubera GEX Cockpit

Decision-support for Nifty, Bank Nifty, and Sensex index options. The install
builds a local `.venv`, and it registers the data-collection schedule. Nothing
in this install places an order.

The cockpit itself stays a program you start. The schedule is the background
capture that fills `data/journal/` when the screen is closed.

## Before you install

1. Install **Python 3.11 or newer**.
   - macOS: python.org or `brew install python@3.12`.
   - Windows: python.org. On the first installer screen, tick **Add python.exe to PATH**.
2. Set the computer's timezone to **India Standard Time (UTC+5:30, Kolkata)**.
   Cron and Task Scheduler fire on the local clock. Every job below is an IST
   wall time. The installer stops if the clock is anything else.
3. You will fill in Dhan credentials after the install. The copy of `.env` is
   created from `.env.example` only when `.env` is not already there.

## macOS

From the project folder:

```bash
./install_macos.sh
```

That creates `.venv`, installs `requirements.txt`, copies `.env.example` to
`.env` when needed, and registers the cron. Useful flags:

| Flag | Effect |
|---|---|
| `--recreate` | Delete `.venv` and build it again |
| `--test` | Run the test suite after the packages install |
| `--no-schedule` | Stop after the venv. Register later with the command below |

Refresh or remove the cron on its own:

```bash
scripts/install_schedule_macos.sh            # install or refresh
scripts/install_schedule_macos.sh --print    # show the lines, write nothing
scripts/install_schedule_macos.sh --remove   # remove this folder's block
crontab -l                                   # what is registered
```

**Two checkouts on one Mac.** If this folder's parent contains both
`cubera-gex-cockpit` and `cubera-gex-cockpit-prod`, the installer runs
`setup_mac_cron.sh` instead. That registers both trees. Prod runs three
minutes later so the two trees do not call the exchange at the same moment.
Big-money, blast ticks, and the Muhurat futures tape are on the prod tree in
that layout.

## Windows

Double-click `install_windows.bat`, or from the project folder:

```bat
install_windows.bat
```

Approve the administrator prompt. Wake-from-sleep tasks need it. Flags, in
front of the script or after the `.bat` name:

| Flag | Effect |
|---|---|
| `-Recreate` | Delete `.venv` and build it again |
| `-Test` | Run the test suite after the packages install |
| `-NoSchedule` | Stop after the venv |

Register the tasks later, from an elevated PowerShell:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install_schedule_windows.ps1
```

Check them:

```powershell
Get-ScheduledTask | Where-Object TaskName -like 'CuberaGEX-*'
```

Re-running the schedule script replaces the `CuberaGEX-*` tasks. It also
removes the older names (`NiftyGEX-TimeSeries`, `BankNiftyGEX-TimeSeries`,
`GEX-FuturesBuildup`, `GEX-ParticipantOI`, `NiftyGEX-OpenLog`,
`NiftyGEX-AfternoonLog`, `NiftyGEX-GammaBlast`, `BankNiftyGEX-GammaBlast`,
`GEX-BigMoneyCollector`, `GEX-BlastTicks`) when those are still registered,
so two tasks do not capture the same book.

To remove one task:

```powershell
Unregister-ScheduledTask -TaskName CuberaGEX-TimeSeries -Confirm:$false
```

## The schedule

All times are IST. Weekday jobs run Monday to Friday. A fire outside the
session is a no-op for the intraday scripts. An NSE holiday can still produce
a stale row; the OI staleness flag marks it. The evening jobs walk back to
the last published file.

| Task | When (IST) | What it writes |
|---|---|---|
| `CuberaGEX-TimeSeries` | every 5 min, 09:00–15:55, weekdays | `data/journal/timeseries/<SYMBOL>/` and `data/journal/oi_strikes/<SYMBOL>/` for Nifty, Bank Nifty, and Sensex |
| `CuberaGEX-LoggerOpen` | 09:20 weekdays | `data/journal/sessions.csv` |
| `CuberaGEX-LoggerClose` | 15:00 weekdays | `data/journal/sessions.csv` |
| `CuberaGEX-ParticipantOI` | 18:00 weekdays | `data/journal/participant_oi/` |
| `CuberaGEX-ParticipantOI-Retry` | 21:00 weekdays | same capture, if 18:00 was early |
| `CuberaGEX-FuturesBuildup` | 18:00 weekdays | `data/journal/futures/NIFTY/` and `data/journal/futures/BANKNIFTY/` |
| `CuberaGEX-FuturesBuildup-Retry` | 21:00 weekdays | same capture |
| `CuberaGEX-LiquidationInputs` | 18:00 weekdays | NSE SPAN file and the Dhan futures tape for the margin-stress map |
| `CuberaGEX-LiquidationInputs-Retry` | 21:00 weekdays | same capture |
| `CuberaGEX-BigMoney` | 09:10 weekdays, runs through the close | `data/journal/big_money_raw/` and the big-money event log. Waits for 09:15. A second start leaves the live process alone |
| `CuberaGEX-BlastTicks` | 12:55 weekdays, runs through the close | `data/journal/blast_ticks/`. Waits for the 13:00 freeze. An index that does not expire today is skipped |
| `CuberaGEX-MuhuratCollect` | every 5 min, 14:00–15:55, every calendar day | Muhurat session snapshots. Exits immediately on an ordinary day |
| `CuberaGEX-MuhuratBigMoney` | 14:10 every calendar day | Muhurat futures tape. Exits immediately on an ordinary day |

Run logs sit next to the data: `timeseries_run.log`, `logger_run.log`,
`participant_oi_run.log`, `futures_buildup_run.log`,
`liquidation_inputs_run.log`, `big_money_cron.log`, `blast_ticks_run.log`.

### Not a separate task

- **1-minute gamma-blast rows** are written by `CuberaGEX-TimeSeries`. On an
  expiry afternoon that fire stays up from 13:00 IST and writes
  `data/journal/gamma_blast/<SYMBOL>/`. `setup_gamma_blast_scheduler.ps1` is
  retired and registers nothing.
- **The cockpit** (`run_prod.sh` / `run_prod.bat`, http://localhost:8640) is
  started by you. While it is open it captures as well. The schedule is what
  keeps the journal going when it is closed.
- **The CI agent** (`scripts/setup_ci_agent_launchd.sh`) is an optional Mac
  ops schedule. It is a different set of launchd jobs, it reads prod, and it
  is not part of this install. `plan` shows it; `install` registers it. The
  Mac must already be on IST.

## Single executable

The cockpit can also be built as one file. PyInstaller does not cross-compile, so build the Mac binary on a Mac and the Windows binary on Windows. The build needs Python 3.11 or newer. It creates `exe_pack/.build-venv`, installs `requirements.txt` plus PyInstaller, and writes `dist/`. The binary, the build tree, and that venv are gitignored. Promotion still runs the git worktree. This file is a portable copy of the screen.

macOS, including Apple silicon:

```bash
scripts/build_executable.sh
./dist/CuberaGEX
```

Windows:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\build_executable.ps1
dist\CuberaGEX.exe
```

The page is http://localhost:8640. Pass `--port` to listen elsewhere. The first start unpacks the file into a temporary directory and can take about a minute before http://localhost:8640/api/health answers. Later starts are faster.

On first launch the program creates `.env`, `data/`, and `logs/` in the same folder as the executable. `.env` is copied from `.env.example` when that file is missing. Paste `DHAN_CLIENT_ID` and `DHAN_ACCESS_TOKEN` there, or keep the token in `data/.dhan_token` beside the executable. Journals stay in that folder across launches. The code inside the executable is not a place to edit.

This binary is one cockpit process and it owns the Dhan chain. It is not the production pair of ingest plus serve. It does not register the capture schedule. A machine that should collect in the background still uses the installer earlier in this guide.

macOS may refuse a downloaded binary until you allow it in Privacy & Security, or run `xattr -dr com.apple.quarantine dist/CuberaGEX`.

## After the install

Edit `.env`:

```
DATA_SOURCE=auto
DHAN_CLIENT_ID=...
DHAN_ACCESS_TOKEN=...
```

The same token can live in the gitignored file `data/.dhan_token`. Big-money
and blast ticks need a current Dhan token; they retry until one is present.
The access token is static in this app's config and is still the 24-hour Dhan
token, so paste a fresh one before the session that needs the tape.

Start the screen:

```bash
./run_prod.sh          # macOS, http://localhost:8640
```

```bat
run_prod.bat           # Windows, http://localhost:8640
```

The installer prints the lot size it read from `config.INDICES` and the sign
convention `short_call_short_put`. Those are the live settings. An offline
check that does not touch the network:

```bash
.venv/bin/python cli.py --demo
```

```bat
.venv\Scripts\python.exe cli.py --demo
```

Launchers use `.venv` when that directory exists.
