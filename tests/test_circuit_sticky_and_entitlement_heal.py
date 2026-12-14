"""Sticky CB permanent-failure class + mid-session entitlement re-probe."""

from __future__ import annotations

import time
from unittest import mock

from app import entitlement_heal
from resilience.circuit_breaker import (
    CircuitBreaker,
    CircuitState,
    is_permanent_failure,
)


def test_is_permanent_failure_markers():
    assert is_permanent_failure("Dhan returned no expiries (token/entitlement?)")
    assert is_permanent_failure("No live SENSEX chain (RuntimeError: no expiries)")
    assert not is_permanent_failure("HTTP 429")
    assert not is_permanent_failure("timeout")


def test_sticky_open_after_repeated_no_expiries_canaries():
    cb = CircuitBreaker(
        key="SENSEX_STICKY",
        failure_threshold=1,
        cooldown_seconds=0.05,
        max_cooldown_seconds=0.05,
        sticky_probe_limit=3,
        sticky_cooldown_seconds=600.0,
    )
    cb.record_failure("no expiries (token/entitlement?)")
    assert cb.state == CircuitState.OPEN

    for _ in range(3):
        time.sleep(0.07)
        assert cb.state == CircuitState.HALF_OPEN
        cb.record_failure("Dhan returned no expiries (token/entitlement?)")
        assert cb.state == CircuitState.OPEN

    assert cb.sticky is True
    assert cb.current_cooldown == 600.0
    assert cb.sticky_probe_failures >= 3

    cb.reset()
    assert cb.sticky is False
    assert cb.state == CircuitState.CLOSED
    assert cb.current_cooldown == cb.base_cooldown


def test_transient_half_open_failure_does_not_sticky():
    cb = CircuitBreaker(
        key="NIFTY_TRANSIENT",
        failure_threshold=1,
        cooldown_seconds=0.05,
        max_cooldown_seconds=0.2,
        sticky_probe_limit=3,
        sticky_cooldown_seconds=600.0,
    )
    cb.record_failure("timeout")
    time.sleep(0.07)
    assert cb.state == CircuitState.HALF_OPEN
    cb.record_failure("timeout again")
    assert cb.state == CircuitState.OPEN
    assert cb.sticky is False
    assert cb.current_cooldown <= 0.2


def test_sticky_survives_transient_half_open_failure():
    """Once latched, timeout/429 must not clear sticky (Bugbot high)."""
    cb = CircuitBreaker(
        key="SENSEX_STICKY_MIXED",
        failure_threshold=1,
        cooldown_seconds=0.05,
        max_cooldown_seconds=0.05,
        sticky_probe_limit=2,
        sticky_cooldown_seconds=0.05,  # short so the canary can fire in-test
    )
    cb.record_failure("no expiries")
    for _ in range(2):
        time.sleep(0.07)
        assert cb.state == CircuitState.HALF_OPEN
        cb.record_failure("no expiries (token/entitlement?)")
    assert cb.sticky is True

    time.sleep(0.07)
    assert cb.state == CircuitState.HALF_OPEN
    cb.record_failure("timeout")
    assert cb.state == CircuitState.OPEN
    assert cb.sticky is True
    assert cb.current_cooldown == cb.sticky_cooldown
    assert cb.sticky_probe_failures >= 2
    # Production sticky cool is 600s; keep the production constant honest.
    assert CircuitBreaker("PROBE", sticky_cooldown_seconds=600.0).sticky_cooldown == 600.0


def test_entitlement_reprobe_force_live_and_cooldown(monkeypatch):
    entitlement_heal.reset_for_tests()
    calls: list[tuple] = []

    def _fetch(sym, force_live=False, **kwargs):
        calls.append((sym, force_live))
        return []

    monkeypatch.setattr("data.dhan_live.fetch_expiry_list", _fetch)
    monkeypatch.setattr("app.obs.event", lambda *a, **k: None)

    out = entitlement_heal.maybe_reprobe_expiries(
        "SENSEX", "no expiries (token/entitlement?)", now=1000.0, cool_s=600.0,
    )
    assert out is not None
    assert out["ok"] is False
    assert out["n"] == 0
    assert calls == [("SENSEX", True)]

    # Cooldown
    assert entitlement_heal.maybe_reprobe_expiries(
        "SENSEX", "no expiries", now=1100.0, cool_s=600.0,
    ) is None
    assert len(calls) == 1

    # Non-entitlement failure skipped
    assert entitlement_heal.maybe_reprobe_expiries(
        "NIFTY", "HTTP 429", now=2000.0,
    ) is None


def test_entitlement_reprobe_success_resets_circuit(monkeypatch):
    entitlement_heal.reset_for_tests()
    from resilience import get_circuit_breaker, reset_all_circuits

    reset_all_circuits()
    cb = get_circuit_breaker("NIFTY")
    cb.record_failure("no expiries")
    cb.record_failure("no expiries")
    cb.record_failure("no expiries")
    assert cb.state == CircuitState.OPEN

    monkeypatch.setattr(
        "data.dhan_live.fetch_expiry_list",
        lambda sym, force_live=False, **k: ["2026-12-16", "2026-12-23"],
    )
    monkeypatch.setattr("app.obs.event", lambda *a, **k: None)

    out = entitlement_heal.maybe_reprobe_expiries(
        "NIFTY", "Dhan returned no expiries (token/entitlement?)", now=5000.0,
    )
    assert out["ok"] is True
    assert out["n"] == 2
    assert cb.state == CircuitState.CLOSED
