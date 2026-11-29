# Runbook: Ingest heartbeat stale

Status: DRAFT until the operator marks it reviewed.

**Alert fingerprints:** `LIVE|readiness.ingest-heartbeat`

## Symptoms and the exact probe

The external ingest process has not written `data/journal/ingest.heartbeat` for over 90 s while the session is open. Chains stop publishing.

Probe (read-only):

1. `readiness.probes.ingest` in `/api/health` shows `age_s` and `reason`.
2. `ps aux | grep run_ingest` for the process; `logs/ingest.log` tail.

## First five minutes (read-only or gated)

1. Check whether the ingest process is alive and its last log line.
2. If it is dead, restart through `run_prod.sh` (human action). Watch `readiness.probes.chains` recover within 2 minutes.

## Escalation

P0 while the market is open: chains go stale and the book is not live. Tell the desk the book is not live until chains publish again.

## Rollback path

If the stall began after a promotion, roll back with `./scripts/rollback.sh` (human action).

The CI agent observes and proposes. Restarting, rolling back and promoting are human actions.
