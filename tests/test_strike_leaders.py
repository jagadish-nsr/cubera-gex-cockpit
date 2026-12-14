"""Hand-checkable Strike Leaders ranking.

5 strikes. Gamma magnitudes (abs of short GEX):
  CE: 105→600k, 100→450k, 95→400k, 90→100k, 110→80k  → top3 CE = 105,100,95
  PE: 95→1M, 100→600k, 105→300k, 110→100k, 90→50k   → top3 PE = 95,100,105

ΔOI (signed; rank by abs):
  CE doi: 105=+800, 95=-500, 100=+200 → top3 CE by |doi| = 105,95,100
  PE doi: 95=+900, 110=-400, 100=+100 → top3 PE = 95,110,100

ΔVol = now − baseline:
  CE 100: 500−100=400; CE 105: 300−50=250; CE 95: 80−80=0 → top by |dvol| includes 100,105
"""

from analytics.strike_leaders import build_strike_leaders, session_volume_delta


def _oi_rows():
    return [
        {"strike": 90, "call_oi": 1000, "put_oi": 500, "call_vol": 50, "put_vol": 40,
         "call_doi": 50, "put_doi": 20, "call_dprem": 1.0, "put_dprem": -0.5,
         "call_ltp": 10.0, "put_ltp": 2.0},
        {"strike": 95, "call_oi": 2000, "put_oi": 5000, "call_vol": 80, "put_vol": 200,
         "call_doi": -500, "put_doi": 900, "call_dprem": -2.0, "put_dprem": 3.5,
         "call_ltp": 20.0, "put_ltp": 45.0},
        {"strike": 100, "call_oi": 1500, "put_oi": 2000, "call_vol": 500, "put_vol": 300,
         "call_doi": 200, "put_doi": 100, "call_dprem": 5.0, "put_dprem": -1.0,
         "call_ltp": 30.0, "put_ltp": 25.0},
        {"strike": 105, "call_oi": 3000, "put_oi": 1500, "call_vol": 300, "put_vol": 120,
         "call_doi": 800, "put_doi": -50, "call_dprem": -8.0, "put_dprem": 0.5,
         "call_ltp": 15.0, "put_ltp": 40.0},
        {"strike": 110, "call_oi": 800, "put_oi": 1000, "call_vol": 40, "put_vol": 90,
         "call_doi": -30, "put_doi": -400, "call_dprem": 0.2, "put_dprem": -4.0,
         "call_ltp": 5.0, "put_ltp": 55.0},
    ]


def _gex_rows():
    return [
        {"strike": 90, "call_gex": -100_000, "put_gex": -50_000},
        {"strike": 95, "call_gex": -400_000, "put_gex": -1_000_000},
        {"strike": 100, "call_gex": -450_000, "put_gex": -600_000},
        {"strike": 105, "call_gex": -600_000, "put_gex": -300_000},
        {"strike": 110, "call_gex": -80_000, "put_gex": -100_000},
    ]


def test_gamma_top3_ce_pe():
    out = build_strike_leaders(_oi_rows(), _gex_rows(), top_n=3)
    ce = [r["strike"] for r in out["metrics"]["gamma"]["ce"]]
    pe = [r["strike"] for r in out["metrics"]["gamma"]["pe"]]
    assert ce == [105.0, 100.0, 95.0]
    assert pe == [95.0, 100.0, 105.0]
    assert out["metrics"]["gamma"]["ce"][0]["value"] == -600_000
    assert out["metrics"]["gamma"]["pe"][0]["value"] == -1_000_000


def test_doi_top3_by_abs():
    out = build_strike_leaders(_oi_rows(), _gex_rows(), top_n=3)
    ce = [r["strike"] for r in out["metrics"]["doi"]["ce"]]
    pe = [r["strike"] for r in out["metrics"]["doi"]["pe"]]
    assert ce == [105.0, 95.0, 100.0]
    assert pe == [95.0, 110.0, 100.0]
    assert out["metrics"]["doi"]["ce"][1]["value"] == -500


def test_session_volume_delta_and_rank():
    baseline = [
        {"strike": 95, "call_vol": 80, "put_vol": 50},
        {"strike": 100, "call_vol": 100, "put_vol": 50},
        {"strike": 105, "call_vol": 50, "put_vol": 20},
    ]
    dvol = session_volume_delta(_oi_rows(), baseline)
    assert dvol[100.0]["call_dvol"] == 400.0
    assert dvol[105.0]["call_dvol"] == 250.0
    assert dvol[95.0]["call_dvol"] == 0.0
    # No baseline for 90 → baseline 0 → dvol = current
    assert dvol[90.0]["call_dvol"] == 50.0

    out = build_strike_leaders(_oi_rows(), _gex_rows(), top_n=3, dvol_by_strike=dvol)
    ce = [r["strike"] for r in out["metrics"]["dvol"]["ce"]]
    assert ce[0] == 100.0
    assert ce[1] == 105.0
    assert out["dvol_note"] == "session_vs_first_journal"


def test_empty_input():
    out = build_strike_leaders(None, None, top_n=3)
    assert out["metrics"]["gamma"]["ce"] == []
    assert out["top_n"] == 3


def test_oi_levels_rank_descending():
    out = build_strike_leaders(_oi_rows(), _gex_rows(), top_n=3)
    ce = [r["strike"] for r in out["metrics"]["oi"]["ce"]]
    pe = [r["strike"] for r in out["metrics"]["oi"]["pe"]]
    assert ce == [105.0, 95.0, 100.0]
    assert pe == [95.0, 100.0, 105.0]
