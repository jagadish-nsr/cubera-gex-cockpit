"""Geometry-first alert tape: stance, confidence, trigger, kill."""

from datetime import datetime, timezone, timedelta

from analytics.market_alert import classify_zone, evaluate_market_alert, pick_fresh_signal

IST = timezone(timedelta(hours=5, minutes=30))


def test_classify_below_magnet_when_walls_coincide():
    geo = classify_zone(spot=22428, call_wall=22500, put_wall=22500, step=50)
    assert geo["zone"] == "BELOW_MAGNET"
    assert geo["through_pts"] == 72


def test_classify_pinned_only_inside_distinct_corridor():
    assert classify_zone(22450, 22700, 22300, 50)["zone"] == "PINNED"
    assert classify_zone(22428, 22500, 22500, 50)["zone"] != "PINNED"
    assert classify_zone(22680, 22700, 22300, 50)["zone"] == "TEST_CALL"
    assert classify_zone(22800, 22700, 22300, 50)["zone"] == "ABOVE_CALL_WALL"


def test_two_strike_corridor_stays_between_the_walls():
    # 28 Oct noon: call 22,700, put 22,600, Nifty step 50. The midpoint and a
    # one-point wiggle are between the walls. A wider corridor still tests the near wall.
    assert classify_zone(22650, 22700, 22600, 50)["zone"] == "PINNED"
    assert classify_zone(22649, 22700, 22600, 50)["zone"] == "PINNED"
    assert classify_zone(22651, 22700, 22600, 50)["zone"] == "PINNED"
    assert classify_zone(22600, 22700, 22600, 50)["zone"] == "TEST_PUT"
    assert classify_zone(22700, 22700, 22600, 50)["zone"] == "TEST_CALL"
    assert classify_zone(22549, 22700, 22600, 50)["zone"] == "BELOW_PUT_WALL"
    assert classify_zone(22620, 23000, 22600, 50)["zone"] == "TEST_PUT"


def test_crossed_walls_do_not_invent_a_breach():
    # Put wall above the call wall is not a corridor. A touch still names that wall.
    assert classify_zone(22750, 22500, 23000, 50)["zone"] == "UNSITUATED"
    assert classify_zone(22700, 22500, 23000, 50)["zone"] == "UNSITUATED"
    assert classify_zone(22500, 22500, 23000, 50)["zone"] == "TEST_CALL"
    assert classify_zone(22520, 22500, 23000, 50)["zone"] == "TEST_CALL"
    assert classify_zone(23000, 22500, 23000, 50)["zone"] == "TEST_PUT"
    assert classify_zone(22980, 22500, 23000, 50)["zone"] == "TEST_PUT"
    assert classify_zone(22400, 22500, 23000, 50)["zone"] == "UNSITUATED"
    assert classify_zone(23100, 22500, 23000, 50)["zone"] == "UNSITUATED"
    # Equidistant is not the case: the nearer wall wins.
    assert classify_zone(22630, 22600, 22680, 50)["zone"] == "TEST_CALL"


def test_lone_wall_still_names_a_breach():
    assert classify_zone(22800, 22700, 0, 50)["zone"] == "ABOVE_CALL_WALL"
    assert classify_zone(22700, 22700, 0, 50)["zone"] == "TEST_CALL"
    assert classify_zone(22400, 22700, 0, 50)["zone"] == "UNSITUATED"
    assert classify_zone(22500, 0, 22600, 50)["zone"] == "BELOW_PUT_WALL"
    assert classify_zone(22600, 0, 22600, 50)["zone"] == "TEST_PUT"
    assert classify_zone(22800, 0, 22600, 50)["zone"] == "UNSITUATED"


def test_crossed_walls_say_the_map_is_not_a_range():
    alert = evaluate_market_alert(
        {
            "spot": 22700,
            "strike_step": 50,
            "is_market_open": True,
            "market_state": "OPEN",
            "as_of_time": "12:30:00 IST",
            "kpis": {
                "call_wall": {"val": 22500},
                "put_wall": {"val": 23000},
                "gamma_flip": {"val": 22600},
                "regime": {"val": "NEGATIVE"},
            },
            "orderflow_alerts": [],
        }
    )
    assert alert["zone"] == "UNSITUATED"
    assert alert["stance"] == "STAY OUT"
    assert "do not form a range" in alert["message"]
    assert "23,000" in alert["message"]
    assert "22,500" in alert["message"]
    assert alert["regime_type"] in ("Put-heavy", "Caution")


def test_put_wall_without_tape_stays_out():
    alert = evaluate_market_alert(
        {
            "spot": 22600,
            "strike_step": 50,
            "is_market_open": True,
            "market_state": "OPEN",
            "is_pre_bell_ephemeral": False,
            "as_of_time": "12:30:00 IST",
            "kpis": {
                "call_wall": {"val": 23000},
                "put_wall": {"val": 22600},
                "gamma_flip": {"val": 22550},
                "regime": {"val": "POSITIVE"},
            },
            "orderflow_alerts": [],
        }
    )
    assert alert["zone"] == "TEST_PUT"
    assert alert["stance"] == "STAY OUT"
    assert alert["confidence"] in ("MED", "LOW")
    assert alert["regime_type"] == "Call-heavy"
    assert "Call-heavy · STAY OUT" in alert["message"]
    assert "put wall" in alert["playbook"].lower()
    assert "22,600" in alert["trigger"] or "22,600" in alert["kill"]
    assert "Outcome:" not in alert["message"]
    assert "Drivers:" not in alert["message"]
    assert "Risk:" not in alert["message"]


def test_put_wall_with_bearish_tape_is_put_watch():
    now = datetime(2026, 10, 23, 12, 30, tzinfo=IST).timestamp()
    alert = evaluate_market_alert(
        {
            "spot": 22600,
            "strike_step": 50,
            "is_market_open": True,
            "market_state": "OPEN",
            "as_of_time": "12:30:00 IST",
            "kpis": {
                "call_wall": {"val": 23000},
                "put_wall": {"val": 22600},
                "gamma_flip": {"val": 22550},
                "regime": {"val": "POSITIVE"},
            },
            "orderflow_alerts": [
                {
                    "type": "CONTINUATION_BEAR",
                    "category": "BEARISH",
                    "score": 82,
                    "status": "NEW",
                    "ts": now - 20,
                    "insight_text": "Seller sweep 2400 units.",
                    "invalidation_level": 22650,
                }
            ],
        },
        now_ts=now,
    )
    assert alert["stance"] == "PUT WATCH"
    assert alert["confidence"] in ("HIGH", "MED")
    assert "22,650" in alert["risk"]
    assert "Stop beyond the wall" in alert["risk"]


def test_pick_fresh_signal_ignores_stale_and_failed():
    now = datetime(2026, 10, 23, 12, 39, tzinfo=IST).timestamp()
    alerts = [
        {"type": "CONTINUATION_BEAR", "score": 90, "status": "FAILED", "ts": now - 30},
        {"type": "CVD_DIVERGENCE_BULL", "score": 68, "status": "NEW", "ts": now - 20},
        {"type": "CONTINUATION_BEAR", "score": 80, "status": "NEW", "ts": now - 400},
        {"type": "ABSORPTION_BULL", "score": 74, "status": "NEW", "ts": now - 40},
    ]
    picked = pick_fresh_signal(alerts, now)
    assert picked["type"] == "ABSORPTION_BULL"


def test_heavy_sector_red_does_not_print_downtrend_when_below_magnet():
    now = datetime(2026, 10, 23, 12, 39, tzinfo=IST).timestamp()
    alert = evaluate_market_alert(
        {
            "spot": 22428,
            "strike_step": 50,
            "is_market_open": True,
            "market_state": "OPEN",
            "is_pre_bell_ephemeral": False,
            "as_of_time": "12:39:02 IST",
            "kpis": {
                "call_wall": {"val": 22500},
                "put_wall": {"val": 22500},
                "gamma_flip": {"val": 22386},
                "regime": {"val": "POSITIVE"},
            },
            "gamma_blast": {"score": 28, "is_expiry": False},
            "market_breadth": {"advances": 1, "declines": 13, "ratio": 0.08},
            "orderflow_alerts": [],
        },
        now_ts=now,
    )
    assert alert["scenario"] == "BELOW_SUPPORT"
    assert alert["stance"] == "STAY OUT"
    assert alert["confidence"] == "MED"
    assert alert["regime_type"] == "Call-heavy"
    assert "72" in alert["message"]
    assert "22,500" in alert["trigger"]
    assert "DOWNTREND" not in alert["badge"]
    assert "institutional selling" not in alert["playbook"].lower()
    assert "1 up and 13 down" not in alert["playbook"]  # breadth stays off the tape
    assert "Call-heavy" in alert["message"]
    assert "Put-heavy" not in alert["message"]


def test_fresh_sentinel_overlays_geometry():
    now = datetime(2026, 10, 23, 12, 39, tzinfo=IST).timestamp()
    alert = evaluate_market_alert(
        {
            "spot": 22450,
            "strike_step": 50,
            "is_market_open": True,
            "market_state": "OPEN",
            "as_of_time": "12:39:02 IST",
            "kpis": {
                "call_wall": {"val": 22700},
                "put_wall": {"val": 22300},
                "gamma_flip": {"val": 22400},
                "regime": {"val": "POSITIVE"},
            },
            "gamma_blast": {"score": 20, "is_expiry": False},
            "market_breadth": {"advances": 4, "declines": 10, "ratio": 0.4},
            "orderflow_alerts": [
                {
                    "type": "CONTINUATION_BEAR",
                    "category": "BEARISH",
                    "score": 82,
                    "status": "NEW",
                    "ts": now - 25,
                    "insight_text": "Seller sweep 2400 units.",
                    "actionable_play": "Stand aside until delta cools.",
                    "invalidation_level": 22520,
                }
            ],
        },
        now_ts=now,
    )
    assert alert["scenario"] == "TAPE_CONTINUATION_BEAR"
    assert alert["zone"] == "PINNED"
    assert alert["stance"] == "PUT WATCH"
    assert "CONTINUATION BEAR" in alert["badge"]
    assert alert["headline"] == "Price is between the walls"
    assert "Seller sweep" in alert["playbook"]
    assert "22,520" in alert["playbook"]
    assert "gets back through" in alert["playbook"]
    assert "STRONG DOWNTREND" not in alert["headline"]
    assert alert["regime_type"] == "Call-heavy"
    assert "Call-heavy · PUT WATCH" in alert["message"]
    assert alert["confidence"] in ("HIGH", "MED", "LOW")


def test_morning_briefing_names_prior_session_book():
    alert = evaluate_market_alert(
        {
            "spot": 22600,
            "strike_step": 50,
            "session_phase": "PRE_MARKET_SETUP",
            "is_morning_briefing": True,
            "is_market_open": False,
            "market_state": "CLOSED",
            "is_pre_bell_ephemeral": False,
            "snapshot_as_of": "15:35:00 IST",
            "kpis": {
                "call_wall": {"val": 22800},
                "put_wall": {"val": 22400},
                "gamma_flip": {"val": 22550},
                "regime": {"val": "NEGATIVE"},
            },
            "pre_market": {
                "status_text": "Previous NSE close ₹22,600 sits 50 pts above the flip ₹22,550.",
                "oi_as_of": "2026-10-12T15:35:00+05:30",
                "fii_bias": "NEUTRAL",
                "prior_session_cvd": 12,
                "is_discovered": False,
                "discovered_spot": None,
            },
        }
    )
    assert alert["scenario"] == "MORNING_BRIEFING"
    assert alert["stance"] == "STAY OUT"
    assert alert["confidence"] == "LOW"
    assert alert["regime_type"] == "Yesterday's book"
    assert "yesterday's book" in alert["message"].lower()
    assert "09:15" in alert["message"] or "09:15" in alert["trigger"]
    assert "22,600" in alert["playbook"]
    assert "12-10-2026 15:35:00 IST" in alert["playbook"]
    assert alert["scenario"] != "PRE_OPEN_SETUP"


def test_pre_open_auction_copy_unchanged_at_0900():
    base = {
        "spot": 22450,
        "strike_step": 50,
        "session_phase": "PRE_MARKET_ENTRY",
        "is_morning_briefing": False,
        "is_pre_bell_ephemeral": True,
        "is_market_open": True,
        "kpis": {
            "call_wall": {"val": 22700},
            "put_wall": {"val": 22300},
            "gamma_flip": {"val": 22400},
            "regime": {"val": "POSITIVE"},
        },
        "gamma_blast": {"score": 10},
        "pre_market": {"is_discovered": False},
        "orderflow_alerts": [{"type": "CONTINUATION_BEAR", "score": 90, "status": "NEW", "ts": 1e18}],
    }
    pre = evaluate_market_alert(base)
    assert pre["scenario"] == "PRE_OPEN_SETUP"
    assert pre["stance"] == "STAY OUT"
    assert "09:15" in pre["outcome"] or "09:15" in pre["trigger"]
    assert "09:08" in pre["drivers"] or "09:08" in pre["trigger"]


def test_pre_open_and_closed_short_circuit():
    base = {
        "spot": 22450,
        "strike_step": 50,
        "kpis": {
            "call_wall": {"val": 22700},
            "put_wall": {"val": 22300},
            "gamma_flip": {"val": 22400},
            "regime": {"val": "POSITIVE"},
        },
        "gamma_blast": {"score": 10},
        "orderflow_alerts": [{"type": "CONTINUATION_BEAR", "score": 90, "status": "NEW", "ts": 1e18}],
    }
    pre = evaluate_market_alert({**base, "is_pre_bell_ephemeral": True, "is_market_open": True, "pre_market": {}})
    assert pre["scenario"] == "PRE_OPEN_SETUP"
    closed = evaluate_market_alert({**base, "is_market_open": False, "market_state": "CLOSED"})
    assert closed["scenario"] == "MARKET_CLOSED"
    assert closed["stance"] == "STAY OUT"
    assert "15:30" in closed["outcome"]
    assert "last snapshot" in closed["outcome"].lower()
    assert "next" in closed["trigger"].lower()


def test_expiry_blast_is_overlay_not_flip_accelerator():
    now = datetime(2026, 10, 23, 14, 10, tzinfo=IST).timestamp()
    alert = evaluate_market_alert(
        {
            "spot": 22410,
            "strike_step": 50,
            "is_market_open": True,
            "as_of_time": "14:10:00 IST",
            "kpis": {
                "call_wall": {"val": 22700},
                "put_wall": {"val": 22300},
                "gamma_flip": {"val": 22420},
                "regime": {"val": "NEGATIVE"},
            },
            "gamma_blast": {
                "score": 72,
                "is_expiry": True,
                "state": "TRIGGERED",
                "badge": "GAMMA BLAST: ACTIVE",
                "cover_known": True,
                "primary_strike": 22400,
                "ignition_pts": 20,
                "proximity_pts": 30,
                "regime_pts": 10,
            },
            "market_breadth": {"advances": 7, "declines": 7, "ratio": 1.0},
            "orderflow_alerts": [],
        },
        now_ts=now,
    )
    assert alert["zone"] == "PINNED"
    assert alert["stance"] == "STAY OUT"
    assert "EXPIRY BLAST" in alert["badge"]
    assert "parity watch" in alert["playbook"]
    assert alert["regime_type"] == "Put-heavy"
    assert "Put-heavy · STAY OUT" in alert["message"]
    assert "Call-heavy" not in alert["message"]
    assert "BIG MOVE COMING" not in alert["badge"]
    assert "short-gamma hedging" not in alert["body"]
    assert alert["text_source"] == "heuristic"


def test_expiry_blast_prefix_refuses_component_blind_score():
    """Nov 17 gap: bare score ≥ 60 without cover/components must not prefix."""
    now = datetime(2026, 10, 23, 14, 10, tzinfo=IST).timestamp()
    alert = evaluate_market_alert(
        {
            "spot": 22410,
            "strike_step": 50,
            "is_market_open": True,
            "as_of_time": "14:10:00 IST",
            "kpis": {
                "call_wall": {"val": 22700},
                "put_wall": {"val": 22300},
                "gamma_flip": {"val": 22420},
                "regime": {"val": "NEGATIVE"},
            },
            "gamma_blast": {
                "score": 72,
                "is_expiry": True,
                "state": "TRIGGERED",
                "badge": "GAMMA BLAST: ACTIVE",
                "cover_known": False,
            },
            "orderflow_alerts": [],
        },
        now_ts=now,
    )
    assert "EXPIRY BLAST" not in alert["badge"]


def test_expiry_pin_prefix_not_blast_siren():
    """Sensex 19 Nov: PIN/COMPRESS must not take the EXPIRY BLAST siren prefix."""
    now = datetime(2026, 11, 12, 14, 20, tzinfo=IST).timestamp()
    alert = evaluate_market_alert(
        {
            "spot": 84500,
            "strike_step": 100,
            "is_market_open": True,
            "as_of_time": "14:20:00 IST",
            "kpis": {
                "call_wall": {"val": 84500},
                "put_wall": {"val": 84500},
                "gamma_flip": {"val": 84400},
                "regime": {"val": "NEUTRAL"},
            },
            "gamma_blast": {
                "score": 66,
                "is_expiry": True,
                "state": "TRIGGERED",
                "badge": "GAMMA PIN: COMPRESS",
                "cover_known": True,
                "primary_strike": 84500,
                "ignition_pts": 18,
                "proximity_pts": 28,
                "regime_pts": 0,
                "pin_geometry": True,
            },
            "orderflow_alerts": [],
        },
        now_ts=now,
    )
    assert "EXPIRY BLAST" not in alert["badge"]
    assert "EXPIRY PIN" in alert["badge"]
    assert "66" in alert["badge"]
    assert "not an expansion blast" in alert["drivers"]


def test_call_wall_watch_needs_bullish_tape():
    now = datetime(2026, 10, 23, 12, 30, tzinfo=IST).timestamp()
    bare = evaluate_market_alert(
        {
            "spot": 22700,
            "strike_step": 50,
            "is_market_open": True,
            "as_of_time": "12:30:00 IST",
            "kpis": {
                "call_wall": {"val": 22700},
                "put_wall": {"val": 22300},
                "gamma_flip": {"val": 22400},
                "regime": {"val": "POSITIVE"},
            },
            "orderflow_alerts": [],
        },
        now_ts=now,
    )
    assert bare["zone"] == "TEST_CALL"
    assert bare["stance"] == "STAY OUT"
    assert "5-minute hold" in bare["trigger"]

    with_tape = evaluate_market_alert(
        {
            "spot": 22700,
            "strike_step": 50,
            "is_market_open": True,
            "as_of_time": "12:30:00 IST",
            "kpis": {
                "call_wall": {"val": 22700},
                "put_wall": {"val": 22300},
                "gamma_flip": {"val": 22400},
                "regime": {"val": "POSITIVE"},
            },
            "orderflow_alerts": [
                {
                    "type": "CONTINUATION_BULL",
                    "category": "BULLISH",
                    "score": 80,
                    "status": "NEW",
                    "ts": now - 15,
                    "insight_text": "Buyer continuation.",
                    "invalidation_level": 22640,
                }
            ],
        },
        now_ts=now,
    )
    assert with_tape["stance"] == "CALL WATCH"
    assert with_tape["confidence"] in ("HIGH", "MED")
    assert "22,640" in with_tape["risk"]
