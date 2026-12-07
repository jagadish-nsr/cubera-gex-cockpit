# Session Evaluation — Friday, 4-Dec-2026

Read-only review of prod journals (`cubera-gex-cockpit-prod/data/journal`,
`sentinel.db`, ingest/web logs) against the sealed auction settle. Nothing was
changed. The automated checklist (`docs/ci-evals/2026-12-04.md`, generated
21:15 IST, overall **WARN**) is the pass/fail layer. This note is the desk
reading for **decision efficiency** and **app performance**.

Prod is serving **v5.3.201**. Health at eval time: `ready=true`, `OFF_SESSION`.

**Calendar.** Non-expiry Friday. Nifty weekly was Tue 1 Dec; Sensex weekly was
Thu 3 Dec; Bank Nifty remains on the December monthly.

## Headline

Up day led by Bank Nifty. All three gaps **FILLED**. Auction wrap flags
institutional net buyers on every index.

| Index | Prev close | Discovery open | High / Low (auction) | Settle | Change |
|---|---:|---:|---|---:|---:|
| Nifty | 25,648.50 | 25,677.65 | 25,802.7 / 25,457.2 | 25,698.90 | +50.4 (+0.20%) |
| Bank Nifty | 63,275.70 | 63,285.70 | 64,379.7 / 62,616.0 | 64,118.75 | **+843.1 (+1.33%)** |
| Sensex | 83,367.37 | 83,683.07 | 84,178.4 / 82,962.2 | 83,796.94 | +429.6 (+0.52%) |

Path thesis: Bank Nifty `MAP_OK` **80.6%** · Sensex `MAP_OK` **89.3%** · Nifty
`INCOMPLETE` **50.3%** (put-wall breakdown test invalidated by 11:00 reclaim).

**Verdict in one line.** App reliability was the best day in weeks (0% ready
burn, cockpit-data slow count collapsed from 586 → 11), while desk structure
efficiency stayed weak (−₹5.6k on 0/5) and the paper book was rescued by one
Bank Nifty StrikeSR promote (+₹19.1k). Sensex futures still needed 27 silence
resyncs even with a full 376-bar tape.

---

## Reliability / app performance

| Metric | Value | Notes |
|---|---|---|
| Process version | **v5.3.201** | |
| Ready minutes (09:20–15:20) | **360 OK / 0 not-ready** (burn **0.0%**) | Clean vs 3-Dec 0.56% |
| Chain publishes | **788 / 787 / 788** | Max gap 1 min all three |
| Fetch `network_ms` | p50 **169**, p95 301, max 6.4 s | **0** publishes over 10 s; no `chain.timing` gate-wait rows |
| Spot held > 30 s | **145** (max ~14.5 min) | Mostly close / quiet windows |
| Timeseries | **74 / 74 / 74**, one stale each | Same shape as 3-Dec |
| Watchdog restarts | 0 | |
| Slow HTTP (≥1 s) | **18** total | cockpit-data **11** · status 2 · liquidation 2 · alerts 1 · admin 1 · go/decision 1 |
| Sensex 1m bars | **376 of 376** | Full tape; CI still WARN on 27 silence resyncs |
| HTTP errors | 2 | CI PASS on error logs |
| Live incident | P2 slow-HTTP burst | Folded into CI WARN |

### What improved vs 3-Dec

- `/api/cockpit-data` slow responses: **586 → 11** after the 2 s TTL +
  single-flight steal-slot work promoted in v5.3.198+.
- Gate wait: **absent** today (3-Dec had two ~25 s samples).
- Ready burn: **0%** (3-Dec had two `CHAIN_DEGRADED` minutes).

### What still burned

- **27 Sensex-FUT silence/gap resyncs**, mostly `internal_gap=2m` with tip
  still live (`tick_age` 0–2 s). Bars finished complete (376/376), so this is
  operational noise / broker-hole repair cost, not a missing-tape fail — but
  it is the loudest order-flow finding and a repeating P2.
- Spot-held count (145) is elevated into the close; not a defect by itself.

---

## Premarket

| Item | Value | Notes |
|---|---|---|
| Discovery | 09:08:13 / 09:08:16 / 09:08:27 | Nifty / BN / Sensex |
| Regime | Nifty `PUT_WALL_BREAKDOWN_TEST` · BN `AUCTION_BALANCED` · SX `MODERATE_DRIFT` | Favored: watch put / no book trade / map only |
| Gap fill | All **FILLED** | Correct |
| Path | Nifty `INCOMPLETE` 50.3 · BN `MAP_OK` 80.6 · SX `MAP_OK` 89.3 | Nifty put-strike thesis lost after 11:00 reclaim |
| Digest | Sealed **09:00:23**, genai `llama3.1:latest`, 17 events, `HIGH_SHOCK` | Before the open |
| Shared gamma | Bank Nifty call=put=**65,000** at open | Map location only; settle finished ~881 pts under |

---

## Decision efficiency

### GO / paper book (1 lot, after costs)

**0 open** left. FIRE emits **90**, stages **5** (stage rate **5.6%**). Skips:
4 `opposite_side_open` · 3 `same_side_open`. No late entries, no sub-rupee
buys, no same-second duplicates.

| Book | Trades | Wins | Net ₹ |
|---|---:|---:|---:|
| Desk structures (STRUCTURE / VOL_DISPERSION / ICEBERG) | 5 | **0** | **−5,634** |
| StrikeSR promotes | 2 | 1 | **+17,937** |
| Sentinel paper | 4 | 2 | −314 |
| **Total** | **11** | **3** | **+11,989** |

| Entered | Symbol / strategy | Exit | Net ₹ |
|---|---|---|---:|
| 09:15 | NF STRUCTURE | TIME_STOP 10:00 | −1,471 |
| 09:17 | BN STRUCTURE | SESSION_END 15:40 | −358 |
| 12:18 | NF VOL_DISPERSION | ROTATE_STOP 12:40 | −73 |
| 12:40 | NF ICEBERG_FADE | ROTATE_STOP 13:00 | −1,190 |
| 12:45 | BN StrikeSR PROMOTE 64,000 | **TARGET** 13:15 | **+19,140** |
| 13:00 | NF StrikeSR PROMOTE 25,700 | SESSION_END | −1,204 |
| 13:00 | NF VOL_DISPERSION | TIME_STOP 14:05 | −2,542 |
| 13:08 | BN Sentinel EXHAUSTION_DOWN | TARGET 13:12 | +2,061 |
| 13:11 | BN Sentinel EXHAUSTION_DOWN | SPOT_INVAL 14:25 | −2,500 |
| 13:39 | NF Sentinel EXHAUSTION_DOWN | TARGET 13:42 | +1,322 |
| 13:43 | NF Sentinel EXHAUSTION_DOWN | SPOT_INVAL 13:50 | −1,197 |

**Efficiency read.**

- Desk `go_open` marks never captured the printed MFE: every closed structure
  finished underwater on MAE (e.g. NF VOL_DISPERSION MFE 11.05 / MAE 41.5 →
  TIME_STOP −₹2.5k). Rotate fired twice midday on Nifty and stopped a bleed
  without the 3-Dec-style seven-rotate iceberg thrash.
- Conversion is tight: 90 EMIT → 5 STAGE. That is selectivity, not starvation
  — but the five that staged were the wrong side of a Bank Nifty trend day.
- The one efficient decision was the **12:45 BN StrikeSR 64,000 promote**
  into the afternoon push. Without it the session is a clear desk loss.
- Sentinel `EXHAUSTION_DOWN` paper was 2/4 target, then two `SPOT_INVAL`
  givebacks — fine as tape noise, not a structure thesis.

### Recommendations

| Item | Value |
|---|---|
| Triggered | **527** (front-loaded: 09h 160 · 10h 360 · then quiet) |
| Outcomes | EXPIRED 241 · SL 97 · TGT1 85 · INVALIDATED 61 · TGT2 43 |
| Target vs stop (among resolved) | **128 of 225 (56.9%)** |
| Last trigger | 13:34 |
| Stale ACTIVE | **0** |
| VWAP refusals after open | **0** (3 total refusals, all missing VWAP pre-open shape) |

### Sentinel order flow

| Symbol | 1-min bars | Max gap | Signals scored | Target | Stop | Hit rate |
|---|---:|---:|---:|---:|---:|---:|
| Bank Nifty | 376 | 1 | 75 | 28 | 33 | 37% |
| Nifty | 376 | 1 | 47 | 19 | 24 | 40% |
| Sensex | 376 | 1 | 28 | 11 | 15 | 39% |

Loudest types (targets / stops / n):

- BN `CONTINUATION_BULL` 15 / 16 / 39 — right side of the day, still ~50%
- NF `CONTINUATION_BULL` 8 / 8 / 17
- SX `CVD_DIVERGENCE_BEAR` 3 / 7 / 10 — faded a buyer day
- Exhaustion-down clusters fed the paper book around 13:08–13:43

Closing CVD (futures): Nifty **+72k** · Bank Nifty **+301k** · Sensex **+1.0k**.

### Wall-chase watches

Four episodes; none left active. Sides matched stance.

| Episode | Trigger | Source / zone | Target / kill | Result |
|---|---|---|---|---|
| NF PUT | 09:23 @ 25,581 | ALERT_TAPE / TEST_PUT | 25,521 / 25,730 | **TARGET_HIT** 10:04, MFE +64 |
| SX CALL | 10:50 @ 84,057 | WALL_CHASE / TEST_CALL | 84,100 / **83,937** | INVALIDATED — kill_text says ₹84,457 |
| NF PUT | 15:03 @ 25,716 | ALERT_TAPE / TEST_PUT | 25,656 / 25,890 | EXPIRED @ settle 25,699 |
| NF PUT | 15:34 @ 25,699 | ALERT_TAPE / TEST_PUT | 25,639 / 25,864 | EXPIRED (triggered after session-end stamp) |

Morning put watch worked on the open dip. Sensex call chase was wrong side of
a filled gap that never held the call test. **kill_text ₹84,457 ≠ kill_level
83,937** on that card — same class of stamp bug flagged on 30 Nov.

---

## Session commentary

| Item | Value |
|---|---|
| Entries | **98** (Nifty 52 · Sensex 24 · Bank Nifty 22) |
| Text source | genai **75** (88%) · heuristic 10 · unlabelled 13 |
| Banned / dealer-defend phrasing | 0 |
| Near-duplicates | 0 |

---

## Scorecard

| Dimension | Rating | Notes |
|---|:---:|---|
| App performance | **Strong** | 0% ready burn; cockpit slow 11; no gate wait; full bars |
| Premarket | **Good** | Discovery on time; gap fills correct; BN/SX paths MAP_OK |
| Order flow / tape | **Fair** | Full 376 bars; 27 Sensex resyncs; ~37–40% hit rates |
| GO desk efficiency | **Weak** | 0/5 structures; rotate stopped bleed but no capture of MFE |
| Paper book (all) | **Good** | +₹12k on the BN StrikeSR; without it, desk red |
| Recommendations | **Fair** | 57% target share; front-loaded; book closed clean |
| Commentary | **Good** | 88% genai, no banned phrasing |
| Chase alerts | **Fair** | 1/4 target; Sensex kill_text mismatch; late NF stamp |

---

## Follow-ups

1. **Sensex-FUT internal-gap resync thrash (27×).** Tip was live while
   `internal_gap=2m` kept scheduling broker resyncs. Raise the cool-off or
   require trailing hole > tip-alive before resync — bars were already full.
2. **Desk structure efficiency on trend days.** Five stages, zero wins, MAE
   dominated every `go_open` mark. Review whether STRUCTURE / VOL_DISPERSION
   should soft-veto when BN path is `MAP_OK` and CVD is strongly positive.
3. **Sensex CALL watch `kill_text` ≠ `kill_level`.** 84,457 vs 83,937 on the
   10:50 card. Same family as the 30-Nov mismatch; needs a unit that asserts
   the printed kill equals `kill_level`.
4. **Post-15:30 watch trigger (NF PUT 15:34).** Resolved_at stamped 15:30
   before trigger — ordering bug on the session-end sweep path.
5. **StrikeSR was the real edge today.** Keep that lane visible in the GO
   strip; desk structures alone would have scored the session as a clear miss.
