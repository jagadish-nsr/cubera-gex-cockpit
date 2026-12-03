# Session Evaluation — Thursday, 3-Dec-2026 (Sensex expiry)

Read-only review of prod journals (`cubera-gex-cockpit-prod/data/journal`,
`sentinel.db`, `admin_ops.db`, blast ticks) against the NSE official close.
Nothing was changed. The automated checklist
(`docs/ci-evals/2026-12-03.md`, generated 16:05 IST, overall **FAIL**) is the
pass/fail layer. This note is the desk reading.

Prod is serving **v5.3.194**. Health at 19:32: `ready=true`, `OFF_SESSION`.

**Calendar.** Sensex weekly expiry (Thursday). Nifty's weekly was Tue 1 Dec.
Bank Nifty is on the December monthly. This is the second Sensex blast since
the 26-Nov WebSocket work; the capture ran and recorded ticks.

## Headline

Official cash closes match the cockpit settlement spots.

| Index | Prev close | Open | High | Low | Close | Change |
|---|---:|---:|---:|---:|---:|---|
| Nifty | 25,670.00 | 25,779.85 | 25,820.00 | 25,480.75 | 25,648.50 | −21.50 (−0.08%) |
| Bank Nifty | 63,785.55 | 64,027.60 | 64,086.95 | 62,923.95 | 63,275.70 | −509.85 (−0.80%) |
| Sensex | 83,630.69 | 84,133.80 | 84,176.95 | 83,001.21 | 83,367.37 | −263.32 (−0.31%) |

Gap-up open, fill, and a two-way fade into the RBI policy eve. All three gaps
**FILLED**. Sensex path thesis went from HOLDING to INVALIDATED once the gap
filled and the call-strike hold failed. Nifty path scored `MAP_BREACH`
(efficiency 3.9%). Bank Nifty stayed `MAP_OK` with path efficiency 75% even
though price never extended the open (MFE 0, MAE −864).

Unlike 30 Nov, there was no single 15:30 jump. The 15:00–15:30 published spots
walked into the settles (Nifty last tape 25,613.7 vs settle 25,648.5; Bank
Nifty 63,164 vs 63,276; Sensex 83,391 vs 83,367).

**Verdict in one line.** Sensex expiry day did what it should on the blast
lane (83,989 ticks, pin compress into 83,400), and the put watches were the
right side of a filled gap-up (5 of 7 target hits). The desk paper book
churned: nine Sensex iceberg fades in the first hour rotated out for a net
near flat, and the CI agent correctly failed the session on rate-gate wait and
a thin Sensex futures tape.

---

## Reliability scorecard

| Metric | Value | Notes |
|---|---|---|
| Process version | **v5.3.194** | |
| Ready minutes | **358 OK / 2 CHAIN_DEGRADED** (burn 0.56%) | Readiness told the truth on the two degraded minutes |
| Chain publishes | **752 per index** in session, max gap 1 min | Continuous |
| Fetch time (`network_ms`) | p50 **222 ms**, max 27.5 s | 18 publishes over 10 s |
| Gate wait (`chain.timing`) | **2 samples**, p50 **24.6 s**, max 27.2 s | CI P1. HTTP itself was ~256 ms; the wait was the gate |
| Spot held > 30 s | **92** | Mostly close window; max held ~15 min |
| Timeseries | **74 / 74 / 74** rows, one stale each | Best completeness in weeks (30 Nov was ~45–49) |
| Watchdog restarts | 0 | |
| Slow HTTP | **1,286**: cockpit-data 586 · liquidation 160 · go/decision 137 · status 132 | Live incident also flagged |
| Sensex 1m bars | **354 of ~376** expected | CI P1. 18 gaps of 2–3 min. 8 silence resyncs, all Sensex |
| Blast WS | **83,989 ticks**, 13:04–15:39 | Timestamps in IST wall range (no −5:30 shift) |
| Error log lines | 0 distinct in the CI scan | |

### What burned

The Dhan gate showed up again, but as a thin sample: only two `chain.timing`
rows, both with ~25 s of gate wait and a ~0.25 s HTTP. Most publishes were
fast (p50 222 ms), so the session was not a 26-Nov-style all-day queue. The
two `CHAIN_DEGRADED` readiness minutes and the live LKGS alert on Sensex sit
on that same cluster.

`/api/cockpit-data` being slow 586 times is still the loudest HTTP number.
Not investigated this pass.

---

## Premarket

| Item | Value | Notes |
|---|---|---|
| Discovery | 09:08:05 / 09:08:15 / 09:08:25 | Matches NSE opens |
| Regime | Nifty `GAP_UP_INTO_POS_GAMMA` · Bank Nifty `MODERATE_DRIFT` · Sensex `CALL_WALL_BREACH_SQUEEZE` | Favored: map only / map only / watch hold above call |
| Gap fill | All **FILLED** by 10:00 | Correct |
| Path | Nifty `MAP_BREACH` 3.9 · Bank Nifty `MAP_OK` 75 · Sensex **FAIL** 7.7 | Sensex call-strike hold broke after the fill |
| Digest | Sealed **09:00:42**, genai `gemma4:12b`, 12 events, `HIGH_SHOCK`, impact 22 | Before the open |
| Sensex snapshot `prev_close` | Stored **83,548.20** on the close row | Auction / NSE prior close is **83,630.69**. Off by ~82 pts |

Bank Nifty walls stayed at the shared 65,000 strike all day (and the close
snapshot flags `shared-gamma`). Spot finished ~1,724 pts under that wall.

---

## Sentinel tape / order flow

| Symbol | 1-min bars | Max gap | Signals | Targets | Stopped | Hit rate |
|---|---:|---:|---:|---:|---:|---:|
| Bank Nifty | 376 | 1 | 37 | 15 | 20 | 41% |
| Sensex | **354** | 3 | 38 | 14 | 24 | 37% |
| Nifty | 376 | 1 | 56 | 11 | 42 | **20%** |

- Down day. Bear types dominated the firehose. Nifty `CONTINUATION_BEAR` was
  **2 of 31** targets (28 stopped) — the noisiest single type today.
- Better reads: Sensex `CONTINUATION_BEAR` 10 of 23 · Bank Nifty
  `EXHAUSTION_DOWN` 3 of 5 · Nifty `ABSORPTION_BULL` 4 of 7.
- Closing CVD (futures): Nifty −553k · Bank Nifty −90k · Sensex −5.6k. Auction
  wrap says net sellers on all three.
- Sensex future last bar ~84,013 against cash 83,367. After the weekly
  expiry the near book rolls; treat that basis as a roll, not a cash print.

---

## GO / recommendations

### GO desk

Paper book, 1 lot, after costs. **0 open** left, including prior days.

| Book | Trades | Wins | Net |
|---|---:|---:|---:|
| Desk structures | 14 | 5 | **+₹1,061** |
| Sentinel paper | 10 | 2 | **−₹500** |
| Total | 24 | 7 | **+₹561** |

| Entered | Symbol / strategy | Exit | Net ₹ |
|---|---|---|---:|
| 09:15 | SX VOL_DISPERSION | TRAIL_STOP 09:30 | +1,551 |
| 09:31–10:03 | SX ICEBERG_FADE ×7 | ROTATE_STOP | **−3,646** combined |
| 11:23 | SX RATIO_REVERSAL | TRAIL_STOP 13:21 | **+3,940** |
| 13:22–13:23 | SX ICEBERG_FADE ×2 | ROTATE_STOP | −100 |
| 13:25 | SX ICEBERG_FADE | TRAIL_STOP 13:50 | +841 |
| 15:03 | SX VOL_DISPERSION | TRAIL_STOP 15:03 | −182 |
| 15:21 | SX RATIO_REVERSAL | TRAIL_STOP 15:24 | +109 |

- **Nine ROTATE_STOP exits**, all Sensex iceberg fades in the first hour
  (and two more after 13:22). The rotate rule stopped a bleed but also
  re-staged into the same idea within minutes. That is the day's GO story.
- The one trade that paid was the 11:23 Sensex ratio reversal held into
  the early afternoon.
- Skips are logged: 40 `same_side_cooldown` · 16 `opposite_side_open` ·
  8 `same_side_open` · 1 `after_entry_cutoff`. FIRE emits 111, stages 16.
- No late entries, no sub-rupee buys. Hard-stop / trail / rotate machinery
  all fired.

### Recommendations

| Item | Value |
|---|---|
| Triggered | **426** |
| Outcomes | EXPIRED 213 · TGT1 57 · TGT2 57 · SL 55 · INVALIDATED 44 |
| Target vs stop | **114 of 169 (67.5%)** |
| Last trigger | 14:54 |
| Stale ACTIVE | **0** |
| Refusals | 44: 29 "0DTE near book rolled off" (expected on Sensex expiry) · 7 missing ATM IV · 4 capital preservation · 4 missing walls |

---

## Session commentary

| Item | Value |
|---|---|
| Entries | **144** (Sensex 74 · Nifty 48 · Bank Nifty 22) |
| Text source | genai **103** (94%) · heuristic 7 · unlabelled 34 (alerts) |
| Corrections | 0 |
| Banned / dealer-defend phrasing | 0 |

Narrator ran. One near-duplicate line in the CI check. No line-by-line audit
this pass.

---

## Sensex expiry blast

| Item | Value |
|---|---|
| Window | 13:04–15:39 (157 blast minutes in the CI capture) |
| Score tape | 285 rows: NO_TRIGGER 157 · COILING 120 · **TRIGGERED 8** |
| Max score | **80** at 15:02–15:03 (`GAMMA PIN: COMPRESS` at 83,400) |
| Cover | `cover_frac` ≈ −0.30 on the pin-compress minutes (observed writer cover; not a fade forecast) |
| Ticks | **83,989**, first 13:04:36, last 15:39:59, IST timestamps |
| Settle vs pin | Official close **83,367** vs compress strike **83,400** (33 pts) |
| Near book after expiry | Close snapshot: flip/GEX NULL, source `near-book-expired` | Correct pattern |

The WebSocket path that failed on 23 Nov and was repaired for 26 Nov held.
Timestamps are not shifted. The pin compress into 83,400 is the only
high-score cluster; the cash close finished 33 pts under that strike.

---

## CALL / PUT chase

Seven episodes, all PUT. Side matched stance on every one. None left active
after the session. None opened in `PINNED`.

| Episode | Trigger | Source / zone | Target / kill | Result |
|---|---|---|---|---|
| SX PUT | 09:38 @ 83,890 | ALERT_TAPE / BELOW_MAGNET | 83,710 / 84,540 | **TARGET_HIT** 09:43, MFE +181 |
| SX PUT | 09:52 @ 83,566 | ALERT_TAPE / TEST_PUT | 83,386 / 84,225 | **TARGET_HIT** 10:09, MFE +195 |
| SX PUT | 10:50 @ 83,332 | WALL_CHASE / TEST_PUT | 83,300 / 83,965 | **TARGET_HIT** 11:51, MFE +39, MAE −257 |
| NF PUT | 11:48 @ 25,582 | ALERT_TAPE / TEST_PUT | 25,522 / 25,745 | **TARGET_HIT** 12:10, MFE +60 |
| NF PUT | 12:18 @ 25,530 | ALERT_TAPE / TEST_PUT | 25,470 / 25,701 | EXPIRED 15:18, MFE +12, MAE −87 |
| BN PUT | 13:29 @ 63,193 | ALERT_TAPE / BELOW_MAGNET | 63,043 / 63,585 | EXPIRED 15:30, MFE +17, MAE −117 |
| SX PUT | 13:41 @ 83,391 | WALL_CHASE / TEST_PUT | 83,300 / 84,200 | **TARGET_HIT** 14:53, MFE +109 |

**5 of 7 target hits** on a filled gap-up / down day. Kill text matched
`kill_level` on these cards (the 30-Nov mismatch is not repeating here).
The two expiries never reached their targets; resolve_spot on both is still
the entry print (same stamp pattern as 30 Nov).

---

## Scorecard

| Dimension | Rating | Notes |
|---|:---:|---|
| Reliability | **Fair** | Cadence and readiness good; gate wait P1; 1,286 slow HTTP; Sensex tape thin |
| Premarket | **Good** | Discovery matches NSE; digest at 09:00; gap fills correct; path called the Sensex fail |
| Order flow / tape | **Fair** | Full Nifty/BN tape; Sensex 354/376; Nifty bear continuation 2/31 |
| GO desk | **Weak** | Flat (+₹561). Rotate churn on iceberg fades ate the morning |
| Recommendations | **Good** | Book closed; 67% of target-or-stop were targets; 0DTE refusals expected |
| Commentary | **Good** | 103 genai cards, no banned phrasing |
| Sensex blast | **Good** | WS held, ticks complete, pin compress into 83,400, close 33 pts under |
| Chase alerts | **Good** | 5/7 put targets on the right side of the day; sides clean |

---

## Follow-ups

1. **Sensex iceberg ROTATE_STOP churn.** Seven rotates between 09:31 and
   10:03 on the same structure. Cap re-stage count or widen the same-side
   cooldown when the exit reason is ROTATE_STOP.
2. **Gate wait still fires on expiry afternoon.** Only two timing samples,
   but both ~25 s. Confirm the chain-quota owner lease held through the
   blast lane and that no second process shared the account.
3. **`/api/cockpit-data` × 586 slow.** Profile or cache; this is now a
   recurring CI finding.
4. **Sensex futures tape holes (354/376).** Eight resyncs completed, but
   18 gaps of 2–3 minutes remain on the expiry day that needs the tape most.
5. **Watch `resolve_spot` on EXPIRED** still stores the entry print (BN and
   NF puts today). Prefer last chain print or the settle.
6. **Sensex session snapshot `prev_close`** 83,548 vs auction/NSE 83,630.
7. **Nifty `CONTINUATION_BEAR` 2 of 31.** Worth a type-level review before
   treating it as a sell signal on a choppy fade day.
