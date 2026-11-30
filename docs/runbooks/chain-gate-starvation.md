# Runbook: Chain gate starvation (Dhan 3.1 s gate)

Status: DRAFT until the operator marks it reviewed.

**Alert fingerprints:** `LIVE|readiness.chain-gap|<SYMBOL>`, `LIVE|ops.gate-wait`, `LIVE|readiness.lkgs-degraded|<SYMBOL>`

## Symptoms and the exact probe

Chain fetches wait at the Dhan rate gate instead of at the network, so snapshots age or are served from the last-known-good copy (degraded). On 26-Nov this ran all day while readiness stayed true.

Probe (read-only):

1. `/api/admin/ops`: `external.rate_gate.chain` (`calls`, `limit_per_min`, `wait_p95_ms`).
2. `/api/health`: `readiness.probes.chains.<SYMBOL>.degraded` and `age_s`.
3. `logs/ingest.jsonl`: `chain.timing` events with a large `gate_ms`.

## First five minutes (read-only or gated)

1. Look for a second caller of `/optionchain` (the gate is shared). The gate allows about 19.4 calls per minute.
2. Do not raise limits or remove the gate. A degraded book is not live data: say so.
3. If calls are within the limit but waits stay high, a worker is queued behind a slow fetch; capture the log lines and open a backlog item.

## Escalation

Escalate when any index chain is older than 120 s in session, or a degraded book is shown as live.

## Rollback path

If it started after a promotion, use promotion-rollback.

The CI agent observes and proposes. Restarting, rolling back and promoting are human actions.
