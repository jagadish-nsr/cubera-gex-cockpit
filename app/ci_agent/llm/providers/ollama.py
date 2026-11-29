"""Local Ollama. Text in, text out: no tool loop, so it can plan and narrate but not implement.

Nothing leaves the machine. The Cockpit commentary narrator already uses the same server.
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from app.ci_agent.llm.base import (Capabilities, GenerateResult, Health, LLMProvider, ProviderError,
                                   ProviderUnavailable, Usage)

DEFAULT_URL = "http://localhost:11434"


class OllamaProvider(LLMProvider):
    name = "ollama"
    remote = False
    capabilities = Capabilities(can_plan=True, can_implement=False, can_narrate=True)

    @property
    def base_url(self) -> str:
        return str(self.cfg.get("base_url") or DEFAULT_URL).rstrip("/")

    def healthcheck(self) -> Health:
        import requests
        try:
            r = requests.get(f"{self.base_url}/api/tags", timeout=3)
            r.raise_for_status()
            names = {m.get("name") for m in r.json().get("models", [])}
        except Exception as exc:  # noqa: BLE001
            return Health(False, f"ollama not reachable at {self.base_url}: {type(exc).__name__}")
        if self.model not in names:
            return Health(False, f"model {self.model!r} not pulled (have {sorted(n for n in names if n)[:5]})")
        return Health(True, f"{self.model} at {self.base_url}")

    def generate(self, prompt: str, *, cwd: Optional[Path] = None, timeout_s: int = 300) -> GenerateResult:
        import requests
        body = {"model": self.model, "prompt": prompt, "stream": False, "format": "json",
                "options": {"temperature": 0.1}}
        try:
            r = requests.post(f"{self.base_url}/api/generate", json=body, timeout=timeout_s)
        except requests.ConnectionError as exc:
            raise ProviderUnavailable(f"ollama connection failed: {exc}") from exc
        except requests.Timeout as exc:
            raise ProviderError(f"ollama timed out after {timeout_s}s") from exc
        if r.status_code != 200:
            raise ProviderError(f"ollama HTTP {r.status_code}: {r.text[:200]}")
        data = r.json()
        return GenerateResult(
            text=str(data.get("response") or ""),
            usage=Usage(tokens_in=data.get("prompt_eval_count"), tokens_out=data.get("eval_count"), cost_usd=0.0),
        )
