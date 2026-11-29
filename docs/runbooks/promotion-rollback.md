# Runbook: Promotion rollback

Status: DRAFT until the operator marks it reviewed.

**Alert fingerprints:** `release.rollback`, `LIVE|...` incidents in the first session after a promotion

## Symptoms and the exact probe

`rollback.sh` ran and logged a ROLLBACK line in `logs/releases.log`, or a new P0/P1 appeared in the first session on a promoted tag.

Probe (read-only):

1. `tail logs/releases.log` for the PROMOTED and ROLLBACK lines.
2. `curl -s http://localhost:8640/api/health | python3 -m json.tool`: version must match the intended tag.

## First five minutes (read-only or gated)

1. Confirm prod runs the intended tag and passes `/api/health`.
2. List the backlog items that tag carried (`scripts/ci_agent.py list --status PROMOTED`).
3. Mark the affected fixes REGRESSION or reject them with a note so they are not counted as verified.

## Escalation

Escalate any rollback during the session. Record the measured time for the rollback drill (`docs/rollback-drill.md`).

## Rollback path

`./scripts/rollback.sh [tag]` restores the previous release. It is a human action.

The CI agent observes and proposes. Restarting, rolling back and promoting are human actions.
