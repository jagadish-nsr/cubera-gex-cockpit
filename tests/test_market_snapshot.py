"""tests/test_market_snapshot.py — Test suite for Persistent Market Snapshot Registry."""

from datetime import date, datetime, timedelta, timezone

from data.market_snapshot import (
    get_snapshot,
    init_db,
    last_completed_session_date,
    resolve_offmarket_snapshot,
    save_snapshot,
    snapshot_is_older_than,
)

_IST = timezone(timedelta(hours=5, minutes=30))


def test_market_snapshot_persistence(tmp_path, monkeypatch):
    test_db = tmp_path / "test_snapshot.db"
    monkeypatch.setattr("data.market_snapshot.DB_PATH", test_db)

    # Initial state
    init_db()
    assert test_db.exists()

    # Save a valid snapshot
    save_snapshot(
        symbol="NIFTY",
        spot=22721.95,
        prev_close=22603.05,
        open_px=22600.0,
        high=22725.0,
        low=22580.0,
        call_wall=22750.0,
        put_wall=22700.0,
        gamma_flip=22702.07,
        max_pain=22700.0,
        net_gex=1500000.0,
        vix=14.08,
        as_of="2026-10-13 15:30:00",
        source="dhan-verified",
    )

    # Retrieve and verify exact values
    snap = get_snapshot("NIFTY")
    assert snap is not None
    assert snap["symbol"] == "NIFTY"
    assert snap["spot"] == 22721.95
    assert snap["prev_close"] == 22603.05
    assert snap["call_wall"] == 22750.0
    assert snap["put_wall"] == 22700.0
    assert snap["gamma_flip"] == 22702.07
    assert snap["max_pain"] == 22700.0
    assert snap["vix"] == 14.08
    assert snap["source"] == "dhan-verified"


def test_market_snapshot_bootstrap_authentic_values():
    """Verify that get_snapshot bootstraps authentic Dhan data without fabricating fake prices."""
    for sym, expected_spot_range in [
        ("NIFTY", (22000.0, 26000.0)),
        ("BANKNIFTY", (50000.0, 65000.0)),
        ("SENSEX", (70000.0, 90000.0)),
    ]:
        snap = get_snapshot(sym)
        assert snap is not None
        assert snap["spot"] >= expected_spot_range[0]
        assert snap["spot"] <= expected_spot_range[1]
        # Walls are independent concentration peaks — call may be below put
        # (Sensex 12-Nov close: cw 81900 / pw 82000). Never require cw >= pw.
        assert snap["call_wall"] > 0.0
        assert snap["put_wall"] > 0.0
        assert snap["prev_close"] > 0.0


def test_last_completed_session_is_the_previous_trading_day_before_the_close():
    assert last_completed_session_date(datetime(2026, 10, 27, 0, 19, tzinfo=_IST)) == date(2026, 10, 26)
    assert last_completed_session_date(datetime(2026, 10, 26, 10, 0, tzinfo=_IST)) == date(2026, 10, 23)
    assert last_completed_session_date(datetime(2026, 10, 26, 15, 40, tzinfo=_IST)) == date(2026, 10, 26)
    assert last_completed_session_date(datetime(2026, 10, 25, 18, 0, tzinfo=_IST)) == date(2026, 10, 23)


def test_last_completed_session_counts_muhurat():
    # Monday 9 Nov morning: last close is Muhurat Sunday 8 Nov, not Friday 6 Nov.
    assert last_completed_session_date(datetime(2026, 11, 9, 7, 30, tzinfo=_IST)) == date(2026, 11, 8)
    # After Muhurat cash close, that session is the completed one.
    assert last_completed_session_date(datetime(2026, 11, 8, 15, 40, tzinfo=_IST)) == date(2026, 11, 8)


def test_closing_print_keeps_the_stored_previous_close(tmp_path, monkeypatch):
    monkeypatch.setattr("data.market_snapshot.DB_PATH", tmp_path / "snap.db")
    save_snapshot(
        symbol="NIFTY",
        spot=22753.2,
        prev_close=22600.0,
        as_of="2026-10-26T09:00:00+00:00",
        source="dhan-verified",
    )
    save_snapshot(
        symbol="NIFTY",
        spot=22753.2,
        prev_close=22753.2,
        as_of="2026-10-26T10:09:00+00:00",
        source="dhan-verified",
    )
    snap = get_snapshot("NIFTY")
    assert snap["prev_close"] == 22600.0
    assert snap["spot"] == 22753.2


def test_near_spot_previous_close_does_not_replace_the_prior_session(tmp_path, monkeypatch):
    """2 Nov Sensex: 75,703.06 is ten points from the 75,692.78 spot, not Friday's 74,459.53."""
    monkeypatch.setattr("data.market_snapshot.DB_PATH", tmp_path / "snap.db")
    save_snapshot(
        symbol="SENSEX",
        spot=74459.53,
        prev_close=74459.53,
        as_of="2026-10-30T10:07:30+00:00",
        source="dhan-verified",
    )
    save_snapshot(
        symbol="SENSEX",
        spot=75692.78,
        prev_close=74459.53,
        open_px=75178.24,
        as_of="2026-11-02T04:00:00+00:00",
        source="ws-tick",
    )
    save_snapshot(
        symbol="SENSEX",
        spot=75692.78,
        prev_close=75703.06,
        open_px=75178.24,
        as_of="2026-11-02T10:09:45+00:00",
        source="session-close",
    )
    snap = get_snapshot("SENSEX")
    assert snap["prev_close"] == 74459.53
    assert snap["spot"] == 75692.78
    assert snap["open"] == 75178.24


def test_first_copy_of_spot_is_not_stored_as_the_prior_close(tmp_path, monkeypatch):
    """16 Nov Sensex stored 82,104.79 as both the close and the previous close."""
    monkeypatch.setattr("data.market_snapshot.DB_PATH", tmp_path / "snap.db")
    save_snapshot(
        symbol="SENSEX",
        spot=82104.79,
        prev_close=82104.79,
        as_of="2026-11-16T10:10:20+00:00",
        source="session-close",
    )
    snap = get_snapshot("SENSEX")
    assert snap["spot"] == 82104.79
    assert snap["prev_close"] is None
    save_snapshot(
        symbol="SENSEX",
        spot=82104.79,
        prev_close=81592.45,
        as_of="2026-11-16T10:12:00+00:00",
        source="auction",
    )
    assert get_snapshot("SENSEX")["prev_close"] == 81592.45


def test_close_snapshot_names_the_session_wall_pair(tmp_path):
    """The day lived on 25,300 / 25,200. The last chain was the wide Dhan pair."""
    from data.market_snapshot import walls_for_close

    day = tmp_path / "timeseries" / "NIFTY"
    day.mkdir(parents=True)
    path = day / "2026-11-16.csv"
    rows = ["timestamp_utc,call_wall,put_wall,source"]
    rows += ["t,25300,25200,nse (Dhan fallback)"] * 41
    rows += ["t,25500,25000,dhan"] * 12
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")
    call_wall, put_wall, source = walls_for_close(
        "NIFTY", "2026-11-16", 25500, 25000, "dhan", root=tmp_path,
    )
    assert (call_wall, put_wall) == (25300.0, 25200.0)
    assert source == "session-close:nse-fallback"
    shared_call, shared_put, shared_source = walls_for_close(
        "BANKNIFTY", "2026-11-16", 61000, 61000, "dhan", root=tmp_path,
    )
    assert (shared_call, shared_put) == (61000, 61000)
    assert shared_source == "session-close:dhan:shared-gamma"


def test_equal_walls_are_one_shared_strike(tmp_path, monkeypatch):
    monkeypatch.setattr("data.market_snapshot.DB_PATH", tmp_path / "snap.db")
    save_snapshot(
        symbol="BANKNIFTY",
        spot=61575.9,
        call_wall=61000,
        put_wall=61000,
        as_of="2026-11-16T10:10:20+00:00",
        source="session-close:dhan:shared-gamma",
    )
    snap = get_snapshot("BANKNIFTY")
    assert snap["shared_gamma_strike"] == 61000
    assert snap["wall_note"] == "shared gamma strike"


def test_save_snapshot_does_not_invent_walls(tmp_path, monkeypatch):
    monkeypatch.setattr("data.market_snapshot.DB_PATH", tmp_path / "walls.db")
    save_snapshot(
        symbol="NIFTY",
        spot=23000.0,
        as_of="2026-10-29T10:00:00+00:00",
        source="ws-tick",
    )
    row = get_snapshot("NIFTY")
    assert row["spot"] == 23000.0
    assert row["call_wall"] is None
    assert row["put_wall"] is None


def test_october_21_snapshot_is_older_than_the_october_26_book():
    book = datetime(2026, 10, 26, 10, 10, 20, tzinfo=timezone.utc)
    assert snapshot_is_older_than({"as_of": "2026-10-21T04:57:04+00:00"}, book)
    assert not snapshot_is_older_than({"as_of": "2026-10-26T10:10:20+00:00"}, book)


def _save_nifty(spot, prev_close, as_of):
    save_snapshot(
        symbol="NIFTY",
        spot=spot,
        prev_close=prev_close,
        as_of=as_of,
        source="lkgs-store",
    )


def test_stale_local_snapshot_adopts_the_sibling_session(tmp_path, monkeypatch):
    local = tmp_path / "local"
    sibling = tmp_path / "sibling"
    local.mkdir()
    sibling.mkdir()
    monkeypatch.setattr("data.market_snapshot.candidate_journals", lambda: [local, sibling])
    monkeypatch.setattr("data.market_snapshot.DB_PATH", local / "market_snapshot.db")
    _save_nifty(22950.45, 22888.95, "2026-10-21T04:57:04+00:00")
    monkeypatch.setattr("data.market_snapshot.DB_PATH", sibling / "market_snapshot.db")
    _save_nifty(22753.2, 22600.0, "2026-10-26T10:10:20+00:00")
    monkeypatch.setattr("data.market_snapshot.DB_PATH", local / "market_snapshot.db")

    row = resolve_offmarket_snapshot("NIFTY", now=datetime(2026, 10, 27, 0, 19, tzinfo=_IST))
    assert row["spot"] == 22753.2
    assert row["prev_close"] == 22600.0
    assert row["stale_session"] is False
    assert row["adopted_from"] == "sibling"
    assert row["expected_session"] == "2026-10-26"


def test_current_local_snapshot_is_kept(tmp_path, monkeypatch):
    local = tmp_path / "local"
    sibling = tmp_path / "sibling"
    local.mkdir()
    sibling.mkdir()
    monkeypatch.setattr("data.market_snapshot.candidate_journals", lambda: [local, sibling])
    monkeypatch.setattr("data.market_snapshot.DB_PATH", sibling / "market_snapshot.db")
    _save_nifty(22950.45, 22888.95, "2026-10-26T10:20:00+00:00")
    monkeypatch.setattr("data.market_snapshot.DB_PATH", local / "market_snapshot.db")
    _save_nifty(22753.2, 22600.0, "2026-10-26T10:10:20+00:00")

    row = resolve_offmarket_snapshot("NIFTY", now=datetime(2026, 10, 27, 0, 19, tzinfo=_IST))
    assert row["spot"] == 22753.2
    assert row["stale_session"] is False
    assert "adopted_from" not in row


def test_snapshot_older_than_the_last_session_is_marked_stale(tmp_path, monkeypatch):
    local = tmp_path / "local"
    sibling = tmp_path / "sibling"
    local.mkdir()
    sibling.mkdir()
    monkeypatch.setattr("data.market_snapshot.candidate_journals", lambda: [local, sibling])
    monkeypatch.setattr("data.market_snapshot.DB_PATH", local / "market_snapshot.db")
    _save_nifty(22000.0, 21900.0, "2026-10-19T10:00:00+00:00")
    monkeypatch.setattr("data.market_snapshot.DB_PATH", sibling / "market_snapshot.db")
    _save_nifty(22950.45, 22888.95, "2026-10-21T04:57:04+00:00")
    monkeypatch.setattr("data.market_snapshot.DB_PATH", local / "market_snapshot.db")

    row = resolve_offmarket_snapshot("NIFTY", now=datetime(2026, 10, 27, 0, 19, tzinfo=_IST))
    assert row["spot"] == 22950.45
    assert row["stale_session"] is True
    assert row["expected_session"] == "2026-10-26"
    assert row["adopted_from"] == "sibling"


class _Levels:
    def __init__(self, spot):
        self.spot = spot
        self.call_wall = 23000.0
        self.put_wall = 22700.0
        self.gamma_flip = 22800.0
        self.max_pain = 22800.0


class _Dash:
    def __init__(self, spot, fetched_at):
        self.levels = _Levels(spot)
        self.fetched_at = fetched_at
        self.india_vix = None
        self.source_note = None


def test_older_sqlite_row_does_not_replace_a_newer_book(tmp_path, monkeypatch):
    local = tmp_path / "local"
    local.mkdir()
    monkeypatch.setattr("data.market_snapshot.candidate_journals", lambda: [local])
    monkeypatch.setattr("data.market_snapshot.DB_PATH", local / "market_snapshot.db")
    monkeypatch.setattr("config.is_market_open", lambda: False)
    _save_nifty(22950.45, 22888.95, "2026-10-21T04:57:04+00:00")

    from web_server import _overlay_sqlite_kpis

    book = _Dash(22753.2, datetime(2026, 10, 26, 10, 10, 20, tzinfo=timezone.utc))
    out = _overlay_sqlite_kpis(book, "NIFTY")
    assert out.levels.spot == 22753.2
    assert out.levels.call_wall == 23000.0


def test_book_stale_skips_sub_minute_lag(tmp_path, monkeypatch):
    """Sub-minute SQLite lag must not flood book.stale (11-Nov audit noise)."""
    local = tmp_path / "local"
    local.mkdir()
    monkeypatch.setattr("data.market_snapshot.candidate_journals", lambda: [local])
    monkeypatch.setattr("data.market_snapshot.DB_PATH", local / "market_snapshot.db")
    monkeypatch.setattr("config.is_market_open", lambda: True)
    # Snapshot 30s behind the book
    book_ts = datetime(2026, 11, 11, 10, 0, 30, tzinfo=timezone.utc)
    snap_ts = "2026-11-11T10:00:00+00:00"
    _save_nifty(25100.0, 25000.0, snap_ts)

    noted: list[str] = []
    monkeypatch.setattr(
        "web_server.event",
        lambda name, **kw: noted.append(name),
    )
    from web_server import _overlay_sqlite_kpis

    book = _Dash(25100.0, book_ts)
    out = _overlay_sqlite_kpis(book, "NIFTY")
    assert out.levels.spot == 25100.0
    assert "book.stale" not in noted


def test_book_stale_emits_when_lag_is_material(tmp_path, monkeypatch):
    local = tmp_path / "local"
    local.mkdir()
    monkeypatch.setattr("data.market_snapshot.candidate_journals", lambda: [local])
    monkeypatch.setattr("data.market_snapshot.DB_PATH", local / "market_snapshot.db")
    monkeypatch.setattr("config.is_market_open", lambda: True)
    book_ts = datetime(2026, 11, 11, 10, 5, 0, tzinfo=timezone.utc)
    _save_nifty(25100.0, 25000.0, "2026-11-11T10:00:00+00:00")  # 5 min lag

    noted: list[dict] = []
    monkeypatch.setattr(
        "web_server.event",
        lambda name, **kw: noted.append({"name": name, **kw}),
    )
    from web_server import _overlay_sqlite_kpis

    book = _Dash(25100.0, book_ts)
    _overlay_sqlite_kpis(book, "NIFTY")
    stale = [e for e in noted if e["name"] == "book.stale"]
    assert len(stale) == 1
    assert stale[0].get("lag_s", 0) >= 60.0


def test_format_ist_stamp_and_offmarket_clock():
    from data.market_snapshot import format_ist_stamp, offmarket_book_clock, session_date_label

    assert format_ist_stamp("2026-10-26T10:10:20.010027+00:00") == "26-10-2026 15:40:20 IST"
    assert format_ist_stamp("2026-10-26 15:40:20") == "26-10-2026 15:40:20 IST"
    assert format_ist_stamp("") == ""
    assert format_ist_stamp(None) == ""
    assert session_date_label("2026-10-26") == "26-10-2026"
    assert session_date_label("not-a-date") == ""

    now = datetime(2026, 10, 27, 6, 39, tzinfo=_IST)
    matched = offmarket_book_clock({"as_of": "2026-10-26T10:10:20+00:00", "spot": 22753.2}, now)
    assert matched["matches_last_session"] is True
    assert matched["stamp"] == "26-10-2026 15:40:20 IST"
    older = offmarket_book_clock({"as_of": "2026-10-21T10:27:04+05:30", "spot": 22600.0}, now)
    assert older["matches_last_session"] is False
    assert older["expected_session"].isoformat() == "2026-10-26"
    blank = offmarket_book_clock({"spot": 22753.2, "as_of": ""}, now)
    assert blank["matches_last_session"] is False
    assert blank["stamp"] == ""


def test_offhours_save_refuses_future_session_stamp(tmp_path, monkeypatch):
    """A 06:30 sync must not restamp yesterday's sealed book as today."""
    monkeypatch.setattr("data.market_snapshot.DB_PATH", tmp_path / "seal.db")
    monkeypatch.setattr("config.is_market_open", lambda *a, **k: False)
    monkeypatch.setattr(
        "data.market_snapshot.last_completed_session_date",
        lambda now=None: date(2026, 11, 4),
    )
    save_snapshot(
        symbol="NIFTY",
        spot=23960.6,
        prev_close=23810.85,
        call_wall=24000.0,
        put_wall=23600.0,
        gamma_flip=23664.0,
        net_gex=9.5e10,
        as_of="2026-11-04T10:10:20+00:00",
        source="session-close",
    )
    save_snapshot(
        symbol="NIFTY",
        spot=24344.2,
        call_wall=24500.0,
        put_wall=24300.0,
        gamma_flip=24006.0,
        net_gex=2.2e11,
        as_of="2026-11-05T01:00:05+00:00",
        source="lkgs-store",
    )
    snap = get_snapshot("NIFTY")
    assert snap["as_of"] == "2026-11-04T10:10:20+00:00"
    assert snap["spot"] == 23960.6
    assert snap["call_wall"] == 24000.0
    assert snap["put_wall"] == 23600.0


def test_lkgs_store_skips_sqlite_when_market_closed(tmp_path, monkeypatch):
    monkeypatch.setattr("data.market_snapshot.DB_PATH", tmp_path / "lkgs.db")
    monkeypatch.setattr("config.is_market_open", lambda *a, **k: False)
    save_snapshot(
        symbol="NIFTY",
        spot=23960.6,
        call_wall=24000.0,
        put_wall=23600.0,
        as_of="2026-11-04T10:10:20+00:00",
        source="session-close",
    )

    class _Lv:
        spot = 24344.2
        call_wall = 24500.0
        put_wall = 24300.0
        flip = 24006.0
        gamma_flip = 24006.0
        max_pain = 24100.0
        total_net_gex = 1.0
        vix = None

    class _Dash:
        levels = _Lv()
        source = "dhan-live"

    from resilience.lkgs import LKGSManager

    mgr = LKGSManager()
    mgr.store("NIFTY", _Dash(), fetched_at=datetime(2026, 11, 5, 1, 0, 5, tzinfo=timezone.utc))
    snap = get_snapshot("NIFTY")
    assert snap["spot"] == 23960.6
    assert snap["call_wall"] == 24000.0
    assert snap["as_of"] == "2026-11-04T10:10:20+00:00"
    assert mgr._registry["NIFTY"].data.levels.spot == 24344.2


def test_new_session_takes_the_stored_close_as_previous_close(tmp_path, monkeypatch):
    """26 Nov Sensex: ticks carry no previous close, so prev_close stayed NULL all day."""
    monkeypatch.setattr("data.market_snapshot.DB_PATH", tmp_path / "snap.db")
    save_snapshot(symbol="SENSEX", spot=83950.4, as_of="2026-11-25T10:09:50+00:00", source="session-close:dhan")
    # The tick packet's previous close falls back to the live price: rejected as a copy.
    save_snapshot(symbol="SENSEX", spot=84020.1, prev_close=84020.1,
                  as_of="2026-11-26T03:46:00+00:00", source="ws-tick")
    assert get_snapshot("SENSEX")["prev_close"] == 83950.4
    save_snapshot(symbol="SENSEX", spot=84328.59, as_of="2026-11-26T10:09:50+00:00", source="session-close:dhan")
    assert get_snapshot("SENSEX")["prev_close"] == 83950.4


def test_a_real_fed_previous_close_wins_over_the_stored_spot(tmp_path, monkeypatch):
    monkeypatch.setattr("data.market_snapshot.DB_PATH", tmp_path / "snap.db")
    save_snapshot(symbol="NIFTY", spot=25800.0, as_of="2026-11-25T10:00:00+00:00", source="ws-tick")
    save_snapshot(symbol="NIFTY", spot=25850.0, prev_close=25819.25,
                  as_of="2026-11-26T03:46:00+00:00", source="ws-tick")
    assert get_snapshot("NIFTY")["prev_close"] == 25819.25


def test_auction_prev_close_overrides_divergent_ws_feed(tmp_path, monkeypatch):
    """3-Dec Sensex: WS wrote 83,548 while discovery had 83,630.69 — auction wins."""
    import sqlite3

    db = tmp_path / "snap.db"
    monkeypatch.setattr("data.market_snapshot.DB_PATH", db)
    init_db()
    with sqlite3.connect(str(db)) as con:
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS market_auctions_history (
                trade_date TEXT NOT NULL,
                symbol TEXT NOT NULL,
                prev_close REAL,
                PRIMARY KEY (trade_date, symbol)
            )
            """
        )
        con.execute(
            "INSERT INTO market_auctions_history (trade_date, symbol, prev_close) VALUES (?,?,?)",
            ("2026-12-03", "SENSEX", 83630.69),
        )
        con.commit()
    save_snapshot(
        symbol="SENSEX",
        spot=84133.8,
        prev_close=83548.20,
        as_of="2026-12-03T03:45:00+00:00",
        source="ws-tick",
    )
    assert get_snapshot("SENSEX")["prev_close"] == 83630.69


def test_expired_near_book_stores_no_flip_and_no_gex(tmp_path, monkeypatch):
    """26 Nov 15:40 Sensex stored flip = spot (84,328.59) and net GEX 0 as if they were levels."""
    monkeypatch.setattr("data.market_snapshot.DB_PATH", tmp_path / "snap.db")
    save_snapshot(symbol="SENSEX", spot=84328.59, gamma_flip=84328.59, net_gex=0.0, call_wall=84500.0,
                  put_wall=84000.0, as_of="2026-11-26T10:09:50+00:00", source="session-close:dhan",
                  near_book_expired=True)
    snap = get_snapshot("SENSEX")
    assert snap["gamma_flip"] is None and snap["net_gex"] is None
    assert snap["source"] == "session-close:dhan:near-book-expired"
    assert snap["call_wall"] == 84500.0


def test_an_older_session_never_overwrites_a_newer_row(tmp_path, monkeypatch):
    """27-Nov: a leaked 27-Oct book (NIFTY 24,500) replaced the 26-Nov row and dropped prev close."""
    monkeypatch.setattr("data.market_snapshot.DB_PATH", tmp_path / "snap.db")
    monkeypatch.setattr("config.is_market_open", lambda *a, **k: True)
    save_snapshot(symbol="NIFTY", spot=26010.5, prev_close=25930.0,
                  as_of="2026-11-26T10:09:50+00:00", source="session-close:dhan")
    save_snapshot(symbol="NIFTY", spot=24500.0, as_of="2026-10-27T01:00:00+00:00",
                  source="session-close:dhan")
    snap = get_snapshot("NIFTY")
    assert snap["spot"] == 26010.5
    assert snap["prev_close"] == 25930.0
