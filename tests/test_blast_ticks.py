"""Hand-checks for the pure parts of app/blast_ticks.py — contract keying, row assembly, archive round
trip. The WS loop itself needs a live socket (not unit-tested here)."""
from types import SimpleNamespace as NS

import config
from app.blast_ticks import (pair_contracts, set_contracts, tick_row, BlastTickCollector,
                             load_blast_ticks, next_roll)


def _pair():
    return {"symbol": "NIFTY", "strike": 24000.0, "expiry": "2026-08-04",
            "call": {"security_id": 65693, "side": "CE", "segment": "NSE_FNO", "strike": 24000.0},
            "put": {"security_id": 65694, "side": "PE", "segment": "NSE_FNO", "strike": 24000.0}}


def _set():
    return {"symbol": "NIFTY", "strike": 24000.0, "step": 50.0, "expiry": "2026-08-04",
            "call": {"security_id": 65693, "side": "CE", "segment": "NSE_FNO", "strike": 24000.0, "role": "anchor"},
            "put": {"security_id": 65694, "side": "PE", "segment": "NSE_FNO", "strike": 24000.0, "role": "anchor"},
            "wall_up": {"security_id": 65703, "side": "CE", "segment": "NSE_FNO", "strike": 24050.0, "role": "wall_up"},
            "wall_dn": {"security_id": 65684, "side": "PE", "segment": "NSE_FNO", "strike": 23950.0, "role": "wall_dn"}}


def test_pair_contracts_keys_both_legs():
    c = pair_contracts(_pair())
    assert set(c) == {65693, 65694}
    assert c[65693]["side"] == "CE" and c[65694]["side"] == "PE"
    assert c[65693]["role"] == "anchor" and c[65693]["strike"] == 24000.0
    assert c[65693]["expiry"] == "2026-08-04" and c[65693]["segment"] == "NSE_FNO"
    assert pair_contracts(None) == {}


def test_set_contracts_keys_anchor_and_walls():
    c = set_contracts(_set())
    assert set(c) == {65693, 65694, 65703, 65684}
    assert c[65703]["role"] == "wall_up" and c[65703]["strike"] == 24050.0 and c[65703]["side"] == "CE"
    assert c[65684]["role"] == "wall_dn" and c[65684]["strike"] == 23950.0 and c[65684]["side"] == "PE"
    # a None wall (grid edge) is skipped, not keyed
    s = _set(); s["wall_up"] = None
    assert set(set_contracts(s)) == {65693, 65694, 65684}
    assert set_contracts(None) == {}


def test_tick_row_shape_and_ist():
    c = pair_contracts(_pair())[65693]
    tick = NS(code=8, ltp=142.5, ltq=75, atp=140.0, volume=120000, oi=5_000_000, bid=142.0, ask=143.0)
    epoch = 1785200000                                        # a fixed epoch → deterministic HH:MM:SS (IST)
    r = tick_row(tick, c, epoch)
    assert r["side"] == "CE" and r["strike"] == 24000.0 and r["ltp"] == 142.5 and r["role"] == "anchor"
    assert r["bid"] == 142.0 and r["ask"] == 143.0 and r["oi"] == 5_000_000 and r["code"] == 8
    assert len(r["time_ist"]) == 8 and r["time_ist"][2] == ":"    # HH:MM:SS
    assert r["epoch"] == epoch


def test_archive_round_trip(tmp_path, monkeypatch):
    import app.blast_ticks as bt
    monkeypatch.setattr(bt, "RAW_DIR", tmp_path)
    col = BlastTickCollector(pair_contracts(_pair()))
    assert col.status.strike == 24000.0 and col.status.expiry == "2026-08-04"
    c = col.contracts[65693]
    col._add("NIFTY", "2026-08-04", tick_row(NS(code=8, ltp=100.0, ltq=75, atp=99.0, volume=10,
             oi=1, bid=99.5, ask=100.5), c, 1785200000))
    col._flush(force=True)
    df = load_blast_ticks("NIFTY", "2026-08-04")
    assert df is not None and len(df) == 1
    assert df.iloc[0]["side"] == "CE" and df.iloc[0]["ltp"] == 100.0
    assert load_blast_ticks("NIFTY", "2099-01-01") is None    # absent day → None


def test_live_state_publishes_parity_and_crossover():
    import app.blast_ticks as bt
    bt._LIVE.clear()
    bt._publish_live("NIFTY", 25000.0, 80.0, 120.0, 1000)  # put_rich
    s1 = bt.live_state("NIFTY")
    assert s1["side"] == "put_rich" and abs(s1["implied"] - 24960.0) < 0.01
    assert s1["last_cross"] is None
    bt._publish_live("NIFTY", 25000.0, 130.0, 90.0, 1001)  # flips to call_rich
    s2 = bt.live_state("NIFTY")
    assert s2["side"] == "call_rich"
    assert s2["last_cross"]["from"] == "put_rich" and s2["last_cross"]["to"] == "call_rich"
    assert s2["last_cross"]["epoch"] == 1001
    bt._LIVE.clear()


def test_roll_uses_each_index_step():
    # Nifty 50. Spot through 23,750 adds 23,800, the strike the 3 Nov run settled on.
    assert config.strike_step_for("NIFTY") == 50
    assert next_roll([23700, 23750], [23650, 23700], 23810, 50) == ("CE", 23800)
    # Between the outer strikes, the subscription stays put.
    assert next_roll([23700, 23750], [23650, 23700], 23710, 50) is None
    # Bank Nifty and Sensex step 100. The shorter name is not matched inside the longer one.
    assert config.strike_step_for("BANKNIFTY") == 100
    assert config.strike_step_for("SENSEX") == 100
    assert next_roll([54000, 54100], [53900, 54000], 54120, config.strike_step_for("BANKNIFTY")) == ("CE", 54200)
    assert next_roll([77000, 77100], [76900, 77000], 76880, config.strike_step_for("SENSEX")) == ("PE", 76800)


def test_implied_anchor_is_strike_plus_call_minus_put():
    col = BlastTickCollector(set_contracts(_set()))
    assert col.implied_from_anchor() is None
    col.last_ltp[65693] = 110.9
    col.last_ltp[65694] = 0.05
    assert col.implied_from_anchor() == 24000 + 110.9 - 0.05


def test_empty_collector_is_safe():
    col = BlastTickCollector({})
    col.run()                                                  # no contracts → returns cleanly, no throw
    assert col.status.running is False and "no blast pair" in (col.status.error or "")


def test_write_lock_single_owner_and_stale_takeover(tmp_path, monkeypatch):
    import os
    import time
    import app.blast_ticks as bt
    monkeypatch.setattr(bt, "RAW_DIR", tmp_path)
    assert bt.archive_locked_fresh("NIFTY", "2026-08-04") is False
    assert bt._acquire_lock("NIFTY", "2026-08-04") is True      # first writer claims it
    assert bt.archive_locked_fresh("NIFTY", "2026-08-04") is True
    assert bt._acquire_lock("NIFTY", "2026-08-04") is False     # a second writer is blocked (fresh lock)
    old = time.time() - 1000                                    # age the lock past the TTL
    os.utime(bt._lock_path("NIFTY", "2026-08-04"), (old, old))
    assert bt.archive_locked_fresh("NIFTY", "2026-08-04") is False
    assert bt._acquire_lock("NIFTY", "2026-08-04") is True      # a dead writer's stale lock is takeable


def _driver():
    import importlib.util
    from pathlib import Path
    path = Path(__file__).resolve().parents[1] / "scripts" / "run_blast_ticks.py"
    spec = importlib.util.spec_from_file_location("run_blast_ticks_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_nearest_option_expiry_reads_the_master_with_an_exact_prefix():
    """NIFTY- must not pick up BANKNIFTY- rows. Hand check: NIFTY lists 2099-01-06 and 2099-01-13,
    BANKNIFTY lists 2099-01-01. NIFTY's nearest is 2099-01-06, BANKNIFTY's 2099-01-01."""
    import pandas as pd
    from data.dhan_feed import nearest_option_expiry
    master = pd.DataFrame({
        "SEM_INSTRUMENT_NAME": ["OPTIDX"] * 4,
        "SEM_TRADING_SYMBOL": ["NIFTY-Jan2099-25000-CE", "NIFTY-Jan2099-25000-PE",
                               "BANKNIFTY-Jan2099-60000-CE", "NIFTY-Jan2099-25100-CE"],
        "SEM_EXPIRY_DATE": ["2099-01-13 14:30:00", "2099-01-06 14:30:00",
                            "2099-01-01 14:30:00", "2099-01-13 14:30:00"],
    })
    assert nearest_option_expiry("NIFTY", master) == "2099-01-06"
    assert nearest_option_expiry("BANKNIFTY", master) == "2099-01-01"
    assert nearest_option_expiry("SENSEX", master) is None


def test_driver_gates_on_expiry_before_any_dhan_call():
    """24-Dec was a SENSEX expiry: NIFTY and BANKNIFTY (next expiry 29-Dec) drop out on the master
    alone, so the spot quote and set resolution run for SENSEX only."""
    drv = _driver()
    asked = []
    nearest = {"NIFTY": "2026-12-29", "BANKNIFTY": "2026-12-29", "SENSEX": "2026-12-24"}
    got = drv._expiry_symbols(("NIFTY", "BANKNIFTY", "SENSEX"), "2026-12-24",
                              nearest=lambda s: asked.append(s) or nearest[s])
    assert got == ("SENSEX",) and asked == ["NIFTY", "BANKNIFTY", "SENSEX"]
    assert drv._expiry_symbols(("NIFTY",), "2026-12-24", nearest=lambda s: None) == ()


def test_sleep_until_rereads_the_wall_clock(monkeypatch):
    """Target 100 s ahead, step 15 s: sleeps 15 x 6 then the last 10 s, and stops on the clock."""
    drv = _driver()
    clock = [1000.0]
    naps = []
    monkeypatch.setattr(drv.time, "time", lambda: clock[0])
    monkeypatch.setattr(drv.time, "sleep", lambda s: (naps.append(s), clock.__setitem__(0, clock[0] + s)))
    drv._sleep_until(1100.0)
    assert naps == [15.0] * 6 + [10.0] and clock[0] == 1100.0
    naps.clear()
    drv._sleep_until(900.0)
    assert naps == []
