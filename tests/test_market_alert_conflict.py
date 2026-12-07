"""The alert tape de-sizes a WATCH on a conflicted book (CLAUDE.md), same as the GO desk and Ideas.

Plan 2.3 asked that a stance "cannot CALL WATCH while conflict is true". We keep the stance
(rewriting it would flicker the tape every time spot hovers at the flip) and instead cap
confidence at MED and lead the playbook with the de-size line. A STAY OUT is unchanged.
"""

from __future__ import annotations

import inspect
from datetime import datetime, timedelta, timezone

import pytest

from analytics.market_alert import (
    CONFLICT_CONF_CAP,
    apply_conflict_to_watch,
    book_conflict_state,
    evaluate_market_alert,
)

IST = timezone(timedelta(hours=5, minutes=30))
NOW = datetime(2026, 10, 23, 12, 30, tzinfo=IST).timestamp()


def _payload(regime_kpi=None, *, spot=22600, tape=True):
    """Spot on the put wall with fresh bearish tape: PUT WATCH, all three confidence bits."""
    return {
        "spot": spot,
        "strike_step": 50,
        "is_market_open": True,
        "market_state": "OPEN",
        "as_of_time": "12:30:00 IST",
        "kpis": {
            "call_wall": {"val": 23000},
            "put_wall": {"val": 22600},
            "gamma_flip": {"val": 22550},
            "regime": regime_kpi if regime_kpi is not None else {"val": "POSITIVE"},
        },
        "orderflow_alerts": [
            {
                "type": "CONTINUATION_BEAR", "category": "BEARISH", "score": 82,
                "status": "NEW", "ts": NOW - 20, "insight_text": "Seller sweep 2400 units.",
                "invalidation_level": 22650,
            }
        ] if tape else [],
    }


# --- pure helpers -----------------------------------------------------------------


@pytest.mark.parametrize(
    "kpis,expected",
    [
        (None, (False, False)),
        ({}, (False, False)),
        ({"regime": None}, (False, False)),
        ({"regime": "POSITIVE"}, (False, False)),  # not a dict: no flags, no raise
        ({"regime": {"val": "POSITIVE"}}, (False, False)),
        ({"regime": {"conflict": True}}, (True, False)),
        ({"regime": {"dex_conflict": True}}, (False, True)),
        ({"regime": {"conflict": True, "dex_conflict": True}}, (True, True)),
    ],
)
def test_book_conflict_state(kpis, expected):
    assert book_conflict_state(kpis) == expected


@pytest.mark.parametrize("stance", ["CALL WATCH", "PUT WATCH"])
def test_watch_is_capped_and_led_by_the_de_size_line(stance):
    conf, drivers = apply_conflict_to_watch(
        stance=stance, confidence="HIGH", drivers="Tape agrees.",
        book_conflict=True, dex_conflict=False,
    )
    assert conf == CONFLICT_CONF_CAP == "MED"
    assert drivers == "Book/flip conflict: de-size and wait for confirmation. Tape agrees."


def test_both_conflicts_are_named():
    _, drivers = apply_conflict_to_watch(
        stance="CALL WATCH", confidence="MED", drivers="",
        book_conflict=True, dex_conflict=True,
    )
    assert drivers == "Book/flip conflict + GEX/DEX conflict: de-size and wait for confirmation."


def test_cap_never_raises_a_lower_confidence():
    for conf in ("LOW", "MED"):
        out, _ = apply_conflict_to_watch(
            stance="PUT WATCH", confidence=conf, drivers="", book_conflict=True, dex_conflict=False,
        )
        assert out == conf


def test_stay_out_and_clean_books_are_untouched():
    assert apply_conflict_to_watch(
        stance="STAY OUT", confidence="HIGH", drivers="d", book_conflict=True, dex_conflict=True,
    ) == ("HIGH", "d")
    assert apply_conflict_to_watch(
        stance="CALL WATCH", confidence="HIGH", drivers="d", book_conflict=False, dex_conflict=False,
    ) == ("HIGH", "d")


# --- the whole alert --------------------------------------------------------------


def test_conflicted_watch_is_med_with_the_de_size_line_and_stance_kept():
    clear = evaluate_market_alert(_payload(), now_ts=NOW)
    assert clear["stance"] == "PUT WATCH" and clear["confidence"] == "HIGH"
    assert clear["book_conflict"] is False and clear["gex_dex_conflict"] is False
    assert "de-size" not in clear["playbook"]

    conflicted = evaluate_market_alert(
        _payload({"val": "POSITIVE", "conflict": True, "dex_conflict": False}), now_ts=NOW,
    )
    assert conflicted["stance"] == "PUT WATCH"  # same read, same trigger and kill
    assert conflicted["trigger"] == clear["trigger"] and conflicted["kill"] == clear["kill"]
    assert conflicted["confidence"] == "MED"
    assert conflicted["book_conflict"] is True and conflicted["gex_dex_conflict"] is False
    assert "Book/flip conflict: de-size and wait for confirmation." in conflicted["playbook"]
    assert "PUT WATCH · MED" in conflicted["message"]
    assert "Stop beyond the wall" in conflicted["playbook"]  # stop rule is not dropped


def test_dex_conflict_alone_also_caps():
    out = evaluate_market_alert(
        _payload({"val": "POSITIVE", "dex_conflict": True}), now_ts=NOW,
    )
    assert out["confidence"] == "MED" and out["gex_dex_conflict"] is True
    assert "GEX/DEX conflict" in out["playbook"]


def test_stay_out_alert_records_the_flag_without_a_de_size_line():
    out = evaluate_market_alert(
        _payload({"val": "POSITIVE", "conflict": True}, tape=False), now_ts=NOW,
    )
    assert out["stance"] == "STAY OUT"
    assert out["book_conflict"] is True
    assert "de-size and wait" not in out["playbook"]


# --- wiring: the watch-episode path builds its own payload ------------------------


def test_watch_episode_payload_carries_the_conflict_flags():
    """The second evaluate_market_alert caller must pass the same flags the cockpit does."""
    import web_server as ws

    assert "_book_conflict_kpi(" in inspect.getsource(ws._wall_chase_watch_sync)
