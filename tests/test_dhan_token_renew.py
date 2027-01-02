"""Tests for Dhan access token renewal (GET /v2/RenewToken) and auto-renewal."""

from __future__ import annotations

import asyncio
import base64
import inspect
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import pytest
import requests

import data.dhan as dhan_mod
import data.dhan_renew as renew

IST = timezone(timedelta(hours=5, minutes=30))
IN_SESSION = datetime(2026, 12, 30, 11, 0, tzinfo=IST)    # Wednesday
OFF_SESSION = datetime(2026, 12, 30, 18, 0, tzinfo=IST)


def _make_jwt(hours_from_now: float, client: str = "1000000001") -> str:
    exp = int((datetime.now(timezone.utc) + timedelta(hours=hours_from_now)).timestamp())
    header = base64.urlsafe_b64encode(json.dumps({"alg": "HS512", "typ": "JWT"}).encode()).rstrip(b"=").decode()
    claims = {"iss": "dhan", "exp": exp, "dhanClientId": client}
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()
    return f"{header}.{payload}.sig"


class _Resp:
    def __init__(self, body, status=200):
        self._body, self.status_code = body, status

    def json(self):
        return self._body


def _use(monkeypatch, root: Path) -> Path:
    (root / "data").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(dhan_mod, "ROOT", root)
    monkeypatch.setattr(dhan_mod, "TOKEN_FILE", root / "data" / ".dhan_token")
    return root


def _hold(monkeypatch, token: str) -> str:
    dhan_mod.TOKEN_FILE.write_text(token, encoding="utf-8")
    monkeypatch.setenv("DHAN_ACCESS_TOKEN", token)
    return token


def _current() -> str:
    return dhan_mod._secret("DHAN_ACCESS_TOKEN", ".dhan_token")


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    import config
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "home"))
    monkeypatch.setattr(config, "DHAN_ACCESS_TOKEN", None, raising=False)
    monkeypatch.delenv("CUBERA_PROD_DIR", raising=False)
    monkeypatch.delenv("DHAN_AUTO_RENEW_HOURS", raising=False)
    monkeypatch.delenv("DHAN_ACCESS_TOKEN", raising=False)
    monkeypatch.setenv("DHAN_CLIENT_ID", "1000000001")
    monkeypatch.setattr(renew, "_seen_token", None)
    monkeypatch.setattr(dhan_mod, "after_token_refresh", mock.Mock(return_value={}))
    _use(monkeypatch, tmp_path / "cubera-gex-cockpit")
    yield tmp_path
    os.environ.pop("DHAN_ACCESS_TOKEN", None)


@pytest.fixture
def prod(_isolate):
    (tmp := _isolate / "cubera-gex-cockpit-prod" / "data").mkdir(parents=True)
    return tmp


@pytest.mark.parametrize("shape", [
    lambda t: {"accessToken": t, "expiryTime": "2027-01-01T09:00:00.000"},
    lambda t: {"token": t},
    lambda t: {"data": {"accessToken": t}},
])
def test_renew_accepts_known_response_shapes(monkeypatch, shape):
    old, new = _hold(monkeypatch, _make_jwt(2)), _make_jwt(24)
    with mock.patch("requests.get", return_value=_Resp(shape(new))) as get:
        res = renew.renew_token()
    assert get.call_args.args[0] == "https://api.dhan.co/v2/RenewToken"
    assert get.call_args.kwargs["headers"]["access-token"] == old
    assert get.call_args.kwargs["headers"]["dhanClientId"] == "1000000001"
    assert res["status"] == "renewed" and res["hours_left"] > 23
    assert _current() == new
    assert dhan_mod.TOKEN_FILE.stat().st_mode & 0o077 == 0
    assert new not in json.dumps(res) + renew._file(renew.STATE_FILE).read_text()


def test_renew_rejects_missing_and_expired(monkeypatch):
    with pytest.raises(RuntimeError, match="No Dhan access token"):
        renew.renew_token()
    _hold(monkeypatch, _make_jwt(-1))
    with pytest.raises(RuntimeError, match="already expired"):
        renew.renew_token()


@pytest.mark.parametrize("resp,match", [
    (_Resp({"errorMessage": "Invalid token"}, 401), "HTTP 401.*Invalid token"),
    (_Resp({"mystery": "x"}), "fields: mystery"),
    (_Resp({"token": "not-a-jwt"}), "unreadable"),
    (_Resp({"token": _make_jwt(24, client="999")}), "different client"),
])
def test_bad_responses_keep_old_token_and_show_on_card(monkeypatch, resp, match):
    old = _hold(monkeypatch, _make_jwt(2))
    renew.set_auto_renew_mode(True)
    with mock.patch("requests.get", return_value=resp):
        res = renew.maybe_auto_renew_token(OFF_SESSION)
    assert res["status"] == "error"
    assert __import__("re").search(match, res["error"])
    assert _current() == old
    card = renew.public_status()
    assert card["auto_renew_error"] and "Renewal failed" in card["auto_renew_note"]
    _hold(monkeypatch, _make_jwt(24))  # a fresh paste clears the error
    assert not renew.public_status()["auto_renew_error"]


def test_error_text_never_leaks_token(monkeypatch):
    old = _hold(monkeypatch, _make_jwt(2))
    with mock.patch("requests.get", return_value=_Resp({"errorMessage": f"bad {old}"}, 400)):
        with pytest.raises(RuntimeError) as err:
            renew.renew_token()
    assert old not in str(err.value)


def test_toggle_defaults_off_and_blocks_calls(monkeypatch):
    _hold(monkeypatch, _make_jwt(1))
    assert renew.get_auto_renew_mode() is False
    with mock.patch("requests.get") as get:
        assert renew.maybe_auto_renew_token(OFF_SESSION)["reason"] == "disabled"
    get.assert_not_called()


@pytest.mark.parametrize("hours,when,due", [
    (13, OFF_SESSION, False),
    (11, OFF_SESSION, True),
    (11, IN_SESSION, False),
    (5, IN_SESSION, False),
    (3, IN_SESSION, True),
])
def test_schedule(monkeypatch, hours, when, due):
    _hold(monkeypatch, _make_jwt(hours))
    renew.set_auto_renew_mode(True)
    with mock.patch("requests.get", return_value=_Resp({"token": _make_jwt(24)})):
        res = renew.maybe_auto_renew_token(when)
    assert (res["status"] == "renewed") is due


def test_retry_uses_wall_clock(monkeypatch):
    _hold(monkeypatch, _make_jwt(2))
    renew.set_auto_renew_mode(True)
    with mock.patch("requests.get", side_effect=requests.ConnectionError("down")) as get:
        assert renew.maybe_auto_renew_token(OFF_SESSION)["status"] == "error"
        assert renew.maybe_auto_renew_token(OFF_SESSION)["reason"] == "cooldown"
        later = renew.time.time() + renew.RETRY_SECONDS + 1
        with mock.patch.object(renew.time, "time", return_value=later):
            assert renew.maybe_auto_renew_token(OFF_SESSION)["status"] == "error"
    assert get.call_count == 2


def test_dev_follows_prod_and_never_renews(monkeypatch, prod):
    _hold(monkeypatch, _make_jwt(2))
    new = _make_jwt(24)
    (prod / ".dhan_token").write_text(new)
    with mock.patch("requests.get") as get:
        with pytest.raises(RuntimeError, match="Only the production"):
            renew.renew_token()
        assert renew.maybe_auto_renew_token(OFF_SESSION)["reason"] == "disabled"
        renew.set_auto_renew_mode(True)
        assert (prod / renew.MODE_FILE).read_text() == "1"
        assert renew.maybe_auto_renew_token(OFF_SESSION)["status"] == "synced"
        assert renew.maybe_auto_renew_token(OFF_SESSION)["reason"] == "in_sync"
    get.assert_not_called()
    assert _current() == new
    assert renew.public_status()["auto_renew_role"] == "follower"
    assert "promoted" in renew.public_status()["auto_renew_note"]
    (prod / "dhan_renew.py").write_text("")
    assert "Production renews" in renew.public_status()["auto_renew_note"]


def test_dev_keeps_newer_or_other_client_token(monkeypatch, prod):
    mine = _hold(monkeypatch, _make_jwt(20))
    (prod / ".dhan_token").write_text(_make_jwt(10))
    assert renew.sync_from_prod()["reason"] == "local_token_newer"
    (prod / ".dhan_token").write_text(_make_jwt(24, client="999"))
    assert renew.sync_from_prod()["reason"] == "different_client"
    assert _current() == mine


def test_prod_checkout_is_owner(monkeypatch, prod):
    _use(monkeypatch, prod.parent)
    assert not renew.is_follower()


def test_other_process_adopts_newer_file_token(monkeypatch):
    _hold(monkeypatch, _make_jwt(3))
    renew.tick()
    new = _make_jwt(24)
    dhan_mod.TOKEN_FILE.write_text(new)
    renew.tick()
    assert os.environ["DHAN_ACCESS_TOKEN"] == new
    dhan_mod.after_token_refresh.assert_called_once()


def test_checker_starts_with_broker_lanes():
    import web_server
    assert '"dhan.renew"' in inspect.getsource(web_server.boot_broker_ingest_lanes)
    src = (Path(web_server.__file__).parent / "scripts" / "run_ingest.py").read_text()
    assert "boot_broker_ingest_lanes()" in src


def test_toggle_round_trips_through_status_endpoint(monkeypatch):
    from fastapi import HTTPException

    import web_server
    _hold(monkeypatch, _make_jwt(20))

    def card():
        return asyncio.run(web_server.get_status(symbol="NIFTY"))["dhan_token"]

    assert card()["auto_renew"] is False
    assert web_server.set_dhan_auto_renew({"enabled": True})["enabled"] is True
    assert web_server.get_dhan_auto_renew() == {"enabled": True}
    assert card()["auto_renew"] is True
    assert card()["auto_renew_note"]
    web_server.set_dhan_auto_renew({"enabled": False})
    assert card()["auto_renew"] is False
    with pytest.raises(HTTPException) as bad:
        web_server.set_dhan_auto_renew({"enabled": "yes"})
    assert bad.value.status_code == 400
