"""Opt-in renewal of the Dhan access token through GET /v2/RenewToken.

Docs: https://docs.dhanhq.co/api/v2/authentication/renew-token
Renewal revokes the old token, so exactly one checkout renews: the production
worktree (``../cubera-gex-cockpit-prod`` or ``CUBERA_PROD_DIR``). Any other
checkout beside it follows: it never calls RenewToken and copies production's
newer token. A checkout with no production sibling renews for itself.

The on/off switch and the last result live in the renewing checkout, so the
dev and production cards show and control the same setting. Neither file, nor
any log line or return value here, contains the token.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from data import dhan

log = logging.getLogger(__name__)

_IST = timezone(timedelta(hours=5, minutes=30))
PROD_DIRNAME = "cubera-gex-cockpit-prod"
MODE_FILE = ".dhan_auto_renew"
STATE_FILE = ".dhan_renew_state.json"
LOCK_FILE = ".dhan_renew.lock"

# Outside the session, renew with half the 24h life left. That leaves a wide
# margin for a sleeping Mac and keeps the hard limit out of the next session.
OFF_SESSION_HOURS = 12.0
# Inside this limit renew at any time, even mid-session.
HARD_LIMIT_HOURS = 4.0
RETRY_SECONDS = 300.0
CHECK_INTERVAL_S = 60.0
_TOKEN_KEYS = ("accessToken", "token", "access_token")
_JWT_RE = re.compile(r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")

_lock = threading.Lock()
_thread: threading.Thread | None = None
_stop = threading.Event()
_seen_token: str | None = None


def _hard_limit() -> float:
    raw = os.environ.get("DHAN_AUTO_RENEW_HOURS", "").strip()
    if not raw:
        return HARD_LIMIT_HOURS
    try:
        return float(raw)
    except ValueError:
        log.warning("Ignoring invalid DHAN_AUTO_RENEW_HOURS=%r", raw)
        return HARD_LIMIT_HOURS


def _owner_root() -> Path:
    """Checkout that is allowed to call RenewToken."""
    root = Path(dhan.ROOT).resolve()
    prod = Path(os.environ.get("CUBERA_PROD_DIR") or root.parent / PROD_DIRNAME).expanduser().resolve()
    if prod != root and (prod / "data").is_dir():
        return prod
    return root


def is_follower() -> bool:
    return _owner_root() != Path(dhan.ROOT).resolve()


def _file(name: str) -> Path:
    return _owner_root() / "data" / name


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def get_auto_renew_mode() -> bool:
    """True only when the user switched auto-renew on from a token card."""
    return _read(_file(MODE_FILE)) == "1"


def set_auto_renew_mode(enabled: bool) -> bool:
    dhan._atomic_write(_file(MODE_FILE), "1" if enabled else "0", 0o644)
    log.info("Dhan token auto-renew mode set to %s", "ON" if enabled else "OFF")
    return bool(enabled)


def _load_state() -> dict:
    try:
        state = json.loads(_read(_file(STATE_FILE)) or "{}")
    except ValueError:
        return {}
    return state if isinstance(state, dict) else {}


def _save_state(**fields) -> None:
    state = {**_load_state(), **fields}
    try:
        dhan._atomic_write(_file(STATE_FILE), json.dumps(state), 0o644)
    except OSError as exc:
        log.warning("Could not save Dhan renewal state: %s", exc)


def _clean(text, *secrets: str) -> str:
    out = str(text or "")
    for s in secrets:
        if s:
            out = out.replace(s, "[redacted]")
    return _JWT_RE.sub("[redacted]", out)[:200]


@contextlib.contextmanager
def _exclusive():
    """One renewal at a time across threads and across ingest/serve processes."""
    with _lock:
        path = _file(LOCK_FILE)
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a+") as fh:
            try:
                import fcntl
            except ImportError:  # Windows single-process install
                fcntl = None
            if fcntl:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            yield


def _extract_token(body) -> str:
    """Dhan documents ``accessToken``; live responses have been reported as ``token``."""
    if not isinstance(body, dict):
        return ""
    for scope in (body, body.get("data")):
        if isinstance(scope, dict):
            for key in _TOKEN_KEYS:
                val = scope.get(key)
                if isinstance(val, str) and val.strip():
                    return val.strip()
    return ""


def _client_of(token: str) -> str:
    return str(dhan._jwt_claims(token).get("dhanClientId") or "")


def _call_renew(timeout: int) -> dict:
    import requests

    token = dhan._secret("DHAN_ACCESS_TOKEN", ".dhan_token")
    if not token:
        raise RuntimeError("No Dhan access token present to renew.")
    exp = dhan._jwt_exp(token)
    if exp is None:
        raise RuntimeError("Current Dhan access token is malformed; cannot renew.")
    now = datetime.now(timezone.utc)
    if exp <= now:
        raise RuntimeError("Current Dhan access token is already expired; generate a new token from Dhan Web.")
    client_id = dhan._secret("DHAN_CLIENT_ID", ".dhan_client_id") or _client_of(token)
    if not client_id:
        raise RuntimeError("No DHAN_CLIENT_ID configured; required by Dhan RenewToken API.")

    try:
        resp = requests.get(
            f"{dhan.DHAN_BASE}/RenewToken",
            headers={"access-token": token, "dhanClientId": client_id, "Accept": "application/json"},
            timeout=timeout,
        )
    except requests.RequestException as exc:
        raise RuntimeError(f"Could not reach Dhan ({type(exc).__name__}).") from None

    try:
        body = resp.json()
    except ValueError:
        body = None
    if resp.status_code != 200:
        detail = ""
        if isinstance(body, dict):
            detail = body.get("errorMessage") or body.get("message") or body.get("remarks") or body.get("errorCode") or ""
        raise RuntimeError(f"Dhan RenewToken failed (HTTP {resp.status_code}): {_clean(detail, token) or 'no detail'}")

    new_token = _extract_token(body)
    if not new_token:
        keys = ", ".join(sorted(map(str, body))) if isinstance(body, dict) else type(body).__name__
        raise RuntimeError(f"Dhan accepted the renewal but sent no token (fields: {keys}). Paste a fresh token.")
    new_exp = dhan._jwt_exp(new_token)
    if len(new_token.split(".")) != 3 or new_exp is None or new_exp <= now:
        raise RuntimeError("Dhan returned an unreadable or expired token. Paste a fresh token.")
    old_c, new_c = _client_of(token), _client_of(new_token)
    if old_c and new_c and old_c != new_c:
        raise RuntimeError("Dhan returned a token for a different client ID. Paste a fresh token.")

    # The old token is revoked by now, so keep the new one even if it is no longer-lived.
    dhan.write_token(new_token)
    if new_exp <= exp:
        raise RuntimeError("Dhan returned a token that does not extend the expiry.")

    hours_left = (new_exp - datetime.now(timezone.utc)).total_seconds() / 3600.0
    log.info("Dhan access token renewed (hours_left=%.1f)", hours_left)
    scope = body if body.get("expiryTime") or not isinstance(body.get("data"), dict) else body["data"]
    return {
        "status": "renewed",
        "expiry_time": scope.get("expiryTime"),
        "exp": new_exp.isoformat(),
        "hours_left": hours_left,
    }


def _renew_locked(timeout: int) -> dict:
    global _seen_token
    started = time.time()
    _save_state(last_attempt=started)
    try:
        result = _call_renew(timeout)
    except Exception as exc:
        msg = _clean(exc) if isinstance(exc, (RuntimeError, ValueError)) else f"Renewal failed ({type(exc).__name__})."
        _save_state(last_status="error", last_error=msg, error_exp=dhan.token_status().get("exp"))
        log.warning("Dhan token renewal failed: %s", msg)
        raise RuntimeError(msg) from None
    _seen_token = dhan._secret("DHAN_ACCESS_TOKEN", ".dhan_token")
    _save_state(last_status="renewed", last_error="", last_success=time.time())
    return result


def renew_token(timeout: int = 15) -> dict:
    """Renew the active token now. Raises RuntimeError with a token-free message."""
    if is_follower():
        raise RuntimeError("Only the production cockpit renews the Dhan token. This checkout copies it from there.")
    with _exclusive():
        return _renew_locked(timeout)


def _in_session(now: datetime) -> bool:
    try:
        import config
        return bool(config.is_spot_ingest_open(now))
    except Exception as exc:  # noqa: BLE001 - fall back to the hard limit only
        log.warning("Session check failed, using the hard renewal limit: %s", exc)
        return True


def sync_from_prod() -> dict:
    """Follower only: adopt production's token when it is valid and newer than ours."""
    global _seen_token
    if not is_follower():
        return {"status": "skipped", "reason": "not_follower"}
    prod_data = _owner_root() / "data"
    prod_tok = _read(prod_data / ".dhan_token")
    prod_exp = dhan._jwt_exp(prod_tok) if prod_tok else None
    if prod_exp is None or prod_exp <= datetime.now(timezone.utc):
        return {"status": "skipped", "reason": "no_active_prod_token"}
    mine = dhan._secret("DHAN_ACCESS_TOKEN", ".dhan_token") or ""
    if mine == prod_tok:
        return {"status": "skipped", "reason": "in_sync"}
    my_client = (dhan._secret("DHAN_CLIENT_ID", ".dhan_client_id") or _client_of(mine) or "").strip()
    prod_client = _client_of(prod_tok) or _read(prod_data / ".dhan_client_id")
    if my_client and prod_client and my_client != prod_client:
        return {"status": "skipped", "reason": "different_client"}
    my_exp = dhan._jwt_exp(mine) if mine else None
    if my_exp is not None and my_exp >= prod_exp:
        return {"status": "skipped", "reason": "local_token_newer"}
    dhan.write_token(prod_tok)
    _seen_token = prod_tok
    log.info("Copied the newer Dhan token from production")
    return {"status": "synced", "exp": prod_exp.isoformat()}


def maybe_auto_renew_token(now: datetime | None = None) -> dict:
    """One periodic check. Does nothing unless the user turned auto-renew on."""
    if not get_auto_renew_mode():
        return {"status": "skipped", "reason": "disabled"}
    if is_follower():
        return sync_from_prod()

    now = now or datetime.now(timezone.utc)

    def _due():
        st = dhan.token_status()
        if not st.get("present") or st.get("hours_left") is None:
            return "no_active_token"
        left = float(st["hours_left"])
        hard = _hard_limit()
        if left > hard and (left > OFF_SESSION_HOURS or _in_session(now)):
            return "not_due"
        last = float(_load_state().get("last_attempt") or 0)
        # Wall clock: time.monotonic() stops while a Mac sleeps.
        if 0 <= time.time() - last < RETRY_SECONDS:
            return "cooldown"
        return ""

    reason = _due()
    if reason:
        return {"status": "skipped", "reason": reason}
    with _exclusive():
        reason = _due()
        if reason:
            return {"status": "skipped", "reason": reason}
        try:
            return _renew_locked(15)
        except RuntimeError as exc:
            return {"status": "error", "error": str(exc)}


def _fmt(ts: float) -> str:
    return datetime.fromtimestamp(ts, _IST).strftime("%d %b %H:%M")


def public_status() -> dict:
    """Token-free fields for the token card."""
    enabled = get_auto_renew_mode()
    follower = is_follower()
    state = _load_state()
    error = False
    if not enabled:
        note = ""
    else:
        parts = []
        if follower and not (_owner_root() / "data" / "dhan_renew.py").exists():
            return {
                "auto_renew": True,
                "auto_renew_role": "follower",
                "auto_renew_note": "Waiting for this fix to be promoted. Production is not renewing yet.",
                "auto_renew_error": True,
            }
        if follower:
            parts.append("Production renews; this checkout copies its token.")
            owner_tok = _read(_owner_root() / "data" / ".dhan_token")
            owner_exp = dhan._jwt_exp(owner_tok) if owner_tok else None
        else:
            raw = dhan.token_status().get("exp")
            owner_exp = datetime.fromisoformat(raw) if raw else None
        now = datetime.now(timezone.utc)
        if owner_exp is None or owner_exp <= now:
            error = True
            parts.append("No active token to renew. Paste a fresh token"
                         + (" in production." if follower else "."))
        elif state.get("last_status") == "error" and state.get("error_exp") == owner_exp.isoformat():
            error = True
            parts.append(f"Renewal failed {_fmt(float(state.get('last_attempt') or 0))}: {state.get('last_error')}")
        elif state.get("last_success"):
            parts.append(f"Last renewed {_fmt(float(state['last_success']))}.")
        else:
            parts.append(f"Renews outside market hours with {OFF_SESSION_HOURS:.0f}h left.")
        note = " ".join(parts)
    return {
        "auto_renew": enabled,
        "auto_renew_role": "follower" if follower else "owner",
        "auto_renew_note": note,
        "auto_renew_error": error,
    }


def tick() -> dict:
    global _seen_token
    current = dhan._secret("DHAN_ACCESS_TOKEN", ".dhan_token")
    if _seen_token and current and current != _seen_token:
        # Another process (e.g. serve) replaced the token; move the socket over.
        dhan.after_token_refresh()
    _seen_token = current
    return maybe_auto_renew_token()


def start_background(interval_s: float = CHECK_INTERVAL_S) -> None:
    """Start the checker in the process that owns the broker lanes."""
    global _thread
    if "pytest" in sys.modules:
        return
    if os.environ.get("COCKPIT_ROLE", "").strip().lower() in ("serve", "chaos"):
        return
    if _thread is not None and _thread.is_alive():
        return
    _stop.clear()

    def _loop() -> None:
        while not _stop.is_set():
            try:
                tick()
            except Exception:
                log.exception("Dhan auto-renew check failed")
            _stop.wait(interval_s)

    log.info("Dhan auto-renew checker started (role=%s, enabled=%s, off_session<=%.0fh, always<=%.0fh)",
             "follower" if is_follower() else "owner", get_auto_renew_mode(), OFF_SESSION_HOURS, _hard_limit())
    _thread = threading.Thread(target=_loop, name="dhan-auto-renew", daemon=True)
    _thread.start()
