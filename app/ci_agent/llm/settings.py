"""Load and validate ``config/ci_agent.yaml`` (+ local override + env). Fails loud, never downgrades."""
from __future__ import annotations

import copy
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import yaml

from app.ci_agent import config
from app.ci_agent.llm import registry
from app.ci_agent.llm.base import NotConfigured, ProviderError

ROLES = ("planner", "fixer", "narrator")
DEFAULTS_PATH = config.ROOT / "config" / "ci_agent.yaml"


class ConfigError(ProviderError):
    """The agent configuration is invalid. Raised at load, not at the first call."""


@dataclass
class RoleConfig:
    provider: str
    model: str
    timeout_s: int = 300
    max_calls_per_week: int = 0          # 0 = no cap
    fallback: list = field(default_factory=list)


@dataclass
class Settings:
    allow_remote: bool
    roles: dict
    providers: dict
    shadow_providers: list = field(default_factory=list)

    def provider_cfg(self, name: str) -> dict:
        return dict(self.providers.get(name) or {})

    def model_for(self, role: str, provider: str) -> str:
        """The role's model for its own provider; a fallback provider uses its own configured model."""
        rc = self.roles[role]
        if provider == rc.provider:
            return rc.model
        return str(self.provider_cfg(provider).get("model") or rc.model)


def local_path() -> Path:
    return config.ci_db_path().parent / "ci_agent.local.yaml"


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def _read(path: Optional[Path]) -> dict:
    if path is None or not Path(path).is_file():
        return {}
    data = yaml.safe_load(Path(path).read_text()) or {}
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: top level must be a mapping")
    return data


def _truthy(text: str) -> bool:
    return str(text).strip().lower() in ("1", "true", "yes", "on")


def load_settings(defaults_path: Optional[Path] = None, local: Optional[Path] = None,
                  env: Optional[dict] = None, *, validate_now: bool = True) -> Settings:
    env = os.environ if env is None else env
    raw = _merge(_read(defaults_path or DEFAULTS_PATH), _read(local if local is not None else local_path()))
    for role in ROLES:
        up = role.upper()
        if env.get(f"CUBERA_CI_{up}_PROVIDER"):
            raw.setdefault("roles", {}).setdefault(role, {})["provider"] = env[f"CUBERA_CI_{up}_PROVIDER"]
        if env.get(f"CUBERA_CI_{up}_MODEL"):
            raw.setdefault("roles", {}).setdefault(role, {})["model"] = env[f"CUBERA_CI_{up}_MODEL"]
    if env.get("CUBERA_CI_ALLOW_REMOTE") is not None and env.get("CUBERA_CI_ALLOW_REMOTE") != "":
        raw["allow_remote"] = _truthy(env["CUBERA_CI_ALLOW_REMOTE"])

    roles = {}
    for role in ROLES:
        r = (raw.get("roles") or {}).get(role)
        if not isinstance(r, dict) or not r.get("provider") or not r.get("model"):
            raise ConfigError(f"role {role!r} needs a provider and a model")
        roles[role] = RoleConfig(
            provider=str(r["provider"]), model=str(r["model"]), timeout_s=int(r.get("timeout_s", 300)),
            max_calls_per_week=int(r.get("max_calls_per_week", 0)), fallback=[str(x) for x in r.get("fallback") or []],
        )
    s = Settings(allow_remote=bool(raw.get("allow_remote", False)), roles=roles,
                 providers=dict(raw.get("providers") or {}), shadow_providers=list(raw.get("shadow_providers") or []))
    if validate_now:
        validate(s)
    return s


def validate(s: Settings) -> None:
    """Static checks that need no network and no installed SDK. Raises ConfigError listing every problem."""
    problems = []
    for role, rc in s.roles.items():
        for name in [rc.provider, *rc.fallback]:
            try:
                caps = registry.capabilities(name)
            except NotConfigured as exc:
                problems.append(f"{role}: {exc}")
                continue
            if registry.is_remote(name) and not s.allow_remote:
                problems.append(f"{role}: provider {name!r} is remote but allow_remote is false")
            need = {"planner": caps.can_plan, "fixer": caps.can_implement, "narrator": caps.can_narrate}[role]
            # An unbuilt adapter has no capabilities; it is reported at build time, not here.
            if name not in registry._UNBUILT and not need:
                problems.append(f"{role}: provider {name!r} cannot perform this role")
        if role == "fixer" and rc.fallback:
            problems.append("fixer: fallback must be empty; the approval binds the provider and model")
    for name in s.shadow_providers:
        if name not in registry.known():
            problems.append(f"shadow provider {name!r} is unknown")
    if problems:
        raise ConfigError("invalid CI agent configuration:\n  - " + "\n  - ".join(problems))
