"""Hand-checkable structural reaction map aggregation."""

from analytics.structural_map import build_structural_map, mark_ladder_structural


def test_build_structural_map_lists_known_levels_and_spot_distance():
    out = build_structural_map(
        25150,
        call_wall=25300,
        put_wall=25050,
        gamma_flip=25140,
        dex_flip=25120,
        call_delta_wall=25250,
        put_delta_wall=25000,
        prior_marks={"high": 25280, "low": 25040, "close": 25120, "date": "2026-11-14"},
        day_ohlc={"high": 25268, "low": 25092, "open": 25100},
        value_area={"poc": 25170, "vah": 25210, "val": 25120, "inside": True, "date": "2026-11-14"},
        strike_step=50,
    )
    ids = {lv["id"] for lv in out["levels"]}
    assert "call_wall" in ids
    assert "put_wall" in ids
    assert "gamma_flip" in ids
    assert "dex_flip" in ids
    assert "call_delta_wall" in ids
    assert "put_delta_wall" in ids
    assert "prior_high" in ids
    assert "prior_low" in ids
    assert "value_area" in ids
    assert "poc" not in ids  # carried on the value-area band
    assert out["spot"] == 25150.0
    chips = {c["id"]: c for c in out["chips"]}
    assert chips["call_wall"]["dist_pts"] == 150.0
    assert chips["call_wall"]["dist_text"] == "+150 pts"
    assert chips["dex_flip"]["dist_pts"] == -30.0
    assert "inside prior value area" in out["summary"].lower()
    assert "Reaction candidates only" in out["summary"]


def test_overlap_clusters_wall_with_prior_high_within_one_step():
    out = build_structural_map(
        25150,
        call_wall=25300,
        prior_marks={"high": 25280, "low": 24900, "close": 25100, "date": "2026-11-14"},
        strike_step=50,
    )
    # 25300 vs 25280 = 20 pts ≤ 50 → overlap
    assert any(
        set(row["members"]) >= {"call_wall", "prior_high"}
        for row in out["overlaps"]
    )
    chips = {c["id"]: c for c in out["chips"]}
    assert chips["call_wall"]["overlap"] is True
    assert chips["prior_high"]["overlap"] is True


def test_no_overlap_when_levels_are_farther_than_tolerance():
    out = build_structural_map(
        25150,
        call_wall=25300,
        put_wall=25000,
        prior_marks={"high": 25600, "low": 24800, "close": 25100},
        strike_step=50,
    )
    assert out["overlaps"] == []
    assert all(not c["overlap"] for c in out["chips"])


def test_value_area_band_overlaps_point_inside_band():
    out = build_structural_map(
        25150,
        gamma_flip=25160,
        value_area={"poc": 25170, "vah": 25210, "val": 25120, "inside": True},
        strike_step=50,
    )
    assert any(
        set(row["members"]) >= {"gamma_flip", "value_area"}
        for row in out["overlaps"]
    )


def test_overlap_does_not_chain_across_the_whole_ladder():
    """Levels spaced ~one step apart must not collapse into one giant overlap."""
    out = build_structural_map(
        25150,
        call_wall=25300,
        put_wall=25050,
        gamma_flip=25140,
        prior_marks={"high": 25280, "low": 25040, "close": 25120, "date": "2026-11-14"},
        day_ohlc={"high": 25268, "low": 25092, "open": 25100},
        value_area={"poc": 25170, "vah": 25210, "val": 25120, "inside": True},
        strike_step=50,
    )
    # No cluster may span more than one strike step.
    for row in out["overlaps"]:
        assert row["hi"] - row["lo"] <= 50.0 + 1e-6
    # Call wall still overlaps prior high; put wall still overlaps prior low.
    assert any(set(row["members"]) >= {"call_wall", "prior_high"} for row in out["overlaps"])
    assert any(set(row["members"]) >= {"put_wall", "prior_low"} for row in out["overlaps"])
    assert not any(
        {"call_wall", "put_wall"}.issubset(set(row["members"]))
        for row in out["overlaps"]
    )
    assert not any(
        {"put_wall", "gamma_flip"}.issubset(set(row["members"]))
        for row in out["overlaps"]
    )


def test_build_structural_map_includes_vp_and_supply_demand():
    out = build_structural_map(
        25150,
        call_wall=25300,
        volume_profile={
            "day": "2026-11-14",
            "vpoc": 25180,
            "vah": 25240,
            "val": 25120,
            "hvns": [{"price": 25220, "volume": 100}],
            "lvns": [{"price": 25140, "volume": 20}],
        },
        session_vpoc={"price": 25155, "day": "2026-11-15"},
        supply_demand=[
            {"side": "demand", "lo": 25040, "hi": 25080, "day": "2026-11-14", "impulse_pts": 60},
            {"side": "supply", "lo": 25260, "hi": 25310, "day": "2026-11-14", "impulse_pts": 55},
        ],
        strike_step=50,
    )
    ids = {lv["id"] for lv in out["levels"]}
    assert "vpoc" in ids
    assert "hvn_0" in ids
    assert "lvn_0" in ids
    assert "session_vpoc" in ids
    assert "demand_0" in ids
    assert "supply_0" in ids
    assert "volume-profile" in out["summary"]
    assert "supply/demand" in out["summary"]
    by_id = {lv["id"]: lv for lv in out["levels"]}
    assert by_id["vpoc"]["label"] == "Prior VPOC"
    assert by_id["vpoc"]["source"] == "VP·prior"
    assert by_id["session_vpoc"]["label"] == "Session VPOC"
    assert by_id["session_vpoc"]["source"] == "VP·today"
    chips = {c["id"]: c for c in out["chips"]}
    assert chips["demand_0"]["lo"] == 25040.0
    assert chips["supply_0"]["hi"] == 25310.0


def test_mark_ladder_structural_tags_nearest_rows():
    ladder = [
        {"strike": 25300.0},
        {"strike": 25200.0},
        {"strike": 25150.0},
        {"strike": 25100.0},
        {"strike": 25050.0},
    ]
    smap = build_structural_map(
        25150,
        call_wall=25300,
        prior_marks={"high": 25310, "low": 25040, "close": 25100},
        value_area={"poc": 25170, "vah": 25210, "val": 25100, "inside": True},
        day_ohlc={"high": 25200, "low": 25050},
        strike_step=50,
    )
    mark_ladder_structural(ladder, smap, 50)
    by_strike = {row["strike"]: row for row in ladder}
    assert by_strike[25300.0]["is_prior_high"] is True
    assert by_strike[25200.0]["is_vah"] is True or by_strike[25200.0]["is_day_high"] is True
    assert by_strike[25100.0]["is_val"] is True or by_strike[25100.0]["is_prior_close"] is True
    assert by_strike[25050.0]["is_day_low"] is True


def test_chase_ladder_includes_distinct_tpo_vp_points_and_lvn_map_only():
    out = build_structural_map(
        25420,
        call_wall=25650,
        put_wall=25200,
        gamma_flip=25335,
        value_area={"poc": 25365, "vah": 25575, "val": 25310, "inside": True, "date": "2026-12-11"},
        developing_tpo={"poc": 25390, "vah": 25465, "val": 25360, "shape": "single-print · tight"},
        volume_profile={
            "day": "2026-12-11",
            "vpoc": 25365,
            "vah": 25515,
            "val": 25335,
            "basis": 42.0,
            "basis_adjusted": True,
            "hvns": [{"price": 25515, "volume": 100}],
            "lvns": [{"price": 25440, "volume": 15}],
        },
        session_vp={
            "day": "2026-12-12",
            "vpoc": 25390,
            "vah": 25455,
            "val": 25375,
            "basis": 42.0,
            "basis_adjusted": True,
        },
        strike_step=50,
    )
    cl = out["chase_ladder"]
    assert cl is not None
    assert cl["inside_tpo_va"] is True
    assert cl["inside_vp_va"] is True
    assert cl["basis"] == 42.0
    assert cl["basis_adjusted"] is True
    all_tags = {t["text"] for z in cl["zones"] for t in z["tags"]}
    assert {"TPO VAH", "TPO POC", "TPO VAL", "VP VAH", "VPOC", "VP VAL", "HVN 1", "LVN 1", "dPOC", "sVPOC"} <= all_tags

    # LVN at 25440 sits >50 pts below VP VAH (25515), so it stays an isolated MAP-only zone
    lvn_zone = next(z for z in cl["zones"] if any(t["text"] == "LVN 1" for t in z["tags"]))
    assert lvn_zone["role"] == "map"
    assert lvn_zone["badge"] == "MAP"
    assert cl["next_above"]["price"] == 25515.0
    assert cl["next_below"]["price"] == 25365.0


def test_structural_ledger_persists_daily_snapshots_and_mitigates_across_sessions(tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace
    import data.journal.strike_sr_store as s
    from analytics.level_ledger import (
        apply_structural_mitigation,
        structural_chase_state,
    )

    monkeypatch.setattr(s, "_DB_PATH", tmp_path / "strike_sr.db")
    monkeypatch.setattr(s, "_SCHEMA_READY", False)
    ist = timezone(timedelta(hours=5, minutes=30))

    # Seed sealed prior-session levels (2026-12-10)
    s.seal_structural_level(
        symbol="NIFTY",
        level_type="TPO_POC",
        session_date="2026-12-10",
        price=25365.0,
        origin="ABOVE",
        anchor_ts="2026-12-10T15:30:00+05:30",
        target_eligible=True,
    )
    s.seal_structural_level(
        symbol="NIFTY",
        level_type="VP_VAH",
        session_date="2026-12-10",
        price=25495.0,
        raw_price=25537.0,
        basis=42.0,
        origin="BELOW",
        anchor_ts="2026-12-10T15:30:00+05:30",
        target_eligible=True,
    )
    s.seal_structural_level(
        symbol="NIFTY",
        level_type="VP_LVN_1",
        session_date="2026-12-10",
        price=25445.0,
        raw_price=25487.0,
        basis=42.0,
        origin="BELOW",
        anchor_ts="2026-12-10T15:30:00+05:30",
        target_eligible=False,
    )
    s.upsert_structural_daily_snapshot(
        symbol="NIFTY",
        session_date="2026-12-11",
        spot=25420.0,
        basis=42.0,
        inside_tpo_va=True,
        inside_vp_va=True,
        tpo_shape="single-print · tight",
        payload={"tpo_prior": {"poc": 25365.0}},
    )
    snaps = s.list_structural_daily_snapshots("NIFTY", limit=10)
    assert len(snaps) == 1
    assert snaps[0]["inside_tpo_va"] is True
    assert snaps[0]["basis"] == 42.0

    # Completed 15m bar on 2026-12-11 wicks below 25365 and closes back above -> SWEPT from ABOVE -> CHASE UP
    bar = SimpleNamespace(
        start_ts=datetime(2026, 12, 11, 10, 30, tzinfo=ist),
        open=25390.0,
        high=25410.0,
        low=25350.0,
        close=25385.0,
    )
    events = apply_structural_mitigation("NIFTY", [bar])
    assert any(ev["type"] == "TPO_POC" and ev["status"] == "swept" for ev in events)

    st = structural_chase_state("NIFTY", 25420.0, today="2026-12-11", covered_days={"2026-12-10"})
    assert st["chase"] is not None
    assert st["chase"]["direction"] == "UP"
    assert st["chase"]["target"]["level_type"] == "VP_VAH"
    assert st["chase"]["target"]["price"] == 25495.0
    # LVN stays MAP-only even though it sits closer (25445)
    assert st["next_above"]["level_type"] == "VP_VAH"

    from analytics.structural_map import _build_chase_ladder
    ladder = _build_chase_ladder(
        25420.0, 50.0, 12.5, [],
        value_area={}, developing_tpo=None, volume_profile=None,
        session_vp=None, session_vpoc=None, chase_state=st,
    )
    rule_low = ladder["rule"].lower()
    assert "not a trade cue" in rule_low and "map state only" in rule_low
