"""Replace this process when the asyncio loop stops making progress.

A blocking lock on the event-loop thread stops uvicorn from accepting
connections. SIGTERM is not handled while that thread sits in
``pthread_cond_wait``, so a separate thread replaces the process image.
"""

from __future__ import annotations

import asyncio
import os
import sys
import threading
import time
import traceback

STALL_S = 45.0
TICK_S = 1.0

_heartbeat = 0.0
_started = False
_armed_at = 0.0
_expected_beat = 0.0
_mode = "off"  # "hard" | "soft" | "off"


def mode_from_env() -> str | None:
    """Map ``COCKPIT_WATCHDOG`` to ``hard`` / ``soft`` / None (disarmed)."""
    raw = (os.environ.get("COCKPIT_WATCHDOG") or "").strip().lower()
    if raw in ("1", "hard", "restart"):
        return "hard"
    if raw in ("soft", "log", "log-only"):
        return "soft"
    return None


def stalled(now: float, beat: float, armed_at: float, stall_s: float) -> bool:
    """True once the loop has gone ``stall_s`` without a tick.

    ``beat`` is 0 until the first tick. The clock then starts at ``armed_at``
    so a loop that never starts is treated the same as one that stops.
    """
    if stall_s <= 0:
        return False
    anchor = beat if beat > 0 else armed_at
    return (now - anchor) > stall_s


def is_armed() -> bool:
    return _started


def snapshot() -> dict:
    """Lag vs expected 1s beat — used by Admin Observability."""
    now = time.monotonic()
    beat = _heartbeat
    expected = _expected_beat if _expected_beat > 0 else (beat + TICK_S if beat > 0 else now)
    lag_ms = max(0.0, (now - expected) * 1000.0) if _started else 0.0
    return {
        "armed": _started,
        "mode": _mode,
        "lag_ms": round(lag_ms, 1),
        "stall_s": STALL_S,
        "last_beat_age_s": round(now - beat, 1) if beat > 0 else None,
    }


def main_thread_stack(limit: int = 40) -> str:
    """Innermost frames of the main thread.

    The watchdog thread reads this while the loop thread is blocked. The
    blocked call is the last frame.
    """
    ident = threading.main_thread().ident
    frame = sys._current_frames().get(ident) if ident is not None else None
    if frame is None:
        return "main thread stack unavailable"
    lines = traceback.format_stack(frame)
    return "".join(lines[-limit:]).rstrip()


def _emit_watchdog_obs(
    name: str, message: str, stack: str, *, timeout_s: float = 1.5, **extra,
) -> None:
    """Record watchdog event on a bounded helper thread so SQLite lock stalls
    can never block ``os.execv`` recovery."""
    def _write() -> None:
        try:
            from app.obs import event
            event(
                name,
                level="ERROR",
                ok=False,
                workflow="watchdog",
                message=message,
                stack=stack,
                **extra,
            )
        except Exception:
            pass

    worker = threading.Thread(target=_write, name="watchdog-obs", daemon=True)
    worker.start()
    worker.join(timeout=max(0.1, float(timeout_s)))


def _default_restart() -> None:
    stack = main_thread_stack()
    try:
        os.write(2, b"event loop stalled; restarting process\n")
        os.write(2, stack.encode("utf-8", errors="replace") + b"\n")
    except Exception:
        pass
    _emit_watchdog_obs(
        "watchdog.restart",
        "event loop stalled; restarting process",
        stack,
        timeout_s=1.5,
    )
    argv = [sys.executable, *sys.argv]
    if getattr(sys, "frozen", False):
        # argv[0] is already this executable. Repeating it makes the restarted
        # process treat the path as a command-line argument.
        argv = [sys.executable, *sys.argv[1:]]
    os.execv(sys.executable, argv)


def _soft_alert() -> None:
    """Log-only stall signal for 8650/dev — never replaces the process."""
    stack = main_thread_stack()
    try:
        os.write(2, b"event loop stalled; soft watchdog (log-only, no restart)\n")
        os.write(2, stack.encode("utf-8", errors="replace") + b"\n")
    except Exception:
        pass
    _emit_watchdog_obs(
        "watchdog.stall",
        "event loop stalled; soft watchdog (log-only, no restart)",
        stack,
        timeout_s=1.5,
        mode="soft",
    )


def start(
    loop: asyncio.AbstractEventLoop,
    *,
    stall_s: float = STALL_S,
    restart=None,
    soft: bool = False,
) -> None:
    """Arm the watchdog on ``loop``. Further calls in this process do nothing.

    ``soft=True`` (or ``COCKPIT_WATCHDOG=soft``) logs stalls without ``execv``.
    Prod 8640 uses hard mode so a blocked loop cannot leave the desk deaf.
    """
    global _started, _armed_at, _expected_beat, _mode
    if _started:
        return
    _started = True
    _mode = "soft" if soft else "hard"
    if restart is not None:
        restart_fn = restart
    elif soft:
        restart_fn = _soft_alert
    else:
        restart_fn = _default_restart
    _armed_at = time.monotonic()
    _expected_beat = _armed_at + TICK_S

    async def _beat() -> None:
        global _heartbeat, _expected_beat
        while True:
            now = time.monotonic()
            lag_ms = max(0.0, (now - _expected_beat) * 1000.0) if _expected_beat > 0 else 0.0
            _heartbeat = now
            _expected_beat = now + TICK_S
            try:
                from app.obs import metrics as obs_metrics
                obs_metrics.note_loop_lag(lag_ms)
            except Exception:
                pass
            await asyncio.sleep(TICK_S)

    loop.create_task(_beat())

    def _watch() -> None:
        while True:
            time.sleep(TICK_S)
            if stalled(time.monotonic(), _heartbeat, _armed_at, stall_s):
                restart_fn()
                if soft:
                    # Cooldown so a sticky stall re-alerts without spinning.
                    time.sleep(max(stall_s, TICK_S))
                    continue
                return

    threading.Thread(target=_watch, name="event-loop-watchdog", daemon=True).start()
