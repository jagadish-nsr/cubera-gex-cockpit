# Weekly postmortem 2026-W51 (DRAFT)

Window 2026-12-14 to 2026-12-18. Generated 2026-12-19T10:00:05+05:30. Narrative source: `template`. Metrics are deterministic; the narrative is a draft until reviewed.

## Narrative (draft)

Week 2026-W51: 5 of 5 trading days were evaluated and the monitor ran on 5. Session readiness burn averaged 18.83 percent with a worst day of 93.33 percent against the 1 percent postmortem trigger. Workflow pass rate was 69.6 percent over 46 scored cells. Backlog movement: 21 proposed, 0 approved, 0 promoted, 0 fix failures, 9 regressions and 0 rollbacks. Postmortems were written for CI-0002, CI-0003, CI-0008, CI-0020, CI-0022, CI-0023, CI-0024, CI-0025. Chronic issues: CI-0002, CI-0003, CI-0005, CI-0008, CI-0010, CI-0018, CI-0019, CI-0020, CI-0024, CI-0029, CI-0030, CI-0032, CI-0035, CI-0036. Insufficient history for the trend comparison.

## Quality metrics

| Metric | Value |
|---|---|
| Sessions evaluated / trading days | 5 / 5 |
| Monitor ran on | 5 days |
| Readiness burn mean / worst (%) | 18.83 / 93.33 |
| Ready minutes / unobserved minutes | 1421 / 40 |
| Chain max age (s) | {'BANKNIFTY': 360.3, 'NIFTY': 364.6, 'SENSEX': 364.6} |
| Gate wait p95 across ticks, p50 / p95 (ms) | 3138.2 / 3550.7 |
| Circuit-open ticks / watchdog restarts | 0 / 0 |
| Workflow pass rate (%) | 69.6 |
| Alert lag mean / max (s) | 0.0 / 0.0 |
| Throughput | {'proposed': 21, 'approved': 0, 'promoted': 0, 'fix_failed': 0, 'regression': 9, 'verified': 0, 'rollbacks': 0} |
| Decision accuracy and speed | not_measured: the decision ledger (recompute, latency, cross-surface) is not built yet |
| Trend | insufficient history |

### Workflow health matrix

| Workflow | 2026-12-14 | 2026-12-15 | 2026-12-16 | 2026-12-17 | 2026-12-18 | Pass % |
|---|---|---|---|---|---|---|
| commentary | PASS | PASS | PASS | PASS | PASS | 100.0 |
| gamma_blast | N/A | PASS | N/A | PASS | N/A | 100.0 |
| go_paper | PASS | ERROR | PASS | PASS | PASS | 100.0 |
| log_errors | PASS | PASS | PASS | PASS | PASS | 100.0 |
| market_data | FAIL | PASS | PASS | PASS | PASS | 80.0 |
| order_flow | FAIL | FAIL | WARN | WARN | WARN | 0.0 |
| premarket | PASS | PASS | PASS | PASS | PASS | 100.0 |
| recommendations | FAIL | WARN | PASS | WARN | PASS | 40.0 |
| target_engine | N/A | N/A | N/A | N/A | N/A | None |
| topology | FAIL | FAIL | FAIL | FAIL | WARN | 0.0 |
| watch | PASS | PASS | PASS | PASS | PASS | 100.0 |

## Recurring and chronic issues

- recurring CI-0002 on 2026-12-15, 2026-12-16: Dhan rate-gate wait p50 is 29.9s (limit 5s)
- recurring CI-0005 on 2026-12-14, 2026-12-15, 2026-12-17, 2026-12-18: /api/cockpit-data logged 536 slow responses in one session
- recurring CI-0010 on 2026-12-14, 2026-12-15, 2026-12-16, 2026-12-17, 2026-12-18: The Sentinel stream went silent and was resynced 20 times
- recurring CI-0019 on 2026-12-14, 2026-12-15, 2026-12-16, 2026-12-17, 2026-12-18: Burst of slow HTTP responses
- recurring CI-0024 on 2026-12-14, 2026-12-15: SENSEX-FUT has 287 of 376 in-session 1m bars (last 14:01)
- recurring CI-0029 on 2026-12-14, 2026-12-15: Spot WebSocket feed is silent or disconnected
- recurring CI-0032 on 2026-12-14, 2026-12-15, 2026-12-16, 2026-12-17, 2026-12-18: Sentinel 1m tape is behind the expected bar count
- recurring CI-0039 on 2026-12-15, 2026-12-17: One refusal reason explains 67% of 140 refusals
- recurring CI-0044 on 2026-12-14, 2026-12-17: BANKNIFTY spot is older than 45s
- recurring CI-0045 on 2026-12-14, 2026-12-17: SENSEX spot is older than 45s
- recurring CI-0046 on 2026-12-14, 2026-12-17: NIFTY spot is older than 45s
- recurring CI-0047 on 2026-12-14, 2026-12-17: NIFTY chain publishing paused for 6 min inside the session
- recurring CI-0048 on 2026-12-14, 2026-12-17: BANKNIFTY chain publishing paused for 6 min inside the session
- recurring CI-0049 on 2026-12-14, 2026-12-17: SENSEX chain publishing paused for 6 min inside the session
- recurring CI-0050 on 2026-12-14, 2026-12-15: /api/session-commentary logged 1362 slow responses in one session
- recurring CI-0063 on 2026-12-14, 2026-12-15: /api/market-intel logged 937 slow responses in one session
- recurring CI-0066 on 2026-12-17, 2026-12-18: /api/strike-heatmap logged 254 slow responses in one session
- recurring CI-0067 on 2026-12-17, 2026-12-18: /api/orderflow-insights logged 204 slow responses in one session
- chronic CI-0002 in 4 weeks since 2026-11-26 (REGRESSION): Dhan rate-gate wait p50 is 29.9s (limit 5s)
- chronic CI-0003 in 3 weeks since 2026-11-26 (REGRESSION): 204 minutes were CHAIN_DEGRADED but still reported ready
- chronic CI-0005 in 4 weeks since 2026-11-26 (DEFERRED): /api/cockpit-data logged 536 slow responses in one session
- chronic CI-0008 in 3 weeks since 2026-11-26 (REGRESSION): SENSEX tape has 32 of ~76 rows (last 13:04)
- chronic CI-0010 in 4 weeks since 2026-11-26 (REGRESSION): The Sentinel stream went silent and was resynced 20 times
- chronic CI-0018 in 3 weeks since 2026-11-30 (PLANNED): SENSEX tape carries 1 rows flagged stale
- chronic CI-0019 in 3 weeks since 2026-11-30 (REGRESSION): Burst of slow HTTP responses
- chronic CI-0020 in 3 weeks since 2026-12-01 (PLANNED): Readiness SLO breached: 154/361 minutes not ready (42.7%)
- chronic CI-0024 in 3 weeks since 2026-12-01 (REGRESSION): SENSEX-FUT has 287 of 376 in-session 1m bars (last 14:01)
- chronic CI-0029 in 3 weeks since 2026-12-01 (PLANNED): Spot WebSocket feed is silent or disconnected
- chronic CI-0030 in 3 weeks since 2026-12-01 (PLANNED): Readiness is false during the session
- chronic CI-0032 in 3 weeks since 2026-12-01 (REGRESSION): Sentinel 1m tape is behind the expected bar count
- chronic CI-0035 in 3 weeks since 2026-12-01 (REGRESSION): SENSEX chain waited over 15s at the Dhan gate
- chronic CI-0036 in 3 weeks since 2026-12-03 (REGRESSION): SENSEX is serving a last-known-good book
- REGRESSION CI-0038 at 2026-12-14T16:05:06+05:30: recurred on 2026-12-14 after promotion at 2026-12-08T19:41:36+05:30
- REGRESSION CI-0008 at 2026-12-14T16:05:06+05:30: recurred on 2026-12-14 after promotion at 2026-12-02T22:47:54+05:30
- REGRESSION CI-0023 at 2026-12-14T16:05:06+05:30: recurred on 2026-12-14 after promotion at 2026-12-02T00:40:02+05:30
- REGRESSION CI-0024 at 2026-12-14T16:05:06+05:30: recurred on 2026-12-14 after promotion at 2026-12-11T00:03:39+05:30
- REGRESSION CI-0025 at 2026-12-14T16:05:06+05:30: recurred on 2026-12-14 after promotion at 2026-12-02T00:40:02+05:30
- REGRESSION CI-0040 at 2026-12-14T16:05:06+05:30: recurred on 2026-12-14 after promotion at 2026-12-08T19:41:36+05:30
- REGRESSION CI-0036 at 2026-12-14T16:05:06+05:30: recurred on 2026-12-14 after promotion at 2026-12-11T00:03:39+05:30
- REGRESSION CI-0031 at 2026-12-14T16:05:06+05:30: recurred on 2026-12-14 after promotion at 2026-12-02T00:40:02+05:30
- REGRESSION CI-0042 at 2026-12-14T16:05:06+05:30: recurred on 2026-12-14 after promotion at 2026-12-11T00:03:39+05:30

## Noise

- Live incidents: 31; alert precision 100.0%; flapping 5
- Rejections by reason: {'not a defect': 0, 'accepted risk': 0, 'duplicate': 0, 'other': 0}
- Low-severity items seen 3+ times and never actioned: []
- Notifications: {'by_severity': {'P1': 139, 'P0': 8, 'P2': 50, 'P3': 23}, 'repeats': 47, 'suppressed': 843, 'delivery_failures': 3, 'median_time_to_ack_s': None, 'acked': 0}

## Market outcomes (decision outcome, not an engineering metric)

Reported for context. Never scored as software quality.

```json
{
  "go_paper": {
    "2026-12-14": {
      "by_exit": {
        "SESSION_END": 3,
        "SPOT_INVAL": 9,
        "TARGET": 7
      },
      "by_symbol": {
        "BANKNIFTY": 5,
        "NIFTY": 8,
        "SENSEX": 6
      },
      "go_events": {
        "EMIT": 51
      },
      "late_entries": 0,
      "net_pnl_inr": -110.25,
      "open_from_earlier_days": 0,
      "open_today": 0,
      "same_second_duplicates": 0,
      "skips": {
        "auto:after_entry_cutoff": 2,
        "auto:book_nse_scrape": 9,
        "auto:lunch_chop": 11
      },
      "sub_rupee_buys": 0,
      "trades": 19,
      "wins": 9
    },
    "2026-12-15": {},
    "2026-12-16": {
      "by_exit": {
        "SPOT_INVAL": 9,
        "TARGET": 3,
        "TIME_STOP": 1,
        "TRAIL_STOP": 1
      },
      "by_symbol": {
        "BANKNIFTY": 5,
        "NIFTY": 6,
        "SENSEX": 3
      },
      "go_events": {
        "EMIT": 76,
        "STAGE": 2
      },
      "late_entries": 0,
      "net_pnl_inr": -16749.65,
      "open_from_earlier_days": 0,
      "open_today": 0,
      "same_second_duplicates": 0,
      "skips": {
        "auto:after_entry_cutoff": 2,
        "auto:counter_flow_bullish_leg": 1,
        "auto:lunch_chop": 6,
        "auto:opening_auto_fire_window": 7,
        "auto:same_side_cooldown": 8,
        "auto:same_side_open": 2
      },
      "sub_rupee_buys": 0,
      "trades": 14,
      "wins": 4
    },
    "2026-12-17": {
      "by_exit": {
        "HARD_STOP": 1,
        "SESSION_END": 2,
        "SPOT_INVAL": 12,
        "STALL_STOP": 1,
        "TARGET": 11,
        "TIME_STOP": 1,
        "TRAIL_STOP": 2
      },
      "by_symbol": {
        "BANKNIFTY": 12,
        "NIFTY": 12,
        "SENSEX": 6
      },
      "go_events": {
        "EMIT": 130,
        "STAGE": 5
      },
      "late_entries": 0,
      "net_pnl_inr": 7846.2,
      "open_from_earlier_days": 0,
      "open_today": 0,
      "same_second_duplicates": 0,
      "skips": {
        "auto:counter_flow_bullish_leg": 13,
        "auto:lunch_chop": 14,
        "auto:opening_auto_fire_window": 4,
        "auto:opposite_side_open": 1,
        "auto:premium_below_floor": 2,
        "auto:same_side_cooldown": 21,
        "auto:same_side_open": 4
      },
      "sub_rupee_buys": 0,
      "trades": 30,
      "wins": 16
    },
    "2026-12-18": {
      "by_exit": {
        "HARD_STOP": 1,
        "SESSION_END": 4,
        "SPOT_INVAL": 16,
        "TARGET": 10,
        "TRAIL_STOP": 1
      },
      "by_symbol": {
        "BANKNIFTY": 14,
        "NIFTY": 10,
        "SENSEX": 8
      },
      "go_events": {
        "EMIT": 57,
        "STAGE": 2
      },
      "late_entries": 0,
      "net_pnl_inr": -12563.8,
      "open_from_earlier_days": 0,
      "open_today": 0,
      "same_second_duplicates": 0,
      "skips": {
        "auto:after_entry_cutoff": 1,
        "auto:counter_flow_bullish_leg": 7,
        "auto:lunch_chop": 4,
        "auto:opening_auto_fire_window": 2,
        "auto:same_side_cooldown": 3
      },
      "sub_rupee_buys": 0,
      "trades": 32,
      "wins": 14
    }
  },
  "recommendations": {
    "2026-12-14": {
      "by_hour": {
        "10": 81,
        "11": 1,
        "12": 40
      },
      "by_status": {
        "EXPIRED": 118,
        "SL_HIT": 4
      },
      "last_trigger": "12:12",
      "refused": {
        "top_reasons": {
          "Missing session VWAP \u2014 ideas are not built on a spot proxy envelope.": 679
        },
        "total": 679,
        "vwap_refusals_after_open": 661
      },
      "stale_open_from_earlier_days": 0,
      "target_share_pct": 0.0,
      "triggered": 122
    },
    "2026-12-15": {
      "by_hour": {
        "09": 254,
        "10": 42,
        "11": 3,
        "12": 4,
        "13": 1,
        "14": 1,
        "15": 4
      },
      "by_status": {
        "EXPIRED": 241,
        "INVALIDATED": 18,
        "SL_HIT": 23,
        "TGT1_HIT": 13,
        "TGT2_HIT": 14
      },
      "last_trigger": "15:18",
      "refused": {
        "top_reasons": {
          "0DTE near book rolled off \u2014 walls/flip not named after expiry. Ideas resume on t": 29,
          "Missing ATM IV \u2014 ideas are not priced on a default 14% vol.": 52,
          "Missing call wall, put wall, or flip \u2014 ideas are not built on invented levels.": 8
        },
        "total": 89,
        "vwap_refusals_after_open": 0
      },
      "stale_open_from_earlier_days": 0,
      "target_share_pct": 54.0,
      "triggered": 309
    },
    "2026-12-16": {
      "by_hour": {
        "09": 281,
        "10": 2,
        "12": 52,
        "13": 1,
        "14": 6,
        "15": 7
      },
      "by_status": {
        "EXPIRED": 337,
        "INVALIDATED": 1,
        "SL_HIT": 1,
        "TGT1_HIT": 5,
        "TGT2_HIT": 5
      },
      "last_trigger": "15:24",
      "refused": {
        "top_reasons": {
          "0DTE near book rolled off \u2014 walls/flip not named after expiry. Ideas resume on t": 1
        },
        "total": 1,
        "vwap_refusals_after_open": 0
      },
      "stale_open_from_earlier_days": 0,
      "target_share_pct": 90.9,
      "triggered": 349
    },
    "2026-12-17": {
      "by_hour": {
        "09": 146,
        "10": 75,
        "11": 3,
        "12": 43,
        "13": 5,
        "14": 25
      },
      "by_status": {
        "EXPIRED": 244,
        "INVALIDATED": 18,
        "SL_HIT": 19,
        "TGT1_HIT": 11,
        "TGT2_HIT": 5
      },
      "last_trigger": "14:29",
      "refused": {
        "top_reasons": {
          "0DTE near book rolled off \u2014 walls/flip not named after expiry. Ideas resume on t": 29,
          "Capital preservation mode: No option setups currently achieve the minimum Score ": 7,
          "Missing ATM IV \u2014 ideas are not priced on a default 14% vol.": 73,
          "Missing call wall, put wall, or flip \u2014 ideas are not built on invented levels.": 18
        },
        "total": 127,
        "vwap_refusals_after_open": 0
      },
      "stale_open_from_earlier_days": 0,
      "target_share_pct": 45.7,
      "triggered": 297
    },
    "2026-12-18": {
      "by_hour": {
        "09": 167,
        "10": 84,
        "11": 59,
        "14": 2,
        "15": 14
      },
      "by_status": {
        "EXPIRED": 280,
        "INVALIDATED": 11,
        "SL_HIT": 10,
        "TGT1_HIT": 2,
        "TGT2_HIT": 23
      },
      "last_trigger": "15:27",
      "refused": {
        "top_reasons": {},
        "total": 0,
        "vwap_refusals_after_open": 0
      },
      "stale_open_from_earlier_days": 0,
      "target_share_pct": 71.4,
      "triggered": 326
    }
  }
}
```

## Postmortems

### CI-0002 [P1] Dhan rate-gate wait p50 is 29.9s (limit 5s)

- Status: REGRESSION; triggers: P1 item
- Impact: {'sessions': ['2026-12-15', '2026-12-16'], 'occurrences': 9, 'workflow': 'topology', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 0, 'first_alert_sent': False, 'note': 'post-session finding only'}
- Root cause: E1 shows ingest chain pulls are dominated by time blocked on the shared Dhan chain rate gate (p50 gate_ms 29892.7 over 1214 chain.timing events), not by slow HTTP. The three index background ingest loops align on the same wall-clock interval, so each cycle’s multi-call chain pull arrives as a synchronized burst and queues behind the same gate bucket; contention from parallel indices and any other process on the account turns that into sustained waits (E2 still shows p50 gate_ms 21721.4).
- Contributing factors: see backlog evidence
- What went well: the post-session evaluator caught it
- Action items: CI-0002
- Timeline (IST):

### CI-0003 [P1] 204 minutes were CHAIN_DEGRADED but still reported ready

- Status: REGRESSION; triggers: P1 item
- Impact: {'sessions': ['2026-12-14'], 'occurrences': 3, 'workflow': 'topology', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 0, 'first_alert_sent': False, 'note': 'post-session finding only'}
- Root cause: A chain in CHAIN_DEGRADED could still leave readiness ready, so the cockpit showed a degraded book as live.
- Contributing factors: see backlog evidence
- What went well: the post-session evaluator caught it
- Action items: CI-0003
- Timeline (IST):

### CI-0008 [P1] SENSEX tape has 32 of ~76 rows (last 13:04)

- Status: REGRESSION; triggers: P1 item
- Impact: {'sessions': ['2026-12-14'], 'occurrences': 3, 'workflow': 'market_data', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 0, 'first_alert_sent': False, 'note': 'post-session finding only'}
- Root cause: On 2 Dec the 5-minute fire wrote the tape row from the published book, then held .log_timeseries_ALL.lock while maybe_backfill_oi fetched a full-day 1-min option matrix. The prod timeseries log shows that pull taking 6-8 minutes per index (+bf13 to +bf18), and the next fires logging 'already running'. Each index kept 33 of ~76 rows, with gaps of 15-25 minutes, and the last rows still reached the close. This is not the 26 Nov blast-lock hold.
- Contributing factors: see backlog evidence
- What went well: the post-session evaluator caught it
- Action items: CI-0008
- Timeline (IST):

### CI-0020 [P1] Readiness SLO breached: 154/361 minutes not ready (42.7%)

- Status: PLANNED; triggers: P1 item
- Impact: {'sessions': ['2026-12-14'], 'occurrences': 4, 'workflow': 'topology', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 0, 'first_alert_sent': False, 'note': 'post-session finding only'}
- Root cause: E1 shows 154 of 361 session minutes not ready (burn 42.66%). Every one of those minutes is in mode FEED_DOWN (modes: FEED_DOWN 154, OK 207). degraded_but_ready is 0, so the readiness gate refused to call the system live during all 154 minutes, which is the correct fail-loud behavior. The SLO breach therefore reports a real market-data feed outage and not a defect in the SLO accounting. E1 does not show whether this was one continuous outage or many short ones, and it does not show why the feed went down. The cause is upstream of app/slo_monitor.py (feed or ingest), and no file I can name contains it. Within slo_monitor.py, the only gap I can verify from the source is that record_readiness_minute keeps a running streak but never records when an outage episode began or how many distinct episodes occurred. Operators therefore cannot tell one 154-minute outage from dozens of flaps. They also cannot tell whether the NOT_READY_STREAK_CRIT=3 alert fired once or repeatedly. I cannot honestly claim a code fix inside this file removes the outage.
- Contributing factors: see backlog evidence
- What went well: the post-session evaluator caught it
- Action items: CI-0020
- Timeline (IST):

### CI-0022 [P1] BANKNIFTY-FUT has 288 of 376 in-session 1m bars (last 14:03)

- Status: PLANNED; triggers: P1 item
- Impact: {'sessions': ['2026-12-14'], 'occurrences': 2, 'workflow': 'order_flow', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 0, 'first_alert_sent': False, 'note': 'post-session finding only'}
- Root cause: E1 shows the BANKNIFTY-FUT 1m tape is dense up to 14:03 (first 09:15, max_gap_min 2, so no large mid-session hole) and then stops. The 288-of-376 shortfall is almost entirely a missing tail, not scattered holes. The repair path for a stalled tape is the silence/trailing-gap watchdog (`_poll_silent_instruments` -> `_schedule_gap_resync` -> `sync_live_session(force=True)`). That watchdog is only armed by `_ensure_silence_watchdog()`, which is called from two places: `on_tick()` and the success path of `sync_live_session()`. Nothing arms it at process start. If the process restarted or the websocket died before any BANKNIFTY tick arrived, or an initial sync failed (empty frame, broker exception, early `return False`), the watchdog thread never exists. Nothing then notices or heals the trailing hole, so the tape stays frozen at 14:03 for the rest of the session. A second problem is that a failed or empty forced resync only logs at info or error level. It emits no `app.obs` event and sets no degraded flag, so the stale tape is not reported loudly (E1). I could not confirm from E1 alone that this is the actual trigger. It is the only path in this file where a trailing gap can persist with no healing attempt at all.
- Contributing factors: see backlog evidence
- What went well: the post-session evaluator caught it
- Action items: CI-0022
- Timeline (IST):

### CI-0023 [P1] NIFTY-FUT has 290 of 376 in-session 1m bars (last 14:04)

- Status: REGRESSION; triggers: P1 item
- Impact: {'sessions': ['2026-12-14'], 'occurrences': 2, 'workflow': 'order_flow', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 0, 'first_alert_sent': False, 'note': 'post-session finding only'}
- Root cause: E1 shows the NIFTY-FUT tape is contiguous from 09:15 to 14:04 (290 bars, max_gap_min 1) and then stops. So the shortfall against the 376 expected bars is a trailing stop, not scattered holes. The code has a self-deadlock that fits this pattern, although E1 alone cannot prove it. In `LiveSentinelManager.on_tick`, the whole completed-bar path runs inside `with _LOCK:`, and `_LOCK` is a non-reentrant `threading.Lock`. Inside that block, when `trailing_1m_gap_minutes(...) >= _GAP_RESYNC_MINUTES`, it calls `self._schedule_gap_resync(...)`. That method starts with `with _LOCK:` on the same thread, so it blocks forever while still holding `_LOCK`. This can happen when ticks resume after a pause of about 3 minutes or more, because the stale bar is emitted with a late `tick_dt`. After that, every later `on_tick` blocks on `_LOCK`. `_poll_silent_instruments` also blocks on its `with _LOCK:`, and `sync_live_session(force=True)` cannot claim its slot. The watchdog that exists to heal this exact case is frozen by the same lock. There is no error or log line, so the tape just stops. This breaks the 'fail loud, not silent' rule, and the cockpit would show a stale tape as if it were current.
- Contributing factors: see backlog evidence
- What went well: the post-session evaluator caught it
- Action items: CI-0023
- Timeline (IST):

### CI-0024 [P1] SENSEX-FUT has 287 of 376 in-session 1m bars (last 14:01)

- Status: REGRESSION; triggers: P1 item
- Impact: {'sessions': ['2026-12-14', '2026-12-15'], 'occurrences': 5, 'workflow': 'order_flow', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 0, 'first_alert_sent': False, 'note': 'post-session finding only'}
- Root cause: On 10 Dec, SENSEX-FUT finished 315/376 bars (last 15:30). Missing bars were mid-session 2–5 minute skips (61 holes, mostly 12:00–14:00), not a dead tip. Four silence_resync events had tick_age≈0 and trailing_gap=8. tip_owns required internal_gap>=8 before healing a live tip, so every 2–5 minute mid-window hole was ignored until the tip itself lagged 8 minutes. The 7 Dec floor that blocks a 2-minute thrash still stands.
- Contributing factors: see backlog evidence
- What went well: the post-session evaluator caught it
- Action items: CI-0024
- Timeline (IST):

### CI-0025 [P1] 483 recommendation cycles refused for a missing VWAP after the open

- Status: REGRESSION; triggers: P1 item
- Impact: {'sessions': ['2026-12-14'], 'occurrences': 2, 'workflow': 'recommendations', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 0, 'first_alert_sent': False, 'note': 'post-session finding only'}
- Root cause: 483 after-open idea cycles refused for a missing session VWAP between 09:15 and 10:38. The publisher was right to refuse. The bars were absent because the read-only process held the ticks and could not write them.
- Contributing factors: see backlog evidence
- What went well: the post-session evaluator caught it
- Action items: CI-0025
- Timeline (IST):

### CI-0029 [P1] Spot WebSocket feed is silent or disconnected

- Status: PLANNED; triggers: P1 item
- Impact: {'sessions': ['2026-12-14', '2026-12-15'], 'occurrences': 4, 'workflow': 'market_data', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 2, 'first_alert_sent': True, 'note': 'seen live by the monitor'}
- Root cause: E1 reports LIVE|readiness.feed-silence with reason feed_age_5639s (not ws_disconnected) across 176 monitor ticks and one flap, so the socket still looked connected while no tick arrived for roughly 94 minutes. Readiness correctly fails loud once age exceeds FEED_STALE_S; that is not the bug. In app/ws_spot_feed.py the recv loop treats WebSocketTimeoutException as continue and never checks last_tick_epoch age, and request_reconnect is only invoked from the token-refresh path in data/dhan.py. A connected-but-silent feed therefore stays degraded until something else resets it (E1 status_at_eval RESOLVED).
- Contributing factors: see backlog evidence
- What went well: the live monitor caught it
- Action items: CI-0029
- Timeline (IST):
  - 2026-12-01T09:16:10+05:30 first alert sent
  - 2026-12-01T09:16:10+05:30 first alert sent
  - 2026-12-14T09:55:31+05:30 LIVE|readiness.feed-silence opened (P1)
  - 2026-12-14T10:01:34+05:30 LIVE|readiness.feed-silence resolved
  - 2026-12-15T10:23:45+05:30 LIVE|readiness.feed-silence opened (P1)
  - 2026-12-15T12:41:08+05:30 LIVE|readiness.feed-silence resolved

### CI-0030 [P0] Readiness is false during the session

- Status: PLANNED; triggers: P0 item
- Impact: {'sessions': ['2026-12-14'], 'occurrences': 4, 'workflow': 'topology', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 1, 'first_alert_sent': True, 'note': 'seen live by the monitor'}
- Root cause: E1 shows readiness was false in the session with degrade_mode FEED_DOWN. The only reason recorded is feed_age_5639s, and the incident ran from 09:18:11 to 15:39:00 over 172 monitor ticks with 1 flap. That reason is not ws_disconnected, so the socket still looked connected but had delivered no tick for about 94 minutes. This is inferred from the reason string and the code, not observed directly. In `app/readiness.py`, `_feed_probe` and `_feed_probe_from_heartbeat` correctly flag the feed as not ok once the tick age passes FEED_STALE_S. That is the intended fail-loud behaviour, so the readiness probe is not the bug. The bug is that nothing recovers a silent socket. In `app/ws_spot_feed.py`, `request_reconnect` is only called from the token-refresh path in `data/dhan.py`. There is no watchdog for a connected socket that has stopped ticking while the market is open. A silent feed therefore stays down until something else resets it (E1 status_at_eval RESOLVED). One thing I could not determine is whether the 5639s age was a real Dhan outage or the WS thread being wedged. The evidence has only this single reason sample, with no per-tick feed ages.
- Contributing factors: see backlog evidence
- What went well: the live monitor caught it
- Action items: CI-0030
- Timeline (IST):
  - 2026-12-01T09:18:11+05:30 first alert sent
  - 2026-12-14T09:20:13+05:30 LIVE|readiness.not-ready opened (P0)
  - 2026-12-14T15:41:57+05:30 LIVE|readiness.not-ready resolved

### CI-0031 [P1] Ideas are blocked by a missing session VWAP

- Status: REGRESSION; triggers: P1 item
- Impact: {'sessions': ['2026-12-14'], 'occurrences': 2, 'workflow': 'recommendations', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 1, 'first_alert_sent': True, 'note': 'seen live by the monitor'}
- Root cause: The live monitor raised a missing-session-VWAP block while the read-only server was failing to write the futures bars the ideas need.
- Contributing factors: see backlog evidence
- What went well: the live monitor caught it
- Action items: CI-0031
- Timeline (IST):
  - 2026-12-01T09:19:13+05:30 first alert sent
  - 2026-12-14T09:18:11+05:30 LIVE|checklist.vwap_refuse_burn opened (P1)
  - 2026-12-14T10:47:54+05:30 LIVE|checklist.vwap_refuse_burn resolved

### CI-0036 [P1] SENSEX is serving a last-known-good book

- Status: REGRESSION; triggers: P1 item
- Impact: {'sessions': ['2026-12-14'], 'occurrences': 4, 'workflow': 'market_data', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 1, 'first_alert_sent': True, 'note': 'seen live by the monitor'}
- Root cause: On 10 Dec, SENSEX hit LIVE|readiness.lkgs-degraded for one tick at 14:54. Ingest logged gate_wait_cap_10.3s and published a ~37s book as LKGS-degraded. Same soft-skip path as CI-0042/CI-0043. The CI-0036 Sensex Dhan-retry plan already shipped as v5.3.208 and does not cover a gate yield.
- Contributing factors: see backlog evidence
- What went well: the live monitor caught it
- Action items: CI-0036
- Timeline (IST):
  - 2026-12-03T09:45:34+05:30 first alert sent
  - 2026-12-14T09:18:11+05:30 LIVE|readiness.lkgs-degraded|SENSEX opened (P1)
  - 2026-12-14T15:41:57+05:30 LIVE|readiness.lkgs-degraded|SENSEX resolved

### CI-0040 [P1] A book is coming from the NSE scrape, not Dhan

- Status: REGRESSION; triggers: P1 item
- Impact: {'sessions': ['2026-12-14'], 'occurrences': 2, 'workflow': 'market_data', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 1, 'first_alert_sent': True, 'note': 'seen live by the monitor'}
- Root cause: On 8 Dec, prod v5.3.212 logged 152 NIFTY egress.nse_fallback events from 09:17 to 15:39, every one HTTP 429, and 64 readiness minutes stayed ready in mode BOOK_NSE_SCRAPE. Bank Nifty and Sensex stayed on Dhan. fetch_chain records a 429 and, when that is the only expiry, raises immediately. _fetch_live_chain then scrapes NSE. The gate has already backed the next slot off. The scrape is a different book and readiness stays ready.
- Contributing factors: see backlog evidence
- What went well: the live monitor caught it
- Action items: CI-0040
- Timeline (IST):
  - 2026-12-08T09:18:11+05:30 first alert sent
  - 2026-12-14T09:15:10+05:30 LIVE|readiness.nse-fallback opened (P1)
  - 2026-12-14T15:41:57+05:30 LIVE|readiness.nse-fallback resolved

### CI-0042 [P1] NIFTY is serving a last-known-good book

- Status: REGRESSION; triggers: P1 item
- Impact: {'sessions': ['2026-12-14'], 'occurrences': 2, 'workflow': 'market_data', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 1, 'first_alert_sent': True, 'note': 'seen live by the monitor'}
- Root cause: E1 is the session monitor seeing NIFTY briefly published as LIVE|readiness.lkgs-degraded (1 tick, then RESOLVED). In the live path, a Dhan /optionchain gate wait past the 8s cap raises DhanChainYield(gate_wait_cap_…); load_dashboard then falls through to LKGS get_degraded_snapshot when no fresh owner-published book is returned, and live_fetcher publishes that frozen copy. The loop/_persist_pickle also restamps fetched to wall-clock now, so probe age_s can look nearly live (E1 age_s) while the book content is last-known-good. Fail-loud tags mostly work; the defect is turning a brief owner gate yield into a DATA_TRUTH degraded publish instead of keeping the prior fresh live book.
- Contributing factors: see backlog evidence
- What went well: the live monitor caught it
- Action items: CI-0042
- Timeline (IST):
  - 2026-12-10T13:03:33+05:30 first alert sent
  - 2026-12-14T10:00:34+05:30 LIVE|readiness.lkgs-degraded|NIFTY opened (P1)
  - 2026-12-14T10:02:34+05:30 LIVE|readiness.lkgs-degraded|NIFTY resolved

### CI-0044 [P1] BANKNIFTY spot is older than 45s

- Status: PLANNED; triggers: P1 item
- Impact: {'sessions': ['2026-12-14', '2026-12-17'], 'occurrences': 3, 'workflow': 'market_data', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 2, 'first_alert_sent': True, 'note': 'seen live by the monitor'}
- Root cause: BANKNIFTY index-spot ticks went quiet while futures ticks on the same socket kept refreshing spot_ticker freshness. In push_ws_tick, a fut-only update still sets ws_at/at and can re-persist the compiled quote, so the REST index-OHLC fallback (gated on ws_at quiet for 10s) never runs and the frozen ohlc.as_of stays in session_snapshots. EXTERNAL readiness then ages that SQLite print in _spot_from_sqlite. E1 matches exactly: LIVE|readiness.spot-stale|BANKNIFTY with source=sqlite, age_s=6699.0 from first_seen through last_seen, flaps=4, ticks=91, RESOLVED at eval. The alert is correct fail-loud behavior; the defect is the fut-only freshness mask that blocks rescue.
- Contributing factors: see backlog evidence
- What went well: the live monitor caught it
- Action items: CI-0044
- Timeline (IST):
  - 2026-12-11T13:45:49+05:30 first alert sent
  - 2026-12-11T13:45:49+05:30 first alert sent
  - 2026-12-14T09:54:30+05:30 LIVE|readiness.spot-stale|BANKNIFTY opened (P1)
  - 2026-12-14T10:02:34+05:30 LIVE|readiness.spot-stale|BANKNIFTY resolved
  - 2026-12-17T14:24:49+05:30 LIVE|readiness.spot-stale|BANKNIFTY opened (P1)
  - 2026-12-17T15:14:46+05:30 LIVE|readiness.spot-stale|BANKNIFTY resolved

### CI-0045 [P1] SENSEX spot is older than 45s

- Status: PLANNED; triggers: P1 item
- Impact: {'sessions': ['2026-12-14', '2026-12-17'], 'occurrences': 3, 'workflow': 'market_data', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 2, 'first_alert_sent': True, 'note': 'seen live by the monitor'}
- Root cause: Not a SENSEX token/exchange bug. FUT (and OI-only) ticks call push_ws_tick(sym, fut=...) and bump the shared ws_at/at clocks even when IDX_I ohlc is frozen; REST fallback only overwrites after ≥10s of ws silence, so frozen ohlc.as_of keeps getting re-persisted and EXTERNAL readiness ages SQLite spot past 45s (E1: source=sqlite, age_s=6825.4, flaps=6 over ~2h). Same-day NIFTY/BANKNIFTY twins show a shared path failure.
- Contributing factors: see backlog evidence
- What went well: the live monitor caught it
- Action items: CI-0045
- Timeline (IST):
  - 2026-12-11T13:46:51+05:30 first alert sent
  - 2026-12-11T13:46:51+05:30 first alert sent
  - 2026-12-14T09:54:30+05:30 LIVE|readiness.spot-stale|SENSEX opened (P1)
  - 2026-12-14T10:02:34+05:30 LIVE|readiness.spot-stale|SENSEX resolved
  - 2026-12-17T14:14:50+05:30 LIVE|readiness.spot-stale|SENSEX opened (P1)
  - 2026-12-17T15:05:13+05:30 LIVE|readiness.spot-stale|SENSEX resolved

### CI-0046 [P1] NIFTY spot is older than 45s

- Status: PLANNED; triggers: P1 item
- Impact: {'sessions': ['2026-12-14', '2026-12-17'], 'occurrences': 3, 'workflow': 'market_data', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 2, 'first_alert_sent': True, 'note': 'seen live by the monitor'}
- Root cause: Futures-only WS ticks call push_ws_tick(fut=...) and bump ws_at/at, which keeps the feed looking live and blocks the REST fallback (ws_at never ages past 10s). Snapshots keep being re-saved with the frozen index ohlc.as_of, so EXTERNAL readiness ages sqlite as_of and correctly fails loud. E1 matches that path: source=sqlite, age_s multi-thousand (freeze near the afternoon blip), flaps while futures still tick, RESOLVED only when a real spot print returned.
- Contributing factors: see backlog evidence
- What went well: the live monitor caught it
- Action items: CI-0046
- Timeline (IST):
  - 2026-12-11T13:51:53+05:30 first alert sent
  - 2026-12-11T13:51:53+05:30 first alert sent
  - 2026-12-14T09:54:30+05:30 LIVE|readiness.spot-stale|NIFTY opened (P1)
  - 2026-12-14T10:02:34+05:30 LIVE|readiness.spot-stale|NIFTY resolved
  - 2026-12-17T14:14:50+05:30 LIVE|readiness.spot-stale|NIFTY opened (P1)
  - 2026-12-17T15:39:03+05:30 LIVE|readiness.spot-stale|NIFTY resolved

### CI-0047 [P1] NIFTY chain publishing paused for 6 min inside the session

- Status: PLANNED; triggers: P1 item
- Impact: {'sessions': ['2026-12-14', '2026-12-17'], 'occurrences': 2, 'workflow': 'topology', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 0, 'first_alert_sent': False, 'note': 'post-session finding only'}
- Root cause: E1 shows a 6-minute hole in NIFTY chain.published minutes inside an otherwise continuous cash window (09:15–15:30). CI cadence uses only chain.published; soft gate yield cannot alone create a 6-minute silence (gate wait caps at ~8s, and after CHAIN_STALE_S the loop still publishes a degraded book). The shared ingest process owns all live_fetcher loops; run_prod.sh only restarts when the ingest PID dies, so a hung-alive ingest (heartbeat stale while kill -0 still succeeds) or a multi-minute owner-down window stops every index from publishing until something external recovers. Suggested check 'ingest heartbeat' matches; 'Dhan rate gate' is ruled out as the sole cause.
- Contributing factors: see backlog evidence
- What went well: the post-session evaluator caught it
- Action items: CI-0047
- Timeline (IST):

### CI-0048 [P1] BANKNIFTY chain publishing paused for 6 min inside the session

- Status: PLANNED; triggers: P1 item
- Impact: {'sessions': ['2026-12-14', '2026-12-17'], 'occurrences': 2, 'workflow': 'topology', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 0, 'first_alert_sent': False, 'note': 'post-session finding only'}
- Root cause: E1 shows BANKNIFTY chain.published went silent for max_gap_min 6 inside a session that still spanned first 09:15 to last 15:30. That length of hole is an ingest-owner publish outage, not a BANKNIFTY-only Dhan rate-gate stall: only live_fetcher._loop in the ingest process emits chain.published, so when that owner is down, restarting, or its loop is not completing a publish path, BANKNIFTY cadence stops. Soft gate yields already raise around the wait cap and either keep a fresh prior (chain.yield_kept_prior) for at most CHAIN_STALE_S or publish a degraded book—so the rate gate alone cannot open a 6-minute silence of publishes. The topology check list (Dhan rate gate, ingest heartbeat) correctly points at owner liveness beside the gate.
- Contributing factors: see backlog evidence
- What went well: the post-session evaluator caught it
- Action items: CI-0048
- Timeline (IST):

### CI-0049 [P1] SENSEX chain publishing paused for 6 min inside the session

- Status: PLANNED; triggers: P1 item
- Impact: {'sessions': ['2026-12-14', '2026-12-17'], 'occurrences': 2, 'workflow': 'topology', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 0, 'first_alert_sent': False, 'note': 'post-session finding only'}
- Root cause: E1's SENSEX max_gap_min=6 is a mid-session ingest dead window (suggested: ingest heartbeat), not a SENSEX-only Dhan rate-gate or phase-offset bug. Phase stagger and gate_wait_cap are seconds-scale and cannot alone open a 6-minute hole. run_prod.sh only respawns ingest when the PID is dead; a hung-but-alive ingest after arming stops chain.published (and ages the heartbeat) until something external kills it. Readiness fails loud on ingest_heartbeat_stale but nothing heals publishing.
- Contributing factors: see backlog evidence
- What went well: the post-session evaluator caught it
- Action items: CI-0049
- Timeline (IST):

### CI-0056 [P1] Ideas are blocked by a missing session VWAP

- Status: PLANNED; triggers: P1 item
- Impact: {'sessions': ['2026-12-14'], 'occurrences': 1, 'workflow': 'recommendations', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 1, 'first_alert_sent': True, 'note': 'seen live by the monitor'}
- Root cause: E1’s ideas_vwap blackout (count=0 vwap_blackout from 09:16 until resolve ~10:38) is correct refuse: Ideas require latest_bar.vwap from {SYM}-FUT 1m bars and never invent VWAP from spot. On 2026-12-14 NF/BN-FUT first bars were only at 10:38 (cash tape from 09:15). Two heal gaps cause that empty FUT tape to stay empty: (1) the silence watchdog is only armed from FUT on_tick or a successful sync_live_session, so cash-only ticks never start it; (2) _poll_silent_instruments sets trail_gap=0 when bars is empty and silent_sec=0 when never-ticked, and the cold-start comment explicitly skips resync until ‘normal session sync’, which itself only runs on the first FUT tick. No FUT WS ticks ⇒ no sync ⇒ no VWAP ⇒ Ideas stay dark until mid-session promote/WS recovery.
- Contributing factors: see backlog evidence
- What went well: the live monitor caught it
- Action items: CI-0056
- Timeline (IST):
  - 2026-12-14T09:16:10+05:30 LIVE|checklist.ideas_vwap opened (P1)
  - 2026-12-14T09:16:10+05:30 first alert sent
  - 2026-12-14T10:40:47+05:30 LIVE|checklist.ideas_vwap resolved

### CI-0057 [P1] SENSEX chain has not published for over 120s

- Status: PLANNED; triggers: P1 item
- Impact: {'sessions': ['2026-12-14'], 'occurrences': 1, 'workflow': 'market_data', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 1, 'first_alert_sent': True, 'note': 'seen live by the monitor'}
- Root cause: E1 is a real SENSEX publish stall, not a false alert: the session monitor saw a non-degraded published book age past the readiness chain-stale gate (reason chain_age_137s, age_s 137.1) and correctly fired LIVE|readiness.chain-gap|SENSEX for one flap across two ticks (flaps 1, ticks 2) from first_seen near the open through last_seen mid-session, then RESOLVED when a fresh publish landed. In live_fetcher._loop, soft misses (yield_kept_prior skip or chain.failed) still set served to the grid stamp, so the next attempt waits a full phase interval instead of retrying soon; that leaves the last good SENSEX book aging until readiness reports chain_age_* and the desk must fail loud.
- Contributing factors: see backlog evidence
- What went well: the live monitor caught it
- Action items: CI-0057
- Timeline (IST):
  - 2026-12-14T09:17:11+05:30 LIVE|readiness.chain-gap|SENSEX opened (P1)
  - 2026-12-14T09:17:11+05:30 first alert sent
  - 2026-12-14T11:47:44+05:30 LIVE|readiness.chain-gap|SENSEX resolved

### CI-0058 [P1] NIFTY chain has not published for over 120s

- Status: PLANNED; triggers: P1 item
- Impact: {'sessions': ['2026-12-14'], 'occurrences': 1, 'workflow': 'market_data', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 1, 'first_alert_sent': True, 'note': 'seen live by the monitor'}
- Root cause: E1 is a real LIVE|readiness.chain-gap|NIFTY: the NIFTY chain probe aged to age_s 364.6 (reason chain_age_364s), held across ticks=5 with flaps=0 from first_seen through last_seen, then RESOLVED. The fingerprint is chain-gap, not lkgs-degraded, so the published book grew past the over-120s stale threshold without a replacement publish and without a degraded tag. Soft gate yield alone cannot leave age at E1's level while the owner loop is healthy: yield_kept_prior only keeps a prior while under CHAIN_STALE_S, and past that the loop must publish fresh or fail-loud degraded. Age reaching E1's age_s means the ingest owner did not complete a NIFTY publish path for that whole window. Readiness and the session monitor failed loud correctly; run_prod.sh only respawns ingest when the PID is dead, so a hung-alive owner (or a multi-minute owner-down window) leaves chain age climbing until something external recovers—matching E1's RESOLVED end.
- Contributing factors: see backlog evidence
- What went well: the live monitor caught it
- Action items: CI-0058
- Timeline (IST):
  - 2026-12-14T09:55:31+05:30 LIVE|readiness.chain-gap|NIFTY opened (P1)
  - 2026-12-14T09:55:31+05:30 first alert sent
  - 2026-12-14T10:01:34+05:30 LIVE|readiness.chain-gap|NIFTY resolved

### CI-0059 [P0] Ingest heartbeat is stale

- Status: PLANNED; triggers: P0 item
- Impact: {'sessions': ['2026-12-14'], 'occurrences': 1, 'workflow': 'topology', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 1, 'first_alert_sent': True, 'note': 'seen live by the monitor'}
- Root cause: E1 is a true stale heartbeat (age_s past the 90s probe, reason ingest_heartbeat_stale, RESOLVED after a few minutes), not a false alert. In dual-process mode the heartbeat file is only started at the end of boot_broker_ingest_lanes, after spot warmup, premarket, dhan sync, rec/blast, and all three chain lanes arm synchronously. A mid-session ingest restart (session eval: promote churn, FEED_DOWN 09:53–09:59, many in-session ingest starts) kills the old writer and leaves the last file ts aging while the new process is still blocked in lane boot—so serve correctly reports ingest_heartbeat_stale even though the new ingest PID may already be alive. The 90s probe is doing its job; the bug is delaying the first write until after lane arming.
- Contributing factors: see backlog evidence
- What went well: the live monitor caught it
- Action items: CI-0059
- Timeline (IST):
  - 2026-12-14T09:56:33+05:30 LIVE|readiness.ingest-heartbeat opened (P0)
  - 2026-12-14T09:56:33+05:30 first alert sent
  - 2026-12-14T10:01:34+05:30 LIVE|readiness.ingest-heartbeat resolved

### CI-0060 [P1] BANKNIFTY chain has not published for over 120s

- Status: PLANNED; triggers: P1 item
- Impact: {'sessions': ['2026-12-14'], 'occurrences': 1, 'workflow': 'market_data', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 1, 'first_alert_sent': True, 'note': 'seen live by the monitor'}
- Root cause: E1 is the live monitor correctly fail-loud on BANKNIFTY: age_s 360.3 with reason chain_age_360s (first_seen 09:56:33, last_seen 09:59:33, ticks 4, flaps 0, RESOLVED). That ~360s age matches the same-day post-session audit chain_cadence.BANKNIFTY.max_gap_min of 6. Soft Dhan gate yields cannot alone open a multi-minute hole (wait caps around seconds; yield_kept_prior only keeps a fresh prior for at most CHAIN_STALE_S=120s, else a degraded book is still published). Same session also had NIFTY/SENSEX chain-gap twins, P0 ingest-heartbeat stale, and 9 in-session ingest starts, so the shared ingest live_fetcher owner was hung, dead, or restarting across that window—not a BANKNIFTY-only rate-gate quirk. The alert is right; the defect is the publish silence that aged the book past 120s.
- Contributing factors: see backlog evidence
- What went well: the live monitor caught it
- Action items: CI-0060
- Timeline (IST):
  - 2026-12-14T09:56:33+05:30 LIVE|readiness.chain-gap|BANKNIFTY opened (P1)
  - 2026-12-14T09:56:33+05:30 first alert sent
  - 2026-12-14T10:01:34+05:30 LIVE|readiness.chain-gap|BANKNIFTY resolved

### Window-level triggers

- {'trigger': 'readiness_burn', 'session': '2026-12-14', 'burn_pct': 93.33}
- {'trigger': 'chain_silence', 'symbol': 'BANKNIFTY', 'max_age_s': 360.3}
- {'trigger': 'chain_silence', 'symbol': 'NIFTY', 'max_age_s': 364.6}
- {'trigger': 'chain_silence', 'symbol': 'SENSEX', 'max_age_s': 364.6}

## Lessons

| Item | Status | Prevention | Check |
|---|---|---|---|
| CI-0006 | DRAFT | tests/test_timeseries.py::test_deferred_capture_writes_the_row_without_the_oi_matrix | tests/test_timeseries.py::test_deferred_capture_writes_the_row_without_the_oi_matrix exists |
| CI-0007 | DRAFT | tests/test_timeseries.py::test_deferred_capture_writes_the_row_without_the_oi_matrix | tests/test_timeseries.py::test_deferred_capture_writes_the_row_without_the_oi_matrix exists |
| CI-0008 | DRAFT | tests/test_timeseries.py::test_deferred_capture_writes_the_row_without_the_oi_matrix | tests/test_timeseries.py::test_deferred_capture_writes_the_row_without_the_oi_matrix exists |
| CI-0023 | DRAFT | tests/test_sentinel_live_gap_resync_lock.py | tests/test_sentinel_live_gap_resync_lock.py exists |
| CI-0025 | DRAFT | tests/test_sentinel.py::test_read_only_process_does_not_sync_or_accept_ticks | tests/test_sentinel.py::test_read_only_process_does_not_sync_or_accept_ticks exists |
| CI-0031 | DRAFT | tests/test_sentinel.py::test_read_only_process_does_not_sync_or_accept_ticks | tests/test_sentinel.py::test_read_only_process_does_not_sync_or_accept_ticks exists |
| CI-0003 | DRAFT | tests/test_session_start_contract.py::test_readiness_is_not_ready_while_any_chain_is_degraded | tests/test_session_start_contract.py::test_readiness_is_not_ready_while_any_chain_is_degraded exists and is in REQUIRED_RELIABILITY_TESTS |
| CI-0009 | DRAFT | tests/test_pre_open_digest.py::test_late_build_keeps_only_headlines_from_before_the_open | tests/test_pre_open_digest.py::test_late_build_keeps_only_headlines_from_before_the_open exists |
| CI-0012 | DRAFT | tests/test_journal.py::test_open_trade_refuses_a_late_entry_and_a_sub_rupee_buy | tests/test_journal.py::test_open_trade_refuses_a_late_entry_and_a_sub_rupee_buy exists |
| CI-0014 | OPEN | - | - |
| CI-0043 | DRAFT | tests/test_session_start_contract.py | tests/test_session_start_contract.py exists and is in REQUIRED_RELIABILITY_TESTS |
