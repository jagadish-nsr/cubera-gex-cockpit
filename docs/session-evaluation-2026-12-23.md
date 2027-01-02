# Session Evaluation — Wednesday, 23-Dec-2026

**100% readiness (361 of 361 minutes OK, 0% burn) and zero same-second paper
stops. Automated CI flagged FAIL on the recurring NIFTY 4-call Dhan gate waits
(even on a non-expiry day) and a 2,154-call slow-HTTP burst.** Automated CI
([`docs/ci-evals/2026-12-23.md`](ci-evals/2026-12-23.md), 21:15 IST): **FAIL**,
9 findings (P1=2, P2=7), prod at **v5.3.253**. Wednesday was not an expiry day.

Decision-support tooling, not financial advice. Paper trades are 1 lot after
costs. Nothing was auto-executed. Market outcomes are reported, not judged as defects.

## Headline

1. **Readiness: 361 of 361 minutes `OK` (0.0% burn).** Chains published
   NIFTY 787, BANKNIFTY 786, SENSEX 786 (max gap 1 min). Zero HTTP errors,
   zero stale tape rows, zero scrape-ready minutes.
2. **Re-open stop fix held.** 31 paper trades, **0** same-second exits and
   **0** exits under 10 s. Net paper P&L: **+₹3,446.85** (17 wins / 31 trades —
   market outcome, not judged).
3. **CI P1: Dhan gate waits on NIFTY happened on a non-expiry day too (4 events).**
   At `09:30:10`, `10:45:10`, `12:00:10`, and `12:45:10`, 4-call NIFTY fetches
   waited **17.1–18.2 s** at the gate (`p50=17.5s`, `worker_ms` 20.2–20.4 s,
   `throttled_429=0`). Because Wednesday had no gamma-blast lane, this shows
   the 4-call multi-expiry NIFTY fetch can cross the 20 s threshold even without
   expiry-day blast priority.
4. **Slow HTTP climbed to 2,154** (22-Dec: 1,540). Spread across the day
   (`08: 64, 09: 783, 10: 172, 11: 105, 12: 1, 13: 207, 14: 522, 15: 300`), led
   by `/api/cockpit-data` (534), `/api/strike-heatmap` (437),
   `/api/orderflow-insights` (420), `/api/liquidation` (178),
   `/api/orderbook-heatmap` (117).
5. **Silence resyncs: 22, all `SENSEX-FUT`.** Zero cash, zero `BANKNIFTY-FUT`.
   All 6 bar series (`NIFTY`, `BANKNIFTY`, `SENSEX` cash + FUT) finished
   **376 of 376** bars.
6. **One error log line:** `09:15:07` `sentinel.resync_failed` (`forced sync
   returned False or empty charts` at the open). One CI live incident P1:
   `SENSEX spot is older than 45s` (did not burn readiness).

## Automated CI (per `docs/ci-evals/2026-12-23.md`)

| Workflow | Verdict | Findings |
|---|---|---|
| Topology and SLO | **FAIL** | 4 (P1 Dhan gate p50 17.5 s; P2 slow cockpit-data, strike-heatmap, orderflow-insights) |
| Order flow (Sentinel) | WARN | 1 (P2: 22 `SENSEX-FUT` silence resyncs) |
| Market data tape | PASS | 0 (0 stale rows) |
| Pre-market | PASS | 0 (digest sealed 09:00:34, `HIGH_SHOCK`, 21 events; auctions 09:08) |
| Recommendations | PASS | 0 (283 triggered, 1 refusal, 0 VWAP refusals) |
| GO FIRE and paper trading | PASS | 0 (31 trades, 17 wins, +₹3,446.85) |
| Commentary | PASS | 0 (95 entries, 0 banned, 1 near-dup, 86.4% GenAI) |
| Wall-chase watch | PASS | 0 (3 episodes, all INVALIDATED) |
| Error logs | PASS | 0 (1 error line at 09:15:07) |
| Gamma blast / Target engine | N/A | not an expiry day / on-demand |

## Plan (proposed; nothing implemented; needs your approval)

| Sev | Cut | Action |
|---|---|---|
| **P1** | 4-call NIFTY fetches hit 17–18 s gate wait even on a non-expiry day | Identify what triggers the 4-call NIFTY fetch on 15-min/5-min boundaries (`09:30:10`, `10:45:10`, `12:00:10`, `12:45:10`) and journal per-lane `/optionchain` calls per minute. |
| **P2** | `http.slow` climbed to 2,154 | Same as 22-Dec: journal per-route request counts and serve CPU per minute, and stop the extra dev/`agy` servers during cash hours if they are still running. |
| P3 | `09:15:07` `sentinel.resync_failed` | Single cold-open charts miss; bars still finished 376/376. Monitor. |

## Held / not a defect

- 361/361 readiness minutes OK (0% burn).
- Re-open stop fix held (0 same-second stops across 31 paper trades).
- All 6 Sentinel 1m bar series finished 376/376.
- Paper P&L (+₹3,446.85) and Sentinel hit rates (BANKNIFTY-FUT 30.6% of 62,
  NIFTY-FUT 30.9% of 55, SENSEX-FUT 25.0% of 36) are market outcomes.
