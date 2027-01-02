# Improvement backlog

Generated from `~/.cubera/ci_agent.db`. Do not edit by hand.
Two human gates apply to every item: approval to implement, then a manual `scripts/promote.sh`.

Status counts: REGRESSION 22, PLANNED 16, DEFERRED 28, VERIFIED 19

## REGRESSION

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

### CI-0006 [P1] NIFTY tape has 34 of ~76 rows (last 13:02)

- Workflow: market_data; category: completeness
- Seen 3 time(s), first 2026-11-26, last 2026-12-30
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
- Seen 3 time(s), first 2026-11-26, last 2026-12-30
- Fingerprint: `d7aca58c538b4838`
- Root cause: On 2 Dec the 5-minute fire wrote the tape row from the published book, then held .log_timeseries_ALL.lock while maybe_backfill_oi fetched a full-day 1-min option matrix. The prod timeseries log shows that pull taking 6-8 minutes per index (+bf13 to +bf18), and the next fires logging 'already running'. Each index kept 33 of ~76 rows, with gaps of 15-25 minutes, and the last rows still reached the close. This is not the 26 Nov blast-lock hold.
- Fix plan: In scripts/log_timeseries.py, the --once fire writes the three tape rows with defer_followup=True, then _finish_once_followup releases the fire lock before _oi_and_futures_followup. A separate non-blocking follow-up lock keeps two matrix pulls from stacking. The expiry blast path still releases the fire lock and does not wait on the backfill. Loop mode is unchanged. Historical rows are not backfilled.
- Test plan: tests/test_timeseries.py::test_deferred_capture_writes_the_row_without_the_oi_matrix asserts capture_once(defer_followup=True) does not call maybe_backfill_oi. tests/test_timeseries.py::test_once_fire_drops_the_lock_before_oi_backfill runs main --once and takes the fire lock again from inside the follow-up; it fails if the backfill runs while the lock is held.
- Target files: `scripts/log_timeseries.py`, `tests/test_timeseries.py`
- Success metric: missing BANKNIFTY tape rows versus ~76 (baseline 43, expect down, min sample 1)
- Plan hash: `8b48cd57a224`
- Approved by admin at 2026-12-02T21:50:26+05:30 (fixer manual/dev-session)
- Promoted as v5.3.191 at 2026-12-02T22:47:54+05:30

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
- Seen 4 time(s), first 2026-12-01, last 2026-12-30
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
- Seen 5 time(s), first 2026-12-03, last 2026-12-28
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
- Seen 3 time(s), first 2026-12-10, last 2026-12-28
- Fingerprint: `e682a9f118fa57f0`
- Root cause: E1 is the session monitor seeing NIFTY briefly published as LIVE|readiness.lkgs-degraded (1 tick, then RESOLVED). In the live path, a Dhan /optionchain gate wait past the 8s cap raises DhanChainYield(gate_wait_cap_…); load_dashboard then falls through to LKGS get_degraded_snapshot when no fresh owner-published book is returned, and live_fetcher publishes that frozen copy. The loop/_persist_pickle also restamps fetched to wall-clock now, so probe age_s can look nearly live (E1 age_s) while the book content is last-known-good. Fail-loud tags mostly work; the defect is turning a brief owner gate yield into a DATA_TRUTH degraded publish instead of keeping the prior fresh live book.
- Fix plan: Smallest change: in app/live_fetcher.py _loop (owner ingest), when load_dashboard returns is_degraded from a gate-yield/LKGS path and _STORE already holds a non-degraded book for that exact symbol whose fetched age is under CHAIN_STALE_S, keep the prior book—do not overwrite _STORE, do not write snap_meta degraded=true, do not restamp fetched. Emit a non-ok chain event for the yield. Only publish LKGS-degraded when there is no fresh prior live book. Optionally align app/data_access.py so owner DhanChainYield prefers the local prior publish before get_degraded_snapshot. Do not raise the gate limit, do not NSE-fallback on yield/429, do not change lot sizes or the GEX sign model.
- Test plan: Add a regression (e.g. tests/test_live_fetcher_gate_yield.py or extend tests/test_session_start_contract.py) that seeds a fresh non-degraded NIFTY publish in the fetcher store, monkeypatches load_dashboard/dhan fetch to return/raise the gate_wait_cap yield→LKGS degraded path, runs one owner cycle, and asserts store/snap_meta stay degraded=false with fetched equal to the prior content time (not restamped to now). This fails today because the degraded LKGS copy is published and fetched is restamped. Second case: empty or older-than-CHAIN_STALE_S prior book still publishes is_degraded=True (fail loud). Existing tests test_chain_gate_yields_instead_of_waiting_past_the_cap and test_yield_serves_owner_book_without_tripping_the_breaker must stay green. Use exact symbol equality for NIFTY (never substring).
- Target files: `app/data_access.py`, `app/live_fetcher.py`, `tests/test_session_start_contract.py`
- Success metric: NIFTY LIVE|readiness.lkgs-degraded tick_count per session (baseline 1, expect down, min sample 1)
- Plan hash: `508710fb012d`
- Approved by admin at 2026-12-10T23:45:55+05:30 (fixer manual/dev-session)
- Promoted as v5.3.223 at 2026-12-11T00:03:39+05:30

### CI-0043 [P1] BANKNIFTY is serving a last-known-good book

- Workflow: market_data; category: live-DATA_TRUTH
- Seen 2 time(s), first 2026-12-10, last 2026-12-28
- Fingerprint: `ee7021b5534154c8`
- Root cause: E1 is a real brief BANKNIFTY LKGS publish at 15:36:06 IST, not a false monitor tick. Prod ingest hit the 8s low-priority Dhan chain gate cap (DhanChainYield gate_wait_cap_9.3s), then load_dashboard treated that soft skip like a feed miss: _owner_published_book returned None on the owner self-yield path, so the except fell through to lkgs.get_degraded_snapshot + derivative freeze and republished the prior ~36s book as degraded (circuit stayed CLOSED). Fail-loud readiness/monitor behaved correctly on that tagged book; the defect is Yield fallthrough marking an intentional soft skip as DATA_TRUTH LKGS.
- Fix plan: In app/data_access.py load_dashboard Yield branch only: after _owner_published_book misses, serve the local prior book (LKGS get or data/journal/latest_snap_{SYMBOL}.pkl) when age <= _OWNER_BOOK_MAX_AGE_S, returning it pristine (is_degraded false, no apply_derivative_freeze, breaker untouched). If no fresh prior book exists, keep today's degraded/disk/raise path. Do not scrape NSE on Yield, do not raise the 8s cap, do not retry like SENSEX CI-0036, exact-symbol paths only.
- Test plan: Extend tests/test_session_start_contract.py next to test_yield_serves_owner_book_without_tripping_the_breaker: monkeypatch chain submit to raise DhanChainYield('gate_wait_cap_9.3s'), _owner_published_book to None, seed a fresh non-degraded BANKNIFTY prior book in LKGS/local pickle within 120s; assert load_dashboard returns is_degraded is False, breaker failures unchanged, and get_degraded_snapshot/freeze are not applied. Assert a hard non-Yield TimeoutError still returns degraded LKGS. Test must FAIL before the pristine Yield fallback and PASS after. Keep exact symbol BANKNIFTY (no substring checks).
- Target files: `app/data_access.py`, `tests/test_session_start_contract.py`
- Success metric: BANKNIFTY LIVE|readiness.lkgs-degraded tick_count per session (baseline 1, expect down, min sample 1)
- Plan hash: `8f14a2c7d6e8`
- Approved by admin at 2026-12-10T23:45:55+05:30 (fixer manual/dev-session)
- Promoted as v5.3.223 at 2026-12-11T00:03:39+05:30

### CI-0044 [P1] BANKNIFTY spot is older than 45s

- Workflow: market_data; category: live-RELIABILITY
- Seen 5 time(s), first 2026-12-11, last 2026-12-28
- Fingerprint: `389330a325f72932`
- Root cause: 24-Dec: NIFTY, BANKNIFTY and SENSEX cash 1m bars all stopped at 12:39 (205 of 376) while the FUT tapes ran to 15:30. The socket frame-silence watchdog counts any frame, so FNO traffic kept it quiet. A second defect kept the spot looking live: a FUT-only tick bumped ws_at, so the REST index poll gated on 10s of WS quiet never ran. Readiness aged the frozen SQLite print (source=sqlite, age thousands of seconds) from 12:42 to the close.
- Fix plan: v5.3.256 (already on prod) reconnects after 45s of IDX_I silence in session. This change adds the missing half: push_ws_tick bumps ws_at, at, source and the SQLite snapshot only on an index tick. A FUT tick updates fut and fut_at only, so the 10s REST fallback can run. futures_buildup freshness also reads fut_at. IDX silence reconnects wait 300s after the previous one, because each reconnect drops the FUT ticks the Sentinel bars on.
- Test plan: tests/test_spot_source.py::test_fut_only_tick_does_not_mask_a_silent_index fails on the parent (a FUT tick advanced ws_at from 60s ago to now) and passes after. tests/test_ws_frame_silence.py::test_idx_silence_waits_out_the_cooldown_after_a_reconnect hand-checks 45s after a reconnect does not trip and 300s does. Live check is the next session.
- Target files: `app/futures_buildup.py`, `app/spot_ticker.py`, `app/ws_spot_feed.py`, `tests/test_spot_source.py`, `tests/test_ws_frame_silence.py`
- Success metric: LIVE|readiness.spot-stale|BANKNIFTY monitor ticks in one session (baseline 41, expect down, min sample 1)
- Plan hash: `166e11348890`
- Approved by admin at 2026-12-26T00:45:23+05:30 (fixer manual/dev-session)
- Promoted as v5.3.258 at 2026-12-26T00:51:08+05:30

### CI-0045 [P1] SENSEX spot is older than 45s

- Workflow: market_data; category: live-RELIABILITY
- Seen 6 time(s), first 2026-12-11, last 2026-12-28
- Fingerprint: `2d3114da4a8cf5c7`
- Root cause: 24-Dec: NIFTY, BANKNIFTY and SENSEX cash 1m bars all stopped at 12:39 (205 of 376) while the FUT tapes ran to 15:30. The socket frame-silence watchdog counts any frame, so FNO traffic kept it quiet. A second defect kept the spot looking live: a FUT-only tick bumped ws_at, so the REST index poll gated on 10s of WS quiet never ran. Readiness aged the frozen SQLite print (source=sqlite, age thousands of seconds) from 12:42 to the close.
- Fix plan: v5.3.256 (already on prod) reconnects after 45s of IDX_I silence in session. This change adds the missing half: push_ws_tick bumps ws_at, at, source and the SQLite snapshot only on an index tick. A FUT tick updates fut and fut_at only, so the 10s REST fallback can run. futures_buildup freshness also reads fut_at. IDX silence reconnects wait 300s after the previous one, because each reconnect drops the FUT ticks the Sentinel bars on.
- Test plan: tests/test_spot_source.py::test_fut_only_tick_does_not_mask_a_silent_index fails on the parent (a FUT tick advanced ws_at from 60s ago to now) and passes after. tests/test_ws_frame_silence.py::test_idx_silence_waits_out_the_cooldown_after_a_reconnect hand-checks 45s after a reconnect does not trip and 300s does. Live check is the next session.
- Target files: `app/futures_buildup.py`, `app/spot_ticker.py`, `app/ws_spot_feed.py`, `tests/test_spot_source.py`, `tests/test_ws_frame_silence.py`
- Success metric: LIVE|readiness.spot-stale|SENSEX monitor ticks in one session (baseline 30, expect down, min sample 1)
- Plan hash: `c12672332520`
- Approved by admin at 2026-12-26T00:45:23+05:30 (fixer manual/dev-session)
- Promoted as v5.3.258 at 2026-12-26T00:51:08+05:30

### CI-0046 [P1] NIFTY spot is older than 45s

- Workflow: market_data; category: live-RELIABILITY
- Seen 5 time(s), first 2026-12-11, last 2026-12-28
- Fingerprint: `cd462bfffe42a81c`
- Root cause: 24-Dec: NIFTY, BANKNIFTY and SENSEX cash 1m bars all stopped at 12:39 (205 of 376) while the FUT tapes ran to 15:30. The socket frame-silence watchdog counts any frame, so FNO traffic kept it quiet. A second defect kept the spot looking live: a FUT-only tick bumped ws_at, so the REST index poll gated on 10s of WS quiet never ran. Readiness aged the frozen SQLite print (source=sqlite, age thousands of seconds) from 12:42 to the close.
- Fix plan: v5.3.256 (already on prod) reconnects after 45s of IDX_I silence in session. This change adds the missing half: push_ws_tick bumps ws_at, at, source and the SQLite snapshot only on an index tick. A FUT tick updates fut and fut_at only, so the 10s REST fallback can run. futures_buildup freshness also reads fut_at. IDX silence reconnects wait 300s after the previous one, because each reconnect drops the FUT ticks the Sentinel bars on.
- Test plan: tests/test_spot_source.py::test_fut_only_tick_does_not_mask_a_silent_index fails on the parent (a FUT tick advanced ws_at from 60s ago to now) and passes after. tests/test_ws_frame_silence.py::test_idx_silence_waits_out_the_cooldown_after_a_reconnect hand-checks 45s after a reconnect does not trip and 300s does. Live check is the next session.
- Target files: `app/futures_buildup.py`, `app/spot_ticker.py`, `app/ws_spot_feed.py`, `tests/test_spot_source.py`, `tests/test_ws_frame_silence.py`
- Success metric: LIVE|readiness.spot-stale|NIFTY monitor ticks in one session (baseline 30, expect down, min sample 1)
- Plan hash: `1295a76b437f`
- Approved by admin at 2026-12-26T00:45:23+05:30 (fixer manual/dev-session)
- Promoted as v5.3.258 at 2026-12-26T00:51:08+05:30

### CI-0010 [P2] The Sentinel stream went silent and was resynced 20 times

- Workflow: order_flow; category: reliability
- Seen 20 time(s), first 2026-11-26, last 2027-01-01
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
- Seen 20 time(s), first 2026-11-30, last 2027-01-01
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
- Seen 17 time(s), first 2026-12-01, last 2027-01-01
- Fingerprint: `d8bed0f1710f3203`
- Root cause: on_tick held the non-reentrant feed lock and called _schedule_gap_resync, which takes the same lock. A completed bar whose tip was at least 3 minutes behind froze the ingest thread with no error, so the 1m tape stopped.
- Fix plan: on_tick records that a resync is needed and calls _schedule_gap_resync only after the lock block exits. The lock stays a plain Lock.
- Test plan: tests/test_sentinel_live_gap_resync_lock.py sends a 14:08 Nifty tick against a 14:04 bar and asserts the resync runs once with the lock free.
- Target files: `sentinel/feed/live.py`
- Success metric: sessions where the sentinel 1m tape stops before the close (baseline 1, expect down, min sample 1)
- Plan hash: `ed21d31a4826`
- Approved by admin at 2026-12-02T00:40:02+05:30 (fixer manual/dev-session)
- Promoted as v5.3.183 at 2026-12-02T00:40:02+05:30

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

### CI-0083 [P0] Dhan token is expired or inside the 2 hour floor

- Workflow: topology; category: live-RELIABILITY
- Seen 1 time(s), first 2026-12-28, last 2026-12-28
- Fingerprint: `5e316dc62b1dbcd8`
- Root cause: E1 shows the Dhan token was already expired when the monitor first saw it at 09:01:30, and it stayed dead through 14:40:16 with hours_left -7.82, reason token_dead and status OPEN at evaluation. The readiness probe in app/readiness.py reported this correctly, and the post-session audit agrees: every recorded in-session readiness minute was TOKEN_DEAD. The failure is that the opt-in auto-renewal never ran. Outside E1, the prod logs show auto-renew was switched on about a day before the token expired and contain no renewal attempt, success or failure. Two code gaps explain this. First, in app/admin/health_daemon.py the only caller of maybe_auto_renew_token is evaluate_alerts, gated on owns_sentinel_wal(). Prod runs split ingest and serve processes: serve runs evaluate_alerts but fails that gate, while ingest passes the gate but runs only run_wal_maintenance, which never calls renewal. So in prod no process renews the token. Second, renewal is attempted only in the last 4 hours of the token's life. The host's power log shows the Mac was asleep, apart from brief maintenance wakes, for that whole window. It had been awake the evening before with about 7 hours left, when the token was already certain to expire before the open. Dhan cannot renew an expired token, so once the window passed only a manual paste could recover it. The same sleep continued through the session, which fits the 3 monitor ticks in E1 and the sparse data in the audit. The sleep history is supporting context that E1 itself does not record.
- Fix plan: 1) In app/admin/health_daemon.py, move the auto-renew call into one helper that runs only when owns_sentinel_wal() is true, and call it from both evaluate_alerts (combined mode, same gating as today) and run_wal_maintenance (ingest mode). Serve stays read-only, so exactly one process renews. Keep the user's opt-in toggle, the default of off, and the existing cooldown. 2) In that helper, keep the default threshold during market hours (config.is_market_open). Outside market hours, compute expiry as now plus hours_left and find the next session close using data.session_calendar.is_live_session_day and clock_for(...).fno_close_min. If expiry falls before that close plus app.readiness.TOKEN_MIN_HOURS, pass threshold_hours equal to the larger of 12 and the configured default. Otherwise pass no override. 3) When the result status is error, upsert a WARNING alert with fingerprint TOKEN|auto-renew that tells the operator to renew or paste a token before expiry; resolve it after a successful renewal or when the toggle is off. Catch and log helper exceptions so WAL maintenance still runs. 4) In data/dhan.py _secret (an allowed source module despite the generic data/ note), when both the env and file tokens are unexpired and the file token expires later, adopt the file token and sync os.environ. Dhan invalidates the old token on renewal, and without this serve would keep the superseded one and could raise a false token alert. 5) Update docs/runbooks/token-floor.md with the new behaviour and the manual recovery step. Leave the readiness probe and its 2 hour floor unchanged, and never log or return the token.
- Test plan: Add tests/test_ingest_auto_renew.py with an isolated token file, toggle file and admin DB, a stubbed holiday calendar, stubbed WAL and RVol steps, and a mocked requests.get. With COCKPIT_ROLE=ingest, the toggle on and a token with 3 hours left, call run_wal_maintenance and assert one RenewToken call and that the new token is stored. This fails before the fix because nothing is called. Then fix now to a Sunday late evening with about 7.5 hours left and assert renewal happens; this also fails before the fix. Guard cases: no call when the toggle is off, when COCKPIT_INGEST_EXTERNAL=1, during market hours with 7.5 hours left, or with 22 hours left. A failed renewal raises the TOKEN|auto-renew alert and WAL maintenance still runs. With an unexpired env token and a later-expiring file token, _secret returns the file token, which fails before the fix. Assert no token text appears in logs or alerts. Rerun tests/test_dhan_token_renew.py, tests/test_admin_alerts.py, tests/test_sentinel_readonly.py and tests/test_readiness.py.
- Target files: `app/admin/health_daemon.py`, `data/dhan.py`, `docs/runbooks/token-floor.md`, `tests/test_ingest_auto_renew.py`
- Success metric: count of LIVE|readiness.token incidents folded into the session evaluation per session (baseline 1, expect down, min sample 10)
- Plan hash: `70ff570434a0`

### CI-0072 [P1] No timeseries tape for NIFTY on a session day

- Workflow: market_data; category: completeness
- Seen 2 time(s), first 2026-12-28, last 2026-12-30
- Fingerprint: `b1bd880b4fec46cf`
- Root cause: E1 records that the NIFTY timeseries tape file was missing on that session day. The only writer of data/journal/timeseries/NIFTY/<date>.csv is scripts/log_timeseries.py. capture_once already prefers a fresh latest_snap_NIFTY.pkl, but that function runs only when the weekday scheduler starts the process. The live ingest loop kept publishing NIFTY books to that pickle and never called the tape writer, so a silent scheduler left the day CSV uncreated. Commentary, replay, and later audits then had no NIFTY tape to read.
- Fix plan: Keep capture_once as the single tape writer. In scripts/log_timeseries.py add capture_from_published(symbol) that, during the NSE cash session, loads only published_book for that exact symbol and calls capture_once with defer_followup=True. Resolve the pickle from the same journal directory the publisher just wrote, using the existing freshness and demo-source checks. If the book is missing or older than the published-book age gate, emit a WARNING timeseries.failed event and write nothing. After _persist_pickle in app/live_fetcher.py succeeds, call capture_from_published for that same symbol inside try/except so a tape error cannot drop the chain publish. Leave cron --once in place as a backup; append_if_due already dedupes overlapping writers. Keep the existing stale flag on degraded rows. Do not loosen the published-book age gate, do not start a second Dhan chain pull from ingest, and do not invent or backfill rows for the missing session.
- Test plan: Add tests/test_timeseries_ingest_capture.py. Point live_fetcher._SNAP_DIR and log_timeseries.ROOT at tmp_path. Build a NIFTY dashboard stub with a real levels.spot, source dhan, and fetched_at now, then call live_fetcher.publish_snapshot during a patched in-session clock. Assert data/journal/timeseries/NIFTY/<date>.csv exists and the row symbol is NIFTY. This fails before the fix because publish_snapshot only writes the pickle. Repeat with BANKNIFTY and assert the BANKNIFTY tape is written and the NIFTY file is not, using exact symbol equality. Publish a pickle older than the published-book age gate and assert no tape row is written. Publish a degraded book and assert the row is stored with stale true. Publish a demo source and assert no tape file is created. Existing tests/test_timeseries.py published_book and capture_once cases must keep passing.
- Target files: `app/live_fetcher.py`, `scripts/log_timeseries.py`
- Success metric: NIFTY session-day timeseries tape present in the market_data evaluation (tape.NIFTY non-null) (baseline 0, expect up, min sample 1)
- Plan hash: `8d67060c28cb`

### CI-0073 [P1] No timeseries tape for BANKNIFTY on a session day

- Workflow: market_data; category: completeness
- Seen 2 time(s), first 2026-12-28, last 2026-12-30
- Fingerprint: `39b5a7fa5ee552d7`
- Root cause: E1 is a missing BANKNIFTY timeseries file on session 2026-12-28, not a bad row. The only writer of data/journal/timeseries/BANKNIFTY/<date>.csv is crontab launching run_timeseries.sh, which runs scripts/log_timeseries.py --once. That process never started on 2026-12-28: prod timeseries_run.log and logs/log_timeseries.jsonl have no capture lines that day, and cron resumed only after a full lid wake the next morning. The Mac stayed in clamshell Deep Idle through the cash session. Brief DarkWakes still let ingest publish BANKNIFTY books into latest_snap_BANKNIFTY.pkl, but macOS cron does not fire those jobs during DarkWake. live_fetcher.publish_snapshot already persists the BANKNIFTY book and does not append the 5-minute tape, so a missed cron leaves the session with no tape and no timeseries.failed line. This is not a BANKNIFTY lot-size, expiry-weekday, or GEX-sign defect.
- Fix plan: After live_fetcher publishes a real in-session book, append that same book to the timeseries journal with the existing build_row, append_if_due, and strike-row writers. Add a helper that takes the published dashboard object, uses exact symbol equality for NIFTY, BANKNIFTY, and SENSEX, writes only during the cash session, and never live-fetches Dhan. Call it from the ingest publish path for BANKNIFTY so a cron miss cannot leave the day with no tape. Keep cron as a second writer; append_if_due already dedups per symbol. If the book is degraded or OI/spot stale, write the row with stale set and emit a WARNING; never present it as live. If the append fails, emit timeseries.failed. Do not change lots, the short_call_short_put convention, or order flow. Do not backfill 2026-12-28 from a post-session pickle.
- Test plan: Add tests/test_timeseries.py::test_ingest_publish_writes_banknifty_timeseries_without_cron. No network. Freeze IST inside the cash session. Build a non-synthetic BANKNIFTY dashboard bundle with exact symbol BANKNIFTY. Call the new publish-to-tape helper, or live_fetcher.publish_snapshot, and do not call log_timeseries.main. Assert data/journal/timeseries/BANKNIFTY/<date>.csv exists with one row. This fails before the fix because nothing writes that file unless cron runs log_timeseries. Guards: a NIFTY publish must not create the BANKNIFTY file; a degraded BANKNIFTY book writes stale true; a synthetic book is refused; outside session writes nothing. Keep the existing append_if_due dedup test green so cron and ingest cannot double-print the same minute.
- Target files: `app/live_fetcher.py`, `app/timeseries.py`, `tests/test_timeseries.py`
- Success metric: BANKNIFTY session-day timeseries tape file present in the market_data auditor (1 present, 0 missing) (baseline 0, expect up, min sample 1)
- Plan hash: `fce27f7d9daa`

### CI-0074 [P1] No timeseries tape for SENSEX on a session day

- Workflow: market_data; category: completeness
- Seen 2 time(s), first 2026-12-28, last 2026-12-30
- Fingerprint: `754534055cbc8428`
- Root cause: E1 is a session with no SENSEX timeseries file. That file is created only when scripts/log_timeseries.py capture runs, and on this session that writer never started, so data/journal/timeseries/SENSEX had no session CSV. The same writer would still miss today's SENSEX tape if it did start on a last-known-good book: published_book treats latest_snap_SENSEX.pkl as fresh from the wrapper persist time, while capture_once and build_row stamp the row from the chain fetched_at. A republished stale SENSEX chain would therefore be appended onto a prior day's file instead of today's SENSEX tape, and a degraded book would not be failed loud as today's stale print.
- Fix plan: Change scripts/log_timeseries.py so published_book ages the SENSEX chain fetched_at, not only the pickle wrapper time, and so capture_once stamps the SENSEX tape row with the current IST session clock. If the book is degraded, last-known-good, or from a prior session, still write today's SENSEX row with stale set, and fail loud on the log line; do not append that book onto an earlier day's SENSEX CSV as a new print. In app/live_fetcher.py, after a successful SENSEX publish, call that same capture_once path for the exact symbol SENSEX so the tape is written when the scheduled fire does not start. Keep append_if_due dedup. Do not change lot size, short_call_short_put, or order flow. Do not backfill the missed session.
- Test plan: Add tests/test_sensex_session_tape.py. Freeze IST to a session weekday. Write latest_snap_SENSEX.pkl whose wrapper fetched_at is now, whose bundle symbol is SENSEX, is_degraded true, and whose fetched_at is the previous session. Point tape writes at tmp_path and call capture_once(symbol='SENSEX'). Assert today's SENSEX CSV exists, the new row is stale, and the previous day's SENSEX CSV was not appended. This fails before the fix because the row is dated from the old chain clock or today's file is never created. Then publish a degraded SENSEX snapshot through live_fetcher and assert the same capture path wrote today's SENSEX tape; this fails before the hook exists. Also assert a BANKNIFTY publish does not create a SENSEX file, using exact symbol equality, and that a fresh non-degraded SENSEX book still writes stale false.
- Target files: `app/live_fetcher.py`, `scripts/log_timeseries.py`
- Success metric: SENSEX session timeseries tape present on a session day (baseline 0, expect up, min sample 3)
- Plan hash: `3601f6a7b703`

### CI-0076 [P1] No pre-open digest was written for this session

- Workflow: premarket; category: completeness
- Seen 2 time(s), first 2026-12-28, last 2026-12-30
- Fingerprint: `0791f3cee9fb18f6`
- Root cause: E1 records session 2026-12-28 with no pre-open digest file in the prod journal. On that host the HTTP process starts with external ingest and returns before boot_broker_ingest_lanes, so it never calls ensure_pre_market_pollers or ensure_digest_sealer. The sealer thread therefore lives only in the ingest process. _seal_loop writes the journal file only while the phase is PRE_MARKET_ENTRY or PRE_MARKET_DISCOVERY, and only when load_sealed_digest finds nothing. After the cash open, resolve_pre_open_digest refuses to create the seal file, which is the right guard against a late seal. If ingest is not executing in that pre-open window, no process writes pre_open_digest for the session, and the later open cannot backfill it. Market Intel on the HTTP process can seal only if a request arrives during those two phases; a boot-time sealer is what healthy sessions actually use.
- Fix plan: In web_server.py, when COCKPIT_INGEST_EXTERNAL is set and broker lanes are skipped, still call analytics.pre_open_digest.ensure_digest_sealer before return. Do not start Dhan pollers, chain fetchers, or other ingest lanes on the HTTP process. Leave seal_digest idempotent so a healthy ingest seal is reused. Keep the after-open rule: a digest composed once the session is open must not be written as the pre-open seal. Do not change headline selection, GEX sign, lot sizes, or expiry weekday logic. In analytics/pre_open_digest.py, change nothing except if a one-line comment is needed to note that serve may start the same sealer.
- Test plan: Add tests/test_serve_starts_digest_sealer.py. It must fail on the current parent and pass after the change. (1) Set COCKPIT_INGEST_EXTERNAL=1, stub the other startup lanes in web_server._start_ingest_lanes (heartbeat, LKGS warm, watchdog, admin monitor, GO marker, snap mirror), replace analytics.pre_open_digest.ensure_digest_sealer with a spy, and await the startup hook. Assert the spy ran once. Today the external branch returns without starting the sealer, so the spy stays empty. (2) Keep tests/test_pre_open_digest.py::test_late_build_keeps_only_headlines_from_before_the_open: a REGULAR_SESSION resolve with no seal file still writes nothing. (3) Keep tests/test_pre_open_digest.py::test_sealer_seals_in_pre_open_without_a_ui_request so the ingest path still seals during PRE_MARKET_ENTRY.
- Target files: `analytics/pre_open_digest.py`, `web_server.py`
- Success metric: session evaluations whose premarket findings include a missing pre-open digest file (baseline 1, expect down, min sample 1)
- Plan hash: `ab7186b0fd36`

### CI-0077 [P1] No opening-auction discovery recorded for NIFTY

- Workflow: premarket; category: completeness
- Seen 1 time(s), first 2026-12-28, last 2026-12-28
- Fingerprint: `300d5efbee64366c`
- Root cause: E1 shows that no opening-auction discovery was recorded for NIFTY on 2026-12-28. Its only field is the symbol. The prod logs, pre-open tape and host power log for that session show an outage of the host. The Mac was asleep on battery through the auction and the rest of the session, waking only for a few seconds at a time. During those brief wakes the pre-market poller ran, Dhan returned no quote and the spot feed was down. Later logs show failed DNS lookups and readiness reporting TOKEN_DEAD. The only prices in memory belonged to the previous session, and the poller correctly refused them. BANKNIFTY and SENSEX discovery, the pre-open digest and the market tape were also missing that day. Discovery worked again on the next session. The code in data/pre_post_market.py has three related gaps. First, the failure is quiet: the poller logs an info line and the card keeps saying it is awaiting the open. Second, the background poller stops asking Dhan for the day open after its hard cutoff, so a feed that comes back later is never used. Third, the fallback in _prints_for_opening_gap trusts the open stored on the session snapshot, which save_snapshot carries over from the previous session under a new timestamp. On a later session that fallback recorded the prior session's open as today's, which hid the same kind of outage from this check.
- Fix plan: The outage itself needs an operator fix outside this diff: keep the prod host awake, on power and online through the session, and renew the Dhan token before pre-open. The code change in data/pre_post_market.py makes a missed open visible and recovers it safely once the feed returns. (1) In _apply_missed_open, when the hard cutoff has passed and no valid prints exist, keep is_discovered false and set regime_badge to 'OPEN NOT RECORDED', regime_color to var(--warn), and both status_text and regime_briefing to a message saying no verified open exists for today and asking the operator to check the host, network and Dhan token. Log one warning per symbol and day using _BOOK_WARNED. Leave the database untouched in this state. (2) In _prints_for_opening_gap, stop taking the open or a stand-in last price from the session snapshot. After the hard cutoff, also stop using the last price as a stand-in for the open. Keep the existing handling of a same-day open from the spot store and of the prior close. (3) Add a late-recovery step called from the sleeping branch of _pre_market_loop, leaving pre_market_poller_asleep unchanged. It runs only between the hard cutoff and the cash close, only while the symbol is undiscovered, and at most once every five minutes per symbol. It calls fetch_index_ohlc with skip_cache=True and accepts the quote only if as_of is today and at or after the cash open, open and prev_close are positive, and the open lies within the day's low and high. It then records through _apply_missed_open with those explicit prints, open_source 'dhan-open-late', and status text saying the open was recovered late from the Dhan day open and giving the recovery time. Skip persist_opening_watch_from_state and the chime on this late path. Keep Dhan calls off the HTTP read path. Derive all window limits from clock_for so special sessions work.
- Test plan: Add tests/test_missed_open_recovery.py with a temporary DB_PATH, a cleared cache and spot store, and patched snapshot, Dhan fetch, opening-watch and poller-start calls. Drive the behavior through the existing entry points get_pre_market_state and _pre_market_loop, running one loop iteration with a frozen clock and a patched sleep that breaks out of the loop, so the tests fail on assertions before the fix. (a) Mid-session with only a prior-session snapshot and no Dhan quote: the state stays undiscovered, the badge reads 'OPEN NOT RECORDED', and repeated reads log exactly one warning. (b) Mid-session with a snapshot stamped today whose open is carried over from the prior session: nothing is recorded. (c) Mid-session with a valid same-day Dhan quote: one loop iteration persists a discovered row with open_source 'dhan-open-late' and stages no opening watch. (d) A Dhan quote stamped on the prior day, one with no timestamp, and one with a zero open are each attempted once and rejected, and a second iteration inside the retry interval makes no further fetch. (e) No fetch happens before the poll window, after the cash close, on a holiday, or from an HTTP read. Also run tests/test_pre_post_market.py, tests/test_premarket_book.py and tests/test_muhurat_session.py.
- Target files: `data/pre_post_market.py`
- Success metric: Count of 'No opening-auction discovery recorded for NIFTY' findings per evaluated session in the premarket workflow (baseline 1, expect down, min sample 5)
- Plan hash: `570ac4cdc5d8`

### CI-0078 [P1] No opening-auction discovery recorded for BANKNIFTY

- Workflow: premarket; category: completeness
- Seen 2 time(s), first 2026-12-28, last 2026-12-30
- Fingerprint: `1265c6cbc15be9ff`
- Root cause: E1 and E2 each record a session with no BANKNIFTY opening-auction discovery. The evidence carries only the symbol, so the cause below comes from the prod host's power log, ingest log, pre-open tape and auction table. On both days the Mac running prod was asleep through the auction. On E1 it woke only for a few seconds at a time, the single BANKNIFTY poll got nothing from Dhan, and the Dhan token stayed dead all day. On E2 the Mac had hibernated on an empty battery the previous afternoon and woke minutes before the close, again without a usable Dhan token. The same code recorded BANKNIFTY normally on the session between E1 and E2, when the host was awake. The software gap is that nothing reliably recovers the open afterwards. _pre_market_loop in data/pre_post_market.py stops polling at the hard end shortly after the open, and the poller has no source other than Dhan. After that, _apply_missed_open runs only when some reader asks for that symbol, and it reads only the in-memory spot quote and the stored snapshot. That fallback is also unsafe. resilience/lkgs.py writes today's spot into the snapshot without an open, save_snapshot keeps the previous session's open under today's timestamp, and it takes the previous session's last stored spot as the prior close. On E2 this recorded NIFTY's open from the day before, paired with a mid-session price, as today's discovery, which is why NIFTY passed that evaluation. BANKNIFTY had the same stale values in its snapshot. It most likely stayed empty only because no reader asked for it while those values were in place. Leaving the row empty was the safer outcome, and copying that fallback onto BANKNIFTY would have stored a false open.
- Fix plan: Add a same-day recovery path for BANKNIFTY that accepts only a verified official day open. Scope it to BANKNIFTY by exact equality on the upper-cased symbol. (1) In data/nse.py add fetch_index_day_ohlc(symbol, session=None, timeout=5). Map BANKNIFTY to the exact index name NIFTY BANK through a dict and return None for any other symbol. Read the existing /api/allIndices endpoint the way data/sectors.py does, with a bare session first and one primed retry. Return open, high, low, ltp, prev_close (from previousClose), as_of (from the payload timestamp) and prev_day (from previousDay), or None on any failure. (2) In data/pre_post_market.py add _recover_missed_open(symbol, now) and call it from the asleep branch of _pre_market_loop. Leave pre_market_poller_asleep unchanged. Run it only in the process that called ensure_pre_market_pollers, on a live session day, from the poll hard end until clock.post_close_min, at most once every two minutes, and only while _symbol_discovered_today is false. Try data.dhan_live.fetch_index_ohlc with skip_cache=True before cash close, then the NSE fetch. Accept a quote only when its as_of is today and at or after clock.open_min, all prices are positive, the open lies within the day's low and high, and prev_close differs from ltp. For NSE also require prev_day to be earlier than today. Never substitute ltp, the spot store or the snapshot. (3) Persist through save_pre_market_state with open_source set to late-dhan-open or late-nse-open, discovered_at set to the actual recovery time, gap_fill_status computed from the quote's high and low, and gap_regime BOOK_UNAVAILABLE with favored_play MAP ONLY. Put a plain note in both status_text and regime_briefing saying the auction poll missed the open, which source supplied it, and when it was recovered. Do not call persist_opening_watch_from_state, so no opening watch is staged and no morning path checkpoints are filled with afternoon prices. Make attach_pre_market_shocks return unchanged for these two sources, and carry open_source through rehydration so that guard survives a restart. Read the row back after saving and log a warning if it is missing. If neither source is usable, write nothing and log one warning per symbol and day. (4) In _prints_for_opening_gap, for BANKNIFTY only, stop using the snapshot's open and prev_close when the snapshot is dated today, ignore a spot-store record whose source is snapshot, and disable the ltp fallback once the hard end has passed. HTTP readers stay network-free. Do not rewrite past sessions.
- Test plan: Add tests/test_banknifty_late_open_recovery.py. Point data.pre_post_market.DB_PATH and data.market_snapshot.DB_PATH at a temporary database, clear the caches, and stub all network calls. To exercise the loop, freeze its clock at mid-afternoon on a regular session day, enable recovery as ensure_pre_market_pollers would, make time.sleep raise to stop after one iteration, and call _pre_market_loop('BANKNIFTY'). Patch the new NSE function and any new flag with raising=False so the test fails on its assertions before the fix. (1) With Dhan returning None and NSE returning a valid same-day quote, assert the persisted BANKNIFTY row has is_discovered set, the NSE open and prev_close, open_source late-nse-open, discovered_at equal to the recovery time, gap_regime BOOK_UNAVAILABLE, a recovery note in regime_briefing, and no opening watch or path events. This fails today because the loop never fetches after the hard end. (2) Seed yesterday's snapshot, write only today's spot with source lkgs-store, and call get_pre_market_state('BANKNIFTY') without force_refresh. Assert it is not discovered and that no fetch ran. This fails today because yesterday's open is recorded. (3) Assert that a valid Dhan quote wins over NSE, and that a quote dated yesterday, an open outside the day's range, a prev_close equal to ltp, or both sources failing leaves no discovered row and logs a warning. (4) Assert an existing dhan-open row is left untouched, a second loop pass inside the retry interval makes no fetch, nothing runs on a weekend or after post_close_min, and a poller not started by ensure_pre_market_pollers does not recover. (5) With a fake session whose payload lists NIFTY 50 and NIFTY PRIVATE BANK ahead of NIFTY BANK, assert the parser returns the NIFTY BANK row and returns None for SENSEX. (6) After clearing the cache and rehydrating, assert attach_pre_market_shocks stores no shocks. Keep tests/test_pre_post_market.py, tests/test_premarket_book.py and tests/test_premarket_path.py passing.
- Target files: `data/nse.py`, `data/pre_post_market.py`
- Success metric: count of 'No opening-auction discovery recorded for BANKNIFTY' findings in the premarket workflow per evaluated session (baseline 1, expect down, min sample 5)
- Plan hash: `ec471275cac5`

### CI-0079 [P1] No opening-auction discovery recorded for SENSEX

- Workflow: premarket; category: completeness
- Seen 2 time(s), first 2026-12-28, last 2026-12-30
- Fingerprint: `975f1731eac17833`
- Root cause: E1 and E2 contain only the symbol, so the cause below comes from a read-only check of the prod host's power log, the prod logs and the auction journal. The main cause is operational. The prod Mac was asleep through the pre-open window on both sessions, and the Dhan token had expired. On E1 the Mac was in battery sleep with only brief maintenance wakes. The SENSEX pre-open tape holds just two polls, both with no Dhan quote and only a prior session's quote in memory. On E2 the battery ran out the previous day and the Mac stayed hibernated until late afternoon, so the poller never ran. The same code recorded SENSEX discovery on the session between them, when the Mac was awake and the token was valid. SENSEX also has no fallback feed, because the NSE scrape covers only NIFTY and BANKNIFTY. Leaving the record empty when no valid price exists is correct. The code defect is in how data/pre_post_market.py handles a missed window. _pre_market_loop stops asking Dhan for the day open at the poller's hard end, so a host that wakes later with a valid token never recovers it. Recovery then depends on some caller reading get_pre_market_state and on _apply_missed_open, which trusts the open stored in session_snapshots whenever that row is dated today. save_snapshot carries the previous open forward when a writer such as lkgs-store omits it. On E2 this path recorded NIFTY's previous-session open as today's open and staged an opening watch from it. The same path can also use a late-day last price as the open. When recovery fails, nothing is logged above INFO and the card keeps saying it is awaiting the open.
- Fix plan: The outage itself needs an operator action: keep the prod host on mains power and awake from before the pre-open window through the close, and renew the Dhan token before the open. Auto-renew is already on but cannot renew while the host sleeps or after expiry. The code change is limited to data/pre_post_market.py and makes recovery after a missed window safe and visible. (1) Factor the hard-end minute out of pre_market_poller_asleep into a helper and keep that function's behaviour. (2) Add _recover_missed_open(symbol, now) and call it from the sleeping branch of _pre_market_loop, inside try/except. It acts only on a live session day between the hard end and cash close, only for the exact symbols NIFTY, BANKNIFTY and SENSEX, only while _symbol_discovered_today is false, at most once every five minutes per symbol, and never when COCKPIT_INGEST_EXTERNAL is set. (3) It calls fetch_index_ohlc with skip_cache=True and accepts the quote only if as_of is dated today, open and prev_close are positive, and prev_close is not a copy of ltp. It then builds state through get_pre_market_state and passes those two prices to _apply_missed_open through a new optional prints argument. For a recovered record, set open_source to 'late-dhan-open', state in status_text and regime_briefing that the auction poll was missed and give the actual recovery time, and skip persist_opening_watch_from_state so no opening watch is staged hours late. (4) If no valid quote is available, log one ERROR per symbol per day naming the reason: token missing or expired according to data.dhan.token_status, no Dhan quote, or quote not from today. Do not write an undiscovered row, because save_snapshot would adopt its prev_close. (5) After the hard end, _prints_for_opening_gap must stop using the session_snapshots open and the last-price fallback. Keep the existing path that uses a today-dated open in the spot ticker store. When _apply_missed_open still has no prices after the hard end, set regime_badge to 'OPEN NOT RECORDED' and set status_text and regime_briefing to say the opening auction was missed and no verified open is available. Leave behaviour inside the poll window and all HTTP readers free of new Dhan calls.
- Test plan: Add tests/test_missed_open_recovery.py. Point data.pre_post_market.DB_PATH at a temp database, clear _PRE_MARKET_CACHE, _BOOK_WARNED and the SENSEX entry in app.spot_ticker._STORE, and stub fetch_index_ohlc, get_snapshot, token_status, ensure_pre_market_poller, persist_opening_watch_from_state and the FII, CVD and live-book lookups. Freeze the clock in the early afternoon of a regular session day. (1) With a today-dated Dhan quote for SENSEX, call _recover_missed_open. Assert the persisted SENSEX row has is_discovered set, the quote's open and prev_close, open_source 'late-dhan-open', the recovery time in status_text, and no staged watch. A second call must not fetch again. (2) With fetch_index_ohlc returning None and an expired token, call it twice. Assert no discovered row and exactly one ERROR log naming the token. (3) With a quote dated the previous session, or a zero open, assert nothing is recorded. (4) Through the public get_pre_market_state reader, supply a today-dated lkgs-store snapshot carrying the previous session's open and an empty ticker store. Assert is_discovered is false and the badge reads 'OPEN NOT RECORDED'. This fails before the fix because the carried-over open is recorded. (5) Drive one iteration of _pre_market_loop with a patched clock and a sleep stub that breaks the loop, and assert recovery ran. Guards: no recovery fetch before the hard end, on a weekend, or with COCKPIT_INGEST_EXTERNAL set, and none from the HTTP reader. The existing cases in tests/test_pre_post_market.py and tests/test_premarket_book.py must still pass.
- Target files: `data/pre_post_market.py`
- Success metric: Count of 'No opening-auction discovery recorded for SENSEX' findings per session in the premarket evaluation (baseline 1, expect down, min sample 5)
- Plan hash: `fd7cde4446eb`

### CI-0080 [P1] No Sentinel 1m bars recorded on a session day

- Workflow: order_flow; category: availability
- Seen 2 time(s), first 2026-12-28, last 2026-12-30
- Fingerprint: `6b31d3f41ca3e527`
- Root cause: E1 and E2 record only that no Sentinel 1m bars were stored on those session days. The prod logs and host power log, which are outside the supplied evidence, show the upstream cause: the Dhan token was dead on both days, and on E2 the host was also asleep until near the close. No change in Sentinel can produce bars while that lasts. Sentinel does have three defects that keep an empty tape empty or unreported. First, _ensure_silence_watchdog runs only after a futures tick or a successful sync, so a freshly started ingest process with no ticks never starts the watchdog. On E1 the Sentinel feed logged nothing at all. Second, _poll_silent_instruments deliberately skips an instrument that has no bars and no tick in this process, and waits for a normal session sync that no ingest path performs. Third, on E2 the watchdog did retry because it still held the previous day's tick time, but it kept calling the broker with a dead token, logged the failure as an INFO 'No intraday bars returned', and then entered the long unhealable cooldown with failure counts carried over from the previous session. A renewed token does not clear that cooldown.
- Fix plan: 1) In sentinel/feed/live.py add a public ensure_sentinel_watchdog() that returns without action unless sentinel_writes_allowed() is true. Otherwise it sets an opt-in flag on the singleton manager and calls _ensure_silence_watchdog(). 2) Call it from app/ws_spot_feed.ensure_running(), after the _this_process_owns_feed() check and inside its own try/except that logs failures at ERROR. This second file is needed because nothing in the ingest process reaches sentinel/feed/live.py during a session before the first tick. 3) In _poll_silent_instruments, only when that flag is set and only for the exact ids in _SILENCE_WATCH_INSTRUMENTS: if there are no bars for today and at least _GAP_RESYNC_STUCK_MINUTES have passed since data.session_calendar.clock_for(today).open_min, treat the empty tape as a hole even when no tick was seen. Pass the minutes since the open as trailing_gap_min to the existing _schedule_gap_resync. 4) On that same flagged path, read data.dhan.token_status() once per poll. Clear _resync_no_progress, _resync_unhealable_until and _gap_resync_at when the session date changes or when the token becomes valid or its exp changes. While the token is missing or expired, skip the broker call and emit an ERROR app.obs event named sentinel.tape_missing with reason token_unavailable, at most once per instrument per _RESYNC_UNHEALABLE_COOLDOWN_SEC. Log only the status fields. If token_status() itself raises, log a warning and continue with the normal resync. 5) Raise the empty-charts log in sync_live_session from INFO to WARNING. Bars still come only from the existing broker sync, which saves signals with emit_recommendations=False. Recommendations stay disarmed until a live tick arrives.
- Test plan: Add tests/test_sentinel_empty_tape_recovery.py. Drive everything through existing entry points so the parent commit fails on assertions. Use a fresh LiveSentinelManager patched in as sentinel.feed.live._live_manager, stub _ensure_silence_watchdog, force _session_active_for_silence to True, freeze the clock in mid-session on a trading day, stub list_recent_bars to return [], capture app.obs.event, and arm the watchdog by calling app.ws_spot_feed.ensure_running() with warm_futures_map, the feed thread and the depth feed stubbed. Main case: with a valid token_status and no tick ever seen, assert that the watchdog was started and that one poll schedules a resync for each of NIFTY-FUT, BANKNIFTY-FUT and SENSEX-FUT. This fails before the fix because neither happens. Recovery case: with an expired token, assert that no resync is scheduled and one sentinel.tape_missing event is emitted per instrument across repeated polls. Then seed an active unhealable cooldown, switch to a valid token, and assert that the next poll clears the cooldown and schedules a resync. Guard cases: no resync inside the grace period after the open, no watchdog start in a read-only process, and recommendations remain disarmed. Run tests/test_sentinel.py, tests/test_sentinel_resync_escalate.py, tests/test_sentinel_readonly.py and tests/test_ws_feed_watchdog.py unchanged.
- Target files: `app/ws_spot_feed.py`, `sentinel/feed/live.py`
- Success metric: Count of evaluated session days with the 'No Sentinel 1m bars recorded on a session day' finding (empty order_flow bars metric) (baseline 2, expect down, min sample 5)
- Plan hash: `49a1235f4e41`

### CI-0082 [P1] No commentary entries on a session day

- Workflow: commentary; category: availability
- Seen 1 time(s), first 2026-12-28, last 2026-12-28
- Fingerprint: `047bda7a20a6b7f3`
- Root cause: The commentary engine had no live market data to describe on the session in E1, and it stayed silent about why. E1 records only the session date, so the cause below comes from a read-only look at that day's session evaluation and the prod logs. The Dhan token was reported dead, the spot WebSocket was disconnected, and chain fetches failed, mostly on DNS resolution errors. Every chain published that day was a degraded last-known-good book whose open interest came from the previous trading session. No timeseries tape, Sentinel bars, or opening-auction record was written, and commentary resumed on the next session once fresh chains returned. The absence of entries was therefore the safe outcome, and restoring the feed is an upstream operational fix that commentary/engine.py cannot make. The defect inside the engine is that evaluate_live ignores data.is_degraded and the age of the book. For Nifty and Bank Nifty the stale book still carried valid walls and a flip, so those checks did not stop it, and anything it produced would have been stamped with its old fetched_at. For Sensex the walls were zero and evaluate_live returned an empty list with no log line. All of the early returns for missing or invalid inputs are silent, the caller then logs commentary.evaluated with ok=true, and synthesize_session_narrative reports the missing tape only at INFO. An outage looks the same as a quiet market, and a degraded book can still reach the detectors and be saved with verified=True.
- Fix plan: Limit the change to commentary/engine.py. It makes withheld commentary explicit and keeps degraded books out of the detectors. Restoring commentary itself requires the operator to renew the Dhan token and restore network access to the feed. (1) Add a private helper _withhold(symbol, reason, detail='') that stores the reason on self.last_withheld_reason, emits one WARNING event named commentary.withheld through app.obs.event (imported lazily) with workflow='commentary', ok=False, the symbol, the reason code and a truncated detail, and returns []. If that import or call fails, fall back to logger.warning. Emit only when the reason changes or the IST date changes, so repeated polls do not flood the log. (2) In evaluate_live, route each existing early return for missing data or levels, missing spot, missing or invalid atm_iv, and missing or invalid walls or flip through _withhold with its own reason code. Keep every threshold and the DEMO check as they are. (3) Right after the DEMO check, withhold with reason 'degraded_book' when getattr(data, 'is_degraded', False) is True, passing data.degraded_reason as detail. Then withhold with reason 'prior_session_book' when the IST date of the snapshot is earlier than today's IST date from a small module-level _wall_clock_ist() helper. Both callers run only while the market is open. Run these checks before any detector or story state is touched. (4) Once a book passes all input checks, clear last_withheld_reason so the next outage is reported again. A pass where detectors simply find no events stays silent. (5) In synthesize_session_narrative, raise the missing-tape log from INFO to WARNING, once per symbol and session date, and keep returning []. Leave its synthesis logic unchanged and add no fallback that builds entries from older or invented data.
- Test plan: Add tests/test_commentary_withheld_reason.py. Build a SessionCommentaryEngine('NIFTY') with a SimpleNamespace book that has valid spot, atm_iv, call_wall, put_wall and flip. Pin _wall_clock_ist to a fixed in-session time (raising=False so the test reaches its assertions before the fix), chdir into tmp_path, pass candles_1m explicitly, and stub the pinned-record and Sentinel lookups. Replace every detector's detect with a stub returning [] and gap_det._restore_published with a no-op. Make walls_det.detect record its calls and return one Event. Stub the narrator, build_narrative_session_context, bites_engine.generate_bites and save_commentary_entry, and capture app.obs.event calls. Call evaluate_live with force_publish_top=True. (a) With is_degraded=True and a same-day fetched_at, assert the result is [], the detector and save stub were never called, and one commentary.withheld event has reason 'degraded_book' and ok=False. This fails before the fix because the detector runs and an entry is saved. (b) With is_degraded=False and fetched_at from an earlier date, assert the same refusal with reason 'prior_session_book'. This also fails before the fix. (c) Parametrize over call_wall=0, atm_iv=None and spot=0 and assert the matching reason code is emitted. Before the fix nothing is emitted. (d) Call twice with the same degraded book and expect one event. Then pass a fresh healthy book and expect one saved entry, and a later degraded book must emit again. (e) A healthy book with no detected events emits no commentary.withheld event. (f) synthesize_session_narrative with no tape in tmp_path returns [] and logs one WARNING in caplog across two calls. Run the existing tests/test_commentary_*.py suite afterwards.
- Target files: `commentary/engine.py`
- Success metric: commentary entries per session (the 'entries' metric of the commentary audit in the session evaluation); this recovers only when the upstream feed is restored, and the engine change is not expected to raise it (baseline 0, expect up, min sample 3)
- Plan hash: `bbbda1c0784b`

### CI-0066 [P2] /api/strike-heatmap logged 254 slow responses in one session

- Workflow: topology; category: latency
- Seen 7 time(s), first 2026-12-17, last 2027-01-01
- Fingerprint: `35ce552319c605c2`
- Root cause: Every cockpit refresh calls /api/strike-heatmap, and the handler rebuilds the Strike × Expiry grid from scratch. build_strike_heatmap_expiry walks each strike with its own pandas filter, and get_strike_heatmap then queues that work as three separate jobs on the shared thread pool (dashboard read, term-book read, grid build) with no shared result. Overlapping polls each wait for a pool thread, so each one is logged slow. E1 recorded 254 slow responses on this route, above the limit of 200.
- Fix plan: In analytics/strike_heatmap.py, replace the per-strike boolean filters inside build_strike_heatmap_expiry with one groupby on strike and type for call and put OI and one mean of positive finite IV per expiry. Keep per_strike_gex, per_strike_dex, and the book dealer sign (core.SIGN_MODEL, short_call_short_put). Keep the cell formulas: net_gex is -call_gex + put_gex, gross is the sum of absolutes, net_oi is call_oi - put_oi, and nearest-expiry ΔOI stays on the first expiry only. In web_server.get_strike_heatmap, cache a successful payload keyed by exact index_key symbol, mode, metric, band_steps, and window, and single-flight overlapping polls onto one build. Return a hit as a shallow copy on the event loop only when live_fetcher.latest for that same symbol and window still has the same fetched_at, is_degraded, and oi_stale as the cached stamp. When latest() has no book, run the loader; expiry mode with no dashboard stays HTTP 503 and is not cached. A miss runs the dashboard read, the term-book or time-slice load, and the build in one call on a one-thread executor owned by this route, so the poll does not wait on the shared pool. Do not restamp fetched_at. Off-market and a missing in-memory book keep using the loader.
- Test plan: tests/test_strike_heatmap.py::test_strike_heatmap_repeat_poll_builds_once patches live_fetcher.latest to a stable NIFTY book and asserts two identical GETs call build_strike_heatmap_expiry once; flipping that book's is_degraded flag must build again and the payload must say degraded. It fails today because each GET rebuilds. tests/test_strike_heatmap.py::test_expiry_heatmap_thousand_contracts_builds_quickly builds a two-expiry 1000-contract NIFTY book and asserts the build finishes in under 250ms with dealer_sign_model short_call_short_put and lot_size 65. It fails on the current per-strike loop and passes after the vectorized aggregation. Existing sign, ΔOI, and 503 cases in test_api_strike_heatmap_endpoint stay green; reset the new cache at the start of that test.
- Target files: `analytics/strike_heatmap.py`, `tests/test_strike_heatmap.py`, `web_server.py`
- Success metric: slow /api/strike-heatmap responses in one session (baseline 254, expect down, min sample 1)
- Plan hash: `4ae53d608a28`

### CI-0067 [P2] /api/orderflow-insights logged 204 slow responses in one session

- Workflow: topology; category: latency
- Seen 7 time(s), first 2026-12-17, last 2027-01-01
- Fingerprint: `f76cc4cd5a89334a`
- Root cause: The earlier latency fix for this route does not work for the main caller, and E2 shows the problem getting worse after it shipped (E2 count is above E1, and both are above the auditor limit). In `web_server.py`, `get_orderflow_insights` caches results for `_OF_INSIGHTS_TTL_S` and makes concurrent requests share one build. That only helps requests that land inside the TTL window. The browser's `loadCockpit()` in `app/static/js/cockpit.js` calls `/api/orderflow-insights?all_symbols=1&refresh=1` once per cockpit poll, and the poll interval is longer than the TTL. So almost every poll misses the cache and runs a full synchronous rebuild inside the request. In `app/orderflow_insights.py`, `get_insights_payload` with no symbol loops over NIFTY, BANKNIFTY and SENSEX. For each one, `compute_and_persist_insights` loads the whole session's footprint bars and depth slices, recomputes footprint, heatmap and cross insights, then `_replace_session_insights` deletes and re-inserts that symbol's rows under `_WRITE_LOCK` and `_read_persisted` reads them back. Because this work grows with the session, nearly every call crosses the slow threshold in `app/obs/http.py`, and the per-session slow count keeps rising (E1, E2). The single-flight lock only merges stampedes; it does nothing for regular polls spaced further apart than the TTL. I inferred this from reading the code; I have not profiled it.
- Fix plan: Make the HTTP request stop paying for the three-symbol rebuild, using stale-while-revalidate with a hard age limit, all inside `get_orderflow_insights` in `web_server.py`. (1) Keep the current fresh-hit path: an entry younger than `_OF_INSIGHTS_TTL_S` is returned as it is today. (2) Add `_OF_INSIGHTS_MAX_STALE_S`, set just above one cockpit poll interval. If the cached entry is older than the TTL but younger than this limit, return the cached payload right away with `served_from_cache: true`, `stale: true` and `cache_age_s`. Then start one background rebuild through the existing `_OF_INSIGHTS_INFLIGHT` leader logic, using `asyncio.create_task` with `asyncio.to_thread`, only if no rebuild for that key is already running. (3) If there is no entry, or it is older than `_OF_INSIGHTS_MAX_STALE_S`, keep today's synchronous build so the user never gets old data silently. (4) Failed builds still return the existing HTTP 500 error payload and are never cached, so the old payload must not be served past `_OF_INSIGHTS_MAX_STALE_S`. (5) In `refreshOrderflowInsights` in `cockpit.js`, when `data.stale` is true, show the payload's existing `generated_at` (or `cache_age_s`) as an 'as of' label on the insights card so cached data is not shown as live. No change to `app/orderflow_insights.py`, the GEX sign convention, lot sizes or the symbol loop.
- Test plan: Add `test_orderflow_insights_poll_after_ttl_serves_cache_without_sync_rebuild` to `tests/test_web_server_endpoints.py`, alongside `test_orderflow_insights_polls_share_one_build`. Call `web_server._reset_of_insights_cache()`, monkeypatch `app.orderflow_insights.get_insights_payload` with a counter, and monkeypatch `web_server.time.time` with a controllable clock. Step 1: call `get_orderflow_insights(all_symbols=True, refresh=True)` once; expect one build. Step 2: move the clock past `_OF_INSIGHTS_TTL_S` but below `_OF_INSIGHTS_MAX_STALE_S`. Assert the call returns the cached payload with `stale is True` and a `cache_age_s` greater than the TTL. Assert the synchronous build count is still one before the background task is allowed to run; gate the background rebuild with an `Event` in the fake so the order is deterministic. This fails today because a call after the TTL always rebuilds synchronously, so the count reaches two and there is no `stale` field. Step 3 (guards transparency): move the clock past `_OF_INSIGHTS_MAX_STALE_S` and assert a synchronous rebuild happens with no `stale` flag. Step 4: when the fake raises, assert the response is a 500 and the old payload is not served past the max age. The existing `test_orderflow_insights_polls_share_one_build` and `tests/test_orderflow_insights.py` must keep passing.
- Target files: `app/static/js/cockpit.js`, `tests/test_web_server_endpoints.py`, `web_server.py`
- Success metric: count of slow responses logged for route /api/orderflow-insights per session (topology auditor HTTP slow-route count) (baseline 233, expect down, min sample 2)
- Plan hash: `bfc1ef999cbf`

### CI-0075 [P2] Market data tape: evidence missing, cannot audit (no tape or OI files for any index)

- Workflow: market_data; category: evidence
- Seen 2 time(s), first 2026-12-28, last 2026-12-30
- Fingerprint: `6f98041d507e8e0d`
- Root cause: E1 and E2 record only that the market data audit found no tape or OI files for any index. The cause below comes from a read-only check of the prod host's power log and the prod capture and ingest logs. The main cause is operational. The Mac that runs prod was asleep through both sessions, and it had no usable Dhan token. On E1 the lid stayed closed on battery all day, so cron never started scripts/log_timeseries.py. During brief maintenance wakes ingest republished only degraded books carried over from an earlier session. On E2 the battery had run out the previous afternoon and the Mac stayed hibernated until a few minutes before the close. The one scheduled capture that then ran wrote NIFTY and BANKNIFTY rows from the NSE fallback feed, which is why the later evaluation of that day no longer carries this finding. The same capture code worked on the session between E1 and E2 while the host was awake. Writing the tape from the ingest process would not have helped on E1, because every book published that day was old. Two gaps in scripts/log_timeseries.py make such an outage quieter and harder to recover from. First, published_book judges freshness only by the wrapper timestamp, which ingest resets on every publish. A republished book from an earlier session therefore passes as fresh. On E2 the SENSEX book from the previous session was accepted, aimed at that earlier day's file, and logged as an ordinary skip with ok true. The live fallback has the same hole, because load_dashboard can return that same old book. Earlier SENSEX outages in the log show this pattern lasting most of a session and occasionally appending to the earlier day's file. Second, the existing Dhan OI backfill, which can fill a whole missed day with real history, runs only after a successful capture from a Dhan book. A fire after the close exits as a clean skip even when the day has no data at all.
- Fix plan: The outage itself needs an operator action outside this diff: keep the prod host on mains power and awake through the session, or move capture to an always-on host, and renew the Dhan token before the open. The code change stays inside scripts/log_timeseries.py and covers reporting and honest recovery. (1) In published_book, also read the bundle's own fetched_at, treating a naive value as UTC. Return None when its IST date is earlier than the IST date of the wrapper timestamp. Same-day books keep their current handling, including the stale flag on degraded rows. (2) In capture_once, apply the same rule to whatever book was obtained, including the load_dashboard fallback. Compare the bundle's IST date with the IST date from _ist_now(). If the book is from an earlier day, raise an error naming the symbol, the book's date and any degraded_reason before any wall-migration, tape, strike or blast write. The existing handlers then log capture FAILED and emit timeseries.failed. Arm this check from main() through a module-level flag only when --ignore-session is absent, and keep the capture_once signature unchanged, because existing tests call capture_once directly with fixed past dates and replace it with fixed-signature fakes. Never restamp an old book with the current time. (3) Add _recover_missed_oi(ist, symbols) and call it in the outside-session branch of the --once path, before shutdown. It acts only on a regular trading day according to data.holidays.is_trading_day, skips Muhurat days, and acts only at or after clock_for(today).cash_close_min. Accept only the exact symbols in BLAST_SYMBOLS. For each symbol with no tape file for today, emit an ERROR app.obs event named timeseries.session_missing that tells the operator to check host power and the Dhan token. For each symbol with no file for today in OISTRIKES_DHAN_DIR, and only when config.LIVE_SOURCE is not forced to nse, try recovery. If data.dhan.token_status() reports no usable token, emit an ERROR timeseries.oi_recovery event with reason token_unavailable and make no broker call. Otherwise release the fire lock, take _try_followup_lock without waiting, recheck that the file is still absent, and call app.oi_backfill.backfill_oi_strikes_dhan for that symbol and today's date. Log the number of recovered stamps and state that these are historical Dhan OI bars. If nothing was recovered or the call raised, emit an ERROR event. Release the lock in a finally block. Later fires in the remaining cron window retry only symbols that are still empty. (4) Do not create or synthesize timeseries rows, and do not touch earlier sessions. The per-index findings for a missing tape therefore stay in place after recovery. When any tape is missing or recovery failed, call shutdown with ok=False and a short reason. Healthy days keep the current outside-session message.
- Test plan: Add tests/test_timeseries_missed_session.py. Point log_timeseries.ROOT, app.timeseries.TS_DIR, OISTRIKES_DIR and OISTRIKES_DHAN_DIR at tmp_path. Stub app.obs.boot, shutdown and event, data.dhan.token_status, data.dhan.fetch_option_matrix and load_dashboard, and reset any new module flag with monkeypatch. Drive the behavior through main() and published_book so the unfixed code fails on assertions. (1) Freeze _ist_now shortly after the close on a regular trading day, with no files for that day, a usable token and a small option matrix. Run main() with --once. Assert that today's Dhan OI file exists for each of NIFTY, BANKNIFTY and SENSEX, that no timeseries file was created, that one timeseries.session_missing event was emitted per symbol, and that shutdown received ok=False. This fails before the fix because the fire exits without recovering anything. A second run makes no further fetch. (2) Repeat with an expired token. Assert no fetch, no files, and an ERROR recovery event with reason token_unavailable. With an empty matrix, assert an ERROR event and no file. (3) Write a SENSEX pickle whose wrapper time is now and whose bundle time is the previous day. Assert published_book returns None. Then run main() in session with --symbol SENSEX and a load_dashboard stub returning that same old degraded book. Assert append_if_due and append_strike_rows were not called, a timeseries.failed event was emitted, and the process exited nonzero. This fails before the fix because the old book is accepted. (4) Guards: a same-day book is still accepted; a pre-open fire, a holiday fire and a post-close fire with healthy files make no fetch and emit no error; a busy follow-up lock skips recovery; recovery for NIFTY alone writes nothing for BANKNIFTY. Keep tests/test_timeseries.py, tests/test_session_start_contract.py, tests/test_blast_bundle.py, tests/test_gamma_blast_symbols.py and tests/test_oi_backfill.py passing unchanged.
- Target files: `scripts/log_timeseries.py`
- Success metric: Count of 'Market data tape: evidence missing, cannot audit (no tape or OI files for any index)' findings per evaluated session in the market_data workflow (baseline 1, expect down, min sample 5)
- Plan hash: `1f575f4185a1`

### CI-0081 [P2] No recommendations were recorded on a session day

- Workflow: recommendations; category: availability
- Seen 2 time(s), first 2026-12-28, last 2026-12-30
- Fingerprint: `43151f477adc4c8d`
- Root cause: E1 and E2 contain only session dates, so the cause comes from a read-only check of the prod journals, prod logs and host power log. The empty ledger is a downstream effect of an outage. On both days the Dhan token was dead and the prod host was asleep for most or all of the session, so no Sentinel bars were recorded. The recommendation publisher kept running, and every cycle refused to build ideas, almost always for a missing session VWAP. On E1 some cycles refused earlier because the stale book had no walls or flip. Refusing was correct. The same code recorded recommendations on the session between E1 and E2, when the host was awake and the token was valid. The implicated analytics/sentinel_recommendations.py writes to sentinel_trade_recommendations, while this finding counts recommendation_records, so editing that file cannot help. The one fixable defect on the causal path is that the opt-in Dhan auto-renew never runs in prod. The toggle was on before E1, yet the logs show no renewal attempt. The only caller of maybe_auto_renew_token is evaluate_alerts in app/admin/health_daemon.py, gated on owns_sentinel_wal(). Serve runs evaluate_alerts but fails that gate. Ingest passes the gate but runs only run_wal_maintenance, which never checks renewal. Renewal is also attempted only in the last four hours of the token's life. Before E1 the host was awake the previous evening, outside that window, and asleep through the window itself. E2 was purely operational: the host slept from midday of the previous session, ran out of battery, and woke near the close with the token already expired.
- Fix plan: Make the existing opt-in token auto-renew actually run in split ingest/serve mode. Leave the recommendation gates unchanged. (1) In app/admin/health_daemon.py, move the renewal call into a helper _auto_renew_tick(now, stamp). Call it from evaluate_alerts under the same conditions as today (token_fn is None and owns_sentinel_wal()), and from run_wal_maintenance after its ownership check, so exactly one process renews. Catch and log any exception from the helper so WAL maintenance still runs. (2) In the helper, return early when get_auto_renew_mode() is off. While config.is_market_open(now) is true, call maybe_auto_renew_token() with no override. Outside market hours, take expiry as now plus hours_left from token_status() and find the next session close with data.session_calendar.is_live_session_day and clock_for(day).fno_close_min. If expiry is before that close plus app.readiness.TOKEN_MIN_HOURS, pass threshold_hours=max(12.0, data.dhan._AUTO_RENEW_THRESHOLD_HOURS). The cap stops a freshly renewed token from being renewed again. (3) When the result status is 'error', upsert a WARNING alert with fingerprint TOKEN|auto-renew and category TOKEN that asks the operator to renew or paste a token before expiry. Put only hours_left in the description. Resolve the alert on 'renewed', when the toggle is off, or when the token is again above the threshold. Keep it during cooldown. (4) In data/dhan.py add adopt_newer_file_token(). If auto-renew is on and the file in TOKEN_FILE holds an unexpired token that expires later than the one in os.environ['DHAN_ACCESS_TOKEN'], copy it into os.environ and config.DHAN_ACCESS_TOKEN. Call it from evaluate_alerts when token_fn is None and this process does not own the WAL, before token_status() is read, so serve picks up the token ingest renewed. Leave _secret's precedence as it is, because test_jwt_exp_and_token_status relies on it. Never log, return or store the token in an alert. Outside the diff, the operator must paste a fresh token now and keep the host on mains power and awake overnight and through the session.
- Test plan: Add tests/test_auto_renew_split_mode.py. Isolate TOKEN_FILE, ROOT, AUTO_RENEW_FILE, _LAST_RENEW_ATTEMPT_TS, after_token_refresh and the Dhan env vars as tests/test_dhan_token_renew.py does, and also isolate Path.home and config.DHAN_ACCESS_TOKEN. Point app.admin.db at a temp database, stub _wal_alert, _wal_truncate_post_close and _rvol_baseline_post_close, stub the session calendar to plain weekdays, and mock requests.get. Drive everything through run_wal_maintenance and evaluate_alerts so the parent commit fails on assertions. Main case: with COCKPIT_ROLE=ingest, the toggle on, the market open and a token with two hours left, one run_wal_maintenance call makes exactly one RenewToken request and stores the new token. Before the fix no request is made. Early case: with the market closed at a fixed late-evening time before a session day and about seven hours left, renewal happens. This also fails before the fix. Guards: no request with the toggle off, with COCKPIT_INGEST_EXTERNAL=1, during market hours with seven hours left, or outside hours with twenty-two hours left. Failure case: a failing request raises one TOKEN|auto-renew alert, a following cooldown tick keeps it, a later success resolves it, and the WAL steps ran each time. Serve case: with COCKPIT_ROLE=serve, an unexpired env token and a later-expiring file token, evaluate_alerts makes no RenewToken request and afterwards token_status() reports the file token's expiry. Assert that no token text appears in logs or alerts. Rerun tests/test_dhan_token_renew.py, tests/test_admin_alerts.py, tests/test_dhan_live.py and tests/test_readiness.py.
- Target files: `app/admin/health_daemon.py`, `data/dhan.py`
- Success metric: Count of 'No recommendations were recorded on a session day' findings per evaluated session (recommendations.triggered equal to zero) (baseline 1, expect down, min sample 10)
- Plan hash: `26171c6140cc`

### CI-0084 [P2] NIFTY never reconciled the final settlement

- Workflow: premarket; category: completeness
- Seen 1 time(s), first 2026-12-30, last 2026-12-30
- Fingerprint: `5576d8734a310897`
- Root cause: This finding is a false alarm. E1 shows NIFTY with post_market_settled = 0 and no settlement_spot, which is the expected state before the close. E1 has no capture time, so the cause comes from a read-only check of the CI job history, the CI code and the prod auction journal. The evaluator recorded E1 at 15:27 IST, before the cash close. At that moment launchd started the eval-close, eval-eod and digest-intraday jobs together. None of them had run on the previous session day, so these were most likely missed runs that launchd fired when the Mac woke. scripts/run_ci_job.py passes no date on to schedule.run, which defaults to today, and both evaluation jobs always call the evaluator with session_over=True. The premarket auditor also ignores that flag and reports any unsettled row on a session day. The scheduled 16:05 evaluation on the same day found NIFTY settled and raised no such finding, but the backlog item stayed open. Settlement itself worked for this session. Only NIFTY was flagged because the auditor checks settlement only on rows with a discovered open, and NIFTY was the only such row.
- Fix plan: Leave data/pre_post_market.py unchanged, because settling earlier would record an intraday price as the final settlement. The auditor and scheduler under app/ci_agent/ are protected, so add the guard in scripts/run_ci_job.py, the entry point launchd calls. (1) Add a module-level _now_ist() that returns datetime.now(store.IST), and read each job's scheduled time from app.ci_agent.launchd.SPECS so the times are defined in one place. (2) For eval-close and eval-eod started without --date and before that job's scheduled time, do not call schedule.run. Print a JSON object with the skipped job, the current time, the scheduled time and the previous live session day, found by walking back a bounded number of days with evaluator.is_session_day. Send one P1 notification through app.ci_agent.notify.notify, with a fingerprint per job and date, saying that today's session was not evaluated early, that the regular run is still due, and giving the exact command with --date to evaluate the previous session. If the notification raises, print the error to stderr. Return 0 in both cases. Write no ci_job_runs row, so the dead-man switch still alerts if the regular run never happens. (3) With an explicit --date, refuse a future date, or today's date before the eval-close scheduled time, by printing the reason to stderr and returning 1. An explicit past date still runs at any time. (4) At or after the scheduled time, and for every other job, behavior stays the same. Document the guard in the script docstring. Outside this diff, the operator can evaluate the missed previous session with --date, and can separately make the protected premarket auditor honor ctx.session_over.
- Test plan: Add tests/test_ci_job_early_eval_guard.py and drive everything through scripts.run_ci_job.main. Rely on the autouse conftest guard that isolates CUBERA_CI_DB. Replace app.ci_agent.schedule.run with a recorder that returns (0, {}), record calls to app.ci_agent.notify.notify, stub evaluator.is_session_day to weekdays, and freeze the clock by patching run_ci_job._now_ist with raising=False, so the parent commit fails on assertions. (a) For both eval-close and eval-eod at 15:27 IST on a weekday, assert that main returns 0, schedule.run is never called, the printed JSON names the skipped job and the previous session day, and one P1 notification is sent. This fails before the fix because the job runs for today. (b) eval-eod at 17:00 without --date is skipped, and an early run on a Monday names the previous Friday. (c) If notify raises, schedule.run is still not called and stderr carries the error. (d) --date for today at 15:27 and a future --date both return 1 without running. (e) Guards that pass before and after: eval-close at exactly 16:05 and eval-eod at 21:31 run once with day=None, an explicit past --date runs at 15:27, and digest-intraday at 15:27 is unaffected. Then run tests/test_ci_agent_launchd.py and tests/test_ci_agent_ops.py.
- Target files: `scripts/run_ci_job.py`
- Success metric: Count of 'NIFTY never reconciled the final settlement' findings per evaluated session in the premarket workflow (baseline 1, expect down, min sample 10)
- Plan hash: `948a5deb3039`

### CI-0085 [P2] Server errors (5xx) in the last window

- Workflow: topology; category: live-RELIABILITY
- Seen 1 time(s), first 2027-01-01, last 2027-01-01
- Fingerprint: `ef07d919f36a5f8b`
- Root cause: E1 is a real live 5xx window, not a false monitor tick: count_5xx is 1, flaps is 0, ticks is 5, and the incident later resolved. The session monitor opens LIVE|ops.http-5xx from the HTTP 5xx count in the last metrics window, so one failed response stays visible for several ticks and then clears. The post-session error-log audit can still pass because it only flags large repeated ERROR groups, which is why a short 5xx window can show up live and still look quiet after the close. Read-only prod journals and the matching ASGI traceback show the failing call was GET /api/admin/status. That handler sizes WAL files with _wal_mb in app/admin/routes.py, which first asks whether the WAL path exists and then stats it. SQLite can delete market_snapshot.db-wal on checkpoint between those two calls, so stat raises FileNotFoundError and the uncaught exception becomes a 5xx. A missing WAL is already meant to count as empty; the defect is the exists-then-stat race. The same helper is copied in app/admin/obs_snapshot.py and can fail /api/admin/ops the same way.
- Fix plan: Change _wal_mb in app/admin/routes.py so it stats the path inside try/except FileNotFoundError and returns an empty size when the WAL is already gone or vanishes during the read. Drop the separate exists check so there is no second syscall to race against. Leave other OSError cases uncaught so a permission or disk error still fails loud. Apply the same change to the duplicate _wal_mb in app/admin/obs_snapshot.py, or have routes.py import that helper after the fix so both admin status and ops use one safe size read. Do not change the 5xx detector, HTTP window, lot sizes, GEX sign, or any order path. Do not hide a real WAL by returning empty on errors other than FileNotFoundError.
- Test plan: Add tests/test_admin_wal_status.py. Reproduce the race, not a permanently missing file: give _wal_mb a path whose exists() returns true and whose stat() raises FileNotFoundError. On the parent commit that call raises and the test fails; after the fix it returns an empty size. Then mount a FastAPI app, register admin routes, and GET /api/admin/status while market_snapshot.db-wal exists() is true and stat() raises FileNotFoundError. Before the fix the response is a 5xx; after the fix the response is success and wal_sizes_mb.market_snapshot is empty. Repeat the same vanished-WAL case for app.admin.obs_snapshot._wal_mb and GET /api/admin/ops. Guard that a present WAL still reports its real size, and that a PermissionError from stat is still raised.
- Target files: `app/admin/obs_snapshot.py`, `app/admin/routes.py`
- Success metric: count_5xx on LIVE|ops.http-5xx per live session (baseline 1, expect down, min sample 5)
- Plan hash: `41224b9b30a2`

## DEFERRED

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
- Seen 2 time(s), first 2026-12-14, last 2026-12-28
- Fingerprint: `de35b8c8e30cfe04`
- Root cause: E1 is a true stale heartbeat (age_s past the 90s probe, reason ingest_heartbeat_stale, RESOLVED after a few minutes), not a false alert. In dual-process mode the heartbeat file is only started at the end of boot_broker_ingest_lanes, after spot warmup, premarket, dhan sync, rec/blast, and all three chain lanes arm synchronously. A mid-session ingest restart (session eval: promote churn, FEED_DOWN 09:53–09:59, many in-session ingest starts) kills the old writer and leaves the last file ts aging while the new process is still blocked in lane boot—so serve correctly reports ingest_heartbeat_stale even though the new ingest PID may already be alive. The 90s probe is doing its job; the bug is delaying the first write until after lane arming.
- Fix plan: Do not raise INGEST_HEARTBEAT_STALE_S or soften ready=false. In boot_broker_ingest_lanes (web_server.py), call ingest_heartbeat.start_writer(role=...) as the first step before any _run_lane work so the daemon keeps writing every WRITE_INTERVAL_S while lanes arm; keep the existing end-of-boot start_writer call as an idempotent no-op. Optionally also start_writer immediately after the singleton lock in scripts/run_ingest.py before boot_broker_ingest_lanes. Feed/chain probes stay independent and still fail loud until WS/chains are actually live. Leave promote kill/restart and the 90s threshold unchanged.
- Test plan: Add a regression test (e.g. tests/test_ingest_heartbeat.py) that monkeypatches start_writer and the lane helpers used by boot_broker_ingest_lanes, records call order, and asserts start_writer runs before the first lane. Simulate a slow first lane (blocking side effect) with a pre-seeded heartbeat file aged just under stale, advance time past INGEST_HEARTBEAT_STALE_S without finishing lane boot, and assert hb.probe(...)/EXTERNAL build_readiness still sees ingest ok only when the early writer path is present—before the fix the writer starts after lanes so the probe is ingest_heartbeat_stale and the order assertion fails; after the fix order is writer-first and ingest remains ok while feed/chain can still be not ok. Keep an existing stale-file case so a genuinely dead ingest still fails loud.
- Target files: `scripts/run_ingest.py`, `tests/test_ingest_heartbeat.py`, `web_server.py`
- Success metric: LIVE|readiness.ingest-heartbeat session-monitor ticks per cash session (E1 ticks) (baseline 4, expect down, min sample 3)
- Plan hash: `a6a9ff6062b7`

### CI-0020 [P1] Readiness SLO breached: 154/361 minutes not ready (42.7%)

- Workflow: topology; category: slo
- Seen 5 time(s), first 2026-12-01, last 2026-12-28
- Fingerprint: `c71ad535f1da7ec3`
- Root cause: E1 shows 154 of 361 session minutes not ready (burn 42.66%). Every one of those minutes is in mode FEED_DOWN (modes: FEED_DOWN 154, OK 207). degraded_but_ready is 0, so the readiness gate refused to call the system live during all 154 minutes, which is the correct fail-loud behavior. The SLO breach therefore reports a real market-data feed outage and not a defect in the SLO accounting. E1 does not show whether this was one continuous outage or many short ones, and it does not show why the feed went down. The cause is upstream of app/slo_monitor.py (feed or ingest), and no file I can name contains it. Within slo_monitor.py, the only gap I can verify from the source is that record_readiness_minute keeps a running streak but never records when an outage episode began or how many distinct episodes occurred. Operators therefore cannot tell one 154-minute outage from dozens of flaps. They also cannot tell whether the NOT_READY_STREAK_CRIT=3 alert fired once or repeatedly. I cannot honestly claim a code fix inside this file removes the outage.
- Fix plan: Make no change to readiness semantics, thresholds, or the ready/not-ready decision. Degraded data must never be relabelled as ready, and the SLO target must not be loosened. Make one small diagnostic addition in record_readiness_minute. Track module-level state for the current outage episode (episode start minute key, episode count for the session date, and longest streak), all guarded by the existing _lock and cleared in reset_for_tests. Include the new fields (not_ready_since, episodes, longest_streak) in the slo.readiness.minute event and in the returned dict. Also add the degrade_mode string to the returned dict, since it is currently only logged. A follow-up backlog item should target the feed or ingest layer once the episode data shows whether the outage was continuous or flapping. This item does not claim to fix the feed.
- Test plan: Add a test in the SLO monitor tests. Monkeypatch app.obs.event to capture calls. Call reset_for_tests(), then feed record_readiness_minute with readiness={ready: False, market_open: True, degrade_mode: 'FEED_DOWN', reasons: ['feed_down']} for 5 consecutive distinct minutes. Then feed 1 ready minute. Then feed 2 more FEED_DOWN minutes. Assert the captured events carry not_ready_since equal to the first not-ready minute key, streak 5 then 0 then 2, episodes == 2, and longest_streak == 5. Assert that ready stays False for the FEED_DOWN minutes and that the existing streak values are unchanged. This test fails before the fix because the event has no not_ready_since, episodes, or longest_streak fields. It passes after. Add a second test that a duplicate call in the same minute returns recorded=False and does not increment episodes. Add a third test that off-session (market_open False) not-ready minutes neither start an episode nor reset-and-count one.
- Target files: `app/slo_monitor.py`
- Success metric: readiness SLO burn_pct (not_ready minutes / session minutes), from the session evaluation (baseline 42.66, expect down, min sample 3)
- Plan hash: `4745e327509b`

### CI-0021 [P1] Chains were degraded for 154/361 in-window minutes

- Workflow: topology; category: reliability
- Seen 4 time(s), first 2026-12-01, last 2026-12-28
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
- Seen 6 time(s), first 2026-12-01, last 2026-12-31
- Fingerprint: `b1b3b3d6d4411855`
- Root cause: E1 reports LIVE|readiness.feed-silence with reason feed_age_5639s (not ws_disconnected) across 176 monitor ticks and one flap, so the socket still looked connected while no tick arrived for roughly 94 minutes. Readiness correctly fails loud once age exceeds FEED_STALE_S; that is not the bug. In app/ws_spot_feed.py the recv loop treats WebSocketTimeoutException as continue and never checks last_tick_epoch age, and request_reconnect is only invoked from the token-refresh path in data/dhan.py. A connected-but-silent feed therefore stays degraded until something else resets it (E1 status_at_eval RESOLVED).
- Fix plan: Leave readiness thresholds and FEED_DOWN semantics unchanged. (1) In app/ws_spot_feed.py add reconnect_if_silent(now=None, *, silence_s=60.0, cooldown_s=120.0): when config.is_market_open() is true, ws_connected is true, and last_tick_epoch age exceeds silence_s, call request_reconnect('stale_feed') at most once per cooldown_s, recording attempt time and a counter on _STATUS; expose those fields from get_status(). Choose silence_s above FEED_STALE_S so brief gaps do not churn. (2) Call it from write_beat in app/ingest_heartbeat.py (ingest owns the socket) inside try/except so heartbeat never fails because of it. Do not mark the feed live on reconnect alone; if ticks do not resume, feed_age_* / FEED_DOWN remain.
- Test plan: Add tests/test_ws_feed_watchdog.py with no network. Monkeypatch time.time, config.is_market_open, and request_reconnect; set _STATUS to ws_connected=True with last_tick_epoch ~5600s ago. (a) Market open + connected + silent: reconnect_if_silent() calls request_reconnect('stale_feed') once — fails before the function exists, passes after. (b) Second call inside cooldown_s does not reconnect; a call after cooldown does. (c) Market closed, fresh tick, or ws_connected False: no reconnect. (d) After a reconnect request with the feed still silent, build_readiness(market_open=True) still returns ready False with a feed_age_ reason and degrade_mode FEED_DOWN. (e) write_beat does not raise when the watchdog raises.
- Target files: `app/ingest_heartbeat.py`, `app/ws_spot_feed.py`, `tests/test_ws_feed_watchdog.py`
- Success metric: LIVE|readiness.feed-silence monitor ticks per session (E1 ticks while the incident is open) (baseline 176, expect down, min sample 3)
- Plan hash: `c81e20b47961`

### CI-0047 [P1] NIFTY chain publishing paused for 6 min inside the session

- Workflow: topology; category: availability
- Seen 3 time(s), first 2026-12-14, last 2026-12-28
- Fingerprint: `01a97994c6d452fa`
- Root cause: E1 shows a 6-minute hole in NIFTY chain.published minutes inside an otherwise continuous cash window (09:15–15:30). CI cadence uses only chain.published; soft gate yield cannot alone create a 6-minute silence (gate wait caps at ~8s, and after CHAIN_STALE_S the loop still publishes a degraded book). The shared ingest process owns all live_fetcher loops; run_prod.sh only restarts when the ingest PID dies, so a hung-alive ingest (heartbeat stale while kill -0 still succeeds) or a multi-minute owner-down window stops every index from publishing until something external recovers. Suggested check 'ingest heartbeat' matches; 'Dhan rate gate' is ruled out as the sole cause.
- Fix plan: Add the smallest supervisor heal: when the cash/F&O session is open and data/journal/ingest.heartbeat age exceeds STALE_AFTER_S (90s) while the ingest PID is still alive, SIGTERM that PID (with a cooldown) so the existing run_prod.sh start_ingest path brings chains back. Prefer a tiny pure-Python helper (e.g. in app/ingest_heartbeat.py) that run_prod.sh calls, rather than duplicating age logic in bash. Do not raise the Dhan gate wait, do not count yield_kept_prior as a publish, do not change lot sizes or the GEX sign model. Optionally from web_server _chain_arm_loop call live_fetcher.force() for exact symbols NIFTY/BANKNIFTY/SENSEX when the in-memory store age exceeds 90s—this only helps a living process with stuck threads, not a dead/hung owner.
- Test plan: Add a regression around the helper (extend tests/test_ingest_heartbeat.py): (a) market open + heartbeat age 120s + cooldown clear → restart recommended True; (b) age 30s → False; (c) market closed + age 120s → False; (d) age 120s but within kill cooldown → False. This fails before the helper exists / returns True on the stale-open case, and passes after. Keep exact symbol equality anywhere force/ensure is touched. Existing gate-yield pristine-prior tests must stay green.
- Target files: `app/ingest_heartbeat.py`, `run_prod.sh`, `tests/test_ingest_heartbeat.py`
- Success metric: chain_cadence.NIFTY.max_gap_min (baseline 6, expect down, min sample 3)
- Plan hash: `e821873d2db5`

### CI-0048 [P1] BANKNIFTY chain publishing paused for 6 min inside the session

- Workflow: topology; category: availability
- Seen 3 time(s), first 2026-12-14, last 2026-12-28
- Fingerprint: `7abef6d8955ff979`
- Root cause: E1 shows BANKNIFTY chain.published went silent for max_gap_min 6 inside a session that still spanned first 09:15 to last 15:30. That length of hole is an ingest-owner publish outage, not a BANKNIFTY-only Dhan rate-gate stall: only live_fetcher._loop in the ingest process emits chain.published, so when that owner is down, restarting, or its loop is not completing a publish path, BANKNIFTY cadence stops. Soft gate yields already raise around the wait cap and either keep a fresh prior (chain.yield_kept_prior) for at most CHAIN_STALE_S or publish a degraded book—so the rate gate alone cannot open a 6-minute silence of publishes. The topology check list (Dhan rate gate, ingest heartbeat) correctly points at owner liveness beside the gate.
- Fix plan: Do not edit scripts/promote.sh. Smallest code change: (1) In app/live_fetcher.py, after chain.failed or chain.yield_kept_prior while config.is_chain_ingest_open(), use a short bounded retry wait (~5–15s) instead of treating the cycle like a full grid success that sleeps to the next phase boundary—so an alive owner recovers cadence instead of stretching soft failures into a multi-minute hole. Keep exact symbol keys only (BANKNIFTY never via substring). (2) In web_server._chain_arm_loop (and/or app/ingest_heartbeat.write_beat on the ingest owner), when ingest is open and live_fetcher.latest('BANKNIFTY') fetched age exceeds ~90s, call force('BANKNIFTY') and ensure() so a dead fetcher thread is revived. (3) In scripts/run_ingest.py, on singleton lock conflict, if the recorded holder PID is not alive, clear and re-acquire so a dead unlock race cannot leave the desk without an owner. Do not raise the Dhan gate limit, do not add a second GEX sign model, do not change lot sizes.
- Test plan: Add tests/test_live_fetcher_publish_silence.py. (a) Monkeypatch load_dashboard to fail once then return a valid BANKNIFTY book; run one owner cycle and assert a chain.published arrives on the short retry path without waiting a full phase interval—fails today if served advances to the next grid stamp and sleeps. (b) Seed BANKNIFTY latest fetched age >90s with ingest open; run one arm/heartbeat silence check and assert force/ensure was called for exact symbol BANKNIFTY only. (c) Lock-handoff: acquire_ingest_singleton succeeds when logs/ingest.lock names a dead PID (fails today on LOCK_EX busy with no stale-PID reclaim). (d) Fresh prior + gate yield still keeps prior without restamp; empty/stale prior still fail-loud degraded. Must FAIL before the fix and PASS after.
- Target files: `app/ingest_heartbeat.py`, `app/live_fetcher.py`, `scripts/run_ingest.py`, `tests/test_live_fetcher_publish_silence.py`, `web_server.py`
- Success metric: chain_cadence.BANKNIFTY.max_gap_min (baseline 6, expect down, min sample 3)
- Plan hash: `4122533626d3`

### CI-0049 [P1] SENSEX chain publishing paused for 6 min inside the session

- Workflow: topology; category: availability
- Seen 3 time(s), first 2026-12-14, last 2026-12-28
- Fingerprint: `d86ec851bf663e51`
- Root cause: E1's SENSEX max_gap_min=6 is a mid-session ingest dead window (suggested: ingest heartbeat), not a SENSEX-only Dhan rate-gate or phase-offset bug. Phase stagger and gate_wait_cap are seconds-scale and cannot alone open a 6-minute hole. run_prod.sh only respawns ingest when the PID is dead; a hung-but-alive ingest after arming stops chain.published (and ages the heartbeat) until something external kills it. Readiness fails loud on ingest_heartbeat_stale but nothing heals publishing.
- Fix plan: Add hung-ingest recovery without touching promote/rollback. (1) In app/ingest_heartbeat.py add a pure helper, e.g. hung_ingest_should_restart(pid_alive, beat_age_s, stale_after_s=STALE_AFTER_S) -> bool (alive and beat older than stale). (2) In run_prod.sh's 2s poll, when that helper is true, SIGTERM (then KILL if needed) the ingest PID and let existing start_ingest() respawn with the current backoff — same path as a crash. Do not raise gate wait caps, change chain phase offsets, or alter yield_kept_prior in this fix.
- Test plan: Extend tests/test_ingest_heartbeat.py: (a) pid_alive=True and beat_age_s > STALE_AFTER_S => hung_ingest_should_restart True — fails before the helper exists, passes after; (b) fresh beat, or pid_alive=False => False (dead PID stays on the existing kill -0 respawn path); (c) boundary at exactly STALE_AFTER_S does not restart. No network. Manual/session check: SENSEX chain_cadence.max_gap_min must fall once a hung ingest is killed within ~90s instead of sitting silent for minutes.
- Target files: `app/ingest_heartbeat.py`, `run_prod.sh`, `tests/test_ingest_heartbeat.py`
- Success metric: chain_cadence.SENSEX.max_gap_min (baseline 6, expect down, min sample 2)
- Plan hash: `5f34e0a94747`

### CI-0056 [P1] Ideas are blocked by a missing session VWAP

- Workflow: recommendations; category: live-CORRECTNESS
- Seen 2 time(s), first 2026-12-14, last 2026-12-28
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

### CI-0001 [P2] Spot was held on 7.04% of chain publishes

- Workflow: topology; category: data-quality
- Seen 4 time(s), first 2026-11-26, last 2026-12-30
- Fingerprint: `7c6931d3aa14ccf6`

### CI-0005 [P2] /api/cockpit-data logged 536 slow responses in one session

- Workflow: topology; category: latency
- Seen 13 time(s), first 2026-11-26, last 2027-01-01
- Fingerprint: `ed5b41d44d1b751f`

### CI-0050 [P2] /api/session-commentary logged 1362 slow responses in one session

- Workflow: topology; category: latency
- Seen 3 time(s), first 2026-12-14, last 2026-12-31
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
- Seen 8 time(s), first 2026-11-30, last 2026-12-31
- Fingerprint: `1e5529fb58663605`
- Root cause: E1 shows 1 stale row out of 45 captured on SENSEX. The flag itself is correct. It comes from build_row, where stale is oi_stale or is_degraded, and from the strike-level spot_stale check that capture_once ORs into row['stale']. The problem is that the capture path never says why the row is stale. The log line printed by capture_once, the 'timeseries.appended' event from _note_capture, and the published-book fallback all carry the same text for a stale row as for a clean one. The only trace is the stale CSV column. So the cause of the one stale row (OI staleness, degraded chain, stuck chain spot, or a reused published pickle up to 180s old) cannot be told from the evidence. E1 gives no reason and no per-row detail. E1 also shows a coverage gap: 45 rows against 76 expected, a max gap of 14 min, and a last row at 15:27. That gap is a separate issue and is not explained by the stale flag. This item is a visibility defect in the capture path, not wrong data. Stale data is already flagged in the CSV, but it is not announced loudly or attributed to a cause when it is captured.
- Fix plan: Change only scripts/log_timeseries.py, and leave the flag logic untouched. Do not suppress, drop, or relabel any stale row. In capture_once, work out the reasons for a stale row from existing fields: levels.oi_stale, data.is_degraded, strike_rows[0].get('spot_stale'), and from_published. Then (1) add a visible 'STALE(<reasons>)' tag to the returned log line, in the same place as the existing published_tag, so a stale row is never printed like a live one. (2) Have _note_capture emit a WARNING 'timeseries.stale' event with the symbol and the reason list when the returned row or line is stale. Keep the 'skipped' and 'appended' events as they are. Reasons are plain strings, with no substring matching on symbol names. No change to the lot sizes, the GEX sign model, or the CSV schema.
- Test plan: Add a regression test, for example tests/test_log_timeseries_stale.py. Monkeypatch published_book and load_dashboard to return a fake dashboard bundle with levels.oi_stale=True. Do the same for is_degraded=True, and for a strike snapshot that trips spot_stale. Monkeypatch append_if_due, append_strike_rows and the obs event sink. Call capture_once and _note_capture. Assert that the returned line contains 'STALE' with the matching reason, and that a 'timeseries.stale' WARNING event is emitted with that reason. Add a control case with a clean bundle: the line has no 'STALE' and no stale event is emitted. Before the fix the stale case fails, because the line carries no tag and no event is emitted. After the fix all cases pass. Also assert that the stale CSV column value is unchanged from today, so the flag is not weakened.
- Target files: `scripts/log_timeseries.py`
- Success metric: stale_rows per SENSEX session, as in the E1 tape evaluation; the fix adds attribution, so a drop depends on the next fix targeting the attributed reason (baseline 1, expect down, min sample 5)
- Plan hash: `1d54986df7fc`

## VERIFIED

### CI-0002 [P1] Dhan rate-gate wait p50 is 29.9s (limit 5s)

- Workflow: topology; category: latency
- Seen 12 time(s), first 2026-11-26, last 2026-12-24
- Fingerprint: `aedfdabb73cc79db`
- Root cause: chain.timing is written only when a fetch takes at least 20s. The topology auditor took the median of that censored sample and called it the Dhan gate p50. 24-Dec: 4 slow fetches of about 2360 publishes read as p50 17.8s, while every in-session monitor tick recorded chain-gate wait_p95 at 3.05s. 22-Dec and 23-Dec are the same shape.
- Fix plan: In app/ci_agent/auditors/topology.py, do not raise dhan-gate-wait-p50 unless the slow fetches are more than 5% of chain publishes. Keep the fingerprint key. Record slow_share_pct in the metrics. Do not change the rate gate or the lot size.
- Test plan: tests/test_ci_agent_evaluator.py::test_topology_rare_slow_fetches_are_not_a_gate_p50: 4 slow of 400 publishes is 1.0% and does not flag; 21 of 400 is 5.25% and flags P1. Dry-run of the 22, 23 and 24 Dec prod journals drops the gate P1 on all three days.
- Target files: `app/ci_agent/auditors/topology.py`, `tests/test_ci_agent_evaluator.py`
- Success metric: sessions where the censored chain.timing sample is reported as the gate p50 (baseline 1, expect down, min sample 1)
- Plan hash: `adc0597c5db2`
- Approved by admin at 2026-12-26T00:45:23+05:30 (fixer manual/dev-session)
- Promoted as v5.3.258 at 2026-12-26T00:51:08+05:30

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

### CI-0068 [P1] BANKNIFTY has 205 of 376 in-session 1m bars (last 12:39)

- Workflow: order_flow; category: completeness
- Seen 1 time(s), first 2026-12-24, last 2026-12-24
- Fingerprint: `feb821cfb44b795d`
- Root cause: 24-Dec: NIFTY, BANKNIFTY and SENSEX cash 1m bars all stopped at 12:39 (205 of 376) while the FUT tapes ran to 15:30. The socket frame-silence watchdog counts any frame, so FNO traffic kept it quiet. A second defect kept the spot looking live: a FUT-only tick bumped ws_at, so the REST index poll gated on 10s of WS quiet never ran. Readiness aged the frozen SQLite print (source=sqlite, age thousands of seconds) from 12:42 to the close.
- Fix plan: v5.3.256 (already on prod) reconnects after 45s of IDX_I silence in session. This change adds the missing half: push_ws_tick bumps ws_at, at, source and the SQLite snapshot only on an index tick. A FUT tick updates fut and fut_at only, so the 10s REST fallback can run. futures_buildup freshness also reads fut_at. IDX silence reconnects wait 300s after the previous one, because each reconnect drops the FUT ticks the Sentinel bars on.
- Test plan: tests/test_spot_source.py::test_fut_only_tick_does_not_mask_a_silent_index fails on the parent (a FUT tick advanced ws_at from 60s ago to now) and passes after. tests/test_ws_frame_silence.py::test_idx_silence_waits_out_the_cooldown_after_a_reconnect hand-checks 45s after a reconnect does not trip and 300s does. Live check is the next session.
- Target files: `app/futures_buildup.py`, `app/spot_ticker.py`, `app/ws_spot_feed.py`, `tests/test_spot_source.py`, `tests/test_ws_frame_silence.py`
- Success metric: cash 1m bars for the index on the next session, of 376 (baseline 205, expect up, min sample 1)
- Plan hash: `3b47e2c10ef9`
- Approved by admin at 2026-12-26T00:45:23+05:30 (fixer manual/dev-session)
- Promoted as v5.3.258 at 2026-12-26T00:51:08+05:30

### CI-0069 [P1] NIFTY has 205 of 376 in-session 1m bars (last 12:39)

- Workflow: order_flow; category: completeness
- Seen 1 time(s), first 2026-12-24, last 2026-12-24
- Fingerprint: `bdd286c8ceaa202f`
- Root cause: 24-Dec: NIFTY, BANKNIFTY and SENSEX cash 1m bars all stopped at 12:39 (205 of 376) while the FUT tapes ran to 15:30. The socket frame-silence watchdog counts any frame, so FNO traffic kept it quiet. A second defect kept the spot looking live: a FUT-only tick bumped ws_at, so the REST index poll gated on 10s of WS quiet never ran. Readiness aged the frozen SQLite print (source=sqlite, age thousands of seconds) from 12:42 to the close.
- Fix plan: v5.3.256 (already on prod) reconnects after 45s of IDX_I silence in session. This change adds the missing half: push_ws_tick bumps ws_at, at, source and the SQLite snapshot only on an index tick. A FUT tick updates fut and fut_at only, so the 10s REST fallback can run. futures_buildup freshness also reads fut_at. IDX silence reconnects wait 300s after the previous one, because each reconnect drops the FUT ticks the Sentinel bars on.
- Test plan: tests/test_spot_source.py::test_fut_only_tick_does_not_mask_a_silent_index fails on the parent (a FUT tick advanced ws_at from 60s ago to now) and passes after. tests/test_ws_frame_silence.py::test_idx_silence_waits_out_the_cooldown_after_a_reconnect hand-checks 45s after a reconnect does not trip and 300s does. Live check is the next session.
- Target files: `app/futures_buildup.py`, `app/spot_ticker.py`, `app/ws_spot_feed.py`, `tests/test_spot_source.py`, `tests/test_ws_frame_silence.py`
- Success metric: cash 1m bars for the index on the next session, of 376 (baseline 205, expect up, min sample 1)
- Plan hash: `3b47e2c10ef9`
- Approved by admin at 2026-12-26T00:45:23+05:30 (fixer manual/dev-session)
- Promoted as v5.3.258 at 2026-12-26T00:51:08+05:30

### CI-0070 [P1] SENSEX has 205 of 376 in-session 1m bars (last 12:39)

- Workflow: order_flow; category: completeness
- Seen 1 time(s), first 2026-12-24, last 2026-12-24
- Fingerprint: `941a7575ab0c5a4d`
- Root cause: 24-Dec: NIFTY, BANKNIFTY and SENSEX cash 1m bars all stopped at 12:39 (205 of 376) while the FUT tapes ran to 15:30. The socket frame-silence watchdog counts any frame, so FNO traffic kept it quiet. A second defect kept the spot looking live: a FUT-only tick bumped ws_at, so the REST index poll gated on 10s of WS quiet never ran. Readiness aged the frozen SQLite print (source=sqlite, age thousands of seconds) from 12:42 to the close.
- Fix plan: v5.3.256 (already on prod) reconnects after 45s of IDX_I silence in session. This change adds the missing half: push_ws_tick bumps ws_at, at, source and the SQLite snapshot only on an index tick. A FUT tick updates fut and fut_at only, so the 10s REST fallback can run. futures_buildup freshness also reads fut_at. IDX silence reconnects wait 300s after the previous one, because each reconnect drops the FUT ticks the Sentinel bars on.
- Test plan: tests/test_spot_source.py::test_fut_only_tick_does_not_mask_a_silent_index fails on the parent (a FUT tick advanced ws_at from 60s ago to now) and passes after. tests/test_ws_frame_silence.py::test_idx_silence_waits_out_the_cooldown_after_a_reconnect hand-checks 45s after a reconnect does not trip and 300s does. Live check is the next session.
- Target files: `app/futures_buildup.py`, `app/spot_ticker.py`, `app/ws_spot_feed.py`, `tests/test_spot_source.py`, `tests/test_ws_frame_silence.py`
- Success metric: cash 1m bars for the index on the next session, of 376 (baseline 205, expect up, min sample 1)
- Plan hash: `3b47e2c10ef9`
- Approved by admin at 2026-12-26T00:45:23+05:30 (fixer manual/dev-session)
- Promoted as v5.3.258 at 2026-12-26T00:51:08+05:30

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

### CI-0033 [P2] BANKNIFTY chain waited over 15s at the Dhan gate

- Workflow: market_data; category: live-PERFORMANCE
- Seen 3 time(s), first 2026-12-01, last 2026-12-08
- Fingerprint: `1479d9e91fc845fb`
- Root cause: The monitor raised a P2 on one chain.timing line with gate_ms over 15s. 22-24 Dec logged 2 to 6 such fetches a day, at the 5-minute tape ticks, while chain publishes kept a roughly 35s cadence and the live gate p95 stayed near 3s. One slow fetch is not a congested gate.
- Fix plan: In app/ci_agent/session_monitor.py, raise LIVE|logs.chain-gate-slow only after 3 slow fetches for that symbol inside 30 minutes. The per-symbol times live in the monitor state.
- Test plan: tests/test_ci_agent_monitor.py::test_lone_slow_gate_fetches_need_a_repeat_inside_30_min. Hand check: 09:30, 10:20, 10:45 leaves two inside the window and does not fire; 10:50 is the third and fires.
- Target files: `app/ci_agent/session_monitor.py`, `tests/test_ci_agent_monitor.py`
- Success metric: monitor ticks that flag one isolated chain.timing line (baseline 1, expect down, min sample 1)
- Plan hash: `0c456b66b81d`
- Approved by admin at 2026-12-26T00:45:23+05:30 (fixer manual/dev-session)
- Promoted as v5.3.258 at 2026-12-26T00:51:08+05:30

### CI-0034 [P2] NIFTY chain waited over 15s at the Dhan gate

- Workflow: market_data; category: live-PERFORMANCE
- Seen 6 time(s), first 2026-12-01, last 2026-12-24
- Fingerprint: `c29bb666a3fc7b85`
- Root cause: The monitor raised a P2 on one chain.timing line with gate_ms over 15s. 22-24 Dec logged 2 to 6 such fetches a day, at the 5-minute tape ticks, while chain publishes kept a roughly 35s cadence and the live gate p95 stayed near 3s. One slow fetch is not a congested gate.
- Fix plan: In app/ci_agent/session_monitor.py, raise LIVE|logs.chain-gate-slow only after 3 slow fetches for that symbol inside 30 minutes. The per-symbol times live in the monitor state.
- Test plan: tests/test_ci_agent_monitor.py::test_lone_slow_gate_fetches_need_a_repeat_inside_30_min. Hand check: 09:30, 10:20, 10:45 leaves two inside the window and does not fire; 10:50 is the third and fires.
- Target files: `app/ci_agent/session_monitor.py`, `tests/test_ci_agent_monitor.py`
- Success metric: monitor ticks that flag one isolated chain.timing line (baseline 1, expect down, min sample 1)
- Plan hash: `0c456b66b81d`
- Approved by admin at 2026-12-26T00:45:23+05:30 (fixer manual/dev-session)
- Promoted as v5.3.258 at 2026-12-26T00:51:08+05:30

### CI-0035 [P2] SENSEX chain waited over 15s at the Dhan gate

- Workflow: market_data; category: live-PERFORMANCE
- Seen 4 time(s), first 2026-12-01, last 2026-12-24
- Fingerprint: `ca5cedb600ab6444`
- Root cause: The monitor raised a P2 on one chain.timing line with gate_ms over 15s. 22-24 Dec logged 2 to 6 such fetches a day, at the 5-minute tape ticks, while chain publishes kept a roughly 35s cadence and the live gate p95 stayed near 3s. One slow fetch is not a congested gate.
- Fix plan: In app/ci_agent/session_monitor.py, raise LIVE|logs.chain-gate-slow only after 3 slow fetches for that symbol inside 30 minutes. The per-symbol times live in the monitor state.
- Test plan: tests/test_ci_agent_monitor.py::test_lone_slow_gate_fetches_need_a_repeat_inside_30_min. Hand check: 09:30, 10:20, 10:45 leaves two inside the window and does not fire; 10:50 is the third and fires.
- Target files: `app/ci_agent/session_monitor.py`, `tests/test_ci_agent_monitor.py`
- Success metric: monitor ticks that flag one isolated chain.timing line (baseline 1, expect down, min sample 1)
- Plan hash: `0c456b66b81d`
- Approved by admin at 2026-12-26T00:45:24+05:30 (fixer manual/dev-session)
- Promoted as v5.3.258 at 2026-12-26T00:51:08+05:30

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

### CI-0071 [P2] SENSEX expiry-day tick capture is partial (18 ticks, 15:29-15:29)

- Workflow: gamma_blast; category: completeness
- Seen 1 time(s), first 2026-12-24, last 2026-12-24
- Fingerprint: `3e627772d833adac`
- Root cause: 24-Dec blast-2026-12-24.log: the driver printed the wait at 12:55 and the SENSEX anchor, then nothing until the first heartbeat at 15:37, which archived 18 ticks. 17-Dec and 22-Dec printed a heartbeat within minutes of the anchor. The 12:55 log has no timestamps, and the wait was one time.sleep, so the log cannot say which call blocked. A no-tick watchdog inside the collector would not have run: the collector never connected.
- Fix plan: In scripts/run_blast_ticks.py, decide the expiry day from the scrip master before any Dhan call (NIFTY- must not match BANKNIFTY-), wait in steps that re-read the clock, stamp every log line, and if setup is not finished 300s after the freeze, dump every thread stack to the day log. Do not add a collector watchdog.
- Test plan: tests/test_blast_ticks.py: nearest_option_expiry on a four-row master returns NIFTY 2099-01-06 and BANKNIFTY 2099-01-01; the driver keeps only SENSEX on 2026-12-24; _sleep_until 100s ahead in 15s steps sleeps six 15s naps and one 10s nap. The real 2026-12-26 master returns NIFTY and BANKNIFTY 2026-12-29 and SENSEX 2026-12-31.
- Target files: `data/dhan_feed.py`, `scripts/run_blast_ticks.py`, `tests/test_blast_ticks.py`
- Success metric: minutes from the 13:00 freeze to the first blast tick heartbeat on the next expiry day (baseline 157, expect down, min sample 1)
- Plan hash: `6190a0378be1`
- Approved by admin at 2026-12-26T00:45:24+05:30 (fixer manual/dev-session)
- Promoted as v5.3.258 at 2026-12-26T00:51:08+05:30
