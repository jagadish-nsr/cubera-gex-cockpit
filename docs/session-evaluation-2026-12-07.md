# Session Evaluation — Monday, 7-Dec-2026

Prod: v5.3.204 (38b20b6, Strike S/R ledger across sessions). Dev is four commits
ahead (82b6d44, 6a40a79, 24e3f38, 5188629). None of them ran in prod today.
Automated CI eval (`docs/ci-evals/2026-12-07.md`): **FAIL**, P0=1, P1=3, P2=3, P3=1.

Decision-support tooling, not financial advice. Every paper number below is a
1-lot simulation after costs; nothing was auto-executed.

## Headline

1. **Paper book +₹38,459 on 19 trades (12 wins)**. Almost all of it is Strike S/R
   (+₹37,189 on 8). Two Bank Nifty fades made ₹33,177, or 86% of the day.
2. **The GO desk lost again: −₹3,046 on 5 stages (2 wins).** Neither the
   book/flip conflict cap (dev 82b6d44) nor the trend-day fade veto (dev) would
   have stopped any of them as written. The veto cannot fire during the session
   (see "Decision-support gaps" below).
3. **P0 reliability: the Sensex chain went degraded from 15:00 to 15:32.** Dhan returned
   a Sensex chain with underlying price `0`. The adapter only rejects `None`,
   so the shared parser raised "NSE payload missing underlyingValue". The source
   was Dhan, not NSE. The breaker opened twice and the last-known-good book was served.
   The chain never saw the Sensex close (last chain spot 84,264.89; settle 84,478.13).
4. **Point-in-time defect in Strike S/R tier stats.** An ACTIVE idea's tier is
   overwritten with the level's later tier. Two Nifty ideas entered as PROMOTE and
   are now stored as GOLD. Tier hit rates are look-ahead-contaminated.
5. **Two dev fixes would have caught bugs seen today but are not in prod.**
   The kill-text fix: the Sensex watch kill text again said ₹84,589 while the
   kill level was 84,000. The Sensex-FUT resync fix: 38 resyncs.

## Market

| Index | Prev close | Settle | Change | Gap regime | Closing CVD | Bias |
|---|---:|---:|---:|---|---:|---|
| Nifty | 25,698.90 | 25,921.20 | **+222.3 (+0.87%)** | AUCTION_BALANCED, filled | +279,251 | Net buyers |
| Bank Nifty | 64,118.75 | 64,265.60 | +146.9 (+0.23%) | AUCTION_BALANCED, filled | +17,385 | Net buyers |
| Sensex | 83,796.94 | 84,478.13 | **+681.2 (+0.81%)** | MODERATE_DRIFT, filled | +4,612 | Net buyers |

Trend-up day led by Nifty and Sensex. The opening plan was MAP ONLY / NO BOOK TRADE.
The path thesis stayed `MAP_OK` at every checkpoint (09:09 → 15:30).

## Reliability / app performance

| Metric | Value | Notes |
|---|---|---|
| Readiness (CI SLO window) | 13/361 min not ready (3.6%) | All Sensex; the outage ran on to 15:32, past the window |
| Chain publishes | 788 / 787 / 787 | Nifty / Bank Nifty / Sensex. Sensex 15:00–15:32 were LKGS republishes |
| Slow HTTP (>2 s) | 7 | Clean apart from the Sensex window |
| Sensex-FUT silence resyncs | 38 | 4-Dec: 27. The fix is dev-only (5188629) |

### Sensex 15:00–15:32 timeline (ingest log)

| Time (IST) | Event |
|---|---|
| 15:00:10 | Last good Sensex chain (spot 84,164.28) |
| 15:00:40 | Fetch fails: "NSE payload missing underlyingValue (spot)". LKGS served; derivatives frozen |
| 15:01:40 | CircuitBreaker OPEN after 3 failures |
| 15:03:40 | `spot_stale` flips True (spot held 210 s) |
| 15:04:17 | **Sensex CALL watch opens on the frozen spot 84,164.28** |
| 15:09:11 | Canary succeeds; breaker closes; live chain resumes |
| 15:15:40 | Fails again; OPEN at 15:16:40 |
| 15:31:41 | Breaker closes. 15:34 chain is live, but spot is still held 150 s (84,264.89) |

**Root cause (code-verified).** `dhan_live.fetch_chain` does `spot = spot or sp`
and raises only if `spot is None`. A Dhan underlying `last_price` of `0.0`
passes the adapter. `parse_nse_option_chain` then evaluates
`records.get("underlyingValue") or ...`, which turns `0.0` into `None` and raises
the NSE-named error. In the retained logs this happened only on 7-Dec, between 15:00 and 15:32 (17 LKGS
events). It is a new failure mode, not a repeat of CI-0036.

**What went right.** Fail-loud worked. Readiness went red, LKGS was labelled
degraded, and the derivative freeze zeroed Sensex derivatives.

**What did not.**
- The watch engine opened an episode at 15:04 on the frozen book.
- `chain.published` does not log `is_degraded`/`circuit_state`. Its `oi_stale` field uses
  `OI_STALE_HOURS = 30`, so it can never flag a 15-minute intraday freeze. The log
  record looks like a live book.
- The Sensex close was never captured by the chain. The watch resolved at
  84,264.89, more than 200 points below settle.

## Strike S/R deep dive (prod v5.3.204: ledger, stateful levels, fade ideas, auto paper)

### What the ledger did

4-Dec levels, POCs and FVGs carried into 7-Dec correctly (2abbe54 behaved as
designed). 9 ideas were minted. 8 were auto-papered. 1 was minted at 15:30 and left ACTIVE
(Bank Nifty 64100 R PE, never papered). A first-touch replay on 1-minute bars
matches every booked outcome. The 15:00:00 exit stamps are legitimate: the first
touch was at 14:57, booked on the 15:00 5-minute close.

| Created | Idx | Level | Tier at entry | Stored tier | Idea | Outcome | Net ₹ |
|---|---|---|---|---|---|---|---:|
| 10:15 | NF | 25750 R | PROMOTE | GOLD | PE fade | SPOT_INVAL | −4,489 |
| 10:30 | NF | 25700 S | PROMOTE | PROMOTE | CE fade | TARGET | +4,479 |
| 10:30 | SX | 83800 S | PROMOTE | PROMOTE | CE fade | TARGET | +6,495 |
| 11:15 | BN | 64000 R | PROMOTE | PROMOTE | PE fade | TARGET | +14,237 |
| 13:00 | BN | 63900 R | PROMOTE | PROMOTE | PE fade | SPOT_INVAL | −3,496 |
| 13:00 | BN | 63800 S | GOLD+ | GOLD+ | CE fade | TARGET | +18,940 |
| 13:00 | SX | 84000 R | PROMOTE | PROMOTE | PE fade | SPOT_INVAL | −2,730 |
| 13:15 | NF | 25750 S | PROMOTE | GOLD | CE fade | TARGET | +3,753 |
| 15:30 | BN | 64100 R | PROMOTE | PROMOTE | PE fade | ACTIVE, no paper | — |

### Findings

1. **Tier look-ahead (P1, point-in-time rule).** `evaluate`/refresh of an ACTIVE
   idea calls `update_idea_outcome(tier=level.tier)`. Nifty 25750 S had 2
   rejections at its 13:15 mint (12:45, 13:00), so it was PROMOTE. Rejections at 14:00
   and 14:45 later relabelled it GOLD, and it hit target at 15:00. The paper trade
   name still says PROMOTE. **Tier stats on entry tier: GOLD+ 1/1 (+₹18,940),
   PROMOTE 4/7 (+₹18,249), GOLD 0 entries.** The stored-tier view ("GOLD 1/2") is
   wrong. Freeze `tier_at_entry` and report on it. A live tier can be shown separately.
2. **Directional beta, not proven level skill.** CE fades at support went 4/4
   (+₹33,667). PE fades at resistance went 1/4 (+₹3,522). With 4-Dec, that is CE 5/5
   and PE 1/5 across two up days. Eight ideas cannot separate level skill from
   trend. Do not size up on this.
3. **Concentration.** Two Bank Nifty ideas made ₹33,177 (86% of the paper day).
   The Bank Nifty lot is 30 and premiums are about ₹950–1,270, so one Bank Nifty idea risks about ₹38k at the 50% option stop.
4. **Same-second opposite pair (CI P2).** At 13:00:00 Bank Nifty minted a 63900 R PE and
   a 63800 GOLD+ S CE with spot at 63,825. Both sit inside a 100-point box, so the pair is a long
   strangle, not two fades. Net +₹15,444, but only because the move resolved
   one way.
5. **Exit fill can overstate.** Target exits book `max(LTP, option_target)`.
   When the spot target triggers first, the booked fill is the option target even
   if LTP was lower. Several exits equal `option_target` exactly. Book LTP when
   the spot leg is the trigger.
6. **Dual target rule.** NF 25750 CE booked TARGET on option premium. Its spot target was
   only touched at 15:29. That is consistent with the rule, but the journal should say
   which leg fired.
7. **Late mint.** A Bank Nifty 64100 R idea was minted at 15:30:00 and left ACTIVE overnight.
   Ideas should not mint at or after 15:25.
8. **Prior-session POCs mitigated by a 09:00 bar** (possibly pre-open). Mitigation should
   use bars from 09:15 onward only.

## Decision efficiency

### Paper book (1 lot, after costs)

| Source | Trades | Wins | Net ₹ |
|---|---:|---:|---:|
| Strike S/R | 8 | 5 | **+37,189** |
| Sentinel | 6 | 5 | +4,315 |
| GO desk | 5 | 2 | −3,046 |
| **Total** | **19** | **12** | **+38,459** |

### GO desk

| Stage | Idx | Playbook | Leg | Size | Soft flags | Net ₹ |
|---|---|---|---|---|---|---:|
| 09:15:44 | NF | ICEBERG_FADE | BUY 25750 CE | HALF | unusual_oi_vol, tape_incomplete, structural_overlap_near, opening_no_book | +314 |
| 09:17:49 | SX | STRUCTURE | BUY 84300 CE | HALF | unusual_oi_vol, tape_incomplete, opening_no_book | −1,081 |
| 12:26:11 | NF | VOL_DISPERSION | BUY 25750 PE | HALF | unusual_oi_vol, lunch_chop, structural_overlap_near, opening_no_book | −1,832 |
| 12:52:10 | NF | ICEBERG_FADE | BUY 25750 CE | HALF | unusual_oi_vol, lunch_chop, structural_overlap_near, opening_no_book | −570 |
| 13:41:04 | NF | MOMENTUM | BUY 25750 PE | HALF | unusual_oi_vol, structural_overlap_near, opening_no_book | +124 |

- **Two FIREs into the opening plan's "MAP ONLY".** 09:15 and 09:17 staged with
  `tape_incomplete` and `opening_no_book` as soft flags. The opening plan was
  `SUPERSEDED` by then, so nothing enforced the "confirm after post-09:15 hold" note.
- **Soft flags carry no information.** `opening_no_book` is on 5/5 stages,
  including 13:41, so it never clears. `unusual_oi_vol` is on 5/5. Every stage was HALF.
  A flag that is always on does not de-size anything.
- **Two P&L books, by design but unlabelled.** `go_open` books from the decision-time premium
  (−₹2,771 total). `paper_trades` books from the staged fill (−₹3,046). On 92DA the entry was
  ₹121.65 versus ₹127.88. Exits match. Label them "signal" and "fill".

### Recommendations

256 recommendations: 142 (55%) in the 09:00 hour, 234 (91%) EXPIRED, 7 target and 10 SL among the 17 that resolved.
Calls and puts were almost 50/50 on a trend-up day, and 67% were HIGH tier. The same six playbooks
fire for each symbol on every refresh (about 39 each), so the list reads as a menu, not a
ranking. **28 recommendations triggered after 15:30** (Sensex 17, Nifty 11; last at 15:39:01).
Dev 24e3f38 moved *watch* triggers to the session calendar, but not recommendations.
CI marked Recommendations PASS and missed this.

### Sentinel order flow

74 signals across Nifty, Bank Nifty and Sensex futures (28/26/20).

| Type | n | Target | Stop | Avg 15m pts |
|---|---:|---:|---:|---:|
| CONTINUATION_BULL | 19 | 4 | 6 | −13.6 |
| CVD_DIVERGENCE_BULL | 18 | 9 | 4 | +17.0 |
| CONTINUATION_BEAR | 17 | **0** | **17** | **−76.2** |
| CVD_DIVERGENCE_BEAR | 14 | 5 | 7 | −8.0 |
| EXHAUSTION_DOWN | 4 | 4 | 0 | +84.9 |
| ABSORPTION_BEAR | 2 | 0 | 1 | −6.9 |

`CONTINUATION_BEAR` went 0/17 against strong buyer flow. It needs a session-flow
gate (live 1-minute CVD and VWAP side), not a fixed rule.

### Wall-chase watch

One episode: Sensex CALL WATCH, 15:04:17 → EXPIRED 15:30, MFE +100.6 / MAE −26.5.
It **opened on the frozen LKGS spot**. Its kill text (₹84,589) contradicts its kill
level (84,000), the same bug as 4-Dec. That fix is in dev (24e3f38) and not in prod.
CI marked the watch PASS and missed both problems.

## Decision-support gaps: recent fixes vs today's evidence

| Change | Status | Today's evidence | Verdict |
|---|---|---|---|
| Strike S/R ledger across sessions (2abbe54) | Prod | 4-Dec levels carried; outcomes replay exactly | Works. Fix tier look-ahead |
| Strike S/R fade ideas + auto paper (47d4827) | Prod | +₹37k, but CE-only edge and 86% from two Bank Nifty trades | Keep paper-only; collect sample |
| Book/flip + GEX/DEX conflict cap (82b6d44) | Dev | 0 of 5 GO stages were in conflict | Harmless; no effect today |
| Trend-day desk fade veto (82b6d44) | Dev | **Cannot fire in session.** `sentinel_daily_cvd` and `thesis_outcome` are written at 16:09; `orderflow_bias` is empty intraday; path state is MAP_OK from 09:09 | **Do not promote as-is** |
| Playbook de-size (6a40a79) | Dev | Not measurable from prod today | Verify on replay before promote |
| Watch on session calendar + kill-text rewrite (24e3f38) | Dev | Kill-text bug recurred in prod | Promote |
| Sensex-FUT resync hygiene (5188629) | Dev | 38 resyncs in prod | Promote; measure the resync count next session |

**Trend-day veto, point-in-time counterfactual.** Live 1-minute Nifty-FUT CVD was
+4.2k at 09:15, +42.1k at 12:26, +73.0k at 12:52 and +100.5k at 13:41. A veto
on live CVD ≥ 40k for the three desk playbooks would have blocked 12:26 VOL_DISPERSION
(−₹1,832) and 12:52 ICEBERG_FADE (−₹570), saving ₹2,402. But 12:52 was a CE buy *with*
the flow. Keying the veto on playbook name is mis-specified. Key it on the
leg direction against live session flow.

## CI evaluator blind spots

CI flagged the Sensex outage, the resyncs and the duplicate pair correctly. It passed
Recommendations and Watch while missing the 28 post-close recommendations, the watch
opened on a degraded book, and the kill-text/kill-level contradiction.

## Scorecard

| Area | Grade | Why |
|---|---|---|
| Feed reliability | C | 32-minute Sensex outage from a Dhan zero spot; fail-loud worked |
| Strike S/R | B− | Profitable and replay-exact; tier look-ahead and directional beta |
| GO desk | D | 2/5, −₹3k, FIREs into MAP ONLY, uninformative soft flags |
| Recommendations | D | 91% expired, 28 after close, no directional ranking |
| Sentinel | C+ | Paper 5/6; CONTINUATION_BEAR 0/17 on a buyer day |
| Watch | D | One episode, on a frozen book, with contradictory kill text |

## Follow-ups (priority order)

1. **P0** Dhan adapter: treat a non-positive spot as missing. Fall back to the WS
   spot store or the index quote, and name the source in the error ("Dhan chain spot
   0"), not NSE. Add a hand-checkable test with `last_price: 0`.
2. **P1** Strike S/R: freeze `tier_at_entry` on the idea, and compute tier stats
   from it only. Test: a level promoted after entry must not change the idea's
   entry tier.
3. **P1** Watches and alerts must not open while the book is degraded (LKGS /
   breaker OPEN).
4. **P1** Rewrite or drop the trend-day veto. It should use live 1-minute futures CVD and the VWAP side
   against the leg direction. Point-in-time test: no post-close field may be read.
5. **P1** Promote 24e3f38 (kill text and session calendar) and 5188629 (resync hygiene) after a review.
6. **P2** Recommendations: no triggers at or after 15:30 (session calendar, same as watches).
7. **P2** Sentinel: gate `CONTINUATION_*` by live session flow.
8. **P2** GO: `opening_no_book` must clear after the opening window. A soft flag present on
   every stage should be reviewed or removed.
9. **P2** Strike S/R: no mint at or after 15:25. Book LTP when the spot leg triggers the target. Suppress
   opposite-side same-second pairs inside one strike box. Mitigate POCs on bars from 09:15 onward only.
10. **P2** Log `is_degraded` and `circuit_state` on `chain.published`.
11. **P3** Label `go_open` P&L "signal" and `paper_trades` P&L "fill" in the UI and evals.

Still assumed (VERIFY): `ROUND_TRIP_MFE_PCT=0.10` (6a40a79), `SPOT_GAP_STEPS=2`
(82b6d44), and the `_STRONG_BUYER_CVD` floors (Nifty 40k, Bank Nifty 100k, Sensex 500). The floors are
estimates, not calibrated.
