"""Plan 3.3: a socket that stays open but goes silent is reconnected, in session only.

The read loop swallows its 1 s timeout, so without this a half-open socket never reconnects.
Hand check: last frame at t=100, now t=160, limit 60 -> exactly 60 s of silence -> trips.
"""

from __future__ import annotations

import inspect

import pytest

from app import ws_spot_feed as feed


def test_trips_at_the_limit_in_session():
    assert feed.frame_silence_exceeded(100.0, 160.0, session_open=True, limit_s=60.0)


def test_does_not_trip_just_under_the_limit():
    assert not feed.frame_silence_exceeded(100.0, 159.9, session_open=True, limit_s=60.0)


@pytest.mark.parametrize("silent_for", [60.0, 3600.0])
def test_never_trips_off_session(silent_for):
    assert not feed.frame_silence_exceeded(0.0, silent_for, session_open=False)


def test_default_limit_is_a_minute():
    assert feed.FRAME_SILENCE_RECONNECT_S == 60.0


def test_run_loop_wires_the_watchdog_and_counts_it():
    src = inspect.getsource(feed._run)
    assert "frame_silence_exceeded(" in src
    assert "silent_reconnects" in src
    # the frame clock is reset on every data frame, and silence is measured from the session open
    assert src.count("last_frame_mono = time.monotonic()") >= 1
    assert "open_since_mono" in src


def test_status_exposes_the_counter():
    st = feed.get_status()
    assert "silent_reconnects" in st and "last_silent_reconnect_epoch" in st
    assert "idx_silent_reconnects" in st and "last_idx_silent_reconnect_epoch" in st
    assert "last_idx_tick_epoch" in st


def test_idx_silence_trips_at_45s_in_session_and_never_off_session():
    """24-Dec: IDX_I silence must reconnect even when FNO frames keep the socket alive."""
    assert feed.IDX_SILENCE_RECONNECT_S == 45.0
    assert feed.idx_silence_exceeded(100.0, 145.0, session_open=True)
    assert not feed.idx_silence_exceeded(100.0, 144.9, session_open=True)
    assert not feed.idx_silence_exceeded(0.0, 3600.0, session_open=False)


def test_idx_silence_waits_out_the_cooldown_after_a_reconnect():
    """A dark upstream cash feed reconnects once per 5 min, not every 45 s.

    Hand check: reconnected at t=1000. The new socket stays silent: t=1045 is 45 s of silence
    but only 45 s since the reconnect, so no trip; t=1300 is 300 s since the reconnect, trip.
    """
    assert feed.IDX_SILENCE_COOLDOWN_S == 300.0
    assert not feed.idx_silence_exceeded(1000.0, 1045.0, session_open=True, last_reconnect_mono=1000.0)
    assert not feed.idx_silence_exceeded(1000.0, 1299.9, session_open=True, last_reconnect_mono=1000.0)
    assert feed.idx_silence_exceeded(1000.0, 1300.0, session_open=True, last_reconnect_mono=1000.0)
    assert feed.idx_silence_exceeded(100.0, 145.0, session_open=True, last_reconnect_mono=None)


def test_run_loop_wires_idx_silence_watchdog():
    src = inspect.getsource(feed._run)
    assert "idx_silence_exceeded(" in src
    assert "idx_silent_reconnects" in src
    assert "_LAST_IDX_MONO" in src
    assert "last_reconnect_mono=_LAST_IDX_RECONNECT_MONO" in src
    assert "_LAST_IDX_RECONNECT_MONO = now_mono" in src

