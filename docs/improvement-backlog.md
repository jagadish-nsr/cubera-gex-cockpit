# Improvement backlog

Generated from `~/.cubera/ci_agent.db`. Do not edit by hand.
Two human gates apply to every item: approval to implement, then a manual `scripts/promote.sh`.

Status counts: REGRESSION 3, READY_FOR_PROMOTE 1, PLANNED 2, PROPOSED 16, DEFERRED 2, VERIFIED 11

## REGRESSION

### CI-0002 [P1] Dhan rate-gate wait p50 is 29.9s (limit 5s)

- Workflow: topology; category: latency
- Seen 3 time(s), first 2026-11-26, last 2026-12-01
- Fingerprint: `aedfdabb73cc79db`
- Root cause: E1 shows ingest chain pulls are dominated by time blocked on the shared Dhan chain rate gate (p50 gate_ms 29892.7 over 1214 chain.timing events), not by slow HTTP. The three index background ingest loops align on the same wall-clock interval, so each cycle’s multi-call chain pull arrives as a synchronized burst and queues behind the same gate bucket; contention from parallel indices and any other process on the account turns that into sustained waits (E2 still shows p50 gate_ms 21721.4).
- Fix plan: In app/live_fetcher._loop, add a stable per-symbol phase offset on the fetch grid for NIFTY, BANKNIFTY, and SENSEX (even thirds of the configured interval, chosen by exact symbol match via config.get_index, not substring checks) so only one index’s multi-call pull is at the gate at a time while keeping the same 30s refresh budget.
- Test plan: Add tests/test_live_fetcher_chain_phase.py with a unit test for the new phase-offset helper: for interval 30 the three index symbols return distinct offsets and the span between smallest and largest is at least 18 seconds. The test fails on the current aligned grid and passes after the stagger is wired into _loop.
- Target files: `app/live_fetcher.py`
- Success metric: dhan_gate_ms p50 (ingest chain.timing gate_ms) (baseline 29.9, expect down, min sample 2)
- Plan hash: `b6a6ecc5f855`
- Approved by admin at 2026-11-30T06:19:23+05:30 (fixer cursor_sdk/composer-2.5)
- Promoted as admin at 2026-11-30T06:23:33+05:30

### CI-0010 [P2] The Sentinel stream went silent and was resynced 20 times

- Workflow: order_flow; category: reliability
- Seen 4 time(s), first 2026-11-26, last 2026-12-01
- Fingerprint: `89562c25104b18c5`
- Root cause: The silence poll treated an older hole inside the window as a live gap while ticks were fresh, so SENSEX-FUT was resynced over and over.
- Fix plan: Resync only when the latest 1-minute bar is stale, or when ticks themselves go quiet. Already on dev; this promote ships it.
- Test plan: sentinel/feed/live.py trailing_1m_gap_minutes; a fresh tick with an older hole does not schedule a resync.
- Target files: `sentinel/feed/live.py`
- Success metric: SENSEX-FUT silence resyncs in one session (baseline 20, expect down, min sample 1)
- Plan hash: `f0227f680476`
- Approved by admin at 2026-11-30T08:16:36+05:30 (fixer manual/dev-session)
- Promoted as v5.3.177 at 2026-11-30T08:27:14+05:30

### CI-0015 [P3] NIFTY tape carries 1 rows flagged stale

- Workflow: market_data; category: data-quality
- Seen 3 time(s), first 2026-11-27, last 2026-12-01
- Fingerprint: `0d8ffd4625bb2349`
- Root cause: A degraded chain was written with stale left false, so one bad row was not flagged.
- Fix plan: A degraded chain marks the tape row stale. Already on dev; this promote ships it.
- Test plan: tests/test_timeseries.py::test_degraded_chain_marks_the_row_stale
- Target files: `app/timeseries.py`
- Success metric: degraded tape rows stored with stale false (baseline 1, expect down, min sample 1)
- Plan hash: `abcb1c9d8129`
- Approved by admin at 2026-11-30T08:16:36+05:30 (fixer manual/dev-session)
- Promoted as v5.3.177 at 2026-11-30T08:27:14+05:30

## READY_FOR_PROMOTE

### CI-0019 [P2] Burst of slow HTTP responses

- Workflow: topology; category: live-PERFORMANCE
- Seen 2 time(s), first 2026-11-30, last 2026-12-01
- Fingerprint: `211ae4683a799215`
- Root cause: The root cause is not established yet. E1 shows one burst of slow responses (LIVE|ops.http-slow). It spans 09:03:03 to 11:18:45 IST, lasts 11 ticks with 1 flap, and was RESOLVED by eval time. Three routes with unrelated code paths were slow together: /api/cockpit-data (p95 2712.1 ms), /api/go/decision (p95 1601.4 ms) and /api/admin/status (p95 1375.3 ms). The first two do their work on asyncio.to_thread workers in web_server.py (_aload_active_dashboard, then _build_cockpit_data_sync or _finalize_decision_sync). /api/admin/status is a plain sync route in app/admin/routes.py that runs on the Starlette threadpool and reads SQLite plus WAL file sizes. Because unrelated handlers slowed down at the same moment, the likely cause is contention on a shared resource: the GIL, worker-thread saturation, or SQLite/WAL. A single slow handler would not explain it. E1 cannot tell these apart, and nothing records which stage of a request used the time. So any code change aimed at a guessed cause would be speculation. The first gap to close is that a slow request leaves no per-stage timing.
- Fix plan: Diagnose first, and do not tune guessed code paths. In web_server.py, time the two stages of get_cockpit_data and get_go_decision: (a) the dashboard load from _aload_active_dashboard, including time spent waiting for a worker thread, and (b) the sync build or finalize step. Return them as a standard Server-Timing response header, for example 'load;dur=..., build;dur=...'. Also log them on the existing slow-request log line so the post-session audit can group slow requests by stage. Do not change business logic, response bodies, caching, the GEX sign convention or the stale-data handling. The 503 dashboard_unavailable path must keep failing loudly, and it gets the header too. When the next burst happens, its stage breakdown names the real cause, and the actual fix goes in a follow-up item backed by that evidence. Before merging, cross-check E1 against the post-session topology audit for 2026-11-30, as the backlog item's suggested check says.
- Test plan: Add a test to tests/test_web_server_endpoints.py. Monkeypatch _aload_active_dashboard so it returns a fixture DashboardData after a short deterministic delay, and monkeypatch _build_cockpit_data_sync with its own short delay. Call GET /api/cockpit-data?symbol=NIFTY through the TestClient. Assert that the response has a Server-Timing header with both 'load' and 'build' entries, each dur at least the injected delay. Assert the same for GET /api/go/decision with its load and finalize stages. Add a second case where the patched loader returns None: assert status 503 with error=dashboard_unavailable, and that the header still carries the load stage. Before the fix there is no Server-Timing header, so both tests fail. After the fix they pass. Run the existing cockpit-data and GO tests unchanged to show the response bodies did not change.
- Target files: `tests/test_web_server_endpoints.py`, `web_server.py`
- Success metric: p95_ms of /api/cockpit-data in top_slow_routes during LIVE|ops.http-slow incidents (baseline 2712.1, expect down, min sample 5)
- Plan hash: `b9bb4f6d6c0a`
- Approved by admin at 2026-11-30T23:02:07+05:30 (fixer manual/dev-session)

## PLANNED

### CI-0017 [P3] BANKNIFTY tape carries 1 rows flagged stale

- Workflow: market_data; category: data-quality
- Seen 2 time(s), first 2026-11-30, last 2026-12-01
- Fingerprint: `aa6907e4c79ac70d`
- Root cause: E1 shows one stale row on the BANKNIFTY tape. The session has 46 of 76 expected rows, and the largest gap between rows is 17 minutes. In scripts/log_timeseries.py, capture_once() sets row['stale'] from three sources: OI staleness, a degraded chain, and the spot-vs-parity check in annotate_spot_check(). It then writes the row and returns a log line. That line does not say the row is stale or why. _note_capture() emits the same 'timeseries.appended' event for a stale row as for a clean one. The only visible tag is '[published book]', which does not mean stale. So the flag lands in the CSV, but the operator and obs stream get no warning and no cause (stale chain, degraded feed, or stuck spot). The cause of this particular row cannot be determined from E1 alone. The flag itself is correct and should not be suppressed. The problem is that it is silent at capture time, and that silence is the defect I can fix from this file. The 17-minute gap and the 46/76 row count are a separate coverage problem. E1 does not show that they are related to the stale row.
- Fix plan: In capture_once() in scripts/log_timeseries.py, when row['stale'] is truthy, add a '  [STALE: <reasons>]' tag to the returned log line. Build the reasons from what the function already has in hand: the spot_stale flag on strike_rows[0], getattr(data, 'is_degraded', False), getattr(levels, 'oi_stale', False), and from_published. In _note_capture(), when the message contains '[STALE', emit a WARNING 'timeseries.stale' event with ok=False and workflow='timeseries', next to the existing event. Keep writing the row with stale=1 exactly as now. Do not drop, repair, or relabel it, and do not change the GEX convention or any lot size.
- Test plan: Add tests/test_log_timeseries_stale_visibility.py. It monkeypatches published_book/load_dashboard to return a fake bundle with a symbol of BANKNIFTY, is_degraded=True and a minimal levels object. It stubs the app.timeseries writers so they write to tmp_path. (1) Call capture_once() and assert the returned line contains '[STALE' and 'degraded'. This fails before the fix because no tag exists. (2) Repeat with strike rows whose spot_stale=1 and assert the reason is 'spot'. (3) Repeat with a clean bundle and assert there is no '[STALE' tag. (4) Capture app.obs.event calls, call _note_capture() with a '[STALE' message, and assert a WARNING 'timeseries.stale' event with ok=False is emitted. Assert that a clean message emits none. (5) Assert the written row still has stale=True, so the flag is not lost or hidden. Use BANKNIFTY and SENSEX fixtures, with exact symbol equality and no substring checks.
- Target files: `scripts/log_timeseries.py`
- Success metric: stale_rows per BANKNIFTY session in the session evaluation, with each stale row also carrying a logged cause (the 'timeseries.stale' event) (baseline 1, expect down, min sample 5)
- Plan hash: `e1161bb01322`

### CI-0018 [P3] SENSEX tape carries 1 rows flagged stale

- Workflow: market_data; category: data-quality
- Seen 2 time(s), first 2026-11-30, last 2026-12-01
- Fingerprint: `1e5529fb58663605`
- Root cause: E1 shows 1 stale row out of 45 captured on SENSEX. The flag itself is correct. It comes from build_row, where stale is oi_stale or is_degraded, and from the strike-level spot_stale check that capture_once ORs into row['stale']. The problem is that the capture path never says why the row is stale. The log line printed by capture_once, the 'timeseries.appended' event from _note_capture, and the published-book fallback all carry the same text for a stale row as for a clean one. The only trace is the stale CSV column. So the cause of the one stale row (OI staleness, degraded chain, stuck chain spot, or a reused published pickle up to 180s old) cannot be told from the evidence. E1 gives no reason and no per-row detail. E1 also shows a coverage gap: 45 rows against 76 expected, a max gap of 14 min, and a last row at 15:27. That gap is a separate issue and is not explained by the stale flag. This item is a visibility defect in the capture path, not wrong data. Stale data is already flagged in the CSV, but it is not announced loudly or attributed to a cause when it is captured.
- Fix plan: Change only scripts/log_timeseries.py, and leave the flag logic untouched. Do not suppress, drop, or relabel any stale row. In capture_once, work out the reasons for a stale row from existing fields: levels.oi_stale, data.is_degraded, strike_rows[0].get('spot_stale'), and from_published. Then (1) add a visible 'STALE(<reasons>)' tag to the returned log line, in the same place as the existing published_tag, so a stale row is never printed like a live one. (2) Have _note_capture emit a WARNING 'timeseries.stale' event with the symbol and the reason list when the returned row or line is stale. Keep the 'skipped' and 'appended' events as they are. Reasons are plain strings, with no substring matching on symbol names. No change to the lot sizes, the GEX sign model, or the CSV schema.
- Test plan: Add a regression test, for example tests/test_log_timeseries_stale.py. Monkeypatch published_book and load_dashboard to return a fake dashboard bundle with levels.oi_stale=True. Do the same for is_degraded=True, and for a strike snapshot that trips spot_stale. Monkeypatch append_if_due, append_strike_rows and the obs event sink. Call capture_once and _note_capture. Assert that the returned line contains 'STALE' with the matching reason, and that a 'timeseries.stale' WARNING event is emitted with that reason. Add a control case with a clean bundle: the line has no 'STALE' and no stale event is emitted. Before the fix the stale case fails, because the line carries no tag and no event is emitted. After the fix all cases pass. Also assert that the stale CSV column value is unchanged from today, so the flag is not weakened.
- Target files: `scripts/log_timeseries.py`
- Success metric: stale_rows per SENSEX session, as in the E1 tape evaluation; the fix adds attribution, so a drop depends on the next fix targeting the attributed reason (baseline 1, expect down, min sample 5)
- Plan hash: `1d54986df7fc`

## PROPOSED

### CI-0030 [P0] Readiness is false during the session

- Workflow: topology; category: live-RELIABILITY
- Seen 1 time(s), first 2026-12-01, last 2026-12-01
- Fingerprint: `e155f59e3eeec777`

### CI-0020 [P1] Readiness SLO breached: 154/361 minutes not ready (42.7%)

- Workflow: topology; category: slo
- Seen 1 time(s), first 2026-12-01, last 2026-12-01
- Fingerprint: `c71ad535f1da7ec3`

### CI-0021 [P1] Chains were degraded for 154/361 in-window minutes

- Workflow: topology; category: reliability
- Seen 1 time(s), first 2026-12-01, last 2026-12-01
- Fingerprint: `a2cfed048582572e`

### CI-0022 [P1] BANKNIFTY-FUT has 288 of 376 in-session 1m bars (last 14:03)

- Workflow: order_flow; category: completeness
- Seen 1 time(s), first 2026-12-01, last 2026-12-01
- Fingerprint: `181b661da6813598`

### CI-0023 [P1] NIFTY-FUT has 290 of 376 in-session 1m bars (last 14:04)

- Workflow: order_flow; category: completeness
- Seen 1 time(s), first 2026-12-01, last 2026-12-01
- Fingerprint: `15bc424756d8756f`

### CI-0024 [P1] SENSEX-FUT has 287 of 376 in-session 1m bars (last 14:01)

- Workflow: order_flow; category: completeness
- Seen 1 time(s), first 2026-12-01, last 2026-12-01
- Fingerprint: `185f236b86f8393f`

### CI-0025 [P1] 483 recommendation cycles refused for a missing VWAP after the open

- Workflow: recommendations; category: availability
- Seen 1 time(s), first 2026-12-01, last 2026-12-01
- Fingerprint: `073d966de52f87aa`

### CI-0029 [P1] Spot WebSocket feed is silent or disconnected

- Workflow: market_data; category: live-RELIABILITY
- Seen 1 time(s), first 2026-12-01, last 2026-12-01
- Fingerprint: `b1b3b3d6d4411855`

### CI-0031 [P1] Ideas are blocked by a missing session VWAP

- Workflow: recommendations; category: live-CORRECTNESS
- Seen 1 time(s), first 2026-12-01, last 2026-12-01
- Fingerprint: `065afd616eb67e11`

### CI-0026 [P2] sentinel.feed.live logged 79 errors: Failed to sync live session bars for NIFTY-FUT: Sentinel write refused (connect): COCKPIT_

- Workflow: log_errors; category: errors
- Seen 1 time(s), first 2026-12-01, last 2026-12-01
- Fingerprint: `60c37c336c106d72`

### CI-0027 [P2] sentinel.feed.live logged 79 errors: Failed to sync live session bars for SENSEX-FUT: Sentinel write refused (connect): COCKPIT

- Workflow: log_errors; category: errors
- Seen 1 time(s), first 2026-12-01, last 2026-12-01
- Fingerprint: `a499fdc146f879dc`

### CI-0028 [P2] sentinel.feed.live logged 78 errors: Failed to sync live session bars for BANKNIFTY-FUT: Sentinel write refused (connect): COCK

- Workflow: log_errors; category: errors
- Seen 1 time(s), first 2026-12-01, last 2026-12-01
- Fingerprint: `acc8cdc5454c1a77`

### CI-0032 [P2] Sentinel 1m tape is behind the expected bar count

- Workflow: order_flow; category: live-DATA_TRUTH
- Seen 1 time(s), first 2026-12-01, last 2026-12-01
- Fingerprint: `d8bed0f1710f3203`

### CI-0033 [P2] BANKNIFTY chain waited over 15s at the Dhan gate

- Workflow: market_data; category: live-PERFORMANCE
- Seen 1 time(s), first 2026-12-01, last 2026-12-01
- Fingerprint: `1479d9e91fc845fb`

### CI-0034 [P2] NIFTY chain waited over 15s at the Dhan gate

- Workflow: market_data; category: live-PERFORMANCE
- Seen 1 time(s), first 2026-12-01, last 2026-12-01
- Fingerprint: `c29bb666a3fc7b85`

### CI-0035 [P2] SENSEX chain waited over 15s at the Dhan gate

- Workflow: market_data; category: live-PERFORMANCE
- Seen 1 time(s), first 2026-12-01, last 2026-12-01
- Fingerprint: `ca5cedb600ab6444`

## DEFERRED

### CI-0001 [P2] Spot was held on 7.04% of chain publishes

- Workflow: topology; category: data-quality
- Seen 1 time(s), first 2026-11-26, last 2026-11-26
- Fingerprint: `7c6931d3aa14ccf6`

### CI-0005 [P2] /api/cockpit-data logged 536 slow responses in one session

- Workflow: topology; category: latency
- Seen 1 time(s), first 2026-11-26, last 2026-11-26
- Fingerprint: `ed5b41d44d1b751f`

## VERIFIED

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
