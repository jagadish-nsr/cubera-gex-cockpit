# Runbook: Ideas VWAP blackout

Status: DRAFT until the operator marks it reviewed.

**Alert fingerprints:** `... Missing session VWAP ...` in the recommendations audit

## Symptoms and the exact probe

After the first 1-minute bar (about 09:16) the Ideas panel still refuses every setup with `Missing session VWAP`. The UI looks healthy while no idea can appear.

Probe (read-only):

1. Admin tab, Session Open Checklist row 8 (`/api/admin/session-checklist`).
2. `/api/admin/session-smoke` reports the VWAP blackout state.

## First five minutes (read-only or gated)

1. Check that the 1-minute bar publisher is running and feeding the recommendation context.
2. Do not lower CONT or VWAP gates to clear the blackout (docs/sli-slo.md). Fix the wiring, never the threshold.

## Escalation

Escalate if it persists 10 minutes after the open. Ideas are decision support; the desk should know they are offline.

## Rollback path

If it began after a promotion, follow promotion-rollback.

The CI agent observes and proposes. Restarting, rolling back and promoting are human actions.
