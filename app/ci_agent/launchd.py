"""launchd definitions for the CI agent, and the install / uninstall / status logic.

The schedule lives here as data so a test can read it: every job the dead-man switch watches must have
an entry, at a time before that job's deadline. ``scripts/setup_ci_agent_launchd.sh`` is the entry point.

Times are IST wall-clock. launchd uses the Mac's local zone, so install refuses on any other zone.
Nothing here starts the agent against prod with write access: every job is read-only against prod.
"""

from __future__ import annotations

import plistlib
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from app.ci_agent import config, deadman

LABEL_PREFIX = "com.jagadish.cubera-ci-"
WEEKDAYS = (1, 2, 3, 4, 5)
SATURDAY = (6,)
PATH_ENV = "/usr/bin:/bin:/usr/sbin:/sbin:/usr/local/bin:/opt/homebrew/bin"


@dataclass(frozen=True)
class Spec:
    name: str
    script: str
    args: tuple = ()
    at: Optional[tuple] = None            # (hour, minute)
    days: tuple = WEEKDAYS                # launchd Weekday numbers; () means every day
    interval_s: Optional[int] = None      # StartInterval instead of a calendar time
    run_at_load: bool = False
    restart_on_crash: bool = False
    note: str = ""


SPECS = (
    Spec("monitor", "run_ci_monitor.py", ("--loop",), at=(9, 0), restart_on_crash=True,
         note="60 s read-only monitor of prod, 09:00 to the end of the window; restarts only after a crash"),
    Spec("deadman", "run_ci_deadman.py", interval_s=120, run_at_load=True,
         note="independent dead-man switch: monitor heartbeat, job deadlines, coverage gaps"),
    Spec("digest-intraday", "run_ci_job.py", ("digest-intraday",), at=(15, 50)),
    Spec("eval-close", "run_ci_job.py", ("eval-close",), at=(16, 5),
         note="post-session evaluation, planning of new items, daily ops checks"),
    Spec("eval-eod", "run_ci_job.py", ("eval-eod",), at=(21, 15), note="end-of-day pass once settled files exist"),
    Spec("canary", "run_ci_job.py", ("canary",), at=(22, 0), days=(),
         note="every detector must still fire on its known-fault fixture"),
    Spec("weekly", "run_ci_job.py", ("weekly",), at=(10, 0), days=SATURDAY, note="weekly postmortem draft"),
    Spec("monthly", "run_ci_job.py", ("monthly", "--if-first-trading-day"), at=(10, 30),
         note="Ops Excellence scorecard; fires on weekdays and runs only on the first NSE trading day"),
)


def label(spec: Spec) -> str:
    return LABEL_PREFIX + spec.name


def calendar(spec: Spec) -> Optional[list]:
    if spec.at is None:
        return None
    hour, minute = spec.at
    if not spec.days:
        return [{"Hour": hour, "Minute": minute}]
    return [{"Weekday": d, "Hour": hour, "Minute": minute} for d in spec.days]


def render(spec: Spec, *, python: str, root: Path, log_dir: Path) -> dict:
    d: dict = {
        "Label": label(spec),
        "ProgramArguments": [python, str(root / "scripts" / spec.script), *spec.args],
        "WorkingDirectory": str(root),
        "EnvironmentVariables": {"PATH": PATH_ENV, "PYTHONUNBUFFERED": "1"},
        "StandardOutPath": str(log_dir / f"{spec.name}.log"),
        "StandardErrorPath": str(log_dir / f"{spec.name}.log"),
        "RunAtLoad": spec.run_at_load,
        "ProcessType": "Background",
    }
    cal = calendar(spec)
    if cal is not None:
        d["StartCalendarInterval"] = cal
    if spec.interval_s:
        d["StartInterval"] = spec.interval_s
    if spec.restart_on_crash:
        d["KeepAlive"] = {"SuccessfulExit": False}
        d["ThrottleInterval"] = 30
    return d


def plist_bytes(spec: Spec, **kw) -> bytes:
    return plistlib.dumps(render(spec, **kw), sort_keys=True)


def coverage_problems() -> list:
    """Every job the dead-man switch expects must be scheduled before its deadline."""
    problems = []
    by_name = {s.name: s for s in SPECS}
    for job, _kind, deadline in deadman.JOB_DEADLINES:
        key = "monitor" if job == "ci-monitor" else job
        spec = by_name.get(key)
        if spec is None or spec.at is None:
            problems.append(f"{job}: no scheduled launchd entry")
        elif spec.at >= deadline:
            problems.append(f"{job}: scheduled {spec.at} is not before its dead-man deadline {deadline}")
    return problems


def zone_ok() -> bool:
    return time.strftime("%z") == "+0530"


Runner = Callable[[list], "subprocess.CompletedProcess"]


def _run(cmd: list):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=30)


@dataclass
class Result:
    actions: list = field(default_factory=list)
    errors: list = field(default_factory=list)


def install(*, root: Path, python: str, agents_dir: Path, log_dir: Path, uid: int, dry_run: bool = False,
            run: Runner = _run, only: Optional[list] = None) -> Result:
    res = Result()
    for spec in SPECS:
        if only and spec.name not in only:
            continue
        path = agents_dir / f"{label(spec)}.plist"
        res.actions.append(f"write {path}")
        res.actions.append(f"launchctl bootstrap gui/{uid} {path.name}")
        if dry_run:
            continue
        agents_dir.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        path.write_bytes(plist_bytes(spec, python=python, root=root, log_dir=log_dir))
        run(["launchctl", "bootout", f"gui/{uid}/{label(spec)}"])          # idempotent: ignore "not loaded"
        out = run(["launchctl", "bootstrap", f"gui/{uid}", str(path)])
        if out.returncode != 0:
            res.errors.append(f"{label(spec)}: {(out.stderr or out.stdout).strip()[:200]}")
    return res


def uninstall(*, agents_dir: Path, uid: int, dry_run: bool = False, run: Runner = _run) -> Result:
    res = Result()
    for spec in SPECS:
        path = agents_dir / f"{label(spec)}.plist"
        res.actions.append(f"launchctl bootout gui/{uid}/{label(spec)}; remove {path}")
        if dry_run:
            continue
        run(["launchctl", "bootout", f"gui/{uid}/{label(spec)}"])
        path.unlink(missing_ok=True)
    return res


def status(*, agents_dir: Path, uid: int, run: Runner = _run) -> list:
    rows = []
    for spec in SPECS:
        path = agents_dir / f"{label(spec)}.plist"
        loaded = run(["launchctl", "print", f"gui/{uid}/{label(spec)}"]).returncode == 0
        rows.append({"job": spec.name, "label": label(spec), "installed": path.exists(), "loaded": loaded})
    return rows


def default_paths() -> dict:
    home = Path.home()
    return {"root": config.DEV_DIR, "agents_dir": home / "Library" / "LaunchAgents",
            "log_dir": config.ci_db_path().parent / "logs"}
