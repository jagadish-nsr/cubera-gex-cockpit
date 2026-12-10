"""Topology probe prefers /api/health repo_root when lsof stalls."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import web_server
from scripts import run_ci_monitor


def test_health_payload_includes_repo_root():
    assert hasattr(web_server, "health_check")
    # The checkout that loaded the serve module, not getcwd.
    expected = str(Path(web_server.__file__).resolve().parent)
    import asyncio

    body = asyncio.run(web_server.health_check())
    if hasattr(body, "body"):
        payload = json.loads(body.body.decode() if isinstance(body.body, (bytes, bytearray)) else body.body)
    else:
        payload = body
    assert payload["repo_root"] == expected


def test_monitor_probe_uses_health_repo_root_when_lsof_times_out(monkeypatch):
    import subprocess

    def _boom(*_a, **_k):
        raise subprocess.TimeoutExpired(cmd="lsof", timeout=8)

    monkeypatch.setattr(
        "app.ci_agent.session_monitor.subprocess.run",
        _boom,
    )

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def read(self):
            return json.dumps({"repo_root": "/tmp/cubera-gex-cockpit-prod"}).encode()

    monkeypatch.setattr("urllib.request.urlopen", lambda *_a, **_k: _Resp())
    run_ci_monitor._install_topology_health_fallback(8640, "http://127.0.0.1:8640")
    from app.ci_agent import session_monitor as sm

    got = sm.probe_listener_cwd(8640)
    assert got["error"] is None
    assert got["cwds"] == ["/tmp/cubera-gex-cockpit-prod"]
