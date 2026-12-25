# Improvement backlog

Generated from `~/.cubera/ci_agent.db`. Do not edit by hand.
Two human gates apply to every item: approval to implement, then a manual `scripts/promote.sh`.

Status counts: REGRESSION 20, PLANNED 35, DEFERRED 2, VERIFIED 14

## REGRESSION

### CI-0002 [P1] Dhan rate-gate wait p50 is 29.9s (limit 5s)

- Workflow: topology; category: latency
- Seen 12 time(s), first 2026-11-26, last 2026-12-24
- Fingerprint: `aedfdabb73cc79db`
- Root cause: E1 shows ingest chain pulls are dominated by time blocked on the shared Dhan chain rate gate (p50 gate_ms 29892.7 over 1214 chain.timing events), not by slow HTTP. The three index background ingest loops align on the same wall-clock interval, so each cycle’s multi-call chain pull arrives as a synchronized burst and queues behind the same gate bucket; contention from parallel indices and any other process on the account turns that into sustained waits (E2 still shows p50 gate_ms 21721.4).
- Fix plan: In app/live_fetcher._loop, add a stable per-symbol phase offset on the fetch grid for NIFTY, BANKNIFTY, and SENSEX (even thirds of the configured interval, chosen by exact symbol match via config.get_index, not substring checks) so only one index’s multi-call pull is at the gate at a time while keeping the same 30s refresh budget.
- Test plan: Add tests/test_live_fetcher_chain_phase.py with a unit test for the new phase-offset helper: for interval 30 the three index symbols return distinct offsets and the span between smallest and largest is at least 18 seconds. The test fails on the current aligned grid and passes after the stagger is wired into _loop.
- Target files: `app/live_fetcher.py`
- Success metric: dhan_gate_ms p50 (ingest chain.timing gate_ms) (baseline 29.9, expect down, min sample 2)
- Plan hash: `b6a6ecc5f855`
- Approved by admin at 2026-12-02T00:40:02+05:30 (fixer manual/dev-session)
- Promoted as v5.3.178 at 2026-12-02T00:40:02+05:30

### CI-0003 [P1] 204 minutes were CHAIN_DEGRADED but still reported ready

- Workflow: topology; category: data-truth
- Seen 3 time(s), first 2026-11-26, last 2026-12-14
- Fingerprint: `b3ccc639303abfdc`
- Root cause: A chain in CHAIN_DEGRADED could still leave readiness ready, so the cockpit showed a degraded book as live.
- Fix plan: build_readiness adds chain_degraded:<symbols> whenever any chain is degraded during the open, so ready is false and the mode is CHAIN_DEGRADED. Already on dev; this promote ships it.
- Test plan: tests/test_session_start_contract.py::test_readiness_is_not_ready_while_any_chain_is_degraded
- Target files: `app/readiness.py`
- Success metric: minutes CHAIN_DEGRADED while ready (baseline 204, expect down, min sample 1)
- Plan hash: `adbd1d636c10`
- Approved by admin at 2026-11-30T08:16:36+05:30 (fixer manual/dev-session)
- Promoted as v5.3.177 at 2026-11-30T08:27:14+05:30

### CI-0008 [P1] SENSEX tape has 32 of ~76 rows (last 13:04)

- Workflow: market_data; category: completeness
- Seen 3 time(s), first 2026-11-26, last 2026-12-14
- Fingerprint: `a13ea97213c7ed29`
- Root cause: On 2 Dec the 5-minute fire wrote the tape row from the published book, then held .log_timeseries_ALL.lock while maybe_backfill_oi fetched a full-day 1-min option matrix. The prod timeseries log shows that pull taking 6-8 minutes per index (+bf13 to +bf18), and the next fires logging 'already running'. Each index kept 33 of ~76 rows, with gaps of 15-25 minutes, and the last rows still reached the close. This is not the 26 Nov blast-lock hold.
- Fix plan: In scripts/log_timeseries.py, the --once fire writes the three tape rows with defer_followup=True, then _finish_once_followup releases the fire lock before _oi_and_futures_followup. A separate non-blocking follow-up lock keeps two matrix pulls from stacking. The expiry blast path still releases the fire lock and does not wait on the backfill. Loop mode is unchanged. Historical rows are not backfilled.
- Test plan: tests/test_timeseries.py::test_deferred_capture_writes_the_row_without_the_oi_matrix asserts capture_once(defer_followup=True) does not call maybe_backfill_oi. tests/test_timeseries.py::test_once_fire_drops_the_lock_before_oi_backfill runs main --once and takes the fire lock again from inside the follow-up; it fails if the backfill runs while the lock is held.
- Target files: `scripts/log_timeseries.py`, `tests/test_timeseries.py`
- Success metric: missing SENSEX tape rows versus ~76 (baseline 43, expect down, min sample 1)
- Plan hash: `e814972ef639`
- Approved by admin at 2026-12-02T21:50:26+05:30 (fixer manual/dev-session)
- Promoted as v5.3.191 at 2026-12-02T22:47:54+05:30

### CI-0023 [P1] NIFTY-FUT has 290 of 376 in-session 1m bars (last 14:04)

- Workflow: order_flow; category: completeness
- Seen 2 time(s), first 2026-12-01, last 2026-12-14
- Fingerprint: `15bc424756d8756f`
- Root cause: E1 shows the NIFTY-FUT tape is contiguous from 09:15 to 14:04 (290 bars, max_gap_min 1) and then stops. So the shortfall against the 376 expected bars is a trailing stop, not scattered holes. The code has a self-deadlock that fits this pattern, although E1 alone cannot prove it. In `LiveSentinelManager.on_tick`, the whole completed-bar path runs inside `with _LOCK:`, and `_LOCK` is a non-reentrant `threading.Lock`. Inside that block, when `trailing_1m_gap_minutes(...) >= _GAP_RESYNC_MINUTES`, it calls `self._schedule_gap_resync(...)`. That method starts with `with _LOCK:` on the same thread, so it blocks forever while still holding `_LOCK`. This can happen when ticks resume after a pause of about 3 minutes or more, because the stale bar is emitted with a late `tick_dt`. After that, every later `on_tick` blocks on `_LOCK`. `_poll_silent_instruments` also blocks on its `with _LOCK:`, and `sync_live_session(force=True)` cannot claim its slot. The watchdog that exists to heal this exact case is frozen by the same lock. There is no error or log line, so the tape just stops. This breaks the 'fail loud, not silent' rule, and the cockpit would show a stale tape as if it were current.
- Fix plan: In `sentinel/feed/live.py::on_tick`, never call `_schedule_gap_resync` while holding `_LOCK`. Set a local `resync_needed = False` before the `with _LOCK:` block. In the gap-watchdog `try`, keep computing `gap` and logging the warning, but only set `resync_needed = True`. After the `with _LOCK:` block exits, call `self._schedule_gap_resync(instrument_id, symbol)` if the flag is set. Do not switch `_LOCK` to an RLock, because `sync_live_session` depends on it being a plain lock. Do not change thresholds, cooldowns, lot-size logic or anything else.
- Test plan: Add a test in the existing sentinel feed tests, for example `tests/test_sentinel_live_gap_resync_lock.py`. Build a fresh `LiveSentinelManager`. Put a stub aggregator in `_aggregators['NIFTY-FUT']` whose `add_tick` returns a completed 1m Bar for 14:04 and whose `check_micro_burst` returns None. Monkeypatch these in `sentinel.feed.live`: `save_bar` (no-op), `list_recent_bars` (returns bars ending 14:04), `list_recent_signals` (returns `[]`), `_normalize_tick_time` (returns 14:08 IST, so the trailing gap is at least 3), and `_arm_recommendations_if_needed` (no-op). Replace `_schedule_gap_resync` with a spy that records `live._LOCK.locked()` at call time. Call `on_tick({'ltp': 24000.0, 'ltt': None}, 'NIFTY')`. Assert the spy was called once and `_LOCK.locked()` was False at that moment. Before the fix the spy sees the lock held, so the test fails. After the fix it passes. A spy is used instead of the real method so the failing case cannot hang the test run. Optionally add a second test that runs the real `_schedule_gap_resync` with `threading.Thread` and `sync_live_session` stubbed. Run `on_tick` in a worker thread, `join(timeout=5)`, and assert the thread is not alive.
- Target files: `sentinel/feed/live.py`
- Success metric: order_flow NIFTY-FUT in-session 1m bar completeness (bars / expected in-session bars) per session evaluation (baseline 0.771, expect up, min sample 3)
- Plan hash: `2a935cf9132a`
- Approved by admin at 2026-12-02T00:40:02+05:30 (fixer manual/dev-session)
- Promoted as v5.3.183 at 2026-12-02T00:40:02+05:30

### CI-0024 [P1] SENSEX-FUT has 287 of 376 in-session 1m bars (last 14:01)

- Workflow: order_flow; category: completeness
- Seen 5 time(s), first 2026-12-01, last 2026-12-15
- Fingerprint: `185f236b86f8393f`
- Root cause: On 10 Dec, SENSEX-FUT finished 315/376 bars (last 15:30). Missing bars were mid-session 2–5 minute skips (61 holes, mostly 12:00–14:00), not a dead tip. Four silence_resync events had tick_age≈0 and trailing_gap=8. tip_owns required internal_gap>=8 before healing a live tip, so every 2–5 minute mid-window hole was ignored until the tip itself lagged 8 minutes. The 7 Dec floor that blocks a 2-minute thrash still stands.
- Fix plan: In sentinel/feed/live.py, when tip_owns is true, set need_internal from _INTERNAL_GAP_WHILE_TIP_OWNED_MINUTES=5 (not the stuck tip size of 8). Keep the 7 Dec rule that a 2-minute hole on a live tip does not resync. Use the existing 600s internal cooldown. Trail stuck at 8 still resyncs. Do not change lot sizes or the GEX sign.
- Test plan: tests/test_sentinel.py: keep test_silence_watchdog_does_not_resync_a_live_tip_for_a_two_minute_hole; add test_silence_watchdog_heals_a_five_minute_hole_while_the_tip_is_live (trail=1, internal=5, fresh tick → resync with internal cooldown).
- Target files: `sentinel/feed/live.py`, `tests/test_sentinel.py`
- Success metric: SENSEX-FUT in-session 1m bars present / expected (baseline 0.838, expect up, min sample 1)
- Plan hash: `1d744a435a0d`
- Approved by admin at 2026-12-10T23:45:55+05:30 (fixer manual/dev-session)
- Promoted as v5.3.223 at 2026-12-11T00:03:39+05:30

### CI-0025 [P1] 483 recommendation cycles refused for a missing VWAP after the open

- Workflow: recommendations; category: availability
- Seen 2 time(s), first 2026-12-01, last 2026-12-14
- Fingerprint: `073d966de52f87aa`
- Root cause: 483 after-open idea cycles refused for a missing session VWAP between 09:15 and 10:38. The publisher was right to refuse. The bars were absent because the read-only process held the ticks and could not write them.
- Fix plan: Serve no longer opens the Dhan socket or writes the sentinel tape. sync_live_session, on_tick, and the reseed route return without an error when this process is read-only. Ideas still refuse when latest_bar.vwap is missing. No VWAP is invented from spot.
- Test plan: tests/test_sentinel.py::test_read_only_process_does_not_sync_or_accept_ticks. The VWAP refuse in analytics/trade_ideas.py is unchanged.
- Target files: `app/ws_spot_feed.py`, `sentinel/feed/live.py`
- Success metric: recommendation cycles refused for missing session VWAP after the open (baseline 483, expect down, min sample 1)
- Plan hash: `219be052d486`
- Approved by admin at 2026-12-02T00:40:02+05:30 (fixer manual/dev-session)
- Promoted as v5.3.178 at 2026-12-02T00:40:02+05:30

### CI-0031 [P1] Ideas are blocked by a missing session VWAP

- Workflow: recommendations; category: live-CORRECTNESS
- Seen 2 time(s), first 2026-12-01, last 2026-12-14
- Fingerprint: `065afd616eb67e11`
- Root cause: The live monitor raised a missing-session-VWAP block while the read-only server was failing to write the futures bars the ideas need.
- Fix plan: Serve no longer opens the Dhan socket or writes the sentinel tape. sync_live_session, on_tick, and the reseed route return without an error when this process is read-only. The idea gate still refuses loudly when the session VWAP is missing.
- Test plan: tests/test_sentinel.py::test_read_only_process_does_not_sync_or_accept_ticks
- Target files: `app/ws_spot_feed.py`, `sentinel/feed/live.py`
- Success metric: live incidents of ideas blocked by a missing session VWAP (baseline 1, expect down, min sample 1)
- Plan hash: `70500872ee14`
- Approved by admin at 2026-12-02T00:40:02+05:30 (fixer manual/dev-session)
- Promoted as v5.3.178 at 2026-12-02T00:40:02+05:30

### CI-0036 [P1] SENSEX is serving a last-known-good book

- Workflow: market_data; category: live-DATA_TRUTH
- Seen 4 time(s), first 2026-12-03, last 2026-12-14
- Fingerprint: `8f34d7708fa57a6b`
- Root cause: On 10 Dec, SENSEX hit LIVE|readiness.lkgs-degraded for one tick at 14:54. Ingest logged gate_wait_cap_10.3s and published a ~37s book as LKGS-degraded. Same soft-skip path as CI-0042/CI-0043. The CI-0036 Sensex Dhan-retry plan already shipped as v5.3.208 and does not cover a gate yield.
- Fix plan: Same as CI-0042/CI-0043: on DhanChainYield, serve _owner_published_book or _local_prior_book pristine (is_degraded false) when age <= 120s. live_fetcher keeps a fresh non-degraded prior instead of restamping a degraded copy. Exact symbol paths only.
- Test plan: tests/test_session_start_contract.py::test_gate_yield_serves_local_prior_book_pristine and test_hard_chain_timeout_still_serves_degraded_lkgs cover the shared path for all three indexes.
- Target files: `app/data_access.py`, `app/live_fetcher.py`, `tests/test_session_start_contract.py`
- Success metric: SENSEX LIVE|readiness.lkgs-degraded tick_count per session (baseline 1, expect down, min sample 1)
- Plan hash: `94b196782d6c`
- Approved by admin at 2026-12-10T23:45:55+05:30 (fixer manual/dev-session)
- Promoted as v5.3.223 at 2026-12-11T00:03:39+05:30

### CI-0040 [P1] A book is coming from the NSE scrape, not Dhan

- Workflow: market_data; category: live-DATA_TRUTH
- Seen 2 time(s), first 2026-12-08, last 2026-12-14
- Fingerprint: `55905837a9acdc5f`
- Root cause: On 8 Dec, prod v5.3.212 logged 152 NIFTY egress.nse_fallback events from 09:17 to 15:39, every one HTTP 429, and 64 readiness minutes stayed ready in mode BOOK_NSE_SCRAPE. Bank Nifty and Sensex stayed on Dhan. fetch_chain records a 429 and, when that is the only expiry, raises immediately. _fetch_live_chain then scrapes NSE. The gate has already backed the next slot off. The scrape is a different book and readiness stays ready.
- Fix plan: In data/dhan_live.py fetch_chain, when every expiry miss is HTTP 429, retry those expiries once. The rate gate has already moved the next slot. If the retry returns rows, return that Dhan book. If it is 429 again, raise DhanRateLimit. A non-429 failure is not retried. In app/data_access.py::_fetch_live_chain, re-raise DhanRateLimit for Nifty, Bank Nifty, and Sensex with no NSE scrape and no extra Sensex retry. A missing token or any other Dhan failure still falls back to NSE for Nifty and Bank Nifty. Sensex still never scrapes NSE. Do not change the rate-gate interval, lot sizes, or the GEX sign.
- Test plan: tests/test_dhan_live.py: test_fetch_chain_retries_one_http_429 (one 429 then a book, two posts); test_fetch_chain_second_429_is_a_rate_limit (two 429s raise DhanRateLimit); test_fetch_chain_does_not_retry_a_non_429 (HTTP 500 is one post and a plain RuntimeError); test_nifty_rate_limit_does_not_scrape_nse; test_nifty_other_dhan_miss_still_uses_nse; test_sensex_rate_limit_is_not_retried_outside_fetch_chain.
- Target files: `app/data_access.py`, `data/dhan_live.py`, `tests/test_dhan_live.py`
- Success metric: NIFTY egress.nse_fallback events caused by HTTP 429 in one session (baseline 152, expect down, min sample 1)
- Plan hash: `fb37effd82be`
- Approved by admin at 2026-12-08T19:39:17+05:30 (fixer manual/dev-session)
- Promoted as v5.3.215 at 2026-12-08T19:41:36+05:30

### CI-0042 [P1] NIFTY is serving a last-known-good book

- Workflow: market_data; category: live-DATA_TRUTH
- Seen 2 time(s), first 2026-12-10, last 2026-12-14
- Fingerprint: `e682a9f118fa57f0`
- Root cause: E1 is the session monitor seeing NIFTY briefly published as LIVE|readiness.lkgs-degraded (1 tick, then RESOLVED). In the live path, a Dhan /optionchain gate wait past the 8s cap raises DhanChainYield(gate_wait_cap_…); load_dashboard then falls through to LKGS get_degraded_snapshot when no fresh owner-published book is returned, and live_fetcher publishes that frozen copy. The loop/_persist_pickle also restamps fetched to wall-clock now, so probe age_s can look nearly live (E1 age_s) while the book content is last-known-good. Fail-loud tags mostly work; the defect is turning a brief owner gate yield into a DATA_TRUTH degraded publish instead of keeping the prior fresh live book.
- Fix plan: Smallest change: in app/live_fetcher.py _loop (owner ingest), when load_dashboard returns is_degraded from a gate-yield/LKGS path and _STORE already holds a non-degraded book for that exact symbol whose fetched age is under CHAIN_STALE_S, keep the prior book—do not overwrite _STORE, do not write snap_meta degraded=true, do not restamp fetched. Emit a non-ok chain event for the yield. Only publish LKGS-degraded when there is no fresh prior live book. Optionally align app/data_access.py so owner DhanChainYield prefers the local prior publish before get_degraded_snapshot. Do not raise the gate limit, do not NSE-fallback on yield/429, do not change lot sizes or the GEX sign model.
- Test plan: Add a regression (e.g. tests/test_live_fetcher_gate_yield.py or extend tests/test_session_start_contract.py) that seeds a fresh non-degraded NIFTY publish in the fetcher store, monkeypatches load_dashboard/dhan fetch to return/raise the gate_wait_cap yield→LKGS degraded path, runs one owner cycle, and asserts store/snap_meta stay degraded=false with fetched equal to the prior content time (not restamped to now). This fails today because the degraded LKGS copy is published and fetched is restamped. Second case: empty or older-than-CHAIN_STALE_S prior book still publishes is_degraded=True (fail loud). Existing tests test_chain_gate_yields_instead_of_waiting_past_the_cap and test_yield_serves_owner_book_without_tripping_the_breaker must stay green. Use exact symbol equality for NIFTY (never substring).
- Target files: `app/data_access.py`, `app/live_fetcher.py`, `tests/test_session_start_contract.py`
- Success metric: NIFTY LIVE|readiness.lkgs-degraded tick_count per session (baseline 1, expect down, min sample 1)
- Plan hash: `508710fb012d`
- Approved by admin at 2026-12-10T23:45:55+05:30 (fixer manual/dev-session)
- Promoted as v5.3.223 at 2026-12-11T00:03:39+05:30

### CI-0010 [P2] The Sentinel stream went silent and was resynced 20 times

- Workflow: order_flow; category: reliability
- Seen 18 time(s), first 2026-11-26, last 2026-12-24
- Fingerprint: `89562c25104b18c5`
- Root cause: On 7 Dec, prod v5.3.204 logged tick_age 0-1s, trailing_gap 1-2m, and internal_gap 2m, then scheduled a SENSEX-FUT resync 38 times. A live tip was reset for a 2-minute hole inside the window. The tape still reached 15:30.
- Fix plan: When ticks are fresh, the aggregator is live, and the trailing gap is under 8 minutes, an internal hole under 8 minutes does not schedule a resync. Silence, a missing aggregator, or a stuck tip still resyncs. This rule is the one in sentinel/feed/live.py on v5.3.207. The new test locks the 7 Dec numbers.
- Test plan: tests/test_sentinel.py::test_silence_watchdog_does_not_resync_a_live_tip_for_a_two_minute_hole puts a live SENSEX-FUT aggregator, a fresh tick, trailing gap 1, and internal gap 2, and asserts no resync. It fails if a 2-minute hole resets a live tip.
- Target files: `sentinel/feed/live.py`, `tests/test_sentinel.py`
- Success metric: SENSEX-FUT silence resyncs in one session (baseline 38, expect down, min sample 1)
- Plan hash: `1570136ecc0f`
- Approved by admin at 2026-12-07T21:12:14+05:30 (fixer manual/dev-session)
- Promoted as v5.3.207 at 2026-12-07T21:12:14+05:30

### CI-0019 [P2] Burst of slow HTTP responses

- Workflow: topology; category: live-PERFORMANCE
- Seen 18 time(s), first 2026-11-30, last 2026-12-24
- Fingerprint: `211ae4683a799215`
- Root cause: The 2 Dec slow burst is shared across unrelated routes (cockpit-data p50 1362 ms, go/decision 1339, liquidation 1317, status 1455). The stage split never reached ops_events: 274 cockpit-data http.slow rows have no stages_ms. Starlette runs the route in another task, so the ContextVar set by note_stage_timings is empty when the middleware journals the request. The Server-Timing header is on the response and was not copied onto the event. No handler was changed.
- Fix plan: In app/obs/http.py, parse the response Server-Timing header in the middleware and pass that dict into observe_request as stages, so slow and error events store stages_ms. Do not change route bodies, caching, the GEX sign, or stale handling.
- Test plan: tests/test_obs.py::test_middleware_journals_server_timing_even_without_the_contextvar sends a response that only sets Server-Timing and asserts observe_request receives load and build. tests/test_obs.py::test_slow_event_records_the_server_timing_split asserts the http.slow row stores stages_ms. Both fail before the header is copied.
- Target files: `app/obs/http.py`, `tests/test_obs.py`
- Success metric: share of session http.slow /api/cockpit-data events that include stages_ms (baseline 0, expect up, min sample 1)
- Plan hash: `35b5b1f91447`
- Approved by admin at 2026-12-02T21:50:26+05:30 (fixer manual/dev-session)
- Promoted as v5.3.191 at 2026-12-02T22:47:54+05:30

### CI-0032 [P2] Sentinel 1m tape is behind the expected bar count

- Workflow: order_flow; category: live-DATA_TRUTH
- Seen 14 time(s), first 2026-12-01, last 2026-12-24
- Fingerprint: `d8bed0f1710f3203`
- Root cause: on_tick held the non-reentrant feed lock and called _schedule_gap_resync, which takes the same lock. A completed bar whose tip was at least 3 minutes behind froze the ingest thread with no error, so the 1m tape stopped.
- Fix plan: on_tick records that a resync is needed and calls _schedule_gap_resync only after the lock block exits. The lock stays a plain Lock.
- Test plan: tests/test_sentinel_live_gap_resync_lock.py sends a 14:08 Nifty tick against a 14:04 bar and asserts the resync runs once with the lock free.
- Target files: `sentinel/feed/live.py`
- Success metric: sessions where the sentinel 1m tape stops before the close (baseline 1, expect down, min sample 1)
- Plan hash: `ed21d31a4826`
- Approved by admin at 2026-12-02T00:40:02+05:30 (fixer manual/dev-session)
- Promoted as v5.3.183 at 2026-12-02T00:40:02+05:30

### CI-0033 [P2] BANKNIFTY chain waited over 15s at the Dhan gate

- Workflow: market_data; category: live-PERFORMANCE
- Seen 3 time(s), first 2026-12-01, last 2026-12-08
- Fingerprint: `1479d9e91fc845fb`
- Root cause: BANKNIFTY chain pulls shared the same wall-clock slot as the other two indexes, so the multi-call pull queued on the Dhan rate gate for about 20s.
- Fix plan: chain_fetch_phase_offset_s shifts NIFTY, BANKNIFTY, and SENSEX onto even thirds of the fetch interval by exact symbol match. An unknown symbol stays on the unshifted grid.
- Test plan: tests/test_live_fetcher_chain_phase.py: for interval 30 the three symbols return distinct offsets spanning at least 18 seconds, and an unknown symbol returns 0.
- Target files: `app/live_fetcher.py`
- Success metric: BANKNIFTY chain.timing samples with gate_ms over 15000 per session (baseline 2, expect down, min sample 1)
- Plan hash: `963b74413692`
- Approved by admin at 2026-12-02T00:40:02+05:30 (fixer manual/dev-session)
- Promoted as v5.3.178 at 2026-12-02T00:40:02+05:30

### CI-0034 [P2] NIFTY chain waited over 15s at the Dhan gate

- Workflow: market_data; category: live-PERFORMANCE
- Seen 6 time(s), first 2026-12-01, last 2026-12-24
- Fingerprint: `c29bb666a3fc7b85`
- Root cause: NIFTY chain pulls shared the same wall-clock slot as the other two indexes, so the multi-call pull queued on the Dhan rate gate for about 20s.
- Fix plan: chain_fetch_phase_offset_s shifts NIFTY, BANKNIFTY, and SENSEX onto even thirds of the fetch interval by exact symbol match. An unknown symbol stays on the unshifted grid.
- Test plan: tests/test_live_fetcher_chain_phase.py: for interval 30 the three symbols return distinct offsets spanning at least 18 seconds, and an unknown symbol returns 0.
- Target files: `app/live_fetcher.py`
- Success metric: NIFTY chain.timing samples with gate_ms over 15000 per session (baseline 2, expect down, min sample 1)
- Plan hash: `c53fe5a1e68d`
- Approved by admin at 2026-12-02T00:40:02+05:30 (fixer manual/dev-session)
- Promoted as v5.3.178 at 2026-12-02T00:40:02+05:30

### CI-0035 [P2] SENSEX chain waited over 15s at the Dhan gate

- Workflow: market_data; category: live-PERFORMANCE
- Seen 4 time(s), first 2026-12-01, last 2026-12-24
- Fingerprint: `ca5cedb600ab6444`
- Root cause: SENSEX chain pulls shared the same wall-clock slot as the other two indexes, so the multi-call pull queued on the Dhan rate gate for about 20s.
- Fix plan: chain_fetch_phase_offset_s shifts NIFTY, BANKNIFTY, and SENSEX onto even thirds of the fetch interval by exact symbol match. An unknown symbol stays on the unshifted grid.
- Test plan: tests/test_live_fetcher_chain_phase.py: for interval 30 the three symbols return distinct offsets spanning at least 18 seconds, and an unknown symbol returns 0.
- Target files: `app/live_fetcher.py`
- Success metric: SENSEX chain.timing samples with gate_ms over 15000 per session (baseline 2, expect down, min sample 1)
- Plan hash: `922f0487b6dc`
- Approved by admin at 2026-12-02T00:40:02+05:30 (fixer manual/dev-session)
- Promoted as v5.3.178 at 2026-12-02T00:40:02+05:30

### CI-0038 [P2] /api/liquidation logged 207 slow responses in one session

- Workflow: topology; category: latency
- Seen 2 time(s), first 2026-12-08, last 2026-12-14
- Fingerprint: `35ac120018057942`
- Root cause: get_liquidation_map runs sync load_liquidation_map on the asyncio event loop with no TTL or single-flight, so every ~20s cockpit poll re-parses the local SPAN file and reloads the futures tape. Under concurrent cockpit traffic that work routinely exceeds the 1s http.slow threshold; E1 shows 207 slows for /api/liquidation against the topology limit of 200.
- Fix plan: Mirror CI-0004 in web_server.py get_liquidation_map only: per-symbol TTL cache (~3–5s) plus single-flight lock, and await asyncio.to_thread(load_liquidation_map, sym) so SPAN/parquet I/O leaves the event loop. Keep empty/error payloads fail-loud; do not change map math, lot sizes, or GEX sign.
- Test plan: Add tests/test_web_server_endpoints.py::test_liquidation_polls_share_one_build: monkeypatch load_liquidation_map to count calls and return a fixed dict; gather three concurrent get_liquidation_map(same symbol) and assert one underlying build and identical payloads; with TTL forced to 0 a fourth call increments the counter. Fails today (3 builds, loop-blocking sync call) and passes after the cache/to_thread change.
- Target files: `tests/test_web_server_endpoints.py`, `web_server.py`
- Success metric: http.slow count for route /api/liquidation in one session (baseline 207, expect down, min sample 1)
- Plan hash: `894a098604b1`
- Approved by admin at 2026-12-08T19:39:17+05:30 (fixer manual/dev-session)
- Promoted as v5.3.215 at 2026-12-08T19:41:36+05:30

### CI-0041 [P2] Cannot verify which tree serves :8640

- Workflow: topology; category: live-RELIABILITY
- Seen 2 time(s), first 2026-12-10, last 2026-12-22
- Fingerprint: `59c7807135d1bc62`
- Root cause: The live topology check for which tree serves :8640 depends only on an external lsof LISTEN probe. E1 shows that probe hit TimeoutExpired after 8 seconds, so the monitor raised LIVE|topology.unverified even though this was a probe failure (one tick, later RESOLVED), not proof of split-brain. There is no self-reported serve identity on /api/health to fall back to when lsof stalls.
- Fix plan: In web_server.py /api/health, add a repo_root field set from Path(__file__).resolve().parent (the checkout that loaded the serve process, not getcwd). In scripts/run_ci_monitor.py, before run_tick/run_loop, wrap session_monitor.probe_listener_cwd so it first GETs http://127.0.0.1:<port>/api/health and, when repo_root is present, returns {pids:[], cwds:[repo_root], error:None}; only if that is missing does it call the original lsof probe. Do not edit app/ci_agent/.
- Test plan: Add tests/test_ci_monitor_topology_probe.py: (1) health payload includes repo_root equal to the serve checkout path; (2) with the run_ci_monitor wrapper installed, monkeypatch the original lsof probe to raise TimeoutExpired and stub /api/health with a known repo_root — the wrapped probe must return that cwd with error None (fails today because only lsof is used; passes after the wrap + health field).
- Target files: `scripts/run_ci_monitor.py`, `web_server.py`
- Success metric: LIVE|topology.unverified live-incident ticks per session (baseline 1, expect down, min sample 1)
- Plan hash: `795602638e74`
- Approved by admin at 2026-12-10T23:45:55+05:30 (fixer manual/dev-session)
- Promoted as v5.3.223 at 2026-12-11T00:03:39+05:30

### CI-0015 [P3] NIFTY tape carries 1 rows flagged stale

- Workflow: market_data; category: data-quality
- Seen 8 time(s), first 2026-11-27, last 2026-12-21
- Fingerprint: `0d8ffd4625bb2349`
- Root cause: A degraded chain was written with stale left false, so one bad row was not flagged.
- Fix plan: A degraded chain marks the tape row stale. Already on dev; this promote ships it.
- Test plan: tests/test_timeseries.py::test_degraded_chain_marks_the_row_stale
- Target files: `app/timeseries.py`
- Success metric: degraded tape rows stored with stale false (baseline 1, expect down, min sample 1)
- Plan hash: `abcb1c9d8129`
- Approved by admin at 2026-11-30T08:16:36+05:30 (fixer manual/dev-session)
- Promoted as v5.3.177 at 2026-11-30T08:27:14+05:30

### CI-0039 [P3] One refusal reason explains 67% of 140 refusals

- Workflow: recommendations; category: coverage
- Seen 5 time(s), first 2026-12-08, last 2026-12-24
- Fingerprint: `4e32988d6b1e3742`
- Root cause: E1’s dominant refuse string is emitted by analytics/trade_ideas.py when levels.atm_iv is missing/≤0.05. In gex/levels.py::compute_levels, vendor-missing IVs are already derived from live mids onto the working `usable` frame (so walls/flip/gamma still name), but ATM IV is then mean’d from `snapshot.contracts` — the pre-fill copy that still has NaN/zero IV. Result: ideas clear wall/VWAP gates and then refuse “Missing ATM IV” even though an authentic mid-implied ATM IV was already computed for the book. That is why one reason can dominate coverage refusals without inventing a 14% default.
- Fix plan: In gex/levels.py::compute_levels step 8, compute atm_iv (near-expiry, nearest-to-spot mean with iv>0.01) from the post-_fill_missing_iv `usable` frame, not snapshot.contracts. Keep PCR OI maths on snapshot.contracts. Do not add a 0.14/VIX fill; keep refuse when usable still has no ATM IV. No trade_ideas/sentinel change required once levels.atm_iv is honest.
- Test plan: Extend tests/test_nse_adapter.py: build the existing parity-consistent Nifty chain with vendor iv omitted/NaN but live mids present; compute_levels with lot_size 65 and short_call_short_put. Assert walls/flip are named and levels.atm_iv is a decimal >0.05 (≈ planted vol). Today atm_iv is None while walls exist — FAIL before, PASS after. Keep an existing vendor-IV path asserting atm_iv still works.
- Target files: `gex/levels.py`, `tests/test_nse_adapter.py`
- Success metric: recommendations.refused.top_reasons count for 'Missing ATM IV — ideas are not priced on a default 14% vol.' (baseline 94, expect down, min sample 2)
- Plan hash: `59f8f113c87b`
- Approved by admin at 2026-12-08T19:39:17+05:30 (fixer manual/dev-session)
- Promoted as v5.3.215 at 2026-12-08T19:41:36+05:30

## PLANNED

### CI-0030 [P0] Readiness is false during the session

- Workflow: topology; category: live-RELIABILITY
- Seen 4 time(s), first 2026-12-01, last 2026-12-14
- Fingerprint: `e155f59e3eeec777`
- Root cause: E1 shows readiness was false in the session with degrade_mode FEED_DOWN. The only reason recorded is feed_age_5639s, and the incident ran from 09:18:11 to 15:39:00 over 172 monitor ticks with 1 flap. That reason is not ws_disconnected, so the socket still looked connected but had delivered no tick for about 94 minutes. This is inferred from the reason string and the code, not observed directly. In `app/readiness.py`, `_feed_probe` and `_feed_probe_from_heartbeat` correctly flag the feed as not ok once the tick age passes FEED_STALE_S. That is the intended fail-loud behaviour, so the readiness probe is not the bug. The bug is that nothing recovers a silent socket. In `app/ws_spot_feed.py`, `request_reconnect` is only called from the token-refresh path in `data/dhan.py`. There is no watchdog for a connected socket that has stopped ticking while the market is open. A silent feed therefore stays down until something else resets it (E1 status_at_eval RESOLVED). One thing I could not determine is whether the 5639s age was a real Dhan outage or the WS thread being wedged. The evidence has only this single reason sample, with no per-tick feed ages.
- Fix plan: Add a small stale-feed watchdog and leave the readiness thresholds and logic unchanged, so degraded data is never hidden. (1) In `app/ws_spot_feed.py`, add `reconnect_if_silent(now=None, *, silence_s=60.0, cooldown_s=120.0)`. When `config.is_market_open()` is true, `ws_connected` is true, and the age of `last_tick_epoch` exceeds `silence_s`, it calls `request_reconnect('stale_feed')`. It never reconnects more than once per `cooldown_s`, and it records the last attempt time and a reconnect counter in `_STATUS`. Choose `silence_s` above FEED_STALE_S (30s) so a brief gap does not cause reconnect churn. (2) Call it from `write_beat` in `app/ingest_heartbeat.py`, which already runs every beat in the process that owns the socket. Wrap the call in try/except so the heartbeat cannot fail because of it. (3) Add the reconnect count and last reconnect time to `get_status()` so the recovery is visible. If a reconnect does not restore ticks, readiness stays false with feed_age_*; the watchdog never marks the feed live. No order path is touched.
- Test plan: Add tests to `tests/test_readiness.py` or a new `tests/test_ws_feed_watchdog.py`. They need no network access. Monkeypatch `time.time`, `config.is_market_open` and `request_reconnect`, and set `_STATUS` to ws_connected=True with last_tick_epoch about 5600s in the past. (a) Market open and connected but silent: `reconnect_if_silent()` calls `request_reconnect('stale_feed')` exactly once. Before the fix the function does not exist, so the test fails. (b) A second call within cooldown_s does not reconnect again, and a call after the cooldown does. (c) Market closed, a fresh tick (age under silence_s), or ws_connected False: no reconnect call. (d) A readiness regression guard: with the feed still silent after the reconnect request, `build_readiness(market_open=True)` still returns ready False with a feed_age_ reason and degrade_mode FEED_DOWN. This shows the watchdog never masks the failure. (e) `write_beat` does not raise when the watchdog raises. Use BANKNIFTY and NIFTY symbols only for the existing helpers, and do not add substring checks on symbols.
- Target files: `app/ingest_heartbeat.py`, `app/ws_spot_feed.py`
- Success metric: readiness_not_ready_ticks_per_session (session-monitor ticks with ready=false and reason feed_age_*) (baseline 172, expect down, min sample 3)
- Plan hash: `f8448c032da9`

### CI-0059 [P0] Ingest heartbeat is stale

- Workflow: topology; category: live-RELIABILITY
- Seen 1 time(s), first 2026-12-14, last 2026-12-14
- Fingerprint: `de35b8c8e30cfe04`
- Root cause: E1 is a true stale heartbeat (age_s past the 90s probe, reason ingest_heartbeat_stale, RESOLVED after a few minutes), not a false alert. In dual-process mode the heartbeat file is only started at the end of boot_broker_ingest_lanes, after spot warmup, premarket, dhan sync, rec/blast, and all three chain lanes arm synchronously. A mid-session ingest restart (session eval: promote churn, FEED_DOWN 09:53–09:59, many in-session ingest starts) kills the old writer and leaves the last file ts aging while the new process is still blocked in lane boot—so serve correctly reports ingest_heartbeat_stale even though the new ingest PID may already be alive. The 90s probe is doing its job; the bug is delaying the first write until after lane arming.
- Fix plan: Do not raise INGEST_HEARTBEAT_STALE_S or soften ready=false. In boot_broker_ingest_lanes (web_server.py), call ingest_heartbeat.start_writer(role=...) as the first step before any _run_lane work so the daemon keeps writing every WRITE_INTERVAL_S while lanes arm; keep the existing end-of-boot start_writer call as an idempotent no-op. Optionally also start_writer immediately after the singleton lock in scripts/run_ingest.py before boot_broker_ingest_lanes. Feed/chain probes stay independent and still fail loud until WS/chains are actually live. Leave promote kill/restart and the 90s threshold unchanged.
- Test plan: Add a regression test (e.g. tests/test_ingest_heartbeat.py) that monkeypatches start_writer and the lane helpers used by boot_broker_ingest_lanes, records call order, and asserts start_writer runs before the first lane. Simulate a slow first lane (blocking side effect) with a pre-seeded heartbeat file aged just under stale, advance time past INGEST_HEARTBEAT_STALE_S without finishing lane boot, and assert hb.probe(...)/EXTERNAL build_readiness still sees ingest ok only when the early writer path is present—before the fix the writer starts after lanes so the probe is ingest_heartbeat_stale and the order assertion fails; after the fix order is writer-first and ingest remains ok while feed/chain can still be not ok. Keep an existing stale-file case so a genuinely dead ingest still fails loud.
- Target files: `scripts/run_ingest.py`, `tests/test_ingest_heartbeat.py`, `web_server.py`
- Success metric: LIVE|readiness.ingest-heartbeat session-monitor ticks per cash session (E1 ticks) (baseline 4, expect down, min sample 3)
- Plan hash: `a6a9ff6062b7`

### CI-0020 [P1] Readiness SLO breached: 154/361 minutes not ready (42.7%)

- Workflow: topology; category: slo
- Seen 4 time(s), first 2026-12-01, last 2026-12-14
- Fingerprint: `c71ad535f1da7ec3`
- Root cause: E1 shows 154 of 361 session minutes not ready (burn 42.66%). Every one of those minutes is in mode FEED_DOWN (modes: FEED_DOWN 154, OK 207). degraded_but_ready is 0, so the readiness gate refused to call the system live during all 154 minutes, which is the correct fail-loud behavior. The SLO breach therefore reports a real market-data feed outage and not a defect in the SLO accounting. E1 does not show whether this was one continuous outage or many short ones, and it does not show why the feed went down. The cause is upstream of app/slo_monitor.py (feed or ingest), and no file I can name contains it. Within slo_monitor.py, the only gap I can verify from the source is that record_readiness_minute keeps a running streak but never records when an outage episode began or how many distinct episodes occurred. Operators therefore cannot tell one 154-minute outage from dozens of flaps. They also cannot tell whether the NOT_READY_STREAK_CRIT=3 alert fired once or repeatedly. I cannot honestly claim a code fix inside this file removes the outage.
- Fix plan: Make no change to readiness semantics, thresholds, or the ready/not-ready decision. Degraded data must never be relabelled as ready, and the SLO target must not be loosened. Make one small diagnostic addition in record_readiness_minute. Track module-level state for the current outage episode (episode start minute key, episode count for the session date, and longest streak), all guarded by the existing _lock and cleared in reset_for_tests. Include the new fields (not_ready_since, episodes, longest_streak) in the slo.readiness.minute event and in the returned dict. Also add the degrade_mode string to the returned dict, since it is currently only logged. A follow-up backlog item should target the feed or ingest layer once the episode data shows whether the outage was continuous or flapping. This item does not claim to fix the feed.
- Test plan: Add a test in the SLO monitor tests. Monkeypatch app.obs.event to capture calls. Call reset_for_tests(), then feed record_readiness_minute with readiness={ready: False, market_open: True, degrade_mode: 'FEED_DOWN', reasons: ['feed_down']} for 5 consecutive distinct minutes. Then feed 1 ready minute. Then feed 2 more FEED_DOWN minutes. Assert the captured events carry not_ready_since equal to the first not-ready minute key, streak 5 then 0 then 2, episodes == 2, and longest_streak == 5. Assert that ready stays False for the FEED_DOWN minutes and that the existing streak values are unchanged. This test fails before the fix because the event has no not_ready_since, episodes, or longest_streak fields. It passes after. Add a second test that a duplicate call in the same minute returns recorded=False and does not increment episodes. Add a third test that off-session (market_open False) not-ready minutes neither start an episode nor reset-and-count one.
- Target files: `app/slo_monitor.py`
- Success metric: readiness SLO burn_pct (not_ready minutes / session minutes), from the session evaluation (baseline 42.66, expect down, min sample 3)
- Plan hash: `4745e327509b`

### CI-0021 [P1] Chains were degraded for 154/361 in-window minutes

- Workflow: topology; category: reliability
- Seen 3 time(s), first 2026-12-01, last 2026-12-11
- Fingerprint: `a2cfed048582572e`
- Root cause: The finding's title points at the wrong component. E1 records one mode for all 154 bad minutes: FEED_DOWN 154, OK 207, degraded_but_ready 0, and no CHAIN_DEGRADED minutes. In app/readiness.py, _resolve_degrade_mode returns FEED_DOWN as soon as the spot WebSocket probe (_feed_probe or _feed_probe_from_heartbeat) reports ok=False, and it checks this before looking at chain freshness. So every one of the 154 not-ready minutes in E1 was a dead or non-live spot tick feed, not a degraded option chain. Neither app/live_fetcher.py nor data/dhan_live.py decides this mode, so a change in either would not move E1. E1 also cannot tell us why the feed was down, because the readiness minute stores only the mode. Reading the code shows part of the reason: when the socket is connected and the last tick is fresh but is_live is False, both probe paths return ok=False with an empty reason. readiness then records the generic 'feed_not_live', and the WebSocket error carried on the probe never reaches the reasons list. The outage was real, but the system did not record its cause, which goes against the fail-loud invariant.
- Fix plan: 1) Re-route CI-0021 to the spot-feed workflow instead of chains, since E1 shows no chain-degraded minutes. Do not touch the chain fetcher or the Dhan rate gate for this item. 2) Make the smallest code change in app/readiness.py so a FEED_DOWN minute always names its cause. In both _feed_probe and _feed_probe_from_heartbeat, when ok is False and no reason was set, use 'feed_not_live'; if ws_error is non-empty, append it, truncated to about 80 characters, as ':<ws_error>'. In build_readiness, put that reason string into reasons unchanged. Do not change any threshold, the order of degrade modes, or the ready/not-ready decision. Being not ready while the feed is down stays exactly as it is. The only change is that the not-ready minute now carries a cause the next session evaluation can attribute (disconnected, no ticks, stale age, or connected but not live). The fix for the feed itself is planned once one session of attributed reasons exists.
- Test plan: Add tests in tests/test_readiness.py. (a) Heartbeat path: use set_path_for_tests to write a heartbeat with detail {ws_connected: true, is_live: false, last_tick_age_s: 2.0, ws_error: 'auth 401'}, call _feed_probe_from_heartbeat with external ingest forced on, and assert ok is False and reason == 'feed_not_live:auth 401'. This fails today because reason is ''. (b) Local path: monkeypatch app.ws_spot_feed.get_status to return the same fields and assert the same reason from _feed_probe. This also fails today because reason is ''. (c) Call build_readiness(market_open=True) with fresh chains and spots monkeypatched in and assert that degrade_mode == 'FEED_DOWN', ready is False, and 'feed_not_live:auth 401' is in reasons. (d) Regression guard: ws_connected false still gives 'ws_disconnected', and a stale age still gives 'feed_age_<n>s', so existing reasons do not change.
- Target files: `app/readiness.py`
- Success metric: readiness.modes.FEED_DOWN in-window minutes per session (baseline 154, expect down, min sample 3)
- Plan hash: `8aedc978fc33`

### CI-0022 [P1] BANKNIFTY-FUT has 288 of 376 in-session 1m bars (last 14:03)

- Workflow: order_flow; category: completeness
- Seen 2 time(s), first 2026-12-01, last 2026-12-14
- Fingerprint: `181b661da6813598`
- Root cause: E1 shows the BANKNIFTY-FUT 1m tape is dense up to 14:03 (first 09:15, max_gap_min 2, so no large mid-session hole) and then stops. The 288-of-376 shortfall is almost entirely a missing tail, not scattered holes. The repair path for a stalled tape is the silence/trailing-gap watchdog (`_poll_silent_instruments` -> `_schedule_gap_resync` -> `sync_live_session(force=True)`). That watchdog is only armed by `_ensure_silence_watchdog()`, which is called from two places: `on_tick()` and the success path of `sync_live_session()`. Nothing arms it at process start. If the process restarted or the websocket died before any BANKNIFTY tick arrived, or an initial sync failed (empty frame, broker exception, early `return False`), the watchdog thread never exists. Nothing then notices or heals the trailing hole, so the tape stays frozen at 14:03 for the rest of the session. A second problem is that a failed or empty forced resync only logs at info or error level. It emits no `app.obs` event and sets no degraded flag, so the stale tape is not reported loudly (E1). I could not confirm from E1 alone that this is the actual trigger. It is the only path in this file where a trailing gap can persist with no healing attempt at all.
- Fix plan: In `sentinel/feed/live.py`, make two small changes. (1) Arm the watchdog at import by calling `_live_manager._ensure_silence_watchdog()` right after `_live_manager = LiveSentinelManager()`. The thread is a daemon, waits `_SILENCE_POLL_SEC` before its first poll, and `_poll_silent_instruments` already returns early outside market hours, so there is no off-hours behaviour change. It already iterates `_SILENCE_WATCH_INSTRUMENTS`, so an empty aggregator map is fine. (2) In `_schedule_gap_resync._run`, when `sync_live_session` returns False or raises, emit `app.obs.event('sentinel.resync_failed', level='ERROR', ok=False, workflow='sentinel', symbol=..., instrument_id=...)`, wrapped in try/except like the existing event call. Do the same when the fetched frame is empty during session hours, instead of the current info-level 'No intraday bars returned' log. Do not change delta, VWAP, lot-size or GEX logic, and do not add a second sign model.
- Test plan: Add tests to `tests/test_sentinel_live.py`. Test A: reset `_SILENCE_WATCHDOG_STARTED` and `_SILENCE_WATCHDOG_STOP`, patch `threading.Thread`, reload `sentinel.feed.live`, and assert a thread named 'sentinel-silence-watchdog' was started with no tick and no sync. This fails before the fix because the thread is only started from `on_tick` or a successful sync. Test B: build a `LiveSentinelManager` with BANKNIFTY-FUT bars ending 14:03, a frozen 'now' of 14:20 inside session, and `sync_live_session` patched to return False. Call `_poll_silent_instruments` and run the scheduled `_run` synchronously. Assert `_schedule_gap_resync` was invoked and that `app.obs.event` received `sentinel.resync_failed` with ok=False. Both tests fail on current code and pass after the fix. Also run the existing sentinel live tests to confirm there are no extra resyncs (the 11 Nov spam regression).
- Target files: `sentinel/feed/live.py`, `tests/test_sentinel_live.py`
- Success metric: BANKNIFTY-FUT in-session 1m bar completeness (bars present / expected in-session bars), measured at end of session (baseline 0.766, expect up, min sample 3)
- Plan hash: `8369e259082b`

### CI-0029 [P1] Spot WebSocket feed is silent or disconnected

- Workflow: market_data; category: live-RELIABILITY
- Seen 4 time(s), first 2026-12-01, last 2026-12-15
- Fingerprint: `b1b3b3d6d4411855`
- Root cause: E1 reports LIVE|readiness.feed-silence with reason feed_age_5639s (not ws_disconnected) across 176 monitor ticks and one flap, so the socket still looked connected while no tick arrived for roughly 94 minutes. Readiness correctly fails loud once age exceeds FEED_STALE_S; that is not the bug. In app/ws_spot_feed.py the recv loop treats WebSocketTimeoutException as continue and never checks last_tick_epoch age, and request_reconnect is only invoked from the token-refresh path in data/dhan.py. A connected-but-silent feed therefore stays degraded until something else resets it (E1 status_at_eval RESOLVED).
- Fix plan: Leave readiness thresholds and FEED_DOWN semantics unchanged. (1) In app/ws_spot_feed.py add reconnect_if_silent(now=None, *, silence_s=60.0, cooldown_s=120.0): when config.is_market_open() is true, ws_connected is true, and last_tick_epoch age exceeds silence_s, call request_reconnect('stale_feed') at most once per cooldown_s, recording attempt time and a counter on _STATUS; expose those fields from get_status(). Choose silence_s above FEED_STALE_S so brief gaps do not churn. (2) Call it from write_beat in app/ingest_heartbeat.py (ingest owns the socket) inside try/except so heartbeat never fails because of it. Do not mark the feed live on reconnect alone; if ticks do not resume, feed_age_* / FEED_DOWN remain.
- Test plan: Add tests/test_ws_feed_watchdog.py with no network. Monkeypatch time.time, config.is_market_open, and request_reconnect; set _STATUS to ws_connected=True with last_tick_epoch ~5600s ago. (a) Market open + connected + silent: reconnect_if_silent() calls request_reconnect('stale_feed') once — fails before the function exists, passes after. (b) Second call inside cooldown_s does not reconnect; a call after cooldown does. (c) Market closed, fresh tick, or ws_connected False: no reconnect. (d) After a reconnect request with the feed still silent, build_readiness(market_open=True) still returns ready False with a feed_age_ reason and degrade_mode FEED_DOWN. (e) write_beat does not raise when the watchdog raises.
- Target files: `app/ingest_heartbeat.py`, `app/ws_spot_feed.py`, `tests/test_ws_feed_watchdog.py`
- Success metric: LIVE|readiness.feed-silence monitor ticks per session (E1 ticks while the incident is open) (baseline 176, expect down, min sample 3)
- Plan hash: `c81e20b47961`

### CI-0044 [P1] BANKNIFTY spot is older than 45s

- Workflow: market_data; category: live-RELIABILITY
- Seen 4 time(s), first 2026-12-11, last 2026-12-24
- Fingerprint: `389330a325f72932`
- Root cause: BANKNIFTY index-spot ticks went quiet while futures ticks on the same socket kept refreshing spot_ticker freshness. In push_ws_tick, a fut-only update still sets ws_at/at and can re-persist the compiled quote, so the REST index-OHLC fallback (gated on ws_at quiet for 10s) never runs and the frozen ohlc.as_of stays in session_snapshots. EXTERNAL readiness then ages that SQLite print in _spot_from_sqlite. E1 matches exactly: LIVE|readiness.spot-stale|BANKNIFTY with source=sqlite, age_s=6699.0 from first_seen through last_seen, flaps=4, ticks=91, RESOLVED at eval. The alert is correct fail-loud behavior; the defect is the fut-only freshness mask that blocks rescue.
- Fix plan: Smallest change in app/spot_ticker.py: separate index-spot WS freshness from futures. (1) In push_ws_tick, set ws_at (and the REST-silence gate used by _ws_is_live_for / _loop) only when ohlc is present; fut-only updates may refresh fut and recompile quote but must not bump ws_at. (2) Refresh at and source=ws only on ohlc updates so memory probes and data_access do not treat a frozen LTP as fresh. (3) Call _bg_save_snapshot only when ohlc was updated, so SQLite as_of is not re-written from a fut-only tick. Do not change SPOT_STALE_S, lot sizes, or the GEX sign model.
- Test plan: Add or extend tests/test_spot_source.py with no network. Seed BANKNIFTY _STORE with an old ohlc.as_of and ws_at older than 10s. (a) Call push_ws_tick(fut=...) only; assert ws_at is unchanged and a subsequent _ws_is_live_for is False so REST is allowed — fails today because fut bumps ws_at. (b) After a fut-only tick, assert _LAST_SNAPSHOT_SAVE is not advanced (or _bg_save_snapshot is not scheduled). (c) Call push_ws_tick(ohlc=...) and assert ws_at/at advance and snapshot save is eligible. (d) With EXTERNAL forced, plant that frozen as_of in SQLite, call readiness._spot_from_sqlite, and assert ok is False with source=sqlite; after a simulated REST refresh with a fresh as_of, assert ok is True. Before the fix (a) fails; after the fix all pass. Use exact symbol equality for BANKNIFTY (no substring checks).
- Target files: `app/spot_ticker.py`, `tests/test_spot_source.py`
- Success metric: LIVE|readiness.spot-stale|BANKNIFTY monitor ticks while the incident is open (E1 ticks) (baseline 91, expect down, min sample 3)
- Plan hash: `78c7a293d634`

### CI-0045 [P1] SENSEX spot is older than 45s

- Workflow: market_data; category: live-RELIABILITY
- Seen 5 time(s), first 2026-12-11, last 2026-12-24
- Fingerprint: `2d3114da4a8cf5c7`
- Root cause: Not a SENSEX token/exchange bug. FUT (and OI-only) ticks call push_ws_tick(sym, fut=...) and bump the shared ws_at/at clocks even when IDX_I ohlc is frozen; REST fallback only overwrites after ≥10s of ws silence, so frozen ohlc.as_of keeps getting re-persisted and EXTERNAL readiness ages SQLite spot past 45s (E1: source=sqlite, age_s=6825.4, flaps=6 over ~2h). Same-day NIFTY/BANKNIFTY twins show a shared path failure.
- Fix plan: In app/spot_ticker.py push_ws_tick, advance ws_at and at (and spot snapshot persist) only when an ohlc/IDX_I update is present; fut-only merges may still update fut+quote but must not keep the spot silence clock warm so REST can refresh ohlc and EXTERNAL sqlite as_of. Do not raise SPOT_STALE_S / 45s.
- Test plan: Add a regression in tests/test_spot_source.py (or sibling): seed SENSEX with ohlc (ltp+as_of), record ws_at/at, call push_ws_tick('SENSEX', fut={...}) only; assert ws_at/at are unchanged and _ws_is_live_for is false once the prior ws_at is aged past 10s so REST overwrite is allowed. Control: ohlc tick still advances ws_at/at. Must FAIL before the fix (fut-only currently refreshes ws_at) and PASS after. Exact symbol equality only.
- Target files: `app/spot_ticker.py`, `tests/test_spot_source.py`
- Success metric: LIVE|readiness.spot-stale|SENSEX session flaps (baseline 6, expect down, min sample 3)
- Plan hash: `19484f5f17dd`

### CI-0046 [P1] NIFTY spot is older than 45s

- Workflow: market_data; category: live-RELIABILITY
- Seen 4 time(s), first 2026-12-11, last 2026-12-24
- Fingerprint: `cd462bfffe42a81c`
- Root cause: Futures-only WS ticks call push_ws_tick(fut=...) and bump ws_at/at, which keeps the feed looking live and blocks the REST fallback (ws_at never ages past 10s). Snapshots keep being re-saved with the frozen index ohlc.as_of, so EXTERNAL readiness ages sqlite as_of and correctly fails loud. E1 matches that path: source=sqlite, age_s multi-thousand (freeze near the afternoon blip), flaps while futures still tick, RESOLVED only when a real spot print returned.
- Fix plan: In app/spot_ticker.py push_ws_tick, treat IDX_I ohlc as the only spot-freshness signal: on fut-only updates, merge fut and recompile quote, but do not refresh ws_at/at/source and do not _bg_save_snapshot with a frozen as_of. Keep the 45s SPOT_STALE_S gate unchanged. Optional tiny follow-on: expose spot_ws_age vs any-frame feed age in status if needed for ops; do not loosen thresholds.
- Test plan: Add a regression in tests/test_spot_source.py (or tests/test_readiness_external.py): seed NIFTY _STORE with old ohlc.as_of and old ws_at/at; call push_ws_tick('NIFTY', fut={price:...}) only; assert ws_at and at are unchanged so _ws_is_live_for becomes false after 10s and REST may write. With COCKPIT_INGEST_EXTERNAL forced, _spot_from_sqlite / _spot_probe stays ok=False with source=sqlite and large age_s while a fut tick alone must not clear staleness. After a simulated ohlc push or REST write with fresh as_of, probe becomes ok. Test must FAIL before the fix (today fut-only refreshes ws_at/at) and PASS after.
- Target files: `app/spot_ticker.py`, `tests/test_readiness_external.py`, `tests/test_spot_source.py`
- Success metric: count of LIVE|readiness.spot-stale|NIFTY incidents per session (baseline 1, expect down, min sample 1)
- Plan hash: `e9674209a787`

### CI-0047 [P1] NIFTY chain publishing paused for 6 min inside the session

- Workflow: topology; category: availability
- Seen 2 time(s), first 2026-12-14, last 2026-12-17
- Fingerprint: `01a97994c6d452fa`
- Root cause: E1 shows a 6-minute hole in NIFTY chain.published minutes inside an otherwise continuous cash window (09:15–15:30). CI cadence uses only chain.published; soft gate yield cannot alone create a 6-minute silence (gate wait caps at ~8s, and after CHAIN_STALE_S the loop still publishes a degraded book). The shared ingest process owns all live_fetcher loops; run_prod.sh only restarts when the ingest PID dies, so a hung-alive ingest (heartbeat stale while kill -0 still succeeds) or a multi-minute owner-down window stops every index from publishing until something external recovers. Suggested check 'ingest heartbeat' matches; 'Dhan rate gate' is ruled out as the sole cause.
- Fix plan: Add the smallest supervisor heal: when the cash/F&O session is open and data/journal/ingest.heartbeat age exceeds STALE_AFTER_S (90s) while the ingest PID is still alive, SIGTERM that PID (with a cooldown) so the existing run_prod.sh start_ingest path brings chains back. Prefer a tiny pure-Python helper (e.g. in app/ingest_heartbeat.py) that run_prod.sh calls, rather than duplicating age logic in bash. Do not raise the Dhan gate wait, do not count yield_kept_prior as a publish, do not change lot sizes or the GEX sign model. Optionally from web_server _chain_arm_loop call live_fetcher.force() for exact symbols NIFTY/BANKNIFTY/SENSEX when the in-memory store age exceeds 90s—this only helps a living process with stuck threads, not a dead/hung owner.
- Test plan: Add a regression around the helper (extend tests/test_ingest_heartbeat.py): (a) market open + heartbeat age 120s + cooldown clear → restart recommended True; (b) age 30s → False; (c) market closed + age 120s → False; (d) age 120s but within kill cooldown → False. This fails before the helper exists / returns True on the stale-open case, and passes after. Keep exact symbol equality anywhere force/ensure is touched. Existing gate-yield pristine-prior tests must stay green.
- Target files: `app/ingest_heartbeat.py`, `run_prod.sh`, `tests/test_ingest_heartbeat.py`
- Success metric: chain_cadence.NIFTY.max_gap_min (baseline 6, expect down, min sample 3)
- Plan hash: `e821873d2db5`

### CI-0048 [P1] BANKNIFTY chain publishing paused for 6 min inside the session

- Workflow: topology; category: availability
- Seen 2 time(s), first 2026-12-14, last 2026-12-17
- Fingerprint: `7abef6d8955ff979`
- Root cause: E1 shows BANKNIFTY chain.published went silent for max_gap_min 6 inside a session that still spanned first 09:15 to last 15:30. That length of hole is an ingest-owner publish outage, not a BANKNIFTY-only Dhan rate-gate stall: only live_fetcher._loop in the ingest process emits chain.published, so when that owner is down, restarting, or its loop is not completing a publish path, BANKNIFTY cadence stops. Soft gate yields already raise around the wait cap and either keep a fresh prior (chain.yield_kept_prior) for at most CHAIN_STALE_S or publish a degraded book—so the rate gate alone cannot open a 6-minute silence of publishes. The topology check list (Dhan rate gate, ingest heartbeat) correctly points at owner liveness beside the gate.
- Fix plan: Do not edit scripts/promote.sh. Smallest code change: (1) In app/live_fetcher.py, after chain.failed or chain.yield_kept_prior while config.is_chain_ingest_open(), use a short bounded retry wait (~5–15s) instead of treating the cycle like a full grid success that sleeps to the next phase boundary—so an alive owner recovers cadence instead of stretching soft failures into a multi-minute hole. Keep exact symbol keys only (BANKNIFTY never via substring). (2) In web_server._chain_arm_loop (and/or app/ingest_heartbeat.write_beat on the ingest owner), when ingest is open and live_fetcher.latest('BANKNIFTY') fetched age exceeds ~90s, call force('BANKNIFTY') and ensure() so a dead fetcher thread is revived. (3) In scripts/run_ingest.py, on singleton lock conflict, if the recorded holder PID is not alive, clear and re-acquire so a dead unlock race cannot leave the desk without an owner. Do not raise the Dhan gate limit, do not add a second GEX sign model, do not change lot sizes.
- Test plan: Add tests/test_live_fetcher_publish_silence.py. (a) Monkeypatch load_dashboard to fail once then return a valid BANKNIFTY book; run one owner cycle and assert a chain.published arrives on the short retry path without waiting a full phase interval—fails today if served advances to the next grid stamp and sleeps. (b) Seed BANKNIFTY latest fetched age >90s with ingest open; run one arm/heartbeat silence check and assert force/ensure was called for exact symbol BANKNIFTY only. (c) Lock-handoff: acquire_ingest_singleton succeeds when logs/ingest.lock names a dead PID (fails today on LOCK_EX busy with no stale-PID reclaim). (d) Fresh prior + gate yield still keeps prior without restamp; empty/stale prior still fail-loud degraded. Must FAIL before the fix and PASS after.
- Target files: `app/ingest_heartbeat.py`, `app/live_fetcher.py`, `scripts/run_ingest.py`, `tests/test_live_fetcher_publish_silence.py`, `web_server.py`
- Success metric: chain_cadence.BANKNIFTY.max_gap_min (baseline 6, expect down, min sample 3)
- Plan hash: `4122533626d3`

### CI-0049 [P1] SENSEX chain publishing paused for 6 min inside the session

- Workflow: topology; category: availability
- Seen 2 time(s), first 2026-12-14, last 2026-12-17
- Fingerprint: `d86ec851bf663e51`
- Root cause: E1's SENSEX max_gap_min=6 is a mid-session ingest dead window (suggested: ingest heartbeat), not a SENSEX-only Dhan rate-gate or phase-offset bug. Phase stagger and gate_wait_cap are seconds-scale and cannot alone open a 6-minute hole. run_prod.sh only respawns ingest when the PID is dead; a hung-but-alive ingest after arming stops chain.published (and ages the heartbeat) until something external kills it. Readiness fails loud on ingest_heartbeat_stale but nothing heals publishing.
- Fix plan: Add hung-ingest recovery without touching promote/rollback. (1) In app/ingest_heartbeat.py add a pure helper, e.g. hung_ingest_should_restart(pid_alive, beat_age_s, stale_after_s=STALE_AFTER_S) -> bool (alive and beat older than stale). (2) In run_prod.sh's 2s poll, when that helper is true, SIGTERM (then KILL if needed) the ingest PID and let existing start_ingest() respawn with the current backoff — same path as a crash. Do not raise gate wait caps, change chain phase offsets, or alter yield_kept_prior in this fix.
- Test plan: Extend tests/test_ingest_heartbeat.py: (a) pid_alive=True and beat_age_s > STALE_AFTER_S => hung_ingest_should_restart True — fails before the helper exists, passes after; (b) fresh beat, or pid_alive=False => False (dead PID stays on the existing kill -0 respawn path); (c) boundary at exactly STALE_AFTER_S does not restart. No network. Manual/session check: SENSEX chain_cadence.max_gap_min must fall once a hung ingest is killed within ~90s instead of sitting silent for minutes.
- Target files: `app/ingest_heartbeat.py`, `run_prod.sh`, `tests/test_ingest_heartbeat.py`
- Success metric: chain_cadence.SENSEX.max_gap_min (baseline 6, expect down, min sample 2)
- Plan hash: `5f34e0a94747`

### CI-0056 [P1] Ideas are blocked by a missing session VWAP

- Workflow: recommendations; category: live-CORRECTNESS
- Seen 1 time(s), first 2026-12-14, last 2026-12-14
- Fingerprint: `cab982fa68cea072`
- Root cause: E1’s ideas_vwap blackout (count=0 vwap_blackout from 09:16 until resolve ~10:38) is correct refuse: Ideas require latest_bar.vwap from {SYM}-FUT 1m bars and never invent VWAP from spot. On 2026-12-14 NF/BN-FUT first bars were only at 10:38 (cash tape from 09:15). Two heal gaps cause that empty FUT tape to stay empty: (1) the silence watchdog is only armed from FUT on_tick or a successful sync_live_session, so cash-only ticks never start it; (2) _poll_silent_instruments sets trail_gap=0 when bars is empty and silent_sec=0 when never-ticked, and the cold-start comment explicitly skips resync until ‘normal session sync’, which itself only runs on the first FUT tick. No FUT WS ticks ⇒ no sync ⇒ no VWAP ⇒ Ideas stay dark until mid-session promote/WS recovery.
- Fix plan: In sentinel/feed/live.py only: (1) after _live_manager = LiveSentinelManager(), call _live_manager._ensure_silence_watchdog() so the poller runs in session without waiting for a FUT tick. (2) In _poll_silent_instruments, when session is active and list_recent_bars(... session_only=True) is empty for a watched *-FUT instrument, set need_trail=True (empty session tape is a hole) and schedule the existing _schedule_gap_resync → sync_live_session(force=True) path under the existing cooldown. Do not invent VWAP from spot, do not relax analytics/trade_ideas or hard_gates ideas_session_vwap, do not change lot sizes or GEX sign.
- Test plan: Add tests/test_sentinel_live.py (or extend tests/test_sentinel.py): with _session_active_for_silence True, list_recent_bars returning [], last_tick unset, spy on _schedule_gap_resync — assert NIFTY-FUT/BANKNIFTY-FUT/SENSEX-FUT each schedule once. FAIL before fix (cold-start skip). PASS after. Keep test_silence_watchdog_never_ticked_tip_ignores_short_trail_gap (bars present, trail=3, last_tick=0 must still not resync). Optionally assert silence-watchdog thread starts on import of sentinel.feed.live with no tick.
- Target files: `sentinel/feed/live.py`, `tests/test_sentinel_live.py`
- Success metric: vwap_refusals_after_open (baseline 661, expect down, min sample 1)
- Plan hash: `be76a5a82efb`

### CI-0057 [P1] SENSEX chain has not published for over 120s

- Workflow: market_data; category: live-RELIABILITY
- Seen 1 time(s), first 2026-12-14, last 2026-12-14
- Fingerprint: `6890cc53df8e3b5c`
- Root cause: E1 is a real SENSEX publish stall, not a false alert: the session monitor saw a non-degraded published book age past the readiness chain-stale gate (reason chain_age_137s, age_s 137.1) and correctly fired LIVE|readiness.chain-gap|SENSEX for one flap across two ticks (flaps 1, ticks 2) from first_seen near the open through last_seen mid-session, then RESOLVED when a fresh publish landed. In live_fetcher._loop, soft misses (yield_kept_prior skip or chain.failed) still set served to the grid stamp, so the next attempt waits a full phase interval instead of retrying soon; that leaves the last good SENSEX book aging until readiness reports chain_age_* and the desk must fail loud.
- Fix plan: Keep CHAIN_STALE_S and fail-loud unchanged. In app/live_fetcher.py, after chain.yield_kept_prior or chain.failed while chain ingest is open for exact symbol SENSEX, use a short bounded retry wait (seconds-scale) and do not advance served as a successful grid tick, so a live owner republishes before age crosses the stale gate. Optionally, from the ingest arm/heartbeat path, when latest('SENSEX') fetched age is high but still under the stale gate, call force('SENSEX') / ensure with exact-symbol equality only. Do not raise the Dhan gate limit, do not restamp stale books as live, do not change lot sizes or the GEX sign model.
- Test plan: Add a regression (e.g. tests/test_live_fetcher_publish_silence.py) that seeds a non-degraded SENSEX prior with fetched age already near the stale gate, monkeypatches load_dashboard to soft-fail once then return a live book, and asserts the owner path retries and refreshes fetched / emits chain.published on the short path before age would exceed CHAIN_STALE_S. Today served advances and the loop sleeps a full interval, so the readiness chain probe still reports chain_age_* / not ok and the test FAIL; after the fix the probe is ok and the test PASS. Keep a case where no successful refresh still fails loud with chain_age_*. Exact symbol SENSEX only (no substring checks).
- Target files: `app/live_fetcher.py`, `tests/test_live_fetcher_publish_silence.py`
- Success metric: LIVE|readiness.chain-gap|SENSEX flaps per session (baseline 1, expect down, min sample 3)
- Plan hash: `b40b75eb5a9e`

### CI-0058 [P1] NIFTY chain has not published for over 120s

- Workflow: market_data; category: live-RELIABILITY
- Seen 1 time(s), first 2026-12-14, last 2026-12-14
- Fingerprint: `d2e05a3d9e8acd2b`
- Root cause: E1 is a real LIVE|readiness.chain-gap|NIFTY: the NIFTY chain probe aged to age_s 364.6 (reason chain_age_364s), held across ticks=5 with flaps=0 from first_seen through last_seen, then RESOLVED. The fingerprint is chain-gap, not lkgs-degraded, so the published book grew past the over-120s stale threshold without a replacement publish and without a degraded tag. Soft gate yield alone cannot leave age at E1's level while the owner loop is healthy: yield_kept_prior only keeps a prior while under CHAIN_STALE_S, and past that the loop must publish fresh or fail-loud degraded. Age reaching E1's age_s means the ingest owner did not complete a NIFTY publish path for that whole window. Readiness and the session monitor failed loud correctly; run_prod.sh only respawns ingest when the PID is dead, so a hung-alive owner (or a multi-minute owner-down window) leaves chain age climbing until something external recovers—matching E1's RESOLVED end.
- Fix plan: Smallest heal: add a pure helper in app/ingest_heartbeat.py (e.g. hung_ingest_should_restart) that is true only when the cash/F&O session is open, the ingest PID is still alive, and ingest.heartbeat age exceeds STALE_AFTER_S. In run_prod.sh's poll loop, when the helper is true, SIGTERM that PID (with cooldown) so the existing start_ingest path brings NIFTY publishing back. Do not raise the Dhan gate limit, do not weaken chain-gap detection, do not change lot sizes or the GEX sign model. Use exact symbol equality only if any force/ensure path is touched.
- Test plan: Extend tests/test_ingest_heartbeat.py: (a) pid_alive=True and beat_age_s > STALE_AFTER_S with session open => hung_ingest_should_restart True — fails before the helper exists, passes after; (b) fresh beat => False; (c) pid_alive=False => False (dead PID stays on the existing kill -0 respawn path); (d) session closed with stale beat => False; (e) within kill cooldown => False. Keep an existing monitor assertion that NIFTY age above the chain-stale threshold still emits LIVE|readiness.chain-gap|NIFTY so fail-loud detection is unchanged.
- Target files: `app/ingest_heartbeat.py`, `run_prod.sh`, `tests/test_ingest_heartbeat.py`
- Success metric: NIFTY LIVE|readiness.chain-gap tick_count per session (baseline 5, expect down, min sample 3)
- Plan hash: `9934b654bf73`

### CI-0060 [P1] BANKNIFTY chain has not published for over 120s

- Workflow: market_data; category: live-RELIABILITY
- Seen 1 time(s), first 2026-12-14, last 2026-12-14
- Fingerprint: `873a21aaca5c0372`
- Root cause: E1 is the live monitor correctly fail-loud on BANKNIFTY: age_s 360.3 with reason chain_age_360s (first_seen 09:56:33, last_seen 09:59:33, ticks 4, flaps 0, RESOLVED). That ~360s age matches the same-day post-session audit chain_cadence.BANKNIFTY.max_gap_min of 6. Soft Dhan gate yields cannot alone open a multi-minute hole (wait caps around seconds; yield_kept_prior only keeps a fresh prior for at most CHAIN_STALE_S=120s, else a degraded book is still published). Same session also had NIFTY/SENSEX chain-gap twins, P0 ingest-heartbeat stale, and 9 in-session ingest starts, so the shared ingest live_fetcher owner was hung, dead, or restarting across that window—not a BANKNIFTY-only rate-gate quirk. The alert is right; the defect is the publish silence that aged the book past 120s.
- Fix plan: Do not mute LIVE|readiness.chain-gap|BANKNIFTY and do not raise the Dhan gate. Add the smallest hung-ingest heal already planned for the twin cadence items: in app/ingest_heartbeat.py a pure helper (e.g. hung_ingest_should_restart) that is True only when chain/F&O ingest is open, the recorded ingest PID is still alive, heartbeat age exceeds STALE_AFTER_S (90s), and a kill cooldown is clear. In run_prod.sh's 2s poll, when that helper is true, SIGTERM (then KILL if needed) that PID so the existing start_ingest() path respawns and BANKNIFTY publishing resumes before age crosses 120s for minutes. Keep exact symbol keys only if any force/ensure follow-on is added; no lot-size or GEX-sign changes.
- Test plan: Extend tests/test_ingest_heartbeat.py with no network: (a) pid_alive=True and beat_age_s>STALE_AFTER_S with market/ingest open and cooldown clear => hung_ingest_should_restart True — fails before the helper exists, passes after; (b) beat_age_s under STALE_AFTER_S => False; (c) pid_alive=False => False (dead PID stays on kill -0 respawn); (d) within kill cooldown => False; (e) market/ingest closed + stale beat => False. Keep existing readiness EXTERNAL heartbeat tests green. Session check: chain_cadence.BANKNIFTY.max_gap_min and LIVE|readiness.chain-gap|BANKNIFTY ticks must fall once hung ingest is killed within ~90s instead of sitting silent for ~6 min.
- Target files: `app/ingest_heartbeat.py`, `run_prod.sh`, `tests/test_ingest_heartbeat.py`
- Success metric: chain_cadence.BANKNIFTY.max_gap_min (baseline 6, expect down, min sample 3)
- Plan hash: `9964169c91b7`

### CI-0068 [P1] BANKNIFTY has 205 of 376 in-session 1m bars (last 12:39)

- Workflow: order_flow; category: completeness
- Seen 1 time(s), first 2026-12-24, last 2026-12-24
- Fingerprint: `feb821cfb44b795d`
- Root cause: E1 does not show scattered holes. The BANKNIFTY-FUT tape has no internal gaps (max_gap_min 1) from 09:15 to 12:39, then nothing more was written for the rest of the session. So the latest bar died at 12:39 and never recovered. The holes inside the window that all the earlier tuning in sentinel/feed/live.py targets are not the problem here. Once the tip is dead (ticks go quiet, or the tip goes stale past _GAP_RESYNC_STUCK_MINUTES), the only way back is a broker charts resync from _schedule_gap_resync. In _schedule_gap_resync._run, every resync that fails or makes no progress increments _resync_no_progress. After _RESYNC_NO_PROGRESS_LIMIT of them, it sets _resync_unhealable_until, and every later attempt then uses _RESYNC_UNHEALABLE_COOLDOWN_SEC (30 minutes). That escalation was added for thrash on internal holes, but it fires for trailing holes too. So a temporary charts or feed outage shortly after 12:39 leaves only about one heal attempt every 30 minutes for the whole afternoon, and the tape stays frozen. E1 alone cannot show whether the BANKNIFTY WebSocket ticks stopped or the charts endpoint kept failing. Both lead to the same frozen tip, and in both cases the escalation is what keeps the tip from healing for the rest of the session. Separately, sync_live_session picks the fallback lot size with substring checks ("SENSEX" in symbol / "BANKNIFTY" in symbol). That breaks the project rule against substring lot selection and has to be removed while this file is being changed.
- Fix plan: Only sentinel/feed/live.py changes. (1) In _schedule_gap_resync, classify the request as a trailing hole when trailing_gap_min is not None and trailing_gap_min >= _GAP_RESYNC_MINUTES. In both the pre-check (cool = max(cool, _RESYNC_UNHEALABLE_COOLDOWN_SEC)) and in _run's no-progress branch, apply the 30-minute widening only to internal-only requests. Trailing holes keep the normal cooldown (_GAP_RESYNC_COOLDOWN_SEC), so the tape can still heal mid-session. Keep the no-progress counter and the sentinel.tape_unhealable ERROR event for trailing holes so the failure is still reported loudly. Emit it once when the counter first reaches the limit and again on every _RESYNC_NO_PROGRESS_LIMIT-th failure after that, not on every attempt. Add the trailing_gap_min value and a hole_kind field ('trailing' or 'internal') to the sentinel.silence_resync and sentinel.tape_unhealable events, so the next evaluation can tell a dead tip from internal thrash. (2) Replace the fallback lot expression with an exact-key lookup: sym_key = config.index_key(symbol), then {"NIFTY": 65, "BANKNIFTY": 30, "SENSEX": 20}[sym_key] when front_fut has no 'lot'. If the key is not in that table, log an error and return False rather than guessing. Do not change thresholds, tip ownership, the internal-gap cooldowns or the GEX sign handling.
- Test plan: Add tests/test_sentinel_trailing_heal.py. Set up a LiveSentinelManager and patch: time.time with a controllable clock; threading.Thread so the target runs synchronously; app.obs.event to capture events; sync_live_session to return False; list_recent_bars to return contiguous BANKNIFTY-FUT 1m bars ending at 12:39 IST, with wall clock set well past that. Call _schedule_gap_resync('BANKNIFTY-FUT', 'BANKNIFTY', trailing_gap_min=<large>, internal_gap_min=0, cooldown_s=_GAP_RESYNC_COOLDOWN_SEC) once per step, advancing the clock by _GAP_RESYNC_COOLDOWN_SEC + 1 each time, for _RESYNC_NO_PROGRESS_LIMIT + 2 steps. Assert that sync_live_session was called on every step. This FAILS before the fix, because calls after the limit are blocked by the 30-minute widening, and PASSES after. Also assert that exactly one sentinel.tape_unhealable event was emitted at the limit. Control test: the same sequence with trailing_gap_min=0 and internal_gap_min=3 must still widen to _RESYNC_UNHEALABLE_COOLDOWN_SEC after the limit. This passes both before and after, and it guards the 14-Dec thrash fix. Lot guard: run sync_live_session with a patched nearest_futures returning a contract with no 'lot', and a one-row dataframe with volume 600, for symbols NIFTY, BANKNIFTY and SENSEX. Assert volume_lots equals 600/65, 600/30 and 600/20 respectively, and that an unknown symbol returns False with no bar saved. The unknown-symbol case FAILS before the fix, because the old substring fallback silently assigns 65.
- Target files: `sentinel/feed/live.py`
- Success metric: BANKNIFTY in-session 1m bars per session (order_flow completeness) (baseline 205, expect up, min sample 5)
- Plan hash: `c12b6975e015`

### CI-0069 [P1] NIFTY has 205 of 376 in-session 1m bars (last 12:39)

- Workflow: order_flow; category: completeness
- Seen 1 time(s), first 2026-12-24, last 2026-12-24
- Fingerprint: `bdd286c8ceaa202f`
- Root cause: E1 is about the cash index instrument `NIFTY`, not `NIFTY-FUT`. Its 1m bars run without a break from 09:15 to 12:39 (205 bars, max_gap_min 1) and then stop for the rest of the session. So the shortfall is a dead tail, not scattered holes. Cash bars are built only in `LiveSentinelManager.on_cash_tick`, from IDX_I spot ticks, and a bar only completes when the next tick arrives in a later minute. If IDX ticks stop arriving, no bar ever completes and nothing heals or reports it. The reason is in `_poll_silent_instruments`: it skips every instrument id that does not end in `-FUT`. That skip was added on 17 Dec because a futures charts resync on a cash id returned empty and looped. Since then a stalled cash tape has had no detection, no repair and no loud event, even though `on_cash_tick` keeps updating `_last_tick_time` for the cash id. Cash bars feed strike S/R (`evaluate_symbol_cash_sr`), so after 12:39 that path ran on a frozen tape with no warning. That breaks the 'fail loud, not silent' rule. Inference beyond E1: the bars stopped on a whole minute and never came back. That fits IDX ticks no longer reaching the handler, not bars being dropped one at a time. A frozen `ltt` alone does not explain it, because `_normalize_tick_time` falls back to wall-clock time after 2 hours, so bars would have started again. E1 cannot show why the upstream IDX ticks stopped. This plan makes the stall loud and fills the missing minutes from real broker data. It does not fix the socket subscription.
- Fix plan: Change only `sentinel/feed/live.py`. (1) In `_poll_silent_instruments`, replace the blanket `continue` for non-`-FUT` ids with a cash-only branch. The `-FUT` logic stays exactly as it is. The cash branch acts only when all of these hold: the session is active, a cash tick was seen this process (`last_tick > 0`), `silent_sec >= _TICK_SILENCE_SEC`, and `trailing_1m_gap_minutes(bars) >= _GAP_RESYNC_MINUTES`. A fresh tick or a fresh tip never triggers it, which keeps the 17-Dec loop closed. When it acts, it calls a new `_schedule_cash_backfill(instrument_id)`. (2) `_schedule_cash_backfill` reuses `_gap_resync_at` with `_INTERNAL_GAP_COOLDOWN_SEC` and the existing no-progress counter, `_RESYNC_NO_PROGRESS_LIMIT` and `_RESYNC_UNHEALABLE_COOLDOWN_SEC`. Before any fetch, it emits `app.obs.event('sentinel.cash_tape_stalled', level='ERROR', ok=False, workflow='sentinel', instrument_id=..., tick_age_s=..., trailing_gap_min=...)`. Then, on its own daemon thread, it calls the existing `data.dhan.fetch_index_intraday` (segment IDX_I, date window from the target date to the next day, as in the futures sync). The index security id comes from the same IDX map the spot feed uses, looked up by exact key after `config.index_key`, never by substring. It writes only minutes missing from today's session that are no later than now minus 1 minute. Each written bar takes OHLC from the candle and sets `delta=0`, `delta_quality=0.0` (marking it as estimated, not tick tape) and `incomplete=False`. Existing minutes are never overwritten and the live cash aggregator is never touched. It then saves completed 3m, 5m and 15m buckets the same way `on_cash_tick` does. If the fetch is empty or raises, it emits `sentinel.resync_failed` at ERROR and counts as no progress, so repeated failures escalate to `sentinel.tape_unhealable` with the wide cooldown instead of looping. Not changed: thresholds for `-FUT`, delta/VWAP/CVD logic, lot sizes, the GEX convention and recommendations. No bars are invented.
- Test plan: Add tests to `tests/test_sentinel_live.py`. (A) `test_silence_watchdog_backfills_a_stalled_cash_tape`: build a fresh `LiveSentinelManager` with a cash `NIFTY` aggregator and `_last_tick_time['NIFTY']` set 11 minutes ago. Monkeypatch `datetime.now`/`time.time` to a frozen in-session 12:50 IST and `_session_active_for_silence` to return True. Make `list_recent_bars` return `NIFTY` session bars ending at 12:39, and `-FUT` bars that are fresh so the futures branch does nothing. Stub `fetch_index_intraday` to return candles from 12:38 to 12:49. Patch `threading.Thread` to run its target inline and spy on `save_bar` and `app.obs.event`. Call `_poll_silent_instruments()`. Assert that `save_bar` received 1m bars for `NIFTY` at exactly 12:40 through 12:49, that the existing 12:38 and 12:39 minutes were not rewritten, that each new bar has `delta_quality == 0.0`, and that `sentinel.cash_tape_stalled` was emitted with `ok=False`. This fails on current code because cash ids are skipped, so neither the fetch nor the event happens. (B) `test_cash_watchdog_ignores_a_fresh_cash_tip`: with ticks 5s old and a 1-minute trailing gap, assert there is no fetch and no event. This is the 17-Dec loop guard. (C) `test_cash_backfill_empty_fetch_escalates_not_loops`: with the fetch returning None, poll `_RESYNC_NO_PROGRESS_LIMIT` times, advancing the clock past the cooldown each time. Assert `sentinel.resync_failed` fires each time, `sentinel.tape_unhealable` fires once, and a further poll inside the unhealable cooldown does not fetch. (D) Regression: a `-FUT` instrument with a stale tip still goes through `_schedule_gap_resync` exactly as before. Then run the existing `tests/test_sentinel*.py` suite.
- Target files: `sentinel/feed/live.py`, `tests/test_sentinel_live.py`
- Success metric: order_flow bars.NIFTY (cash) in-session 1m bar count per session evaluation (baseline 205, expect up, min sample 3)
- Plan hash: `27214b5b5c01`

### CI-0070 [P1] SENSEX has 205 of 376 in-session 1m bars (last 12:39)

- Workflow: order_flow; category: completeness
- Seen 1 time(s), first 2026-12-24, last 2026-12-24
- Fingerprint: `941a7575ab0c5a4d`
- Root cause: E1 shows the SENSEX-FUT 1m tape was complete from 09:15 to 12:39 (max_gap_min 1, so there were no mid-session holes) and then stopped for the rest of the session, ending at 205 of 376 bars. The tape did not leak gradually; it stopped writing at once and never healed. E1 alone cannot prove the mechanism. The best candidate in sentinel/feed/live.py is LiveSentinelManager._normalize_tick_time. It accepts a Dhan LTT (last trade time) that is far behind wall clock as the bucketing timestamp, and only clamps future times. On a thin contract like BSE Sensex futures, LTT can freeze at the last trade while quote packets keep arriving. Each of those packets refreshes _last_tick_time, so the watchdog sees fresh ticks. But BarAggregator.add_tick keeps receiving the same old minute, so no bar completes and save_bar is never called. on_tick only checks for gaps when a bar completes, so that check never runs. The silence poll sees fresh ticks and a live aggregator and treats the tip as owned. When a forced resync does run, sync_live_session builds a new aggregator and the next frozen-LTT tick pins it to an old minute again. Each attempt then counts as no progress, which pushes the instrument into the long unhealable cooldown. Meanwhile the cockpit keeps showing a tape whose ticks look fresh even though the bars stopped at 12:39. That breaks the fail-loud invariant. This is a hypothesis. Before merging, confirm it from the session logs: look for sentinel.silence_resync and sentinel.tape_unhealable events for SENSEX-FUT after 12:39, and for LTT values that stay the same while packets keep arriving.
- Fix plan: In sentinel/feed/live.py, change _normalize_tick_time so a normalized LTT more than about one minute behind now_ist falls back to now_ist, matching the existing future-time clamp. Keep the trade/OI-only distinction as it is. In on_tick, refresh _last_tick_time only when the LTT moved forward compared with the last LTT seen for that instrument, or when cumulative volume rose. A quote with a frozen LTT and no volume change then counts as silence, not a live trade, and the existing silence watchdog heals the tape and flags it. Do not add new thresholds beyond the single staleness tolerance. Do not change resync cooldowns.
- Test plan: Add tests in tests/test_sentinel_live_tape.py (new file, or extend the existing sentinel live tests). Test A: build a LiveSentinelManager with writes allowed and save_bar patched to record calls. Patch datetime.now and time.time to step wall clock across several minutes. Call on_tick with SENSEX packets whose ltt stays fixed at the first minute and whose volume does not change. Assert that a completed 1m bar is saved for each wall-clock minute boundary crossed. Before the fix no bar completes, so the test fails. Test B: with the same frozen-LTT, flat-volume packets, assert _last_tick_time does not advance. Advance the clock past the tick-silence window with a trailing gap at least the trail limit, run _poll_silent_instruments, and assert _schedule_gap_resync is called. Before the fix the fresh tick clock suppresses the call, so the test fails. Test C (guard): packets with an advancing LTT still bucket by LTT and produce exactly one bar per minute, with no duplicate or missing minutes.
- Target files: `sentinel/feed/live.py`
- Success metric: SENSEX-FUT in-session 1m bar count per session (bars out of 376 expected) (baseline 205, expect up, min sample 5)
- Plan hash: `ef171716cfb5`

### CI-0050 [P2] /api/session-commentary logged 1362 slow responses in one session

- Workflow: topology; category: latency
- Seen 2 time(s), first 2026-12-14, last 2026-12-15
- Fingerprint: `a384295b55a80ff1`
- Root cause: get_session_commentary always rebuilds the full payload (dashboard load plus _get_session_commentary_sync) with no route TTL or single-flight, while Lite polls the route on a short cadence (often per symbol). Under shared thread-pool pressure those rebuilds exceed the 1s http.slow threshold on nearly every poll, so topology sees count far above limit 200 (E1 count 2284; E2 count 1595).
- Fix plan: In web_server.py only, mirror the liquidation/cockpit-data pattern on get_session_commentary: per-(symbol, window) TTL cache (~3–5s) plus single-flight so concurrent polls share one build. Keep empty/error payloads fail-loud; do not change commentary content, GEX sign, lot sizes, or client poll math.
- Test plan: Add tests/test_web_server_endpoints.py::test_session_commentary_polls_share_one_build: monkeypatch _get_session_commentary_sync (and/or _aload_active_dashboard) to count calls and return a fixed dict; asyncio.gather three concurrent get_session_commentary for the same symbol/window and assert one underlying build with identical payloads; with TTL forced to 0 a fourth call increments the counter. Fails today (3 builds) and passes after the cache/single-flight change.
- Target files: `tests/test_web_server_endpoints.py`, `web_server.py`
- Success metric: http.slow count for route /api/session-commentary in one session (baseline 2284, expect down, min sample 2)
- Plan hash: `3c4cff3726fc`

### CI-0051 [P2] ingest started 9 times inside the session window

- Workflow: topology; category: reliability
- Seen 1 time(s), first 2026-12-14, last 2026-12-14
- Fingerprint: `397560ac9d602890`
- Root cause: E1 shows topology counted 9 ingest process.started events inside the cash window. Each successful scripts/run_ingest.py boot() emits one start; that many boots means the ingest owner was torn down and re-armed repeatedly during 09:15–15:30—not a single stable owner. The dominant amplifier is promote.sh kill+Popen(run_ingest.py) mid-session (each promote forces a fresh boot); run_prod.sh also respawns any dead ingest PID on its 2s poll, so a FEED_DOWN / short-lived exit window can add further cash-hours boots. Event-loop watchdog.restart is a different event and is not what E1 measures. A cash-hours refuse gate already landed in scripts/promote.sh after that session (protected; leave it); what remains unenforced in editable code is a cash-hours ingest boot budget on the supervisor respawn path.
- Fix plan: Do not raise topology INSESSION_RESTARTS_MAX and do not soft-pedal readiness. Leave scripts/promote.sh alone (cash-hours block unless --force-cash-hours already exists; protected path). In app/ingest_heartbeat.py add a pure helper, e.g. cash_hours_ingest_boot_allowed(boots_so_far, max_boots=1) -> bool (allow only while boots_so_far < max_boots). In run_prod.sh start_ingest, when IST weekday cash hours are open, refuse further ingest respawns once the in-session boot count would exceed that budget: log loud, keep the dead-PID failure visible, do not silent-loop. Count only boots whose start time falls inside cash hours (pre-open arm must not consume the budget). Reset the counter when outside cash hours. Prefer this hard stop over unbounded crash backoff during the session.
- Test plan: Extend tests/test_ingest_heartbeat.py (or add one new tests/test_*.py): (a) boots_so_far=0 -> cash_hours_ingest_boot_allowed True; (b) boots_so_far=1 -> False; (c) boots_so_far matching E1's starts=9 -> False. Assert run_prod.sh references the helper / budget before spawning scripts/run_ingest.py during cash hours (string/contract check). Before the helper and wiring exist the import/assertions fail; after they pass. Keep existing heartbeat stale/fresh cases green.
- Target files: `app/ingest_heartbeat.py`, `run_prod.sh`
- Success metric: in_session_starts.ingest (baseline 9, expect down, min sample 3)
- Plan hash: `29e51b994e3b`

### CI-0052 [P2] web started 5 times inside the session window

- Workflow: topology; category: reliability
- Seen 1 time(s), first 2026-12-14, last 2026-12-14
- Fingerprint: `ebea6d4aa90e3a2e`
- Root cause: E1 counts five web process.started events inside the cash session window. Each successful serve boot emits exactly one of those events from the web process startup path, so five means the serve process was torn down and brought back five times while the session was open, not one stable process. The supervisor in run_prod.sh start_serve relaunches web_server.py whenever that pid is no longer alive, and it forgets a short crash streak once the previous process has stayed up for half a minute, so a series of mid-session deaths each becomes another counted start. A cash-hours refuse already exists on the protected promote path and must be left alone. run_ingest.sh only starts ingest and cannot emit a web start; the stall-restart event is a different record and is not what E1 measures. What is still missing in editable code is a cash-hours cap on start_serve, so a dead serve keeps being replaced for the rest of the window.
- Fix plan: Do not raise the topology in-session restart limit and do not stop emitting process.started. Do not edit scripts/promote.sh or scripts/rollback.sh. In app/readiness.py add a pure helper cash_hours_serve_boot_allowed(boots_so_far, max_boots=1) that returns true only while boots_so_far is strictly below max_boots. In run_prod.sh start_serve, when the IST clock is a weekday inside 09:15 through 15:30 inclusive, call that helper before spawning web_server.py. Allow the spawn only when it returns true, then increment a supervisor counter of cash-hours serve boots. When it returns false, print a loud refusal, leave the dead pid visible, and do not spawn. Do not apply the counter before 09:15 or after 15:30, and reset it to zero outside that window so a pre-open arm does not consume the budget. Keep the existing backoff. This hard stop replaces an unbounded respawn during the session.
- Test plan: Add tests/test_serve_boot_budget.py. Import cash_hours_serve_boot_allowed from app.readiness. Assert boots_so_far 0 is allowed, boots_so_far 1 is refused, and boots_so_far equal to the E1 start count is refused. Read run_prod.sh and assert start_serve mentions cash_hours_serve_boot_allowed before the web_server.py spawn, and that the call sits inside the weekday cash-window branch. Before the helper and the branch exist, the import and the string assertion fail. After they exist, they pass. Do not edit existing heartbeat tests.
- Target files: `app/readiness.py`, `run_prod.sh`
- Success metric: in_session_starts.web (baseline 5, expect down, min sample 3)
- Plan hash: `c2b11a41a8e4`

### CI-0053 [P2] BANKNIFTY bar stream has a 9 min hole

- Workflow: order_flow; category: completeness
- Seen 1 time(s), first 2026-12-14, last 2026-12-14
- Fingerprint: `071ac048c977def8`
- Root cause: E1 is the BANKNIFTY cash 1m tape, not the futures tape: it still opens at 09:15 and closes at 15:30, with 368 bars and one 9-minute hole. Those cash bars are built only in on_cash_tick from live IDX_I ticks. When the socket drops, BarAggregator.add_tick finalizes the last minute and opens the minute of the next tick, so the minutes in between are never written, and nothing later reads fetch_index_intraday back into that series. The silence poll computes the internal hole on list_recent_bars(..., limit=30) only, so once later minutes push the hole out of that window a live tip (fresh ticks, small trailing gap) skips it for the rest of the session. Any resync that does run calls sync_live_session, which fetches futures candles, writes them under the instrument id it was given (the cash id when the aggregator key is BANKNIFTY), and treats a trailing gap under 3 minutes as progress even if the internal hole is unchanged.
- Fix plan: In sentinel/feed/live.py, branch cash index ids before the futures resync. Treat an instrument as cash only when config.index_key equals the instrument id and that id is exactly NIFTY, BANKNIFTY, or SENSEX. For those ids, measure largest_1m_gap_minutes on the session's 1m bars (limit high enough to cover 09:15–15:30), not the latest 30. When that hole is at least the existing tip-owned floor of 3 minutes, backfill on the existing internal cooldown from data.dhan.fetch_index_intraday (IDX_I, instrument INDEX, that symbol's security id, from the session date through the next calendar day). Insert only minute floors that are absent and strictly before the live aggregator's current minute; leave stored tick bars and the aggregator untouched; do not run the signal classifier or mint recommendations. If the frame is empty or missing, emit the existing resync-failed event and leave the hole. Do not mark success from the trailing gap. Keep the futures path, its thresholds, lot sizes, and the GEX sign as they are.
- Test plan: Add a regression test that uses a temp sentinel db and a LiveSentinelManager. Seed BANKNIFTY 1m bars from 09:15 through a late tip with one hole whose consecutive stamps differ by 9 minutes, placed more than 30 bars behind the tip, plus a live aggregator and a fresh last_tick so the tip owns the tape. Monkeypatch fetch_index_intraday to return only the missing minutes at a known close, and fetch_futures_intraday to fail the test if called. Run one silence poll. Before the fix the 9-minute hole is still absent from the stored minutes, because the poll never sees past 30 bars and would have called the futures sync. After the fix those minutes are stored, their close matches the index fixture, pre-existing bars are byte-for-byte unchanged, the forming minute is not replaced, and the futures fetch is not called. A charts-empty case must leave the hole and write no synthetic bar. A NIFTY-FUT case with an in-window hole must still be allowed to call the futures sync and must not call fetch_index_intraday.
- Target files: `sentinel/feed/live.py`
- Success metric: order_flow BANKNIFTY cash 1m max_gap_min (baseline 9, expect down, min sample 3)
- Plan hash: `8daa20221413`

### CI-0054 [P2] NIFTY bar stream has a 9 min hole

- Workflow: order_flow; category: completeness
- Seen 1 time(s), first 2026-12-14, last 2026-12-14
- Fingerprint: `9d85a22586824f61`
- Root cause: E1 is the cash NIFTY 1-minute tape (instrument id NIFTY): it still starts at 09:15 and still ends at 15:30, with 368 bars and a 9-minute hole inside the session, so the socket recovered and the missing minutes were left behind. on_cash_tick builds that series only from IDX_I ticks. BarAggregator finalizes the last ticked minute and opens the new one, and the minutes in between are never written. The silence poll measures an internal hole only on list_recent_bars(..., limit=30). Once 30 newer bars exist, a live tip with a fresh tick hides the older 9-minute step for the rest of the session, which is E1's shape at the close. The resync that does run calls sync_live_session, which only loads futures candles, writes them under the instrument id it was given, and replaces that instrument's aggregator. Nothing calls fetch_index_intraday. A resync is also counted as progress when the trailing gap is already small, so an internal hole that did not shrink is treated as healed.
- Fix plan: In sentinel/feed/live.py, heal exact cash ids NIFTY, BANKNIFTY, and SENSEX (membership of the instrument id, not a substring and not index_key, so NIFTY-FUT stays on the futures path). On the silence poll, load the cash session with a limit that covers 09:15–15:30 (500 is enough) before computing largest_1m_gap_minutes; keep the futures poll at its current 30-bar lookback and its current tip-owned thresholds. If that cash internal gap is at least _INTERNAL_GAP_WHILE_TIP_OWNED_MINUTES, backfill on the existing internal-gap cooldown instead of calling sync_live_session. The backfill calls fetch_index_intraday for DHAN_UNDERLYING[symbol] on IDX_I (SENSEX index candles too; do not use the BSE_FNO futures segment), with to_date equal to the next calendar day. Insert only minute floors that are absent; do not save over an existing tick bar, do not replace the live cash aggregator, and do not run the signal classifier or mint recommendations. Walk kept and new minutes in order so a new row gets a session VWAP, and leave stored rows unchanged. Count progress only when the cash internal gap falls. If the index frame is empty or still lacks the hole, return failure, log an error, and emit a sentinel obs event; do not invent bars. After repeated no-progress tries, reuse the existing unhealable cooldown, keyed by the cash instrument id. Call _ensure_silence_watchdog from on_cash_tick so the cash tape is watched without waiting for a futures tick. Leave futures resync, lot sizes, and the GEX sign model unchanged.
- Test plan: Add a regression in tests/test_sentinel.py that fails on today's code and passes after the change. Drive LiveSentinelManager._poll_silent_instruments with instrument id exactly NIFTY, a live aggregator, a fresh tick, and trailing gap 0. Stub list_recent_bars so limit<=30 returns a contiguous tail ending at 15:30, while a session-sized limit returns a 09:15–15:30 tape with one pair of consecutive bars 9 minutes apart. Use the real largest_1m_gap_minutes. Assert the poll schedules a cash index backfill and does not call fetch_futures_intraday. A second test calls the backfill with a fake index frame that contains only the missing minutes plus one minute that already exists: save_bar runs only for the missing minutes, the kept bar's close is unchanged, the aggregator object is the same object, and the security id requested is 13 on IDX_I. Repeat the routing check with instrument id BANKNIFTY expecting security id 25, and with NIFTY-FUT expecting fetch_index_intraday not to be called. A third test returns an empty index frame and asserts no save_bar and an error-level obs event. An internal gap below _INTERNAL_GAP_WHILE_TIP_OWNED_MINUTES must not fetch. No network.
- Target files: `sentinel/feed/live.py`
- Success metric: bars.NIFTY.max_gap_min (baseline 9, expect down, min sample 3)
- Plan hash: `ad69b97bdca4`

### CI-0055 [P2] SENSEX bar stream has a 9 min hole

- Workflow: order_flow; category: completeness
- Seen 1 time(s), first 2026-12-14, last 2026-12-14
- Fingerprint: `9528f26abb7be941`
- Root cause: E1 is an internal hole on the cash SENSEX 1m stream, not a dead tail: the tape still runs from 09:15 to 15:30 with 368 bars and max_gap_min 9. Those bars are built only from IDX_I websocket ticks in on_cash_tick. BarAggregator finalizes the last minute it saw and opens the new one, and it never writes the minutes in between, so a short tick silence leaves a permanent gap. The healer that exists cannot close that gap. sync_live_session and the post-FEED_DOWN recovery fetch futures candles via fetch_futures_intraday and only for SENSEX-FUT. The silence poll reads the latest 30 bars, so a hole this size scrolls out of view once later minutes accumulate, and if the cash id is resynced it is sent down that same futures sync. Progress is then taken from a live trailing tip, which E1 still has, even when the internal hole is untouched. Nothing calls fetch_index_intraday, and no missing minute is invented, so the 9-minute cash hole stays through the close.
- Fix plan: In sentinel/feed/live.py, add a cash-only filler used when config.index_key of the instrument is exactly NIFTY, BANKNIFTY, or SENSEX. Never run it for an id that is a futures tape, and never choose the symbol with a substring test. Load that symbol's session 1m bars with a limit that covers 09:15 through 15:30 (400), not 30. If largest_1m_gap_minutes is below the existing tip-owned threshold of 3, do nothing. Otherwise call data.dhan.fetch_index_intraday for DHAN_UNDERLYING looked up by that exact symbol, segment IDX_I, from the session date through the next calendar day. save_bar only for a missing minute the frame actually contains. Skip minutes already stored so INSERT OR REPLACE cannot overwrite a tick-built bar. Do not replace the live aggregator, do not call sync_live_session, and do not run the classifier or recommendations. Copy VWAP bands from the nearest earlier stored bar; set delta_quality 0, oi 0, and oi_fresh false. If the frame is empty or lacks a missing minute, leave that minute absent and emit sentinel.cash_gap_unfilled with ok false. Schedule the filler off the tick thread, after _LOCK is released, with the existing internal-gap cooldown: from on_cash_tick when a completed bar starts more than one minute after the previous bar, and from _poll_silent_instruments for those exact cash ids. Do not pass cash ids to _schedule_gap_resync. Do not treat a fresh trailing tip as proof the hole closed.
- Test plan: Add tests/test_sentinel_cash_gap.py with no network. Build a SENSEX cash series shaped like E1: bars from 09:15 through 15:30 with one stamp jump of 9 minutes sitting more than 30 bars before a fresh tip, and a live aggregator. Stub list_recent_bars so it honors the requested limit. Stub fetch_index_intraday to return IDX_I candles for exactly those missing minutes, and stub fetch_futures_intraday to raise if called. Call _poll_silent_instruments. Before the fix this fails, because the poll asks for 30 bars, hides the hole, and never calls fetch_index_intraday. After the fix it passes: the read limit covers the whole session, fetch_index_intraday is called with the SENSEX underlying id and IDX_I, save_bar runs only for the missing minutes present in that frame, and already-stored minutes are not written again. A second case returns a frame that omits one missing minute: that minute is not saved and sentinel.cash_gap_unfilled is emitted with ok false. Use exact symbol equality; a BANKNIFTY series must not be filled by the SENSEX call.
- Target files: `sentinel/feed/live.py`
- Success metric: bars.SENSEX.max_gap_min (baseline 9, expect down, min sample 3)
- Plan hash: `4c540fde7582`

### CI-0061 [P2] Running version differs from the prod git tag

- Workflow: topology; category: live-RELIABILITY
- Seen 1 time(s), first 2026-12-14, last 2026-12-14
- Fingerprint: `cd474139df18e681`
- Root cause: E1 is a one-sample promote handoff that had already cleared. The serve process freezes the git tag into the /api/health version at import, and the live monitor compares that frozen value with a fresh prod git describe. At 2026-12-14T10:05:35 health still reported 5.3.232 while the tag was already v5.3.233; ticks is 1, flaps is 0, and status_at_eval is RESOLVED, so the reloaded process matched v5.3.233 on the next sample. The tag is published while the previous process is still answering, and LIVE|topology.version-drift is opened on that first disagreeing sample.
- Fix plan: Do not edit app/ci_agent or scripts/promote.sh, and do not make /api/health re-read the live git tag (that would present a stale process as the new release). In scripts/run_ci_monitor.py, beside the existing topology wrapper, wrap session_monitor.detect before --once and --loop. Keep a version_drift_streak on the monitor state. When a topology sample has both a health version and a prod tag and the values differ after stripping a leading v, increment the streak and drop LIVE|topology.version-drift until the streak reaches 2. When they match, set the streak to 0. When topology was not probed, or version or tag is missing, leave the streak unchanged and leave every other signal untouched. A mismatch that is still present on the next topology sample must still open the same P2.
- Test plan: Add tests/test_version_drift_hold.py and run it before the wrapper exists: install the hold, then call the wrapped detect twice with one shared state, health version 5.3.232, and tag v5.3.233. The first call must omit LIVE|topology.version-drift and the second must include it at P2. A later call with version 5.3.233 and tag v5.3.233 must clear the streak, and the next single 5.3.232 versus v5.3.233 sample must stay quiet. A sample with no health version must leave the streak unchanged. Restore session_monitor.detect at teardown. This fails on current code because the first sample already emits the signal; it passes once the hold is installed.
- Target files: `scripts/run_ci_monitor.py`, `tests/test_version_drift_hold.py`
- Success metric: single-tick LIVE|topology.version-drift incidents per session (baseline 1, expect down, min sample 3)
- Plan hash: `0072dee05289`

### CI-0062 [P2] Burst of http.error events

- Workflow: topology; category: live-RELIABILITY
- Seen 1 time(s), first 2026-12-14, last 2026-12-14
- Fingerprint: `4f4aea382c3dcae9`
- Root cause: E1 is a single monitor tick that counted three http.error lines and then resolved with zero flaps. Those lines are localhost requests for paths this app does not register, including feed status, websocket status, a bare cockpit path, and two admin paths. In app/obs/http.py, observe_request records every client-error response as the event http.error, which is the event the live reliability check sums into a burst. A request that matches no route is a client miss: the server still answers not-found and the access log already records it. Writing that miss as http.error makes it look like a server failure, which is what opened this incident. A response from a route that did match, and any server error, must keep the http.error event.
- Fix plan: Change only app/obs/http.py. After call_next in the HTTP middleware, treat the request as unmatched when request.scope has no route. Pass that into observe_request. When the status is 404 and the request is unmatched, still call note() so the 4xx counter stays honest, and journal an INFO event named http.unmatched with ok false and the method, route, status, and duration. Do not also emit http.error for that case. Matched responses stay on the current path: a 4xx from a real route and any 5xx still emit http.error, and slow calls still emit http.slow. Leave the not-found response in place for the client. Do not add alias routes for the guessed paths.
- Test plan: Add tests/test_http_unmatched_not_error.py. Build a FastAPI app, call install() from app.obs.http, drive it with the ASGI helper used in tests/test_obs.py, and call flush_http_obs() before reading ops events. (1) GET /api/ws-status with no route registered: the response status is 404, the journal contains http.unmatched, and it contains no http.error. This fails before the fix because observe_request writes http.error for that status. (2) Register a route that returns 404 and GET it: one http.error is written and http.unmatched is not. (3) Register a route that returns 500 and GET it: http.error is level ERROR. (4) GET a route that returns 200 quickly: neither event is written. Use exact paths.
- Target files: `app/obs/http.py`
- Success metric: live http.error burst count for LIVE|logs.http-error-burst (baseline 3, expect down, min sample 5)
- Plan hash: `146ba017cbf1`

### CI-0063 [P2] /api/market-intel logged 937 slow responses in one session

- Workflow: topology; category: latency
- Seen 2 time(s), first 2026-12-14, last 2026-12-15
- Fingerprint: `66b815c8e3e853da`
- Root cause: Lite keeps polling /api/market-intel, and outside the cash session every poll rebuilds the pre-open digest and waits on a blocking LLM rewrite. That wait is long enough to be logged as http.slow, and a finished rewrite is not reused on the next poll, so the slow log reached 937 responses in E1 and 1537 in E2, both above the limit of 200. Cash-session polls are not the bulk of those totals: once the digest is sealed, the route returns the sealed digest and does not wait on the rewrite.
- Fix plan: In analytics/pre_open_digest.py, add block_on_llm=True to build_pre_open_digest and resolve_pre_open_digest. When block_on_llm is False, skip complete_chat and keep the existing heuristic narrative and narrative_source. The default stays True so the pre-open sealer thread still blocks on the rewrite and can seal a genai digest. In web_server.py _build_market_intel_sync, call resolve_pre_open_digest with block_on_llm=False so the HTTP poll never waits on the LLM. Do not add a background LLM call from the HTTP path, do not change the route TTL or single-flight, do not cache or relabel the is_fallback template, and do not change headline selection, GEX sign, or lot sizes.
- Test plan: Add tests/test_market_intel_digest_blocking.py. It must fail on the current parent and pass after the change. (1) Monkeypatch analytics.llm_client.llm_enabled to True and complete_chat to sleep about 1.5s and return a long string. Call resolve_pre_open_digest with session_phase OFF_HOURS, a news snap whose headline is_market_mover accepts (include the word Fed), and block_on_llm=False. Assert the call returns in well under a second and complete_chat was not waited on. Today the rewrite runs inline, so the sleep delays the return (or the keyword is rejected). (2) Monkeypatch resolve_pre_open_digest to record kwargs, stub the sector and news fetches, and call _build_market_intel_sync for symbol NIFTY using exact equality. Assert block_on_llm is False. Today the HTTP build does not pass that flag. (3) Call resolve_pre_open_digest with the default arguments and the same news snap, and assert complete_chat still runs, so the sealer path can still produce a genai seal. Do not edit tests/test_web_server_endpoints.py.
- Target files: `analytics/pre_open_digest.py`, `web_server.py`
- Success metric: http.slow count for /api/market-intel in one session (baseline 1537, expect down, min sample 2)
- Plan hash: `d7dddf790989`

### CI-0064 [P2] The go_paper auditor crashed, so this workflow was not evaluated

- Workflow: go_paper; category: evaluator
- Seen 1 time(s), first 2026-12-15, last 2026-12-15
- Fingerprint: `e94a699106646330`
- Root cause: E1 shows that in the 2026-12-15 session, the go_paper auditor crashed with sqlite3.OperationalError 'unable to open database file'. It happened on the first query against go_efficiency.db (go_paper.py line 120), so the GO FIRE and paper-trading workflow got no score. The likely cause: SQLite cannot open a database that is in WAL (write-ahead log) mode under plain URI mode=ro when it cannot create or read the -shm and -wal companion files. That happens when the live process holds the WAL, or when the journal directory is not writable by the auditor. Plain mode=ro opens the file lazily, so the failure only appears on the first real statement. go_paper.py catches only SourceMissing, so the raw OperationalError escaped to evaluator.run_auditors. This has already been fixed in protected code. Commit 6f6e8bd, dated 2026-12-15 22:21, after the failing session, made AuditContext.ro in app/ci_agent/auditors/base.py try plain mode=ro, then mode=ro&immutable=1, then a copy-on-read snapshot. Each attempt is probed with SELECT 1 and the function raises SourceMissing if all three fail. A local check confirmed two things. First, on a WAL database in a read-only directory with no -shm file, SELECT 1 does raise the same error, so the probe catches this case. Second, the current ctx.ro opens that same database and returns the correct row count. The only existing regression test (test_audit_context_ro_opens_wal_busy_db_via_fallback) fakes the failure by monkeypatching sqlite3.connect. Nothing tests the real on-disk case, so the fallback could break later without any test noticing. The backlog item was seen 1 time, before the fix. Everything under app/ci_agent/ is a protected path, so this plan must not touch it.
- Fix plan: Do not change product code. The cause is already removed in protected code (app/ci_agent/auditors/base.py, commit 6f6e8bd). Add one regression test to tests/test_ci_agent_evaluator.py that reproduces the 15-Dec failure on real files, with no monkeypatching. In tmp_path, create prod/data/journal/go_efficiency.db with journal_mode=WAL and a go_events row dated on the test session day. Close the writer and delete any -wal and -shm files. Then chmod the journal directory to 0o555 so SQLite cannot create a -shm file. Restore the permission in a finally block. Also seed a minimal paper_trades.db with empty paper_trades and go_skips tables so the audit reaches the GO_DB block. Call go_paper.audit(AuditContext(...)) and assert three things: it returns without raising, its verdict is not ERROR, and metrics['go_events'] equals the seeded counts. Also assert that ctx.ro('data/journal/go_efficiency.db') opens and reads the row. Skip the test if os.geteuid() == 0, because root ignores directory permissions. Then close CI-0064 as resolved by 6f6e8bd. If the test fails on current code, stop and escalate to a human, because the fix belongs in a protected path.
- Test plan: New test: test_go_paper_audit_reads_wal_db_in_readonly_journal_dir in tests/test_ci_agent_evaluator.py. Before the fix, it must fail. Check this by running it against base.py from commit 517f884 (git stash or a worktree with `git show 517f884:app/ci_agent/auditors/base.py`). There, the plain mode=ro connection raises 'unable to open database file' on the go_events query, and go_paper.audit raises the same OperationalError seen in E1. After the fix, it must pass on the current HEAD. ctx.ro falls back to immutable or copy-on-read, audit() returns metrics['go_events'] == {'EMIT': 1}, and no exception reaches the evaluator. Also run the full tests/test_ci_agent_evaluator.py to confirm the existing monkeypatch test still passes.
- Target files: `tests/test_ci_agent_evaluator.py`
- Success metric: sessions where the go_paper auditor finishes with verdict ERROR (crash) instead of being scored (baseline 1, expect down, min sample 5)
- Plan hash: `ad5b1b079f60`

### CI-0065 [P2] The commentary auditor crashed, so this workflow was not evaluated

- Workflow: commentary; category: evaluator
- Seen 1 time(s), first 2026-12-15, last 2026-12-15
- Fingerprint: `4b2c6a7aeccadf51`
- Root cause: E1 shows the commentary auditor crashed with sqlite3.OperationalError: unable to open database file. The connection opened, but the first real read failed (`commentary.py` line 31, the SELECT on `commentary_entries`). The exception was not a SourceMissing, so `evaluator.run_auditors` recorded ERROR and the commentary workflow went ungraded for 2026-12-15. When that run happened, `AuditContext.ro` opened prod journals with a single plain `file:...?mode=ro` URI and had no fallback. A read-only open of a WAL-mode database that the live commentary writer is holding can fail at the first read transaction, which matches where E1 failed. This is a source-access problem in the evaluator, not a commentary-quality problem. Commit 6f6e8bd, made later on 15-Dec after the go_efficiency crash, changed `AuditContext.ro` to try mode=ro, then mode=ro&immutable=1, then a copy-on-read snapshot. That shared path now also serves commentary.db, which is likely why commentary is graded PASS in docs/ci-evals for 2026-12-16, 12-17 and 12-18. One gap remains in that fallback: it checks each candidate connection with `SELECT 1`, which never reads the database file. A connection that would fail the way E1 did can still pass that check, so the fallback might never run for this failure mode. Both the remaining gap and the fix that landed are in protected files (`app/ci_agent/auditors/base.py` and `commentary.py`).
- Fix plan: Change no source file; the agent may not edit the protected auditor files. Lock in the 15-Dec fallback for the commentary workflow with a regression test in tests/test_ci_agent_evaluator.py. Build a temporary prod root with data/journal/commentary.db in WAL mode, holding a `commentary_entries` table with a few rows for DAY and a writer connection left open. Monkeypatch `app.ci_agent.auditors.base.sqlite3.connect` so the first plain mode=ro open raises OperationalError('unable to open database file'). Call `app.ci_agent.auditors.commentary.audit(ctx)` directly and also through `evaluator.run_auditors`. Assert three things: the verdict is not ERROR, no finding has key `auditor-crash-commentary`, and `metrics['entries']` equals the number of seeded rows, so the fallback reads real data and invents nothing. Send a separate human-owned request, outside this change, to replace the `SELECT 1` probe in `AuditContext.ro` with a probe that reads the file, such as `SELECT count(*) FROM sqlite_master`. With that, a failure at the first read also falls through to the immutable or copy fallback.
- Test plan: New test: `test_commentary_auditor_survives_ro_open_failure_on_wal_db` in tests/test_ci_agent_evaluator.py. Fail-before check: run it with `app/ci_agent/auditors/base.py` restored from 517f884 (`git show 517f884:app/ci_agent/auditors/base.py`), the version in place when E1 happened. There the monkeypatched mode=ro failure propagates out of `ctx.ro`, the auditor crashes, and `run_auditors` emits `auditor-crash-commentary` with verdict ERROR, so the test fails. Pass-after check: on current dev, which includes 6f6e8bd, the immutable or copy fallback opens the file, the auditor counts the seeded entries, and the test passes. Also run the full tests/test_ci_agent_evaluator.py so the go_efficiency fallback test still passes.
- Target files: `tests/test_ci_agent_evaluator.py`
- Success metric: sessions in which the commentary workflow verdict is ERROR (auditor-crash-commentary finding emitted) (baseline 1, expect down, min sample 5)
- Plan hash: `bbc2252e85e7`

### CI-0066 [P2] /api/strike-heatmap logged 254 slow responses in one session

- Workflow: topology; category: latency
- Seen 5 time(s), first 2026-12-17, last 2026-12-24
- Fingerprint: `35ce552319c605c2`
- Root cause: Every cockpit refresh calls /api/strike-heatmap, and the handler rebuilds the Strike × Expiry grid from scratch. build_strike_heatmap_expiry walks each strike with its own pandas filter, and get_strike_heatmap then queues that work as three separate jobs on the shared thread pool (dashboard read, term-book read, grid build) with no shared result. Overlapping polls each wait for a pool thread, so each one is logged slow. E1 recorded 254 slow responses on this route, above the limit of 200.
- Fix plan: In analytics/strike_heatmap.py, replace the per-strike boolean filters inside build_strike_heatmap_expiry with one groupby on strike and type for call and put OI and one mean of positive finite IV per expiry. Keep per_strike_gex, per_strike_dex, and the book dealer sign (core.SIGN_MODEL, short_call_short_put). Keep the cell formulas: net_gex is -call_gex + put_gex, gross is the sum of absolutes, net_oi is call_oi - put_oi, and nearest-expiry ΔOI stays on the first expiry only. In web_server.get_strike_heatmap, cache a successful payload keyed by exact index_key symbol, mode, metric, band_steps, and window, and single-flight overlapping polls onto one build. Return a hit as a shallow copy on the event loop only when live_fetcher.latest for that same symbol and window still has the same fetched_at, is_degraded, and oi_stale as the cached stamp. When latest() has no book, run the loader; expiry mode with no dashboard stays HTTP 503 and is not cached. A miss runs the dashboard read, the term-book or time-slice load, and the build in one call on a one-thread executor owned by this route, so the poll does not wait on the shared pool. Do not restamp fetched_at. Off-market and a missing in-memory book keep using the loader.
- Test plan: tests/test_strike_heatmap.py::test_strike_heatmap_repeat_poll_builds_once patches live_fetcher.latest to a stable NIFTY book and asserts two identical GETs call build_strike_heatmap_expiry once; flipping that book's is_degraded flag must build again and the payload must say degraded. It fails today because each GET rebuilds. tests/test_strike_heatmap.py::test_expiry_heatmap_thousand_contracts_builds_quickly builds a two-expiry 1000-contract NIFTY book and asserts the build finishes in under 250ms with dealer_sign_model short_call_short_put and lot_size 65. It fails on the current per-strike loop and passes after the vectorized aggregation. Existing sign, ΔOI, and 503 cases in test_api_strike_heatmap_endpoint stay green; reset the new cache at the start of that test.
- Target files: `analytics/strike_heatmap.py`, `tests/test_strike_heatmap.py`, `web_server.py`
- Success metric: slow /api/strike-heatmap responses in one session (baseline 254, expect down, min sample 1)
- Plan hash: `4ae53d608a28`

### CI-0067 [P2] /api/orderflow-insights logged 204 slow responses in one session

- Workflow: topology; category: latency
- Seen 5 time(s), first 2026-12-17, last 2026-12-24
- Fingerprint: `f76cc4cd5a89334a`
- Root cause: The earlier latency fix for this route does not work for the main caller, and E2 shows the problem getting worse after it shipped (E2 count is above E1, and both are above the auditor limit). In `web_server.py`, `get_orderflow_insights` caches results for `_OF_INSIGHTS_TTL_S` and makes concurrent requests share one build. That only helps requests that land inside the TTL window. The browser's `loadCockpit()` in `app/static/js/cockpit.js` calls `/api/orderflow-insights?all_symbols=1&refresh=1` once per cockpit poll, and the poll interval is longer than the TTL. So almost every poll misses the cache and runs a full synchronous rebuild inside the request. In `app/orderflow_insights.py`, `get_insights_payload` with no symbol loops over NIFTY, BANKNIFTY and SENSEX. For each one, `compute_and_persist_insights` loads the whole session's footprint bars and depth slices, recomputes footprint, heatmap and cross insights, then `_replace_session_insights` deletes and re-inserts that symbol's rows under `_WRITE_LOCK` and `_read_persisted` reads them back. Because this work grows with the session, nearly every call crosses the slow threshold in `app/obs/http.py`, and the per-session slow count keeps rising (E1, E2). The single-flight lock only merges stampedes; it does nothing for regular polls spaced further apart than the TTL. I inferred this from reading the code; I have not profiled it.
- Fix plan: Make the HTTP request stop paying for the three-symbol rebuild, using stale-while-revalidate with a hard age limit, all inside `get_orderflow_insights` in `web_server.py`. (1) Keep the current fresh-hit path: an entry younger than `_OF_INSIGHTS_TTL_S` is returned as it is today. (2) Add `_OF_INSIGHTS_MAX_STALE_S`, set just above one cockpit poll interval. If the cached entry is older than the TTL but younger than this limit, return the cached payload right away with `served_from_cache: true`, `stale: true` and `cache_age_s`. Then start one background rebuild through the existing `_OF_INSIGHTS_INFLIGHT` leader logic, using `asyncio.create_task` with `asyncio.to_thread`, only if no rebuild for that key is already running. (3) If there is no entry, or it is older than `_OF_INSIGHTS_MAX_STALE_S`, keep today's synchronous build so the user never gets old data silently. (4) Failed builds still return the existing HTTP 500 error payload and are never cached, so the old payload must not be served past `_OF_INSIGHTS_MAX_STALE_S`. (5) In `refreshOrderflowInsights` in `cockpit.js`, when `data.stale` is true, show the payload's existing `generated_at` (or `cache_age_s`) as an 'as of' label on the insights card so cached data is not shown as live. No change to `app/orderflow_insights.py`, the GEX sign convention, lot sizes or the symbol loop.
- Test plan: Add `test_orderflow_insights_poll_after_ttl_serves_cache_without_sync_rebuild` to `tests/test_web_server_endpoints.py`, alongside `test_orderflow_insights_polls_share_one_build`. Call `web_server._reset_of_insights_cache()`, monkeypatch `app.orderflow_insights.get_insights_payload` with a counter, and monkeypatch `web_server.time.time` with a controllable clock. Step 1: call `get_orderflow_insights(all_symbols=True, refresh=True)` once; expect one build. Step 2: move the clock past `_OF_INSIGHTS_TTL_S` but below `_OF_INSIGHTS_MAX_STALE_S`. Assert the call returns the cached payload with `stale is True` and a `cache_age_s` greater than the TTL. Assert the synchronous build count is still one before the background task is allowed to run; gate the background rebuild with an `Event` in the fake so the order is deterministic. This fails today because a call after the TTL always rebuilds synchronously, so the count reaches two and there is no `stale` field. Step 3 (guards transparency): move the clock past `_OF_INSIGHTS_MAX_STALE_S` and assert a synchronous rebuild happens with no `stale` flag. Step 4: when the fake raises, assert the response is a 500 and the old payload is not served past the max age. The existing `test_orderflow_insights_polls_share_one_build` and `tests/test_orderflow_insights.py` must keep passing.
- Target files: `app/static/js/cockpit.js`, `tests/test_web_server_endpoints.py`, `web_server.py`
- Success metric: count of slow responses logged for route /api/orderflow-insights per session (topology auditor HTTP slow-route count) (baseline 233, expect down, min sample 2)
- Plan hash: `bfc1ef999cbf`

### CI-0071 [P2] SENSEX expiry-day tick capture is partial (18 ticks, 15:29-15:29)

- Workflow: gamma_blast; category: completeness
- Seen 1 time(s), first 2026-12-24, last 2026-12-24
- Fingerprint: `3e627772d833adac`
- Root cause: E1 shows the SENSEX expiry-day archive on 2026-12-24 has only 18 rows, and the first and last rows are both stamped 15:29. A 0-DTE anchor plus its two walls should produce a continuous tape from the 13:00 freeze to the F&O close, so tick capture was effectively absent for the whole blast window. E1 cannot tell us which of two things happened: the driver started late, or it was subscribed and archived nothing until 15:29. The run log `data/journal/blast_ticks_run.log` and the log `blast_ticks_logs/blast-2026-12-24.log` are not in this checkout, so neither has been confirmed. The code does contain a fail-silent path that matches E1. In `BlastTickCollector.run`, once `connect()` succeeds, `status.connected` is set True and `status.error` is cleared. If the socket then stays open but delivers no Full (code 4/8) packets for our security_ids, the loop only hits `WebSocketTimeoutException` and runs `_flush()` forever. Some ways that can happen: a BSE_FNO subscription the server dropped without telling us, packets with `ltp` None, or every packet carrying a different security_id. Nothing reconnects, nothing raises an error, and the driver heartbeat prints 'live · 0 ticks', so stale or absent data is shown as live. This breaks the 'fail loud, not silent' invariant. Two side effects follow. The write-lock is only refreshed on a flush that writes rows, so it also goes stale during the silence. The per-minute `blast_ticks.count` event reports the same unchanged count with no warning.
- Fix plan: Add a no-tick watchdog in `app/blast_ticks.py` and change nothing else. (1) Add the module constant `_STALL_S = 120.0`. (2) Inside the receive loop, keep `last_rx = time.monotonic()`. Reset it when the connection opens and on every archived tick, meaning a tick that passes the code/ltp filter and maps to a subscribed contract. (3) When the socket times out, the market is open (`config.is_market_open()`), and `time.monotonic() - last_rx >= _STALL_S`: set `status.error = 'stalled: no ticks for Ns on a connected socket'`, set `status.connected = False`, and emit `blast_ticks.stalled` at level WARNING with the symbol, the subscribed security_ids, and `n_ticks`. Throttle the event the same way as `_FAIL_THROTTLE_S`. Then break out so the existing reconnect and backoff path resubscribes. Treat a stall as a fast drop, so repeated stalls back off through the existing (2, 5, 12, 30) s ladder instead of hammering Dhan. (4) Have `Status` expose `stalled: bool`, so the driver heartbeat in `scripts/run_blast_ticks.py` prints the error text instead of 'live'. It already prints `s.error` when `connected` is False, so no driver change is needed. Sign model, lot sizes, expiry selection and the anchor/roll logic are untouched. No execution path is added.
- Test plan: In `tests/test_blast_ticks.py`, add `test_connected_socket_with_no_ticks_is_flagged_stalled_and_resubscribes`. Monkeypatch `app.blast_ticks.connect` with a fake that counts calls. Its first socket raises `websocket.WebSocketTimeoutException` on every `recv_data()`. Its second socket returns one valid Full packet for a subscribed security_id and then stays quiet. Monkeypatch `config.is_market_open` to return True. Point `RAW_DIR` at `tmp_path`. Shrink `_STALL_S` to a tiny value via monkeypatch, or patch `time.monotonic` with a controllable clock. Capture `app.obs.event` calls. Run the collector on a thread for a bounded time, then stop it. Assert: (a) a `blast_ticks.stalled` event was emitted with `level='WARNING'`; (b) `connect` was called at least twice, meaning it resubscribed; (c) while the first socket was silent, `status.connected` was observed False or `status.error` started with 'stalled' (never connected=True with error None); (d) the CSV contains the tick from the second socket. Before the fix, the first socket loops on timeouts forever: no stalled event, `connect` is called once, and the status stays connected=True with error None, so the test fails. After the fix, it passes. Also add a negative test. If ticks keep arriving more often than `_STALL_S`, no stalled event is emitted and `connect` is called exactly once, which guards against reconnect churn.
- Target files: `app/blast_ticks.py`, `tests/test_blast_ticks.py`
- Success metric: SENSEX expiry-day blast tick rows in blast_ticks/SENSEX/<date>.csv (gamma_blast auditor 'ticks') (baseline 18, expect up, min sample 2)
- Plan hash: `a36d1845ba4f`

### CI-0017 [P3] BANKNIFTY tape carries 1 rows flagged stale

- Workflow: market_data; category: data-quality
- Seen 4 time(s), first 2026-11-30, last 2026-12-04
- Fingerprint: `aa6907e4c79ac70d`
- Root cause: E1 shows one stale row on the BANKNIFTY tape. The session has 46 of 76 expected rows, and the largest gap between rows is 17 minutes. In scripts/log_timeseries.py, capture_once() sets row['stale'] from three sources: OI staleness, a degraded chain, and the spot-vs-parity check in annotate_spot_check(). It then writes the row and returns a log line. That line does not say the row is stale or why. _note_capture() emits the same 'timeseries.appended' event for a stale row as for a clean one. The only visible tag is '[published book]', which does not mean stale. So the flag lands in the CSV, but the operator and obs stream get no warning and no cause (stale chain, degraded feed, or stuck spot). The cause of this particular row cannot be determined from E1 alone. The flag itself is correct and should not be suppressed. The problem is that it is silent at capture time, and that silence is the defect I can fix from this file. The 17-minute gap and the 46/76 row count are a separate coverage problem. E1 does not show that they are related to the stale row.
- Fix plan: In capture_once() in scripts/log_timeseries.py, when row['stale'] is truthy, add a '  [STALE: <reasons>]' tag to the returned log line. Build the reasons from what the function already has in hand: the spot_stale flag on strike_rows[0], getattr(data, 'is_degraded', False), getattr(levels, 'oi_stale', False), and from_published. In _note_capture(), when the message contains '[STALE', emit a WARNING 'timeseries.stale' event with ok=False and workflow='timeseries', next to the existing event. Keep writing the row with stale=1 exactly as now. Do not drop, repair, or relabel it, and do not change the GEX convention or any lot size.
- Test plan: Add tests/test_log_timeseries_stale_visibility.py. It monkeypatches published_book/load_dashboard to return a fake bundle with a symbol of BANKNIFTY, is_degraded=True and a minimal levels object. It stubs the app.timeseries writers so they write to tmp_path. (1) Call capture_once() and assert the returned line contains '[STALE' and 'degraded'. This fails before the fix because no tag exists. (2) Repeat with strike rows whose spot_stale=1 and assert the reason is 'spot'. (3) Repeat with a clean bundle and assert there is no '[STALE' tag. (4) Capture app.obs.event calls, call _note_capture() with a '[STALE' message, and assert a WARNING 'timeseries.stale' event with ok=False is emitted. Assert that a clean message emits none. (5) Assert the written row still has stale=True, so the flag is not lost or hidden. Use BANKNIFTY and SENSEX fixtures, with exact symbol equality and no substring checks.
- Target files: `scripts/log_timeseries.py`
- Success metric: stale_rows per BANKNIFTY session in the session evaluation, with each stale row also carrying a logged cause (the 'timeseries.stale' event) (baseline 1, expect down, min sample 5)
- Plan hash: `e1161bb01322`

### CI-0018 [P3] SENSEX tape carries 1 rows flagged stale

- Workflow: market_data; category: data-quality
- Seen 7 time(s), first 2026-11-30, last 2026-12-14
- Fingerprint: `1e5529fb58663605`
- Root cause: E1 shows 1 stale row out of 45 captured on SENSEX. The flag itself is correct. It comes from build_row, where stale is oi_stale or is_degraded, and from the strike-level spot_stale check that capture_once ORs into row['stale']. The problem is that the capture path never says why the row is stale. The log line printed by capture_once, the 'timeseries.appended' event from _note_capture, and the published-book fallback all carry the same text for a stale row as for a clean one. The only trace is the stale CSV column. So the cause of the one stale row (OI staleness, degraded chain, stuck chain spot, or a reused published pickle up to 180s old) cannot be told from the evidence. E1 gives no reason and no per-row detail. E1 also shows a coverage gap: 45 rows against 76 expected, a max gap of 14 min, and a last row at 15:27. That gap is a separate issue and is not explained by the stale flag. This item is a visibility defect in the capture path, not wrong data. Stale data is already flagged in the CSV, but it is not announced loudly or attributed to a cause when it is captured.
- Fix plan: Change only scripts/log_timeseries.py, and leave the flag logic untouched. Do not suppress, drop, or relabel any stale row. In capture_once, work out the reasons for a stale row from existing fields: levels.oi_stale, data.is_degraded, strike_rows[0].get('spot_stale'), and from_published. Then (1) add a visible 'STALE(<reasons>)' tag to the returned log line, in the same place as the existing published_tag, so a stale row is never printed like a live one. (2) Have _note_capture emit a WARNING 'timeseries.stale' event with the symbol and the reason list when the returned row or line is stale. Keep the 'skipped' and 'appended' events as they are. Reasons are plain strings, with no substring matching on symbol names. No change to the lot sizes, the GEX sign model, or the CSV schema.
- Test plan: Add a regression test, for example tests/test_log_timeseries_stale.py. Monkeypatch published_book and load_dashboard to return a fake dashboard bundle with levels.oi_stale=True. Do the same for is_degraded=True, and for a strike snapshot that trips spot_stale. Monkeypatch append_if_due, append_strike_rows and the obs event sink. Call capture_once and _note_capture. Assert that the returned line contains 'STALE' with the matching reason, and that a 'timeseries.stale' WARNING event is emitted with that reason. Add a control case with a clean bundle: the line has no 'STALE' and no stale event is emitted. Before the fix the stale case fails, because the line carries no tag and no event is emitted. After the fix all cases pass. Also assert that the stale CSV column value is unchanged from today, so the flag is not weakened.
- Target files: `scripts/log_timeseries.py`
- Success metric: stale_rows per SENSEX session, as in the E1 tape evaluation; the fix adds attribution, so a drop depends on the next fix targeting the attributed reason (baseline 1, expect down, min sample 5)
- Plan hash: `1d54986df7fc`

## DEFERRED

### CI-0001 [P2] Spot was held on 7.04% of chain publishes

- Workflow: topology; category: data-quality
- Seen 2 time(s), first 2026-11-26, last 2026-12-14
- Fingerprint: `7c6931d3aa14ccf6`

### CI-0005 [P2] /api/cockpit-data logged 536 slow responses in one session

- Workflow: topology; category: latency
- Seen 11 time(s), first 2026-11-26, last 2026-12-24
- Fingerprint: `ed5b41d44d1b751f`

## VERIFIED

### CI-0006 [P1] NIFTY tape has 34 of ~76 rows (last 13:02)

- Workflow: market_data; category: completeness
- Seen 2 time(s), first 2026-11-26, last 2026-12-02
- Fingerprint: `36de2d8f7b5ffc8a`
- Root cause: On 2 Dec the 5-minute fire wrote the tape row from the published book, then held .log_timeseries_ALL.lock while maybe_backfill_oi fetched a full-day 1-min option matrix. The prod timeseries log shows that pull taking 6-8 minutes per index (+bf13 to +bf18), and the next fires logging 'already running'. Each index kept 33 of ~76 rows, with gaps of 15-25 minutes, and the last rows still reached the close. This is not the 26 Nov blast-lock hold.
- Fix plan: In scripts/log_timeseries.py, the --once fire writes the three tape rows with defer_followup=True, then _finish_once_followup releases the fire lock before _oi_and_futures_followup. A separate non-blocking follow-up lock keeps two matrix pulls from stacking. The expiry blast path still releases the fire lock and does not wait on the backfill. Loop mode is unchanged. Historical rows are not backfilled.
- Test plan: tests/test_timeseries.py::test_deferred_capture_writes_the_row_without_the_oi_matrix asserts capture_once(defer_followup=True) does not call maybe_backfill_oi. tests/test_timeseries.py::test_once_fire_drops_the_lock_before_oi_backfill runs main --once and takes the fire lock again from inside the follow-up; it fails if the backfill runs while the lock is held.
- Target files: `scripts/log_timeseries.py`, `tests/test_timeseries.py`
- Success metric: missing NIFTY tape rows versus ~76 (baseline 43, expect down, min sample 1)
- Plan hash: `d060e4535b12`
- Approved by admin at 2026-12-02T21:50:26+05:30 (fixer manual/dev-session)
- Promoted as v5.3.191 at 2026-12-02T22:47:54+05:30

### CI-0007 [P1] BANKNIFTY tape has 33 of ~76 rows (last 13:03)

- Workflow: market_data; category: completeness
- Seen 2 time(s), first 2026-11-26, last 2026-12-02
- Fingerprint: `d7aca58c538b4838`
- Root cause: On 2 Dec the 5-minute fire wrote the tape row from the published book, then held .log_timeseries_ALL.lock while maybe_backfill_oi fetched a full-day 1-min option matrix. The prod timeseries log shows that pull taking 6-8 minutes per index (+bf13 to +bf18), and the next fires logging 'already running'. Each index kept 33 of ~76 rows, with gaps of 15-25 minutes, and the last rows still reached the close. This is not the 26 Nov blast-lock hold.
- Fix plan: In scripts/log_timeseries.py, the --once fire writes the three tape rows with defer_followup=True, then _finish_once_followup releases the fire lock before _oi_and_futures_followup. A separate non-blocking follow-up lock keeps two matrix pulls from stacking. The expiry blast path still releases the fire lock and does not wait on the backfill. Loop mode is unchanged. Historical rows are not backfilled.
- Test plan: tests/test_timeseries.py::test_deferred_capture_writes_the_row_without_the_oi_matrix asserts capture_once(defer_followup=True) does not call maybe_backfill_oi. tests/test_timeseries.py::test_once_fire_drops_the_lock_before_oi_backfill runs main --once and takes the fire lock again from inside the follow-up; it fails if the backfill runs while the lock is held.
- Target files: `scripts/log_timeseries.py`, `tests/test_timeseries.py`
- Success metric: missing BANKNIFTY tape rows versus ~76 (baseline 43, expect down, min sample 1)
- Plan hash: `8b48cd57a224`
- Approved by admin at 2026-12-02T21:50:26+05:30 (fixer manual/dev-session)
- Promoted as v5.3.191 at 2026-12-02T22:47:54+05:30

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

### CI-0043 [P1] BANKNIFTY is serving a last-known-good book

- Workflow: market_data; category: live-DATA_TRUTH
- Seen 1 time(s), first 2026-12-10, last 2026-12-10
- Fingerprint: `ee7021b5534154c8`
- Root cause: E1 is a real brief BANKNIFTY LKGS publish at 15:36:06 IST, not a false monitor tick. Prod ingest hit the 8s low-priority Dhan chain gate cap (DhanChainYield gate_wait_cap_9.3s), then load_dashboard treated that soft skip like a feed miss: _owner_published_book returned None on the owner self-yield path, so the except fell through to lkgs.get_degraded_snapshot + derivative freeze and republished the prior ~36s book as degraded (circuit stayed CLOSED). Fail-loud readiness/monitor behaved correctly on that tagged book; the defect is Yield fallthrough marking an intentional soft skip as DATA_TRUTH LKGS.
- Fix plan: In app/data_access.py load_dashboard Yield branch only: after _owner_published_book misses, serve the local prior book (LKGS get or data/journal/latest_snap_{SYMBOL}.pkl) when age <= _OWNER_BOOK_MAX_AGE_S, returning it pristine (is_degraded false, no apply_derivative_freeze, breaker untouched). If no fresh prior book exists, keep today's degraded/disk/raise path. Do not scrape NSE on Yield, do not raise the 8s cap, do not retry like SENSEX CI-0036, exact-symbol paths only.
- Test plan: Extend tests/test_session_start_contract.py next to test_yield_serves_owner_book_without_tripping_the_breaker: monkeypatch chain submit to raise DhanChainYield('gate_wait_cap_9.3s'), _owner_published_book to None, seed a fresh non-degraded BANKNIFTY prior book in LKGS/local pickle within 120s; assert load_dashboard returns is_degraded is False, breaker failures unchanged, and get_degraded_snapshot/freeze are not applied. Assert a hard non-Yield TimeoutError still returns degraded LKGS. Test must FAIL before the pristine Yield fallback and PASS after. Keep exact symbol BANKNIFTY (no substring checks).
- Target files: `app/data_access.py`, `tests/test_session_start_contract.py`
- Success metric: BANKNIFTY LIVE|readiness.lkgs-degraded tick_count per session (baseline 1, expect down, min sample 1)
- Plan hash: `8f14a2c7d6e8`
- Approved by admin at 2026-12-10T23:45:55+05:30 (fixer manual/dev-session)
- Promoted as v5.3.223 at 2026-12-11T00:03:39+05:30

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

### CI-0026 [P2] sentinel.feed.live logged 79 errors: Failed to sync live session bars for NIFTY-FUT: Sentinel write refused (connect): COCKPIT_

- Workflow: log_errors; category: errors
- Seen 1 time(s), first 2026-12-01, last 2026-12-01
- Fingerprint: `60c37c336c106d72`
- Root cause: The read-only serve process received NIFTY futures ticks and called sync_live_session. The write guard refused every attempt and logged an error about once a minute.
- Fix plan: Serve no longer opens the Dhan socket or writes the sentinel tape. sync_live_session, on_tick, and the reseed route return without an error when this process is read-only.
- Test plan: tests/test_sentinel.py::test_read_only_process_does_not_sync_or_accept_ticks and tests/test_snap_mirror_and_token_heal.py::test_request_reconnect_on_serve_does_not_open_a_socket. With COCKPIT_INGEST_EXTERNAL=1, sync returns False without a broker fetch and request_reconnect does not start the socket.
- Target files: `app/ws_spot_feed.py`, `sentinel/feed/live.py`, `web_server.py`
- Success metric: NIFTY sentinel write-refused error lines per session (baseline 79, expect down, min sample 1)
- Plan hash: `923a48936881`
- Approved by admin at 2026-12-02T00:40:02+05:30 (fixer manual/dev-session)
- Promoted as v5.3.178 at 2026-12-02T00:40:02+05:30

### CI-0027 [P2] sentinel.feed.live logged 79 errors: Failed to sync live session bars for SENSEX-FUT: Sentinel write refused (connect): COCKPIT

- Workflow: log_errors; category: errors
- Seen 1 time(s), first 2026-12-01, last 2026-12-01
- Fingerprint: `a499fdc146f879dc`
- Root cause: The read-only serve process received SENSEX futures ticks and called sync_live_session. The write guard refused every attempt and logged an error about once a minute.
- Fix plan: Serve no longer opens the Dhan socket or writes the sentinel tape. sync_live_session, on_tick, and the reseed route return without an error when this process is read-only.
- Test plan: tests/test_sentinel.py::test_read_only_process_does_not_sync_or_accept_ticks and tests/test_snap_mirror_and_token_heal.py::test_request_reconnect_on_serve_does_not_open_a_socket. With COCKPIT_INGEST_EXTERNAL=1, sync returns False without a broker fetch and request_reconnect does not start the socket.
- Target files: `app/ws_spot_feed.py`, `sentinel/feed/live.py`, `web_server.py`
- Success metric: SENSEX sentinel write-refused error lines per session (baseline 79, expect down, min sample 1)
- Plan hash: `a2ce2cbec5f5`
- Approved by admin at 2026-12-02T00:40:02+05:30 (fixer manual/dev-session)
- Promoted as v5.3.178 at 2026-12-02T00:40:02+05:30

### CI-0028 [P2] sentinel.feed.live logged 78 errors: Failed to sync live session bars for BANKNIFTY-FUT: Sentinel write refused (connect): COCK

- Workflow: log_errors; category: errors
- Seen 1 time(s), first 2026-12-01, last 2026-12-01
- Fingerprint: `acc8cdc5454c1a77`
- Root cause: The read-only serve process received BANKNIFTY futures ticks and called sync_live_session. The write guard refused every attempt and logged an error about once a minute.
- Fix plan: Serve no longer opens the Dhan socket or writes the sentinel tape. sync_live_session, on_tick, and the reseed route return without an error when this process is read-only.
- Test plan: tests/test_sentinel.py::test_read_only_process_does_not_sync_or_accept_ticks and tests/test_snap_mirror_and_token_heal.py::test_request_reconnect_on_serve_does_not_open_a_socket. With COCKPIT_INGEST_EXTERNAL=1, sync returns False without a broker fetch and request_reconnect does not start the socket.
- Target files: `app/ws_spot_feed.py`, `sentinel/feed/live.py`, `web_server.py`
- Success metric: BANKNIFTY sentinel write-refused error lines per session (baseline 78, expect down, min sample 1)
- Plan hash: `c24dfb3a0e1f`
- Approved by admin at 2026-12-02T00:40:02+05:30 (fixer manual/dev-session)
- Promoted as v5.3.178 at 2026-12-02T00:40:02+05:30

### CI-0037 [P2] 1 duplicate paper entries in the same second

- Workflow: go_paper; category: data-truth
- Seen 1 time(s), first 2026-12-07, last 2026-12-07
- Fingerprint: `b6b66ef11febceb0`
- Root cause: The 7 Dec pair is pt_20261207_130000_4CA5, a Bank Nifty 63900 put closed SPOT_INVAL, and pt_20261207_130000_8B7B, a 63800 call closed TARGET. Both are STRIKE_SR at 13:00:00. The auditor keyed only symbol, strategy, and the entry second, so two different legs counted as one duplicate.
- Fix plan: In app/ci_agent/auditors/go_paper.py, include the leg identity (action, type, strike) in the same-second key. Rows that share a second but not the legs are not duplicates. Identical legs in the same second still are. Do not block a call and a put from opening together.
- Test plan: tests/test_ci_agent_evaluator.py::test_go_paper_same_second_counts_the_leg_not_just_the_clock uses the 63900 put and 63800 call and expects same_second_duplicates 0. test_go_paper_same_second_same_leg_is_a_duplicate expects 1.
- Target files: `app/ci_agent/auditors/go_paper.py`, `tests/test_ci_agent_evaluator.py`
- Success metric: same-second paper rows counted as duplicates when the legs differ (baseline 1, expect down, min sample 1)
- Plan hash: `e3d68af32d4c`
- Approved by admin at 2026-12-07T21:12:14+05:30 (fixer manual/dev-session)
- Promoted as v5.3.208 at 2026-12-07T21:22:47+05:30
