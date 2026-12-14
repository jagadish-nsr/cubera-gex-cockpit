"""Mid-session Dhan expiry entitlement re-probe.

JWT hours can look fine while ``/optionchain/expirylist`` returns empty
(14-Dec). Transport circuit HALF_OPEN thrash is not recovery. This module
schedules a ``force_live`` expiry-list probe on a long cool when sticky
``no expiries`` failures are recorded — never invents expiries, never scrapes
Sensex, never marks the desk ready.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

log = logging.getLogger(__name__)

# Long cool: do not burn Dhan quota every chain poll (14-Dec plan Phase 1).
ENTITLEMENT_REPROBE_COOL_S = 600.0
_ENTITLEMENT_SYMBOLS = ("NIFTY", "BANKNIFTY", "SENSEX")

_lock = threading.Lock()
_last_probe_epoch: dict[str, float] = {}
_last_result: dict[str, dict[str, Any]] = {}


def reset_for_tests() -> None:
    with _lock:
        _last_probe_epoch.clear()
        _last_result.clear()


def _is_no_expiries_failure(reason: str) -> bool:
    text = (reason or "").strip().lower()
    return "no expiries" in text or "no live sensex chain" in text


def maybe_reprobe_expiries(
    symbol: str,
    failure_reason: str,
    *,
    now: float | None = None,
    cool_s: float = ENTITLEMENT_REPROBE_COOL_S,
) -> dict[str, Any] | None:
    """Force-live expiry probe when failures look like entitlement death.

    Returns the probe result dict when a probe ran, else None (cooldown /
    not applicable). Exact symbol equality only — never substring.
    """
    sym = (symbol or "").upper().strip()
    if sym not in _ENTITLEMENT_SYMBOLS:
        return None
    if not _is_no_expiries_failure(failure_reason):
        return None
    wall = float(now if now is not None else time.time())
    with _lock:
        last = _last_probe_epoch.get(sym, 0.0)
        if (wall - last) < float(cool_s):
            return None
        _last_probe_epoch[sym] = wall

    from data.dhan_live import fetch_expiry_list

    try:
        exps = fetch_expiry_list(sym, force_live=True) or []
    except Exception as exc:  # noqa: BLE001 — heal path must not raise into fetcher
        result = {
            "symbol": sym,
            "ok": False,
            "n": 0,
            "error": f"{type(exc).__name__}: {exc}",
            "reason": "entitlement_reprobe_error",
        }
        with _lock:
            _last_result[sym] = result
        log.warning("entitlement re-probe %s failed: %s", sym, exc)
        _emit(result)
        return result

    n = len(exps)
    ok = n > 0
    result = {
        "symbol": sym,
        "ok": ok,
        "n": n,
        "error": "" if ok else "no expiries (token/entitlement?)",
        "reason": "" if ok else "no_expiries",
    }
    with _lock:
        _last_result[sym] = result
    if ok:
        log.info("entitlement re-probe %s recovered: %d expiries", sym, n)
        # Allow the next HALF_OPEN canary a clean shot after entitlement returns.
        try:
            from resilience import get_circuit_breaker
            get_circuit_breaker(sym).reset()
        except Exception:
            pass
    else:
        log.warning(
            "entitlement re-probe %s still empty — CRITICAL (token/Data API entitlement?)",
            sym,
        )
    _emit(result)
    return result


def _emit(result: dict[str, Any]) -> None:
    try:
        from app.obs import event
        event(
            "entitlement.reprobe",
            level="INFO" if result.get("ok") else "ERROR",
            ok=bool(result.get("ok")),
            workflow="market_data",
            symbol=result.get("symbol"),
            n_expiries=result.get("n"),
            reason=result.get("reason") or result.get("error") or "",
            message=(
                "expiry entitlement recovered"
                if result.get("ok")
                else "expiry entitlement still dead"
            ),
        )
    except Exception:
        pass


def last_result(symbol: str | None = None) -> dict[str, Any]:
    with _lock:
        if symbol is None:
            return dict(_last_result)
        return dict(_last_result.get((symbol or "").upper().strip()) or {})
