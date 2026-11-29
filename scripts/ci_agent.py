#!/usr/bin/env python3
"""Operator CLI for the continuous-improvement backlog.

    ci_agent.py list [--status PROPOSED]        ci_agent.py show CI-0002
    ci_agent.py plan CI-0002 [--dry-run]        ci_agent.py plan --pending
    ci_agent.py approve CI-0002 --plan-hash H --operator NAME [--fixer-provider P --fixer-model M]
    ci_agent.py withdraw CI-0002 --operator NAME
    ci_agent.py apply CI-0002 --plan-hash H     ci_agent.py verify CI-0002 --plan-hash H
    ci_agent.py cleanup CI-0002 [--force]
    ci_agent.py promoted CI-0002 --tag v5.3.177 --operator NAME     (after YOU ran scripts/promote.sh)
    ci_agent.py defer|reject CI-0002 --operator NAME [--note TEXT]
    ci_agent.py providers [--healthcheck]

Two human gates: `approve` (implement this exact plan) and `scripts/promote.sh` (go live). This
tool never runs promote.sh and never touches the prod worktree. `approve` needs the plan hash
printed by `show`, so an operator cannot approve a plan they have not seen change.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.ci_agent import backlog, config, fixer, planner  # noqa: E402
from app.ci_agent.llm import ledger, registry  # noqa: E402
from app.ci_agent.llm.settings import ROLES, ConfigError, load_settings  # noqa: E402


def _show(item_id: str) -> int:
    it = backlog.get_item(item_id)
    print(f"{it['id']} [{it['severity']}] {it['status']}  {it['title']}")
    print(f"  workflow={it['workflow']} category={it['category']} seen {it['occurrence_count']}x "
          f"({it['first_seen']} .. {it['last_seen']})")
    if it["plan_hash"]:
        print(f"  plan_hash: {it['plan_hash']}  (planner {it['planner_provider']}/{it['planner_model']})")
        print(f"  root cause: {it['root_cause']}\n  fix plan:   {it['fix_plan']}\n  test plan:  {it['test_plan']}")
        print(f"  targets:    {json.loads(it['target_files_json'])}  max diff {it['max_diff_lines']} lines")
        print(f"  success:    {it['success_metric_json']}")
    if it["approved_by"]:
        print(f"  approved by {it['approved_by']} at {it['approved_at']} for {it['fixer_provider']}/{it['fixer_model']}")
    if it["fix_branch"]:
        print(f"  fix branch: {it['fix_branch']}\n  {it['diff_summary']}")
    for t in backlog.list_transitions(item_id)[-5:]:
        print(f"  - {t['at']} {t['from_status']} -> {t['to_status']} ({t['actor_name']}) {t['note'] or ''}")
    for r in ledger.runs_for_item(item_id)[-4:]:
        print(f"  run {r['run_id']} {r['role']} {r['provider']} {r['status']} {r['error'] or ''}")
    return 0


def _providers(check: bool) -> int:
    try:
        s = load_settings()
    except ConfigError as exc:
        print(f"CONFIG ERROR: {exc}")
        return 1
    print(f"allow_remote: {s.allow_remote}")
    for role in ROLES:
        rc = s.roles[role]
        print(f"  {role:<9} {rc.provider}/{rc.model}  fallback={rc.fallback}  cap/week={rc.max_calls_per_week or 'none'}")
        if check:
            for name in [rc.provider, *rc.fallback]:
                try:
                    h = registry.build(name, s.model_for(role, name), s.provider_cfg(name)).healthcheck()
                    print(f"      {name}: {'OK' if h.ok else 'UNAVAILABLE'} - {h.detail}")
                except Exception as exc:  # noqa: BLE001
                    print(f"      {name}: NOT CONFIGURED - {exc}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("list"); p.add_argument("--status")
    for name in ("show", "cleanup", "withdraw", "defer", "reject", "promoted", "approve", "apply", "verify", "plan"):
        p = sub.add_parser(name)
        p.add_argument("item", nargs="?")
        p.add_argument("--operator")
        p.add_argument("--plan-hash")
        p.add_argument("--note")
        p.add_argument("--tag")
        p.add_argument("--fixer-provider")
        p.add_argument("--fixer-model")
        p.add_argument("--force", action="store_true")
        p.add_argument("--dry-run", action="store_true")
        p.add_argument("--pending", action="store_true")
    p = sub.add_parser("providers"); p.add_argument("--healthcheck", action="store_true")
    a = ap.parse_args(argv)

    try:
        if a.cmd == "list":
            for it in backlog.list_items(status=a.status):
                print(f"{it['id']}  {it['severity']}  {it['status']:<17} x{it['occurrence_count']:<3} {it['title'][:80]}")
            return 0
        if a.cmd == "providers":
            return _providers(a.healthcheck)
        if a.cmd == "plan" and a.pending:
            for o in planner.plan_pending():
                print(f"{o.item_id}: {'planned ' + str(o.plan_hash) if o.ok else 'FAILED ' + str(o.error)}")
            return 0
        if not a.item:
            ap.error(f"{a.cmd} needs an item id")
        if a.cmd == "show":
            return _show(a.item)
        if a.cmd == "plan":
            o = planner.plan_item(a.item, dry_run=a.dry_run)
            if o.ok and a.dry_run:
                print(json.dumps(o.plan, indent=2))
            print(f"{'OK' if o.ok else 'FAILED'} via {o.provider}/{o.model}; fallbacks={o.fallbacks}; "
                  f"{o.error or ('plan_hash ' + str(o.plan_hash) if o.plan_hash else '(dry run, nothing stored)')}")
            return 0 if o.ok else 1
        if a.cmd == "approve":
            if not (a.operator and a.plan_hash):
                ap.error("approve needs --operator and --plan-hash (copy it from `show`)")
            s = load_settings()
            fp = a.fixer_provider or s.roles["fixer"].provider
            fm = a.fixer_model or s.roles["fixer"].model
            backlog.approve(a.item, a.plan_hash, operator=a.operator, fixer_provider=fp, fixer_model=fm, note=a.note)
            print(f"{a.item} APPROVED by {a.operator} for {fp}/{fm}. Run: ci_agent.py apply {a.item} --plan-hash {a.plan_hash}")
            return 0
        if a.cmd == "withdraw":
            backlog.withdraw_approval(a.item, operator=a.operator or "", note=a.note)
            return 0
        if a.cmd in ("apply", "verify"):
            if not a.plan_hash:
                ap.error(f"{a.cmd} needs --plan-hash")
            o = (fixer.apply if a.cmd == "apply" else fixer.verify)(a.item, a.plan_hash)
            print(f"{o.status}: {o.message}")
            if o.branch:
                print(f"branch {o.branch}  worktree {o.worktree}")
            if o.awaiting_manual and o.guidance:
                print("\nEdit the worktree using this prompt, then run `verify`:\n\n" + o.guidance)
            if o.ok and o.status == config.READY_FOR_PROMOTE:
                print(f"patch {o.patch_path}\nlog   {o.log_path}\nNext: review, merge {o.branch} into dev, then YOU run scripts/promote.sh")
            elif not o.ok and o.guidance:
                print("\nUse this prompt in the Cursor IDE instead:\n\n" + o.guidance)
            return 0 if o.ok else 1
        if a.cmd == "cleanup":
            print(fixer.cleanup(a.item, force=a.force))
            return 0
        if a.cmd == "promoted":
            if not (a.operator and a.tag):
                ap.error("promoted needs --operator and --tag")
            backlog.mark_promoted(a.item, a.tag, operator=a.operator, note=a.note)
            return 0
        if a.cmd in ("defer", "reject"):
            if not a.operator:
                ap.error(f"{a.cmd} needs --operator")
            to = config.DEFERRED if a.cmd == "defer" else config.REJECTED
            backlog.transition(a.item, to, actor=config.OPERATOR, actor_name=a.operator, note=a.note,
                               extra={"operator_note": a.note} if a.note else None)
            return 0
    except (backlog.BacklogError, fixer.FixerBusy, ConfigError) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
