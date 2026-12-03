# Session Evaluation — Monday, 30-Nov-2026

Read-only review of prod journals (`cubera-gex-cockpit-prod/data/journal`,
`sentinel.db`, `admin_ops.db`) against the NSE official close. Nothing was
changed. The automated checklist already on disk
(`docs/ci-evals/2026-11-30.md`, generated 21:15 IST, overall WARN) is the
pass/fail layer. This note is the desk reading of the same day.

Prod is serving **v5.3.177**. Health this morning (1 Dec, before the open):
`ready=true`, `OFF_SESSION`.

**Calendar.** Not an expiry for any index. Nifty's weekly is **today, Tue
1 Dec**. Bank Nifty's November monthly was 23 Nov, so yesterday's book was
the 29 Dec monthly. Sensex's next weekly is Thu 3 Dec. The blast capture
correctly did not run.

## Headline

Official cash closes match the cockpit's session snapshot and the NSE index
file for 30 Nov.

| Index | Prev close | Open (discovery) | Low | Official close | Change |
|---|---:|---:|---:|---:|---|
| Nifty | 25,607.20 | 25,785.70 | 25,729.65 | 26,150.55 | +543.35 (+2.12%) |
| Bank Nifty | 63,040.90 | 63,574.45 | 63,478.75 | 64,787.15 | +1,746.25 (+2.77%) |
| Sensex | 83,339.26 | 83,979.03 | 83,767.00 | 85,021.02 | +1,681.76 (+2.02%) |

All three closed at the high of the day. All three opening gaps stayed
**unfilled** (the lows never got back to the previous close). Discovery at
09:08 matches the NSE open on every index.

The cash chain did not walk up to those closes. It spent the afternoon in a
band, then jumped once:

| Index | Chain spot, 13:30–15:20 | First print of the official close |
|---|---|---|
| Nifty | 25,917 – 25,981 | **15:30:20**, straight to 26,150.55 |
| Bank Nifty | 63,847 – 64,223 | **15:30:26**, straight to 64,787.15 |
| Sensex | 84,480 – 84,673 | **15:29:21**, to 85,021.02 |

After that print the spot was held (`spot_held_s` up to 14 minutes,
`spot_stale=true`) through 15:39. The 5-minute timeseries, which stops at
15:22 / 15:27, never recorded the jump. A backtest that reads
`timeseries/<SYM>/2026-11-30.csv` sees a day that topped at 25,978 / 64,207 /
84,673.

The December futures (Nifty and Bank Nifty 29 Dec, Sensex 31 Dec) were
already ahead of the cash chain through the afternoon. Nifty's future was
about 120 pts above the chain from 13:30 (about 26,050–26,120 against a chain
under 25,982) and finished at 26,157, basis about +7 to the official close.
Bank Nifty's future finished near 64,400, about 370 pts under the official
cash close.

**Verdict in one line.** The plumbing was the cleanest session since the
26 Nov outage: chain cadence held, readiness was honest, the digest was
sealed before the open, and commentary was actually rewritten. The miss is
the close. The cash chain jumped to the official settle in one print at
15:30, the timeseries does not contain that print, and the Nifty call watch
expired 20 seconds before it.

---

## Reliability scorecard

| Metric | Value | Notes |
|---|---|---|
| Process version | **v5.3.177** | Health and the CI eval agree |
| Ready minutes | **361 / 361**, burn 0% | All `OK`. No `CHAIN_DEGRADED` |
| Chain publishes | **752 per index** in 09:15–15:30, max gap 1 min | 2,364 for the whole day including pre-open |
| Fetch time | p50 **3.3 s**, max 18.9 s | 15 Nifty fetches over 10 s. 26 Nov p50 was ~30 s of gate wait |
| Degraded serves | **0** flagged on `chain.published` | |
| Spot held > 30 s | **89** publishes | 47 Nifty, 46 Bank Nifty, 48 Sensex, almost all in the 15:00 hour, on the closing print |
| Timeseries | 49 / 46 / 45 rows, one `stale` row each | Inside the usual 44–52 band. Last rows are the pre-jump chain spot |
| Watchdog restarts | 0 | |
| `process.started` | 70 | The 2-second restart flood from 25 Nov is gone |
| Slow HTTP | 53: `/api/cockpit-data` 27, `/api/liquidation` 9, `/api/go/decision` 5 | One 404 on `/api/admin/ci/overview` at 02:24, off session |
| Book stale | 4, all before 08:39 | Not in the session |

### What the close did to the tape

From 13:30 the published Nifty chain spot never left 25,917–25,981, with the
26,000 call wall above it, and 14 of 49 timeseries rows in that stretch are
`NEGATIVE` (put-heavy under `short_call_short_put`). At 15:30:20 the same
feed printed 26,150.55 and then held it. Bank Nifty did the same at 15:30:26
(64,787.15). Sensex's jump landed at 15:29:21, just inside the cash session.

The 5-minute logger writes the published book and skips a row when the spot
has not moved. It never saw a second print after the jump, so the journal a
replay would trust ends 170 / 580 / 350 pts below the official close.

The Sensex session snapshot stored that close with `prev_close` empty and
both walls back at 84,000 (`session-close:dhan:shared-gamma`). The 15:27
timeseries row still had the call wall at 86,000.

---

## Premarket

| Item | Value | Notes |
|---|---|---|
| Discovery | 09:08:11 / 09:08:20 / 09:08:14 | Spot equals the NSE open |
| Regime | Nifty `SHORT_GAMMA_WALL_TEST` at the 25,800 call strike · Bank Nifty `GAP_UP_INTO_POS_GAMMA` · Sensex `GAP_UP_RUNAWAY` | Favored plays: watch the call strike / map only, no fade / watch the gap |
| Gap fill | All **UNFILLED** | Correct against the session lows |
| Path score | Bank Nifty `MAP_OK` 100 (MFE +1,213, MAE −79) · Nifty `HOLDING` 93.6 (MFE +365, MAE −43) · Sensex `HOLDING` 96.8 (MFE +1,042, MAE −154) | Nifty was `INVALIDATED` for one checkpoint at 09:15, then recovered |
| Digest | Sealed **09:00:07**, genai `gemma4:12b`, 13 events, `HIGH_SHOCK`, overnight impact 19 | Before the open. 26 Nov sealed at 13:13 |
| Pre-open opens | A second `store_open` showed up (Nifty 25,839.25, Bank Nifty 63,326.2, Sensex 84,093.24) and lost to the discovered open | These are pre-open prints, not the previous session's open |

Bank Nifty's put wall stayed 65,000 and the call wall 66,000 all day, both
above spot. The close at 64,787 is 213 pts under that put wall. That is the
same December-monthly concentration checked by hand on 26 Nov, not a new
strike-window bug.

Path distances are measured against the opening walls. Nifty's settle line
says +351 pts versus the 25,800 call wall. By the afternoon the tape's call
wall had moved to 26,000, and the official close is 151 pts above that.

---

## Sentinel tape / order flow

The tape is the December future, not the weekly.

| Symbol | 1-min bars | Span | Max gap | Signals | Targets | Stopped | Hit rate |
|---|---:|---|---:|---:|---:|---:|---:|
| Nifty | 376 | 09:15–15:30 | 1 min | 26 | 18 | 4 | **69%** |
| Sensex | 373 | 09:15–15:30 | 2 min | 26 | 13 | 9 | 50% |
| Bank Nifty | 375 | 09:15–15:30 | 2 min | 31 | 10 | 17 | 32% |

- The tape held the whole session. There were **40 silence resyncs, all on
  Sensex**, spread from 10:00 to 15:00. They completed: the Sensex bar gap
  never exceeded 2 minutes. The CI checklist flags the resync count, not a
  hole.
- Bull reads worked on an up day. Nifty `CVD_DIVERGENCE_BULL` 9 of 10,
  `CONTINUATION_BULL` 6 of 10, `EXHAUSTION_DOWN` 3 of 3. Sensex
  `CONTINUATION_BULL` 9 of 13. Bank Nifty `CVD_DIVERGENCE_BULL` 6 of 7.
- Bear reads did not. Bank Nifty `CVD_DIVERGENCE_BEAR` **0 of 10**, all
  stopped. Every bearish type on Nifty and Sensex stopped out.
- Closing CVD: Nifty +787k, Bank Nifty +54k, Sensex +6.8k. The order-flow
  bias stored on the auction row is "net buyers" on all three, taken from
  the future.

One day, 83 signals. A reliability check, not a verdict.

---

## GO / recommendations

### GO desk

Paper book, 1 lot, after costs. No row left open, including prior days.

| Book | Trades | Wins | Net |
|---|---:|---:|---:|
| Desk structures (in `go_open`) | 7 | 6 | **+₹26,491** |
| Sentinel paper | 19 | 10 | **+₹8,357** |
| Total | 26 | 16 | **+₹34,848** |

| Entered | Symbol / strategy | Exit | Net ₹ |
|---|---|---|---:|
| 09:16 | SX ICEBERG_FADE | SESSION_END 15:40 | +8,495 |
| 09:59 | SX RATIO_REVERSAL | SESSION_END 15:40 | +5,898 |
| 10:04 | SX STRIKE_BREAK | SESSION_END 15:40 | +8,385 |
| 12:26 | NF ICEBERG_FADE | HARD_STOP 13:21 | **−2,281** |
| 13:21 | NF VOL_DISPERSION | SESSION_END 15:40 | +2,540 |
| 14:22 | NF ICEBERG_FADE | SESSION_END 15:40 | +2,866 |
| 15:26 | NF STRIKE_BREAK | SESSION_END 15:40 | +587 |

- The P&L is three Sensex longs from the first hour, held to the close, plus
  two afternoon Nifty longs. The one loser is the 12:26 Nifty fade, and the
  35% pre-trail hard stop capped it. It did not bleed to the close the way
  the 25 Nov `VOL_DISPERSION` did.
- No entry after the 15:30 cutoff, no sub-rupee premium. `go_skips` has the
  declines: 8 `opposite_side_open`, 1 `after_entry_cutoff`.
- FIRE emits were 54 and stages 7. The skip log explains 9 of the other
  emits; the rest are repeat emits of a decision that was already staged or
  already skipped.

### Recommendations

| Item | Value |
|---|---|
| Triggered | **363** (Bank Nifty 128 · Sensex 124 · Nifty 111) |
| Outcomes | EXPIRED 166 · INVALIDATED 69 · TGT1 55 · TGT2 47 · SL 26 |
| Target vs stop | **102 of 128 (80%)** of the rows that hit a target or a stop were targets |
| Last trigger | 15:32 |
| Stale ACTIVE from earlier days | **0** |
| Refusals | 3, all "Missing session VWAP", none after the open |
| Sentinel trade recs | 16: TARGET 6 · SPOT_INVAL 8 · EXPIRED 2 |

The book is closed. Nothing is stuck ACTIVE.

---

## Session commentary

| Item | Value |
|---|---|
| Entries | **105** (Sensex 46 · Nifty 34 · Bank Nifty 25) |
| Text source | genai **85** (96%) · heuristic 4 · unlabelled 16 (the alert cards) |
| Corrections | 0 |
| Phases | morning 32 · afternoon 25 · midday 17 · MARKET_ALERT 16 · closing 13 · opening 2 |

The narrator ran. 26 Nov produced one genai card and 107 crashes. A
line-by-line audit like 25 Nov was not repeated.

One card is stale. At **09:12** the desk logged "WATCH EXPIRED · PUT WATCH ·
SENSEX (triggered 2026-11-27 11:36)". That episode was already stamped
resolved on Friday 27 Nov at 15:30, with `resolve_spot` 0. Monday's open
announced it again.

---

## Target engine

`target_runs` for 30 Nov: **0**. The engine was not asked. Same as a
non-expiry day with no one at the tool.

---

## CALL / PUT chase

Five episodes, all opened on 30 Nov. `side` matched `stance` on every one.
None opened in `PINNED`. None was still active after 15:30. That part of the
25 Nov fix is holding.

| Episode | Trigger | Source / zone | Target / kill level | Card's kill text | Result |
|---|---|---|---|---|---|
| SX CALL | 09:48 @ 84,146 | WALL_CHASE / ABOVE_MAGNET | 84,266 / 84,000 | "back through ₹84,533" | INVALIDATED 10:04, MFE 0, MAE −152 |
| SX PUT | 10:06 @ 83,928 | ALERT_TAPE / BELOW_MAGNET | 83,748 / 84,520 | "back through ₹84,520" | INVALIDATED 13:38, MFE +55, MAE **−667** |
| SX CALL | 10:34 @ 84,201 | WALL_CHASE / ABOVE_MAGNET | 84,321 / 84,000 | "back through ₹84,530" | **TARGET_HIT** 12:04, MFE +133, MAE −19 |
| SX CALL | 12:10 @ 84,377 | WALL_CHASE / ABOVE_MAGNET | 84,497 / 84,257 | "back through ₹84,740" | **TARGET_HIT** 13:38, MFE +218, MAE −24 |
| NF CALL | 13:17 @ 25,946.5 | ALERT_TAPE / TEST_CALL | 26,006.5 / 25,896.5 | "back through ₹26,026" | EXPIRED 15:30:00, MFE +15, MAE −30 |

Two of the three Sensex call chases hit. The targets were about 120 pts
away and the chain actually traded through them. The 09:48 call was
invalidated in 15 minutes without ever going green. The 10:06 put was a
fade of a gap-up day and gave back 667 pts before the kill.

The Nifty call is the one the close broke.

- Trigger text says "5-minute hold above ₹26,000". The spot it stored is
  25,946.5, which is the chain, and the chain did not trade 26,000 until
  the 15:30:20 print.
- The number that is tested, `kill_level` 25,896.5, is not the number on
  the card. The card says "back through ₹26,026". The same split is on
  three of the Sensex cards (kill level 84,000 or 84,257, card text
  ₹84,530–₹84,740).
- It was resolved at **15:30:00** with `resolve_spot` still **25,946.5**,
  the entry print. MFE stopped at +15, so the tracker had already stopped
  following the chain (the chain itself reached 25,981, which would have
  been +35). The official close, 26,150.55, printed on the chain at
  **15:30:20**, twenty seconds later, 144 pts through the 26,006.5 target.

Scored on the chain the watch could see, the target was not hit. Scored on
the official close, it was. The deadline and the closing print are 20
seconds apart, and the deadline won.

---

## Scorecard

| Dimension | Rating | Notes |
|---|:---:|---|
| Reliability | **Good** | 361 ready minutes, 3.3 s fetches, no degraded serves. The close is a tape-completeness miss, not an outage |
| Premarket | **Good** | Discovery matches NSE. Digest sealed at 09:00. Gaps correctly left unfilled. Nifty thesis flickered at 09:15 |
| Order flow / tape | **Good** | Full session, Nifty signals 69%. 40 Sensex resyncs, no hole |
| GO desk | **Good** | +₹34.8k, the hard stop fired once, nothing left open, skip reasons are logged |
| Recommendations | **Good** | 363 triggers, book flat at the close, 80% of target-or-stop rows were targets |
| Commentary | **Fair** | 85 genai cards. One Friday watch re-announced at 09:12. No line audit this pass |
| Chase alerts | **Mixed** | 2 of 5 hit, sides clean, no pinned opens. Kill text ≠ kill level. The Nifty call expired 20 s before the close that cleared its target |
| Blast / target engine | n/a | Not an expiry. Target engine was not asked |

---

## Follow-ups

1. **Closing print versus the 15:30 watch deadline.** The Nifty (15:30:20)
   and Bank Nifty (15:30:26) official closes landed after the watch expiry
   stamp. The Nifty call's `resolve_spot` is the entry, not the last chain
   print, and not the close. Decide whether a watch open into the close is
   scored on the official settle.
2. **Timeseries ends before the jump.** `timeseries/*/2026-11-30.csv` and
   the OI strike journal top out at the pre-close chain spot. A replay of
   30 Nov will not see 26,150 / 64,787 / 85,021.
3. **Kill text and kill level disagree** on 4 of 5 cards. The tested number
   and the number on the card should be the same number.
4. **Friday's Sensex put was announced again at 09:12**, already resolved
   on 27 Nov with `resolve_spot` 0.
5. **Sensex close snapshot** stored empty `prev_close` and walls back at
   the 84,000 shared strike. The 15:27 tape had the call wall at 86,000.
6. **Bank Nifty future versus cash at the close.** Official cash 64,787,
   December future near 64,400. Worth knowing which one the afternoon book
   was located on. Nifty's future converged; Bank Nifty's did not.
7. **Nifty expiry is today (1 Dec).** Yesterday is the base for the blast
   window. The chain was healthy into 15:29; the thing to watch is whether
   the closing print is a one-minute jump again.
