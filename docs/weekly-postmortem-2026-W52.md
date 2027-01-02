# Weekly postmortem 2026-W52 (DRAFT)

Window 2026-12-21 to 2026-12-25. Generated 2026-12-26T10:00:05+05:30. Narrative source: `template`. Metrics are deterministic; the narrative is a draft until reviewed.

## Narrative (draft)

Week 2026-W52: 4 of 4 trading days were evaluated and the monitor ran on 4. Session readiness burn averaged 0.35 percent with a worst day of 1.39 percent against the 1 percent postmortem trigger. Workflow pass rate was 73.7 percent over 38 scored cells. Backlog movement: 4 proposed, 11 approved, 11 promoted, 0 fix failures, 1 regressions and 0 rollbacks. Postmortems were written for CI-0002, CI-0044, CI-0045, CI-0046, CI-0068, CI-0069, CI-0070. Chronic issues: CI-0002, CI-0005, CI-0010, CI-0015, CI-0019, CI-0032, CI-0034, CI-0035, CI-0039, CI-0044, CI-0045, CI-0046. Ok for the trend comparison.

## Quality metrics

| Metric | Value |
|---|---|
| Sessions evaluated / trading days | 4 / 4 |
| Monitor ran on | 4 days |
| Readiness burn mean / worst (%) | 0.35 / 1.39 |
| Ready minutes / unobserved minutes | 1386 / 49 |
| Chain max age (s) | {'BANKNIFTY': 35.8, 'NIFTY': 39.8, 'SENSEX': 38.4} |
| Gate wait p95 across ticks, p50 / p95 (ms) | 3051.6 / 3097.3 |
| Circuit-open ticks / watchdog restarts | 0 / 0 |
| Workflow pass rate (%) | 73.7 |
| Alert lag mean / max (s) | 0.0 / 0.0 |
| Throughput | {'proposed': 4, 'approved': 11, 'promoted': 11, 'fix_failed': 0, 'regression': 1, 'verified': 0, 'rollbacks': 0} |
| Decision accuracy and speed | not_measured: the decision ledger (recompute, latency, cross-surface) is not built yet |
| Trend | ok |

### Workflow health matrix

| Workflow | 2026-12-21 | 2026-12-22 | 2026-12-23 | 2026-12-24 | Pass % |
|---|---|---|---|---|---|
| commentary | PASS | PASS | PASS | PASS | 100.0 |
| gamma_blast | N/A | PASS | N/A | WARN | 50.0 |
| go_paper | PASS | PASS | PASS | PASS | 100.0 |
| log_errors | PASS | PASS | PASS | PASS | 100.0 |
| market_data | WARN | PASS | PASS | PASS | 75.0 |
| order_flow | WARN | WARN | WARN | FAIL | 0.0 |
| premarket | PASS | PASS | PASS | PASS | 100.0 |
| recommendations | PASS | PASS | PASS | WARN | 75.0 |
| target_engine | N/A | N/A | N/A | N/A | None |
| topology | PASS | FAIL | FAIL | FAIL | 25.0 |
| watch | PASS | PASS | PASS | PASS | 100.0 |

## Recurring and chronic issues

- recurring CI-0002 on 2026-12-22, 2026-12-23, 2026-12-24: Dhan rate-gate wait p50 is 29.9s (limit 5s)
- recurring CI-0005 on 2026-12-22, 2026-12-23, 2026-12-24: /api/cockpit-data logged 536 slow responses in one session
- recurring CI-0010 on 2026-12-21, 2026-12-22, 2026-12-23, 2026-12-24: The Sentinel stream went silent and was resynced 20 times
- recurring CI-0019 on 2026-12-21, 2026-12-22, 2026-12-23, 2026-12-24: Burst of slow HTTP responses
- recurring CI-0032 on 2026-12-21, 2026-12-22, 2026-12-23, 2026-12-24: Sentinel 1m tape is behind the expected bar count
- recurring CI-0034 on 2026-12-22, 2026-12-23, 2026-12-24: NIFTY chain waited over 15s at the Dhan gate
- recurring CI-0045 on 2026-12-23, 2026-12-24: SENSEX spot is older than 45s
- recurring CI-0066 on 2026-12-22, 2026-12-23, 2026-12-24: /api/strike-heatmap logged 254 slow responses in one session
- recurring CI-0067 on 2026-12-22, 2026-12-23, 2026-12-24: /api/orderflow-insights logged 204 slow responses in one session
- chronic CI-0002 in 5 weeks since 2026-11-26 (PROMOTED): Dhan rate-gate wait p50 is 29.9s (limit 5s)
- chronic CI-0005 in 5 weeks since 2026-11-26 (DEFERRED): /api/cockpit-data logged 536 slow responses in one session
- chronic CI-0010 in 5 weeks since 2026-11-26 (REGRESSION): The Sentinel stream went silent and was resynced 20 times
- chronic CI-0015 in 4 weeks since 2026-11-27 (REGRESSION): NIFTY tape carries 1 rows flagged stale
- chronic CI-0019 in 4 weeks since 2026-11-30 (REGRESSION): Burst of slow HTTP responses
- chronic CI-0032 in 4 weeks since 2026-12-01 (REGRESSION): Sentinel 1m tape is behind the expected bar count
- chronic CI-0034 in 3 weeks since 2026-12-01 (PROMOTED): NIFTY chain waited over 15s at the Dhan gate
- chronic CI-0035 in 4 weeks since 2026-12-01 (PROMOTED): SENSEX chain waited over 15s at the Dhan gate
- chronic CI-0039 in 3 weeks since 2026-12-08 (REGRESSION): One refusal reason explains 67% of 140 refusals
- chronic CI-0044 in 3 weeks since 2026-12-11 (PROMOTED): BANKNIFTY spot is older than 45s
- chronic CI-0045 in 3 weeks since 2026-12-11 (PROMOTED): SENSEX spot is older than 45s
- chronic CI-0046 in 3 weeks since 2026-12-11 (PROMOTED): NIFTY spot is older than 45s
- REGRESSION CI-0041 at 2026-12-22T16:05:06+05:30: recurred on 2026-12-22 after promotion at 2026-12-11T00:03:39+05:30

## Noise

- Live incidents: 17; alert precision 100.0%; flapping 6
- Rejections by reason: {'not a defect': 0, 'accepted risk': 0, 'duplicate': 0, 'other': 0}
- Low-severity items seen 3+ times and never actioned: []
- Notifications: {'by_severity': {'P2': 50, 'P3': 32, 'P1': 112}, 'repeats': 16, 'suppressed': 161, 'delivery_failures': 5, 'median_time_to_ack_s': None, 'acked': 0}

## Market outcomes (decision outcome, not an engineering metric)

Reported for context. Never scored as software quality.

```json
{
  "go_paper": {
    "2026-12-21": {
      "by_exit": {
        "HARD_STOP": 1,
        "SESSION_END": 6,
        "SPOT_INVAL": 9,
        "TARGET": 5,
        "TRAIL_STOP": 1
      },
      "by_symbol": {
        "BANKNIFTY": 5,
        "NIFTY": 6,
        "SENSEX": 11
      },
      "go_events": {
        "EMIT": 26,
        "STAGE": 2
      },
      "late_entries": 0,
      "net_pnl_inr": -5297.65,
      "open_from_earlier_days": 0,
      "open_today": 0,
      "same_second_duplicates": 0,
      "skips": {
        "auto:counter_flow_bullish_leg": 2,
        "auto:lunch_chop": 1,
        "auto:opening_auto_fire_window": 3,
        "auto:same_side_cooldown": 2
      },
      "sub_rupee_buys": 0,
      "trades": 22,
      "wins": 10
    },
    "2026-12-22": {
      "by_exit": {
        "EXPIRY_SETTLE": 1,
        "HARD_STOP": 1,
        "SESSION_END": 1,
        "SPOT_INVAL": 15,
        "STALL_STOP": 1,
        "TARGET": 15
      },
      "by_symbol": {
        "BANKNIFTY": 14,
        "NIFTY": 12,
        "SENSEX": 8
      },
      "go_events": {
        "EMIT": 91,
        "STAGE": 2
      },
      "late_entries": 0,
      "net_pnl_inr": 11448.5,
      "open_from_earlier_days": 0,
      "open_today": 0,
      "same_second_duplicates": 0,
      "skips": {
        "auto:after_entry_cutoff": 1,
        "auto:counter_flow_bullish_leg": 2,
        "auto:lunch_chop": 7,
        "auto:opening_auto_fire_window": 3,
        "auto:same_side_cooldown": 11,
        "auto:same_side_open": 5
      },
      "sub_rupee_buys": 0,
      "trades": 34,
      "wins": 18
    },
    "2026-12-23": {
      "by_exit": {
        "ROTATE_STOP": 1,
        "SESSION_END": 2,
        "SPOT_INVAL": 11,
        "TARGET": 14,
        "TIME_STOP": 1,
        "TRAIL_STOP": 2
      },
      "by_symbol": {
        "BANKNIFTY": 12,
        "NIFTY": 10,
        "SENSEX": 9
      },
      "go_events": {
        "EMIT": 128,
        "STAGE": 4
      },
      "late_entries": 0,
      "net_pnl_inr": 3446.85,
      "open_from_earlier_days": 0,
      "open_today": 0,
      "same_second_duplicates": 0,
      "skips": {
        "auto:counter_flow_bullish_leg": 5,
        "auto:lunch_chop": 2,
        "auto:opening_auto_fire_window": 8,
        "auto:same_side_cooldown": 8,
        "auto:same_side_open": 3
      },
      "sub_rupee_buys": 0,
      "trades": 31,
      "wins": 17
    },
    "2026-12-24": {
      "by_exit": {
        "EXPIRY_SETTLE": 1,
        "HARD_STOP": 1,
        "SESSION_END": 3,
        "SPOT_INVAL": 7,
        "TARGET": 5,
        "TRAIL_STOP": 3
      },
      "by_symbol": {
        "BANKNIFTY": 7,
        "NIFTY": 7,
        "SENSEX": 6
      },
      "go_events": {
        "EMIT": 139,
        "STAGE": 4
      },
      "late_entries": 0,
      "net_pnl_inr": -5898.95,
      "open_from_earlier_days": 0,
      "open_today": 0,
      "same_second_duplicates": 0,
      "skips": {
        "auto:after_entry_cutoff": 2,
        "auto:counter_flow_bullish_leg": 5,
        "auto:lunch_chop": 10,
        "auto:opening_auto_fire_window": 4,
        "auto:opposite_side_open": 1,
        "auto:premium_below_floor": 1,
        "auto:same_side_cooldown": 8,
        "auto:same_side_open": 4
      },
      "sub_rupee_buys": 0,
      "trades": 20,
      "wins": 9
    }
  },
  "recommendations": {
    "2026-12-21": {
      "by_hour": {
        "09": 185,
        "10": 22,
        "11": 13,
        "12": 8,
        "13": 5,
        "14": 23,
        "15": 1
      },
      "by_status": {
        "EXPIRED": 237,
        "INVALIDATED": 1,
        "SL_HIT": 8,
        "TGT1_HIT": 4,
        "TGT2_HIT": 7
      },
      "last_trigger": "15:18",
      "refused": {
        "top_reasons": {},
        "total": 0,
        "vwap_refusals_after_open": 0
      },
      "stale_open_from_earlier_days": 0,
      "target_share_pct": 57.9,
      "triggered": 257
    },
    "2026-12-22": {
      "by_hour": {
        "09": 231,
        "10": 12,
        "11": 67,
        "12": 113,
        "13": 14,
        "14": 6,
        "15": 1
      },
      "by_status": {
        "EXPIRED": 129,
        "INVALIDATED": 100,
        "SL_HIT": 47,
        "TGT1_HIT": 113,
        "TGT2_HIT": 55
      },
      "last_trigger": "15:14",
      "refused": {
        "top_reasons": {
          "0DTE near book rolled off \u2014 walls/flip not named after expiry. Ideas resume on t": 29,
          "Capital preservation mode: No option setups currently achieve the minimum Score ": 4,
          "Missing ATM IV \u2014 ideas are not priced on a default 14% vol.": 14,
          "Missing call wall, put wall, or flip \u2014 ideas are not built on invented levels.": 1
        },
        "total": 48,
        "vwap_refusals_after_open": 0
      },
      "stale_open_from_earlier_days": 0,
      "target_share_pct": 78.1,
      "triggered": 444
    },
    "2026-12-23": {
      "by_hour": {
        "09": 156,
        "10": 51,
        "12": 10,
        "13": 1,
        "14": 65
      },
      "by_status": {
        "EXPIRED": 168,
        "INVALIDATED": 21,
        "SL_HIT": 43,
        "TGT1_HIT": 8,
        "TGT2_HIT": 43
      },
      "last_trigger": "14:46",
      "refused": {
        "top_reasons": {
          "0DTE near book rolled off \u2014 walls/flip not named after expiry. Ideas resume on t": 1
        },
        "total": 1,
        "vwap_refusals_after_open": 0
      },
      "stale_open_from_earlier_days": 0,
      "target_share_pct": 54.3,
      "triggered": 283
    },
    "2026-12-24": {
      "by_hour": {
        "09": 155,
        "10": 59,
        "11": 2,
        "12": 16,
        "13": 17,
        "14": 1,
        "15": 15
      },
      "by_status": {
        "EXPIRED": 233,
        "INVALIDATED": 5,
        "SL_HIT": 5,
        "TGT1_HIT": 4,
        "TGT2_HIT": 18
      },
      "last_trigger": "15:29",
      "refused": {
        "top_reasons": {
          "0DTE near book rolled off \u2014 walls/flip not named after expiry. Ideas resume on t": 29,
          "Missing ATM IV \u2014 ideas are not priced on a default 14% vol.": 48,
          "Missing call wall, put wall, or flip \u2014 ideas are not built on invented levels.": 1
        },
        "total": 78,
        "vwap_refusals_after_open": 0
      },
      "stale_open_from_earlier_days": 0,
      "target_share_pct": 81.5,
      "triggered": 265
    }
  }
}
```

## Postmortems

### CI-0002 [P1] Dhan rate-gate wait p50 is 29.9s (limit 5s)

- Status: PROMOTED; triggers: P1 item
- Impact: {'sessions': ['2026-12-22', '2026-12-23', '2026-12-24'], 'occurrences': 12, 'workflow': 'topology', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 0, 'first_alert_sent': False, 'note': 'post-session finding only'}
- Root cause: chain.timing is written only when a fetch takes at least 20s. The topology auditor took the median of that censored sample and called it the Dhan gate p50. 24-Dec: 4 slow fetches of about 2360 publishes read as p50 17.8s, while every in-session monitor tick recorded chain-gate wait_p95 at 3.05s. 22-Dec and 23-Dec are the same shape.
- Contributing factors: see backlog evidence
- What went well: the post-session evaluator caught it
- Action items: CI-0002
- Timeline (IST):

### CI-0044 [P1] BANKNIFTY spot is older than 45s

- Status: PROMOTED; triggers: P1 item
- Impact: {'sessions': ['2026-12-24'], 'occurrences': 4, 'workflow': 'market_data', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 1, 'first_alert_sent': True, 'note': 'seen live by the monitor'}
- Root cause: 24-Dec: NIFTY, BANKNIFTY and SENSEX cash 1m bars all stopped at 12:39 (205 of 376) while the FUT tapes ran to 15:30. The socket frame-silence watchdog counts any frame, so FNO traffic kept it quiet. A second defect kept the spot looking live: a FUT-only tick bumped ws_at, so the REST index poll gated on 10s of WS quiet never ran. Readiness aged the frozen SQLite print (source=sqlite, age thousands of seconds) from 12:42 to the close.
- Contributing factors: see backlog evidence
- What went well: the live monitor caught it
- Action items: CI-0044
- Timeline (IST):
  - 2026-12-11T13:45:49+05:30 first alert sent
  - 2026-12-24T12:42:29+05:30 LIVE|readiness.spot-stale|BANKNIFTY opened (P1)
  - 2026-12-24T15:40:57+05:30 LIVE|readiness.spot-stale|BANKNIFTY resolved

### CI-0045 [P1] SENSEX spot is older than 45s

- Status: PROMOTED; triggers: P1 item
- Impact: {'sessions': ['2026-12-23', '2026-12-24'], 'occurrences': 5, 'workflow': 'market_data', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 2, 'first_alert_sent': True, 'note': 'seen live by the monitor'}
- Root cause: 24-Dec: NIFTY, BANKNIFTY and SENSEX cash 1m bars all stopped at 12:39 (205 of 376) while the FUT tapes ran to 15:30. The socket frame-silence watchdog counts any frame, so FNO traffic kept it quiet. A second defect kept the spot looking live: a FUT-only tick bumped ws_at, so the REST index poll gated on 10s of WS quiet never ran. Readiness aged the frozen SQLite print (source=sqlite, age thousands of seconds) from 12:42 to the close.
- Contributing factors: see backlog evidence
- What went well: the live monitor caught it
- Action items: CI-0045
- Timeline (IST):
  - 2026-12-11T13:46:51+05:30 first alert sent
  - 2026-12-11T13:46:51+05:30 first alert sent
  - 2026-12-23T13:20:26+05:30 LIVE|readiness.spot-stale|SENSEX opened (P1)
  - 2026-12-23T13:22:38+05:30 LIVE|readiness.spot-stale|SENSEX resolved
  - 2026-12-24T12:46:41+05:30 LIVE|readiness.spot-stale|SENSEX opened (P1)
  - 2026-12-24T15:38:56+05:30 LIVE|readiness.spot-stale|SENSEX resolved

### CI-0046 [P1] NIFTY spot is older than 45s

- Status: PROMOTED; triggers: P1 item
- Impact: {'sessions': ['2026-12-24'], 'occurrences': 4, 'workflow': 'market_data', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 1, 'first_alert_sent': True, 'note': 'seen live by the monitor'}
- Root cause: 24-Dec: NIFTY, BANKNIFTY and SENSEX cash 1m bars all stopped at 12:39 (205 of 376) while the FUT tapes ran to 15:30. The socket frame-silence watchdog counts any frame, so FNO traffic kept it quiet. A second defect kept the spot looking live: a FUT-only tick bumped ws_at, so the REST index poll gated on 10s of WS quiet never ran. Readiness aged the frozen SQLite print (source=sqlite, age thousands of seconds) from 12:42 to the close.
- Contributing factors: see backlog evidence
- What went well: the live monitor caught it
- Action items: CI-0046
- Timeline (IST):
  - 2026-12-11T13:51:53+05:30 first alert sent
  - 2026-12-24T12:44:38+05:30 LIVE|readiness.spot-stale|NIFTY opened (P1)
  - 2026-12-24T15:25:50+05:30 LIVE|readiness.spot-stale|NIFTY resolved

### CI-0068 [P1] BANKNIFTY has 205 of 376 in-session 1m bars (last 12:39)

- Status: PROMOTED; triggers: P1 item
- Impact: {'sessions': ['2026-12-24'], 'occurrences': 1, 'workflow': 'order_flow', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 0, 'first_alert_sent': False, 'note': 'post-session finding only'}
- Root cause: 24-Dec: NIFTY, BANKNIFTY and SENSEX cash 1m bars all stopped at 12:39 (205 of 376) while the FUT tapes ran to 15:30. The socket frame-silence watchdog counts any frame, so FNO traffic kept it quiet. A second defect kept the spot looking live: a FUT-only tick bumped ws_at, so the REST index poll gated on 10s of WS quiet never ran. Readiness aged the frozen SQLite print (source=sqlite, age thousands of seconds) from 12:42 to the close.
- Contributing factors: see backlog evidence
- What went well: the post-session evaluator caught it
- Action items: CI-0068
- Timeline (IST):

### CI-0069 [P1] NIFTY has 205 of 376 in-session 1m bars (last 12:39)

- Status: PROMOTED; triggers: P1 item
- Impact: {'sessions': ['2026-12-24'], 'occurrences': 1, 'workflow': 'order_flow', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 0, 'first_alert_sent': False, 'note': 'post-session finding only'}
- Root cause: 24-Dec: NIFTY, BANKNIFTY and SENSEX cash 1m bars all stopped at 12:39 (205 of 376) while the FUT tapes ran to 15:30. The socket frame-silence watchdog counts any frame, so FNO traffic kept it quiet. A second defect kept the spot looking live: a FUT-only tick bumped ws_at, so the REST index poll gated on 10s of WS quiet never ran. Readiness aged the frozen SQLite print (source=sqlite, age thousands of seconds) from 12:42 to the close.
- Contributing factors: see backlog evidence
- What went well: the post-session evaluator caught it
- Action items: CI-0069
- Timeline (IST):

### CI-0070 [P1] SENSEX has 205 of 376 in-session 1m bars (last 12:39)

- Status: PROMOTED; triggers: P1 item
- Impact: {'sessions': ['2026-12-24'], 'occurrences': 1, 'workflow': 'order_flow', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 0, 'first_alert_sent': False, 'note': 'post-session finding only'}
- Root cause: 24-Dec: NIFTY, BANKNIFTY and SENSEX cash 1m bars all stopped at 12:39 (205 of 376) while the FUT tapes ran to 15:30. The socket frame-silence watchdog counts any frame, so FNO traffic kept it quiet. A second defect kept the spot looking live: a FUT-only tick bumped ws_at, so the REST index poll gated on 10s of WS quiet never ran. Readiness aged the frozen SQLite print (source=sqlite, age thousands of seconds) from 12:42 to the close.
- Contributing factors: see backlog evidence
- What went well: the post-session evaluator caught it
- Action items: CI-0070
- Timeline (IST):

### Window-level triggers

- {'trigger': 'readiness_burn', 'session': '2026-12-24', 'burn_pct': 1.39}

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
| CI-0002 | DRAFT | tests/test_ci_agent_evaluator.py::test_topology_rare_slow_fetches_are_not_a_gate_p50 | tests/test_ci_agent_evaluator.py::test_topology_rare_slow_fetches_are_not_a_gate_p50 exists |
| CI-0044 | DRAFT | tests/test_spot_source.py::test_fut_only_tick_does_not_mask_a_silent_index | tests/test_spot_source.py::test_fut_only_tick_does_not_mask_a_silent_index exists |
| CI-0045 | DRAFT | tests/test_spot_source.py::test_fut_only_tick_does_not_mask_a_silent_index | tests/test_spot_source.py::test_fut_only_tick_does_not_mask_a_silent_index exists |
| CI-0046 | DRAFT | tests/test_spot_source.py::test_fut_only_tick_does_not_mask_a_silent_index | tests/test_spot_source.py::test_fut_only_tick_does_not_mask_a_silent_index exists |
| CI-0068 | DRAFT | tests/test_spot_source.py::test_fut_only_tick_does_not_mask_a_silent_index | tests/test_spot_source.py::test_fut_only_tick_does_not_mask_a_silent_index exists |
| CI-0069 | DRAFT | tests/test_spot_source.py::test_fut_only_tick_does_not_mask_a_silent_index | tests/test_spot_source.py::test_fut_only_tick_does_not_mask_a_silent_index exists |
| CI-0070 | DRAFT | tests/test_spot_source.py::test_fut_only_tick_does_not_mask_a_silent_index | tests/test_spot_source.py::test_fut_only_tick_does_not_mask_a_silent_index exists |
