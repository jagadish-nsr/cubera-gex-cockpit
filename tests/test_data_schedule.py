"""The install schedule is the full capture set, and every launcher file exists."""
from __future__ import annotations

import subprocess
from pathlib import Path

from scripts.data_schedule import BEGIN, END, JOBS, cron_block

ROOT = Path(__file__).resolve().parents[1]

# The single-checkout set. Dual-tree cron (setup_mac_cron.sh) is a separate
# installer and staggers prod by three minutes; it is not this list.
EXPECTED = {
    "timeseries": ("*/5", "9-15", "1-5", "run_timeseries.sh"),
    "logger-open": ("20", "9", "1-5", "run_logger.sh"),
    "logger-close": ("0", "15", "1-5", "run_logger.sh"),
    "participant-oi": ("0", "18", "1-5", "run_participant_oi.sh"),
    "participant-oi-retry": ("0", "21", "1-5", "run_participant_oi.sh"),
    "futures-buildup": ("0", "18", "1-5", "run_futures_buildup.sh"),
    "futures-buildup-retry": ("0", "21", "1-5", "run_futures_buildup.sh"),
    "liquidation-inputs": ("0", "18", "1-5", "run_liquidation_inputs.sh"),
    "liquidation-inputs-retry": ("0", "21", "1-5", "run_liquidation_inputs.sh"),
    "big-money": ("10", "9", "1-5", "run_big_money.sh"),
    "blast-ticks": ("55", "12", "1-5", "run_blast_ticks.sh"),
    "muhurat-collect": ("*/5", "14-15", "*", "run_muhurat_collect.sh"),
    "muhurat-big-money": ("10", "14", "*", "run_muhurat_big_money.sh"),
}


def test_the_schedule_is_the_full_capture_set_and_the_files_exist():
    assert {job.name for job in JOBS} == set(EXPECTED)
    assert len({job.task_name for job in JOBS}) == len(JOBS)
    for job in JOBS:
        minute, hour, dow, launcher = EXPECTED[job.name]
        assert (job.minute, job.hour, job.day_of_week, job.launcher_sh) == (minute, hour, dow, launcher)
        assert (ROOT / job.launcher_sh).is_file()
        assert (ROOT / job.launcher_bat).is_file()
        assert job.task_name.startswith("CuberaGEX-")
        assert job.days in ("weekdays", "daily")
        assert (job.day_of_week == "*") == (job.days == "daily")


def test_cron_block_names_every_launcher_and_no_separate_gamma_blast_job():
    text = cron_block("/repo/cubera")
    assert text.startswith(BEGIN + "\n")
    assert text.rstrip().endswith(END)
    for job in JOBS:
        line = f"{job.minute} {job.hour} * * {job.day_of_week} /repo/cubera/{job.launcher_sh}"
        assert line in text
    assert "run_gamma_blast" not in text
    assert "IST" in text


def test_print_mode_matches_the_module_and_exits_before_crontab():
    script = (ROOT / "scripts" / "install_schedule_macos.sh").read_text(encoding="utf-8")
    print_at = script.index('== "print"')
    crontab_at = script.index("| crontab -")
    assert print_at < crontab_at
    offset = subprocess.run(["date", "+%z"], text=True, capture_output=True, check=True)
    if offset.stdout.strip() != "+0530":
        return
    printed = subprocess.run(
        ["bash", str(ROOT / "scripts" / "install_schedule_macos.sh"), "--print"],
        text=True, capture_output=True, check=False,
    )
    assert printed.returncode == 0, printed.stderr
    assert printed.stdout == cron_block(str(ROOT))
