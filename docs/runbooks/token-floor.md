# Runbook: Dhan token floor

Status: DRAFT until the operator marks it reviewed.

**Alert fingerprints:** `LIVE|readiness.token`

## Symptoms and the exact probe

The Dhan access token is expired or has under 2 hours left. Chain, spot and feed data stop without it.

Probe (read-only):

1. `/api/health` `readiness.probes.token` shows `hours_left` and `reason`.
2. Admin tab token status (never print the token itself).

## First five minutes (read-only or gated)

1. Refresh the token the usual way before the open, then confirm `hours_left` is above 2.
2. The CI agent only checks `data/.dhan_token` mode and existence; it never reads it.

## Escalation

P0 in session, P1 outside. Without a token the desk has no live book.

## Rollback path

No rollback. Keep a note of the refresh time.

The CI agent observes and proposes. Restarting, rolling back and promoting are human actions.
