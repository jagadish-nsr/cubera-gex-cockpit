"""Gamma-blast crossover logic — pure, hand-checkable (parity-based, sign-free)."""

from app.gammablast import (atm_strike, blast_score, crossover_state,
                            detect_crossovers, evaluate_dashboard_gamma_blast,
                            gamma_concentration, grade_blast, next_strike,
                            pick_anchors, reset_strike_oi_history, strike_oi,
                            strike_premiums)


def _strikes(spot=24000):
    # call_ltp - put_ltp tracks spot - strike (put-call parity), by construction.
    return [
        {"strike": 23900.0, "call_ltp": 130.0, "put_ltp": 30.0, "net_gex": 5e8,
         "call_doi": 100, "put_doi": 900},
        {"strike": 24000.0, "call_ltp": 70.0, "put_ltp": 70.0, "net_gex": 9e9,
         "call_doi": 400, "put_doi": 420},
        {"strike": 24100.0, "call_ltp": 30.0, "put_ltp": 130.0, "net_gex": -2e9,
         "call_doi": 700, "put_doi": 120},
    ]


def test_atm_and_anchors():
    assert atm_strike([23900, 24000, 24100], 23980) == 24000.0
    # magnet snaps to the listed strike nearest the (possibly off-grid) magnet.
    a = pick_anchors(_strikes(), spot=23980, magnet=24010)
    assert a == {"magnet": 24000.0, "atm": 24000.0}


def test_strike_premiums_lookup():
    assert strike_premiums(_strikes(), 24100.0) == (30.0, 130.0)
    assert strike_premiums(_strikes(), 99999.0) == (None, None)
    assert strike_premiums(_strikes(), None) == (None, None)


def test_crossover_state_by_parity():
    # call richer => spot above strike; put richer => below; equal => at the cross.
    assert crossover_state(130, 30)["side"] == "call_rich"
    assert crossover_state(30, 130)["side"] == "put_rich"
    assert crossover_state(71, 70)["side"] == "at_cross"      # within tol
    assert crossover_state(None, 70) is None                  # missing premium


def test_detect_crossovers_sign_flip():
    # put_rich -> ... -> call_rich is ONE crossover (spot crossed up through K).
    series = [
        {"time_ist": "14:00", "call": 20, "put": 120},   # put_rich
        {"time_ist": "14:15", "call": 40, "put": 100},   # put_rich
        {"time_ist": "14:30", "call": 90, "put": 50},    # call_rich  <- cross
        {"time_ist": "14:45", "call": 130, "put": 20},   # call_rich
    ]
    evs = detect_crossovers(series)
    assert len(evs) == 1
    assert evs[0]["time_ist"] == "14:30"
    assert evs[0]["from"] == "put_rich" and evs[0]["to"] == "call_rich"


def test_gamma_concentration_ranks_by_exposure():
    out = gamma_concentration(_strikes(), spot=24000, n=2, band_pts=600)
    assert [r["strike"] for r in out] == [24000.0, 24100.0]   # |9e9| > |2e9| > |5e8|
    assert out[0]["net_gex"] == 9e9 and out[0]["dist"] == 0.0


def test_strike_oi_and_next_strike():
    rows = [{"strike": 23900.0, "call_oi": 11, "put_oi": 12},
            {"strike": 24000.0, "call_oi": 400, "put_oi": 420},
            {"strike": 24100.0, "call_oi": 33, "put_oi": 34}]
    assert strike_oi(rows, 24000.0) == (400, 420)
    assert strike_oi(rows, 99999.0) == (None, None)
    assert next_strike(rows, 24000.0, "up") == 24100.0
    assert next_strike(rows, 24000.0, "down") == 23900.0
    assert next_strike(rows, 24100.0, "up") is None            # no strike above


def test_blast_score_true_break_covering_and_clear_path():
    # ITM (call) writers COVER hard (−36%), premium expands, wall ahead eroding
    # (07-03 down-cross of 24350, read on the call side by symmetry): TRUE-leaning.
    crossed = [{"call_oi": 189000, "call_ltp": 109.0, "put_oi": 0, "put_ltp": 0},
               {"call_oi": 121000, "call_ltp": 129.0, "put_oi": 0, "put_ltp": 0}]
    ahead = [{"call_oi": 321000, "call_ltp": None, "put_oi": 0, "put_ltp": None},
             {"call_oi": 259000, "call_ltp": None, "put_oi": 0, "put_ltp": None}]
    sc = blast_score("up", crossed, ahead)
    assert sc["cover_frac"] < -0.3 and sc["prem_exp"] > 0
    assert sc["score"] >= 60 and sc["grade"].startswith("TRUE")


def test_blast_score_weak_when_intact_wall_ahead_caps():
    # ITM writers cover only mildly (−12%), premium up, but a BIG non-eroding wall
    # ahead (07-02 up-cross of 24150): capped → WEAK, not TRUE.
    crossed = [{"call_oi": 85000, "call_ltp": 122.0, "put_oi": 0, "put_ltp": 0},
               {"call_oi": 74000, "call_ltp": 148.0, "put_oi": 0, "put_ltp": 0}]
    ahead = [{"call_oi": 188000, "call_ltp": None, "put_oi": 0, "put_ltp": None},
             {"call_oi": 178000, "call_ltp": None, "put_oi": 0, "put_ltp": None}]
    sc = blast_score("up", crossed, ahead)
    assert 35 <= sc["score"] < 60 and "WEAK" in sc["grade"]


def test_blast_score_fake_when_writers_defend():
    # ITM-side OI RISES (writers adding = active defence) → forced FAKE regardless.
    crossed = [{"call_oi": 100000, "call_ltp": 120.0, "put_oi": 0, "put_ltp": 0},
               {"call_oi": 118000, "call_ltp": 95.0, "put_oi": 0, "put_ltp": 0}]
    sc = blast_score("up", crossed)
    assert sc["cover_frac"] > 0 and "FAKE" in sc["grade"] and "defending" in sc["grade"]


def test_grade_blast_components_reproduce_the_buckets():
    # clear path, strong cover + thrust => TRUE
    assert grade_blast(-0.2, 0.1)["grade"].startswith("TRUE")
    # same ignition/thrust but a BIG non-eroding wall ahead caps it => WEAK
    assert "WEAK" in grade_blast(-0.2, 0.1, wall_ratio=9.0, wall_frac=0.0)["grade"]
    # mild cover, no thrust => WEAK; barely any cover => FAKE (pin/cap)
    assert "WEAK" in grade_blast(-0.05, 0.0)["grade"]
    assert grade_blast(-0.01, 0.0)["grade"] == "FAKE-leaning (pin/cap)"
    # writers ADDING OI (cover>+0.05) => forced FAKE (defending) regardless of score
    assert "defending" in grade_blast(0.1, -0.1)["grade"]


def test_grade_blast_matches_blast_score():
    # the live blast_score must delegate to grade_blast → identical score/grade
    crossed = [{"call_oi": 189000, "call_ltp": 109.0}, {"call_oi": 121000, "call_ltp": 129.0}]
    sc = blast_score("up", crossed)                      # no wall ahead
    g = grade_blast(sc["cover_frac"], sc["prem_exp"])
    assert g["score"] == sc["score"] and g["grade"] == sc["grade"]


def test_blast_score_defensive_none():
    assert blast_score("sideways", [{"call_oi": 1}]) is None    # bad direction
    assert blast_score("up", []) is None                        # no data
    assert blast_score("up", [{"call_oi": 0, "call_ltp": 0}]) is None  # zero start OI


def test_expired_near_book_names_no_wall():
    from datetime import datetime, timezone
    from unittest.mock import MagicMock
    reset_strike_oi_history()
    dash = MagicMock()
    dash.levels.spot = 23810.0
    dash.levels.call_wall = 0.0
    dash.levels.put_wall = 0.0
    dash.levels.flip = 0.0
    dash.levels.magnet = 0.0
    dash.levels.total_net_gex = 0.0
    dash.levels.flags = ["near book expired — gamma near spot is gone, so no wall is named"]
    dash.view.regime = "FLAT"
    dash.dte_now = 0.0
    dash.expiries = []
    dash.oi_strikes = []
    dash.fetched_at = datetime(2026, 11, 3, 9, 59, tzinfo=timezone.utc)  # 15:29 IST
    res = evaluate_dashboard_gamma_blast(dash, "NIFTY")
    assert res["state"] == "NO_TRIGGER"
    assert res["primary_strike"] is None
    assert "gone to dust" in res["description"]
    assert "17,000" not in res["description"]


def test_score_journal_writes_once_per_minute(tmp_path, monkeypatch):
    from datetime import datetime, timezone
    import app.gammablast as gb
    monkeypatch.setattr(gb, "BLAST_SCORE_DIR", tmp_path)
    gb._score_written.clear()
    fetched = datetime(2026, 11, 3, 9, 30, tzinfo=timezone.utc)  # 15:00 IST
    result = {
        "score": 59, "state": "COILING", "primary_strike": 23700,
        "badge": "GAMMA BLAST: COILING / IMMINENT", "call_wall": 23750,
        "put_wall": 23650, "in_blast_window": True,
        "cover_frac": -0.12, "cover_known": True, "cover_side": "call",
        "ignition_pts": 16.0, "proximity_pts": 26.0, "regime_pts": 10.0,
        "pin_geometry": False, "sustain_score": 55, "sustain_grade": "WEAK / unconfirmed",
    }
    assert gb.journal_blast_read("NIFTY", 23720.0, result, fetched) is True
    # Same minute + changed score still dedupes — one row per minute for the trajectory grid
    assert gb.journal_blast_read("NIFTY", 23720.0, dict(result, score=62), fetched) is False
    # Simulate another process (empty in-memory cache) — on-disk flock/scan still blocks
    gb._score_written.clear()
    assert gb.journal_blast_read("NIFTY", 23720.0, dict(result, score=90, state="TRIGGERED"), fetched) is False
    changed = dict(result, score=62, state="TRIGGERED")
    assert gb.journal_blast_read("BANKNIFTY", 54000.0, changed, fetched) is True
    nifty = (tmp_path / "NIFTY" / "2026-11-03.csv").read_text()
    bank = (tmp_path / "BANKNIFTY" / "2026-11-03.csv").read_text()
    assert nifty.count("\n") == 2  # header + one row
    header = nifty.splitlines()[0]
    assert "call_wall" in header and "badge" in header
    assert "cover_frac" in header and "ignition_pts" in header
    assert "-0.12" in nifty
    assert bank.splitlines()[1].split(",")[3] == "BANKNIFTY"
    # Next IST minute writes again (trajectory, not only on change)
    next_min = datetime(2026, 11, 3, 9, 31, tzinfo=timezone.utc)
    assert gb.journal_blast_read("NIFTY", 23725.0, result, next_min) is True
    assert (tmp_path / "NIFTY" / "2026-11-03.csv").read_text().count("\n") == 3


def test_collapse_blast_score_keeps_earliest_print_per_minute():
    from app.gammablast import collapse_blast_score_first_print

    rows = [
        {"time_ist": "13:25", "timestamp_utc": "2026-11-09T07:55:10Z", "score": "84", "state": "TRIGGERED"},
        {"time_ist": "13:25", "timestamp_utc": "2026-11-09T07:55:40Z", "score": "34", "state": "NO_TRIGGER"},
        {"time_ist": "13:26", "timestamp_utc": "2026-11-09T07:56:05Z", "score": "50", "state": "COILING"},
    ]
    out = collapse_blast_score_first_print(rows)
    assert len(out) == 2
    assert out[0]["time_ist"] == "13:25" and out[0]["score"] == "84" and out[0]["state"] == "TRIGGERED"
    assert out[1]["time_ist"] == "13:26"


def test_write_blast_score_minute_grid(tmp_path):
    import csv
    from app.gammablast import write_blast_score_minute_grid

    src = tmp_path / "src" / "NIFTY"
    src.mkdir(parents=True)
    day = "2026-11-09"
    with (src / f"{day}.csv").open("w", newline="", encoding="utf-8") as handle:
        w = csv.DictWriter(handle, fieldnames=["timestamp_utc", "time_ist", "score", "state"])
        w.writeheader()
        w.writerow({"timestamp_utc": "2026-11-09T07:55:10Z", "time_ist": "13:25", "score": "84", "state": "TRIGGERED"})
        w.writerow({"timestamp_utc": "2026-11-09T07:55:40Z", "time_ist": "13:25", "score": "34", "state": "NO_TRIGGER"})
    dst = tmp_path / "dst"
    out = write_blast_score_minute_grid("NIFTY", day, src_dir=tmp_path / "src", dst_dir=dst)
    assert out is not None and out.exists()
    rows = list(csv.DictReader(out.open()))
    assert len(rows) == 1 and rows[0]["score"] == "84"


def test_journal_blast_from_dashboard_skips_non_expiry(tmp_path, monkeypatch):
    from datetime import datetime, timezone
    from unittest.mock import MagicMock
    import app.gammablast as gb
    monkeypatch.setattr(gb, "BLAST_SCORE_DIR", tmp_path)
    gb._score_written.clear()
    dash = MagicMock()
    dash.levels.spot = 22800.0
    dash.levels.call_wall = 23000.0
    dash.levels.put_wall = 22600.0
    dash.levels.flip = 22800.0
    dash.levels.magnet = 22800.0
    dash.levels.total_net_gex = 0.0
    dash.view.regime = "POSITIVE"
    dash.dte_now = 3.5
    dash.expiries = []
    dash.oi_strikes = []
    dash.fetched_at = datetime(2026, 11, 3, 8, 0, tzinfo=timezone.utc)
    assert gb.journal_blast_from_dashboard(dash, "NIFTY") is False
    assert not (tmp_path / "NIFTY").exists()


def test_evaluate_dashboard_gamma_blast_non_expiry():
    from unittest.mock import MagicMock
    reset_strike_oi_history()
    dash = MagicMock()
    dash.levels.spot = 22800.0
    dash.levels.call_wall = 23000.0
    dash.levels.put_wall = 22600.0
    dash.levels.flip = 22800.0
    dash.levels.magnet = 22800.0
    dash.levels.total_net_gex = 50_000_000.0
    dash.view.regime = "POSITIVE"
    dash.dte_now = 3.5
    dash.expiries = []
    dash.oi_strikes = []
    from datetime import datetime, timezone
    dash.fetched_at = datetime(2026, 10, 19, 5, 0, tzinfo=timezone.utc)  # 10:30 IST market hours

    res = evaluate_dashboard_gamma_blast(dash, "NIFTY")
    assert res["is_expiry"] is False
    assert res["state"] == "NO_TRIGGER"
    assert "INACTIVE (NON-EXPIRY)" in res["badge"]
    assert res["score"] <= 32


def test_evaluate_dashboard_gamma_blast_0dte_breakout(tmp_path, monkeypatch):
    from datetime import datetime, timezone
    from unittest.mock import MagicMock
    import app.gammablast as gb
    monkeypatch.setattr(gb, "OI_TAPE_DIR", tmp_path)
    reset_strike_oi_history()
    dash = MagicMock()
    dash.levels.spot = 23020.0  # breached Call Wall
    dash.levels.call_wall = 23000.0
    dash.levels.put_wall = 22600.0
    dash.levels.flip = 22950.0
    dash.levels.magnet = 22900.0
    dash.levels.total_net_gex = -250_000_000.0
    dash.view.regime = "NEGATIVE"
    dash.dte_now = 0.0  # 0-DTE
    dash.expiries = []
    # Call writers covering 25% OI
    dash.oi_strikes = [{"strike": 23000.0, "call_oi": 100000.0, "call_doi": -25000.0}]
    # 14:45 IST (09:15 UTC)
    dash.fetched_at = datetime(2026, 10, 19, 9, 15, tzinfo=timezone.utc)

    res = evaluate_dashboard_gamma_blast(dash, "NIFTY")
    assert res["is_expiry"] is True
    assert res["in_blast_window"] is True
    # One print has no short-window open-interest tape, so a breach stays coiling.
    assert res["state"] == "COILING"
    assert res["score"] >= 35
    assert res["score"] < 60


def _breach_dash(call_oi, call_doi, when):
    from datetime import timezone
    from unittest.mock import MagicMock
    dash = MagicMock()
    dash.levels.spot = 23020.0  # through the call-gamma strike
    dash.levels.call_wall = 23000.0
    dash.levels.put_wall = 22600.0
    dash.levels.flip = 22950.0
    dash.levels.magnet = 22900.0
    dash.levels.total_net_gex = -50_000_000.0
    dash.view.regime = "NEGATIVE"
    dash.dte_now = 0.0
    dash.oi_strikes = [{"strike": 23000.0, "call_oi": call_oi, "call_doi": call_doi, "put_oi": 1.0}]
    dash.fetched_at = when.replace(tzinfo=timezone.utc)
    return dash


def test_day_oi_build_does_not_cap_the_blast(tmp_path, monkeypatch):
    """The morning's open-interest build is not a defense of this afternoon's cross."""
    from datetime import datetime
    import app.gammablast as gb
    monkeypatch.setattr(gb, "OI_TAPE_DIR", tmp_path)
    reset_strike_oi_history()
    # Day change is +300k on 388k, the 3 Nov 23,750 print. No prior minute yet.
    dash = _breach_dash(388_000.0, 313_000.0, datetime(2026, 11, 3, 8, 10))
    res = evaluate_dashboard_gamma_blast(dash, "NIFTY")
    assert res["is_expiry"] is True
    assert res["score"] >= 35
    assert res["state"] != "NO_TRIGGER"


def test_recent_covering_triggers_while_the_day_is_still_built(tmp_path, monkeypatch):
    from datetime import datetime
    import app.gammablast as gb
    monkeypatch.setattr(gb, "OI_TAPE_DIR", tmp_path)
    reset_strike_oi_history()
    first = _breach_dash(100_000.0, 80_000.0, datetime(2026, 11, 3, 8, 0))
    evaluate_dashboard_gamma_blast(first, "NIFTY")
    # Ten minutes later the strike OI is down 25%. The day change is still positive.
    second = _breach_dash(75_000.0, 55_000.0, datetime(2026, 11, 3, 8, 10))
    res = evaluate_dashboard_gamma_blast(second, "NIFTY")
    assert res["state"] == "TRIGGERED"
    assert res["score"] >= 60
    assert res.get("cover_known") is True
    assert res.get("cover_frac") is not None and res["cover_frac"] < 0


def test_cover_known_after_90s_not_three_minutes(tmp_path, monkeypatch):
    """Dense blast-lane tape should unlock covering before a full 3-minute wait."""
    from datetime import datetime, timedelta
    import app.gammablast as gb
    monkeypatch.setattr(gb, "OI_TAPE_DIR", tmp_path)
    reset_strike_oi_history()
    t0 = datetime(2026, 11, 3, 8, 0)
    first = _breach_dash(100_000.0, 0.0, t0)
    evaluate_dashboard_gamma_blast(first, "NIFTY")
    # 100 seconds later — under the old 3-min gate this stayed unknown/capped.
    second = _breach_dash(70_000.0, 0.0, t0 + timedelta(seconds=100))
    res = evaluate_dashboard_gamma_blast(second, "NIFTY")
    assert res["cover_known"] is True
    assert res["state"] == "TRIGGERED"
    assert res["score"] >= 60


def test_shared_oi_tape_survives_memory_reset(tmp_path, monkeypatch):
    from datetime import datetime
    import app.gammablast as gb
    monkeypatch.setattr(gb, "OI_TAPE_DIR", tmp_path)
    reset_strike_oi_history()
    first = _breach_dash(100_000.0, 0.0, datetime(2026, 11, 3, 8, 0))
    evaluate_dashboard_gamma_blast(first, "NIFTY")
    reset_strike_oi_history()  # simulate another process with empty RAM
    second = _breach_dash(70_000.0, 0.0, datetime(2026, 11, 3, 8, 10))
    res = evaluate_dashboard_gamma_blast(second, "NIFTY")
    assert res["cover_known"] is True
    assert res["state"] == "TRIGGERED"


def test_evaluate_dashboard_gamma_blast_writers_defending_caps_score(tmp_path, monkeypatch):
    from datetime import datetime
    import app.gammablast as gb
    monkeypatch.setattr(gb, "OI_TAPE_DIR", tmp_path)
    reset_strike_oi_history()
    first = _breach_dash(100_000.0, 20_000.0, datetime(2026, 10, 19, 9, 5))
    evaluate_dashboard_gamma_blast(first, "NIFTY")
    # Ten minutes later call OI at the strike is up 20%.
    dash = _breach_dash(120_000.0, 40_000.0, datetime(2026, 10, 19, 9, 15))
    res = evaluate_dashboard_gamma_blast(dash, "NIFTY")
    assert res["is_expiry"] is True
    assert res["state"] == "NO_TRIGGER"
    assert res["score"] < 35


def test_pin_badge_when_call_and_put_walls_equal(tmp_path, monkeypatch):
    """Collapsed walls keep TRIGGERED score math but badge as PIN/COMPRESS."""
    from datetime import datetime
    import app.gammablast as gb
    monkeypatch.setattr(gb, "OI_TAPE_DIR", tmp_path)
    reset_strike_oi_history()
    first = _breach_dash(100_000.0, 80_000.0, datetime(2026, 11, 9, 8, 0))
    first.levels.call_wall = 25000.0
    first.levels.put_wall = 25000.0
    first.levels.spot = 25005.0
    first.oi_strikes = [{"strike": 25000.0, "call_oi": 100_000.0, "call_doi": 80_000.0, "put_oi": 1.0}]
    evaluate_dashboard_gamma_blast(first, "NIFTY")
    second = _breach_dash(75_000.0, 55_000.0, datetime(2026, 11, 9, 8, 10))
    second.levels.call_wall = 25000.0
    second.levels.put_wall = 25000.0
    second.levels.spot = 25005.0
    second.oi_strikes = [{"strike": 25000.0, "call_oi": 75_000.0, "call_doi": 55_000.0, "put_oi": 1.0}]
    res = evaluate_dashboard_gamma_blast(second, "NIFTY")
    assert res["state"] == "TRIGGERED"
    assert res["score"] >= 60
    assert res["badge"] == "GAMMA PIN: COMPRESS"
    assert "concentration" in res["description"].lower()
    assert "expansion" in res["description"].lower()
    assert "defend" not in res["description"].lower()
    # Secondary sustain grade must flag pin path even while location score is ACTIVE
    assert res.get("pin_geometry") is True
    assert res.get("sustain_grade") is not None
    assert "FAKE" in res["sustain_grade"] or "WEAK" in res["sustain_grade"]
    assert "Sustain read" in res["description"]


def test_secondary_sustain_grade_pin_forces_fake_path():
    from app.gammablast import secondary_sustain_grade

    # Covering fuel alone would lean TRUE; pin geometry blocks the path.
    clear = secondary_sustain_grade(
        cover_frac=-0.30, cover_known=True, pin_geometry=False, prem_exp=0.10,
    )
    pinned = secondary_sustain_grade(
        cover_frac=-0.30, cover_known=True, pin_geometry=True, prem_exp=0.10,
    )
    assert clear is not None and pinned is not None
    assert clear["score"] > pinned["score"]
    assert "FAKE" in pinned["grade"] or "WEAK" in pinned["grade"]
    assert secondary_sustain_grade(cover_frac=-0.1, cover_known=False) is None


def test_blast_signal_trusted_requires_components():
    from app.gammablast import blast_signal_trusted

    bare = {"score": 72, "is_expiry": True, "state": "TRIGGERED", "badge": "GAMMA BLAST: ACTIVE"}
    assert blast_signal_trusted(bare) is False
    full = {
        **bare,
        "cover_known": True,
        "primary_strike": 25000,
        "ignition_pts": 20,
        "proximity_pts": 30,
        "regime_pts": 10,
    }
    assert blast_signal_trusted(full) is True
    assert blast_signal_trusted({**full, "spot_stalled": True}) is False
    assert blast_signal_trusted({**full, "is_expiry": False}) is False
    # PIN/COMPRESS and FAKE sustain are not expansion — no loud gate.
    pin = {
        **full,
        "badge": "GAMMA PIN: COMPRESS",
        "pin_geometry": True,
    }
    assert blast_signal_trusted(pin) is False
    assert blast_signal_trusted({**full, "sustain_grade": "FAKE-leaning (pin/cap)"}) is False
    # Nifty study gate. Unknown state does not block. WATCH+ and FADE do.
    assert blast_signal_trusted({**full, "study_gate": "on", "study_state": "WATCH+"}) is False
    assert blast_signal_trusted({**full, "study_gate": "on", "study_state": "FADE"}) is False
    assert blast_signal_trusted({**full, "study_gate": "on", "study_state": "LEAN"}) is True
    assert blast_signal_trusted({**full, "study_gate": "nifty", "study_state": "WATCH+"}) is False  # legacy alias
    assert blast_signal_trusted({**full, "study_gate": "off", "study_state": None}) is True


def test_blast_pin_and_imminent_helpers():
    from app.gammablast import (
        blast_expansion_trusted,
        blast_imminent_coil,
        blast_pin_trusted,
        blast_signal_trusted,
    )

    pin = {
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
    }
    assert blast_pin_trusted(pin) is True
    assert blast_expansion_trusted(pin) is False
    assert blast_signal_trusted(pin) is False

    # Nearness without covering writers → quiet COILING, not imminent heartbeat.
    quiet = {
        "score": 48,
        "is_expiry": True,
        "state": "COILING",
        "badge": "GAMMA BLAST: COILING",
        "cover_known": True,
        "cover_frac": 0.02,
    }
    assert blast_imminent_coil(quiet) is False
    imminent = {
        "score": 54,
        "is_expiry": True,
        "state": "COILING",
        "badge": "GAMMA BLAST: IMMINENT",
        "cover_known": True,
        "cover_frac": -0.12,
    }
    assert blast_imminent_coil(imminent) is True
    assert blast_imminent_coil({**imminent, "pin_geometry": True}) is False
    # Cover since the cross, not the 10-minute tape. Writers adding OI keep the heartbeat down.
    assert blast_imminent_coil({**imminent, "cross_cover_frac": 0.06}) is False
    assert blast_imminent_coil({**imminent, "cross_grade": "FAKE-leaning (writers defending K)"}) is False
    # IMMINENT badge matches JS blastImminentCoil even if state string differs.
    assert blast_imminent_coil({**imminent, "state": "IMMINENT", "badge": "GAMMA BLAST: IMMINENT"}) is True
    assert blast_imminent_coil({**imminent, "score": 42}) is False


def test_blast_primary_score_and_expansion_gate_follow_cross():
    from app.gammablast import blast_expansion_trusted, blast_primary_score

    base = {
        "is_expiry": True,
        "state": "TRIGGERED",
        "badge": "GAMMA BLAST: ACTIVE",
        "cover_known": True,
        "primary_strike": 24550,
        "ignition_pts": 20,
        "proximity_pts": 25,
        "regime_pts": 15,
        "study_gate": "on",
        "study_state": "LEAN",
    }
    # Pre-cross: location score drives the gate.
    loc = {**base, "score": 66, "verdict_primary": "location"}
    assert blast_primary_score(loc) == 66
    assert blast_expansion_trusted(loc) is True
    # Confirmed weak cross demotes the siren even if location is high.
    weak = {
        **base,
        "score": 66,
        "cross_score": 40,
        "verdict_primary": "cross",
        "sustain_grade": "WATCH",
        "cross_grade": "WATCH",
    }
    assert blast_primary_score(weak) == 40
    assert blast_expansion_trusted(weak) is False
    # Strong cross keeps the siren.
    strong = {**weak, "cross_score": 85}
    assert blast_primary_score(strong) == 85
    assert blast_expansion_trusted(strong) is True


def test_journal_refuses_incomplete_triggered(tmp_path, monkeypatch):
    from datetime import datetime, timezone
    import app.gammablast as gb

    monkeypatch.setattr(gb, "BLAST_SCORE_DIR", tmp_path)
    gb._score_written.clear()
    fetched = datetime(2026, 11, 17, 7, 40, tzinfo=timezone.utc)  # 13:10 IST
    bad = {
        "score": 96,
        "state": "TRIGGERED",
        "badge": "GAMMA BLAST: ACTIVE",
        "in_blast_window": True,
        "cover_known": False,
        "call_wall": 25400,
        "put_wall": 25400,
    }
    assert gb.journal_blast_read("NIFTY", 25370.0, bad, fetched) is False
    assert not (tmp_path / "NIFTY" / "2026-11-17.csv").exists()


def test_journal_stale_fetched_at_buckets_write_minute(tmp_path, monkeypatch):
    """Slow pull: fetched_at in M, write in M+1 → journal M+1 (no orphan)."""
    from datetime import datetime, timedelta, timezone
    import csv
    import app.gammablast as gb

    monkeypatch.setattr(gb, "BLAST_SCORE_DIR", tmp_path)
    gb._score_written.clear()
    write_now = datetime(2026, 12, 8, 8, 16, 20, tzinfo=timezone.utc)  # 13:46:20 IST
    fetched = write_now - timedelta(seconds=70)  # 13:45:10 IST fetch, >45s lag
    result = {
        "score": 34,
        "state": "NO_TRIGGER",
        "badge": "GAMMA BLAST: INACTIVE",
        "in_blast_window": True,
        "primary_strike": 26000,
        "call_wall": 26000,
        "put_wall": 26000,
        "cover_known": True,
        "cover_frac": 0.02,
        "cover_side": "call",
        "ignition_pts": 0.0,
        "proximity_pts": 20.0,
        "regime_pts": 10.0,
    }

    class _FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return write_now.replace(tzinfo=None)
            return write_now.astimezone(tz)

    monkeypatch.setattr(gb, "datetime", _FrozenDateTime)
    assert gb.journal_blast_read("NIFTY", 26001.0, result, fetched) is True
    rows = list(csv.DictReader((tmp_path / "NIFTY" / "2026-12-08.csv").open()))
    assert len(rows) == 1
    assert rows[0]["time_ist"] == "13:46"
    # Incomplete TRIGGERED still refuses even with the same lag.
    gb._score_written.clear()
    bad = {
        "score": 90,
        "state": "TRIGGERED",
        "badge": "GAMMA BLAST: ACTIVE",
        "in_blast_window": True,
        "cover_known": False,
        "call_wall": 26000,
        "put_wall": 26000,
    }
    assert gb.journal_blast_read("NIFTY", 26001.0, bad, fetched) is False
    assert len(list(csv.DictReader((tmp_path / "NIFTY" / "2026-12-08.csv").open()))) == 1


def test_journal_fresh_fetched_at_keeps_fetch_minute(tmp_path, monkeypatch):
    from datetime import datetime, timezone
    import csv
    import app.gammablast as gb

    monkeypatch.setattr(gb, "BLAST_SCORE_DIR", tmp_path)
    gb._score_written.clear()
    fetched = datetime(2026, 12, 8, 8, 15, 20, tzinfo=timezone.utc)  # 13:45:20 IST
    write_now = datetime(2026, 12, 8, 8, 15, 35, tzinfo=timezone.utc)  # 15s lag
    result = {
        "score": 30,
        "state": "NO_TRIGGER",
        "badge": "GAMMA BLAST: INACTIVE",
        "in_blast_window": True,
        "primary_strike": 26000,
        "call_wall": 26000,
        "put_wall": 26000,
        "cover_known": True,
        "cover_frac": 0.01,
        "cover_side": "put",
        "ignition_pts": 0.0,
        "proximity_pts": 18.0,
        "regime_pts": 10.0,
    }

    class _FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return write_now.replace(tzinfo=None)
            return write_now.astimezone(tz)

    monkeypatch.setattr(gb, "datetime", _FrozenDateTime)
    assert gb.journal_blast_read("NIFTY", 26001.0, result, fetched) is True
    rows = list(csv.DictReader((tmp_path / "NIFTY" / "2026-12-08.csv").open()))
    assert rows[0]["time_ist"] == "13:45"


def test_journal_upgrades_incomplete_coiling_to_complete_triggered(tmp_path, monkeypatch):
    from datetime import datetime, timezone
    import csv
    import app.gammablast as gb

    monkeypatch.setattr(gb, "BLAST_SCORE_DIR", tmp_path)
    gb._score_written.clear()
    fetched = datetime(2026, 11, 17, 8, 48, tzinfo=timezone.utc)  # 14:18 IST
    incomplete = {
        "score": 48,
        "state": "COILING",
        "badge": "GAMMA BLAST: COILING / IMMINENT",
        "in_blast_window": True,
        "primary_strike": 25450,
        "call_wall": 25450,
        "put_wall": 25450,
    }
    assert gb.journal_blast_read("SENSEX", 84500.0, incomplete, fetched) is True
    complete = {
        "score": 66,
        "state": "TRIGGERED",
        "badge": "GAMMA PIN: COMPRESS",
        "in_blast_window": True,
        "primary_strike": 84500,
        "call_wall": 84500,
        "put_wall": 84500,
        "cover_known": True,
        "cover_frac": -0.12,
        "cover_side": "call",
        "ignition_pts": 16,
        "proximity_pts": 30,
        "regime_pts": 0,
        "pin_geometry": True,
    }
    gb._score_written.clear()
    assert gb.journal_blast_read("SENSEX", 84505.0, complete, fetched) is True
    rows = list(csv.DictReader((tmp_path / "SENSEX" / "2026-11-17.csv").open()))
    assert len(rows) == 1
    assert rows[0]["state"] == "TRIGGERED"
    assert rows[0]["cover_known"] == "1"
    assert rows[0]["ignition_pts"] == "16"


def test_late_spot_stall_freezes_active_nifty_and_sensex(tmp_path, monkeypatch):
    """Final-20m sticky spot demotes ACTIVE and freezes primary (Nov 17 gap)."""
    from datetime import datetime, timedelta, timezone
    import app.gammablast as gb
    from app.gammablast import blast_signal_trusted

    monkeypatch.setattr(gb, "OI_TAPE_DIR", tmp_path)
    for sym, wall, sticky in (("NIFTY", 25450.0, 25413.0), ("SENSEX", 84500.0, 84480.0)):
        reset_strike_oi_history()
        t0 = datetime(2026, 11, 17, 9, 50, tzinfo=timezone.utc)  # 15:20 IST
        first = _breach_dash(100_000.0, 0.0, t0)
        first.levels.call_wall = wall
        first.levels.put_wall = wall
        first.levels.spot = sticky
        first.oi_strikes = [{"strike": wall, "call_oi": 100_000.0, "put_oi": 1.0}]
        evaluate_dashboard_gamma_blast(first, sym)
        step = 100.0 if sym == "SENSEX" else 50.0
        res = None
        for i in range(16):
            sample = _breach_dash(70_000.0, 0.0, t0 + timedelta(seconds=90 + i * 5))
            sample.levels.call_wall = wall + i * step
            sample.levels.put_wall = sample.levels.call_wall
            sample.levels.spot = sticky
            sample.oi_strikes = [
                {"strike": wall, "call_oi": 70_000.0, "put_oi": 1.0},
                {"strike": float(sample.levels.call_wall), "call_oi": 70_000.0, "put_oi": 1.0},
            ]
            res = evaluate_dashboard_gamma_blast(sample, sym)
        assert res is not None
        assert res["spot_stalled"] is True
        assert res["state"] != "TRIGGERED"
        assert res["score"] < 60
        assert res["primary_strike"] == wall
        assert "stalled" in res["description"].lower()
        assert blast_signal_trusted(res) is False


def test_sensex_pin_trigger_uses_100_step(tmp_path, monkeypatch):
    from datetime import datetime
    import app.gammablast as gb
    from app.gammablast import blast_signal_trusted

    monkeypatch.setattr(gb, "OI_TAPE_DIR", tmp_path)
    reset_strike_oi_history()
    t0 = datetime(2026, 11, 12, 8, 0)
    first = _breach_dash(100_000.0, 0.0, t0)
    first.levels.call_wall = 84500.0
    first.levels.put_wall = 84500.0
    first.levels.spot = 84510.0
    first.oi_strikes = [{"strike": 84500.0, "call_oi": 100_000.0, "put_oi": 1.0}]
    evaluate_dashboard_gamma_blast(first, "SENSEX")
    second = _breach_dash(75_000.0, 0.0, datetime(2026, 11, 12, 8, 10))
    second.levels.call_wall = 84500.0
    second.levels.put_wall = 84500.0
    second.levels.spot = 84510.0
    second.oi_strikes = [{"strike": 84500.0, "call_oi": 75_000.0, "put_oi": 1.0}]
    res = evaluate_dashboard_gamma_blast(second, "SENSEX")
    assert res["state"] == "TRIGGERED"
    assert res["badge"] == "GAMMA PIN: COMPRESS"
    assert res["cover_known"] is True
    # PIN is a concentration map — soft pin gate yes, expansion siren no.
    from app.gammablast import blast_pin_trusted
    assert blast_pin_trusted(res) is True
    assert blast_signal_trusted(res) is False



def test_capture_expiry_blast_tape_journals_desk_fields(tmp_path, monkeypatch):
    """Headless path: evaluate → attach → journal carries cross/study columns."""
    from datetime import date, datetime, timezone
    from types import SimpleNamespace
    import app.gammablast as gb
    import app.expiry_desk as ed

    monkeypatch.setattr(gb, "BLAST_SCORE_DIR", tmp_path)
    monkeypatch.setattr(ed, "_ROOT", tmp_path / "desk")
    ed.reset_expiry_desk()
    gb._score_written.clear()

    fetched = datetime(2026, 12, 3, 9, 0, tzinfo=timezone.utc)  # 14:30 IST
    oi = [
        {"strike": 83400, "call_ltp": 80.0, "put_ltp": 90.0, "call_oi": 1000, "put_oi": 800},
        {"strike": 83500, "call_ltp": 40.0, "put_ltp": 120.0, "call_oi": 900, "put_oi": 700},
        {"strike": 83300, "call_ltp": 120.0, "put_ltp": 50.0, "call_oi": 700, "put_oi": 900},
    ]
    levels = SimpleNamespace(
        spot=83350.0, call_wall=83500.0, put_wall=83300.0, magnet=83400.0,
        max_pain=83400.0, total_net_gex=-1e9, flags=[], near_book_expired=False,
    )
    dash = SimpleNamespace(
        levels=levels, oi_strikes=oi, fetched_at=fetched, source="dhan",
        expiries=[date(2026, 12, 3)], symbol="SENSEX",
    )

    def fake_eval(d, sym):
        return {
            "score": 40, "state": "COILING", "badge": "GAMMA BLAST: COILING",
            "is_expiry": True, "in_blast_window": True, "primary_strike": 83400.0,
            "cover_known": True, "cover_frac": -0.1, "cover_side": "call",
            "ignition_pts": 10, "proximity_pts": 20, "regime_pts": 5,
            "pin_geometry": False, "sustain_score": 40, "sustain_grade": "WEAK / unconfirmed",
            "spot_stalled": False,
        }

    monkeypatch.setattr(gb, "evaluate_dashboard_gamma_blast", fake_eval)
    out = gb.capture_expiry_blast_tape(dash, "SENSEX", journal=True)
    assert out.get("study_gate") == "on"
    assert out.get("verdict_primary") in ("location", "cross")
    assert out.get("location_score") == 40
    csv = (tmp_path / "SENSEX" / "2026-12-03.csv").read_text()
    header = csv.splitlines()[0]
    assert "verdict_primary" in header and "study_state" in header and "cross_score" in header
    assert "location_score" in header and "near_book_expired" in header
    book = ed._load("SENSEX", "2026-12-03")
    assert book.get("points"), "headless attach must write desk points"


def test_score_journal_header_migrates_desk_columns(tmp_path, monkeypatch):
    from datetime import datetime, timezone
    import csv
    import app.gammablast as gb

    monkeypatch.setattr(gb, "BLAST_SCORE_DIR", tmp_path)
    gb._score_written.clear()
    day_dir = tmp_path / "NIFTY"
    day_dir.mkdir(parents=True)
    path = day_dir / "2026-11-03.csv"
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=["timestamp_utc", "time_ist", "date_ist", "symbol", "score"])
        w.writeheader()
        w.writerow({"timestamp_utc": "t", "time_ist": "14:00", "date_ist": "2026-11-03",
                    "symbol": "NIFTY", "score": "20"})
    fetched = datetime(2026, 11, 3, 9, 1, tzinfo=timezone.utc)  # 14:31 IST
    result = {
        "score": 45, "state": "COILING", "primary_strike": 23700,
        "badge": "GAMMA BLAST: COILING", "in_blast_window": True,
        "cover_known": True, "cover_frac": -0.1, "cover_side": "call",
        "ignition_pts": 10, "proximity_pts": 20, "regime_pts": 5,
        "location_score": 45, "verdict_primary": "location",
        "study_state": "WATCH+", "study_trade": "—", "study_action": "No entry yet.",
        "near_book_expired": False,
    }
    assert gb.journal_blast_read("NIFTY", 23700.0, result, fetched) is True
    assert "verdict_primary" in path.read_text().splitlines()[0]
    rows = list(csv.DictReader(path.open()))
    assert any(r.get("time_ist") == "14:31" and r.get("verdict_primary") == "location" for r in rows)



def test_score_journal_backfills_desk_fields_same_minute(tmp_path, monkeypatch):
    from datetime import datetime, timezone
    import csv
    import app.gammablast as gb

    monkeypatch.setattr(gb, "BLAST_SCORE_DIR", tmp_path)
    gb._score_written.clear()
    fetched = datetime(2026, 11, 3, 9, 30, tzinfo=timezone.utc)
    base = {
        "score": 40, "state": "COILING", "primary_strike": 23700,
        "badge": "GAMMA BLAST: COILING", "in_blast_window": True,
        "cover_known": True, "cover_frac": -0.1, "cover_side": "call",
        "ignition_pts": 10, "proximity_pts": 20, "regime_pts": 5,
        "location_score": 40,
    }
    assert gb.journal_blast_read("NIFTY", 23700.0, base, fetched) is True
    richer = dict(base, cross_score=72, verdict_primary="cross", study_state="WATCH+", study_trade="—")
    assert gb.journal_blast_read("NIFTY", 23700.0, richer, fetched) is True
    rows = list(csv.DictReader((tmp_path / "NIFTY" / "2026-11-03.csv").open()))
    assert len(rows) == 1
    assert rows[0]["score"] == "40"
    assert rows[0]["cross_score"] == "72"
    assert rows[0]["verdict_primary"] == "cross"


def test_capture_skips_score_journal_when_attach_fails(tmp_path, monkeypatch):
    from datetime import date, datetime, timezone
    from types import SimpleNamespace
    import app.gammablast as gb

    monkeypatch.setattr(gb, "BLAST_SCORE_DIR", tmp_path)
    gb._score_written.clear()
    fetched = datetime(2026, 12, 3, 9, 0, tzinfo=timezone.utc)
    levels = SimpleNamespace(
        spot=83350.0, call_wall=83500.0, put_wall=83300.0, magnet=83400.0,
        near_book_expired=False,
    )
    dash = SimpleNamespace(
        levels=levels, oi_strikes=[], fetched_at=fetched, source="dhan",
        expiries=[date(2026, 12, 3)], symbol="SENSEX",
    )
    monkeypatch.setattr(gb, "evaluate_dashboard_gamma_blast", lambda d, s: {
        "score": 40, "state": "COILING", "badge": "GAMMA BLAST: COILING",
        "is_expiry": True, "in_blast_window": True, "primary_strike": 83400.0,
        "cover_known": True, "cover_frac": -0.1, "cover_side": "call",
        "ignition_pts": 10, "proximity_pts": 20, "regime_pts": 5,
    })
    monkeypatch.setattr(
        "app.expiry_desk.attach_expiry",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    out = gb.capture_expiry_blast_tape(dash, "SENSEX", journal=True)
    assert out.get("_attach_failed") is True
    assert out.get("_score_journaled") is False
    assert not (tmp_path / "SENSEX").exists()


def _expiry_close_dash(when_utc, symbol_dte=0.0):
    from datetime import timezone
    from unittest.mock import MagicMock
    dash = MagicMock()
    dash.levels.spot = 23020.0
    dash.levels.call_wall = 23000.0
    dash.levels.put_wall = 22600.0
    dash.levels.flip = 22950.0
    dash.levels.magnet = 22900.0
    dash.levels.total_net_gex = -50_000_000.0
    dash.levels.flags = []
    dash.view.regime = "NEGATIVE"
    dash.dte_now = symbol_dte
    dash.expiries = []
    dash.oi_strikes = [{"strike": 23000.0, "call_oi": 100000.0, "put_oi": 80000.0}]
    dash.fetched_at = when_utc.replace(tzinfo=timezone.utc)
    return dash


def test_expiring_ladder_ceases_at_1530_on_expiry_day(tmp_path, monkeypatch):
    """Post-CAS: 15:29 still scores; 15:30 and 15:31 do not. Nifty Tuesday sample."""
    from datetime import datetime
    import app.gammablast as gb
    monkeypatch.setattr(gb, "OI_TAPE_DIR", tmp_path)
    reset_strike_oi_history()
    live = evaluate_dashboard_gamma_blast(
        _expiry_close_dash(datetime(2026, 12, 15, 9, 59)), "NIFTY",
    )
    assert live["is_expiry"] is True
    assert live["in_blast_window"] is True
    assert live["badge"] != "GAMMA BLAST: SESSION CONCLUDED"

    ceased = evaluate_dashboard_gamma_blast(
        _expiry_close_dash(datetime(2026, 12, 15, 10, 0)), "NIFTY",
    )
    assert ceased["is_expiry"] is True
    assert ceased["in_blast_window"] is False
    assert ceased["state"] == "NO_TRIGGER"
    assert ceased["score"] == 0
    assert "15:30" in ceased["description"]
    assert "ceased" in ceased["description"].lower()

    later = evaluate_dashboard_gamma_blast(
        _expiry_close_dash(datetime(2026, 12, 15, 10, 1)), "NIFTY",
    )
    assert later["state"] == "NO_TRIGGER"
    assert later["score"] == 0
    assert later["badge"] == "GAMMA BLAST: SESSION CONCLUDED"


def test_sensex_and_banknifty_expiry_cease_uses_own_calendar(tmp_path, monkeypatch):
    from datetime import datetime
    import app.gammablast as gb
    monkeypatch.setattr(gb, "OI_TAPE_DIR", tmp_path)
    reset_strike_oi_history()
    sx = evaluate_dashboard_gamma_blast(
        _expiry_close_dash(datetime(2026, 12, 17, 10, 1)), "SENSEX",
    )
    assert sx["is_expiry"] is True
    assert sx["score"] == 0
    bn = evaluate_dashboard_gamma_blast(
        _expiry_close_dash(datetime(2026, 12, 29, 10, 1)), "BANKNIFTY",
    )
    # 29 Dec 2026 is the last Tuesday — Bank Nifty monthly expiry.
    assert bn["is_expiry"] is True
    assert bn["score"] == 0


def test_off_expiry_wednesday_1531_is_not_the_expiring_cease(tmp_path, monkeypatch):
    from datetime import datetime
    import app.gammablast as gb
    monkeypatch.setattr(gb, "OI_TAPE_DIR", tmp_path)
    reset_strike_oi_history()
    dash = _expiry_close_dash(datetime(2026, 12, 16, 10, 1), symbol_dte=3.5)
    res = evaluate_dashboard_gamma_blast(dash, "NIFTY")
    assert res["is_expiry"] is False
    assert "NON-EXPIRY" in res["badge"]
    assert res["score"] is not None and res["score"] <= 32
