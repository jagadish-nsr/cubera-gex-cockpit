# Session Evaluation — Thursday, 10-Dec-2026

Prod opened on **v5.3.222** (promoted 08:03 IST). Session therefore ran on the
full post–9-Dec cut stack: Dhan chain gate yield (~8s cap), lunch FIRE
auto-stage skip, silence-resync tick/gap diagnostics, opening clock blackout
`09:15–09:30`, Strike S/R whistle cooldown fix, and lunch clock gate for every
GO mode (Bugbot on v5.3.219 → v5.3.221).

Sensex weekly expiry day (Thursday). Automated CI eval
(`docs/ci-evals/2026-12-10.md`): **FAIL**, P1=4, P2=3, P3=2. No P0.
Cash-session readiness stayed **OK** (376 min); the P1s are Sensex-FUT tape
completeness and folded live LKGS incidents (pre/post cash — see Reliability).

Decision-support tooling, not financial advice. Every paper number below is a
1-lot simulation after costs; nothing was auto-executed.

## Headline

1. **Paper book −₹9,400 on 17 trades (5 wins).** Soft/down day flipped
   yesterday’s winners. **Sentinel −₹9,031** (1/10) — six EXHAUSTION_DOWN CE
   fades into continued selling. **Strike S/R −₹2,390** (2/4) — CE support
   fades paid the session beta. **GO desk +₹2,021** (2/3) was the only green
   book: Nifty STRUCTURE SESSION_END + trail on Sensex MOMENTUM.
2. **9-Dec plan cuts verified live.** Lunch auto-stage skipped **12** FIREs
   (12:39–13:19); opening clock skipped **4** Nifty FIREs (09:15–09:22);
   `gate_wait_cap_*` degraded publishes (no hang, no NSE scrape); silence
   resyncs **4/4** carried tick/gap fields; Strike S/R spot-leg / tier freeze /
   mint cutoff held.
3. **Sensex-FUT tape is the open reliability wound.** Bars **315/376**, max
   gap 5 m, only **4** silence resyncs — diagnostics improved, completeness
   did not. Cash readiness never painted BOOK_NSE_SCRAPE.
4. **CONTINUATION_BEAR demotion held — do not reverse.** 60/60 `DEMOTED_TYPE`,
   max score 64. Forward 15m sum **+1,693 pts** (32 tgt / 22 stop) on a down
   day — third left-money session; keep the multi-day review rule.

## Market

| Index | Prev close | Settle | Change | Gap / digest | Closing CVD | Bias |
|---|---:|---:|---:|---|---:|---|
| Nifty | 25,963.35 | 25,719.45 | **−243.9 (−0.94%)** | HIGH_SHOCK sealed 09:00 | −585,730 | Heavy sellers |
| Bank Nifty | 64,295.95 | 63,888.95 | **−407.0 (−0.63%)** | (same digest) | −16,349 | Sellers |
| Sensex | 84,512.45 | 83,839.77 | **−672.7 (−0.80%)** | Weekly expiry | −1,632 | Mild sellers |

Soft/down day after 9-Dec’s mild up. Pre-open digest sealed HIGH_SHOCK
(Fed/macro) at 09:00; cash auction discovered ~09:08. Seller CVD across all
three futures into the close — the opposite tape of yesterday’s CE-support
wins.

## Reliability / app performance

| Metric | Value | Notes |
|---|---|---|
| Cash-session readiness | **376 OK / 0 not-ready** | One CHAIN_DEGRADED at 15:36 (post cash) |
| BOOK_NSE_SCRAPE minutes | **0** | Third clean session |
| NSE scrape / nse_fallback events | **0** | |
| Chain publishes | 787–788 / index | Cadence max gap 1 m (CI) |
| Degraded chain.published | **5** | All `gate_wait_cap_8.8–10.3s` — yield working |
| Slow HTTP | 172 | cockpit-data 145, liquidation 11 (was 232 / 62 on 9-Dec) |
| Sensex-FUT silence resyncs | **4** | All with tick/gap fields (was 11; 9/11 bare) |
| Sensex-FUT 1m bars | **315 / 376** | P1 — worse completeness than 9-Dec (370) |
| In-session `book.stale` | **0** | 1179 total events are off-session |
| Error log lines | 1 | Single http.error at 00:20 |

### What the 9-Dec → 10-Dec cuts did today

- **Gate wait cap (219/220):** five publishes marked degraded with
  `Live feed error: gate_wait_cap_~9s` instead of multi-tens-of-seconds hangs.
  Still fails the Topology wait SLO, but fail-loud and bounded. No scrape
  fallback.
- **Silence-resync diagnostics (219):** 4/4 events logged `last_tick_seen`,
  `tick_age_s`, `trailing_gap_min=8`, `internal_gap_min`. Stuck-tip path is
  visible. Completeness still burned (315 bars) — diagnostics ≠ fill.
- **Lunch FIRE skip (219) + clock for all modes (221):** 12 directional skips
  in 12:39–13:19 with `lunch_chop` soft flag. Lunch FIRE EMITs were
  directional-only today — structure/writer clock path had no positive
  test case; first post-lunch STRUCTURE stage at **13:38** (after 13:30).
- **Opening clock (218 band fix):** 4 Nifty skips 09:15–09:22 including a
  STRUCTURE strategy_key under directional mode; soft flags had
  `tape_incomplete`, not plan-text `opening_no_book`.
- **Strike S/R whistle cooldown (221):** recommendation alerts minted (7
  level alerts); audio path is client-side — not journal-verifiable.

### What remains broken

1. **P1 — Sensex-FUT tape completeness** (315/376). Resync count fell; bar
   holes did not.
2. **P1 — Dhan gate wait** still exceeds 5 s SLO; now capped/yielded (~9 s
   degraded) rather than unbounded.
3. **P2 — HTTP slow storm** (CI-0019 family); smaller than 8/9-Dec.
4. **P3 — Missing ATM IV refusals** (56/85) + 0DTE roll-off (29) after Sensex
   expiry.

## Paper book

| Source | Trades | Wins | Net ₹ | Notes |
|---|---:|---:|---:|---|
| GO desk | 3 | 2 | **+2,021** | STRUCTURE + MOMENTUM trail; one HARD_STOP |
| Strike S/R | 4 | 2 | **−2,390** | Session beta: S-CE fades lost; R-PE + late S-CE won |
| Sentinel | 10 | 1 | **−9,031** | EXHAUSTION_DOWN CE ×6 into continued sell |
| **Total** | **17** | **5** | **−9,400** | |

No open paper left overnight. No same-second duplicates. No late entries after
cash close. Last rec trigger 15:29 (expiry afternoon — expected).

## Strike S/R deep dive (prod v5.3.222)

### What the ledger did

**4** ideas minted (vs 2 on 9-Dec). All auto-papered and closed. Sensex
**84400 R** PROMOTE swept with 2 rejects and **no** idea — sweep, not a mint
cutoff miss. Afternoon mint at **15:15** (before 15:25 cutoff).

| Created | Idx | Level | Tier at entry | tier_now | Idea | Outcome | Target leg | Exit basis | Net ₹ |
|---|---|---|---|---|---|---|---|---|---:|
| 11:00 | SX | 84300 S | PROMOTE | GOLD | CE fade | SPOT_INVAL | — | observed | **−2,938** |
| 12:30 | BN | 64400 R | GOLD+ | GOLD+ | PE fade | TARGET | **spot** | observed | **+1,214** |
| 12:45 | NF | 25850 S | PROMOTE | PROMOTE | CE fade | SPOT_INVAL | — | observed | **−2,334** |
| 15:15 | SX | 83900 S | PROMOTE | — | CE fade | TARGET | **option** | observed | **+1,669** |

BN 64400: spot-leg TARGET to 64200 at observed premium 901.75 (not a fake
1.5× option print). SX 84300: entry tier stayed PROMOTE on the idea while the
**level** upgraded PROMOTE→GOLD (reject_count 2→4) — freeze held on the
trade row.

### Fixes verified live

1. **Honest spot-leg fill** on BN GOLD+ (`target_leg=spot`, `exit_basis=observed`).
2. **Tier freeze** on the idea (PROMOTE entry while level went GOLD).
3. **Mint cutoff** — 15:15 mint OK; nothing after 15:25 / no 15:30 orphan.
4. **Opposite-idea box** — no R-PE + S-CE pair on the same strike cluster.
5. **Whistle path shipped** — recommendation alerts present; cooldown queue is
   code-covered, not journal-auditable.

### Findings

1. **Session beta inverted vs 9-Dec.** Yesterday CE support fades won on an up
   day; today they lost on a down day. PE resistance fade (+BN) worked with
   the tape. Still not level skill independent of direction — do not size up.
2. **Bank Nifty lot still dominates.** One GOLD+ was +₹1,214; the two CE fades
   totaled −₹5,272. Fat tails unchanged.
3. **84400 upper swept / no idea** — consistent with sweep invalidation, not
   the 9-Dec “84500 idle at cutoff” case.

## Decision-support efficiency gaps — focused deep dive

### Gates that fired (and what they blocked)

| Gate | Fired | What it did |
|---|---:|---|
| `auto:lunch_chop` | **12** | **New (219).** Sensex/Nifty VOL_DISPERSION / RATIO / ICEBERG 12:39–13:19. Scores 79–90. Soft flag present on all 12 (directional). |
| `auto:opening_auto_fire_window` | **4** | Nifty RATIO / ICEBERG / STRUCTURE 09:15–09:22. `tape_incomplete`; no plan-text `opening_no_book`. |
| `auto:same_side_cooldown` | 6 | After Sensex VOL_DISPERSION stage (13:30). |
| `auto:counter_flow_bearish_leg` | 3 | Nifty + Sensex PE legs vs flow. |
| `auto:same_side_open` | 2 | |
| `auto:opposite_side_open` | 1 | |
| `auto:book_nse_scrape` | **0** | No scrape book. |
| `auto:opening_no_book` | **0** | Clock gate covered the opening band. |
| CONTINUATION_BEAR demotion | **60/60** | All `DEMOTED_TYPE`, score ≤64. |

### Lunch skip — did the Bugbot structure/writer hole matter today?

Lunch FIRE EMITs were **23 directional / 0 structure / 0 writer**. The soft-flag
gap Bugbot found on v5.3.219 had **no positive structure/writer FIRE** inside
11:00–13:30 to mis-stage. The clock gate (v5.3.221) is still the right
hardening: first STRUCTURE stage of the day was **13:38** (after the window).
Do not treat “no incident” as “gap was imaginary.”

### GO desk (green day — efficiency of the new gates)

| Time | Idx | Strategy | Score | Size | Exit | Net ₹ | Hold |
|---|---|---|---:|---|---|---:|---|
| 13:30 | SX | VOL_DISPERSION | 80.8 | FULL | HARD_STOP | −664 | ~20 m |
| 13:38 | NF | STRUCTURE | 86.0 | FULL | SESSION_END | **+2,594** | ~2 h |
| 14:07 | SX | MOMENTUM | 88.5 | FULL | TRAIL_STOP | +91 | ~10 m |

Contrast 9-Dec: 5 stages, all TIME_STOP/ROTATE, −₹3,440, **two of them inside
lunch** (11:34 / 11:35). Today those lunch FIREs were skipped; the desk
staged **after** 13:30 and captured one trail. That is the efficiency win the
9-Dec plan asked for — market path still dominates P&L.

EMIT 119 / STAGE 3 — heavy filter from gates + conflict hygiene.

### Opening hard blackout — still covering the 8-Dec hole

Four Nifty opening FIREs lacked `opening_no_book` in soft flags and still
skipped on the clock. Band is cash-open only (`09:15–09:30`); overnight /
pre-09:15 desk paths stay valid (218 fix).

### CONTINUATION_BEAR demotion — counterfactual honesty

| Type | n | Targets | Stops | Σ ret_15m (pts) | Actionable? |
|---|---:|---:|---:|---:|---|
| **CONTINUATION_BEAR** | **60** | **32** | **22** | **+1,693** | **no (demoted)** |

Down day, demotion left the largest forward sum yet in this three-session
stretch (+745 / +1,238 / +1,693). Stops still material (22). **Keep the cap.**
Tagged multi-day join now has 8+9+10 Dec — still deferred until explicitly
scheduled; do not undemote from this eval alone.

Sentinel **paper** that did fire was mostly EXHAUSTION_DOWN CE (−₹7,829 across
6) — fade-the-selloff into a trend day. ABSORPTION_BEAR PE was the lone win
(+₹1,059). No CONTINUATION_BEAR paper (demotion held).

### Recommendations / ML hygiene

- 327 triggers (CI). Status: EXPIRED 277, TGT2 27, SL 14, TGT1 5, INVALIDATED 4.
  Target share of resolved **69.6%** (market outcome).
- Refusals 85: Missing ATM IV 56; 0DTE book rolled off 29 (Sensex expiry).
- Last trigger **15:29**. No stale opens from earlier days.

### Watch / blast

- 3 WALL_CHASE episodes, all TARGET_HIT (Nifty ×2, Sensex ×1). None left ACTIVE.
- Sensex gamma-blast capture 13:03–15:29 (expiry) — CI PASS.

## What improved vs 9-Dec

| Gap on 9-Dec | 10-Dec status |
|---|---|
| Lunch TIME_STOP cluster (11:34/11:35 staged) | **12 lunch skips; 0 lunch stages** |
| Silence resync bare events (9/11) | **4/4 with tick/gap** |
| Dhan gate wait unbounded (p50 ~21 s) | **Yield ~9 s degraded publish** |
| Strike S/R thin (2) | 4 ideas; spot-leg + freeze held |
| GO −₹3,440 TIME_STOP day | GO +₹2,021 (trail + STRUCTURE) |
| Sensex-FUT bars 370/376 | **315/376 — worse** |
| CONT_BEAR +1,238 pts demoted | +1,693 pts demoted — still keep |

## Still assumed / VERIFY

- CVD floors for the veto (`STRONG_FLOW_CVD`): Nifty 40k / BN 100k / Sensex 500.
- Opening auto-FIRE blackout `09:15–09:30` IST; mint cutoff 5 minutes before cash close.
- Who delta-hedges on NSE remains unmeasured.
- Structure/writer lunch clock gate needs a live FIRE inside 11:00–13:30 to
  prove the Bugbot fix under traffic (today had none).
- Sensex-FUT completeness: diagnostics alone are not a cure.

## Plan (10-Dec)

| Sev | Cut | Status |
|---|---|---|
| P1 | Sensex-FUT mid-window holes while tip live | **Shipped v5.3.223** — `_INTERNAL_GAP_WHILE_TIP_OWNED_MINUTES=5` (keep 2m thrash floor) |
| P1 | Gate yield → LKGS-degraded (NIFTY/BN/SX) | **Shipped v5.3.223** — pristine prior book ≤120s; no restamp |
| P2 | Topology `:8640` unverified on lsof stall | **Shipped v5.3.223** — `/api/health` `repo_root` fallback |
| P1 | Dhan gate still >5 s SLO | Yield is bandage; phase-offset already on tree — further budget needs separate cut |
| P2 | EXHAUSTION_DOWN CE paper into trend | Efficiency review only — not a software defect |
| — | CONTINUATION_BEAR | Keep demotion; schedule tagged 8+9+10 Dec join when asked |
| — | Structure/writer lunch | Clock gate in 221; wait for in-window FIRE to confirm |

### Deferred

- Tagged multi-day CONTINUATION_BEAR outcome join.
- Broader GO trail-arm rate study beyond lunch skip.
- Strike S/R direction-conditioned sizing (do not size up on session beta).

## Disclaimer

Decision-support tooling, not financial advice. The user confirms all decisions.
