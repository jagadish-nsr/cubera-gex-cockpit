"""IST data-collection schedule for one checkout.

Times are India Standard Time. Cron and Windows Task Scheduler both fire on the
machine's local clock, so the installers refuse to register these jobs unless
the computer is set to IST (UTC+5:30).

This is the full capture set for a single install: the weekday journal jobs,
the evening retries, the big-money tape, the expiry-day blast tick tape, and
the Muhurat session. The 1-minute gamma-blast rows are not a separate job.
``log_timeseries.py --once`` stays up and writes them on an expiry afternoon.

A developer machine with both ``cubera-gex-cockpit`` and
``cubera-gex-cockpit-prod`` keeps using ``setup_mac_cron.sh`` (the prod tree
runs three minutes later). This module is the schedule for one folder.
"""
from __future__ import annotations

import json
import sys
from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class Job:
    name: str
    task_name: str
    minute: str
    hour: str
    day_of_week: str          # cron: 1-5 = Mon-Fri, * = every day
    launcher_sh: str
    launcher_bat: str
    comment: str
    start: str                # local IST time of the first fire, HH:MM
    days: str                 # "weekdays" or "daily"
    repeat_minutes: int = 0   # 0 = fire once
    duration_minutes: int = 0
    limit_minutes: int = 30


JOBS: tuple[Job, ...] = (
    Job(
        "timeseries", "CuberaGEX-TimeSeries", "*/5", "9-15", "1-5",
        "run_timeseries.sh", "run_timeseries.bat",
        "Nifty, Bank Nifty, and Sensex GEX plus per-strike OI, every 5 min from 09:00 through 15:55 IST. Weekends and the off-session window skip. On an expiry day the same fire keeps writing 1-min gamma-blast rows until the F and O close.",
        "09:00", "weekdays", repeat_minutes=5, duration_minutes=420, limit_minutes=480,
    ),
    Job(
        "logger-open", "CuberaGEX-LoggerOpen", "20", "9", "1-5",
        "run_logger.sh", "run_logger.bat",
        "Session snapshot at 09:20 IST, weekdays.",
        "09:20", "weekdays", limit_minutes=20,
    ),
    Job(
        "logger-close", "CuberaGEX-LoggerClose", "0", "15", "1-5",
        "run_logger.sh", "run_logger.bat",
        "Session snapshot at 15:00 IST, weekdays.",
        "15:00", "weekdays", limit_minutes=20,
    ),
    Job(
        "participant-oi", "CuberaGEX-ParticipantOI", "0", "18", "1-5",
        "run_participant_oi.sh", "run_participant_oi.bat",
        "Client, DII, FII, and Pro OI at 18:00 IST. NSE often publishes the prior session first.",
        "18:00", "weekdays", limit_minutes=30,
    ),
    Job(
        "participant-oi-retry", "CuberaGEX-ParticipantOI-Retry", "0", "21", "1-5",
        "run_participant_oi.sh", "run_participant_oi.bat",
        "Same participant-OI capture at 21:00 IST, for a file that was not up at 18:00.",
        "21:00", "weekdays", limit_minutes=30,
    ),
    Job(
        "futures-buildup", "CuberaGEX-FuturesBuildup", "0", "18", "1-5",
        "run_futures_buildup.sh", "run_futures_buildup.bat",
        "Nifty and Bank Nifty futures OI build-up from the F&O bhavcopy, 18:00 IST.",
        "18:00", "weekdays", limit_minutes=30,
    ),
    Job(
        "futures-buildup-retry", "CuberaGEX-FuturesBuildup-Retry", "0", "21", "1-5",
        "run_futures_buildup.sh", "run_futures_buildup.bat",
        "Same futures build-up at 21:00 IST.",
        "21:00", "weekdays", limit_minutes=30,
    ),
    Job(
        "liquidation-inputs", "CuberaGEX-LiquidationInputs", "0", "18", "1-5",
        "run_liquidation_inputs.sh", "run_liquidation_inputs.bat",
        "NSE SPAN file and the Dhan futures tape for the margin-stress map, 18:00 IST.",
        "18:00", "weekdays", limit_minutes=30,
    ),
    Job(
        "liquidation-inputs-retry", "CuberaGEX-LiquidationInputs-Retry", "0", "21", "1-5",
        "run_liquidation_inputs.sh", "run_liquidation_inputs.bat",
        "Same margin-stress inputs at 21:00 IST.",
        "21:00", "weekdays", limit_minutes=30,
    ),
    Job(
        "big-money", "CuberaGEX-BigMoney", "10", "9", "1-5",
        "run_big_money.sh", "run_big_money.bat",
        "Index-futures tape from 09:10 IST. The collector waits for 09:15 and stops at the F and O close. A second start leaves the live process alone.",
        "09:10", "weekdays", limit_minutes=480,
    ),
    Job(
        "blast-ticks", "CuberaGEX-BlastTicks", "55", "12", "1-5",
        "run_blast_ticks.sh", "run_blast_ticks.bat",
        "Expiry-day option ticks from 12:55 IST. The driver waits for the 13:00 freeze, skips an index that does not expire today, and stops at the F and O close.",
        "12:55", "weekdays", limit_minutes=240,
    ),
    Job(
        "muhurat-collect", "CuberaGEX-MuhuratCollect", "*/5", "14-15", "*",
        "run_muhurat_collect.sh", "run_muhurat_collect.bat",
        "Muhurat afternoon snapshots, every 5 min from 14:00 through 15:55 IST, every calendar day. The launcher exits immediately unless today is a listed Muhurat session.",
        "14:00", "daily", repeat_minutes=5, duration_minutes=120, limit_minutes=150,
    ),
    Job(
        "muhurat-big-money", "CuberaGEX-MuhuratBigMoney", "10", "14", "*",
        "run_muhurat_big_money.sh", "run_muhurat_big_money.bat",
        "Muhurat futures tape at 14:10 IST, every calendar day. No-op unless today is a listed Muhurat session.",
        "14:10", "daily", limit_minutes=180,
    ),
)

BEGIN = "# BEGIN cubera-gex schedule"
END = "# END cubera-gex schedule"


def cron_block(root: str) -> str:
    """Crontab lines for this checkout. ``root`` is the absolute repository path."""
    root = root.rstrip("/")
    lines = [
        BEGIN,
        f"# checkout: {root}",
        "# Times below are IST. The Mac timezone must be Asia/Kolkata (UTC+5:30).",
    ]
    for job in JOBS:
        lines.append(f"# {job.name}: {job.comment}")
        lines.append(
            f"{job.minute} {job.hour} * * {job.day_of_week} {root}/{job.launcher_sh}"
        )
    lines.append(END)
    return "\n".join(lines) + "\n"


def job_dicts() -> list[dict]:
    return [asdict(job) for job in JOBS]


def main(argv: list[str] | None = None) -> int:
    import argparse
    parser = argparse.ArgumentParser(description="Print the IST data-collection schedule.")
    parser.add_argument("--root", help="Absolute checkout path, required with --cron")
    parser.add_argument("--cron", action="store_true", help="Print crontab lines")
    parser.add_argument("--json", action="store_true", help="Print the job list as JSON")
    args = parser.parse_args(argv)
    if args.cron:
        if not args.root:
            parser.error("--cron requires --root")
        sys.stdout.write(cron_block(args.root))
        return 0
    if args.json:
        json.dump(job_dicts(), sys.stdout, indent=2)
        sys.stdout.write("\n")
        return 0
    parser.error("pass --cron --root PATH or --json")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
