"""Cursor SDK adapter. Local runtime only.

``cursor-sdk`` needs Python 3.10+. When it imports in this interpreter it runs in-process; otherwise the
adapter runs ``scripts/cursor_sdk_worker.py`` in a sidecar interpreter (``~/.cubera/sdk-venv``, built with
``uv``), so the 3.9 cockpit and the launchd jobs need no change.

Follows the SDK's production rules: explicit local runtime and ``cwd``, explicit ``api_key``,
``with Agent.create(...)`` so the agent is always disposed, the agent and run ids logged
immediately after ``send()``, ``run.wait()`` always called, and a thrown ``CursorAgentError``
(the run never started) kept apart from ``result.status == "error"`` (it ran and failed).

The key comes from ``CURSOR_API_KEY`` or, for launchd jobs that have no shell environment, the first line of
``~/.cubera/cursor_api_key`` (mode 0600). It is passed to the sidecar through its environment only.

The import is optional so monitoring and evaluation still work without the package or a key.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import threading
from pathlib import Path
from typing import Optional

from app.ci_agent import config
from app.ci_agent.llm.base import (Capabilities, GenerateResult, Health, ImplementResult, LLMProvider,
                                   ProviderError, ProviderUnavailable)

log = logging.getLogger("ci_agent.llm.cursor_sdk")

DEFAULT_KEY_ENV = "CURSOR_API_KEY"
WORKER = Path(__file__).resolve().parents[4] / "scripts" / "cursor_sdk_worker.py"
CHECK_TIMEOUT_S = 40


def _sdk():
    try:
        import cursor_sdk  # type: ignore
        return cursor_sdk
    except ImportError:
        return None


def key_file() -> Path:
    return config.ci_db_path().parent / "cursor_api_key"


def sidecar_python(cfg: Optional[dict] = None) -> Optional[Path]:
    """The Python >= 3.10 interpreter that has cursor-sdk, if one was set up."""
    override = (cfg or {}).get("python")
    path = Path(override) if override else config.ci_db_path().parent / "sdk-venv" / "bin" / "python"
    return path if path.is_file() else None


class CursorSdkProvider(LLMProvider):
    name = "cursor_sdk"
    remote = True
    capabilities = Capabilities(can_plan=True, can_implement=True, can_narrate=True)

    @property
    def key_env(self) -> str:
        return str(self.cfg.get("api_key_env") or DEFAULT_KEY_ENV)

    def _key(self) -> str:
        key = os.environ.get(self.key_env, "").strip()
        if key:
            return key
        try:
            lines = key_file().read_text(encoding="utf-8").splitlines()
        except OSError:
            return ""
        return lines[0].strip() if lines else ""

    def _sidecar(self, req: dict, timeout_s: float) -> dict:
        py = sidecar_python(self.cfg)
        if py is None:
            raise ProviderUnavailable("no sidecar Python for cursor-sdk")
        env = {**os.environ, DEFAULT_KEY_ENV: self._key()}
        try:
            p = subprocess.run([str(py), str(WORKER)], input=json.dumps(req), capture_output=True, text=True,
                               timeout=timeout_s, env=env)
        except subprocess.TimeoutExpired as exc:
            raise ProviderError(f"cursor_sdk sidecar timed out after {timeout_s:.0f}s") from exc
        if p.stderr.strip():
            log.info("cursor_sdk sidecar: %s", p.stderr.strip()[-400:])
        try:
            return json.loads(p.stdout)
        except ValueError as exc:
            raise ProviderError(f"cursor_sdk sidecar returned no JSON (exit {p.returncode}): "
                                f"{(p.stderr or p.stdout).strip()[-300:]}") from exc

    def healthcheck(self) -> Health:
        in_process = _sdk() is not None
        sidecar = None if in_process else sidecar_python(self.cfg)
        if not in_process and sidecar is None:
            return Health(False, "cursor-sdk needs Python 3.10+: no importable package and no sidecar at "
                                 f"{config.ci_db_path().parent / 'sdk-venv'} (uv venv --python 3.12; uv pip install cursor-sdk)")
        if not self._key():
            return Health(False, f"{self.key_env} is not set and {key_file()} does not exist")
        if in_process:
            return Health(True, f"cursor-sdk present; model {self.model}")
        try:
            res = self._sidecar({"mode": "check"}, CHECK_TIMEOUT_S)
        except (ProviderError, ProviderUnavailable) as exc:
            return Health(False, f"sidecar check failed: {exc}")
        if not res.get("ok"):
            return Health(False, f"cursor-sdk rejected the key or is unreachable: {res.get('detail')}")
        models = res.get("models") or []
        if models and self.model not in models:
            return Health(False, f"model {self.model!r} is not visible to this key; visible: {', '.join(models[:12])}")
        return Health(True, f"cursor-sdk via sidecar; key accepted; model {self.model}; {res.get('detail')}")

    def _run(self, prompt: str, cwd: Path, timeout_s: int) -> tuple:
        sdk = _sdk()
        key = self._key()
        if sdk is None and sidecar_python(self.cfg) is None:
            raise ProviderUnavailable("cursor-sdk is not installed (needs Python 3.10+; see healthcheck)")
        if not key:
            raise ProviderUnavailable(f"{self.key_env} is not set and {key_file()} does not exist")
        if sdk is None:
            res = self._sidecar({"mode": "run", "model": self.model, "cwd": str(cwd), "prompt": prompt,
                                 "timeout_s": timeout_s}, timeout_s + 90)
            kind = res.get("kind")
            ids = res.get("ids") or {}
            if kind == "startup_failed":
                raise ProviderUnavailable(f"cursor_sdk startup failed: {res.get('message')} "
                                          f"(retryable={res.get('retryable')})")
            if kind != "finished":
                raise ProviderError(f"cursor_sdk run ended with status {res.get('status')!r} (ids {ids})")
            return str(res.get("result") or ""), ids
        startup_error = getattr(sdk, "CursorAgentError", Exception)
        timer: Optional[threading.Timer] = None
        try:
            with sdk.Agent.create(
                model=self.model, api_key=key, local=sdk.LocalAgentOptions(cwd=str(cwd)),
            ) as agent:
                run = agent.send(prompt)
                ids = {"agent_id": getattr(agent, "agent_id", None), "run_id": getattr(run, "id", None)}
                log.info("cursor_sdk run started agent_id=%s run_id=%s", ids["agent_id"], ids["run_id"])
                if hasattr(run, "cancel"):
                    timer = threading.Timer(timeout_s, lambda: run.cancel())
                    timer.daemon = True
                    timer.start()
                result = run.wait()
        except startup_error as exc:  # the run never executed: auth, config or network
            raise ProviderUnavailable(
                f"cursor_sdk startup failed: {getattr(exc, 'message', exc)} "
                f"(retryable={getattr(exc, 'is_retryable', None)})") from exc
        finally:
            if timer is not None:
                timer.cancel()
        status = getattr(result, "status", None)
        if status != "finished":
            raise ProviderError(f"cursor_sdk run ended with status {status!r} (ids {ids})")
        return str(getattr(result, "result", "") or ""), ids

    def generate(self, prompt: str, *, cwd: Optional[Path] = None, timeout_s: int = 300) -> GenerateResult:
        text, ids = self._run(prompt, Path(cwd or Path.cwd()), timeout_s)
        return GenerateResult(text=text, external_ids=ids)

    def implement(self, prompt: str, worktree: Path, *, timeout_s: int = 1800) -> ImplementResult:
        text, ids = self._run(prompt, Path(worktree), timeout_s)
        return ImplementResult(ok=True, summary=text[-2000:], external_ids=ids)
