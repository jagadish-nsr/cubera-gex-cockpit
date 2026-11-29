"""Cursor SDK adapter (``pip install cursor-sdk``). Local runtime only.

Follows the SDK's production rules: explicit local runtime and ``cwd``, explicit ``api_key``,
``with Agent.create(...)`` so the agent is always disposed, the agent and run ids logged
immediately after ``send()``, ``run.wait()`` always called, and a thrown ``CursorAgentError``
(the run never started) kept apart from ``result.status == "error"`` (it ran and failed).

The import is optional so monitoring and evaluation still work without the package or a key.
"""
from __future__ import annotations

import logging
import os
import threading
from pathlib import Path
from typing import Optional

from app.ci_agent.llm.base import (Capabilities, GenerateResult, Health, ImplementResult, LLMProvider,
                                   ProviderError, ProviderUnavailable)

log = logging.getLogger("ci_agent.llm.cursor_sdk")

DEFAULT_KEY_ENV = "CURSOR_API_KEY"


def _sdk():
    try:
        import cursor_sdk  # type: ignore
        return cursor_sdk
    except ImportError:
        return None


class CursorSdkProvider(LLMProvider):
    name = "cursor_sdk"
    remote = True
    capabilities = Capabilities(can_plan=True, can_implement=True, can_narrate=True)

    @property
    def key_env(self) -> str:
        return str(self.cfg.get("api_key_env") or DEFAULT_KEY_ENV)

    def healthcheck(self) -> Health:
        if _sdk() is None:
            return Health(False, "cursor-sdk is not installed (pip install cursor-sdk)")
        if not os.environ.get(self.key_env, "").strip():
            return Health(False, f"{self.key_env} is not set")
        return Health(True, f"cursor-sdk present; model {self.model}")

    def _run(self, prompt: str, cwd: Path, timeout_s: int) -> tuple:
        sdk = _sdk()
        key = os.environ.get(self.key_env, "").strip()
        if sdk is None:
            raise ProviderUnavailable("cursor-sdk is not installed")
        if not key:
            raise ProviderUnavailable(f"{self.key_env} is not set")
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
