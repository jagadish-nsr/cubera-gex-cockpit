"""Provider layer: registry, settings validation, adapters, outbound scanner, guards, ledger."""
from __future__ import annotations

import subprocess
import sys
import types
from pathlib import Path

import pytest
import yaml

from app.ci_agent import guards
from app.ci_agent.llm import base, ledger, outbound, registry
from app.ci_agent.llm.base import Capabilities, NotConfigured, ProviderError, ProviderUnavailable
from app.ci_agent.llm.providers.cursor_sdk import CursorSdkProvider
from app.ci_agent.llm.providers.manual import ManualProvider
from app.ci_agent.llm.providers.ollama import OllamaProvider
from app.ci_agent.llm.settings import ConfigError, load_settings


# ---------------------------------------------------------------------------
# Registry and settings
# ---------------------------------------------------------------------------

def test_static_capabilities_match_the_adapter_classes():
    for name in ("cursor_sdk", "ollama", "manual"):
        assert registry.build(name, "m").capabilities == registry.capabilities(name)


def test_unbuilt_and_unknown_providers_raise_not_configured():
    for name in ("claude_cli", "gemini"):
        with pytest.raises(NotConfigured, match="not built"):
            registry.build(name, "m")
    with pytest.raises(NotConfigured, match="unknown provider"):
        registry.build("openai", "m")


def test_default_config_loads_and_validates(tmp_path):
    s = load_settings(local=tmp_path / "none.yaml", env={})
    assert s.roles["planner"].provider == "cursor_sdk" and s.roles["planner"].fallback == ["ollama"]
    assert s.roles["fixer"].fallback == []
    assert s.model_for("planner", "ollama") == "gemma4:12b"      # a fallback uses its own model
    assert s.model_for("planner", "cursor_sdk") == "composer-2.5"


def test_local_override_and_env_override_apply_in_order(tmp_path):
    local = tmp_path / "local.yaml"
    local.write_text(yaml.safe_dump({"roles": {"planner": {"provider": "ollama", "model": "gemma4:12b"}}}))
    s = load_settings(local=local, env={})
    assert s.roles["planner"].provider == "ollama" and s.roles["planner"].timeout_s == 600  # merged, not replaced
    s = load_settings(local=local, env={"CUBERA_CI_PLANNER_PROVIDER": "manual"}, validate_now=False)
    assert s.roles["planner"].provider == "manual"


@pytest.mark.parametrize("override,message", [
    ({"roles": {"fixer": {"fallback": ["manual"]}}}, "fallback must be empty"),
    ({"roles": {"fixer": {"provider": "ollama", "model": "x"}}}, "cannot perform this role"),
    ({"roles": {"planner": {"provider": "nonsense", "model": "x"}}}, "unknown provider"),
    ({"allow_remote": False}, "remote but allow_remote is false"),
])
def test_invalid_configuration_fails_loud(tmp_path, override, message):
    local = tmp_path / "local.yaml"
    local.write_text(yaml.safe_dump(override))
    with pytest.raises(ConfigError, match=message):
        load_settings(local=local, env={})


def test_allow_remote_false_with_local_providers_is_valid(tmp_path):
    local = tmp_path / "local.yaml"
    local.write_text(yaml.safe_dump({"allow_remote": False, "roles": {
        "planner": {"provider": "ollama", "model": "gemma4:12b", "fallback": []},
        "fixer": {"provider": "manual", "model": "operator", "fallback": []}}}))
    s = load_settings(local=local, env={})
    assert s.roles["fixer"].provider == "manual"


# ---------------------------------------------------------------------------
# Adapters
# ---------------------------------------------------------------------------

def test_manual_provider_hands_the_worktree_to_the_operator(tmp_path):
    res = ManualProvider("operator").implement("p", tmp_path)
    assert res.ok and res.awaiting_operator


def test_cursor_sdk_reports_missing_package_and_missing_key(monkeypatch):
    monkeypatch.setitem(sys.modules, "cursor_sdk", None)   # import raises ImportError
    assert "no sidecar" in CursorSdkProvider("m").healthcheck().detail
    with pytest.raises(ProviderUnavailable):
        CursorSdkProvider("m").generate("hi")


def _fake_sdk(monkeypatch, *, status="finished", raise_on_create=False):
    mod = types.ModuleType("cursor_sdk")
    calls = {}

    class CursorAgentError(Exception):
        message = "401 unauthorized"
        is_retryable = False

    class LocalAgentOptions:
        def __init__(self, cwd):
            calls["cwd"] = cwd

    class Run:
        id = "run-1"
        def wait(self):
            return types.SimpleNamespace(status=status, result="done")
        def cancel(self):
            calls["cancelled"] = True

    class Agent:
        agent_id = "agent-1"
        @classmethod
        def create(cls, **kw):
            if raise_on_create:
                raise CursorAgentError()
            calls["kw"] = kw
            return cls()
        def __enter__(self):
            return self
        def __exit__(self, *a):
            calls["closed"] = True
        def send(self, prompt):
            calls["prompt"] = prompt
            return Run()

    mod.Agent, mod.LocalAgentOptions, mod.CursorAgentError = Agent, LocalAgentOptions, CursorAgentError
    monkeypatch.setitem(sys.modules, "cursor_sdk", mod)
    monkeypatch.setenv("CURSOR_API_KEY", "cursor_testkey_not_real_0000")
    return calls


def test_cursor_sdk_runs_local_with_explicit_key_and_disposes(monkeypatch, tmp_path):
    calls = _fake_sdk(monkeypatch)
    res = CursorSdkProvider("composer-2.5").generate("plan this", cwd=tmp_path)
    assert res.text == "done" and res.external_ids == {"agent_id": "agent-1", "run_id": "run-1"}
    assert calls["kw"]["api_key"] == "cursor_testkey_not_real_0000" and calls["kw"]["model"] == "composer-2.5"
    assert calls["cwd"] == str(tmp_path) and calls["closed"] is True


def test_cursor_sdk_separates_startup_failure_from_run_failure(monkeypatch):
    _fake_sdk(monkeypatch, raise_on_create=True)
    with pytest.raises(ProviderUnavailable, match="startup failed"):
        CursorSdkProvider("m").generate("x")
    _fake_sdk(monkeypatch, status="error")
    with pytest.raises(ProviderError, match="status 'error'") as exc:
        CursorSdkProvider("m").generate("x")
    assert not isinstance(exc.value, ProviderUnavailable)


class _Resp:
    def __init__(self, code=200, body=None):
        self.status_code, self._body, self.text = code, body or {}, "x"
    def json(self):
        return self._body
    def raise_for_status(self):
        pass


def test_ollama_generate_and_health(monkeypatch):
    import requests
    monkeypatch.setattr(requests, "get", lambda *a, **k: _Resp(body={"models": [{"name": "gemma4:12b"}]}))
    monkeypatch.setattr(requests, "post", lambda *a, **k: _Resp(body={"response": "{}", "prompt_eval_count": 7, "eval_count": 3}))
    p = OllamaProvider("gemma4:12b")
    assert p.healthcheck().ok
    assert not OllamaProvider("other").healthcheck().ok
    res = p.generate("hi")
    assert res.text == "{}" and (res.usage.tokens_in, res.usage.tokens_out, res.usage.cost_usd) == (7, 3, 0.0)


def test_ollama_connection_failure_is_unavailable_not_a_run_error(monkeypatch):
    import requests
    def boom(*a, **k):
        raise requests.ConnectionError("refused")
    monkeypatch.setattr(requests, "post", boom)
    with pytest.raises(ProviderUnavailable):
        OllamaProvider("m").generate("hi")


# ---------------------------------------------------------------------------
# Outbound scanner
# ---------------------------------------------------------------------------

def test_scan_redacts_secrets_and_counts_them():
    text = "token=abcdefgh12345678 and Bearer abcdefghijklmnop1234 and ok text"
    out, n = outbound.scan(text)
    assert n == 2 and "abcdefgh12345678" not in out and "ok text" in out


def test_blocked_paths_and_types(tmp_path):
    (tmp_path / "data" / "journal").mkdir(parents=True)
    (tmp_path / "data" / "dhan_live.py").write_text("x = 1")
    (tmp_path / "data" / "journal" / "x.py").write_text("x = 1")
    (tmp_path / "data" / ".dhan_token").write_text("secret")
    (tmp_path / "ok.py").write_text("x = 1")
    (tmp_path / "journal.db").write_text("x")
    assert outbound.read_source(tmp_path, "ok.py") == "x = 1"
    assert outbound.read_source(tmp_path, "data/dhan_live.py") == "x = 1"
    for rel in ("data/journal/x.py", "data/.dhan_token", "data/.cache/x.py", "journal.db", ".env", "../etc/passwd", "/abs/path.py", "crypto/a.py"):
        with pytest.raises(outbound.Blocked):
            outbound.read_source(tmp_path, rel)


# ---------------------------------------------------------------------------
# Guards
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("path,protected", [
    ("scripts/promote.sh", True), ("data/journal/x.csv", True), ("data/.dhan_token", True),
    ("data/.cache/x.py", True), ("data/sentinel.db", True), ("data/sentinel.db-wal", True),
    (".env", True), ("app/ci_agent/backlog.py", True),
    ("config/ci_agent.yaml", True), ("crypto/feed.py", True), ("../x.py", True), ("/abs.py", True),
    ("data/dhan_live.py", False), ("app/slo_monitor.py", False), ("tests/test_x.py", False), ("scripts/log_timeseries.py", False),
])
def test_protected_paths(path, protected):
    assert guards.is_protected(path) is protected


def test_prod_tree_is_protected_by_absolute_prefix():
    assert guards.is_protected("/work/prod/app/x.py", prod_dir="/work/prod")


def test_changed_paths_must_be_approved_targets_or_regression_tests():
    bad = guards.check_changed_paths(["app/a.py", "app/other.py", "tests/test_a.py", "scripts/promote.sh"], ["app/a.py"])
    assert any("app/other.py" in b for b in bad) and any("promote.sh" in b for b in bad)
    assert not any("tests/test_a.py" in b for b in bad)


def test_target_files_must_exist_unless_new_tests():
    exists = lambda p: p == "app/a.py"  # noqa: E731
    assert guards.check_target_files(["app/a.py", "tests/test_new.py"], exists) == []
    assert guards.check_target_files(["app/new.py"], exists)
    assert guards.check_target_files([], exists)


def test_lint_flags_retired_lots_substring_checks_second_sign_model_and_orders():
    patch = "\n".join([
        "+++ b/app/x.py", "@@ -1,1 +1,6 @@", " context",
        "+lot_size = 75",
        "+if 'NIFTY' in symbol:",
        "+MODEL = 'long_call_short_put'",
        "+broker.place_order(x)",
        "+contract_size = 65",
        "+++ b/tests/test_x.py", "@@ -0,0 +1 @@",
        "+lot_size = 75",
    ])
    out = guards.lint_diff(patch)
    msgs = " | ".join(out)
    assert "retired lot size" in msgs and "substring symbol" in msgs and "second sign model" in msgs and "order placement" in msgs
    assert len(out) == 4 and all(o.startswith("app/x.py") for o in out)   # the tests/ line and 65 are fine
    assert out[0].startswith("app/x.py:2:")                               # hand-checked line number


# ---------------------------------------------------------------------------
# Ledger
# ---------------------------------------------------------------------------

def test_weekly_cap_counts_only_calls_that_reached_the_provider():
    a = ledger.start_run(item_id="CI-1", role="planner", provider="p", model="m", prompt="x")
    ledger.finish_run(a, "OK", usage=base.Usage(10, 5, 0.0))
    b = ledger.start_run(item_id="CI-1", role="planner", provider="p", model="m", prompt="x")
    ledger.finish_run(b, "INVALID", error="bad")
    ledger.record_skip(item_id="CI-1", role="planner", provider="p", model="m", status="UNAVAILABLE", reason="down")
    ledger.record_skip(item_id="CI-1", role="planner", provider="p", model="m", status="SKIPPED_CAP", reason="cap")
    assert ledger.calls_this_week("planner", "p") == 2
    assert ledger.calls_this_week("fixer", "p") == 0
    runs = ledger.runs_for_item("CI-1")
    assert runs[0]["prompt_hash"] and len(runs[0]["prompt_hash"]) == 16 and runs[0]["tokens_in"] == 10


# --- key file and the Python >= 3.10 sidecar ---------------------------------


def test_cursor_sdk_reads_the_key_from_the_file_beside_the_store_when_env_is_empty(monkeypatch, tmp_path):
    from app.ci_agent import config
    calls = _fake_sdk(monkeypatch)
    monkeypatch.delenv("CURSOR_API_KEY")
    config.ci_db_path().parent.mkdir(parents=True, exist_ok=True)
    (config.ci_db_path().parent / "cursor_api_key").write_text("cursor_filekey_not_real\nsecond line ignored\n")
    CursorSdkProvider("m").generate("x", cwd=tmp_path)
    assert calls["kw"]["api_key"] == "cursor_filekey_not_real"


FAKE_SDK = """
import os, types
class CursorAgentError(Exception):
    message = "401 unauthorized"
    is_retryable = False
class LocalAgentOptions:
    def __init__(self, cwd): self.cwd = cwd
class _Run:
    id = "run-9"
    def wait(self):
        return types.SimpleNamespace(status=os.environ.get("FAKE_STATUS", "finished"), result="sidecar says hi")
class Agent:
    agent_id = "agent-9"
    @classmethod
    def create(cls, **kw):
        if os.environ.get("FAKE_AUTH_FAIL"): raise CursorAgentError()
        assert kw["api_key"] == "cursor_sidecar_key_not_real", kw["api_key"]
        return cls()
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def send(self, prompt): return _Run()
class _Models:
    @staticmethod
    def list(api_key=None):
        if os.environ.get("FAKE_AUTH_FAIL"): raise CursorAgentError()
        return [types.SimpleNamespace(id=i) for i in os.environ.get("FAKE_MODELS", "composer-2.5,auto").split(",")]
class Cursor: models = _Models
"""


@pytest.fixture
def sidecar(monkeypatch, tmp_path):
    """The sidecar is just another interpreter on PYTHONPATH here; the parent cannot import cursor_sdk."""
    pkg = tmp_path / "fakesdk"
    pkg.mkdir()
    (pkg / "cursor_sdk.py").write_text(FAKE_SDK)
    monkeypatch.setenv("PYTHONPATH", str(pkg))
    monkeypatch.setitem(sys.modules, "cursor_sdk", None)
    monkeypatch.setenv("CURSOR_API_KEY", "cursor_sidecar_key_not_real")
    return {"python": sys.executable}


def test_sidecar_run_returns_text_and_ids_without_putting_the_key_in_argv(sidecar, tmp_path, monkeypatch):
    seen = {}
    real = subprocess.run
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: seen.update(cmd=cmd) or real(cmd, **kw))
    res = CursorSdkProvider("composer-2.5", sidecar).generate("plan it", cwd=tmp_path)
    assert res.text == "sidecar says hi" and res.external_ids == {"agent_id": "agent-9", "run_id": "run-9"}
    assert "cursor_sidecar_key_not_real" not in " ".join(seen["cmd"])


def test_sidecar_keeps_startup_failure_apart_from_run_failure(sidecar, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_STATUS", "error")
    with pytest.raises(ProviderError, match="status 'error'") as exc:
        CursorSdkProvider("m", sidecar).implement("x", tmp_path)
    assert not isinstance(exc.value, ProviderUnavailable)
    monkeypatch.setenv("FAKE_AUTH_FAIL", "1")
    with pytest.raises(ProviderUnavailable, match="startup failed: 401 unauthorized"):
        CursorSdkProvider("m", sidecar).implement("x", tmp_path)


def test_sidecar_healthcheck_validates_the_key_and_the_model(sidecar, monkeypatch):
    ok = CursorSdkProvider("composer-2.5", sidecar).healthcheck()
    assert ok.ok and "key accepted" in ok.detail
    bad_model = CursorSdkProvider("gpt-nine", sidecar).healthcheck()
    assert not bad_model.ok and "not visible to this key" in bad_model.detail and "composer-2.5" in bad_model.detail
    monkeypatch.setenv("FAKE_AUTH_FAIL", "1")
    rejected = CursorSdkProvider("composer-2.5", sidecar).healthcheck()
    assert not rejected.ok and "rejected the key" in rejected.detail
    monkeypatch.delenv("CURSOR_API_KEY")
    assert "does not exist" in CursorSdkProvider("composer-2.5", sidecar).healthcheck().detail
