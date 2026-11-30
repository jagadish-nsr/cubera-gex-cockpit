# Runbook: Split-brain on :8640

Status: DRAFT until the operator marks it reviewed.

**Alert fingerprints:** `LIVE|topology.split-brain`

## Symptoms and the exact probe

The process listening on port 8640 was started from the dev tree instead of the prod worktree (23-Nov). Prod then serves dev code and data.

Probe (read-only):

1. `lsof -nP -iTCP:8640 -sTCP:LISTEN` then `lsof -p <pid> | grep cwd`: the cwd must be the prod worktree.
2. `curl -s http://localhost:8640/api/health | python3 -m json.tool`: compare `version` with the prod tag.

## First five minutes (read-only or gated)

1. Do not touch dev data. Confirm which tree the listener runs from.
2. Stop the wrong listener and start prod with `run_prod.sh` from the prod worktree (human action).

## Escalation

P0: every number shown could come from dev data. Do not trade off the screen until the listener is correct.

## Rollback path

Nothing to roll back in code. Verify the version afterwards with `/api/health`.

The CI agent observes and proposes. Restarting, rolling back and promoting are human actions.
