# Session Evaluation — Tuesday, 8-Dec-2026

Prod: **v5.3.212** (d94d91d), live since 04:53 IST — before the open. Session ran
entirely on the post–7-Dec fix stack (v5.3.205–212): Dhan zero-spot handling,
Strike S/R tier freeze / mint cutoff / honest fills, counter-flow veto,
opening NO BOOK window, CONTINUATION_BEAR demotion, and the overnight Strike S/R
session-bar / settle patches (208–212).

Automated CI eval (`docs/ci-evals/2026-12-08.md`): **FAIL**, P1=3, P2=7, P3=2.
No P0.

Decision-support tooling, not financial advice. Every paper number below is a
1-lot simulation after costs; nothing was auto-executed. Nifty was **0-DTE**
(weekly Tuesday expiry).

## Headline

1. **Paper book +₹11,038 on 29 trades (15 wins).** Smaller and more balanced than
   7-Dec’s Strike-S/R-dominated +₹38k. GO desk flipped to green (+₹5,342 on 5
   stages, 4 wins). Strike S/R +₹3,357 on 5. Sentinel paper +₹2,340 on 19.
2. **Yesterday’s gates fired as designed.** Counter-flow veto skipped 10 bearish
   FIREs while Nifty CVD closed +577,991. Opening NO BOOK skipped 3 Sensex FIREs
   before 09:30. CONTINUATION_BEAR: 17 signals, all tagged `DEMOTED_TYPE`, max
   score 64, zero ≥65. Post-cash-close recommendation gate: 0 new triggers and
   0 ML rows at/after 15:30 (7-Dec had 28 orphan setups in the F&O minutes).
3. **Strike S/R point-in-time hygiene held.** Entry tiers stayed PROMOTE while
   `tier_now` rose to GOLD on three ideas. Sensex 84900 PE closed on the spot
   leg at the seen premium (492.55), not the 1.5× option target (624.3). No
   opposite-side pair in one strike box. No mint after 15:25.
4. **Reliability P1 is rate-limit, not zero-spot.** Nifty alone fell back to the
   NSE scrape 152 times on Dhan HTTP 429. Readiness spent 72 session minutes in
   `BOOK_NSE_SCRAPE` while still reporting ready. Slow HTTP: 415× `/api/cockpit-data`,
   207× `/api/liquidation`. Sensex-FUT silence resyncs 22 (down from 38 on 7-Dec).
5. **Demotion left money on the table today — do not reverse it on one day.**
   CONTINUATION_BEAR’s 15-minute forward sum was +745 pts (7 targets / 5 stops)
   on a soft afternoon. The demotion was justified by the 3-session −6,425 pts
   tape; one positive day is noise.

## Market

| Index | Prev close | Settle | Change | Gap regime | Closing CVD | Bias | Thesis |
|---|---:|---:|---:|---|---:|---|---|
| Nifty | 25,921.20 | 25,931.20 | **+10.0 (+0.04%)** | SHORT_GAMMA_WALL_TEST, filled | +577,991 | Net buyers | INCOMPLETE |
| Bank Nifty | 64,265.60 | 64,166.95 | −98.7 (−0.15%) | AUCTION_BALANCED, filled | +13,214 | Net buyers | MAP_OK |
| Sensex | 84,478.13 | 84,406.94 | −71.2 (−0.08%) | AUCTION_BALANCED, filled | +6,054 | Net buyers | MAP_OK |

Flat-to-soft day after 7-Dec’s trend-up. Opening plans: Nifty “WATCH THE CALL
STRIKE” (25,900), Bank Nifty and Sensex “NO BOOK TRADE”. Path stayed MAP_OK on
BN/SX; Nifty never left PENDING/HOLDING and scored INCOMPLETE at settle. Nifty
gamma-blast window ran 13:01–15:29 (55k ticks) — expiry concentration, not an
expansion signal.

## Reliability / app performance

| Metric | Value | Notes |
|---|---|---|
| Readiness not-ready | 0 / 361 min | CI burn 0% |
| Degraded-but-ready | 72 min (≈18%) | All `BOOK_NSE_SCRAPE` |
| Chain publishes | 788 / 787 / 788 | Nifty / BN / Sensex; cadence intact |
| NSE scrape fallbacks | **152, all Nifty** | Dhan HTTP 429 |
| Slow HTTP (>2 s) | 857 logged | cockpit-data 415, liquidation 207, go/decision 64 |
| Dhan gate wait p50 | 24.1 s (n=6) | Limit 5 s — P1 |
| Sensex-FUT silence resyncs | 22 | 7-Dec: 38. Still CI-0010 |
| `chain.published` degraded | 0 | NSE scrape is live alternate, not LKGS |
| `chain_spot_origin` | 2211× `dhan_chain` | Zero substitutions today |
| Dhan zero-spot / LKGS | 0 | 7-Dec P0 did not recur |

### What the 7-Dec reliability fixes did today

- **Zero-spot path:** no `dhan.chain_spot_substituted` events; no Sensex LKGS
  window. The adapter’s `spot <= 0` → missing rule had nothing to catch.
- **`chain.published` degraded fields:** present in the schema; unused today
  because the book never went LKGS. Visibility is ready for the next freeze.
- **Sensex retry (v5.3.208):** one failed Sensex chain now retries before LKGS.
  No Sensex chain.failed storm in today’s ops top events.

### What remains broken

1. **P1 — `BOOK_NSE_SCRAPE` still counts as ready.** 72 minutes of Nifty book
   came from the NSE scrape under Dhan 429, and readiness stayed green. The
   cockpit does not surface “this book is scrape, not Dhan” as a hard degrade.
   CLAUDE.md: make state visible.
2. **P1/P2 — Dhan rate gate.** p50 wait 24 s on six timed samples. Expiry-day
   load + 429s is the likely driver; the scrape fallback masks it.
3. **P2 — HTTP slow storm.** Shared across cockpit-data / liquidation / go —
   same family as CI-0019. Stages still thin on many slow rows.
4. **P2 — Sensex-FUT resync thrash.** 22 resyncs after the trailing-gap fix.
   Better than 38, not done.

## Paper book

| Source | Trades | Wins | Net ₹ | Notes |
|---|---:|---:|---:|---|
| GO desk | 5 | 4 | **+5,342** | All TRAIL_STOP; Sensex ICEBERG +₹3,570 |
| Strike S/R | 5 | 4 | **+3,357** | 4 PE fades won; 1 CE fade stopped |
| Sentinel | 19 | 7 | **+2,340** | CVD_DIV_BULL 13 / CONT_BULL 1 / EXHAUST_DOWN 5 |
| **Total** | **29** | **15** | **+11,038** | |

No open paper left overnight. No same-second duplicate paper legs (208’s
duplicate check). No late entries after the cash close.

## Strike S/R deep dive (prod v5.3.212)

### What the ledger did

5 ideas minted, all auto-papered, all closed by session end. Overnight patches
(f0986fd / ca8688d / 4d28da5) settle unpapered ideas and label exit pricing;
today every idea had a paper trade, so those paths were idle but armed.

| Created | Idx | Level | Tier at entry | tier_now | Idea | Outcome | Target leg | Net ₹ |
|---|---|---|---|---|---|---|---|---:|
| 10:15 | BN | 64500 S | GOLD | GOLD | CE fade | SPOT_INVAL | — | −3,865 |
| 10:45 | NF | 26100 R | PROMOTE | GOLD | PE fade | TARGET | option | +2,999 |
| 12:45 | NF | 26050 R | PROMOTE | GOLD | PE fade | TARGET | option | +1,985 |
| 13:15 | SX | 84900 R | PROMOTE | GOLD | PE fade | TARGET | **spot** | +1,477 |
| 14:30 | BN | 64200 R | PROMOTE | PROMOTE | PE fade | SESSION_END | — | +761 |

### Fixes verified live

1. **Tier freeze (00f2c0e).** Three ideas entered PROMOTE and later showed
   `tier_now=GOLD` after extra rejects. Stored `tier` stayed at entry. Tier
   stats by entry: PROMOTE 3/4 targets + 1 session-end green; GOLD 0/1.
   7-Dec’s look-ahead contamination is gone.
2. **Honest spot-leg fill (74f4944 + Bugbot fix d8631f1).** Sensex 84900 PE:
   option target 624.3, spot target 84,700, exit booked **492.55** with
   `meta.target_leg=spot`. Not a fake 1.5× fill.
3. **Mint cutoff.** Sensex 84500 S printed rejects at 15:00 and 15:15
   (PROMOTE, active). No idea was minted into the 15:25–15:40 window. Contrast
   7-Dec’s BN 64100 R at 15:30 left ACTIVE overnight.
4. **Opposite-idea box rule.** No R-PE + S-CE pair inside one strike today.
5. **Session-bar mitigation (overnight).** Detector / mitigate paths are
   constrained to 09:15–15:30 bars (POC gap from the 7-Dec follow-ups).

### Findings (still open)

1. **Directional beta still dominates.** PE fades at resistance went 4/4
   (+₹7,222) on a soft day; the one CE fade at support stopped (−₹3,865). On
   7-Dec (trend-up) it was the reverse: CE 4/4, PE 1/4. Across two days the
   fade side tracks the session, not proven level skill. Do not size up.
2. **Bank Nifty concentration risk remains.** The stopped GOLD CE cost ₹3,865
   (≈ the day’s entire S/R net). Lot 30 × ~₹1,200 premium → large rupee swings
   per idea.
3. **SESSION_END on BN 64200.** Booked +₹761 on last mark, not a target. The
   overnight “assumed exit” labelling should keep this out of target-hit rates;
   confirm the efficiency rollup treats it as session settle, not skill.

## Decision-support efficiency gaps — focused deep dive

### Gates that fired (and what they blocked)

| Gate | Fired | What it did |
|---|---:|---|
| `auto:counter_flow_bearish_leg` | **10** | Blocked Nifty BUY PE / bearish structures while live 1m CVD was buyer-heavy. Earliest 10:49, latest 14:16. Scores 75–98. |
| `auto:opening_no_book` | **3** | Sensex STRUCTURE / ICEBERG at 09:16, 09:21, 09:22. |
| `auto:same_side_cooldown` | 14 | Existing hygiene |
| `auto:same_side_open` | 7 | Existing hygiene |
| CONTINUATION_BEAR demotion | **17/17** | All tagged `DEMOTED_TYPE`, score ≤64. None reached SCOUT (65) or FIRE (75). |
| Post-cash-close rec refusal | **0 late rows** | Last trigger 15:28. ML features matched (0 after 15:30). |

### GO desk (first green day in this review window)

| Time | Idx | Strategy | Score | Net ₹ | MFE (pts) | Hold |
|---|---|---|---:|---:|---:|---|
| 09:15:20 | NF | ICEBERG_FADE | 75.1 | −600 | 12.9 | 23 s |
| 09:16:07 | NF | VOL_DISPERSION | 82.0 | +486 | 32.8 | 3 m |
| 09:59:00 | SX | ICEBERG_FADE | 100 | **+3,570** | 388.6 | ~2 h |
| 10:48:12 | NF | STRIKE_BREAK | 95.0 | +1,025 | 37.6 | ~50 m |
| 13:10:14 | NF | ICEBERG_FADE | 76.3 | +861 | 36.0 | ~5 m |

All five closed on TRAIL_STOP with trail armed. Capture was real on the Sensex
winner (MFE 389 pts). The 09:15 ICEBERG was a scratch that flipped red in under
a minute — tape incomplete soft flag was present (`tape_incomplete` in
soft_flags; today’s bars not yet in the completeness window).

### Opening window nuance (not a bug in the flag, a design limit)

`opening_no_book` only attaches when the opening plan text contains “NO BOOK” /
“MAP ONLY — NO FADE|BOUNCE”. Nifty’s plan was **WATCH THE CALL STRIKE**, so the
09:15 / 09:16 FIREs were allowed. Sensex’s NO BOOK plan correctly blocked three
auto stages until the window. If the intent is a hard blackout of auto FIRE
before 09:30 regardless of plan wording, that rule does not exist today.

### CONTINUATION_BEAR demotion — counterfactual honesty

| Type | n | Targets | Stops | Σ ret_15m (pts) | Actionable? |
|---|---:|---:|---:|---:|---|
| CVD_DIVERGENCE_BULL | 39 | 9 | 27 | **−991** | yes (many ≥70) |
| CONTINUATION_BULL | 33 | 10 | 23 | **−2,650** | mostly capped &lt;70 |
| **CONTINUATION_BEAR** | **17** | **7** | **5** | **+745** | **no (demoted)** |
| CVD_DIVERGENCE_BEAR | 11 | 6 | 3 | +697 | some ≥70 |
| EXHAUSTION_DOWN | 8 | 2 | 6 | −937 | yes |

Demotion prevented acting on a type that was *right* this afternoon. Keep the
cap: the 4+7+8 Dec combined bear-continuation tape was deeply negative before
today. Revisit only after a measured multi-session sample with the demotion
tag in the outcome join — not after one soft day.

Sentinel **paper** that did fire: CVD_DIV_BULL +₹4,384 (5/13), EXHAUSTION_DOWN
+₹122 (2/5), CONTINUATION_BULL −₹2,167 (0/1). No CONTINUATION_BEAR paper —
demotion reached the consumer path.

### Recommendations / ML hygiene

- 313 triggers, last at 15:28. Status mix: TGT1 71, TGT2 28, SL 32, INVALIDATED
  51, EXPIRED 131. Target share of resolved 75.6% (CI; market outcome).
- Refusals: 140. Top reason “Missing ATM IV” ×94 — expected on Nifty 0-DTE when
  the chain scrapes thin; fail-loud, not invented vol.
- **Post-close orphan gap closed.** 7-Dec wrote ML rows for setups that could
  not be acted on between 15:30–15:40. Today: zero.

### Watch episodes

3 WALL_CHASE episodes, none left ACTIVE after the close (CI PASS):

| Time | Idx | Side | Result |
|---|---|---|---|
| 09:34 | SX | CALL | TARGET_HIT |
| 12:03 | SX | CALL | INVALIDATED |
| 15:04 | NF | CALL | EXPIRED at cash close |

No watch armed on a degraded book today (no LKGS). The wall-chase
`skipped_book_degraded` path was idle.

## What improved vs 7-Dec

| Gap on 7-Dec | 8-Dec status |
|---|---|
| Dhan zero spot → fake NSE error / Sensex LKGS 32 min | Did not recur |
| Watch opened on frozen book | No LKGS; no such watch |
| Strike S/R tier look-ahead | Frozen; `tier_now` separate |
| Opposite fade pair in one box | None |
| Mint at 15:30 left ACTIVE | No late mint; BN 64200 settled SESSION_END |
| Spot-leg fill at option target | Sensex booked seen premium |
| Trend-day veto unusable mid-session | Live CVD veto ×10 |
| Opening NO BOOK stuck all day | Cleared after 09:30; Sensex skips only pre-window |
| CONTINUATION_BEAR actionable | Demoted 17/17 |
| Post-close ML orphans | Zero |
| Sensex-FUT resyncs 38 | 22 (better, not fixed) |

## Still assumed / VERIFY

- CVD floors for the veto (`STRONG_FLOW_CVD`): Nifty 40k / BN 100k / Sensex 500.
- Opening window end 09:30; mint cutoff 5 minutes before cash close.
- `ROUND_TRIP_MFE_PCT=0.10`, `SPOT_GAP_STEPS=2`.
- Who delta-hedges on NSE remains unmeasured; walls are concentration, not a
  dealer-defend forecast.

## Plan (Bugbot + 8-Dec eval) — implementing now

Bugbot subagent could not launch this turn; review was done in-session against
the eval cuts and the live code/journals. Findings ranked:

| Sev | Location | Finding |
|---|---|---|
| high | `app/static/js/cockpit.js` ~3098–3104 | `BOOK_NSE_SCRAPE` with `ready=true` is mapped to banner **OK**. 72 scrape minutes looked clean. |
| high | `web_server._go_auto_stage_fire_decide` | Auto-stage does not check NSE scrape source. Nifty FIRE can paper on a scrape book. |
| medium | `web_server._go_auto_stage_fire_decide` + `go_desk.assess_opening_context` | Opening gate is plan-text only. Nifty WATCH THE CALL STRIKE staged at 09:15 with `tape_incomplete`. |
| medium | `sentinel/feed/live.py` `_poll_silent_instruments` | When `last_tick==0`, `silent_sec` stays 0, so a post-sync tip that never receives WS ticks re-trips `trail_gap>=3` every cooldown (~22 Sensex resyncs). Events also omit tick/gap fields. |
| low | Dhan 429 / gate wait | Real load issue; needs budget/backoff work — defer (not a one-line fix). |
| — | CONTINUATION_BEAR | Do **not** un-demote on today’s +745 pts. |

### This pass
1. Cockpit: paint `BOOK_NSE_SCRAPE` as degraded, not OK (ready contract unchanged).
2. GO: skip auto-stage when that symbol’s published book source is NSE scrape.
3. GO: hard clock blackout for auto FIRE before 09:30 IST (beside plan-text flag).
4. Sentinel: never-ticked tip uses the stuck threshold for trail resync; log tick/gap on the event.

### Deferred
- Dhan 429 / gate-wait redesign on expiry mornings.
- CONTINUATION_BEAR multi-day tagged outcome review (keep demotion).

## Disclaimer

Decision-support tooling, not financial advice. The user confirms all decisions.
