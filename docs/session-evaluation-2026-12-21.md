# Session Evaluation — Monday, 21-Dec-2026

**Readiness held. One real defect: paper stops fired on stale trigger times.**
Automated CI ([`docs/ci-evals/2026-12-21.md`](ci-evals/2026-12-21.md), 16:05 IST):
**WARN**, 4 findings (P2=3, P3=1), prod at **v5.3.252**. Monday is not an expiry
day for any index, so gamma blast and the target engine did not run. Tomorrow
(Tue 22-Dec) is the Nifty weekly expiry under the project's expiry rule.

Decision-support tooling, not financial advice. Paper trades are 1 lot after
costs. Nothing was auto-executed. Market outcomes are reported, not judged as defects.

## Headline

1. **Readiness held.** 361 minutes: 360 `OK`, 1 `FEED_DOWN` at 15:20:26 (burn 0.28%).
   Chains published NIFTY 788, BANKNIFTY 787, SENSEX 787, max gap 1 minute.
   No scrape-ready minutes and no `chain_degraded`.
2. **Cash-index resync thrash stayed fixed.** The 17-Dec loop was on cash ids.
   Today there were no cash resyncs (17-Dec: 99).
3. **Quiet Sensex futures are still resynced as if the feed were dead (36).**
   33 are `SENSEX-FUT` and 3 are `BANKNIFTY-FUT`. Each trigger had a live tick
   about 1 s old. Trailing gaps were 0–8 min and internal gaps 0–6 min.
   The broker resync returned `ok` and wrote flat, zero-volume minutes. The raw
   archive agrees the contract was quiet: Sensex near-month Full packets
   11:18–11:28 were **4 packets** with a 459 s maximum gap.
4. **Paper stops fired on stale trigger times (defect).** Four recommendation
   ids were re-opened today. `SENSEX_83500_PE` was re-opened 6 times. A re-open
   keeps the old `triggered_at`, so every 5-minute close since that old time is
   checked. Three paper trades were stopped in the same second they opened
   (11:01:02, 11:17:06, 12:06:02). Their combined booked loss is **−₹172.50**,
   all cost, because the exit fell back to the entry premium. The money is small;
   the stop statistics are wrong.
5. **Slow HTTP fell to 69** (17-Dec: 1,234). `/api/admin/session-checklist` is
   now on the slow list: **12 calls**, about 6.3 s each. It is uncached and makes
   live Dhan expiry calls on every request. I added that expiry probe on 14-Dec.
6. **Paper: 22 trades, 10 wins, net −₹5,297.65.** Outcome, not a defect.
   GO emitted 26 `EMIT` and 2 `STAGE`. Skips: opening window 3, counter-flow 2,
   same-side cooldown 2, lunch 1. Exits: SPOT_INVAL 9 (3 of them are the
   same-second false stops above), SESSION_END 6, TARGET 5, HARD_STOP 1, TRAIL_STOP 1.
7. **Sentinel recommendations: 257 triggered, 0 refused.** No expiry-day refusals.

## Automated CI (per the CI eval file)

| Workflow | Verdict | Findings |
|---|---|---|
| Market data tape | WARN | 1 (P3: NIFTY tape, 1 stale row) |
| Order flow (Sentinel) | WARN | 1 (P2: 36 silence resyncs) |
| Topology and SLO | PASS | 0 (P2 slow HTTP is listed under live incidents) |
| Pre-market | PASS | 0 |
| Recommendations | PASS | 0 (CI does not test re-open stops; see defect 1) |
| GO FIRE and paper trading | PASS | 0 |
| Commentary | PASS | 0 (80 entries, 0 banned, 0 near-duplicate, 83.8% GenAI) |
| Wall-chase watch | PASS | 0 |
| Error logs | PASS | 0 (0 error lines) |
| Gamma blast | N/A | not an expiry day |
| Target engine | N/A | on-demand; no runs |

CI's live incidents: P2 burst of slow HTTP responses and P2 Sentinel 1-minute
tape behind the expected count. Tape counts: BANKNIFTY 75 of 76 rows, NIFTY 75
of 76 (1 stale), SENSEX 75 of 76. Max gap 5–6 minutes for the cash indices.

## Pre-open and open

| Time (IST) | Event |
|---|---|
| 09:00:27 | Pre-open digest sealed. Catalyst `LOW`, 8 events, source GenAI. |
| 09:08:04 | BANKNIFTY auction discovered at 63,796.15 (prev close 63,909.6). |
| 09:08:31 | NIFTY auction discovered at 25,730.15 (prev close 25,728.55). |
| 09:09:26 | SENSEX auction discovered at 83,613.89 (prev close 83,654.4). |
| 09:26 / 09:31 / 09:36 | BANKNIFTY `0dte_to_next_monthly` window returned an empty chain (ops log). The other BANKNIFTY window kept publishing; not re-checked for this report. |
| 13:32:50 | One NIFTY OI snapshot marks all 80 of its rows `spot_stale=1` (CI P3). Not yet tied to a chain event. |
| 15:20:26 | The only not-ready minute: `FEED_DOWN` / `feed_not_live`, reason blank. Feed age 12.1 s, ingest 4.0 s. Cause not yet pinned. |
| 15:33–15:34 | Chains marked `spot_stale` after the close (spot held 180–270 s). Post-close, expected. |

## Defect 1: re-opened recommendations keep their old trigger time

Mechanism, from the code and the recommendation store:

- `analytics/sentinel_recommendations.py` `evaluate_sentinel_recommendations_lifecycle`
  checks each completed 5-minute close since `triggered_at` (via `_get_closed_5m_candles`).
- The recommendation id is `srec_{date}_{symbol}_{strike}_{side}`. A later signal
  on the same strike and side re-opens the **same row**. The log says it opened
  again, but `triggered_at` keeps the first value.
- So a re-open is checked against closes that happened before the trade existed.

| Paper trade (opened = closed, same second) | Stop level | Close that breached it | Row `triggered_at` |
|---|---|---|---|
| NIFTY `25650 CE`, 11:01:02 | 25,640.6 | 10:40 FUT 5m close **25,628.0** | 09:53:00 |
| SENSEX `83500 PE`, 11:17:06 | 83,583.35 | 10:55 FUT 5m close **83,610.0** | 10:05:00 |
| SENSEX `83500 PE`, 12:06:02 | 83,515.3 | 10:35 FUT 5m close **83,537.45** | 10:05:00 |

- The exit fell back to the entry premium, so gross is 0 and the cost is
  −₹72.50, −₹50 and −₹50.
- Re-opens today: 18 "Opened" log lines across 10 distinct ids. Re-opened ids:
  `SENSEX_83500_PE` 6×, `NIFTY_25650_CE` 2×, `BANKNIFTY_63400_CE` 2×,
  `SENSEX_83400_PE` 2×.
- **Not checked:** whether the other 6 SPOT_INVAL exits carry the same stale
  trigger, including the `BANKNIFTY_63400_CE` re-opens. CI does not test for this.

## Defect 2: OI-only packets refresh the Sentinel tick clock

- `app/ws_spot_feed.py` `_handle_fut_tick`, OI-only branch (code 5), forwards
  the packet to Sentinel with the last price and OI but no trade.
- `sentinel/feed/live.py` `on_tick` sets `_last_tick_time` before the aggregator
  runs. So an OI-only heartbeat counts as a live tick.
- The 3-minute tip-owned trailing rule then fires on quiet thin futures. The
  broker resync writes zero-volume minutes. That keeps the data honest but adds
  a broker call and a "silence" warning on a live feed.
- **Not yet proven:** how many OI-only packets arrived today. They are not
  archived. The mechanism is established from the code and the 4-packet archive
  window.

## Defect 3: session-checklist is uncached and makes live Dhan calls

- `app/admin/routes.py` `/api/admin/session-checklist` runs `build_session_checklist`
  on every request.
- Its `dhan_expiries` check (`app/session_checklist.py`) calls
  `fetch_expiry_list(sym, force_live=True)` for NIFTY, BANKNIFTY and SENSEX.
  That is three live Dhan calls per request. I added this probe on 14-Dec.
- Today: 12 calls logged slow.
- **Not yet verified:** whether these calls share the Dhan request limiter with
  the chain fetch. If they do, the checklist could slow chain fetches.

## Core lanes

| Lane | Verdict | Evidence |
|---|---|---|
| Readiness | **PASS** | 360 of 361 minutes OK; 1 `FEED_DOWN` at 15:20 |
| Dhan chains | **PASS** | 787–788 publishes per index; BANKNIFTY secondary window empty 3× at open |
| Spot and WebSocket | **PASS** | no scrape; no `chain_degraded` |
| Pre-market | **PASS** | digest sealed 09:00; auctions 09:08–09:09 |
| Cash and FUT 1-minute bars | **PASS** | cash 376 bars each; FUT 375–376 |
| Silence watchdog | **WARN** | 36 FUT resyncs on quiet contracts; cash thrash held at 0 |
| Recommendations and stops | **FAIL (defect 1)** | 3 same-second false SPOT_INVAL; stale `triggered_at` on re-open |
| GO and paper trading | **PASS** | gates behaved; −₹5,297.65 is market outcome |
| Commentary | **PASS** | 80 entries, 0 banned phrases |
| HTTP and UI | **WARN** | http.slow 69 (down from 1,234); checklist uncached (defect 3) |

## Plan (proposed; nothing implemented; needs your approval)

| Sev | Cut | Action |
|---|---|---|
| **P1** | Re-opened recommendation keeps its old `triggered_at` (defect 1) | **Fixed** (local): `save_or_update_sentinel_recommendation` now resets `triggered_at`, `spot_entry`, `option_entry`, `paper_trade_id`, `outcome_ts`, `exit_price`, and `exit_reason` on `ON CONFLICT(rec_id)`. Verified with 3-case 21-Dec replay test (`test_reopened_recommendation_resets_triggered_at_and_ignores_prior_5m_closes`). |
| **P2** | Checklist uncached, with live Dhan expiry calls (defect 3) | Shipped a 5 s TTL + single-flight cache in v5.3.253. **Corrected on 22-Dec:** the slow calls were pre-open (polled about every 65 s, so the cache does not help), and in session the non-owner serve process yields, making `dhan_expiries` a false FAIL. See `session-evaluation-2026-12-22.md` deep-dive C. |
| **P2** | OI-only packets refresh the tick clock (defect 2) | **Fixed** (local): `app/ws_spot_feed.py` tags code-5 OI-only packets with `oi_only=True` and `sentinel/feed/live.py` skips `_last_tick_time` updates on OI-only / code-5 packets. Tested (`test_oi_only_packet_does_not_refresh_last_tick_time`). |
| P3 | BANKNIFTY `0dte_to_next_monthly` empty at open (3×) | Check that the UI shows an honest empty state for that window. |
| P3 | 15:20 `FEED_DOWN` with a blank reason | Surface the feed probe's reason in the readiness reasons. |
| P3 | `book.stale` WARNING logs overnight and before 09:00 | Log once per 5 minutes, or lower to INFO before 09:00. |

## Held / not a defect

- Scrape honesty and the cash-hours guard held.
- The 17-Dec cash-index silence thrash did not recur (0 cash resyncs).
- HTTP slow paths fell from 1,234 (17-Dec) to 69.
- Paper P&L and Sentinel hit rates are market outcomes, not defects.
  (Sentinel hit rates: BANKNIFTY-FUT 31% of 42 scored, NIFTY-FUT 16% of 25,
  SENSEX-FUT 42.9% of 28; 1 signal has no outcome row yet.)
- Pre-open `book.stale` before 09:00 reflects an old NIFTY book. That is honest, not a defect.
