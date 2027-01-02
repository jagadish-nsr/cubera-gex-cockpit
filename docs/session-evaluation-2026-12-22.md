# Session Evaluation — Tuesday, 22-Dec-2026

**Readiness held, and the v5.3.253 re-open stop fix is confirmed under real
re-opens. The CI "P1" Dhan gate wait is the expiry-day blast lane taking
priority, not a new fault. The slow-HTTP burst was process-wide and stopped at
13:41, and its cause is not yet attributable. The investigation also found a
defect I introduced on 14-Dec: in session, the checklist reports a false Dhan
entitlement FAIL.** Automated CI
([`docs/ci-evals/2026-12-22.md`](ci-evals/2026-12-22.md), 21:15 IST): **FAIL**,
9 findings (P1=1, P2=8), prod at **v5.3.253**. Tuesday was the Nifty weekly expiry.

Decision-support tooling, not financial advice. Paper trades are 1 lot after
costs. Nothing was auto-executed. Market outcomes are reported, not judged as defects.

## Headline

1. **Re-open stop fix confirmed live.** 24 "Opened" lines, 17 distinct ids,
   7 re-opens on 6 ids (NIFTY `25500 CE` 3×). The stored `triggered_at` moved
   to the latest signal, for example NIFTY `25500 CE` 14:37:00 for the 14:38:01
   re-open. Across 34 paper trades there were **0** same-second exits and
   **0** exits under 10 s.
2. **Readiness held.** 360 minutes: 359 `OK`, 1 `FEED_DOWN` at 14:55:21
   (`feed_not_live`, feed age 15.3 s, ingest 1.7 s), burn 0.28%. Each index
   published twice a minute all session. 0 HTTP errors, 0 error log lines.
3. **Dhan gate waits (CI P1) came from the expiry-day priority lane.** See
   deep-dive A. The NIFTY `current_week` book kept publishing twice a minute.
   Only a 4-call multi-expiry NIFTY fetch ran late (about 20 s).
4. **Slow HTTP: 1,540 events from 08:45 to 13:41, then almost none.** See
   deep-dive B. All routes slowed together, so this is contention, not one
   route's bug.
5. **New defect (mine, 14-Dec): the checklist reports a false entitlement FAIL
   in session.** See deep-dive C.
6. **Silence resyncs: 14, all `SENSEX-FUT`** (21-Dec: 36). Zero cash and zero
   `BANKNIFTY-FUT`. Each had a trade tick under 2 s old, with internal gaps of
   3–5 min or trailing gaps of 8 min. I can't attribute the drop to the
   OI-clock fix: expiry-day volume differs, and the remaining 14 are the
   3-minute tip-owned heal doing what it was built to do.
7. **Paper: 34 trades, 18 wins, net +₹11,448.50.** Outcome, not a defect.
   48 recommendation refusals, all honest (29 0DTE roll-off, 14 missing ATM IV,
   4 capital preservation, 1 missing levels). Gamma blast captured 20 blast
   minutes and 56,296 ticks (13:07–15:29).

## Deep-dive A: Dhan gate wait on NIFTY (CI P1)

What the data shows:

- `chain.timing` is only logged when a chain fetch takes **≥ 20 s**
  (`_CHAIN_TIMING_LOG_MS` in `app/data_access.py`). The 6 events had
  `worker_ms` 20.0–23.2 s, so they are the tail of a fetch that normally
  finishes just under the line. They are not 6 isolated failures. (`ok=false`
  is the event default, not a failed fetch.)
- Each was a **4-call** NIFTY fetch with no `max_expiries`, so every expiry
  in the window. Gate wait was 17.2–20.4 s, about 4.5 s per call. The 8 s
  per-call cap never fired. Each started right after a NIFTY publish at
  about :X4:50 and ended at :X5:10. One (14:55:13) also took a `429`.
- The `/optionchain` budget is one call per ~3.1 s, about 19 a minute, shared
  by every lane in the process that owns the quota (prod ingest).
- **On expiry day the gamma-blast lane runs in that same process**
  (`web_server.py` `_blast_lane`, started by `ensure_blast_lane(..., interval_s=8.0)`).
  It pulls the NIFTY nearest-expiry chain every 8 s with `hi=True`, which takes
  the next gate slot ahead of the window fetcher. That is about 7.5 calls a
  minute with priority. 21-Dec (no expiry) had no `chain.timing` events.
- Publish durations show the same squeeze: 10:00–13:00 p90 was about
  5.7 s per index on 22-Dec, against about 1.7–3.1 s on 21-Dec.

Conclusion: this is the documented trade-off (`data/dhan_live.py` comments:
the blast lane must not be starved on expiry day), now visible. The
`current_week` books were on time. The multi-expiry NIFTY book refreshed about
20 s late on some 5-minute cycles. **Not pinned:** what issues the 4-call fetch on a
5-minute cycle. The `dhan.sync` scheduler is morning-only, and the 5-minute
chain archiver (`bc5e67e`) is only on `feat/chain-archiver-archive-manager`,
not in prod.

## Deep-dive B: slow-HTTP burst (1,540)

| Route (22-Dec) | n | p50 ms | p90 ms | max ms |
|---|---|---|---|---|
| `/api/cockpit-data` | 396 | 3,114 | 8,123 | 12,598 |
| `/api/orderflow-insights` | 365 | 2,791 | 7,527 | 14,336 |
| `/api/strike-heatmap` | 320 | 2,984 | 7,780 | 11,919 |
| `/api/liquidation` | 207 | 3,553 | 7,706 | 11,918 |
| `/api/go/decision` | 45 | 1,511 | 9,261 | 39,413 |

- `/api/cockpit-data` time is in `build` (p50 3.0 s), with `load` tiny (p50 3 ms).
  Every route slowed at once, which points to CPU or lock contention in the
  serve process or on the host, not a per-route defect.
- First slow call 08:45:02; last of the burst 13:41 (9 that minute), then 1 at 13:46,
  2 in the 14:00 hour and 0 after.
- **Two other cockpit servers were running on the same machine all session:** the
  dev tree (`cubera-gex-cockpit`, about 5–5.8k log lines an hour in session,
  running combined-mode lanes: recommendation lifecycle, commentary, chain
  publish; it also logged 578 slow requests between 10:00 and 11:00) and the
  `cubera-gex-cockpit-agy` worktree (about 4–5k lines an hour). Neither changed
  pace at 13:41, so they don't explain the cutoff. They are steady extra load
  on the same CPU. Both were still logging on 23-Dec morning.
- **Not attributable yet:** prod journals keep neither request volume nor
  process CPU, so the 13:41 stop can't be explained from the logs. A polling
  client closing is plausible but unproven.

## Deep-dive C: false checklist entitlement FAIL in session (defect, mine)

- The serve process (`COCKPIT_ROLE=serve`) is launched without
  `CUBERA_DHAN_CHAIN_OWNER` (`scripts/promote.sh`, `run_prod.sh`); only ingest
  owns the chain quota.
- `build_session_checklist` runs `_expiry_entitlement_probe` (my 14-Dec change)
  pre-open **and through the session**. From about 09:07 (`is_chain_ingest_open`),
  a non-owner `_post` raises `DhanChainYield`, `fetch_expiry_list` re-raises it,
  and the probe marks every index missing.
- Reproduced offline (owner lease held by another pid, session window forced
  open): `ok=false`, `reason="no_expiries:NIFTY,BANKNIFTY,SENSEX (token/entitlement?)"`,
  error `DhanChainYield: chain quota owned by ingest …`. No Dhan call is made.
- So in session the `/api/admin/session-checklist` `dhan_expiries` row has
  read **FAIL** with an entitlement hint that isn't true. The checklist
  result isn't journaled, so I can't count how often this showed.
- It also corrects my 21-Dec diagnosis: the slow checklist calls are the
  **pre-open** ones (09:00–09:06, about every 65 s, ~6.3 s each, three real
  expiry-list calls). In session the probe yields instantly. The 5 s cache I
  shipped on 21-Dec does not help a 65 s poll. It is harmless but was the wrong fix.

## Automated CI (per the CI eval file)

| Workflow | Verdict | Findings |
|---|---|---|
| Topology and SLO | FAIL | 4 (P1 Dhan gate p50 18.1 s; P2 slow cockpit-data, orderflow-insights, strike-heatmap) |
| Order flow (Sentinel) | WARN | 1 (14 `SENSEX-FUT` silence resyncs) |
| Market data tape | PASS | 0 |
| Pre-market | PASS | 0 (digest sealed 09:00:30, `HIGH_SHOCK`, 13 events) |
| Recommendations | PASS | 0 (444 triggered, 48 refused) |
| GO FIRE and paper trading | PASS | 0 (34 trades, +₹11,448.50) |
| Commentary | PASS | 0 (120 entries, 0 banned, 1 near-duplicate) |
| Wall-chase watch | PASS | 0 (3 episodes) |
| Gamma blast | PASS | 0 (NIFTY 20 blast minutes, 56,296 ticks) |
| Error logs | PASS | 0 |
| Target engine | N/A | no runs |

CI's live incidents: P2 slow-HTTP burst, P2 cannot verify which tree serves
`:8640`, P2 Sentinel 1-minute tape behind expected count, P2 NIFTY chain waited
over 15 s at the Dhan gate.

## Plan (proposed; nothing implemented; needs your approval)

| Sev | Cut | Action |
|---|---|---|
| **P1** | Checklist false entitlement FAIL in session (deep-dive C) | **Fixed (local, uncommitted).** Ingest now writes the book's `data_source` into the snap meta, and readiness exposes it per index. When the checklist's process must yield the quota, `dhan_expiries` passes only on a fresh, non-degraded, Dhan-sourced book for every index (`owner_book_fresh_dhan`). An NSE scrape, unknown source, stale, degraded or missing book fails with a named reason. Pre-open keeps the live `force_live` probe. Tests in `tests/test_session_checklist.py`. |
| **P2** | Slow-HTTP burst not attributable (deep-dive B) | Journal a per-minute request count per route and the serve process's CPU, so the next burst can be explained. Decide whether the dev and `agy` servers should run during cash hours. |
| **P2** | Dhan gate on expiry day (deep-dive A) | Measure before changing: journal per-lane `/optionchain` calls per minute (blast, window, current week) and find what issues the 5-minute 4-call fetch. Then choose between a 10 s blast beat (6 calls a minute, as the lane's own docstring budgets) and a slower multi-expiry refresh on expiry day. |
| P3 | 14 `SENSEX-FUT` resyncs | Leave. The 3-minute tip-owned heal is working as designed; revisit only if the count climbs. |
| P3 | "Cannot verify which tree serves :8640" | Check the port-owner probe. |

## Held / not a defect

- Re-open stop fix confirmed under 7 real re-opens.
- Cash-index silence thrash stayed at 0.
- Expiry-day gamma blast capture and honest 0DTE refusals worked.
- Paper P&L and Sentinel hit rates (BANKNIFTY-FUT 57.6% of 59, NIFTY-FUT 45.9% of 61,
  SENSEX-FUT 55.6% of 27) are market outcomes.
