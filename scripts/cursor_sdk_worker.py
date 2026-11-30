#!/usr/bin/env python3
"""Run one Cursor SDK agent turn in the sidecar interpreter (``~/.cubera/sdk-venv``, Python >= 3.10).

``cursor-sdk`` needs Python 3.10+, the cockpit runs on 3.9, so the cursor_sdk provider calls this script
with the sidecar's python. One JSON request on stdin, one JSON reply on stdout. The API key arrives
in the environment (``CURSOR_API_KEY``), never in argv and never in the request.

    {"mode": "check"}                                        -> {"ok": bool, "detail": str}
    {"mode": "run", "model", "cwd", "prompt", "timeout_s"}   -> {"kind": "finished" | "run_failed" | "startup_failed", ...}

``startup_failed`` means the run never executed (auth, config, network); ``run_failed`` means it ran and
ended in a non-finished status. The provider maps them to different exceptions, as the SDK guidance requires.
"""
from __future__ import annotations

import json
import os
import sys
import threading


def _reply(obj: dict) -> int:
    sys.stdout.write(json.dumps(obj))
    sys.stdout.flush()
    return 0


def _check(sdk, key: str) -> dict:
    try:
        models = sdk.Cursor.models.list(api_key=key)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "detail": f"{type(exc).__name__}: {getattr(exc, 'message', exc)}"[:300]}
    ids = [getattr(m, "id", str(m)) for m in models]
    return {"ok": True, "detail": f"{len(ids)} model(s) visible to this key", "models": ids[:50]}


def _run(sdk, key: str, req: dict) -> dict:
    startup_error = getattr(sdk, "CursorAgentError", Exception)
    timer = None
    ids: dict = {}
    try:
        with sdk.Agent.create(model=req["model"], api_key=key,
                              local=sdk.LocalAgentOptions(cwd=str(req["cwd"]))) as agent:
            run = agent.send(req["prompt"])
            ids = {"agent_id": getattr(agent, "agent_id", None), "run_id": getattr(run, "id", None)}
            sys.stderr.write(f"cursor_sdk run started {ids}\n")
            sys.stderr.flush()
            if hasattr(run, "cancel"):
                timer = threading.Timer(float(req.get("timeout_s", 300)), lambda: run.cancel())
                timer.daemon = True
                timer.start()
            result = run.wait()
    except startup_error as exc:
        return {"kind": "startup_failed", "message": str(getattr(exc, "message", exc))[:500],
                "retryable": getattr(exc, "is_retryable", None), "ids": ids}
    finally:
        if timer is not None:
            timer.cancel()
    status = getattr(result, "status", None)
    if status != "finished":
        return {"kind": "run_failed", "status": str(status), "ids": ids}
    return {"kind": "finished", "result": str(getattr(result, "result", "") or ""), "ids": ids}


def main() -> int:
    try:
        import cursor_sdk as sdk  # type: ignore
    except ImportError as exc:
        return _reply({"kind": "startup_failed", "ok": False, "message": f"cursor_sdk import failed: {exc}",
                       "detail": f"cursor_sdk import failed: {exc}"})
    key = os.environ.get("CURSOR_API_KEY", "").strip()
    if not key:
        return _reply({"kind": "startup_failed", "ok": False, "message": "CURSOR_API_KEY is not set",
                       "detail": "CURSOR_API_KEY is not set"})
    try:
        req = json.loads(sys.stdin.read() or "{}")
    except ValueError as exc:
        return _reply({"kind": "startup_failed", "ok": False, "message": f"bad request: {exc}"})
    if req.get("mode") == "check":
        return _reply(_check(sdk, key))
    return _reply(_run(sdk, key, req))


if __name__ == "__main__":
    raise SystemExit(main())
