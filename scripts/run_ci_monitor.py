#!/usr/bin/env python3
"""Intraday CI monitor for the production cockpit. Read-only against prod.

    run_ci_monitor.py --once --force --dry-run   # look now, write nothing, send nothing
    run_ci_monitor.py --once                     # one tick inside the 09:00-15:45 window
    run_ci_monitor.py --loop                     # tick every 60 s until the window closes

State lives in ~/.cubera/ci_agent.db (override with CUBERA_CI_DB). Nothing is written under
the prod tree, no Dhan call is made, and no order is placed. Exit code 2 means the dry run
found at least one P0 or P1 signal.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.ci_agent import config, notify, session_monitor  # noqa: E402


def _install_topology_health_fallback(port: int, base_url: str) -> None:
    """Prefer /api/health repo_root when lsof stalls (10 Dec topology.unverified)."""
    original = session_monitor.probe_listener_cwd

    def _probe(port_arg: int) -> dict:
        try:
            from urllib.request import urlopen
            url = f"{base_url.rstrip('/')}/api/health"
            with urlopen(url, timeout=2.0) as resp:  # noqa: S310 - local cockpit only
                payload = json.loads(resp.read().decode("utf-8"))
            root = (payload or {}).get("repo_root")
            if root:
                return {"pids": [], "cwds": [str(root)], "error": None}
        except Exception:
            pass
        return original(port_arg)

    session_monitor.probe_listener_cwd = _probe  # type: ignore[assignment]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="run a single tick (default)")
    mode.add_argument("--loop", action="store_true", help="tick every --interval seconds until the window closes")
    ap.add_argument("--force", action="store_true", help="ignore the monitor window (for testing)")
    ap.add_argument("--dry-run", action="store_true", help="read prod, print signals, write and notify nothing")
    ap.add_argument("--interval", type=float, default=60.0)
    ap.add_argument("--base-url", default=session_monitor.DEFAULT_BASE_URL)
    ap.add_argument("--port", type=int, default=8640)
    ap.add_argument("--prod-dir", default=str(config.PROD_DIR))
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    args = ap.parse_args(argv)

    prod_dir = Path(args.prod_dir)
    _install_topology_health_fallback(args.port, args.base_url)
    if args.loop:
        if args.dry_run or args.force:
            ap.error("--loop cannot be combined with --dry-run or --force")
        # run_loop writes its own `ci-monitor` job row (the dead-man switch reads it). A crash outside
        # its per-tick handling must still raise a P1 and exit non-zero so launchd restarts it.
        try:
            ticks = session_monitor.run_loop(interval_s=args.interval, prod_dir=prod_dir,
                                             base_url=args.base_url, port=args.port)
        except Exception as exc:  # noqa: BLE001
            err = f"{type(exc).__name__}: {exc}"
            notify.notify("job.failed", "P1", "JOB|ci-monitor", "CI monitor crashed", err[:300], cooldown_s=900)
            print(f"monitor crashed: {err}")
            return 1
        print(f"monitor finished after {ticks} tick(s)")
        return 0

    result = session_monitor.run_tick(
        probe=session_monitor.ProdProbe(args.base_url), prod_dir=prod_dir, force=args.force,
        dry_run=args.dry_run, port=args.port,
    )
    sigs = [
        {"fingerprint": s.fingerprint, "severity": s.severity, "title": s.title, "description": s.description}
        for s in result.signals
    ]
    if args.json:
        print(json.dumps({"ran": result.ran, "reason": result.reason, "session_date": result.session_date,
                          "signals": sigs, "summary": result.summary, "snapshot": result.snapshot},
                         indent=2, default=str))
    elif not result.ran:
        print(f"not run: {result.reason}")
    else:
        print(f"{result.session_date} tick {result.tick}: {len(sigs)} signal(s)"
              + (" [dry run: nothing written]" if args.dry_run else ""))
        for s in sorted(sigs, key=lambda x: x["severity"]):
            print(f"  [{s['severity']}] {s['title']} - {s['description']}")
    if args.dry_run and any(s["severity"] in ("P0", "P1") for s in sigs):
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
