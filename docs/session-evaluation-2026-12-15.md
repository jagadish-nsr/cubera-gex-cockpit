# Session Evaluation — Tuesday, 15-Dec-2026

**Not a Dec-14 entitlement blackout.** Automated CI eval
([`docs/ci-evals/2026-12-15.md`](ci-evals/2026-12-15.md), EOD 21:15 IST):
**FAIL** — **11 findings (P1=3, P2=7, P3=1)**. Prod tip **v5.3.245**.

Cash readiness (CI): **2/360 not-ready (0.56%)** — both `FEED_DOWN`
(~1 minute each at **10:23** and **12:39**). Modes: `OK` **358** ·
`FEED_DOWN` **2**. **Zero** `BOOK_NSE_SCRAPE`, **zero** `chain_degraded`,
**zero** `no expiries`, **zero** Missing-session-VWAP after open. Chains
published all day from Dhan (`degraded=false`, max publish gap **1 m**).

What felt “dark a lot” was mostly **UI latency** (**6,238** `http.slow`
in ops — cockpit-data **2,398** · commentary **1,595** · market-intel
**1,537**) plus two feed blips and afternoon **SENSEX-FUT** holes — not
a day-long readiness burn.

Nifty **weekly expiry**. Decision-support tooling, not financial advice.
Paper = 1-lot after costs; nothing auto-executed. Market outcomes
reported but not judged as defects.

## Headline

1. **Readiness held (0.56% burn).** Two single-minute `FEED_DOWN` events
   recovered within the next minute (10:24 tape heal; 12:40 ready again).
   Live monitor folded P1 “Spot WS silent/disconnected” for those blips.
2. **Desk felt dark because APIs were slow, not because books were scrape.**
   Topology FAIL on Dhan gate p50 **6.2 s** (limit 5 s) + thousands of
   slow cockpit/commentary/intel polls. Strike-heatmap **227** slow;
   orderflow-insights **240**.
3. **Paper +₹2,221 on 40 closed trades (14 wins).** GO/RATIO
   **+₹3,195** (2 staged RATIO; 1 win / 1 scratch) carried. Sentinel
   **+₹115** (9/30). Strike S/R **−₹941** (4/7). Gates skipped GO **49×**
   (lunch 16 · same-side cooldown 14 · counter-flow 7 · opening window 5).
4. **Order-flow / FUT mostly intact.** Depth slices **246k**; footprint
   from open on all three. Cash 1m **376/376**. NF/BN-FUT complete on CI
   grid; **SENSEX-FUT 356/376** (max gap **5 m**, afternoon cluster) +
   **12** silence resyncs (9 SX-FUT).
5. **Ideas live but expiry-noisy.** **309** triggers; **89** refuses —
   ATM IV **52** · 0DTE book roll-off **29** · missing walls **8**.
   VWAP refuses after open: **0** (cash/FUT VWAP path held vs 14-Dec).

## Automated CI eval (21:15 IST)

Source: [`docs/ci-evals/2026-12-15.md`](ci-evals/2026-12-15.md) · tip
`v5.3.245` · overall **FAIL**.

| Workflow | CI verdict | Findings |
|---|---|---|
| Topology and SLO | **FAIL** | 4 |
| Order flow (Sentinel) | **FAIL** | 2 |
| GO FIRE and paper | **ERROR** | 1 (auditor DB open) |
| Recommendations | WARN | 1 |
| Market data tape | PASS | 0 |
| Pre-market | PASS | 0 |
| Commentary | PASS | 0 |
| Wall-chase watch | PASS | 0 |
| Gamma blast (expiry) | PASS | 0 |
| Error logs | PASS | 0 |
| Target engine | N/A | 0 |

**CI P1:** Dhan gate p50 6.2 s; SENSEX-FUT bar gap; live WS silent
(folded). **P2:** http.slow bursts (cockpit / commentary / intel);
silence resync ×12; go_paper auditor crash. **P3:** single refusal
reason dominates Ideas.

Backlog touched: CI-0002, 0005, 0010, 0019, 0024, 0029, 0032, 0039,
0050, 0063, 0064.

---

## Core functionality scorecard

| Lane | Verdict | Evidence |
|---|---|---|
| **Readiness / SLO** | **PASS-ish** (2 min burn) | OK 358 / FEED_DOWN 2; degraded-but-ready **0** |
| **Dhan option chain** | **PASS** | 787–788 publishes/index; max gap 1 m; no scrape; no entitlement fail |
| **Spot / WS feed** | **PASS with 2 blips** | 10:23 `no_fresh_spot,feed_not_live` (feed_age 11.4 s, Sensex chain_age 48 s) → heal 10:24; 12:39 `feed_not_live` → OK 12:40 |
| **Pre-market / auction** | **PASS** | Digest sealed 09:00 HIGH_SHOCK; auctions discovered ~09:08 all three |
| **Cash 1m tape** | **PASS** | NIFTY/BN/SX 376 in-session (sentinel also 399 incl. pre/post) |
| **FUT 1m tape** | **WARN** | NF/BN-FUT full; SX-FUT 356/376, gaps 14:48–15:35 (2–5 m) |
| **Orderbook heatmap** | **PASS** | Depth from ~09:09–09:15 through 15:39; 246k slices |
| **Footprint** | **PASS** | 5m bars NF 574 / BN 737 / SX 968 session-long |
| **TPO / VP / Strike S/R** | **PASS** | Structural snapshots ×3; S/R levels 8; ideas 7; paper 7 StrikeSR |
| **Sentinel signals** | **PASS** (P&L market) | NF 46 / BN 58 / SX 33 scored; hit rates market outcome |
| **Trade Ideas** | **WARN** | 309 triggers; 89 refuses (ATM IV / 0DTE roll) — expected on Nifty expiry afternoon |
| **GO desk** | **PASS** (gates) | 103 EMIT + 3 STAGE (all Nifty); skips honest; paper 2 RATIO + 1 late EXHAUSTION |
| **Gamma blast** | **PASS** | Nifty expiry: 54,699 ticks, blast window 12:59–15:29 |
| **Commentary** | **PASS** | 123 entries; banned phrases 0 |
| **Wall-chase** | **PASS** | 3 episodes; 0 active after session |
| **Promotes / restarts** | **PASS in cash** | Five promotes **00:01–01:01** only (241→245); CI `in_session_starts` empty. Cash-hours promote guard held. |
| **UI responsiveness** | **FAIL (felt dark)** | 6.2k slow HTTP — primary operator pain |

---

## The two “dark” minutes (FEED_DOWN)

| IST | Reasons | Context | Recovery |
|---|---|---|---|
| **10:23:58** | `no_fresh_spot,feed_not_live` | feed_age **11.4 s**; Sensex chain_age **48 s** | **10:24:24** `feed.recovery_tape_heal` + FUT recovery_sync ×3; ready again **10:24:58** |
| **12:39:04** | `feed_not_live` | feed_age **11.4 s**; ingest still OK (0.6 s) | Ready **12:40:04**. Nearby: `chain.timing` worker **26.8 s** (single call); `process.started` cadence ~5 m (lane/job markers, not dual-stack restarts) |

These are real, short, and correctly painted not-ready. They do **not**
explain a day-long dark desk.

---

## Why it felt dark anyway

1. **Cockpit poll latency.** `/api/cockpit-data` alone **2,398** slow logs
   — status tiles and GEX panels hitch even when readiness is OK.
2. **Commentary + market-intel** another **~3.1k** slow — narrative and
   breadth panels lag.
3. **Heatmap / orderflow APIs** ~467 slow — OF panels can look “stuck”
   while depth DB is actually filling.
4. **Nifty expiry Ideas noise.** ATM IV missing ×52 and 0DTE roll-off ×29
   empty the Ideas latch in stretches — reads as “ideas dark” without
   readiness red.
5. **SENSEX-FUT afternoon chop** (14:48–15:35 gaps + resyncs) — Sensex
   Sentinel/OF can look thin late day while cash tape is fine.

Contrast **14-Dec:** entitlement → scrape → Sensex forever degraded →
**95%** not-ready. **15-Dec:** books were live Dhan; the pain moved to
**latency + expiry gating + brief WS blips**.

---

## Paper / GO / Strike S/R (outcomes, not defects)

| Family | N | Wins | Net ₹ |
|---|---:|---:|---:|
| GO / RATIO_REVERSAL | 2 | 1 | **+3,195** |
| Sentinel | 30 | 9 | +115 |
| StrikeSR | 7 | 4 | −941 |
| Other (late EXHAUSTION) | 1 | 0 | −148 |
| **Total** | **40** | **14** | **+2,221** |

GO skips (49): lunch_chop 16 · same_side_cooldown 14 ·
counter_flow_bullish_leg 7 · opening_auto_fire_window 5 · same_side_open 4
· premium_below_floor 2 · after_entry_cutoff 1. **No** `book_nse_scrape`
skips (unlike 14-Dec).

GO auditor ERROR at EOD was `unable to open database file` on
`go_efficiency.db` (lock/path during eval) — DB is present and readable
offline (106 events today). Re-run eval or fix auditor open mode; not a
live GO outage.

---

## OrderFlow / TPO deep note

| Surface | 15-Dec |
|---|---|
| Futures map | Resolved overnight on each promote; in-session Full FUT present (depth from open) |
| Depth slices | NF 59k · BN 58k · SX 129k (09:09/09:15→15:39) |
| Footprint 5m | Continuous |
| SENSEX-FUT 1m holes | 10 gaps after 14:48 (worst 5 m); CI 356/376 |
| Silence resync | 12 (NIFTY-FUT 3 · SENSEX-FUT 9) |
| Cash TPO input | Intact (376 bars) |

No morning OrderFlow blackout like 14-Dec’s empty FUT map to 09:53.

---

## Reliability scorecard

| Metric | Value | Notes |
|---|---|---|
| Process version | v5.3.245 | Tip all cash session |
| Ready minutes (CI session) | 358 / 360 | burn 0.56% |
| Not-ready | 2 | both FEED_DOWN |
| Degraded-but-ready | 0 | scrape honesty held |
| Watchdog restarts | 0 | |
| In-session promote | 0 | overnight 241–245 only |
| VWAP Ideas refuses after open | 0 | |
| http.slow | 6,238 | dominant operator pain |

---

## Plan (15-Dec)

| Sev | Cut | Action |
|---|---|---|
| **P1** | UI / API latency (cockpit-data, commentary, intel) | **Fixed:** commentary + market-intel TTL 4s + single-flight (CI-0050 pattern); cockpit-data TTL 2s→3s |
| **P1** | Dhan rate-gate p50 6.2 s | Phase stagger already on tip (CI-0002); 15-Dec sample n=3 only — leave budget alone this cut |
| **P1** | SENSEX-FUT afternoon gaps + silence resync | **Fixed:** tip-owned internal heal threshold 5m→3m (2m thrash floor kept) |
| **P2** | Two FEED_DOWN flashes (10:23, 12:39) | Recovery heal held; no code change — blips were ≤1 min |
| **P2** | go_paper auditor DB open ERROR | **Fixed:** `AuditContext.ro` tries ro → immutable → copy-on-read |
| **P3** | Ideas ATM IV / 0DTE roll on Nifty expiry | Held — refuses stay honest (no invent) |
| — | Strict scrape honesty (v5.3.237+) | **Held** — no scrape-ready minutes |
| — | Cash-hours promote guard | **Held** — no mid-cash promotes |
| — | CONT_BEAR demotion | Keep |

### Deferred

- Multi-day CONT_BEAR join.
- Heatmap latency after gate p50 is under 5 s.
- Further Dhan gate budget if p50 stays >5 s with a real sample (n≫3).

## Disclaimer

Decision-support tooling, not financial advice. The user confirms all decisions.
