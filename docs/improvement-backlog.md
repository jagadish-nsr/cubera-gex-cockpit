# Improvement backlog

Generated from `~/.cubera/ci_agent.db`. Do not edit by hand.
Two human gates apply to every item: approval to implement, then a manual `scripts/promote.sh`.

Status counts: DEFERRED 2, PROMOTED 14

## DEFERRED

### CI-0001 [P2] Spot was held on 7.04% of chain publishes

- Workflow: topology; category: data-quality
- Seen 1 time(s), first 2026-11-26, last 2026-11-26
- Fingerprint: `7c6931d3aa14ccf6`

### CI-0005 [P2] /api/cockpit-data logged 536 slow responses in one session

- Workflow: topology; category: latency
- Seen 1 time(s), first 2026-11-26, last 2026-11-26
- Fingerprint: `ed5b41d44d1b751f`

## PROMOTED

### CI-0002 [P1] Dhan rate-gate wait p50 is 29.9s (limit 5s)

- Workflow: topology; category: latency
- Seen 2 time(s), first 2026-11-26, last 2026-11-27
- Fingerprint: `aedfdabb73cc79db`
- Root cause: E1 shows ingest chain pulls are dominated by time blocked on the shared Dhan chain rate gate (p50 gate_ms 29892.7 over 1214 chain.timing events), not by slow HTTP. The three index background ingest loops align on the same wall-clock interval, so each cycle’s multi-call chain pull arrives as a synchronized burst and queues behind the same gate bucket; contention from parallel indices and any other process on the account turns that into sustained waits (E2 still shows p50 gate_ms 21721.4).
- Fix plan: In app/live_fetcher._loop, add a stable per-symbol phase offset on the fetch grid for NIFTY, BANKNIFTY, and SENSEX (even thirds of the configured interval, chosen by exact symbol match via config.get_index, not substring checks) so only one index’s multi-call pull is at the gate at a time while keeping the same 30s refresh budget.
- Test plan: Add tests/test_live_fetcher_chain_phase.py with a unit test for the new phase-offset helper: for interval 30 the three index symbols return distinct offsets and the span between smallest and largest is at least 18 seconds. The test fails on the current aligned grid and passes after the stagger is wired into _loop.
- Target files: `app/live_fetcher.py`
- Success metric: dhan_gate_ms p50 (ingest chain.timing gate_ms) (baseline 29.9, expect down, min sample 2)
- Plan hash: `b6a6ecc5f855`
- Approved by admin at 2026-11-30T06:19:23+05:30 (fixer cursor_sdk/composer-2.5)
- Promoted as admin at 2026-11-30T06:23:33+05:30

### CI-0003 [P1] 204 minutes were CHAIN_DEGRADED but still reported ready

- Workflow: topology; category: data-truth
- Seen 1 time(s), first 2026-11-26, last 2026-11-26
- Fingerprint: `b3ccc639303abfdc`
- Root cause: A chain in CHAIN_DEGRADED could still leave readiness ready, so the cockpit showed a degraded book as live.
- Fix plan: build_readiness adds chain_degraded:<symbols> whenever any chain is degraded during the open, so ready is false and the mode is CHAIN_DEGRADED. Already on dev; this promote ships it.
- Test plan: tests/test_session_start_contract.py::test_readiness_is_not_ready_while_any_chain_is_degraded
- Target files: `app/readiness.py`
- Success metric: minutes CHAIN_DEGRADED while ready (baseline 204, expect down, min sample 1)
- Plan hash: `adbd1d636c10`
- Approved by admin at 2026-11-30T08:16:36+05:30 (fixer manual/dev-session)
- Promoted as v5.3.177 at 2026-11-30T08:27:14+05:30

### CI-0006 [P1] NIFTY tape has 34 of ~76 rows (last 13:02)

- Workflow: market_data; category: completeness
- Seen 1 time(s), first 2026-11-26, last 2026-11-26
- Fingerprint: `36de2d8f7b5ffc8a`
- Root cause: The 5-minute fire lock was held through the expiry blast, so later fires never wrote rows after about 13:05.
- Fix plan: The logger releases the fire lock before the blast loop. Already on dev; this promote ships it. Historical rows are not backfilled.
- Test plan: scripts/log_timeseries.py releases the lock before _run_blast_window; the next session should reach the usual ~76 rows.
- Target files: `scripts/log_timeseries.py`
- Success metric: missing NIFTY tape rows versus ~76 (baseline 42, expect down, min sample 1)
- Plan hash: `3f6c97bda8b3`
- Approved by admin at 2026-11-30T08:16:36+05:30 (fixer manual/dev-session)
- Promoted as v5.3.177 at 2026-11-30T08:27:14+05:30

### CI-0007 [P1] BANKNIFTY tape has 33 of ~76 rows (last 13:03)

- Workflow: market_data; category: completeness
- Seen 1 time(s), first 2026-11-26, last 2026-11-26
- Fingerprint: `d7aca58c538b4838`
- Root cause: Same fire-lock hold as NIFTY: the expiry blast skipped later BANKNIFTY tape rows.
- Fix plan: The logger releases the fire lock before the blast loop. Already on dev; this promote ships it. Historical rows are not backfilled.
- Test plan: Same lock release covers BANKNIFTY; the next session should reach the usual ~76 rows.
- Target files: `scripts/log_timeseries.py`
- Success metric: missing BANKNIFTY tape rows versus ~76 (baseline 43, expect down, min sample 1)
- Plan hash: `7000e5c07343`
- Approved by admin at 2026-11-30T08:16:36+05:30 (fixer manual/dev-session)
- Promoted as v5.3.177 at 2026-11-30T08:27:14+05:30

### CI-0008 [P1] SENSEX tape has 32 of ~76 rows (last 13:04)

- Workflow: market_data; category: completeness
- Seen 1 time(s), first 2026-11-26, last 2026-11-26
- Fingerprint: `a13ea97213c7ed29`
- Root cause: Same fire-lock hold as NIFTY: the expiry blast skipped later SENSEX tape rows.
- Fix plan: The logger releases the fire lock before the blast loop. Already on dev; this promote ships it. Historical rows are not backfilled.
- Test plan: Same lock release covers SENSEX; the next session should reach the usual ~76 rows.
- Target files: `scripts/log_timeseries.py`
- Success metric: missing SENSEX tape rows versus ~76 (baseline 44, expect down, min sample 1)
- Plan hash: `928bf4032b2c`
- Approved by admin at 2026-11-30T08:16:36+05:30 (fixer manual/dev-session)
- Promoted as v5.3.177 at 2026-11-30T08:27:14+05:30

### CI-0009 [P1] Pre-open digest sealed at 2026-11-26 13:13:25 IST, after the open

- Workflow: premarket; category: timeliness
- Seen 1 time(s), first 2026-11-26, last 2026-11-26
- Fingerprint: `f5c1af05ed1b9d9b`
- Root cause: resolve_pre_open_digest called seal_digest after the open when no seal file existed, so a 13:13 compose was stored as the pre-open seal.
- Fix plan: A digest composed at or after 09:15 is returned unsealed. The seal file is written only during the pre-open window.
- Test plan: tests/test_pre_open_digest.py::test_late_build_keeps_only_headlines_from_before_the_open
- Target files: `analytics/pre_open_digest.py`
- Success metric: pre-open seals stamped after 09:15 IST (baseline 1, expect down, min sample 1)
- Plan hash: `8a304e235c68`
- Approved by admin at 2026-11-30T08:16:36+05:30 (fixer manual/dev-session)
- Promoted as v5.3.177 at 2026-11-30T08:27:14+05:30

### CI-0012 [P1] 3 paper buys filled below Rs 1 (quote artefact)

- Workflow: go_paper; category: data-truth
- Seen 1 time(s), first 2026-11-26, last 2026-11-26
- Fingerprint: `1544923cc7c87684`
- Root cause: open_trade accepted a BUY whose premium was under Rs 1, which is a quote artefact.
- Fix plan: open_trade refuses a BUY under Rs 1. A short wing under Rs 1 still opens. The cockpit routes return that refusal as HTTP 400.
- Test plan: tests/test_journal.py::test_open_trade_refuses_a_late_entry_and_a_sub_rupee_buy
- Target files: `data/journal/store.py`, `web_server.py`
- Success metric: paper BUY fills below Rs 1 (baseline 3, expect down, min sample 1)
- Plan hash: `fc2bc0f159fd`
- Approved by admin at 2026-11-30T08:16:36+05:30 (fixer manual/dev-session)
- Promoted as v5.3.177 at 2026-11-30T08:27:14+05:30

### CI-0014 [P1] commentary.narrator.client logged 107 errors: Narrator generation error: Object of type datetime is not JSON serializable

- Workflow: log_errors; category: errors
- Seen 1 time(s), first 2026-11-26, last 2026-11-26
- Fingerprint: `a0ea22fa97ba71a6`
- Root cause: commentary story JSON raised 'Object of type datetime is not JSON serializable', and each failure was logged as a narrator generation error.
- Fix plan: The commentary prompt dump uses json default=str. Already on dev; this promote ships it.
- Test plan: analytics/llm_prompts.py _dumps(..., default=str).
- Target files: `analytics/llm_prompts.py`, `commentary/narrator/client.py`
- Success metric: narrator generation errors from a non-serializable datetime (baseline 107, expect down, min sample 1)
- Plan hash: `cac4e14a3ab7`
- Approved by admin at 2026-11-30T08:16:36+05:30 (fixer manual/dev-session)
- Promoted as v5.3.177 at 2026-11-30T08:27:14+05:30

### CI-0004 [P2] /api/wall-chase-watch logged 1542 slow responses in one session

- Workflow: topology; category: latency
- Seen 1 time(s), first 2026-11-26, last 2026-11-26
- Fingerprint: `af5463d6fa25002c`
- Root cause: wall-chase-watch hopped the shared thread pool six times per poll, so the route logged 1542 slow responses.
- Fix plan: One shared build for all three indices, cached for 3 seconds. Already on dev; this promote ships it.
- Test plan: The handler returns the cached payload inside the TTL; session slow-count for this route should fall under 200.
- Target files: `web_server.py`
- Success metric: slow /api/wall-chase-watch responses in one session (baseline 1542, expect down, min sample 1)
- Plan hash: `ae79808f241a`
- Approved by admin at 2026-11-30T08:16:36+05:30 (fixer manual/dev-session)
- Promoted as v5.3.177 at 2026-11-30T08:27:14+05:30

### CI-0010 [P2] The Sentinel stream went silent and was resynced 20 times

- Workflow: order_flow; category: reliability
- Seen 2 time(s), first 2026-11-26, last 2026-11-27
- Fingerprint: `89562c25104b18c5`
- Root cause: The silence poll treated an older hole inside the window as a live gap while ticks were fresh, so SENSEX-FUT was resynced over and over.
- Fix plan: Resync only when the latest 1-minute bar is stale, or when ticks themselves go quiet. Already on dev; this promote ships it.
- Test plan: sentinel/feed/live.py trailing_1m_gap_minutes; a fresh tick with an older hole does not schedule a resync.
- Target files: `sentinel/feed/live.py`
- Success metric: SENSEX-FUT silence resyncs in one session (baseline 20, expect down, min sample 1)
- Plan hash: `f0227f680476`
- Approved by admin at 2026-11-30T08:16:36+05:30 (fixer manual/dev-session)
- Promoted as v5.3.177 at 2026-11-30T08:27:14+05:30

### CI-0011 [P2] 4 paper entries were opened at or after 15:30

- Workflow: go_paper; category: rules
- Seen 1 time(s), first 2026-11-26, last 2026-11-26
- Fingerprint: `9c8ca31a1eabe5cc`
- Root cause: open_trade accepted a new paper entry at or after the 15:30 cash close.
- Fix plan: open_trade refuses a weekday entry at or after 15:30 IST. The cockpit routes return that refusal as HTTP 400.
- Test plan: tests/test_journal.py::test_open_trade_refuses_a_late_entry_and_a_sub_rupee_buy
- Target files: `data/journal/store.py`, `web_server.py`
- Success metric: paper entries opened at or after 15:30 IST (baseline 4, expect down, min sample 1)
- Plan hash: `980f57c809ee`
- Approved by admin at 2026-11-30T08:16:36+05:30 (fixer manual/dev-session)
- Promoted as v5.3.177 at 2026-11-30T08:27:14+05:30

### CI-0013 [P2] Only 1 of 101 commentary lines came from the model; the rest used the fallback

- Workflow: commentary; category: reliability
- Seen 1 time(s), first 2026-11-26, last 2026-11-26
- Fingerprint: `c08a878bff36bd11`
- Root cause: Narrator prompt JSON died on a datetime, so 100 of 101 commentary lines fell back to the heuristic.
- Fix plan: The commentary prompt dump uses json default=str. Already on dev; this promote ships it. This is the same fault as CI-0014.
- Test plan: analytics/llm_prompts.py _dumps(..., default=str); a datetime in the story no longer raises.
- Target files: `analytics/llm_prompts.py`
- Success metric: commentary lines that used the heuristic fallback (baseline 100, expect down, min sample 1)
- Plan hash: `d5a494895d69`
- Approved by admin at 2026-11-30T08:16:36+05:30 (fixer manual/dev-session)
- Promoted as v5.3.177 at 2026-11-30T08:27:14+05:30

### CI-0016 [P2] 1 watch episodes were still ACTIVE after the session

- Workflow: watch; category: data-truth
- Seen 1 time(s), first 2026-11-27, last 2026-11-27
- Fingerprint: `ddfdd8b47b053412`
- Root cause: An ACTIVE watch expires only when a later spot is evaluated, so one left ACTIVE after the session.
- Fix plan: After 15:40 IST the Nifty post-market poller expires leftover ACTIVE watches, stamped at the 15:30 close.
- Test plan: tests/test_watch_episode.py::test_session_end_sweep_expires_a_watch_nobody_evaluated
- Target files: `analytics/watch_episode.py`, `data/pre_post_market.py`
- Success metric: watch episodes still ACTIVE after the session (baseline 1, expect down, min sample 1)
- Plan hash: `c80bf78004b8`
- Approved by admin at 2026-11-30T08:16:36+05:30 (fixer manual/dev-session)
- Promoted as v5.3.177 at 2026-11-30T08:27:14+05:30

### CI-0015 [P3] NIFTY tape carries 1 rows flagged stale

- Workflow: market_data; category: data-quality
- Seen 1 time(s), first 2026-11-27, last 2026-11-27
- Fingerprint: `0d8ffd4625bb2349`
- Root cause: A degraded chain was written with stale left false, so one bad row was not flagged.
- Fix plan: A degraded chain marks the tape row stale. Already on dev; this promote ships it.
- Test plan: tests/test_timeseries.py::test_degraded_chain_marks_the_row_stale
- Target files: `app/timeseries.py`
- Success metric: degraded tape rows stored with stale false (baseline 1, expect down, min sample 1)
- Plan hash: `abcb1c9d8129`
- Approved by admin at 2026-11-30T08:16:36+05:30 (fixer manual/dev-session)
- Promoted as v5.3.177 at 2026-11-30T08:27:14+05:30
