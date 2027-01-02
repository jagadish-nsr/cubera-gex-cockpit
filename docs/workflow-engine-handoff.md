# Workflow Engine — Dev Handoff, Evaluation Baseline & Promotion Checklist

> **PR:** [#24](https://github.com/jagadish-nsr/cubera-gex-cockpit/pull/24) (`feat/kailash-workflow-engine` → `dev`)  
> **Updated:** `2027-01-02 IST` (synced with `origin/dev` at `4f10a4c` / Paper-Ink Ledger Lattice UI)  
> **Diff footprint vs `origin/dev`:** `31 files changed` (isolated module; existing cockpit tabs untouched)

## 1. Scope & Guardrails (Hard Rules)
- **Decision-support only.** No auto-execution. No crypto.
- **Supported indices & active lots:** `NIFTY` (`65`, Tue weekly), `BANKNIFTY` (`30`, last Tue monthly-only), `SENSEX` (`20`, Thu weekly). Never revive retired `75 / 35 / 10` lots; never branch on `"NIFTY" in symbol` (always use `config.index_key`).
- **Single GEX convention:** `short_call_short_put` (call magnitude − put magnitude; POSITIVE = call-heavy, NEGATIVE = put-heavy). NSE hedging is unmeasured; OI lags.
- **Fail loud:** Never substitute Spot for missing/stale Futures; never fabricate GEX, IV, or OHLC.

## 2. What Ships in PR #24
- **Core backend (`workflow/`):** `models.py`, `detectors.py`, `engine.py`, `adapter.py`, `store.py`, `notifications.py`, `router.py`, `staircase.py`, `tpo30_and_ib.py`, `footprint_metrics.py`, `synthetic_wall.py`, `historical_loader.py`, `replay.py`.
- **Signed BS greeks:** `gex/bs.py` (0DTE / ex-0DTE gamma, vanna, charm, 25Δ skew using `365.25` day count, `T=0` post-`15:30`).
- **Minimal existing-file hooks:** `web_server.py` (startup 60s bg loop guarded by `app.state.wf_bg_started` and skipped when `COCKPIT_ROLE=ingest`, plus `/workflow` → `307 /#workflow` and `/workflow/guide`), `app/orderbook_tape.py` (SQLite WAL fallback on `last_trade_ltp_with_ts()` for `COCKPIT_INGEST_EXTERNAL=1` serve; 60s `prints_json` window lives in `workflow/adapter.py`), `app/durability.py`, `config.py` (workflow params), `.github/workflows/ci.yml`, `app/static/index.html`, `cockpit.js`, `desk_chrome.js`.
- **UI (Paper/Ink Ledger Lattice aligned):**
  - Left-rail nav button `#tab-btn-workflow` (`Workflow`) immediately below `Desk`.
  - Registered in `desk_chrome.js` (`TITLES`, `EYE`, `⌘K` palette).
  - `app/static/css/workflow.css?v=5` (loaded after `ledger.css?v=18`), `app/static/js/workflow.js?v=14` (loaded before `cockpit.js?v=7.43` for direct `/#workflow` boot), `desk_chrome.js?v=13`.
  - Plain-English `Simple` / `Pro` toggle (default `Simple`), 1-sentence "Right Now" headline, `?` tooltips, `Important Only` alert filter, searchable `? Quick Guide` drawer, embedded `Guide & Glossary` sub-tab, and standalone `/workflow/guide` (`app/static/workflow_guide.html`).
- **Scripts & Tests:**
  - `scripts/eval_workflow_efficiency.py` — read-only evaluator (alert hygiene, net-of-cost bps vs mirror placebo, filter ablation, risk ledger).
  - `scripts/sync_workflow_data.py` — read-only SQLite backup/copy from prod/dev (`--include-orderflow` optional).
  - `tests/test_workflow_engine.py` — 23 comprehensive tests covering detectors, migrations, holiday silence, elapsed stale debounce, sweep drift, flip guards, WAL real-print LTP age, frozen `T`/carry parity, cash-close TPO, and outcomes.

### Key Fixes Landed During Sandbox Evaluation (`2026-12-21` → `2027-01-02`)
- **P0/P1 & audit fixes:** split-brain bg thread fix, explicit `evidence["direction"]` on all signals, frozen-LTP guard, `POST_MARKET` `ret_eod` freeze, `classify_customer_archetype` kwargs fix, per-symbol warning throttle, `FP1`/`FP3` same-strike collision fallback, `0DTE` post-close `T=0`, multi-trade highest-severity exit verdict, UI race guards.
- **Composite PK migration (`6376bb3`):** `workflow_flight_plans` migrated safely from `(plan_id)` → **`(plan_id, session_date)`** + `idx_wf_fp_sym_date` (automatic one-time rebuild on startup preserving existing rows).
- **Room-to-target wall guard (`6376bb3` → `08b701a`):** `flip_momentum_down/up` now require `>= 1.0 × level_proximity_pts` room to Put/Call Wall (`15 / 35 / 45 pts`), block flip-level jumps (`> 2.0 × flip_hysteresis_pts`), and cap chase distance (`max(2.5 × flip_hysteresis_pts, 1.5 × level_proximity_pts)` = `25 / 62.5 / 75 pts`).
- **Weekend/holiday silence (`08b701a`):** `is_trading_day()` early-returns before phase, feed-stale, and charm alerts.
- **Elapsed-time stale debounce (`08b701a` → `3178c3d`):** Safety halting (`FUT_STALE` / `HALTED`) is still **immediate on tick 1**; `CRITICAL futures_feed_stale` waits for `90s` elapsed stale time (`futures_stale_since`, poll-rate independent) or missing futures.
- **True 6-bar sweep hold + drift guard + FP target-zone expiry (`08b701a`):** Eliminates bar-1 double count (`6 × 5m = 30 min`), skips late `sweep_confirm_*` signals drifting `> 2.5 × level_proximity_pts`, and expires `VALIDATED` Flight Plans once price already reached target or extended `> 2.5 × level_proximity_pts`.

## 3. Baseline Evaluation Metrics (Through `2027-01-02`, Pre-Merge on `8655`)

### Alert Hygiene
| Date | Total | `/Idx` | `SIG+ACT` | Dups | `Fut S:R` | `Opt S:R` | `FP v/i/t` | Notes |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| `2026-12-21` | `1147` | `382.3` | `4.5%` | `25` | `789:0` | `12:0` | `1/6/0` | Day 1 pre-hygiene baseline |
| `2026-12-22` | `490` | `163.3` | `28.0%` | `0` | `59:87` | `42:0` | `7/7/0` | P0/P1 dedupe + cooldowns |
| `2026-12-23` | `173` | `57.7` | `38.7%` | `0` | `16:16` | `3:3` | `5/6/0` | Clean ratio (`1:1` S:R) |
| `2026-12-24` | `165` | `55.0` | `32.1%` | `0` | `19:19` | `3:3` | `2/8/0` | Clean ratio |
| `2026-12-29` | `197` | `65.7` | `38.6%` | `0` | `18:17` | `8:5` | `6/8/0` | Monthly expiry; host slept `11:47` |
| `2026-12-31` | `539` | `179.7` | `34.0%` | `0` | `86:86` | `3:3` | `3/6/1` | SX expiry; first live `FP3` trigger; flaps motivated `08b701a` debounce |
| `2027-01-01` | `75` | `25.0` | `18.7%` | `0` | `3:0` | `3:3` | `0/0/0` | `8655` had empty Dhan charts (`gate_wait_cap` — fixed in `dev` `324b5d4`) |
| `2027-01-02` | `9` | `3.0` | `11.1%` | `0` | `1:0` | `1:0` | `0/0/0` | Sat pre-fix alerts; pinned at `9` after `08b701a` restart |

### Signal Outcomes (`32 / 100` Stage 5B Gate, Net of Indian Costs vs Mirror Placebo)
| Signal | `n` | `+15m` WR / net (mirror) | `+30m` WR / net (mirror) | `EOD` WR / net (mirror) |
|---|---:|---:|---:|---:|
| `candle_poc_drop_trap` | `12` | **`72.7%` / `+6.1 bps` (`-7.7`)** | **`81.8%` / `+12.2 bps` (`-13.8`)** | `58.3%` / `+2.6 bps` (`-4.1`) |
| `flip_momentum_down` | `13` | `18.2%` / `-8.1 bps` (`+6.4`) | `22.2%` / `-9.7 bps` (`+8.0`) | `23.1%` / `-39.4 bps` (`+37.8`) |
| `sweep_confirm_PD_VAH` | `3` | `50.0%` / `-3.6 bps` (`+2.1`) | `100.0%` / `+6.2 bps` (`-7.6`) | `33.3%` / `-7.6 bps` (`+6.1`) |
| `sweep_confirm_PD_VAL` | `2` | `50.0%` / `-13.2 bps` (`+11.7`) | `0.0%` / `-23.1 bps` (`+21.6`) | `100.0%` / `+1.6 bps` (`-3.1`) |
| `flip_momentum_up` | `1` | `0.0%` / `-6.2 bps` (`+4.5`) | `0.0%` / `-12.0 bps` (`+10.3`) | `100.0%` / `+11.7 bps` (`-13.4`) |
| `fp_trg_NIFTY-FP3` | `1` | `100.0%` / `+3.2 bps` (`-4.7`) | `100.0%` / `+6.8 bps` (`-8.2`) | `0.0%` / `-24.6 bps` (`+23.2`) |

**Filter ablation:** `bo_blocked_charm` (`n=30`, `+30m` raw `-5.9 pts`), `bo_blocked_charm_up` (`n=9`, `+30m` raw `+23.8 pts`), `bo_blocked_charm_dn` (`n=1`, `+90.0 pts`).  
**Risk ledger:** `workflow_trades = 0`.

## 4. Deploy & Smoke-Check Runbook (On `dev` After Merging PR #24)
1. Merge PR #24 into `dev` and restart the `dev` server (`8650`).
   - Do **not** run two live Workflow Engine background loops against the same `data/journal/workflow_engine.db` (keep `8655` stopped once `dev` takes over).
2. Confirm startup log shows:
   - `Started Workflow Engine background loop (60s) on active app instance` **exactly once** (`BG_LOOP_COUNT=1`).
   - Zero `ERROR` / `Traceback` lines.
3. Verify schema migration on `dev`'s `data/journal/workflow_engine.db`:
   - `PRAGMA table_info(workflow_flight_plans)` shows `pk=1` on `plan_id` and `pk=2` on `session_date` (automatic one-time migration preserves existing rows).
   - Optional: copy sandbox `data/journal/workflow_engine.db` history (`32` signal outcomes + `2026-12-30..2027-01-01` Flight Plans) to `dev` while `dev` is stopped so the `n / 100` counter continues seamlessly instead of restarting at `0`.
4. Smoke-check HTTP endpoints on `dev`:
   - `GET /` (`200`), `GET /workflow` (`307 → /#workflow`), `GET /workflow/guide` (`200`)
   - `GET /static/css/workflow.css?v=5` (`200`), `GET /static/js/workflow.js?v=14` (`200`), `GET /static/js/desk_chrome.js?v=13` (`200`)
   - `GET /api/workflow/state?symbol=NIFTY` (`200`)
5. Hard-refresh browser on `/#workflow` and spot-check both Dark (Ink) and Light (Paper) Ledger Lattice themes, `⌘K → Workflow`, `Simple`/`Pro` toggle, and `Guide & Glossary` sub-tab.

## 5. TO-DOs & Next Steps (Continue Directly on `dev` → Promote to `prod`)

### Immediate (Week of `2027-01-04`, Monday Open)
- [ ] **Carry over or start fresh `workflow_engine.db`:** decide whether to copy the `32` sandbox outcomes from `cubera-gex-cockpit-agy/data/journal/workflow_engine.db` into `dev` before Monday `09:00 IST` (recommended, so Stage 5B gate stays at `32 / 100`).
- [ ] **Verify `08b701a` live on `dev`:**
  - Confirm `futures_feed_stale/recovered` drops sharply from `86:86` (2-tick debounce) while `FUT_STALE` still halts Gate 1/3 immediately.
  - Confirm weekend/holiday silence (`0` alerts on Sat/Sun/NSE holidays).
  - Confirm `sweep_confirm_*` fires only within `2.5 × prox` of the swept level (`sweep_extended_*` catches late drifts) and holds full `6 × 5m` bars.
  - Confirm `flip_momentum_down/up` no longer chase `> 25 / 62.5 / 75 pts` past Flip or fire with `< 1.0 × prox` room to the Put/Call Wall.
- [ ] **Confirm `dev` `324b5d4` fixes Dhan chart stalls:** watch that `forced sync returned False` / `gate_wait_cap` does not recur and all 3 indices record full `09:15–15:30` tape.
- [ ] **Verify `SENSEX` pre-market snapshot freshness:** on `2026-12-31`, `SENSEX` had `0` Flight Plans because its cached snapshot was stale (`2026-12-29`). Confirm `dev` seeds all `12` plans (`4` per index) every morning.
- [ ] **Exercise the Exit Monitor & Monte Carlo cone:** paper-register `1–2` trades/day via the Workflow tab so `workflow_trades` moves off `0` and live exit verdicts (`HOLD` / `EXIT` / `+Vanna` override) + `BOOTSTRAP_1000` cone are verified end-to-end.
- [ ] **Visually review Ledger Lattice parity:** check card padding, `Simple`/`Pro` headline contrast, Outcomes table, and `/workflow/guide` in both Ink (dark) and Paper (light) modes on `dev`.

### Data Accumulation & Promotion Gate (`dev` → `prod`)
- [ ] **Reach `n ≥ 100` signals** (currently `32 / 100`) running `scripts/eval_workflow_efficiency.py` weekly.
- [ ] **Stage 5B Statistical Tuning (only once `n ≥ 100`):**
  - Evaluate whether to keep, tighten, or demote `flip_momentum_down` to `WARNING`/watch-only (currently `n=13`, `-39.4 bps` net EOD vs `+37.8 bps` mirror; re-measure strictly post-`08b701a`!).
  - Validate `candle_poc_drop_trap` (strongest current setup: `n=12`, `+30m 81.8% WR / +12.2 bps net`).
  - Re-check `bo_blocked_charm_up` (`n=9`, `+30m` raw `+23.8 pts`) for whether the directional charm block is overly aggressive on upside breaks.
  - Validate `sweep_confirm_PD_VAH/VAL` precision post-`08b701a` drift guard.
- [ ] **Pre-promote to `prod` checklist:**
  - `pytest tests/test_workflow_engine.py tests/test_fixture_gex.py tests/test_ledger_ui_live.py tests/test_dhan_token_renew.py` green.
  - Note: `prod` owns Dhan's `twentydepth` WebSocket lease — once on `prod`, `20L_MBP` depth features will automatically receive live 20-level snapshots (validate zero latency/CPU regression on `prod` orderflow tape!).
  - Confirm `workflow_engine.db` WAL/backup inclusion in `prod` backup-restore routines (`docs/backup-restore.md`).
  - Confirm `workflow_flight_plans` composite PK check on `prod` post-restart.

### Known External Blockers / Pre-Existing Notes (Not PR #24 Regressions)
- **`20L_MBP` depth lease on `dev` (`8650`/`8655`):** `prod` (`8640`) owns Dhan's `twentydepth` socket; dev stays `UNAVAILABLE` / degraded by design until promoted.
- **`ETH/RTH` GIFT Nifty feed:** not connected (overnight session context limited to available `dhan_futures` / pre-open digests).
- **252-day `iv_rank` history:** absent; `open_atm_iv` logging is now accumulating daily in `workflow_session_state`.
- **Pre-existing `dev` test failure (2027 rollover):** `tests/test_trade_ideas.py::test_save_or_update_recommendation_new_and_existing` fails on hardcoded `assert saved_ts.startswith("2026-")` now that clock is `2027-01-02`. Fix separately on `dev` (not touched in PR #24).

## 6. Useful Commands
```bash
# Run efficiency evaluator (read-only)
.venv/bin/python scripts/eval_workflow_efficiency.py

# Run workflow + Ledger UI + fixture + token-renew tests
.venv/bin/pytest tests/test_workflow_engine.py tests/test_fixture_gex.py tests/test_ledger_ui_live.py tests/test_dhan_token_renew.py -v

# Verify composite PK on workflow_flight_plans
.venv/bin/python -c "import sqlite3; print(sqlite3.connect('data/journal/workflow_engine.db').execute('PRAGMA table_info(workflow_flight_plans)').fetchall())"
```
