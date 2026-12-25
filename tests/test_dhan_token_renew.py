"""Tests for Dhan access token renewal (GET /v2/RenewToken) and auto-renewal."""

from __future__ import annotations

import base64
import json
import time
from datetime import datetime, timedelta, timezone
from unittest import mock

import pytest

import data.dhan as dhan_mod


def _make_jwt(hours_from_now: float) -> str:
    exp = int((datetime.now(timezone.utc) + timedelta(hours=hours_from_now)).timestamp())
    header = base64.urlsafe_b64encode(json.dumps({"alg": "HS512", "typ": "JWT"}).encode()).rstrip(b"=").decode()
    payload = base64.urlsafe_b64encode(json.dumps({"iss": "dhan", "exp": exp}).encode()).rstrip(b"=").decode()
    return f"{header}.{payload}.sig"


@pytest.fixture(autouse=True)
def _isolate_token_state(monkeypatch, tmp_path):
    monkeypatch.setattr(dhan_mod, "TOKEN_FILE", tmp_path / ".dhan_token")
    monkeypatch.setattr(dhan_mod, "ROOT", tmp_path)
    monkeypatch.setattr(dhan_mod, "AUTO_RENEW_FILE", tmp_path / ".dhan_auto_renew")
    monkeypatch.setattr(dhan_mod, "_LAST_RENEW_ATTEMPT_TS", 0.0)
    monkeypatch.setattr(dhan_mod, "after_token_refresh", lambda: {"ws_reconnect": True, "error": None})
    monkeypatch.delenv("DHAN_ACCESS_TOKEN", raising=False)
    monkeypatch.delenv("DHAN_CLIENT_ID", raising=False)


def test_auto_renew_mode_defaults_off_and_persists():
    assert dhan_mod.get_auto_renew_mode() is False
    assert dhan_mod.set_auto_renew_mode(True) is True
    assert dhan_mod.get_auto_renew_mode() is True
    assert dhan_mod.AUTO_RENEW_FILE.read_text(encoding="utf-8") == "1"
    dhan_mod.set_auto_renew_mode(False)
    assert dhan_mod.get_auto_renew_mode() is False


def test_auto_renew_toggle_endpoint():
    from fastapi import HTTPException

    from web_server import get_dhan_auto_renew, set_dhan_auto_renew

    assert get_dhan_auto_renew() == {"enabled": False}
    assert set_dhan_auto_renew({"enabled": True})["enabled"] is True
    assert get_dhan_auto_renew() == {"enabled": True}
    assert set_dhan_auto_renew({"enabled": False})["enabled"] is False
    with pytest.raises(HTTPException) as bad:
        set_dhan_auto_renew({"enabled": "yes"})
    assert bad.value.status_code == 400


def test_maybe_auto_renew_never_calls_dhan_when_toggle_off(monkeypatch):
    monkeypatch.setenv("DHAN_ACCESS_TOKEN", _make_jwt(1.0))
    monkeypatch.setenv("DHAN_CLIENT_ID", "1000000001")
    with mock.patch("requests.get") as get:
        res = dhan_mod.maybe_auto_renew_token(threshold_hours=4.0)
    assert res == {"status": "skipped", "reason": "disabled"}
    get.assert_not_called()


def test_renew_token_success(monkeypatch):
    old_tok = _make_jwt(2.0)
    new_tok = _make_jwt(24.0)
    monkeypatch.setenv("DHAN_ACCESS_TOKEN", old_tok)
    monkeypatch.setenv("DHAN_CLIENT_ID", "1000000001")

    captured = {}

    class _Resp:
        status_code = 200

        def json(self):
            return {
                "dhanClientId": "1000000001",
                "accessToken": new_tok,
                "expiryTime": "2026-12-26T19:00:00.000",
            }

    def _fake_get(url, headers=None, timeout=None):
        captured["url"] = url
        captured["headers"] = headers
        captured["timeout"] = timeout
        return _Resp()

    with mock.patch("requests.get", side_effect=_fake_get):
        res = dhan_mod.renew_token()

    assert captured["url"] == "https://api.dhan.co/v2/RenewToken"
    assert captured["headers"]["access-token"] == old_tok
    assert captured["headers"]["dhanClientId"] == "1000000001"
    assert res["status"] == "renewed"
    assert res["expiry_time"] == "2026-12-26T19:00:00.000"
    assert res["hours_left"] > 23.0
    # Never leak the token in the return value
    assert new_tok not in json.dumps(res)
    # Persisted to file and env
    assert dhan_mod.TOKEN_FILE.read_text(encoding="utf-8") == new_tok
    assert dhan_mod._secret("DHAN_ACCESS_TOKEN", ".dhan_token") == new_tok


def test_renew_token_rejects_expired_and_missing(monkeypatch):
    with pytest.raises(RuntimeError, match="No Dhan access token"):
        dhan_mod.renew_token()

    monkeypatch.setenv("DHAN_ACCESS_TOKEN", _make_jwt(-1.0))
    monkeypatch.setenv("DHAN_CLIENT_ID", "1000000001")
    with pytest.raises(RuntimeError, match="already expired"):
        dhan_mod.renew_token()

    monkeypatch.setenv("DHAN_ACCESS_TOKEN", _make_jwt(2.0))
    monkeypatch.delenv("DHAN_CLIENT_ID", raising=False)
    with pytest.raises(RuntimeError, match="DHAN_CLIENT_ID"):
        dhan_mod.renew_token()


def test_renew_token_raises_on_http_error(monkeypatch):
    monkeypatch.setenv("DHAN_ACCESS_TOKEN", _make_jwt(2.0))
    monkeypatch.setenv("DHAN_CLIENT_ID", "1000000001")

    class _ErrResp:
        status_code = 401
        text = "Unauthorized"

        def json(self):
            return {"errorMessage": "Invalid token"}

    with mock.patch("requests.get", return_value=_ErrResp()):
        with pytest.raises(RuntimeError, match="HTTP 401.*Invalid token"):
            dhan_mod.renew_token()


def test_maybe_auto_renew_skips_above_threshold(monkeypatch):
    dhan_mod.set_auto_renew_mode(True)
    monkeypatch.setenv("DHAN_ACCESS_TOKEN", _make_jwt(10.0))
    monkeypatch.setenv("DHAN_CLIENT_ID", "1000000001")

    res = dhan_mod.maybe_auto_renew_token(threshold_hours=4.0)
    assert res["status"] == "skipped"
    assert res["reason"] == "above_threshold"


def test_maybe_auto_renew_triggers_and_respects_cooldown(monkeypatch):
    dhan_mod.set_auto_renew_mode(True)
    monkeypatch.setenv("DHAN_ACCESS_TOKEN", _make_jwt(2.0))
    monkeypatch.setenv("DHAN_CLIENT_ID", "1000000001")
    new_tok = _make_jwt(24.0)

    class _OkResp:
        status_code = 200

        def json(self):
            return {"accessToken": new_tok, "expiryTime": "2026-12-26T19:00:00.000"}

    with mock.patch("requests.get", return_value=_OkResp()):
        res = dhan_mod.maybe_auto_renew_token(threshold_hours=4.0)
    assert res["status"] == "renewed"
    assert res["hours_left"] > 23.0

    # Simulate failure + cooldown
    monkeypatch.setenv("DHAN_ACCESS_TOKEN", _make_jwt(1.5))
    dhan_mod.TOKEN_FILE.write_text(_make_jwt(1.5), encoding="utf-8")
    monkeypatch.setattr(dhan_mod, "_LAST_RENEW_ATTEMPT_TS", 0.0)

    with mock.patch("requests.get", side_effect=RuntimeError("network down")):
        err = dhan_mod.maybe_auto_renew_token(threshold_hours=4.0, cooldown_seconds=600.0)
        assert err["status"] == "error"
        # Immediate second call should hit cooldown without calling requests.get
        skipped = dhan_mod.maybe_auto_renew_token(threshold_hours=4.0, cooldown_seconds=600.0)
        assert skipped["status"] == "skipped"
        assert skipped["reason"] == "cooldown"
