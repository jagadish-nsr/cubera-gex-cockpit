# Session Evaluation — Monday, 14-Dec-2026

**The desk was dark almost the entire cash session.** Automated CI eval
([`docs/ci-evals/2026-12-14.md`](ci-evals/2026-12-14.md), generated
16:05 IST): **FAIL** — **39 findings (P0=2, P1=22, P2=14, P3=1)**. Prod tip
**v5.3.236**.

Cash readiness (CI): **343/360 not-ready (95.3%)**, modes
`CHAIN_DEGRADED` **337** · `BOOK_NSE_SCRAPE` **17** · `FEED_DOWN` **6**;
**17** minutes degraded-but-ready (scrape anti-pattern). Primary cause:
**Dhan returned no expiries (token/entitlement?)** all day — Nifty/BN fell
back to NSE scrape; Sensex never scrapes, so stayed
`chain_degraded:SENSEX` and painted the desk dark.

**Eight promotes during cash hours** (10:04–11:47) on top of pre-open
229–231 — CI: ingest started **9×**, web **5×** in-session. Futures tape
only from ~10:34–10:38 after mid-session reloads / cold-start (v5.3.234).

Non-expiry. Decision-support tooling, not financial advice. Paper = 1-lot
after costs; nothing auto-executed. Market outcomes (hit rate, P&L) reported
but not judged as defects.

## Headline

1. **Dark all day (CI Topology FAIL).** Readiness never reached `OK` in cash
   (343/360 not-ready). Sensex timeseries **1/76 rows** (last 09:14, stale).
   Nifty/BN books mostly **NSE scrape** while Dhan entitlement failed. GO
   correctly refused scrape paper (**9** `book_nse_scrape` skips) — **0 GO
   stages**. Live incidents folded two **P0**s: readiness false + ingest
   heartbeat stale.
2. **Paper −₹110 on 19 trades (9 wins).** Strike S/R **+₹6,338** (4/4)
   carried; Sentinel **−₹6,449** (5/15) erased it. No GO paper. CI GO
   workflow **PASS** (gates held; P&L not judged).
3. **Order-flow / FUT tape FAIL (CI).** Cash 1m **368** bars each (9 m hole).
   NIFTY-FUT **292/376** from **10:38**; BANKNIFTY-FUT **293/376** from
   **10:38**; SENSEX-FUT **136/376** from **10:34** (max gap 10 m). Silence
   resync **56** (41 SX-FUT). Spot held **31.4%** of chain publishes.
4. **Decision-support gates held under darkness.** Lunch ×11; scrape ×9;
   entry cutoff ×2. CONTINUATION_BEAR demotion **43/43** (forward Σ ret15
   **−1,475** — demotion helped).
5. **Ideas/VWAP blackout (CI Recommendations FAIL).** **679** refuses
   (`Missing session VWAP`); **661** after open. **122** triggers
   (10:39–12:12): EXPIRED 118 / SL 4 — afternoon Ideas dark.

## Automated CI eval (16:05 IST)

Source: [`docs/ci-evals/2026-12-14.md`](ci-evals/2026-12-14.md) · tip
`v5.3.236` · overall **FAIL**.

| Workflow | CI verdict | Findings |
|---|---|---|
| Topology and SLO | **FAIL** | 11 |
| Market data tape | **FAIL** | 2 |
| Order flow (Sentinel) | **FAIL** | 7 |
| Recommendations | **FAIL** | 1 |
| Pre-market | PASS | 0 |
| GO FIRE and paper | PASS | 0 |
| Commentary | PASS | 0 |
| Wall-chase watch | PASS | 0 |
| Error logs | PASS | 0 |
| Gamma blast / Target engine | N/A | 0 |

**CI P0 (live incidents):** readiness false during session; ingest heartbeat
stale. **Notable P1s:** readiness burn 95.3%; 17 CHAIN_DEGRADED-but-ready
(scrape); Sensex tape 1 row; FUT completeness NF/BN/SX; 661 VWAP refuses;
chain publish pauses 6 m; spot age / WS silent / LKGS / scrape-book
incidents. **P2:** http.slow (cockpit-data 2,281 · commentary 1,362 ·
liquidation 439 · **orderbook-heatmap 110** · go/decision 144); ingest 9 /
web 5 in-session starts; 9 m cash bar holes; silence resync 56.

Backlog touched: CI-0001…CI-0062 (new 0047–0062; regressions 0008, 0023–0025,
0031, 0036, 0038, 0040, 0042). Manual OrderFlow/TPO deep dive below is
additive — CI does not yet score heatmap/footprint/TPO panels.

### Manual vs CI (reconcile)

| Metric | Manual earlier | CI (authoritative) |
|---|---|---|
| Not-ready minutes | ~357 / ~20 scrape-ready | **343** not-ready; scrape mode **17**; degraded-but-ready **17** |
| Cash 1m bars | 391 | **368** (max gap 9 m) |
| NIFTY-FUT / BN-FUT / SX-FUT | ~300 / ~301 / 142 | **292 / 293 / 136** (of 376) |
| http.slow cockpit-data | 2,250 | **2,281** (+ heatmap **110**) |
| Wall-chase | 0 ops → treated offline | **PASS** — 2 episodes (1 TARGET_HIT, 1 EXPIRED, Nifty) |
| Error logs | 6 http.error | **PASS** (0 distinct error lines in jsonl; http.error still in live incidents as P2 burst) |

## Darkness timeline (why it felt dark)

| Window (IST) | Mode | What operators saw |
|---|---|---|
| 09:15–09:16 | `BOOK_NSE_SCRAPE` **ready=true** | Green scrape book (known anti-pattern) |
| 09:17→ | `CHAIN_DEGRADED` Sensex | Cockpit not ready — Sensex chain dead |
| 09:53–09:59 | `FEED_DOWN` ×6 | WS disconnected + ingest heartbeat stale + NSE scrape on NF/BN |
| 10:01–10:07 | `BOOK_NSE_SCRAPE` ready | Brief scrape-ready flaps (promote 232/233) |
| 10:04–11:47 | Mid-session promotes 232→236 | Ingest/web restarts; FUT tape starts ~10:38 |
| else to 15:30 | `CHAIN_DEGRADED` (337 min) | Sensex still degraded → whole desk dark |

**Root cause chain:** Dhan `no expiries (token/entitlement?)` → NSE scrape for
Nifty/BN → Sensex cannot scrape → Sensex degraded / circuit open → readiness
burn → cockpit dark. Mid-session promotes added FEED_DOWN / heartbeat stale
(CI P0).

Admin CRITICAL / CI live: readiness false; Sensex chain silent; Ideas VWAP
blackout; Sentinel FUT completeness burn.

## Market

| Index | Prev | Open (disc.) | Settle | Net | CVD (FUT) | Bias |
|---|---:|---:|---:|---:|---:|---|
| Nifty | 25,921.80 | 25,988.6 | 25,921.80 | **0** | −91,090 | Sellers |
| Bank Nifty | 64,552.90 | 64,640.95 | 64,552.90 | **0** | −9,338 | Sellers |
| Sensex | 84,605.19 | 84,829.93 | 84,591.60 | **−13.6** | −1,866 | Sellers |

Opened higher, sold off (BN printed ~63,899 low), closed flat-to-soft. CI
pre-market **PASS**: digest HIGH_SHOCK sealed 09:00:19; auctions discovered
~09:08 and post-market settled (NF/BN flat to prev; SX −13.6). GAP alert notes
incomplete journals (BN/SX futures_intraday CSV missing).

## Core functionality scorecard

CI workflow verdicts in parentheses where they map 1:1.

| Function | Verdict | Evidence |
|---|---|---|
| **Readiness / topology** (CI FAIL) | **FAIL** | 343/360 not-ready (95.3%); scrape mode 17 / degraded-but-ready 17; FEED_DOWN 6 |
| **Dhan option chain** | **FAIL** | No expiries all day; spot held 31.4% of publishes |
| **NSE scrape fallback** | **WARN** | CI live P1 scrape-book; NF/BN kept a book, wrong source |
| **Sensex chain / tape** (CI FAIL) | **FAIL** | Timeseries **1/76** @ 09:14 stale; never scrape; desk painted dark |
| **Gate-yield pristine prior** | **PASS** | Soft yield path alive under Sensex degrade |
| **Spot WebSocket** | **FAIL** | FEED_DOWN ×6; CI live WS silent / spot age >45s |
| **Ingest / web restarts** | **WARN** | CI: ingest **9×**, web **5×** in-session |
| **OI / strike journal** | **WARN** | CI oi_strikes SX 120 / 1 snap; NF/BN journal present outside CI null path |
| **Futures intraday CSV** | **FAIL** | Only Nifty present; BN/SX missing |
| **Sentinel 1m cash** | **WARN** | CI **368** bars each; **9 m** hole (P2) |
| **Sentinel FUT tape** (CI FAIL) | **FAIL** | NF **292** · BN **293** · SX **136** / 376; first ~10:34–10:38 |
| **Silence resync** | **WARN** | CI **56** (41 SX-FUT) — heal attempted, tape still thin |
| **GO desk auto-stage** (CI PASS) | **PASS*** | 0 stages — correctly blocked (scrape + lunch + cutoff) |
| **GO lunch / scrape gates** | **PASS** | lunch ×11, `book_nse_scrape` ×9, cutoff ×2 |
| **Strike S/R engine** | **PASS** | 4/4 ideas closed green; spot-leg honesty; tier freeze |
| **Sentinel paper / signals** | **WARN** | CI hit rates NF 23% / BN 35% / SX 21% (outcomes, not defects); FUT thin |
| **Ideas / recommendations** (CI FAIL) | **FAIL** | 679 VWAP refuses (661 after open); 122 triggers all dead by noon |
| **Commentary** (CI PASS) | **PASS** | 69 entries; genai 90.3% |
| **Wall-chase watch** (CI PASS) | **PASS** | 2 episodes Nifty (1 TARGET_HIT, 1 EXPIRED) |
| **Liquidation / HTTP** | **FAIL** | CI slow: cockpit-data **2,281** · commentary **1,362** · liquidation **439** · heatmap **110** |
| **Gamma blast** | N/A | Non-expiry |
| **Error logs** (CI PASS) | **PASS*** | 0 distinct jsonl error lines; live P2 http.error burst still folded |
| **Orderbook heatmap** | **FAIL→WARN** | Dark to ~09:53; sparse until ~10:01; usable after 10:38; CI slow ×110 |
| **Footprint 5m** | **FAIL→WARN** | WAL bars from 09:50 only after tip re-arm; FUT context late |
| **Session TPO / VP** | **FAIL→PASS** | Pre-234 oi_strikes gate blank; cash-1m + FUT cold-start at 10:38 |

\*PASS = process hygiene under failure / CI file hygiene, not “desk produced trades.”

---

## Deep dive — orderbook heatmap / footprint / TPO·VP (why blank at open)

Today's feature cut that mattered: **`5db722a` → v5.3.234 @ 10:38** —
*Restore session map TPO and OrderFlow FUT tape when charts sync fails*
(cash-1m TPO preference, cold-start FUT aggregators, day→day+1 charts window).

This was **not** a frontend render bug. The panels had nothing honest to draw
until feed + aggregator paths recovered.

### Causal chain

| Window (IST) | Heatmap / footprint | TPO / VP |
|---|---|---|
| **09:15–09:53** | **Dark.** First `futures map resolved` only at **09:53:23** (tip re-arm). No Full-tier FUT subscribe → **0** depth slices / prints. | Session map blank: TPO still on coarse `oi_strikes` (~5m, 75 snaps all day) → under **30-bar** gate. |
| **09:53–10:38** | WAL starts: FUT depth ~**09:52–09:53**, footprint bars from **09:50**. Sparse early (NIFTY-FUT thin until ~10:01). Scrip master TLS fail → stale **12-Dec** cache (map still resolved). Charts sync returned **empty** FUT bars (**352+** “No intraday bars”) — pre-234 dropped ticks waiting for sync. | Still gated / VP starved for FUT bars. Cash Sentinel 1m existed (391) but TPO path did not prefer it yet. |
| **10:38+ (v5.3.234)** | Cold-start: `Sentinel cold-started live aggregator for *-FUT without charts backfill`. FUT tape builds from WS. Heatmap/footprint densify. | Cash 1m preferred for TPO; structural VP can fall back on live FUT agg. |

### Root causes (ordered)

1. **No FUT Full subscribe until tip re-arm ~09:53** — OrderFlow instruments never
   entered the depth path for the first ~38 minutes of cash.
2. **Dhan charts/intraday empty for same-day FUT** (TLS / toDate window) — pre-234
   code armed FUT aggregators only after a successful charts sync, so ticks were
   dropped and OrderFlow/structural tape stayed blank even after WS was up.
3. **TPO used `oi_strikes` journal** — too coarse; stayed under the morning bar
   gate until cash-1m preference shipped in 234.
4. **Amplifiers:** entitlement/scrape darkness, FEED_DOWN 09:53–09:59, mid-session
   promote storm (re-arms at 09:53/09:54/09:59/10:01/10:04/10:05/10:38/11:43/11:47)
   kept re-clearing aggregators (cold-start warnings again at 11:43 and 11:47).

### What recovered vs what stayed thin

- Heatmap/footprint: **WAL had session data after 09:53**; UI usable after 234
  when FUT agg + denser depth aligned.
- TPO: **recovered on cash 1m** post-234 (cash tape was already mostly intact).
- Sensex-FUT VP/order-flow context: **still thin** (CI **136/376**) — same
  entitlement + restart story as the rest of the desk.

---

## Deep dive — darkness / market data

### Dhan entitlement failure

Every `egress.nse_fallback` reason:  
`Dhan unavailable (RuntimeError: Dhan returned no expiries (token/entitlement?)`.

- Nifty: 762 scrapes · Bank Nifty: 765 scrapes · Sensex: **0** (by design).
- Sensex degraded reason dominant: `No live SENSEX chain … no expiries` (675),
  plus circuit-open cooldowns (58).
- Only **32** Sensex pristine publishes (mostly pre-09:15); then dark.

### What “dark” meant for the human

Readiness refused `OK` all cash session (CI burn **95.3%**). Early and
mid-session **scrape-ready** minutes still painted green while the book was
NSE — the 8-Dec anti-pattern returned for **17** CI minutes
(`degraded_but_ready` / `BOOK_NSE_SCRAPE`). The rest was hard not-ready on
Sensex degrade, so the UI stayed degraded/dark even when Nifty/BN had *a*
book.

### Mid-session promote storm

| Tag | Time |
|---|---|
| v5.3.229–231 | 07:52–08:05 pre-open |
| v5.3.232–233 | 10:04–10:05 |
| v5.3.234 | 10:38 ← FUT bars begin |
| v5.3.235–236 | 11:43–11:47 |

Each reload flipped ingest ownership and contributed to WS/heartbeat flaps.

---

## Paper book

| Source | Trades | Wins | Net ₹ | Notes |
|---|---:|---:|---:|---|
| Strike S/R | 4 | 4 | **+6,338** | Only green book |
| Sentinel | 15 | 5 | **−6,449** | CONT_BULL SX −₹5,749 early |
| GO desk | 0 | 0 | **0** | Blocked — scrape/lunch/cutoff |
| **Total** | **19** | **9** | **−110** | |

No late entries. All closed. No overnight opens.

---

## Strike S/R deep dive

| Created | Idx | Level | Tier→now | Idea | Outcome | Leg | Net ₹ |
|---|---|---|---|---|---|---|---:|
| 11:45 | BN | 64200 R | PROMOTE→GOLD | PE fade | TARGET | **spot** | **+3,600** |
| 11:45 | SX | 84600 R | PROMOTE | PE fade | TARGET | **spot** | **+1,232** |
| 13:15 | SX | 84300 S | PROMOTE→GOLD | CE fade | SESSION_END | — | +577 |
| 14:00 | NF | 25850 S | PROMOTE→GOLD | CE fade | SESSION_END | — | +929 |

**Fixes held:** spot-leg observed on both TARGETS; entry tier freeze while
levels upgraded; no mint after cutoff; 11 alerts. Ran even while Sensex chain
was degraded (ideas used available spot/levels — treat with caution under
NSE/scrape/degraded books).

**Finding:** 4/4 wins on a flat/seller day — still session-path dependent; do
not size up from one green Strike day under a dark Dhan session.

---

## Decision-support efficiency / GO

| Gate | Fired | Role today |
|---|---:|---|
| `auto:lunch_chop` | **11** | Blocked NF/BN FIREs 11:00–13:06 |
| `auto:book_nse_scrape` | **9** | **Critical** — no paper on scrape books |
| `auto:after_entry_cutoff` | **2** | 15:30 / 15:39 |
| `opening_auto_fire_window` | 0 | No opening FIRE cluster |
| CONTINUATION_BEAR demotion | **43/43** | Σ ret15 **−1,475** (7 tgt / 32 stop) |

EMIT 51 / STAGE **0**. Under darkness, **not staging was the correct
efficiency outcome**. Scrape gate earned its keep (9 high-score FIREs
including MOMENTUM 89 / ICEBERG 86).

---

## Sentinel / order flow

CI Order flow **FAIL**. Bars below are CI counts (of 376 in-session 1m).

| Instrument | Bars | First | Notes |
|---|---:|---|---|
| Cash NF/BN/SX | **368** | 09:15 | Max gap **9 m** (FEED_DOWN window) |
| NIFTY-FUT | **292** | **10:38** | Late cold-start; max gap 2 m after |
| BANKNIFTY-FUT | **293** | **10:38** | Same |
| SENSEX-FUT | **136** | **10:34** | Max gap **10 m** — completeness burn |

CI signal outcomes (not defects): NF 23.3% (10/43 tgt) · BN 34.8% (8/23) ·
SX 21.1% (4/19 scored). Manual CONT_BEAR demotion **43/43** (Σ ret15
**−1,475**). Sentinel paper still minted under thin FUT — early SX
CONTINUATION_BULL −₹5,749 dominated losses.

Silence resync **56** (41 SX-FUT) — heal attempted, not enough under
entitlement/restart storm.

---

## Recommendations / commentary / watch

- **Ideas (CI FAIL):** 679 VWAP refuses (**661** after open). Triggers **122**
  (by hour 10→81, 11→1, 12→40; last 12:12): EXPIRED 118, SL 4. Afternoon dark.
- **GO paper (CI PASS):** 19 trades, −₹110.25, exits TARGET 7 / SPOT_INVAL 9 /
  SESSION_END 3; skips lunch 11 / scrape 9 / cutoff 2; EMIT 51.
- **Commentary (CI PASS):** 69 entries (genai 56 / heuristic 6 / none 7);
  phases intact; Sensex only 3 lines (chain dark).
- **Wall-chase (CI PASS):** 2 Nifty episodes — 1 TARGET_HIT, 1 EXPIRED; none
  active after session.

---

## HTTP / topology load

CI Topology **FAIL**. Slow endpoints (session): cockpit-data **2,281** ·
session-commentary **1,362** · liquidation **439** · orderbook-heatmap
**110** · go/decision **144**. In-session starts: ingest **9**, web **5**.
Chain cadence max gap **6 m** all three. Spot held **31.4%** of publishes.
Consistent with degraded polls + promote churn + scrape path latency.

---

## What held vs what broke (recent fixes)

| Recent cut | Today |
|---|---|
| Lunch FIRE skip | **Held** ×11 |
| `book_nse_scrape` GO skip | **Held** ×9 — prevented scrape paper |
| Gate-yield keep prior | **Held** ×23 Sensex |
| Sensex-FUT 5m tip heal | **Overwhelmed** — CI **136/376** bars, entitlement/restart |
| Opening clock | Idle (no cluster) |
| Strike S/R spot-leg / freeze | **Held** |
| CONT_BEAR demotion | **Held** (and correct) |
| Stop NSE book on 429 | **Not the failure mode** — failure was **no expiries / entitlement**, and scrape still served NF/BN |
| Heatmap / footprint / TPO (5db722a / 234) | **Held after 10:38** — open blank was pre-fix (no FUT map to 09:53 + charts-sync gate + oi_strikes TPO) |

---

## Plan (14-Dec) — resilience / authenticity heal

**Diagnosis:** Auto-heal retries *transport* (circuit HALF_OPEN, silence
resync, WS reconnect, keep-prior). It does **not** restore *authenticity*
when the root failure is permanent-for-session (`Dhan returned no expiries`).
Sensex has no NSE scrape, so one sticky degraded chain burned the desk. Heal
activity (58 CB cooldowns, 56 silence resyncs) looked busy; pristine publish
never returned.

**Policy locked (strict source honesty):** scrape → `ready=false` always; any
degraded index (including Sensex-only) zeros the desk. No freshness compromise.
LKGS / HALF_OPEN / reconnect never paint green.

### CI agent role (in this plan)

The CI agent is the **observe → score → plan → verify** loop. It is **not**
the in-session heal path. Live authenticity recovery stays in ingest /
`ws_spot_feed` / Sentinel / readiness / ops.

| Role | Owns | Must not |
|---|---|---|
| **Session monitor** (intraday, ~60s) | Read-only prod probes (`/api/health`, admin ops, checklist) + log tail; open/clear `LIVE|…` incidents; notify on readiness burn, FEED_DOWN, chain silent, circuit-open, cash-hours promote, heartbeat stale | Call Dhan, reconnect WS, force charts sync, reset CB, write prod DBs, or promote |
| **Post-session evaluator** | Workflow auditors (topology, market data, order flow, …); fold live incidents; upsert backlog fingerprints; write `docs/ci-evals/` | Relabel degraded as ready; invent missing bars; auto-close authenticity gaps |
| **Planner / fixer** | Draft plans + apply in **dev** worktree after operator approval (`plan_hash`); tests → `READY_FOR_PROMOTE` | Reach `APPROVED` / `PROMOTED` itself; write under prod; cash-hours promote |
| **Release watch / effectiveness** | Notice mid-session promote; after promote, verify fingerprint stayed absent across later sessions → `VERIFIED` / `REGRESSION` | Claim success from transport retries alone; treat silence-resync count as heal |

**RACI for resilience cuts**

| Cut class | Implement (code) | Detect live | Score next session | Human gate |
|---|---|---|---|---|
| Entitlement re-probe / CB permanent-fail / post-FEED_DOWN sync / `reconnect_if_silent` | Ingest / readiness / Sentinel (dev → promote) | Monitor: new/enriched `LIVE|…` signals | Evaluator + backlog metrics | Ops: token/entitlement; promote off-session |
| Topology honesty (scrape never ready) | Readiness (already) | Monitor: `degraded_but_ready` / scrape mode | Topology auditor | — |
| Emergency cash promote | `promote.sh --force-cash-hours` (ops only) | Release watch notify | Evaluator: restart storm / FEED_DOWN flaps | Operator explicit force |
| Entitlement root cause | Broker / token (ops) | Monitor + checklist | Evaluator burn % | Ops before open |

**CI deliverables tied to this plan**

1. **Monitor:** treat “heal attempted, authenticity still dead” as first-class —
   e.g. long `CHAIN_DEGRADED` / `ENTITLEMENT_DEAD`, CB stuck OPEN with same
   `no expiries` reason, silence resync with no trailing-gap progress, charts
   empty after FEED_DOWN recovery — not only “feed age” / “chain stale.”
2. **Evaluator / backlog:** fingerprint the Phase 1–3 todos; success metrics
   below become item `success_metric` fields; regressions reopen on recur.
3. **Planner scope:** plans for heal-loop code only; never a plan that scrapes
   Sensex, raises rate limits to fake recover, or greens scrape books.
4. **Fixer / promote:** off-session by default; cash promote stays operator
   `--force-cash-hours` and is scored as an amplifier next eval.

### Phase 1 — P0 authenticity (stop “dark until close”)

| Sev | Cut | Action | Status |
|---|---|---|---|
| **P0** | Dhan no-expiries / token entitlement | Pre-open checklist `dhan_expiries` probes live expiry lists (`force_live`). Ops: renew live Dhan token / Data API entitlement (NIFTY, BANKNIFTY, **SENSEX**) before next open. | Code in checklist; ops each open |
| **P0** | Mid-session entitlement re-probe | On repeated `no expiries` / CB stuck OPEN: schedule `fetch_expiry_list(..., force_live=True)` on a long cool (5–10 min), not every poll; CRITICAL if still empty. CB thrash ≠ recovery. | **Done** (`app/entitlement_heal.py` + `data_access` hook) |
| **P0** | Permanent-failure CB class | After N failed HALF_OPEN probes with same reason prefix (`no expiries` / `No live SENSEX`): hold OPEN with long cool + loud reason; manual `reset()` only after entitlement fix. Cap useless 58-cooldown thrash. | **Done** (`resilience/circuit_breaker.py` sticky OPEN 600s) |
| **P0** | Sensex degrade paints whole desk dark | **Kept** under strict honesty — Sensex-only degrade still zeros ready. Surface reason as entitlement/Sensex-dark, not generic “all dead.” | Locked |

### Phase 2 — P1 topology honesty + session ops

| Sev | Cut | Action | Status |
|---|---|---|---|
| **P1** | BOOK_NSE_SCRAPE ready=true (**17** CI min) | Scrape always appends `book_from_nse_scrape` → ready burns; mode stays `BOOK_NSE_SCRAPE`. | **Fixed** |
| **P1** | Mid-session promote storm | `promote.sh` refuses 09:15–15:30 IST unless `--force-cash-hours`. Prefer in-process heal (reconnect + force resync) over cash promote when the bug is not worse than a few minutes of hole. | **Fixed** (gate); ops discipline |
| **P1** | OrderFlow dark to ~09:53 / TPO blank morning | `warm_futures_map` on WS start + checklist; fail after 09:16 if map empty. Keep 234 cold-start + cash-1m TPO. | **Fixed** |
| **P1** | Ideas VWAP blackout (**661** after open) | Ideas publisher falls back to cash 1m VWAP when FUT bars missing; still refuses if both empty. | **Fixed** |
| **P1** | Sensex timeseries **1/76** | Same entitlement root; no honest SX book after 09:14 until Dhan expirylist lives. | Depends on P0 |

### Phase 3 — P1 FEED_DOWN recovery / tape heal (not “leave the hole”)

FUT 1m holes are **designed** to fill from Dhan `charts/intraday` via
`sync_live_session(force=True)` (silence/gap watchdog). Cash tick gaps, depth,
sweeps, and chain snaps for the dark window **cannot** be honestly recreated.
Backfilled FUT CVD/delta is candle-estimated — continuity, not live tape.

| Sev | Cut | Action | Status |
|---|---|---|---|
| **P1** | Post-`FEED_DOWN` recovery contract | When feed returns to live: WS live → one forced charts sync per FUT (NF/BN/SX) → assert trailing gap ≤ N before declaring tape healed; fail loud if charts still empty (do not cold-start-and-forget). | **Done** (`maybe_heal_tapes_after_feed_recovery` from `write_beat`) |
| **P1** | FUT tape late / SX-FUT **136/376** | Depends on token + stable ingest + successful charts sync after promote/FEED_DOWN. Confirm WS + trailing gap after each promote. | Depends on P0 + recovery contract |
| **P1** | Silence resync escalate | After K failed/no-progress heals → CRITICAL “tape unhealable”, widen cool; stop spam without authenticity change (14-Dec: 56×). | **Done** (`sentinel.tape_unhealable` after 5 no-progress) |
| **P1** | `reconnect_if_silent` (tick-age) | Watchdog from `write_beat` when connected-but-silent (CI-0030); never mark live on reconnect alone. Frame-silence reconnect alone is not enough. | **Done** (`ws_spot_feed.reconnect_if_silent`) |
| **P1** | Cash 1m hole honesty | FEED_DOWN cash gaps (14-Dec max **9 m**) stay holes unless a separate index-charts path is wired into live cash heal — do not invent bars. Prefer preventing the hole (stable ingest, no cash promote). | Policy |

### Phase 4 — P2 observability (after authenticity)

| Sev | Cut | Action | Status |
|---|---|---|---|
| **P2** | http.slow (cockpit-data 2.3k + heatmap 110) | Follows darkness; reassess after entitlement fix. | Deferred |
| **P2** | Not-ready episode tracking | `not_ready_since` / episodes / longest_streak on readiness minutes — continuous entitlement death vs flaps. | Backlog |
| **P2** | Health daemon enrichment | On `circuit-open\|SENSEX` streak: trigger entitlement force-live probe and enrich alert — still no silent fake recover. | Todo |

### Clear-degrade contract (do not violate)

Authenticity restores **only** when a pristine book is published
(`is_degraded=false`) and readiness loses `chain_degraded:*`. Never treat as
recovered: LKGS serve, CB HALF_OPEN alone, WS reconnect alone, NSE scrape,
candle backfill of FUT bars (tape continuity ≠ chain authenticity).

### Success metrics (next live sessions)

| Metric | 14-Dec baseline | Target |
|---|---|---|
| Cash not-ready burn | 95.3% | ≪10% unless real shared outage |
| Pre-open entitlement miss | Missed | CRITICAL before 09:15 |
| `degraded_but_ready` / scrape-ready | 17 | 0 |
| CB OPEN↔HALF_OPEN on same `no expiries` | 58 | Cap after N; long cool |
| Silence resync with no tape progress | 56 | Escalate + widen cool |
| Post-FEED_DOWN FUT trailing gap | Late tip / thin SX | Healed or fail-loud empty charts |
| In-session promotes (cash) | ingest 9 / web 5 | 0 unless `--force-cash-hours` |

### Keep

- CONT_BEAR demotion; Strike S/R (do not size up from dark-session wins).
- CI backlog: CI-0047…0062 + regressions in ci-eval.

### Deferred

- Multi-day CONT_BEAR join.
- Structure/writer lunch clock live proof.
- http.slow / heatmap latency after entitlement is healthy.
- Partial per-index readiness (rejected for now — strict all-or-nothing locked).

## Disclaimer

Decision-support tooling, not financial advice. The user confirms all decisions.
