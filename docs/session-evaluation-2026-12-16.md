# Session Evaluation — Wednesday, 16-Dec-2026

**Cleanest readiness day of the week.** Automated CI
([`docs/ci-evals/2026-12-16.md`](ci-evals/2026-12-16.md), EOD 21:15 IST):
**FAIL** on one latency finding — **5 findings (P1=1, P2=4)**. Prod tip
**v5.3.249** (promoted overnight 15-Dec 23:16; no cash-hours promote).

Cash readiness: **0 not-ready minutes** (ops **385/385 OK**; CI window
**361/361 OK**). **Zero** scrape, **zero** `chain_degraded`, **zero**
FEED_DOWN, **zero** Missing-session-VWAP. Chains published all session
(max gap **1 m**). Not an expiry day.

Decision-support tooling, not financial advice. Paper = 1-lot after costs;
nothing auto-executed. Market outcomes reported, not judged as defects.

## Headline

1. **Desk stayed green.** Readiness burn **0%**. Spot held on **1.5%** of
   chain publishes. Watchdog restarts **0**. In-session process starts **0**.
2. **UI latency dropped hard vs 15-Dec.** Ops `http.slow` **520** (15-Dec
   was **6,238**). Commentary and market-intel left the slow-top list
   after the v5.3.246 TTL. Remaining slows: strike-heatmap **128**,
   cockpit-data **83**, orderflow-insights **79**, go/decision **46**.
3. **CI still FAILs topology on the Dhan gate.** One `chain.timing` sample,
   gate wait **18.3 s** (limit 5 s). n=1 — the p50 is that single wait,
   not a day-long queue. Chains still published every minute.
4. **Paper −₹16,750 on 14 closed trades (4 wins).** Sentinel **−₹7,014**
   (3/9), Strike S/R **−₹8,542** (0/3), GO **−₹1,194** (1/2). Gates held:
   **26** skips (cooldown 8 · opening window 7 · lunch 6).
5. **Tape mostly full.** Cash + NF/BN-FUT **376/376**. SENSEX-FUT
   **362/376** (max gap **3 m**), **12** silence resyncs, all SX-FUT.
   Orderbook depth from 09:15 through 15:39 (NF 85k · BN 96k · SX 167k).

## Automated CI

| Workflow | Verdict | Findings |
|---|---|---|
| Topology and SLO | **FAIL** | 1 (gate p50 18.3 s, n=1) |
| Order flow | WARN | 1 (12 silence resyncs) |
| Market data / Pre-market / Ideas / GO / Commentary / Wall-chase / Errors | PASS | 0 |
| Gamma blast / Target engine | N/A | not expiry |

Ideas: **349** triggers, **1** refuse (0DTE roll-off), VWAP refuses **0**.
GO: **76** EMIT, **2** STAGE, **0** late entries, **0** sub-rupee fills.
Commentary: **88** entries, banned phrases **0**. Wall-chase: **4**
episodes, **0** left open. Pre-open digest sealed **09:00** HIGH_SHOCK;
auctions discovered ~09:08.

## Core lanes

| Lane | Verdict | Evidence |
|---|---|---|
| Readiness | **PASS** | 0 burn |
| Dhan chains | **PASS** | ~788 publishes/index, gap ≤1 m |
| Spot / WS | **PASS** | no FEED_DOWN minute |
| Pre-market | **PASS** | seal + three auctions |
| Cash 1m / NF-FUT / BN-FUT | **PASS** | 376 in-session |
| SENSEX-FUT | **WARN** | 362/376, gap 3 m, 12 resyncs |
| Heatmap / footprint | **PASS** | depth + 5m bars through the close |
| Ideas | **PASS** | 349 triggers, 1 honest refuse |
| GO | **PASS** (gates) | 2 stages; P&L is the market |
| Commentary / wall-chase | **PASS** | |
| Promotes in cash | **PASS** | tip 249 from prior night |
| UI | **improved** | 520 slow vs 6.2k; heatmap still the slowest route |

## Plan

| Sev | Cut | Note |
|---|---|---|
| **P1** | Dhan gate single 18 s wait | Sample n=1; do not retune the gate on one point. Watch the next session’s `chain.timing` count |
| **P2** | SENSEX-FUT 362/376 + 12 resyncs | Same family as 15-Dec; bars reached 15:30. 3 m tip-heal is live on 249 |
| **P2** | strike-heatmap / orderflow-insights slow | **Fixed:** 4s TTL + single-flight on both routes |
| — | Scrape honesty / cash promote guard / VWAP path | **Held** |

## Disclaimer

Decision-support tooling, not financial advice. The user confirms all decisions.
