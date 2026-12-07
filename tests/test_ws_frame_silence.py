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
