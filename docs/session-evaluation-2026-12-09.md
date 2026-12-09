# Session Evaluation — Wednesday, 9-Dec-2026

Prod: **v5.3.215** (2255293), live since 8-Dec 19:41 IST — before this open.
Session ran entirely on the post–8-Dec fix stack: hard opening FIRE blackout,
NSE-scrape banner + GO skip (214), stop serving NSE book on Dhan 429 / keep ATM
IV / liquidation off the request loop (215), Sensex never-ticked resync calm,
CONTINUATION_BEAR demotion, Strike S/R hygiene.

Automated CI eval (`docs/ci-evals/2026-12-09.md`): **FAIL**, P1=1, P2=4. No P0.
Not an expiry day for any index.

Decision-support tooling, not financial advice. Every paper number below is a
1-lot simulation after costs; nothing was auto-executed.

## Headline

1. **Paper book +₹8,123 on 17 trades (8 wins).** Smaller book than 8-Dec
   (+₹11k / 29). **Strike S/R carried the day** (+₹6,346 on 2 CE support fades).
   Sentinel +₹5,217 on 10. **GO desk flipped red** (−₹3,440 on 5 stages, 1 win)
   — all TIME_STOP / ROTATE_STOP, no TRAIL capture.
2. **Yesterday’s decision-support gates fired as designed.** Hard
   `opening_auto_fire_window` skipped **5** Sensex FIREs at 09:15–09:17 that
   had `catalyst_clear=true` and **no** plan-text `opening_no_book` — exactly
   the 8-Dec design hole. Counter-flow veto ×3. Same-side / opposite / cooldown
   hygiene intact. **Zero** `book_nse_scrape` skips because scrape never
   served.
3. **Reliability P1 from 8-Dec is closed for this session.** Readiness:
   361 session minutes all `OK`, **0** `BOOK_NSE_SCRAPE`, **0** NSE scrape
   events, **0** chain.published degraded. Dhan gate wait remains the only
   Topology P1 (p50 20.9 s on n=2). Sensex-FUT silence resyncs **11** (was 22
   / 38).
4. **Strike S/R hygiene held** on a thin day (2 ideas). Spot-leg TARGET booked
   **observed** premium; no late mint; no opposite box; entry tiers frozen.
5. **CONTINUATION_BEAR demotion held again — do not reverse.** 30/30 tagged
   `DEMOTED_TYPE`, max score 64, zero ≥65. Forward 15m sum **+1,238 pts**
   (8 tgt / 22 stop) — second soft/up day of left money; keep the multi-day
   review rule.

## Market

| Index | Prev close | Settle | Change | Gap regime | Closing CVD | Bias |
|---|---:|---:|---:|---|---:|---|
| Nifty | 25,935.35 | 25,963.35 | **+28.0 (+0.11%)** | AUCTION_BALANCED | −145,380 | Net sellers |
| Bank Nifty | 64,155.65 | 64,295.95 | **+140.3 (+0.22%)** | AUCTION_BALANCED | −20,554 | Net sellers |
| Sensex | 84,406.94 | 84,507.89 | **+100.95 (+0.12%)** | MODERATE_DRIFT (opening watch) | +3,514 | Net buyers |

Mild up day after 8-Dec’s flat. Pre-open digest sealed HIGH_SHOCK (Fed /
macro headlines) at 09:00; path discovery resealed Nifty as AUCTION_BALANCED
on the prior-session book. Spot held above open on all three into the close
while Nifty/BN futures CVD closed seller-heavy — tape vs cash divergence the
desk had to navigate.

## Reliability / app performance

| Metric | Value | Notes |
|---|---|---|
| Readiness not-ready | 0 / 361 min | CI burn 0% |
| Degraded-but-ready | **0** | 8-Dec: 72 min BOOK_NSE_SCRAPE |
| Chain publishes | 787 / 787 / 787 | Cadence max gap 1 m |
| NSE scrape fallbacks | **0** | 8-Dec: 152 Nifty |
| Slow HTTP (>2 s) | 232 | cockpit-data 106, liquidation 62, go/decision 20 (8-Dec: 857) |
| Dhan gate wait p50 | 20.9 s (n=2) | Limit 5 s — sole Topology P1 |
| Sensex-FUT silence resyncs | **11** | 8-Dec: 22; 7-Dec: 38 |
| `chain.published` degraded | 0 | |
| Error log lines | 0 | |

### What the 8-Dec → 9-Dec reliability fixes did today

- **v5.3.215 — stop NSE book on Dhan 429:** no scrape-served chain; readiness
  stayed OK without painting a green scrape book. The 8-Dec P1 (72 scrape
  minutes as ready) did not recur.
- **Liquidation off the request loop (215):** slow `/api/liquidation` still
  exists (62) but total slow HTTP fell ~4× vs 8-Dec (857 → 232). Partial win.
- **Sensex resync calm (214):** 11 vs 22. Two events logged
  `last_tick_seen=true`, `trailing_gap_min=8` (stuck threshold). Nine still
  omit tick/gap fields — diagnostic coverage incomplete (likely a second
  call path without kwargs).
- **Zero-spot / LKGS:** did not recur (third session).

### What remains broken

1. **P1 — Dhan rate-gate wait.** p50 21 s on two timed samples. Not masked by
   scrape today; still fails Topology SLO.
2. **P2 — Sensex-FUT resync.** 11 is better; bar count 370/376, max gap 3 m.
   Diagnostics incomplete on 9/11 events.
3. **P2 — HTTP slow storm.** Smaller than 8-Dec; still CI-0019 family.

## Paper book

| Source | Trades | Wins | Net ₹ | Notes |
|---|---:|---:|---:|---|
| Strike S/R | 2 | 2 | **+6,346** | Both CE fades at support; BN GOLD+ spot-leg |
| Sentinel | 10 | 5 | **+5,217** | EXHAUST_DOWN +₹3,858; CVD_DIV_BULL +₹1,360 |
| GO desk | 5 | 1 | **−3,440** | 4× TIME_STOP, 1× ROTATE_STOP |
| **Total** | **17** | **8** | **+8,123** | |

No open paper left overnight. No same-second duplicate legs. No late entries
after cash close. One Sentinel signal at 15:37 (Sensex EXHAUSTION_UP) did
**not** mint a recommendation or ML row (post-close gate held; last trigger
13:56).

## Strike S/R deep dive (prod v5.3.215)

### What the ledger did

Only **2** ideas minted (thin reject tape vs 5 on 8-Dec). Both auto-papered,
both closed by session end. Sensex 84500 upper sat PROMOTE/active with 2
rejects and **no** idea — mint proximity / near_steps gate idle, not a cutoff
issue.

| Created | Idx | Level | Tier at entry | tier_now | Idea | Outcome | Target leg | Exit basis | Net ₹ |
|---|---|---|---|---|---|---|---|---|---:|
| 14:00 | BN | 64000 S | GOLD+ | GOLD+ | CE fade | TARGET | **spot** | observed | **+4,579** |
| 14:15 | NF | 25850 S | PROMOTE | PROMOTE | CE fade | SESSION_END | — | last mark | +1,767 |

BN 64000: option entry 1209 → exit 1363.7 on spot target 64200 (spot-leg),
**not** the 1.5× option target 1813.88. Lot 30 × ~₹154 pts → large rupee win.

### Fixes verified live

1. **Honest spot-leg fill.** `meta.target_leg=spot`, `exit_basis=observed`.
2. **Tier freeze.** Entry GOLD+ / PROMOTE unchanged; `tier_now` matches (no
   mid-life upgrade today to stress the freeze).
3. **Mint cutoff.** No mint after 15:25; afternoon mints at 14:00 / 14:15.
4. **Opposite-idea box.** CE fades only at **lower** levels; no R-PE + S-CE
   pair. Sensex upper level had no opposing idea.
5. **SESSION_END labelling.** Nifty closed on last mark (+₹1,767), not as a
   fake TARGET.

### Findings

1. **Session beta again.** Two CE support fades on a mild up day both won
   (mirror of 8-Dec’s PE resistance fades on a soft day). Still not proven
   level skill independent of direction — do not size up.
2. **Bank Nifty lot risk.** One GOLD+ CE was +₹4,579 — same concentration that
   cost −₹3,865 on 8-Dec’s stopped GOLD. Thin sample, fat tails.
3. **Sensex level without idea.** 84500 R PROMOTE active — confirm whether
   near_steps / spot distance correctly withheld mint, or whether a missed
   touch went unlogged.

## Decision-support efficiency gaps — focused deep dive

### Gates that fired (and what they blocked)

| Gate | Fired | What it did |
|---|---:|---|
| `auto:opening_auto_fire_window` | **5** | **New (214).** Sensex RATIO / STRUCTURE / ICEBERG at 09:15–09:17. Scores 78–90. Soft flags included `tape_incomplete`; opening evidence showed `catalyst_clear=true` — plan-text gate would **not** have blocked. |
| `auto:counter_flow_bearish_leg` | **3** | Nifty BUY PE (vs buyer CVD) + Sensex BUY PE ×2. |
| `auto:same_side_open` | 4 | While Sensex VOL_DISPERSION CE was open. |
| `auto:same_side_cooldown` | 1 | After that Sensex stage closed. |
| `auto:opposite_side_open` | 2 | BN CE FIREs blocked while PE VOL_DISPERSION open (then rotated). |
| `auto:book_nse_scrape` | **0** | No scrape book served (215). |
| `auto:opening_no_book` | **0** | Plan text did not carry NO BOOK into soft flags (window covered by clock gate). |
| CONTINUATION_BEAR demotion | **30/30** | All `DEMOTED_TYPE`, score ≤64. |
| Post-cash-close rec refusal | **0 late rows** | Last trigger 13:56; 1 orphan signal at 15:37 with no ML/rec. |

### GO desk (red day — efficiency, not a software defect)

| Time | Idx | Strategy | Score | Size | Exit | Net ₹ | Hold |
|---|---|---|---:|---|---|---:|---|
| 11:34 | NF | VOL_DISPERSION | 83.8 | HALF | TIME_STOP | +487 | ~45 m |
| 11:35 | SX | VOL_DISPERSION | 86.0 | HALF | TIME_STOP | −979 | ~45 m |
| 14:37 | NF | RATIO_REVERSAL | 86.0 | FULL | TIME_STOP | −732 | 15 m |
| 14:45 | BN | VOL_DISPERSION | 82.8 | HALF | ROTATE_STOP | −549 | ~6 m |
| 14:51 | BN | ICEBERG_FADE | 83.3 | HALF | TIME_STOP | −1,665 | 15 m |

Contrast 8-Dec: 5/5 TRAIL_STOP, +₹5,342. Today **no trail armed / captured** —
exits were clock or rotate. Soft flags often carried `lunch_chop` /
`high_shock_catalyst` / `structural_overlap_near`. The desk staged into
chop and timed out. That is an efficiency gap for a later review (trail arm
rate, lunch blackout), not a gate miss: the new opening blackout correctly
kept the 09:15 Sensex cluster off the paper book.

### Opening hard blackout — verified against the 8-Dec hole

On 8-Dec, Nifty WATCH THE CALL STRIKE staged at 09:15 because `opening_no_book`
is plan-text-scoped. Today Sensex opening evidence was
`regime=MODERATE_DRIFT`, `catalyst_clear=true`, soft flags without
`opening_no_book` — and the **clock gate** still skipped five FIREs. This is
the intended behaviour from the 8-Dec plan.

### CONTINUATION_BEAR demotion — counterfactual honesty

| Type | n | Targets | Stops | Σ ret_15m (pts) | Actionable? |
|---|---:|---:|---:|---:|---|
| **CONTINUATION_BEAR** | **30** | **8** | **22** | **+1,238** | **no (demoted)** |
| CVD_DIVERGENCE_BEAR | 22 | — | — | (see CI signal table) | some |
| CVD_DIVERGENCE_BULL | 20 | — | — | | yes |
| EXHAUSTION_DOWN | 6 | — | — | | yes (paper +₹3,858) |

Demotion again left forward pts on the table on a mild up/seller-CVD day.
Stops outnumber targets 22:8; the positive sum is path-dependent. Keep the
cap. Revisit only with a tagged multi-day join (7+8+9 Dec minimum).

Sentinel **paper** that did fire: EXHAUSTION_DOWN +₹3,858 (3/6),
CVD_DIVERGENCE_BULL +₹1,360 (2/4). No CONTINUATION_BEAR paper.

### Recommendations / ML hygiene

- 257 triggers (CI). Status: EXPIRED 181, SL 28, TGT1 24, TGT2 7, INVALIDATED
  17. Target share of resolved 52.5% (market outcome).
- Refusals: 0. Last trigger **13:56**. ML features: 0 after 15:30.
- One Ideas record (Nifty PE STRIKE BREAK) invalidated by 09:41.

### Watch episodes

2 WALL_CHASE (CI PASS): Nifty TARGET_HIT, Sensex EXPIRED. None left ACTIVE.
`skipped_book_degraded` idle (no LKGS / scrape).

## What improved vs 8-Dec

| Gap on 8-Dec | 9-Dec status |
|---|---|
| BOOK_NSE_SCRAPE 72 min as ready | **0 scrape minutes; 0 NSE sources** |
| Opening FIRE before 09:30 on non–NO BOOK plans | **Hard clock gate ×5** |
| Sensex-FUT resyncs 22 | **11** (still P2) |
| Slow HTTP 857 | **232** |
| GO TRAIL green day | GO TIME_STOP red day (outcome, not a regress) |
| Strike S/R 5 ideas | 2 ideas; spot-leg honesty held |
| CONT_BEAR +745 pts demoted | +1,238 pts demoted — still keep |

## Still assumed / VERIFY

- CVD floors for the veto (`STRONG_FLOW_CVD`): Nifty 40k / BN 100k / Sensex 500.
- Opening auto-FIRE blackout ends 09:30 IST; mint cutoff 5 minutes before cash close.
- Who delta-hedges on NSE remains unmeasured.
- Silence-resync events should always carry tick/gap fields (9/11 missing today).

## Plan (9-Dec cuts) — implementing now

| Sev | Cut | Action |
|---|---|---|
| P1 | Dhan gate wait 21–31 s | Cap low-priority chain gate wait at 8s → `DhanChainYield` (keep LKGS) |
| P2 | Silence resync bare events | on_tick path logs tick/gap; live tip uses stuck threshold (same as silence poll) |
| P2 | GO TIME_STOP lunch cluster | Auto-stage skips when soft flag `lunch_chop` |
| — | Sensex 84500 no idea | **Confirmed OK:** promoted at 15:30 (after mint cutoff 15:25); closest futures ~3.3 steps away mid-day |
| — | CONTINUATION_BEAR | Keep demotion; multi-day review still deferred |

### Deferred
- Tagged multi-day CONTINUATION_BEAR outcome join (7+8+9 Dec).
- Broader GO trail-arm rate study beyond the lunch skip.

## Disclaimer

Decision-support tooling, not financial advice. The user confirms all decisions.
