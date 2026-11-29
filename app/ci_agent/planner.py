"""Plan synthesizer. Turns a PROPOSED backlog item into a reviewable plan, read-only.

The provider drafts JSON; this module validates it. Output from any provider is untrusted:
the plan must name a measurable success metric, cite real evidence ids, stay on allowed
files, and quote no number that is absent from the evidence or the source it was shown.
An invalid plan gets one retry, then the item stays as it was and a ``plan_failed`` note is
raised. The planner writes only through ``backlog.set_plan``; it can never approve.
"""
from __future__ import annotations

import json
import logging
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from app.ci_agent import backlog, config, control, guards, notify
from app.ci_agent import lessons as lessons_store
from app.ci_agent.llm import ledger, outbound, registry
from app.ci_agent.llm.base import NotConfigured, ProviderError, ProviderUnavailable
from app.ci_agent.llm.settings import Settings, load_settings

log = logging.getLogger("ci_agent.planner")

MAX_PROMPT_FILES_BYTES = 120_000
PLAN_KEYS = ("root_cause", "fix_plan", "test_plan", "target_files", "success_metric", "risks", "evidence_refs")

INVARIANTS = """\
Project invariants (CLAUDE.md), a plan or diff that breaks one is rejected:
- Index options only (Nifty, Bank Nifty, Sensex). No crypto code.
- One GEX convention: short_call_short_put. Do not add a second sign model.
- Lot sizes: Nifty 65, Bank Nifty 30, Sensex 20. Never 75, 35, 10 or 100.
- Never select a lot or expiry weekday with a substring check ("NIFTY" in "BANKNIFTY" is true).
- No auto-execution; every order is staged and confirmed by a human.
- Stale or degraded data must never be presented as live. Fail loud, not silent.
- Stops go beyond the gamma strikes, never at the magnet. GEX and DEX are maps, not predictors."""

SCHEMA_TEXT = """\
Reply with ONE JSON object and nothing else. Do not modify any file.
{
  "root_cause": "what is actually wrong and why, in plain words; cite evidence ids like E1",
  "fix_plan": "the smallest change that removes the cause",
  "test_plan": "the regression test: it must FAIL before the fix and PASS after",
  "target_files": ["existing/source/file.py"],
  "success_metric": {"metric": "a measurable quantity from the session evaluation",
                     "baseline": <number>, "direction": "up|down", "min_sample": <integer sessions>},
  "risks": ["what could go wrong"],
  "evidence_refs": ["E1"],
  "max_diff_lines": <integer, optional, at most 400>
}"""


@dataclass
class PlanOutcome:
    ok: bool
    item_id: str
    plan_hash: Optional[str] = None
    provider: Optional[str] = None
    model: Optional[str] = None
    fallbacks: list = field(default_factory=list)
    error: Optional[str] = None
    plan: Optional[dict] = None


class PlanInvalid(ValueError):
    pass


# ---------------------------------------------------------------------------
# Prompt
# ---------------------------------------------------------------------------

def _evidence_block(item_id: str) -> tuple:
    ev = backlog.list_evidence(item_id)
    ids, lines = {}, []
    for i, e in enumerate(ev, 1):
        eid = f"E{i}"
        ids[eid] = e
        lines.append(f"{eid} (session {e['session_date']}): {json.dumps(e['evidence'], sort_keys=True, default=str)[:1500]}")
    return ids, "\n".join(lines) or "(no evidence recorded)"


def _source_block(dev_dir: Path, files: list) -> tuple:
    parts, used, total = [], [], 0
    for rel in files:
        try:
            text = outbound.read_source(dev_dir, rel)
        except outbound.Blocked:
            continue
        if total + len(text) > MAX_PROMPT_FILES_BYTES:
            break
        total += len(text)
        used.append(rel)
        parts.append(f"=== {rel} ===\n{text}")
    return "\n\n".join(parts), used


def build_prompt(item: dict, evidence_text: str, source_text: str, lessons: Optional[list] = None,
                 retry_error: Optional[str] = None) -> str:
    lessons_text = "\n".join(f"- {x}" for x in lessons or []) or "(none yet)"
    prompt = (
        "You are the planner for the Cubera GEX Cockpit continuous-improvement agent. This software "
        "informs real-money trading decisions, so correctness and transparency beat features.\n\n"
        f"{INVARIANTS}\n\n"
        f"Backlog item {item['id']} [{item['severity']}] workflow={item['workflow']} category={item['category']}\n"
        f"Title: {item['title']}\n"
        f"Seen {item['occurrence_count']} time(s), first {item['first_seen']}, last {item['last_seen']}.\n"
        f"Suggested checks: {json.loads(item.get('suggested_checks_json') or '[]')}\n\n"
        f"Evidence (cite by id; do not quote numbers that are not here):\n{evidence_text}\n\n"
        f"Lessons from earlier fixes:\n{lessons_text}\n\n"
        f"Source files you may name as targets:\n{source_text or '(none readable)'}\n\n"
        f"{SCHEMA_TEXT}"
    )
    if retry_error:
        prompt += f"\n\nYour previous reply was rejected: {retry_error}\nReply again with a corrected JSON object."
    return prompt


def build_cursor_prompt(item: dict, plan: dict) -> str:
    """Deterministic paste-into-Cursor prompt. Built here, not by the provider, so it cannot drift from the plan."""
    metric = plan["success_metric"]
    return (
        f"Fix {item['id']}: {item['title']}\n\n"
        f"Root cause: {plan['root_cause']}\n\nFix plan: {plan['fix_plan']}\n\nTest plan: {plan['test_plan']}\n\n"
        f"Edit only: {', '.join(plan['target_files'])} (plus one new tests/test_*.py regression test).\n"
        f"Keep the diff under {plan['max_diff_lines']} changed lines.\n"
        f"Success metric: {metric['metric']} should go {metric['direction']} from {metric['baseline']} "
        f"over at least {metric['min_sample']} session(s).\n\n{INVARIANTS}\n\n"
        "Write the regression test first and confirm it fails, then make it pass. Do not touch scripts/promote.sh, "
        "data/, .env, or the prod worktree."
    )


# ---------------------------------------------------------------------------
# Validation (provider output is untrusted)
# ---------------------------------------------------------------------------

def extract_json(text: str) -> dict:
    t = text.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", t, re.S)
    if fence:
        t = fence.group(1)
    start, end = t.find("{"), t.rfind("}")
    if start < 0 or end <= start:
        raise PlanInvalid("reply contains no JSON object")
    try:
        obj = json.loads(t[start:end + 1])
    except ValueError as exc:
        raise PlanInvalid(f"reply is not valid JSON: {exc}") from exc
    if not isinstance(obj, dict):
        raise PlanInvalid("reply JSON is not an object")
    return obj


_NUM = re.compile(r"(?<![\w.])\d[\d,]*(?:\.\d+)?")


def _significant_numbers(text: str) -> set:
    out = set()
    for tok in _NUM.findall(text or ""):
        norm = tok.replace(",", "")
        if len(norm.replace(".", "")) >= 3:
            out.add(norm)
    return out


def validate_plan(raw: dict, *, evidence_ids: dict, haystack: str, repo_has: Callable[[str], bool]) -> dict:
    missing = [k for k in PLAN_KEYS if k not in raw]
    if missing:
        raise PlanInvalid(f"missing keys: {missing}")
    for k in ("root_cause", "fix_plan", "test_plan"):
        if not isinstance(raw[k], str) or len(raw[k].strip()) < 20:
            raise PlanInvalid(f"{k} must be a real sentence (at least 20 characters)")
    files = raw["target_files"]
    if not isinstance(files, list) or not all(isinstance(f, str) for f in files):
        raise PlanInvalid("target_files must be a list of paths")
    files = [guards.normalise(f) for f in files]
    bad = guards.check_target_files(files, repo_has)
    if bad:
        raise PlanInvalid("target_files rejected: " + "; ".join(bad))
    try:
        metric = backlog._validate_success_metric(raw["success_metric"])  # same rule the register enforces
        float(metric["baseline"])
    except (backlog.BacklogError, TypeError, ValueError) as exc:
        raise PlanInvalid(f"success_metric invalid: {exc}") from exc
    refs = raw["evidence_refs"]
    if not isinstance(refs, list) or not refs:
        raise PlanInvalid("evidence_refs must cite at least one evidence id")
    unknown = [r for r in refs if r not in evidence_ids]
    if unknown:
        raise PlanInvalid(f"evidence_refs cite ids that do not exist: {unknown}")
    invented = sorted(n for n in _significant_numbers(raw["root_cause"]) if n not in haystack)
    if invented:
        raise PlanInvalid(f"root_cause quotes numbers absent from the evidence: {invented[:5]}")
    risks = raw["risks"] if isinstance(raw["risks"], list) else []
    max_diff = min(int(raw.get("max_diff_lines") or config.DEFAULT_MAX_DIFF_LINES), config.DEFAULT_MAX_DIFF_LINES)
    if max_diff < 20:
        raise PlanInvalid("max_diff_lines is implausibly small")
    breaches = guards.lint_diff("+++ b/plan.txt\n@@ -0,0 +1 @@\n+" + raw["fix_plan"].replace("\n", " "))
    if breaches:
        raise PlanInvalid("fix_plan breaks a project invariant: " + "; ".join(breaches))
    return {"root_cause": raw["root_cause"].strip(), "fix_plan": raw["fix_plan"].strip(),
            "test_plan": raw["test_plan"].strip(), "target_files": sorted(set(files)),
            "success_metric": metric, "risks": [str(r) for r in risks], "evidence_refs": refs,
            "max_diff_lines": max_diff}


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------

def _git_status(dev_dir: Path) -> str:
    try:
        return subprocess.run(["git", "-C", str(dev_dir), "status", "--porcelain"], capture_output=True,
                              text=True, timeout=20).stdout
    except Exception:  # noqa: BLE001
        return ""


def plan_item(item_id: str, *, settings: Optional[Settings] = None, build=registry.build,
              dev_dir: Optional[Path] = None, dry_run: bool = False, lessons: Optional[list] = None) -> PlanOutcome:
    if control.is_paused():
        return PlanOutcome(False, item_id, error="the CI agent is paused (kill switch); planning is stopped")
    settings = settings or load_settings()
    dev_dir = Path(dev_dir or config.DEV_DIR)
    item = backlog.get_item(item_id)
    if item["status"] not in config.PLANNABLE:
        return PlanOutcome(False, item_id, error=f"cannot plan while {item['status']}")
    role = settings.roles["planner"]
    if lessons is None:
        lessons = lessons_store.for_planner(item)          # ACTIVE (operator-reviewed) lessons only
    ev_ids, ev_text = _evidence_block(item_id)
    files = [f for f in json.loads(item["implicated_files_json"] or "[]")]
    source_text, used = _source_block(dev_dir, files)
    haystack = ev_text + "\n" + source_text + "\n" + json.dumps(item.get("title", ""))
    repo_has = lambda rel: (dev_dir / rel).is_file()  # noqa: E731

    chain = [role.provider, *role.fallback]
    fallbacks, last_error = [], "no provider in the planner chain was usable"
    for idx, name in enumerate(chain):
        origin = chain[idx - 1] if idx else None
        skip = _skip_reason(settings, role, name)
        if skip is None:
            try:
                provider = build(name, settings.model_for("planner", name), settings.provider_cfg(name))
            except NotConfigured as exc:
                skip = ("UNAVAILABLE", str(exc))
            else:
                health = provider.healthcheck()
                if not provider.capabilities.can_plan:
                    skip = ("SKIPPED", f"{name} cannot plan")
                elif not health.ok:
                    skip = ("UNAVAILABLE", health.detail)
        if skip is not None:
            if not dry_run:
                ledger.record_skip(item_id=item_id, role="planner", provider=name, model=role.model,
                                   status=skip[0], reason=skip[1], fallback_from=origin)
            fallbacks.append({"provider": name, "reason": skip[1]})
            last_error = f"{name}: {skip[1]}"
            continue
        outcome = _call_and_validate(item, provider, name, ev_ids, haystack, repo_has, source_text, ev_text,
                                     lessons, role, dev_dir, origin, dry_run)
        if outcome.ok or outcome.error and not outcome.error.startswith("UNAVAILABLE"):
            outcome.fallbacks = fallbacks
            return _finish(item, outcome, dry_run)
        fallbacks.append({"provider": name, "reason": outcome.error})
        last_error = outcome.error or last_error
    return _finish(item, PlanOutcome(False, item_id, fallbacks=fallbacks, error=last_error), dry_run)


def _skip_reason(settings: Settings, role, name: str):
    if registry.is_remote(name) and not settings.allow_remote:
        return ("SKIPPED", f"{name} is remote and allow_remote is false")
    cap = role.max_calls_per_week
    if cap and ledger.calls_this_week("planner", name) >= cap:
        return ("SKIPPED_CAP", f"weekly cap of {cap} planner calls reached for {name}")
    return None


def _call_and_validate(item, provider, name, ev_ids, haystack, repo_has, source_text, ev_text, lessons, role,
                       dev_dir, origin, dry_run) -> PlanOutcome:
    item_id = item["id"]
    retry_error, last = None, None
    for attempt in range(2):
        prompt, redactions = outbound.scan(build_prompt(item, ev_text, source_text, lessons, retry_error))
        run_id = None if dry_run else ledger.start_run(item_id=item_id, role="planner", provider=name,
                                                       model=provider.model, prompt=prompt, fallback_from=origin,
                                                       redactions=redactions)
        before = _git_status(dev_dir)
        try:
            res = provider.generate(prompt, cwd=dev_dir, timeout_s=role.timeout_s)
        except ProviderUnavailable as exc:
            if run_id:
                ledger.finish_run(run_id, "UNAVAILABLE", error=str(exc))
            return PlanOutcome(False, item_id, error=f"UNAVAILABLE: {exc}")
        except ProviderError as exc:
            if run_id:
                ledger.finish_run(run_id, "ERROR", error=str(exc))
            return PlanOutcome(False, item_id, provider=name, model=provider.model, error=f"{name} failed: {exc}")
        if _git_status(dev_dir) != before:  # the planner is read-only; a changed tree is a safety event
            if run_id:
                ledger.finish_run(run_id, "ERROR", error="provider modified the working tree", usage=res.usage)
            notify.notify("plan.mutated_repo", "P1", f"PLANMUT|{item_id}", f"Planner changed files ({name})",
                          f"Provider {name} modified the dev working tree while planning {item_id}. "
                          "Inspect `git status` in the dev checkout before continuing.")
            return PlanOutcome(False, item_id, provider=name, model=provider.model,
                               error="provider modified the working tree during a read-only plan")
        try:
            plan = validate_plan(extract_json(res.text), evidence_ids=ev_ids, haystack=haystack, repo_has=repo_has)
        except PlanInvalid as exc:
            last = str(exc)
            if run_id:
                ledger.finish_run(run_id, "INVALID", error=last, usage=res.usage, external_ids=res.external_ids)
            retry_error = last
            continue
        if run_id:
            ledger.finish_run(run_id, "OK", usage=res.usage, external_ids=res.external_ids)
        return PlanOutcome(True, item_id, provider=name, model=provider.model, plan=plan)
    return PlanOutcome(False, item_id, provider=name, model=provider.model, error=f"plan_failed: {last}")


def _finish(item: dict, outcome: PlanOutcome, dry_run: bool) -> PlanOutcome:
    item_id = item["id"]
    if not outcome.ok:
        if not dry_run:
            notify.notify("plan.failed", "P2", f"PLANFAIL|{item_id}", f"Plan failed for {item_id}",
                          f"{item['title']}: {outcome.error}")
        return outcome
    if dry_run:
        return outcome
    plan = outcome.plan
    outcome.plan_hash = backlog.set_plan(
        item_id, root_cause=plan["root_cause"], fix_plan=plan["fix_plan"], test_plan=plan["test_plan"],
        target_files=plan["target_files"], success_metric=plan["success_metric"],
        cursor_prompt=build_cursor_prompt(item, plan), max_diff_lines=plan["max_diff_lines"],
        planner_provider=outcome.provider, planner_model=outcome.model)
    urgent = item["severity"] in ("P0", "P1")
    notify.notify("plan.ready", "P1" if urgent else "P3", f"PLANREADY|{item_id}",
                  f"Plan ready for approval: {item_id} [{item['severity']}]",
                  f"{item['title']}. Review with `scripts/ci_agent.py show {item_id}`; approve with the plan hash "
                  f"{outcome.plan_hash}.")
    return outcome


def plan_pending(*, limit: int = 5, **kw) -> list:
    """Plan PROPOSED items, worst severity first. Items that fail stay PROPOSED for the next run."""
    items = [i for i in backlog.list_items(status=config.PROPOSED)]
    items.sort(key=lambda r: (config.severity_rank(r["severity"]), r["id"]))
    return [plan_item(i["id"], **kw) for i in items[:limit]]
