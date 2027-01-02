# Session Evaluation — Thursday, 24-Dec-2026

**Two new defects on Sensex weekly expiry: all three cash 1-minute bar streams
stopped at 12:39 IST (205 of 376 bars) while futures kept running, and SENSEX
gamma blast captured only 18 ticks (15:29–15:29). Slow HTTP hit 2,965.**
Automated CI ([`docs/ci-evals/2026-12-24.md`](ci-evals/2026-12-24.md), 21:15 IST):
**FAIL**, 17 findings (P1=7, P2=9, P3=1), prod at **v5.3.253**. Thursday was
**Sensex weekly expiry**.

Decision-support tooling, not financial advice. Paper trades are 1 lot after
costs. Nothing was auto-executed. Market outcomes are reported, not judged as defects.

## Headline

1. **New P1 defect: all three cash 1m bar streams stopped at 12:39 IST.**
   `NIFTY`, `BANKNIFTY`, and `SENSEX` cash bars each stopped at **205 of 376**
   (`last: 12:39`), while `NIFTY-FUT` (376), `BANKNIFTY-FUT` (376), and
   `SENSEX-FUT` (372) kept writing to 15:30. Not yet root-caused; needs
   investigation of the IDX/cash bar aggregator around 12:39.
2. **Readiness: 358 of 360 minutes `OK` (burn 0.56%).** Two `NOT_READY` minutes
   at `13:03:57` and `13:24:59` (`no_fresh_spot`, `feed_age_s` 0.1 s and 0.7 s),
   plus three CI live incidents for `NIFTY`/`BANKNIFTY`/`SENSEX` spot older
   than 45 s. Chains published NIFTY 787, BANKNIFTY 786, SENSEX 786 (max gap 1 m).
   Zero HTTP errors, zero error log lines.
3. **New P2 defect: SENSEX expiry-day gamma blast capture was partial.**
   Only **18 ticks** (`15:29–15:29`) across 146 blast minutes. Needs
   investigation of why `blast_ticks` missed 13:00–15:28 on SENSEX expiry.
4. **Re-open stop fix held.** 20 paper trades, **0** same-second exits and
   **0** exits under 10 s. Net paper P&L: **−₹5,898.95** (9 wins / 20 trades —
   market outcome, not judged).
5. **CI P1: Dhan gate waits (4 events: 2 NIFTY, 2 SENSEX).**
   - `12:20:11` NIFTY (`calls=3`, `gate_ms=15.2s`, `worker_ms=21.7s`)
   - `12:43:31` SENSEX (`calls=4`, `gate_ms=17.8s`, `worker_ms=21.1s`)
   - `13:03:30` SENSEX (`calls=4`, `gate_ms=18.3s`, `worker_ms=20.6s`)
   - `14:40:15` NIFTY (`calls=4`, `gate_ms=22.9s`, `worker_ms=25.0s`)
   `p50=17.8s`, `throttled_429=0`.
6. **Slow HTTP climbed to 2,965** (23-Dec: 2,154; 22-Dec: 1,540). Sustained all
   session (`09: 74, 10: 306, 11: 405, 12: 523, 13: 640, 14: 483, 15: 493`),
   led by `/api/cockpit-data` (699), `/api/orderflow-insights` (678),
   `/api/strike-heatmap` (577), `/api/liquidation` (191),
   `/api/orderbook-heatmap` (185).
7. **Silence resyncs: 19, all `SENSEX-FUT`.** Zero cash, zero `BANKNIFTY-FUT`.
8. **Recommendations: 265 triggered, 78 refusals** (48 `Missing ATM IV`, 29
   `0DTE near book rolled off`, 1 `Missing call wall/put wall/flip`; 0 VWAP
   refusals). CI P3 flagged that `Missing ATM IV` was 62% of refusals.

## Automated CI (per `docs/ci-evals/2026-12-24.md`)

| Workflow | Verdict | Findings |
|---|---|---|
| Topology and SLO | **FAIL** | 4 (P1 Dhan gate p50 17.8 s; P2 slow cockpit-data, orderflow-insights, strike-heatmap) |
| Order flow (Sentinel) | **FAIL** | 4 (3× P1 cash 1m bars stopped at 12:39; P2 19 `SENSEX-FUT` resyncs) |
| Recommendations | WARN | 1 (P3: 62% of 78 refusals were `Missing ATM IV`) |
| Gamma blast (expiry day) | WARN | 1 (P2: SENSEX capture partial — 18 ticks at 15:29) |
| Market data tape | PASS | 0 (0 stale rows) |
| Pre-market | PASS | 0 (digest sealed 09:00:31, `HIGH_SHOCK`, 21 events; auctions 09:08–09:09) |
| GO FIRE and paper trading | PASS | 0 (20 trades, 9 wins, −₹5,898.95) |
| Commentary | PASS | 0 (120 entries, 0 banned, 5 near-dup, 83.3% GenAI) |
| Wall-chase watch | PASS | 0 (6 episodes: 2 EXPIRED, 2 INVALIDATED, 2 TARGET_HIT) |
| Error logs | PASS | 0 (0 error lines) |
| Target engine | N/A | on-demand; no runs |

## Plan (proposed; nothing implemented; needs your approval)

| Sev | Cut | Action |
|---|---|---|
| **P1** | All 3 cash 1m bar streams stopped at 12:39 IST + `no_fresh_spot` at 13:03/13:24 | **Fixed (local, uncommitted):** Dhan WS stopped delivering `IDX_I` packets at 12:39 while FNO ticks kept the global frame watchdog alive. Added `IDX_SILENCE_RECONNECT_S = 45.0`, `last_idx_tick_epoch`, and `idx_silence_exceeded` in `app/ws_spot_feed.py` to force a reconnect when `IDX_I` goes silent in session. Tested in `tests/test_ws_frame_silence.py`. |
| **P1** | Dhan gate waits (4 events, `p50=17.8s`) | Same as 22/23-Dec: journal per-lane `/optionchain` calls per minute and identify the 4-call caller. |
| **P2** | SENSEX gamma blast capture partial (18 ticks at 15:29) | Inspect `blast_ticks.jsonl` on 24-Dec to see why SENSEX expiry ticks were not captured before 15:29. |
| **P2** | `http.slow` climbed to 2,965 | Same as 22/23-Dec: journal per-route request counts and serve CPU per minute; stop extra dev/`agy` servers during cash hours. |
| P3 | 48 `Missing ATM IV` refusals on SENSEX expiry | Verify whether Dhan omitted ATM IV on SENSEX 0DTE late in the session (honest refusal) or if a parsing bug dropped it. |

## Held / not a defect

- Re-open stop fix held (0 same-second stops across 20 paper trades).
- Zero error log lines, zero HTTP errors, zero stale tape rows.
- Paper P&L (−₹5,898.95) and Sentinel hit rates (BANKNIFTY-FUT 37.8% of 82,
  NIFTY-FUT 35.4% of 82, SENSEX-FUT 77.8% of 36) are market outcomes.
