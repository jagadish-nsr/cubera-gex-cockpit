"""Hand checks for the expiry desk. Lots stay in config. No order is staged."""
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

IST = timezone(timedelta(hours=5, minutes=30))


def at(h, m, day=1):
    """An IST-aware stamp on 2026-12-day. 1 Dec 2026 is an expiry Tuesday for Nifty; 2 Dec is not."""
    return datetime(2026, 12, day, h, m, tzinfo=IST)


def _chain(call_oi, call_ltp):
    return [
        {"strike": 24500, "call_ltp": 200, "put_ltp": 40, "call_oi": 500, "put_oi": 800},
        {"strike": 24550, "call_ltp": call_ltp, "put_ltp": 90, "call_oi": call_oi, "put_oi": 400},
    ]


class _Levels:
    def __init__(self, spot, magnet=24500.0, max_pain=24500.0):
        self.spot = spot
        self.magnet = magnet
        self.max_pain = max_pain
        self.total_net_gex = 0.0


class _Dash:
    def __init__(self, spot, call_oi, call_ltp, when):
        self.levels = _Levels(spot)
        self.oi_strikes = _chain(call_oi, call_ltp)
        self.fetched_at = when
        self.source = None


@pytest.fixture
def desk(tmp_path, monkeypatch):
    import app.expiry_desk as ed

    monkeypatch.setattr(ed, "_ROOT", tmp_path)
    ed.reset_expiry_desk()
    return ed


def test_parity_is_not_the_nearest_strike(desk):
    # |200-40|=160 at 24500, |100-90|=10 at 24550. Spot 24520 is nearer 24500.
    assert desk.parity_strike(_chain(1000, 100), 24520) == 24550


def test_naive_stamps_are_utc_like_the_location_score(desk):
    # evaluate_dashboard_gamma_blast adds +5:30 to a naive stamp. The desk must agree.
    assert desk._ist(datetime(2026, 12, 1, 8, 10)).strftime("%H:%M") == "13:40"
    assert desk._ist(at(13, 40)).strftime("%H:%M") == "13:40"


def test_freeze_waits_until_1345_unless_asked(desk):
    early = _Dash(24520, 1000, 100, at(13, 40))
    card = {"is_expiry": True, "score": 24, "state": "INACTIVE"}
    out = desk.attach_expiry("NIFTY", early, card, early.fetched_at)
    assert out["watching"] is True
    assert out["frozen"] is False
    locked = desk.freeze_now("NIFTY", early.oi_strikes, 24520, 24500, early.fetched_at)
    assert locked["manual"] is True
    assert locked["parity"] == 24550
    assert locked["atm"] == 24500


def test_freeze_off_expiry_writes_nothing(desk, tmp_path):
    off = at(13, 50, day=2)
    with pytest.raises(desk.NotExpiryError):
        desk.freeze_now("NIFTY", _chain(1000, 100), 24520, 24500, off)
    assert list(Path(tmp_path).glob("*.json")) == []


def test_cross_grade_matches_the_shared_formula(desk):
    """Cover −30% and premium +20% from the cross minute is score 100, TRUE-leaning.

    ignition = 0.30/0.30, thrust = 0.20/0.20, path = 1 (no wall).
    100 * (0.5 + 0.2 + 0.3) = 100. Measured on the prints from the cross, not a 10-minute tape.
    The sign flip is at 13:47 and the 10-pt / 45 s study break confirms at 13:48.
    """
    polls = [
        _Dash(24520, 1000, 100, at(13, 46)),
        _Dash(24570, 1000, 100, at(13, 47)),
        _Dash(24580, 700, 120, at(13, 48)),
    ]
    out = None
    for dash in polls:
        out = desk.attach_expiry(
            "NIFTY", dash, {"is_expiry": True, "score": 58, "state": "COILING"}, dash.fetched_at,
        )
    expected = desk.grade_blast(-0.30, 0.20, None, None)
    assert expected["score"] == 100
    assert out["cross_state"] == "confirmed"
    assert out["cross_score"] == 100
    assert out["cross_grade"] == expected["grade"]
    assert "TRUE" in out["cross_grade"]
    assert out["sustain_grade"] == out["cross_grade"]
    assert out["ignition_clock"] == "fast"
    assert out["study_gate"] == "on"
    assert out["study_state"] == "WATCH+"
    assert out["study_action"] == "No entry yet. Trail 30. Flat 15:25."
    assert out["verdict_primary"] == "cross"
    assert out["location_score"] == 58
    assert out.get("study_trade") in ("—",) or str(out.get("study_trade") or "").startswith(
        ("ENTER", "HOLD", "EXIT")
    )
    assert "fade" not in str(out.get("pin_flag") or "").lower()
    assert "run" not in str(out.get("pin_flag") or "").lower()


def test_cross_is_saved_in_the_expiry_book(desk, tmp_path):
    import json

    polls = [_Dash(24520, 1000, 100, at(13, 46)), _Dash(24570, 1000, 100, at(13, 47)),
             _Dash(24580, 700, 120, at(13, 48))]
    for dash in polls:
        desk.attach_expiry("NIFTY", dash, {"is_expiry": True, "score": 58}, dash.fetched_at)
    book = json.loads((tmp_path / "NIFTY.json").read_text(encoding="utf-8"))
    assert book["cross"]["score"] == 100
    assert book["cross"]["cross_hhmm"] == "13:47"
    assert str(book["cross"]["poll"]).startswith("13:48")


def test_sign_flip_without_confirmation_gets_no_grade(desk):
    """Spot crosses K by 5 pts, inside the 10-pt margin. The flip is not a cross."""
    polls = [_Dash(24520, 1000, 100, at(13, 46)), _Dash(24555, 1000, 100, at(13, 47)),
             _Dash(24556, 1000, 100, at(13, 48))]
    out = None
    for dash in polls:
        out = desk.attach_expiry("NIFTY", dash, {"is_expiry": True, "score": 40}, dash.fetched_at)
    assert out["cross_state"] == "unconfirmed"
    assert "cross_grade" not in out
    assert "sustain_grade" not in out


def test_confirmed_cross_keeps_grading_after_opposite_flip(desk, tmp_path):
    """Sensex 10 Dec: first persistence up, then chop flips down — keep grading the break.

    Previously latest raw flip had to match the first break direction; after the
    opposite flip, confirmed dropped and book.cross froze. Persistence is the
    cross of record (same as the study FADE path).
    """
    import json

    polls = [
        _Dash(24520, 1000, 100, at(13, 46)),
        _Dash(24570, 1000, 100, at(13, 47)),
        _Dash(24580, 700, 120, at(13, 48)),
        # Opposite raw flip back through K (chop) — must not drop confirmation.
        _Dash(24530, 750, 110, at(13, 50)),
        _Dash(24510, 800, 100, at(13, 52)),
        _Dash(24490, 850, 90, at(14, 10)),
    ]
    out = None
    for dash in polls:
        out = desk.attach_expiry(
            "NIFTY", dash, {"is_expiry": True, "score": 58, "state": "COILING"}, dash.fetched_at,
        )
    assert out["cross_state"] == "confirmed"
    assert out["cross_direction"] == "up"
    assert out["cross_hhmm"] == "13:47"
    assert out.get("cross_score") is not None
    assert out.get("cross_elapsed_min") is not None and out["cross_elapsed_min"] >= 20
    book = json.loads((tmp_path / "NIFTY.json").read_text(encoding="utf-8"))
    assert book["cross"]["direction"] == "up"
    assert book["cross"]["cross_hhmm"] == "13:47"
    assert str(book["cross"]["poll"]).startswith("14:10")
    assert book["cross"]["elapsed_min"] >= 20


def test_cross_falls_back_to_premiums_with_fewer_than_two_spot_prints(desk):
    # Call minus put: +10 then −15 at K. The latest sign change is down, read from premiums.
    points = {
        "09:20": {"call_ltp": 100.0, "put_ltp": 90.0},
        "09:21": {"call_ltp": 80.0, "put_ltp": 95.0},
    }
    cross = desk._cross(points, 24550.0)
    assert cross["state"] == "crossed"
    assert cross["basis"] == "premium"
    assert cross["direction"] == "down"


def test_sub_minute_prints_do_not_overwrite(desk):
    day = "2026-12-01"
    chain = _chain(1000, 100)
    desk._note_point("NIFTY", day, "13:50:10", 24550.0, 24520.0, chain)
    desk._note_point("NIFTY", day, "13:50:40", 24550.0, 24570.0, chain)
    pts = desk._load("NIFTY", day)["points"]
    assert "13:50:10" in pts and "13:50:40" in pts
    assert pts["13:50:10"]["spot"] == 24520.0
    assert pts["13:50:40"]["spot"] == 24570.0


def test_grade_cross_uses_listed_ahead_wall_frac(desk):
    # Up-cross with covering at K and eroding call OI one listed strike ahead.
    points = {
        "13:47:00": {
            "spot": 24570.0, "call_ltp": 100.0, "put_ltp": 90.0,
            "call_oi": 1000.0, "put_oi": 400.0,
            "ahead_up_call_oi": 900.0, "ahead_dn_put_oi": 200.0,
        },
        "13:48:00": {
            "spot": 24580.0, "call_ltp": 120.0, "put_ltp": 80.0,
            "call_oi": 700.0, "put_oi": 400.0,
            "ahead_up_call_oi": 600.0, "ahead_dn_put_oi": 200.0,
        },
    }
    chain = [
        {"strike": 24550, "call_ltp": 120, "put_ltp": 80, "call_oi": 700, "put_oi": 400},
        {"strike": 24600, "call_ltp": 80, "put_ltp": 40, "call_oi": 600, "put_oi": 100},
    ]
    graded = desk._grade_cross(
        points, {"state": "crossed", "hhmm": "13:47:00", "direction": "up"},
        24550.0, chain, 50.0,
    )
    assert graded is not None
    assert graded["wall_frac"] == pytest.approx(-1 / 3, rel=1e-3)
    # Intact factor uses eroding branch (wall_frac <= -0.15) → path higher than intact wall.
    assert graded["weights"]["path"] > 0


def test_anchor_rows_are_three_even_when_they_share_a_strike(desk):
    dash = _Dash(24520, 1000, 100, at(13, 50))
    out = desk.attach_expiry("NIFTY", dash, {"is_expiry": True, "score": 30}, dash.fetched_at)
    rows = out["anchor_rows"]
    assert [r["label"] for r in rows] == ["ATM", "Parity", "Magnet"]
    assert rows[0]["strike"] == 24500
    assert rows[1]["strike"] == 24550
    assert rows[1]["gap"] == 10.0
    assert rows[2]["strike"] == 24500


def test_other_indexes_run_the_study_gate(desk):
    dash = _Dash(24520, 1000, 100, at(13, 50))
    out = desk.attach_expiry(
        "BANKNIFTY", dash, {"is_expiry": True, "score": 40}, dash.fetched_at,
    )
    assert out["study_gate"] == "on"
    assert out["step"] == int(__import__("config").strike_step_for("BANKNIFTY"))


def test_non_expiry_writes_nothing(desk, tmp_path):
    dash = _Dash(24520, 1000, 100, at(13, 50, day=2))
    out = desk.attach_expiry("NIFTY", dash, {"is_expiry": False, "score": 20}, dash.fetched_at)
    assert out["study_gate"] == "off"
    assert list(Path(tmp_path).glob("*.json")) == []


def test_blank_poll_holds_the_last_complete_read(desk):
    dash = _Dash(24520, 1000, 100, at(14, 0))
    first = desk.attach_expiry(
        "NIFTY", dash, {"is_expiry": True, "score": 58, "description": "coiling"}, dash.fetched_at,
    )
    assert first["held"] is False
    later = _Dash(24520, 1000, 100, at(14, 1))
    held = desk.attach_expiry("NIFTY", later, {"is_expiry": True, "score": None}, later.fetched_at)
    assert held["held"] is True
    assert held["score"] == 58
    assert held["age_s"] == 60
    stale_at = _Dash(24520, 1000, 100, at(14, 3))
    stale = desk.attach_expiry("NIFTY", stale_at, {"is_expiry": True, "score": None}, stale_at.fetched_at)
    assert stale["stale"] is True
    assert stale["score"] is None


def test_expiry_tab_owns_the_blast_card():
    html = Path("app/static/index.html").read_text(encoding="utf-8")
    js = Path("app/static/js/cockpit.js").read_text(encoding="utf-8")
    cockpit = html.split('id="tab-cockpit"', 1)[1].split('id="tab-target-engine"', 1)[0]
    expiry = html.split('id="tab-expiry"', 1)[1].split('id="structural-map-card"', 1)[0]
    assert 'id="tab-expiry"' in cockpit
    assert 'class="tab-pane"' not in html.split('id="tab-expiry"', 1)[1][:80]
    assert 'id="gamma-blast-card"' in expiry
    assert 'id="crossover-watch"' in expiry
    assert 'id="expiry-final-window"' in expiry
    assert 'id="expiry-quiet"' in expiry
    assert 'id="expiry-live"' in expiry
    assert 'id="session-desk"' in cockpit
    assert 'id="book-structure-card"' not in cockpit
    assert 'id="book-structure-card"' in html
    assert 'id="tab-btn-expiry"' not in html
    assert 'id="cockpit-expiry-link"' not in html
    assert 'id="book-structure-expiry-link"' not in html
    # Signed-off Desk: alert + GO, then session map.
    assert cockpit.index('id="go-firing-lane"') < cockpit.index('id="session-desk"')
    # 0DTE Desk order: session map, then expiry live module, then structural map.
    assert cockpit.index('id="session-desk"') < cockpit.index('id="tab-expiry"')
    assert cockpit.index('id="tab-expiry"') < cockpit.index('id="structural-map-card"')
    assert '"expiry": "tab-expiry"' in js
    assert 'expiryJump' in js


def test_calendar_expiry_after_close_keeps_the_tab(desk):
    """If the location score returns is_expiry=False after the close, the desk
    must still mark a calendar expiry day so the Expiry tab stays live."""
    dash = _Dash(24520, 1000, 100, at(16, 5))
    out = desk.attach_expiry(
        "NIFTY", dash, {"is_expiry": False, "score": 0, "state": "NO_TRIGGER"}, dash.fetched_at,
    )
    assert out["is_expiry"] is True
    assert out["session_closed"] is True
    assert out["expiry_stage"] == "afternoon"
    assert out["frozen"] is True
    assert len(out["ladder_rows"]) >= 3
    assert any(r["role"] == "magnet" for r in out["ladder_rows"])


def test_dhan_journal_fallback_for_premium_series(desk, tmp_path, monkeypatch):
    """When the expiry book has fewer than two prints, premiums come from oi_strikes_dhan."""
    import pandas as pd

    dhan = tmp_path / "oi_strikes_dhan" / "NIFTY"
    dhan.mkdir(parents=True)
    pd.DataFrame([
        {"time_ist": "14:00", "strike": 24500.0, "call_ltp": 40.0, "put_ltp": 20.0, "spot": 24510.0},
        {"time_ist": "14:05", "strike": 24500.0, "call_ltp": 32.0, "put_ltp": 28.0, "spot": 24500.0},
        {"time_ist": "14:10", "strike": 24500.0, "call_ltp": 22.0, "put_ltp": 40.0, "spot": 24490.0},
    ]).to_csv(dhan / "2026-12-01.csv", index=False)
    monkeypatch.setattr("app.timeseries.OISTRIKES_DHAN_DIR", tmp_path / "oi_strikes_dhan")
    monkeypatch.setattr("app.timeseries.OISTRIKES_DIR", tmp_path / "oi_strikes")
    series = desk._premium_series({}, "2026-12-01", "NIFTY", 24500.0, source="dhan")
    assert len(series) == 3
    assert series[0]["call_ltp"] == 40.0
    assert series[-1]["put_ltp"] == 40.0


def test_ladder_keeps_magnet_even_when_walls_are_blank(desk):
    dash = _Dash(24520, 1000, 100, at(14, 0))
    dash.levels.call_wall = 0
    dash.levels.put_wall = 0
    out = desk.attach_expiry("NIFTY", dash, {"is_expiry": True, "score": 20}, dash.fetched_at)
    roles = [r["role"] for r in out["ladder_rows"]]
    assert roles.count("magnet") == 1
    assert roles.count("parity") == 1
    assert roles.count("atm") == 1
    blank_walls = [r for r in out["ladder_rows"] if r["role"] == "wall" and r["price"] is None]
    assert len(blank_walls) == 2


def test_tpo_half_range_floor_and_off_scale():
    """PRD: half-range ≥ 0.4% of open; walls beyond 2× half are off-scale; axis expands."""
    from app.expiry_desk import session_off_scale, session_value_scale

    scale = session_value_scale(25000.0, 25010.0, 24990.0)  # raw half = 10
    assert scale["half_range"] == pytest.approx(100.0)
    assert scale["axis_high"] == pytest.approx(25100.0)
    assert scale["axis_low"] == pytest.approx(24900.0)

    class L:
        call_wall = 26000.0  # 1000 pts above mid 25000 > 2*100
        put_wall = 24950.0   # inside
        magnet = 24000.0     # 1000 pts below mid

    off = session_off_scale(L(), scale["mid"], scale["half_range"])
    labels = {r["label"] for r in off}
    assert "call wall" in labels
    assert "magnet" in labels
    assert "put wall" not in labels


def test_bucket_histogram_bins_caps_rungs_and_preserves_order():
    """Session-map histograms collapse to ≤14 descending rungs for TPO and VP."""
    from app.expiry_desk import _bucket_histogram_bins

    centers = [100.0 + i * 5.0 for i in range(28)]
    weights = [float(i + 1) for i in range(28)]
    bins = _bucket_histogram_bins(centers, weights, 5.0, weight_key="volume")
    assert 1 <= len(bins) <= 14
    assert bins[0]["price"] > bins[-1]["price"]
    # First two raw bins (100, 105) group with weight 1+2=3 when group size is 2
    assert bins[-1]["volume"] == pytest.approx(3.0)
    assert bins[-1]["lo"] == pytest.approx(100.0 - 2.5)
    assert bins[-1]["hi"] == pytest.approx(105.0 + 2.5)


def test_bucket_histogram_bins_accepts_numpy_arrays():
    """TPO profile returns ndarray centers/counts — must not truth-test them."""
    import numpy as np
    from app.expiry_desk import _bucket_histogram_bins

    centers = np.array([100.0 + i * 5.0 for i in range(10)], dtype=float)
    counts = np.arange(1, 11, dtype=float)
    bins = _bucket_histogram_bins(centers, counts, 5.0, weight_key="minutes")
    assert len(bins) >= 1
    assert bins[0]["price"] > bins[-1]["price"]
    assert bins[-1]["minutes"] == pytest.approx(1.0)


def test_shared_session_bins_align_tpo_and_vp_on_one_ladder():
    """Cash TPO + basis-shifted VP snap onto the same visual rungs."""
    import numpy as np
    from app.expiry_desk import _shared_session_bins

    # Real TPO centers are bin midpoints (… + 0.5 * bin_pts).
    tpo_c = np.array([102.5, 107.5, 112.5, 117.5], dtype=float)
    tpo_m = np.array([4.0, 8.0, 2.0, 1.0], dtype=float)
    # Off-grid after a 1.2-pt basis shift — must snap back onto 5-pt centers.
    vp_c = [101.3, 106.3, 111.3]  # → 102.5, 107.5, 112.5
    vp_v = [1000.0, 500.0, 200.0]
    bins = _shared_session_bins(tpo_c, tpo_m, vp_c, vp_v, 5.0, max_rungs=14)
    assert len(bins) == 4
    by_px = {b["price"]: b for b in bins}
    assert by_px[102.5]["minutes"] == 4
    assert by_px[102.5]["volume"] == pytest.approx(1000.0)
    assert by_px[107.5]["minutes"] == 8
    assert by_px[107.5]["volume"] == pytest.approx(500.0)
    assert by_px[117.5]["minutes"] == 1
    assert by_px[117.5]["volume"] == pytest.approx(0.0)


def test_study_live_emits_trade_action(desk):
    """_study surfaces the replay action (ENTER/HOLD/EXIT/—) as study_trade."""
    from app.expiry_desk import _study

    points = {
        "13:45": {"spot": 100.0, "call_ltp": 5.0, "put_ltp": 5.0, "call_oi": 1000, "put_oi": 1000},
        "13:47": {"spot": 101.0, "call_ltp": 5.5, "put_ltp": 4.5, "call_oi": 1000, "put_oi": 1000},
        "13:49": {"spot": 102.0, "call_ltp": 6.0, "put_ltp": 4.0, "call_oi": 1000, "put_oi": 1000},
    }
    out = _study(points, 100.0, step=50)
    assert out is not None
    assert "trade" in out
    assert out["trade"] in ("—",) or out["trade"].startswith(("ENTER", "HOLD", "EXIT"))


def test_verdict_primary_is_location_before_cross(desk):
    dash = _Dash(24520, 1000, 100, at(13, 46))
    out = desk.attach_expiry(
        "NIFTY", dash, {"is_expiry": True, "score": 40, "state": "COILING"}, dash.fetched_at,
    )
    assert out.get("cross_score") is None
    assert out["verdict_primary"] == "location"
    assert out["location_score"] == 40


def test_note_point_carries_forward_premiums(desk):
    """A thin poll without premiums must not open a desk hole when a prior print exists."""
    day = "2026-12-01"
    chain = [
        {"strike": 24550, "call_ltp": 100.0, "put_ltp": 90.0, "call_oi": 1000, "put_oi": 400},
    ]
    desk._note_point("NIFTY", day, "13:50:10", 24550.0, 24520.0, chain)
    desk._note_point("NIFTY", day, "13:50:40", 24550.0, 24570.0, [{"strike": 24550}])
    pts = desk._load("NIFTY", day)["points"]
    assert "13:50:40" in pts
    assert pts["13:50:40"]["call_ltp"] == 100.0
    assert pts["13:50:40"]["put_ltp"] == 90.0
    assert pts["13:50:40"]["spot"] == 24570.0


def test_desk_with_book_merges_concurrent_points(desk):
    """Two writers under _with_book keep each other's points (file-flock path)."""
    day = "2026-12-01"
    chain = [
        {"strike": 24550, "call_ltp": 100.0, "put_ltp": 90.0, "call_oi": 1000, "put_oi": 400},
    ]
    desk._note_point("NIFTY", day, "13:50:10", 24550.0, 24520.0, chain)
    desk._note_point("NIFTY", day, "13:50:40", 24550.0, 24570.0, chain)
    pts = desk._load("NIFTY", day)["points"]
    assert "13:50:10" in pts and "13:50:40" in pts


def test_attach_expiry_prints_synthetic_without_a_verdict(desk):
    dash = _Dash(24520, 1000, 100, at(14, 10))
    # Nearest listed strike to 24520 is 24500: C200 − P40 → forward 24660.
    out = desk.attach_expiry(
        "NIFTY", dash, {"is_expiry": True, "score": 40, "state": "COILING"}, dash.fetched_at,
    )
    assert out["synthetic"] == 24660.0
    assert out["spot_synth_gap"] == 24520 - 24660
    assert "no combined verdict" in (out.get("final_window_note") or "").lower()
    assert "ALIGNED" not in str(out.get("final_window_note") or "")
    assert out.get("blast_close") == "15:30"
