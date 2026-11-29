"""Provider contract. The planner and fixer depend on this and nothing provider-specific.

A provider turns text into text (``generate``) or edits a worktree (``implement``). It is
untrusted: every safety check on its output lives in ``planner.py`` and ``fixer.py``.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional


class ProviderError(Exception):
    """The call ran and failed (bad output, run error, timeout)."""


class ProviderUnavailable(ProviderError):
    """The call could not start (SDK missing, no key, server down). Safe to try a fallback."""


class NotConfigured(ProviderError):
    """The named provider is unknown, not built yet, or disallowed by configuration."""


@dataclass(frozen=True)
class Capabilities:
    can_plan: bool = False
    can_implement: bool = False
    can_narrate: bool = False


@dataclass
class Health:
    ok: bool
    detail: str = ""


@dataclass
class Usage:
    tokens_in: Optional[int] = None
    tokens_out: Optional[int] = None
    cost_usd: Optional[float] = None


@dataclass
class GenerateResult:
    text: str
    usage: Usage = field(default_factory=Usage)
    external_ids: dict = field(default_factory=dict)


@dataclass
class ImplementResult:
    ok: bool
    summary: str = ""
    error: Optional[str] = None
    awaiting_operator: bool = False   # the manual provider: a human edits the worktree
    usage: Usage = field(default_factory=Usage)
    external_ids: dict = field(default_factory=dict)


class LLMProvider(ABC):
    name: str = ""
    remote: bool = True            # does code or evidence leave this machine?
    capabilities: Capabilities = Capabilities()

    def __init__(self, model: str, cfg: Optional[dict] = None):
        self.model = model
        self.cfg = dict(cfg or {})

    @abstractmethod
    def healthcheck(self) -> Health:
        """Cheap and side-effect free. Never sends repository content."""

    def generate(self, prompt: str, *, cwd: Optional[Path] = None, timeout_s: int = 300) -> GenerateResult:
        raise ProviderError(f"{self.name} cannot generate text")

    def implement(self, prompt: str, worktree: Path, *, timeout_s: int = 1800) -> ImplementResult:
        raise ProviderError(f"{self.name} cannot implement changes")
