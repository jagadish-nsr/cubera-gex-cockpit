# Runbook: Spot feed silence

Status: DRAFT until the operator marks it reviewed.

**Alert fingerprints:** `LIVE|readiness.feed-silence`, `LIVE|readiness.spot-stale|<SYMBOL>`

## Symptoms and the exact probe

The header spot or WebSocket feed has stopped updating inside the session (feed tick age over 30 s, spot age over 45 s).

Probe (read-only):

1. `curl -s http://localhost:8640/api/health | python3 -m json.tool` and read `readiness.probes.feed` and `probes.spots`.
2. Admin tab, Session Open Checklist: is the token row red? A dead token silences the feed.
3. Read `logs/ingest.jsonl` and `logs/web.jsonl` for `ws` errors (read-only).

## First five minutes (read-only or gated)

1. Confirm the token has at least 2 hours left (see token-floor).
2. If only the WebSocket is down, REST spot fallback keeps the header live; the header spot source shows `rest`. Do not restart during the session unless the feed stays down for over 2 minutes.
3. A restart of prod is a human action (`run_prod.sh`). The CI agent never does it.

## Escalation

Escalate when spot stays silent over 2 minutes in session, or when the token is dead. Treat the book as stale until it recovers.

## Rollback path

No code change involved. If it began right after a promotion, follow promotion-rollback.

The CI agent observes and proposes. Restarting, rolling back and promoting are human actions.
