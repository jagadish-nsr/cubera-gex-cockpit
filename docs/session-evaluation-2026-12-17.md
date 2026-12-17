# Session Evaluation — Thursday, 17-Dec-2026

**One afternoon chain stall, then the desk came back.** Automated CI
([`docs/ci-evals/2026-12-17.md`](ci-evals/2026-12-17.md), EOD 21:15 IST):
**FAIL** — **13 findings (P1=6, P2=6, P3=1)**. Prod tip **v5.3.249**
all session (no promote on 16 or 17 Dec).

Cash readiness (CI): **1/350 not-ready (0.29%)** — a single
`CHAIN_DEGRADED` minute at **14:03** (`no_fresh_chain`; chain ages
**~626–651 s**). Ops agrees: **373 OK + 1 CHAIN_DEGRADED**. **Zero**
scrape, **zero** FEED_DOWN, **zero** VWAP refuses after open.

The P1 “publishing paused 10 min” on all three indices is that same
window: **no `chain.published` from 13:54 through 14:02**, then the
14:03 not-ready minute, then publishing resumed. Readiness minutes
themselves are thin across that hole (CI session grid **350**, not 360),
so the stall is real and the burn counter only caught the tail.

**Sensex weekly expiry.** Gamma blast PASS (70,133 ticks, 13:02–15:29).

Decision-support tooling, not financial advice. Paper = 1-lot after costs;
nothing auto-executed. Market outcomes reported, not judged as defects.

## Headline

1. **~10 minute chain blackout at 13:54–14:03, shared across NF/BN/SX.**
   Not entitlement-all-day (14-Dec shape). One ingest error at **14:03:57**:
   `expiry entitlement still dead`, plus six `forced sync returned False
   or empty charts` at **14:03:45**. Books were Dhan again after that.
   Spot held **1.8%** of publishes. Watchdog restarts **0**.
2. **Silence-resync storm after the stall (116).** Cash index tapes
   (NIFTY / BANKNIFTY / SENSEX, not the FUT ids) resynced ~33 times each
   from 14:03 to the close, mostly `trailing_gap=2` / `internal_gap=0`.
   FUT bars still finished the session (CI **376/376** including
   SENSEX-FUT). This is watchdog thrash on a live tip, not a missing tape.
3. **UI still slower than 16-Dec, far better than 15-Dec.** Ops
   `http.slow` **1,234**. Top: strike-heatmap **254**, cockpit-data
   **221**, orderflow-insights **205**. Commentary / market-intel stayed
   off the slow list (v5.3.246 TTL held).
4. **Paper +₹7,846 on 30 closed trades (16 wins).** Sentinel **+₹5,547**
   (8/19), Strike S/R **+₹1,374** (4/6), GO **+₹926** (4/5 stages: SX
   RATIO 09:49, NF VOL_DISP 10:54, SX ICEBERG 13:40, SX VOL_DISP 14:09,
   NF STRUCTURE 15:10). Skips **59** (cooldown 21 · lunch 14 ·
   counter-flow 13).
5. **Ideas WARN on Sensex expiry.** **297** triggers; **127** refuses —
   ATM IV **73** · 0DTE roll-off **29** · missing walls **18** · score
   floor **7**. VWAP refuses **0**. Honest refuses, same family as Nifty
   expiry on 15-Dec.

## Automated CI

| Workflow | Verdict | Findings |
|---|---|---|
| Topology and SLO | **FAIL** | 6 (10 m chain pause ×3 indices; heatmap / cockpit / OF slow) |
| Order flow | WARN | 116 silence resyncs |
| Recommendations | WARN | one reason = 57% of 127 refuses (ATM IV) |
| Market data / Pre-market / GO / Commentary / Wall-chase / Gamma blast / Errors | PASS | |
| Target engine | N/A | |

Pre-open digest sealed **09:00** HIGH_SHOCK; auctions ~09:08. Commentary
**84** entries (Sensex 51 — expiry day), banned phrases **0**. Wall-chase
**3** episodes, none left open. GO auditor **PASS** (the 15-Dec DB-open
ERROR did not repeat).

## The 13:54–14:03 stall

| Clock | What the journals show |
|---|---|
| **13:54–14:02** | Zero `chain.published` minutes |
| **14:03:45** | Six ingest errors: forced sync empty charts; silence resync on all six tapes with trailing gap 10–16 m |
| **14:03:51** | Only not-ready minute: `CHAIN_DEGRADED` / `no_fresh_chain` |
| **14:03:57** | `expiry entitlement still dead` (one line) |
| **After 14:09** | Chains publishing again; cash-index silence watchdog keeps firing every ~3 m on a 2-minute trail through 15:39 |
| **FUT 1m** | Still 376/376 on the CI grid (SENSEX-FUT local max gap 2 m at 15:36) |

Orderbook depth still spans 09:15–15:39 (NF 60k · BN 62k · SX 111k), so
the Full FUT socket was not dark for the whole afternoon — the hole is
the **option-chain publish lane**, then a noisy cash-tape resync.

## Core lanes

| Lane | Verdict | Evidence |
|---|---|---|
| Readiness | **PASS-ish** | 1 minute burn; 10 m publish hole under-counted |
| Dhan chains | **FAIL window** | 13:54–14:03 pause, then recovered |
| Spot / WS | **PASS** | no FEED_DOWN minute; feed_age 5.4 s at the degraded minute |
| Pre-market | **PASS** | |
| Cash + FUT 1m bars | **PASS** | 376/376; resyncs did not open multi-minute FUT holes |
| Heatmap / footprint | **PASS** (data) / **slow** (API) | depth through close; heatmap 254 slow |
| Ideas | **WARN** | expiry IV / 0DTE roll; no invented VWAP |
| GO | **PASS** | 5 stages, gates honest, paper +₹926 on that family |
| Gamma blast | **PASS** | Sensex expiry |
| Promotes | **PASS** | no release log line on 16–17 Dec |
| Silence watchdog | **WARN** | 116 events, mostly cash 2 m trail after 14:03 |

## Plan

| Sev | Cut | Action |
|---|---|---|
| **P1** | 13:54–14:03 chain publish pause | **Fixed:** entitlement re-probe runs off the chain thread so a force-live expiry call cannot sit inside the publisher |
| **P1** | Cash-index silence thrash after the stall | **Fixed:** silence poll skips cash ids; a 2-minute FUT tip is not a resync |
| **P2** | strike-heatmap / cockpit-data / orderflow-insights | **Fixed:** heatmap + orderflow-insights TTL 4s + single-flight (cockpit TTL already 3s) |
| **P3** | Sensex expiry ATM IV / 0DTE refuses | Expected; keep the refuse, do not invent IV or walls |
| — | Scrape honesty / cash promote guard | **Held** |

## Disclaimer

Decision-support tooling, not financial advice. The user confirms all decisions.
