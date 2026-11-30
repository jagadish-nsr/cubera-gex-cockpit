"""No LLM. The operator edits the fix worktree by hand (usually from the Cursor IDE using the
plan's ``cursor_prompt``); the fixer then runs the same verification it runs for any provider."""
from __future__ import annotations

from pathlib import Path

from app.ci_agent.llm.base import Capabilities, Health, ImplementResult, LLMProvider


class ManualProvider(LLMProvider):
    name = "manual"
    remote = False
    capabilities = Capabilities(can_plan=False, can_implement=True, can_narrate=False)

    def healthcheck(self) -> Health:
        return Health(True, "no model; the operator edits the worktree")

    def implement(self, prompt: str, worktree: Path, *, timeout_s: int = 1800) -> ImplementResult:
        return ImplementResult(
            ok=True, awaiting_operator=True,
            summary=f"Worktree ready at {worktree}. Edit it, then run: scripts/ci_agent.py verify <ITEM> --plan-hash <HASH>",
        )
