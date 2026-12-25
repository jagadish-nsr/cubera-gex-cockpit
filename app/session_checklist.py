"""Automated first-30-min session-open checklist (Admin + /api/health companion).

Mirrors the 12-Nov operator checklist without inventing market data.
"""

from __future__ import annotations

from datetime import datetime, time
from typing import Any

from app.admin.clock import IST, as_ist, now_ist


def _ideas_probe(symbol: str = "NIFTY") -> dict[str, Any]:
    """Peek at the Ideas latch (memory or shared latest_rec pickle) — never invents."""
    try:
        import web_server
        win = web_server._ACTIVE_STATE.get("window") or "current_week"
        batch = web_server._latest_rec_batch(symbol, win)
        if batch is None:
            return {"ok": False, "count": 0, "summary": "", "reason": "no_batch_yet"}
        ideas = []
        for attr in (
            "ce_recommendations",
            "pe_recommendations",
            "tactical_ce_recommendations",
            "tactical_pe_recommendations",
            "bookmarked_recommendations",
        ):
            ideas.extend(list(getattr(batch, attr, None) or []))
        summary = str(getattr(batch, "executive_summary", "") or "")
        vwap_blackout = "Missing session VWAP" in summary
        return {
            "ok": (len(ideas) > 0) or (not vwap_blackout),
            "count": len(ideas),
            "summary": summary[:200],
            "vwap_blackout": vwap_blackout,
            "reason": "vwap_blackout" if vwap_blackout else ("empty_ok" if not ideas else ""),
        }
    except Exception as exc:
        return {"ok": False, "count": 0, "summary": "", "reason": f"ideas_probe_error:{exc}"}


_ENTITLEMENT_SYMBOLS = ("NIFTY", "BANKNIFTY", "SENSEX")


def _expiry_entitlement_probe(
    symbols: tuple[str, ...] = _ENTITLEMENT_SYMBOLS,
) -> dict[str, Any]:
    """Live Dhan expiry-list probe — token hours ≠ Data API entitlement.

    14 Dec: JWT looked fine while every index returned no expiries all day.
    Uses ``force_live=True`` so a stale disk cache cannot greenwash entitlement.
    Never invents expiries; NSE scrape is not a pass.
    """
    from data.dhan_live import fetch_expiry_list

    per: dict[str, dict[str, Any]] = {}
    missing: list[str] = []
    for sym in symbols:
        try:
            exps = fetch_expiry_list(sym, force_live=True) or []
        except Exception as exc:  # noqa: BLE001 — checklist must not raise
            per[sym] = {"ok": False, "n": 0, "error": f"{type(exc).__name__}: {exc}"}
            missing.append(sym)
            continue
        n = len(exps)
        ok = n > 0
        per[sym] = {"ok": ok, "n": n, "error": "" if ok else "no expiries (token/entitlement?)"}
        if not ok:
            missing.append(sym)
    return {
        "ok": len(missing) == 0,
        "missing": missing,
        "per_symbol": per,
        "reason": (
            ""
            if not missing
            else "no_expiries:" + ",".join(missing) + " (token/entitlement?)"
        ),
    }


def _chain_yield_reason(now: datetime) -> str:
    """Non-empty when this process must not spend the /optionchain quota (serve in session)."""
    try:
        import config
        from data.dhan_live import chain_yield_reason

        return chain_yield_reason(session_open=bool(config.is_chain_ingest_open(now)))
    except Exception:  # noqa: BLE001 — checklist must not raise
        return ""


def _owner_book_entitlement(
    readiness: dict[str, Any],
    yield_reason: str,
    symbols: tuple[str, ...] = _ENTITLEMENT_SYMBOLS,
) -> dict[str, Any]:
    """Entitlement from the quota owner's published books, for a process that must yield.

    22 Dec: the serve process yielded every live probe in session and reported
    all three indices as "no expiries". Only a fresh, non-degraded, Dhan-sourced
    book counts; an NSE scrape or an unknown source is not a pass.
    """
    chains = ((readiness or {}).get("probes") or {}).get("chains") or {}
    per: dict[str, dict[str, Any]] = {}
    missing: list[str] = []
    for sym in symbols:
        ch = chains.get(sym) or {}
        src = str(ch.get("data_source") or "")
        if not ch.get("ok"):
            err = ch.get("reason") or "no_published_chain"
        elif ch.get("degraded"):
            err = ch.get("reason") or "lkgs_degraded"
        elif not src.lower().startswith("dhan"):
            err = f"book_source={src or 'unknown'}"
        else:
            err = ""
        per[sym] = {
            "ok": not err,
            "n": None,
            "error": err,
            "evidence": "owner_book",
            "age_s": ch.get("age_s"),
            "data_source": src,
        }
        if err:
            missing.append(sym)
    detail = ",".join(f"{s}({per[s]['error']})" for s in missing)
    return {
        "ok": not missing,
        "missing": missing,
        "per_symbol": per,
        "mode": "owner_book",
        "yield_reason": yield_reason,
        "reason": "" if not missing else f"owner_book_not_fresh_dhan:{detail}",
    }


def _futures_map_probe(*, warm: bool = True) -> dict[str, Any]:
    """Scrip-master futures map — empty map means Full FUT / orderbook / footprint dark."""
    try:
        from app.ws_spot_feed import get_status, warm_futures_map

        n = 0
        if warm:
            fmap = warm_futures_map()
            n = len(fmap or {})
        else:
            n = int((get_status() or {}).get("fut_map_n") or 0)
        st = get_status() or {}
        ok = n > 0
        return {
            "ok": ok,
            "n": n,
            "ws_error": st.get("ws_error"),
            "reason": "" if ok else "futures_map_empty",
        }
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "n": 0, "ws_error": str(exc), "reason": f"futures_map_probe_error:{exc}"}


def build_session_checklist(
    *,
    now: datetime | None = None,
    version: str | None = None,
) -> dict[str, Any]:
    import config
    from data.holidays import is_trading_day
    from app.readiness import TOKEN_MIN_HOURS, build_readiness

    now = as_ist(now or now_ist())
    market_open = bool(config.is_market_open(now))
    readiness = build_readiness(market_open=market_open)
    ideas = _ideas_probe("NIFTY")

    after_ideas_window = now.time().replace(tzinfo=None) >= time(9, 16)
    pre_open = (
        is_trading_day(now.date())
        and now.time().replace(tzinfo=None) < time(9, 15)
    )
    # Token floor applies pre-open (blocking) and throughout the cash session.
    token_gate_active = pre_open or market_open
    checks: list[dict[str, Any]] = []

    checks.append({
        "id": "version",
        "label": "Process version reported",
        "ok": bool(version),
        "detail": version or "missing",
    })

    token = (readiness.get("probes") or {}).get("token") or {}
    hours = token.get("hours_left")
    token_ok = bool(token.get("ok"))
    if not token and token_gate_active:
        # Older readiness mocks without token probe — treat as unknown fail when gated.
        token_ok = False
    checks.append({
        "id": "token_hours",
        "label": f"Dhan token ≥ {TOKEN_MIN_HOURS:.0f}h (pre-open / session)",
        "ok": (not token_gate_active) or token_ok,
        "detail": (
            "off_gate"
            if not token_gate_active
            else (token.get("reason") or (f"hours_left={hours}" if hours is not None else "token_unknown"))
        ),
        "skipped": not token_gate_active,
    })

    # Token hours ≠ Data API entitlement. Probe live expiry lists pre-open / session.
    # A process that must yield the chain quota reads the owner's books instead.
    yield_reason = _chain_yield_reason(now) if token_gate_active else ""
    if not token_gate_active:
        entitlement = {"ok": True, "missing": [], "per_symbol": {}, "reason": "off_gate"}
    elif yield_reason:
        entitlement = _owner_book_entitlement(readiness, yield_reason)
    else:
        entitlement = _expiry_entitlement_probe()
    checks.append({
        "id": "dhan_expiries",
        "label": "Dhan expiry entitlement (NIFTY/BN/SX)",
        "ok": (not token_gate_active) or bool(entitlement.get("ok")),
        "detail": (
            "off_gate"
            if not token_gate_active
            else (
                entitlement.get("reason")
                or ("owner_book_fresh_dhan" if entitlement.get("mode") == "owner_book" else "expiries_ok")
            )
        ),
        "skipped": not token_gate_active,
    })

    # Warm scrip/futures map on every gated checklist hit; fail loud after 09:16.
    after_futmap_deadline = now.time().replace(tzinfo=None) >= time(9, 16)
    futmap_gate = bool(token_gate_active)
    futmap = _futures_map_probe(warm=futmap_gate) if futmap_gate else {
        "ok": True, "n": 0, "reason": "off_gate",
    }
    # After 09:16 in session, empty map is a hard fail. Pre-open still warms.
    futmap_must_pass = bool(market_open and after_futmap_deadline)
    checks.append({
        "id": "futures_map",
        "label": "Futures map resolved (scrip master)",
        "ok": (not futmap_must_pass) or bool(futmap.get("ok")),
        "detail": (
            "before_09:16"
            if token_gate_active and not after_futmap_deadline
            else (
                "off_gate"
                if not token_gate_active
                else (futmap.get("reason") or f"n={futmap.get('n')}")
            )
        ),
        "skipped": not futmap_must_pass,
    })

    checks.append({
        "id": "readiness",
        "label": "Readiness ready (or off-session)",
        "ok": bool(readiness.get("ready")),
        "detail": (
            f"mode={readiness.get('degrade_mode') or '—'}; "
            + (",".join(readiness.get("reasons") or []) or "ready")
        ),
    })
    chains = (readiness.get("probes") or {}).get("chains") or {}
    any_chain = any(c.get("ok") for c in chains.values())
    checks.append({
        "id": "chain",
        "label": "At least one fresh chain publish",
        "ok": (not market_open) or any_chain,
        "detail": "off_session" if not market_open else (
            "ok" if any_chain else "no_fresh_chain"
        ),
    })
    spots = (readiness.get("probes") or {}).get("spots") or {}
    any_spot = any(s.get("ok") for s in spots.values())
    checks.append({
        "id": "spot",
        "label": "At least one fresh spot quote",
        "ok": (not market_open) or any_spot,
        "detail": "off_session" if not market_open else (
            "ok" if any_spot else "no_fresh_spot"
        ),
    })
    feed = (readiness.get("probes") or {}).get("feed") or {}
    checks.append({
        "id": "feed",
        "label": "Spot WS feed live in session",
        "ok": (not market_open) or bool(feed.get("ok")),
        "detail": feed.get("reason") or ("live" if feed.get("ok") else "not_live"),
    })
    circuits = (readiness.get("probes") or {}).get("circuits") or {}
    open_cbs = [s for s, c in circuits.items() if not c.get("ok")]
    checks.append({
        "id": "circuits",
        "label": "No OPEN circuit breakers",
        "ok": len(open_cbs) == 0,
        "detail": ",".join(open_cbs) if open_cbs else "all_closed",
    })

    ingest = (readiness.get("probes") or {}).get("ingest") or {}
    ingest_required = bool(ingest.get("required"))
    checks.append({
        "id": "ingest_heartbeat",
        "label": "Ingest heartbeat (dual-process)",
        "ok": (not ingest_required) or bool(ingest.get("ok")),
        "detail": (
            "combined_mode" if not ingest_required
            else (ingest.get("reason") or f"age={ingest.get('age_s')}s")
        ),
        "skipped": not ingest_required,
    })

    ideas_applicable = market_open and after_ideas_window
    checks.append({
        "id": "ideas_vwap",
        "label": "Ideas after 09:16 — not VWAP-blackout",
        "ok": (not ideas_applicable) or bool(ideas.get("ok")),
        "detail": (
            "before_09:16" if market_open and not after_ideas_window
            else ("off_session" if not market_open
                  else f"count={ideas.get('count')} {ideas.get('reason') or ideas.get('summary') or ''}")
        ),
        "skipped": not ideas_applicable,
    })

    from app.slo_monitor import probe_tape_completeness, probe_vwap_blackout
    vwap = probe_vwap_blackout()
    checks.append({
        "id": "vwap_refuse_burn",
        "label": "No sustained Missing session VWAP refuses",
        "ok": (not market_open) or bool(vwap.get("ok")),
        "detail": (
            "off_session" if not market_open
            else f"refuses={vwap.get('count')} / {vwap.get('window_min')}m"
        ),
        "skipped": not market_open,
    })
    tape = probe_tape_completeness(now=now, market_open=market_open)
    checks.append({
        "id": "tape_completeness",
        "label": "Sentinel 1m tape vs expected",
        "ok": bool(tape.get("ok")),
        "detail": tape.get("reason") or f"worst_frac={tape.get('worst_frac')}",
        "skipped": tape.get("reason") in ("too_early", "off_session") and tape.get("ok"),
    })

    nse = (readiness.get("probes") or {}).get("nse_fallback") or {}
    checks.append({
        "id": "nse_fallback",
        "label": "Book from Dhan (not NSE scrape)",
        "ok": (not market_open) or not bool(nse.get("active")),
        "detail": (
            "off_session" if not market_open
            else (
                nse.get("reason")
                or (
                    f"ok lifetime_nse_fallback={nse.get('lifetime_count', 0)}"
                    if not nse.get("active")
                    else "book_from_nse_scrape"
                )
            )
        ),
        "skipped": not market_open,
    })

    failed = [c for c in checks if not c.get("ok") and not c.get("skipped")]
    return {
        "as_of": now.isoformat(timespec="seconds"),
        "market_open": market_open,
        "pre_open": pre_open,
        "pass": len(failed) == 0,
        "failed": [c["id"] for c in failed],
        "checks": checks,
        "readiness": readiness,
        "ideas": ideas,
        "vwap": vwap,
        "tape": tape,
        "degrade_mode": readiness.get("degrade_mode"),
        "slo_doc": "docs/sli-slo.md",
    }
