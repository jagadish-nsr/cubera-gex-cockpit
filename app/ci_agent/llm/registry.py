"""Resolve a provider by name. Adding one is a single adapter file plus a line here."""
from __future__ import annotations

import importlib
from typing import Callable, Optional

from app.ci_agent.llm.base import Capabilities, LLMProvider, NotConfigured

# name -> (module, class). Static capabilities let configuration be validated without
# instantiating (or importing) anything.
_BUILT = {
    "cursor_sdk": ("app.ci_agent.llm.providers.cursor_sdk", "CursorSdkProvider"),
    "ollama": ("app.ci_agent.llm.providers.ollama", "OllamaProvider"),
    "manual": ("app.ci_agent.llm.providers.manual", "ManualProvider"),
}
CAPABILITIES = {
    "cursor_sdk": Capabilities(can_plan=True, can_implement=True, can_narrate=True),
    "ollama": Capabilities(can_plan=True, can_implement=False, can_narrate=True),
    "manual": Capabilities(can_plan=False, can_implement=True, can_narrate=False),
}
REMOTE = {"cursor_sdk": True, "ollama": False, "manual": False, "claude_cli": True, "gemini": True}
# Registered so config can name them, but raising NotConfigured until an adapter file exists.
_UNBUILT = ("claude_cli", "gemini")

_overrides: dict = {}


def known() -> tuple:
    return tuple(sorted(set(_BUILT) | set(_UNBUILT) | set(_overrides)))


def capabilities(name: str) -> Capabilities:
    if name in _overrides:
        return _overrides[name][1]
    if name in CAPABILITIES:
        return CAPABILITIES[name]
    if name in _UNBUILT:
        return Capabilities()
    raise NotConfigured(f"unknown provider {name!r}; known: {', '.join(known())}")


def is_remote(name: str) -> bool:
    if name in _overrides:
        return _overrides[name][2]
    return REMOTE.get(name, True)


def register(name: str, factory: Callable[..., LLMProvider], caps: Capabilities, remote: bool = False) -> None:
    """Tests (and future local adapters) add providers here."""
    _overrides[name] = (factory, caps, remote)


def unregister(name: str) -> None:
    _overrides.pop(name, None)


def build(name: str, model: str, cfg: Optional[dict] = None) -> LLMProvider:
    if name in _overrides:
        return _overrides[name][0](model, cfg)
    if name in _UNBUILT:
        raise NotConfigured(f"provider {name!r} is registered but its adapter is not built yet")
    if name not in _BUILT:
        raise NotConfigured(f"unknown provider {name!r}; known: {', '.join(known())}")
    mod, cls = _BUILT[name]
    return getattr(importlib.import_module(mod), cls)(model, cfg)
