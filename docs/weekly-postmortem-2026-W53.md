# Weekly postmortem 2026-W53 (DRAFT)

Window 2026-12-28 to 2027-01-01. Generated 2027-01-02T10:01:57+05:30. Narrative source: `template`. Metrics are deterministic; the narrative is a draft until reviewed.

## Narrative (draft)

Week 2026-W53: 4 of 5 trading days were evaluated and the monitor ran on 4. Session readiness burn averaged 0.28 percent with a worst day of 0.56 percent against the 1 percent postmortem trigger. Workflow pass rate was 58.3 percent over 36 scored cells. Backlog movement: 14 proposed, 0 approved, 0 promoted, 0 fix failures, 6 regressions and 0 rollbacks. Postmortems were written for CI-0006, CI-0007, CI-0020, CI-0021, CI-0025, CI-0029, CI-0036, CI-0042. Chronic issues: CI-0001, CI-0005, CI-0006, CI-0007, CI-0010, CI-0018, CI-0019, CI-0020, CI-0021, CI-0025, CI-0029, CI-0032, CI-0036, CI-0042, CI-0044, CI-0045, CI-0046, CI-0066, CI-0067. Ok for the trend comparison.

## Quality metrics

| Metric | Value |
|---|---|
| Sessions evaluated / trading days | 4 / 5 |
| Monitor ran on | 4 days |
| Readiness burn mean / worst (%) | 0.28 / 0.56 |
| Ready minutes / unobserved minutes | 803 / 993 |
| Chain max age (s) | {'BANKNIFTY': 3826.2, 'NIFTY': 2019.8, 'SENSEX': 978.2} |
| Gate wait p95 across ticks, p50 / p95 (ms) | 6082.4 / 6197.4 |
| Circuit-open ticks / watchdog restarts | 0 / 0 |
| Workflow pass rate (%) | 58.3 |
| Alert lag mean / max (s) | 0.0 / 0.0 |
| Throughput | {'proposed': 14, 'approved': 0, 'promoted': 0, 'fix_failed': 0, 'regression': 6, 'verified': 8, 'rollbacks': 0} |
| Decision accuracy and speed | not_measured: the decision ledger (recompute, latency, cross-surface) is not built yet |
| Trend | ok |

### Workflow health matrix

| Workflow | 2026-12-28 | 2026-12-29 | 2026-12-30 | 2026-12-31 | 2027-01-01 | Pass % |
|---|---|---|---|---|---|---|
| commentary | FAIL | - | PASS | PASS | PASS | 75.0 |
| gamma_blast | N/A | - | N/A | PASS | N/A | 100.0 |
| go_paper | PASS | - | PASS | PASS | PASS | 100.0 |
| log_errors | PASS | - | PASS | PASS | PASS | 100.0 |
| market_data | NO_DATA | - | FAIL | WARN | PASS | 33.3 |
| order_flow | FAIL | - | FAIL | WARN | WARN | 0.0 |
| premarket | FAIL | - | FAIL | PASS | PASS | 50.0 |
| recommendations | FAIL | - | FAIL | PASS | PASS | 50.0 |
| target_engine | N/A | - | N/A | N/A | N/A | None |
| topology | FAIL | - | WARN | WARN | WARN | 0.0 |
| watch | PASS | - | PASS | PASS | PASS | 100.0 |

## Recurring and chronic issues

- recurring CI-0001 on 2026-12-28, 2026-12-30: Spot was held on 7.04% of chain publishes
- recurring CI-0005 on 2026-12-31, 2027-01-01: /api/cockpit-data logged 536 slow responses in one session
- recurring CI-0010 on 2026-12-31, 2027-01-01: The Sentinel stream went silent and was resynced 20 times
- recurring CI-0019 on 2026-12-31, 2027-01-01: Burst of slow HTTP responses
- recurring CI-0025 on 2026-12-28, 2026-12-30: 483 recommendation cycles refused for a missing VWAP after the open
- recurring CI-0029 on 2026-12-28, 2026-12-31: Spot WebSocket feed is silent or disconnected
- recurring CI-0032 on 2026-12-28, 2026-12-31, 2027-01-01: Sentinel 1m tape is behind the expected bar count
- recurring CI-0066 on 2026-12-31, 2027-01-01: /api/strike-heatmap logged 254 slow responses in one session
- recurring CI-0067 on 2026-12-31, 2027-01-01: /api/orderflow-insights logged 204 slow responses in one session
- recurring CI-0072 on 2026-12-28, 2026-12-30: No timeseries tape for NIFTY on a session day
- recurring CI-0073 on 2026-12-28, 2026-12-30: No timeseries tape for BANKNIFTY on a session day
- recurring CI-0074 on 2026-12-28, 2026-12-30: No timeseries tape for SENSEX on a session day
- recurring CI-0075 on 2026-12-28, 2026-12-30: Market data tape: evidence missing, cannot audit (no tape or OI files for any index)
- recurring CI-0076 on 2026-12-28, 2026-12-30: No pre-open digest was written for this session
- recurring CI-0078 on 2026-12-28, 2026-12-30: No opening-auction discovery recorded for BANKNIFTY
- recurring CI-0079 on 2026-12-28, 2026-12-30: No opening-auction discovery recorded for SENSEX
- recurring CI-0080 on 2026-12-28, 2026-12-30: No Sentinel 1m bars recorded on a session day
- recurring CI-0081 on 2026-12-28, 2026-12-30: No recommendations were recorded on a session day
- chronic CI-0001 in 3 weeks since 2026-11-26 (DEFERRED): Spot was held on 7.04% of chain publishes
- chronic CI-0005 in 6 weeks since 2026-11-26 (DEFERRED): /api/cockpit-data logged 536 slow responses in one session
- chronic CI-0006 in 3 weeks since 2026-11-26 (REGRESSION): NIFTY tape has 34 of ~76 rows (last 13:02)
- chronic CI-0007 in 3 weeks since 2026-11-26 (REGRESSION): BANKNIFTY tape has 33 of ~76 rows (last 13:03)
- chronic CI-0010 in 6 weeks since 2026-11-26 (REGRESSION): The Sentinel stream went silent and was resynced 20 times
- chronic CI-0018 in 4 weeks since 2026-11-30 (DEFERRED): SENSEX tape carries 1 rows flagged stale
- chronic CI-0019 in 5 weeks since 2026-11-30 (REGRESSION): Burst of slow HTTP responses
- chronic CI-0020 in 4 weeks since 2026-12-01 (DEFERRED): Readiness SLO breached: 154/361 minutes not ready (42.7%)
- chronic CI-0021 in 3 weeks since 2026-12-01 (DEFERRED): Chains were degraded for 154/361 in-window minutes
- chronic CI-0025 in 3 weeks since 2026-12-01 (REGRESSION): 483 recommendation cycles refused for a missing VWAP after the open
- chronic CI-0029 in 4 weeks since 2026-12-01 (DEFERRED): Spot WebSocket feed is silent or disconnected
- chronic CI-0032 in 5 weeks since 2026-12-01 (REGRESSION): Sentinel 1m tape is behind the expected bar count
- chronic CI-0036 in 4 weeks since 2026-12-03 (REGRESSION): SENSEX is serving a last-known-good book
- chronic CI-0042 in 3 weeks since 2026-12-10 (REGRESSION): NIFTY is serving a last-known-good book
- chronic CI-0044 in 4 weeks since 2026-12-11 (REGRESSION): BANKNIFTY spot is older than 45s
- chronic CI-0045 in 4 weeks since 2026-12-11 (REGRESSION): SENSEX spot is older than 45s
- chronic CI-0046 in 4 weeks since 2026-12-11 (REGRESSION): NIFTY spot is older than 45s
- chronic CI-0066 in 3 weeks since 2026-12-17 (PLANNED): /api/strike-heatmap logged 254 slow responses in one session
- chronic CI-0067 in 3 weeks since 2026-12-17 (PLANNED): /api/orderflow-insights logged 204 slow responses in one session
- REGRESSION CI-0043 at 2026-12-28T16:08:31+05:30: recurred on 2026-12-28 after promotion at 2026-12-11T00:03:39+05:30
- REGRESSION CI-0044 at 2026-12-28T16:08:31+05:30: recurred on 2026-12-28 after promotion at 2026-12-26T00:51:08+05:30
- REGRESSION CI-0046 at 2026-12-28T16:08:31+05:30: recurred on 2026-12-28 after promotion at 2026-12-26T00:51:08+05:30
- REGRESSION CI-0045 at 2026-12-28T16:08:31+05:30: recurred on 2026-12-28 after promotion at 2026-12-26T00:51:08+05:30
- REGRESSION CI-0006 at 2026-12-30T16:05:06+05:30: recurred on 2026-12-30 after promotion at 2026-12-02T22:47:54+05:30
- REGRESSION CI-0007 at 2026-12-30T16:05:06+05:30: recurred on 2026-12-30 after promotion at 2026-12-02T22:47:54+05:30

## Noise

- Live incidents: 22; alert precision 77.3%; flapping 2
- Rejections by reason: {'not a defect': 0, 'accepted risk': 0, 'duplicate': 0, 'other': 0}
- Low-severity items seen 3+ times and never actioned: []
- Notifications: {'by_severity': {'P1': 77, 'P0': 1, 'P2': 34, 'P3': 17}, 'repeats': 42, 'suppressed': 230, 'delivery_failures': 2, 'median_time_to_ack_s': None, 'acked': 0}

## Market outcomes (decision outcome, not an engineering metric)

Reported for context. Never scored as software quality.

```json
{
  "go_paper": {
    "2026-12-28": {
      "by_exit": {},
      "by_symbol": {},
      "go_events": {},
      "late_entries": 0,
      "net_pnl_inr": 0.0,
      "open_from_earlier_days": 0,
      "open_today": 0,
      "same_second_duplicates": 0,
      "skips": {},
      "sub_rupee_buys": 0,
      "trades": 0,
      "wins": 0
    },
    "2026-12-30": {
      "by_exit": {},
      "by_symbol": {},
      "go_events": {},
      "late_entries": 0,
      "net_pnl_inr": 0.0,
      "open_from_earlier_days": 0,
      "open_today": 0,
      "same_second_duplicates": 0,
      "skips": {},
      "sub_rupee_buys": 0,
      "trades": 0,
      "wins": 0
    },
    "2026-12-31": {
      "by_exit": {
        "SESSION_END": 1,
        "SPOT_INVAL": 16,
        "STALL_STOP": 1,
        "TARGET": 20,
        "TIME_STOP": 1,
        "TRAIL_STOP": 1
      },
      "by_symbol": {
        "BANKNIFTY": 13,
        "NIFTY": 19,
        "SENSEX": 8
      },
      "go_events": {
        "EMIT": 79,
        "STAGE": 3
      },
      "late_entries": 0,
      "net_pnl_inr": 3127.3,
      "open_from_earlier_days": 0,
      "open_today": 0,
      "same_second_duplicates": 0,
      "skips": {
        "auto:after_entry_cutoff": 2,
        "auto:lunch_chop": 11,
        "auto:same_side_cooldown": 10,
        "auto:same_side_open": 4
      },
      "sub_rupee_buys": 0,
      "trades": 40,
      "wins": 23
    },
    "2027-01-01": {
      "by_exit": {
        "HARD_STOP": 1,
        "ROTATE_STOP": 2,
        "SESSION_END": 1,
        "SPOT_INVAL": 2,
        "TARGET": 8,
        "TIME_STOP": 1,
        "TRAIL_STOP": 1
      },
      "by_symbol": {
        "BANKNIFTY": 3,
        "NIFTY": 9,
        "SENSEX": 4
      },
      "go_events": {
        "EMIT": 43,
        "STAGE": 5
      },
      "late_entries": 0,
      "net_pnl_inr": 6022.65,
      "open_from_earlier_days": 0,
      "open_today": 0,
      "same_second_duplicates": 0,
      "skips": {
        "auto:lunch_chop": 4,
        "auto:opposite_side_open": 5,
        "auto:same_side_cooldown": 6,
        "auto:same_side_open": 3
      },
      "sub_rupee_buys": 0,
      "trades": 16,
      "wins": 9
    }
  },
  "recommendations": {
    "2026-12-28": {
      "by_hour": {},
      "by_status": {},
      "last_trigger": "-",
      "refused": {
        "top_reasons": {
          "0DTE near book rolled off \u2014 walls/flip not named after expiry. Ideas resume on t": 22,
          "Missing session VWAP \u2014 ideas are not built on a spot proxy envelope.": 44
        },
        "total": 66,
        "vwap_refusals_after_open": 44
      },
      "stale_open_from_earlier_days": 0,
      "triggered": 0
    },
    "2026-12-30": {
      "by_hour": {},
      "by_status": {},
      "last_trigger": "-",
      "refused": {
        "top_reasons": {
          "Missing session VWAP \u2014 ideas are not built on a spot proxy envelope.": 126
        },
        "total": 126,
        "vwap_refusals_after_open": 45
      },
      "stale_open_from_earlier_days": 0,
      "triggered": 0
    },
    "2026-12-31": {
      "by_hour": {
        "09": 133,
        "10": 23,
        "11": 3,
        "12": 9,
        "13": 85,
        "14": 3,
        "15": 20
      },
      "by_status": {
        "EXPIRED": 168,
        "INVALIDATED": 24,
        "SL_HIT": 43,
        "TGT1_HIT": 37,
        "TGT2_HIT": 4
      },
      "last_trigger": "15:26",
      "refused": {
        "top_reasons": {
          "0DTE near book rolled off \u2014 walls/flip not named after expiry. Ideas resume on t": 30,
          "Capital preservation mode: No option setups currently achieve the minimum Score ": 15,
          "Missing ATM IV \u2014 ideas are not priced on a default 14% vol.": 36,
          "Missing call wall, put wall, or flip \u2014 ideas are not built on invented levels.": 9
        },
        "total": 90,
        "vwap_refusals_after_open": 0
      },
      "stale_open_from_earlier_days": 0,
      "target_share_pct": 48.8,
      "triggered": 276
    },
    "2027-01-01": {
      "by_hour": {
        "09": 156,
        "10": 49,
        "11": 7,
        "12": 12,
        "13": 2
      },
      "by_status": {
        "EXPIRED": 186,
        "INVALIDATED": 9,
        "SL_HIT": 23,
        "TGT1_HIT": 4,
        "TGT2_HIT": 4
      },
      "last_trigger": "13:44",
      "refused": {
        "top_reasons": {},
        "total": 0,
        "vwap_refusals_after_open": 0
      },
      "stale_open_from_earlier_days": 0,
      "target_share_pct": 25.8,
      "triggered": 226
    }
  }
}
```

## Postmortems

### CI-0006 [P1] NIFTY tape has 34 of ~76 rows (last 13:02)

- Status: REGRESSION; triggers: P1 item
- Impact: {'sessions': ['2026-12-30'], 'occurrences': 3, 'workflow': 'market_data', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 0, 'first_alert_sent': False, 'note': 'post-session finding only'}
- Root cause: On 2 Dec the 5-minute fire wrote the tape row from the published book, then held .log_timeseries_ALL.lock while maybe_backfill_oi fetched a full-day 1-min option matrix. The prod timeseries log shows that pull taking 6-8 minutes per index (+bf13 to +bf18), and the next fires logging 'already running'. Each index kept 33 of ~76 rows, with gaps of 15-25 minutes, and the last rows still reached the close. This is not the 26 Nov blast-lock hold.
- Contributing factors: see backlog evidence
- What went well: the post-session evaluator caught it
- Action items: CI-0006
- Timeline (IST):

### CI-0007 [P1] BANKNIFTY tape has 33 of ~76 rows (last 13:03)

- Status: REGRESSION; triggers: P1 item
- Impact: {'sessions': ['2026-12-30'], 'occurrences': 3, 'workflow': 'market_data', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 0, 'first_alert_sent': False, 'note': 'post-session finding only'}
- Root cause: On 2 Dec the 5-minute fire wrote the tape row from the published book, then held .log_timeseries_ALL.lock while maybe_backfill_oi fetched a full-day 1-min option matrix. The prod timeseries log shows that pull taking 6-8 minutes per index (+bf13 to +bf18), and the next fires logging 'already running'. Each index kept 33 of ~76 rows, with gaps of 15-25 minutes, and the last rows still reached the close. This is not the 26 Nov blast-lock hold.
- Contributing factors: see backlog evidence
- What went well: the post-session evaluator caught it
- Action items: CI-0007
- Timeline (IST):

### CI-0020 [P1] Readiness SLO breached: 154/361 minutes not ready (42.7%)

- Status: DEFERRED; triggers: P1 item
- Impact: {'sessions': ['2026-12-28'], 'occurrences': 5, 'workflow': 'topology', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 0, 'first_alert_sent': False, 'note': 'post-session finding only'}
- Root cause: E1 shows 154 of 361 session minutes not ready (burn 42.66%). Every one of those minutes is in mode FEED_DOWN (modes: FEED_DOWN 154, OK 207). degraded_but_ready is 0, so the readiness gate refused to call the system live during all 154 minutes, which is the correct fail-loud behavior. The SLO breach therefore reports a real market-data feed outage and not a defect in the SLO accounting. E1 does not show whether this was one continuous outage or many short ones, and it does not show why the feed went down. The cause is upstream of app/slo_monitor.py (feed or ingest), and no file I can name contains it. Within slo_monitor.py, the only gap I can verify from the source is that record_readiness_minute keeps a running streak but never records when an outage episode began or how many distinct episodes occurred. Operators therefore cannot tell one 154-minute outage from dozens of flaps. They also cannot tell whether the NOT_READY_STREAK_CRIT=3 alert fired once or repeatedly. I cannot honestly claim a code fix inside this file removes the outage.
- Contributing factors: see backlog evidence
- What went well: the post-session evaluator caught it
- Action items: CI-0020
- Timeline (IST):

### CI-0021 [P1] Chains were degraded for 154/361 in-window minutes

- Status: DEFERRED; triggers: P1 item
- Impact: {'sessions': ['2026-12-28'], 'occurrences': 4, 'workflow': 'topology', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 0, 'first_alert_sent': False, 'note': 'post-session finding only'}
- Root cause: The finding's title points at the wrong component. E1 records one mode for all 154 bad minutes: FEED_DOWN 154, OK 207, degraded_but_ready 0, and no CHAIN_DEGRADED minutes. In app/readiness.py, _resolve_degrade_mode returns FEED_DOWN as soon as the spot WebSocket probe (_feed_probe or _feed_probe_from_heartbeat) reports ok=False, and it checks this before looking at chain freshness. So every one of the 154 not-ready minutes in E1 was a dead or non-live spot tick feed, not a degraded option chain. Neither app/live_fetcher.py nor data/dhan_live.py decides this mode, so a change in either would not move E1. E1 also cannot tell us why the feed was down, because the readiness minute stores only the mode. Reading the code shows part of the reason: when the socket is connected and the last tick is fresh but is_live is False, both probe paths return ok=False with an empty reason. readiness then records the generic 'feed_not_live', and the WebSocket error carried on the probe never reaches the reasons list. The outage was real, but the system did not record its cause, which goes against the fail-loud invariant.
- Contributing factors: see backlog evidence
- What went well: the post-session evaluator caught it
- Action items: CI-0021
- Timeline (IST):

### CI-0025 [P1] 483 recommendation cycles refused for a missing VWAP after the open

- Status: REGRESSION; triggers: P1 item
- Impact: {'sessions': ['2026-12-28', '2026-12-30'], 'occurrences': 4, 'workflow': 'recommendations', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 0, 'first_alert_sent': False, 'note': 'post-session finding only'}
- Root cause: 483 after-open idea cycles refused for a missing session VWAP between 09:15 and 10:38. The publisher was right to refuse. The bars were absent because the read-only process held the ticks and could not write them.
- Contributing factors: see backlog evidence
- What went well: the post-session evaluator caught it
- Action items: CI-0025
- Timeline (IST):

### CI-0029 [P1] Spot WebSocket feed is silent or disconnected

- Status: DEFERRED; triggers: P1 item
- Impact: {'sessions': ['2026-12-28', '2026-12-31'], 'occurrences': 6, 'workflow': 'market_data', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 2, 'first_alert_sent': True, 'note': 'seen live by the monitor'}
- Root cause: E1 reports LIVE|readiness.feed-silence with reason feed_age_5639s (not ws_disconnected) across 176 monitor ticks and one flap, so the socket still looked connected while no tick arrived for roughly 94 minutes. Readiness correctly fails loud once age exceeds FEED_STALE_S; that is not the bug. In app/ws_spot_feed.py the recv loop treats WebSocketTimeoutException as continue and never checks last_tick_epoch age, and request_reconnect is only invoked from the token-refresh path in data/dhan.py. A connected-but-silent feed therefore stays degraded until something else resets it (E1 status_at_eval RESOLVED).
- Contributing factors: see backlog evidence
- What went well: the live monitor caught it
- Action items: CI-0029
- Timeline (IST):
  - 2026-12-01T09:16:10+05:30 first alert sent
  - 2026-12-01T09:16:10+05:30 first alert sent
  - 2026-12-28T12:04:30+05:30 LIVE|readiness.feed-silence opened (P1)
  - 2026-12-31T10:15:23+05:30 LIVE|readiness.feed-silence opened (P1)
  - 2026-12-31T10:17:24+05:30 LIVE|readiness.feed-silence resolved

### CI-0036 [P1] SENSEX is serving a last-known-good book

- Status: REGRESSION; triggers: P1 item
- Impact: {'sessions': ['2026-12-28'], 'occurrences': 5, 'workflow': 'market_data', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 1, 'first_alert_sent': True, 'note': 'seen live by the monitor'}
- Root cause: On 10 Dec, SENSEX hit LIVE|readiness.lkgs-degraded for one tick at 14:54. Ingest logged gate_wait_cap_10.3s and published a ~37s book as LKGS-degraded. Same soft-skip path as CI-0042/CI-0043. The CI-0036 Sensex Dhan-retry plan already shipped as v5.3.208 and does not cover a gate yield.
- Contributing factors: see backlog evidence
- What went well: the live monitor caught it
- Action items: CI-0036
- Timeline (IST):
  - 2026-12-03T09:45:34+05:30 first alert sent
  - 2026-12-28T12:04:30+05:30 LIVE|readiness.lkgs-degraded|SENSEX opened (P1)

### CI-0042 [P1] NIFTY is serving a last-known-good book

- Status: REGRESSION; triggers: P1 item
- Impact: {'sessions': ['2026-12-28'], 'occurrences': 3, 'workflow': 'market_data', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 1, 'first_alert_sent': True, 'note': 'seen live by the monitor'}
- Root cause: E1 is the session monitor seeing NIFTY briefly published as LIVE|readiness.lkgs-degraded (1 tick, then RESOLVED). In the live path, a Dhan /optionchain gate wait past the 8s cap raises DhanChainYield(gate_wait_cap_…); load_dashboard then falls through to LKGS get_degraded_snapshot when no fresh owner-published book is returned, and live_fetcher publishes that frozen copy. The loop/_persist_pickle also restamps fetched to wall-clock now, so probe age_s can look nearly live (E1 age_s) while the book content is last-known-good. Fail-loud tags mostly work; the defect is turning a brief owner gate yield into a DATA_TRUTH degraded publish instead of keeping the prior fresh live book.
- Contributing factors: see backlog evidence
- What went well: the live monitor caught it
- Action items: CI-0042
- Timeline (IST):
  - 2026-12-10T13:03:33+05:30 first alert sent
  - 2026-12-28T12:04:30+05:30 LIVE|readiness.lkgs-degraded|NIFTY opened (P1)

### CI-0043 [P1] BANKNIFTY is serving a last-known-good book

- Status: REGRESSION; triggers: P1 item
- Impact: {'sessions': ['2026-12-28'], 'occurrences': 2, 'workflow': 'market_data', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 1, 'first_alert_sent': True, 'note': 'seen live by the monitor'}
- Root cause: E1 is a real brief BANKNIFTY LKGS publish at 15:36:06 IST, not a false monitor tick. Prod ingest hit the 8s low-priority Dhan chain gate cap (DhanChainYield gate_wait_cap_9.3s), then load_dashboard treated that soft skip like a feed miss: _owner_published_book returned None on the owner self-yield path, so the except fell through to lkgs.get_degraded_snapshot + derivative freeze and republished the prior ~36s book as degraded (circuit stayed CLOSED). Fail-loud readiness/monitor behaved correctly on that tagged book; the defect is Yield fallthrough marking an intentional soft skip as DATA_TRUTH LKGS.
- Contributing factors: see backlog evidence
- What went well: the live monitor caught it
- Action items: CI-0043
- Timeline (IST):
  - 2026-12-10T15:36:24+05:30 first alert sent
  - 2026-12-28T12:04:30+05:30 LIVE|readiness.lkgs-degraded|BANKNIFTY opened (P1)

### CI-0044 [P1] BANKNIFTY spot is older than 45s

- Status: REGRESSION; triggers: P1 item
- Impact: {'sessions': ['2026-12-28'], 'occurrences': 5, 'workflow': 'market_data', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 1, 'first_alert_sent': True, 'note': 'seen live by the monitor'}
- Root cause: 24-Dec: NIFTY, BANKNIFTY and SENSEX cash 1m bars all stopped at 12:39 (205 of 376) while the FUT tapes ran to 15:30. The socket frame-silence watchdog counts any frame, so FNO traffic kept it quiet. A second defect kept the spot looking live: a FUT-only tick bumped ws_at, so the REST index poll gated on 10s of WS quiet never ran. Readiness aged the frozen SQLite print (source=sqlite, age thousands of seconds) from 12:42 to the close.
- Contributing factors: see backlog evidence
- What went well: the live monitor caught it
- Action items: CI-0044
- Timeline (IST):
  - 2026-12-11T13:45:49+05:30 first alert sent
  - 2026-12-28T12:04:30+05:30 LIVE|readiness.spot-stale|BANKNIFTY opened (P1)

### CI-0045 [P1] SENSEX spot is older than 45s

- Status: REGRESSION; triggers: P1 item
- Impact: {'sessions': ['2026-12-28'], 'occurrences': 6, 'workflow': 'market_data', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 1, 'first_alert_sent': True, 'note': 'seen live by the monitor'}
- Root cause: 24-Dec: NIFTY, BANKNIFTY and SENSEX cash 1m bars all stopped at 12:39 (205 of 376) while the FUT tapes ran to 15:30. The socket frame-silence watchdog counts any frame, so FNO traffic kept it quiet. A second defect kept the spot looking live: a FUT-only tick bumped ws_at, so the REST index poll gated on 10s of WS quiet never ran. Readiness aged the frozen SQLite print (source=sqlite, age thousands of seconds) from 12:42 to the close.
- Contributing factors: see backlog evidence
- What went well: the live monitor caught it
- Action items: CI-0045
- Timeline (IST):
  - 2026-12-11T13:46:51+05:30 first alert sent
  - 2026-12-28T12:04:30+05:30 LIVE|readiness.spot-stale|SENSEX opened (P1)

### CI-0046 [P1] NIFTY spot is older than 45s

- Status: REGRESSION; triggers: P1 item
- Impact: {'sessions': ['2026-12-28'], 'occurrences': 5, 'workflow': 'market_data', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 1, 'first_alert_sent': True, 'note': 'seen live by the monitor'}
- Root cause: 24-Dec: NIFTY, BANKNIFTY and SENSEX cash 1m bars all stopped at 12:39 (205 of 376) while the FUT tapes ran to 15:30. The socket frame-silence watchdog counts any frame, so FNO traffic kept it quiet. A second defect kept the spot looking live: a FUT-only tick bumped ws_at, so the REST index poll gated on 10s of WS quiet never ran. Readiness aged the frozen SQLite print (source=sqlite, age thousands of seconds) from 12:42 to the close.
- Contributing factors: see backlog evidence
- What went well: the live monitor caught it
- Action items: CI-0046
- Timeline (IST):
  - 2026-12-11T13:51:53+05:30 first alert sent
  - 2026-12-28T12:04:30+05:30 LIVE|readiness.spot-stale|NIFTY opened (P1)

### CI-0047 [P1] NIFTY chain publishing paused for 6 min inside the session

- Status: DEFERRED; triggers: P1 item
- Impact: {'sessions': ['2026-12-28'], 'occurrences': 3, 'workflow': 'topology', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 0, 'first_alert_sent': False, 'note': 'post-session finding only'}
- Root cause: E1 shows a 6-minute hole in NIFTY chain.published minutes inside an otherwise continuous cash window (09:15–15:30). CI cadence uses only chain.published; soft gate yield cannot alone create a 6-minute silence (gate wait caps at ~8s, and after CHAIN_STALE_S the loop still publishes a degraded book). The shared ingest process owns all live_fetcher loops; run_prod.sh only restarts when the ingest PID dies, so a hung-alive ingest (heartbeat stale while kill -0 still succeeds) or a multi-minute owner-down window stops every index from publishing until something external recovers. Suggested check 'ingest heartbeat' matches; 'Dhan rate gate' is ruled out as the sole cause.
- Contributing factors: see backlog evidence
- What went well: the post-session evaluator caught it
- Action items: CI-0047
- Timeline (IST):

### CI-0048 [P1] BANKNIFTY chain publishing paused for 6 min inside the session

- Status: DEFERRED; triggers: P1 item
- Impact: {'sessions': ['2026-12-28'], 'occurrences': 3, 'workflow': 'topology', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 0, 'first_alert_sent': False, 'note': 'post-session finding only'}
- Root cause: E1 shows BANKNIFTY chain.published went silent for max_gap_min 6 inside a session that still spanned first 09:15 to last 15:30. That length of hole is an ingest-owner publish outage, not a BANKNIFTY-only Dhan rate-gate stall: only live_fetcher._loop in the ingest process emits chain.published, so when that owner is down, restarting, or its loop is not completing a publish path, BANKNIFTY cadence stops. Soft gate yields already raise around the wait cap and either keep a fresh prior (chain.yield_kept_prior) for at most CHAIN_STALE_S or publish a degraded book—so the rate gate alone cannot open a 6-minute silence of publishes. The topology check list (Dhan rate gate, ingest heartbeat) correctly points at owner liveness beside the gate.
- Contributing factors: see backlog evidence
- What went well: the post-session evaluator caught it
- Action items: CI-0048
- Timeline (IST):

### CI-0049 [P1] SENSEX chain publishing paused for 6 min inside the session

- Status: DEFERRED; triggers: P1 item
- Impact: {'sessions': ['2026-12-28'], 'occurrences': 3, 'workflow': 'topology', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 0, 'first_alert_sent': False, 'note': 'post-session finding only'}
- Root cause: E1's SENSEX max_gap_min=6 is a mid-session ingest dead window (suggested: ingest heartbeat), not a SENSEX-only Dhan rate-gate or phase-offset bug. Phase stagger and gate_wait_cap are seconds-scale and cannot alone open a 6-minute hole. run_prod.sh only respawns ingest when the PID is dead; a hung-but-alive ingest after arming stops chain.published (and ages the heartbeat) until something external kills it. Readiness fails loud on ingest_heartbeat_stale but nothing heals publishing.
- Contributing factors: see backlog evidence
- What went well: the post-session evaluator caught it
- Action items: CI-0049
- Timeline (IST):

### CI-0056 [P1] Ideas are blocked by a missing session VWAP

- Status: DEFERRED; triggers: P1 item
- Impact: {'sessions': ['2026-12-28'], 'occurrences': 2, 'workflow': 'recommendations', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 1, 'first_alert_sent': True, 'note': 'seen live by the monitor'}
- Root cause: E1’s ideas_vwap blackout (count=0 vwap_blackout from 09:16 until resolve ~10:38) is correct refuse: Ideas require latest_bar.vwap from {SYM}-FUT 1m bars and never invent VWAP from spot. On 2026-12-14 NF/BN-FUT first bars were only at 10:38 (cash tape from 09:15). Two heal gaps cause that empty FUT tape to stay empty: (1) the silence watchdog is only armed from FUT on_tick or a successful sync_live_session, so cash-only ticks never start it; (2) _poll_silent_instruments sets trail_gap=0 when bars is empty and silent_sec=0 when never-ticked, and the cold-start comment explicitly skips resync until ‘normal session sync’, which itself only runs on the first FUT tick. No FUT WS ticks ⇒ no sync ⇒ no VWAP ⇒ Ideas stay dark until mid-session promote/WS recovery.
- Contributing factors: see backlog evidence
- What went well: the live monitor caught it
- Action items: CI-0056
- Timeline (IST):
  - 2026-12-14T09:16:10+05:30 first alert sent
  - 2026-12-28T12:04:30+05:30 LIVE|checklist.ideas_vwap opened (P1)

### CI-0059 [P0] Ingest heartbeat is stale

- Status: DEFERRED; triggers: P0 item
- Impact: {'sessions': ['2026-12-28'], 'occurrences': 2, 'workflow': 'topology', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 1, 'first_alert_sent': True, 'note': 'seen live by the monitor'}
- Root cause: E1 is a true stale heartbeat (age_s past the 90s probe, reason ingest_heartbeat_stale, RESOLVED after a few minutes), not a false alert. In dual-process mode the heartbeat file is only started at the end of boot_broker_ingest_lanes, after spot warmup, premarket, dhan sync, rec/blast, and all three chain lanes arm synchronously. A mid-session ingest restart (session eval: promote churn, FEED_DOWN 09:53–09:59, many in-session ingest starts) kills the old writer and leaves the last file ts aging while the new process is still blocked in lane boot—so serve correctly reports ingest_heartbeat_stale even though the new ingest PID may already be alive. The 90s probe is doing its job; the bug is delaying the first write until after lane arming.
- Contributing factors: see backlog evidence
- What went well: the live monitor caught it
- Action items: CI-0059
- Timeline (IST):
  - 2026-12-14T09:56:33+05:30 first alert sent
  - 2026-12-28T09:01:30+05:30 LIVE|readiness.ingest-heartbeat opened (P1)
  - 2026-12-28T14:40:16+05:30 LIVE|readiness.ingest-heartbeat resolved

### CI-0072 [P1] No timeseries tape for NIFTY on a session day

- Status: PLANNED; triggers: P1 item
- Impact: {'sessions': ['2026-12-28', '2026-12-30'], 'occurrences': 2, 'workflow': 'market_data', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 0, 'first_alert_sent': False, 'note': 'post-session finding only'}
- Root cause: E1 records that the NIFTY timeseries tape file was missing on that session day. The only writer of data/journal/timeseries/NIFTY/<date>.csv is scripts/log_timeseries.py. capture_once already prefers a fresh latest_snap_NIFTY.pkl, but that function runs only when the weekday scheduler starts the process. The live ingest loop kept publishing NIFTY books to that pickle and never called the tape writer, so a silent scheduler left the day CSV uncreated. Commentary, replay, and later audits then had no NIFTY tape to read.
- Contributing factors: see backlog evidence
- What went well: the post-session evaluator caught it
- Action items: CI-0072
- Timeline (IST):

### CI-0073 [P1] No timeseries tape for BANKNIFTY on a session day

- Status: PLANNED; triggers: P1 item
- Impact: {'sessions': ['2026-12-28', '2026-12-30'], 'occurrences': 2, 'workflow': 'market_data', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 0, 'first_alert_sent': False, 'note': 'post-session finding only'}
- Root cause: E1 is a missing BANKNIFTY timeseries file on session 2026-12-28, not a bad row. The only writer of data/journal/timeseries/BANKNIFTY/<date>.csv is crontab launching run_timeseries.sh, which runs scripts/log_timeseries.py --once. That process never started on 2026-12-28: prod timeseries_run.log and logs/log_timeseries.jsonl have no capture lines that day, and cron resumed only after a full lid wake the next morning. The Mac stayed in clamshell Deep Idle through the cash session. Brief DarkWakes still let ingest publish BANKNIFTY books into latest_snap_BANKNIFTY.pkl, but macOS cron does not fire those jobs during DarkWake. live_fetcher.publish_snapshot already persists the BANKNIFTY book and does not append the 5-minute tape, so a missed cron leaves the session with no tape and no timeseries.failed line. This is not a BANKNIFTY lot-size, expiry-weekday, or GEX-sign defect.
- Contributing factors: see backlog evidence
- What went well: the post-session evaluator caught it
- Action items: CI-0073
- Timeline (IST):

### CI-0074 [P1] No timeseries tape for SENSEX on a session day

- Status: PLANNED; triggers: P1 item
- Impact: {'sessions': ['2026-12-28', '2026-12-30'], 'occurrences': 2, 'workflow': 'market_data', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 0, 'first_alert_sent': False, 'note': 'post-session finding only'}
- Root cause: E1 is a session with no SENSEX timeseries file. That file is created only when scripts/log_timeseries.py capture runs, and on this session that writer never started, so data/journal/timeseries/SENSEX had no session CSV. The same writer would still miss today's SENSEX tape if it did start on a last-known-good book: published_book treats latest_snap_SENSEX.pkl as fresh from the wrapper persist time, while capture_once and build_row stamp the row from the chain fetched_at. A republished stale SENSEX chain would therefore be appended onto a prior day's file instead of today's SENSEX tape, and a degraded book would not be failed loud as today's stale print.
- Contributing factors: see backlog evidence
- What went well: the post-session evaluator caught it
- Action items: CI-0074
- Timeline (IST):

### CI-0076 [P1] No pre-open digest was written for this session

- Status: PLANNED; triggers: P1 item
- Impact: {'sessions': ['2026-12-28', '2026-12-30'], 'occurrences': 2, 'workflow': 'premarket', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 0, 'first_alert_sent': False, 'note': 'post-session finding only'}
- Root cause: E1 records session 2026-12-28 with no pre-open digest file in the prod journal. On that host the HTTP process starts with external ingest and returns before boot_broker_ingest_lanes, so it never calls ensure_pre_market_pollers or ensure_digest_sealer. The sealer thread therefore lives only in the ingest process. _seal_loop writes the journal file only while the phase is PRE_MARKET_ENTRY or PRE_MARKET_DISCOVERY, and only when load_sealed_digest finds nothing. After the cash open, resolve_pre_open_digest refuses to create the seal file, which is the right guard against a late seal. If ingest is not executing in that pre-open window, no process writes pre_open_digest for the session, and the later open cannot backfill it. Market Intel on the HTTP process can seal only if a request arrives during those two phases; a boot-time sealer is what healthy sessions actually use.
- Contributing factors: see backlog evidence
- What went well: the post-session evaluator caught it
- Action items: CI-0076
- Timeline (IST):

### CI-0077 [P1] No opening-auction discovery recorded for NIFTY

- Status: PLANNED; triggers: P1 item
- Impact: {'sessions': ['2026-12-28'], 'occurrences': 1, 'workflow': 'premarket', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 0, 'first_alert_sent': False, 'note': 'post-session finding only'}
- Root cause: E1 shows that no opening-auction discovery was recorded for NIFTY on 2026-12-28. Its only field is the symbol. The prod logs, pre-open tape and host power log for that session show an outage of the host. The Mac was asleep on battery through the auction and the rest of the session, waking only for a few seconds at a time. During those brief wakes the pre-market poller ran, Dhan returned no quote and the spot feed was down. Later logs show failed DNS lookups and readiness reporting TOKEN_DEAD. The only prices in memory belonged to the previous session, and the poller correctly refused them. BANKNIFTY and SENSEX discovery, the pre-open digest and the market tape were also missing that day. Discovery worked again on the next session. The code in data/pre_post_market.py has three related gaps. First, the failure is quiet: the poller logs an info line and the card keeps saying it is awaiting the open. Second, the background poller stops asking Dhan for the day open after its hard cutoff, so a feed that comes back later is never used. Third, the fallback in _prints_for_opening_gap trusts the open stored on the session snapshot, which save_snapshot carries over from the previous session under a new timestamp. On a later session that fallback recorded the prior session's open as today's, which hid the same kind of outage from this check.
- Contributing factors: see backlog evidence
- What went well: the post-session evaluator caught it
- Action items: CI-0077
- Timeline (IST):

### CI-0078 [P1] No opening-auction discovery recorded for BANKNIFTY

- Status: PLANNED; triggers: P1 item
- Impact: {'sessions': ['2026-12-28', '2026-12-30'], 'occurrences': 2, 'workflow': 'premarket', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 0, 'first_alert_sent': False, 'note': 'post-session finding only'}
- Root cause: E1 and E2 each record a session with no BANKNIFTY opening-auction discovery. The evidence carries only the symbol, so the cause below comes from the prod host's power log, ingest log, pre-open tape and auction table. On both days the Mac running prod was asleep through the auction. On E1 it woke only for a few seconds at a time, the single BANKNIFTY poll got nothing from Dhan, and the Dhan token stayed dead all day. On E2 the Mac had hibernated on an empty battery the previous afternoon and woke minutes before the close, again without a usable Dhan token. The same code recorded BANKNIFTY normally on the session between E1 and E2, when the host was awake. The software gap is that nothing reliably recovers the open afterwards. _pre_market_loop in data/pre_post_market.py stops polling at the hard end shortly after the open, and the poller has no source other than Dhan. After that, _apply_missed_open runs only when some reader asks for that symbol, and it reads only the in-memory spot quote and the stored snapshot. That fallback is also unsafe. resilience/lkgs.py writes today's spot into the snapshot without an open, save_snapshot keeps the previous session's open under today's timestamp, and it takes the previous session's last stored spot as the prior close. On E2 this recorded NIFTY's open from the day before, paired with a mid-session price, as today's discovery, which is why NIFTY passed that evaluation. BANKNIFTY had the same stale values in its snapshot. It most likely stayed empty only because no reader asked for it while those values were in place. Leaving the row empty was the safer outcome, and copying that fallback onto BANKNIFTY would have stored a false open.
- Contributing factors: see backlog evidence
- What went well: the post-session evaluator caught it
- Action items: CI-0078
- Timeline (IST):

### CI-0079 [P1] No opening-auction discovery recorded for SENSEX

- Status: PLANNED; triggers: P1 item
- Impact: {'sessions': ['2026-12-28', '2026-12-30'], 'occurrences': 2, 'workflow': 'premarket', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 0, 'first_alert_sent': False, 'note': 'post-session finding only'}
- Root cause: E1 and E2 contain only the symbol, so the cause below comes from a read-only check of the prod host's power log, the prod logs and the auction journal. The main cause is operational. The prod Mac was asleep through the pre-open window on both sessions, and the Dhan token had expired. On E1 the Mac was in battery sleep with only brief maintenance wakes. The SENSEX pre-open tape holds just two polls, both with no Dhan quote and only a prior session's quote in memory. On E2 the battery ran out the previous day and the Mac stayed hibernated until late afternoon, so the poller never ran. The same code recorded SENSEX discovery on the session between them, when the Mac was awake and the token was valid. SENSEX also has no fallback feed, because the NSE scrape covers only NIFTY and BANKNIFTY. Leaving the record empty when no valid price exists is correct. The code defect is in how data/pre_post_market.py handles a missed window. _pre_market_loop stops asking Dhan for the day open at the poller's hard end, so a host that wakes later with a valid token never recovers it. Recovery then depends on some caller reading get_pre_market_state and on _apply_missed_open, which trusts the open stored in session_snapshots whenever that row is dated today. save_snapshot carries the previous open forward when a writer such as lkgs-store omits it. On E2 this path recorded NIFTY's previous-session open as today's open and staged an opening watch from it. The same path can also use a late-day last price as the open. When recovery fails, nothing is logged above INFO and the card keeps saying it is awaiting the open.
- Contributing factors: see backlog evidence
- What went well: the post-session evaluator caught it
- Action items: CI-0079
- Timeline (IST):

### CI-0080 [P1] No Sentinel 1m bars recorded on a session day

- Status: PLANNED; triggers: P1 item
- Impact: {'sessions': ['2026-12-28', '2026-12-30'], 'occurrences': 2, 'workflow': 'order_flow', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 0, 'first_alert_sent': False, 'note': 'post-session finding only'}
- Root cause: E1 and E2 record only that no Sentinel 1m bars were stored on those session days. The prod logs and host power log, which are outside the supplied evidence, show the upstream cause: the Dhan token was dead on both days, and on E2 the host was also asleep until near the close. No change in Sentinel can produce bars while that lasts. Sentinel does have three defects that keep an empty tape empty or unreported. First, _ensure_silence_watchdog runs only after a futures tick or a successful sync, so a freshly started ingest process with no ticks never starts the watchdog. On E1 the Sentinel feed logged nothing at all. Second, _poll_silent_instruments deliberately skips an instrument that has no bars and no tick in this process, and waits for a normal session sync that no ingest path performs. Third, on E2 the watchdog did retry because it still held the previous day's tick time, but it kept calling the broker with a dead token, logged the failure as an INFO 'No intraday bars returned', and then entered the long unhealable cooldown with failure counts carried over from the previous session. A renewed token does not clear that cooldown.
- Contributing factors: see backlog evidence
- What went well: the post-session evaluator caught it
- Action items: CI-0080
- Timeline (IST):

### CI-0082 [P1] No commentary entries on a session day

- Status: PLANNED; triggers: P1 item
- Impact: {'sessions': ['2026-12-28'], 'occurrences': 1, 'workflow': 'commentary', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 0, 'first_alert_sent': False, 'note': 'post-session finding only'}
- Root cause: The commentary engine had no live market data to describe on the session in E1, and it stayed silent about why. E1 records only the session date, so the cause below comes from a read-only look at that day's session evaluation and the prod logs. The Dhan token was reported dead, the spot WebSocket was disconnected, and chain fetches failed, mostly on DNS resolution errors. Every chain published that day was a degraded last-known-good book whose open interest came from the previous trading session. No timeseries tape, Sentinel bars, or opening-auction record was written, and commentary resumed on the next session once fresh chains returned. The absence of entries was therefore the safe outcome, and restoring the feed is an upstream operational fix that commentary/engine.py cannot make. The defect inside the engine is that evaluate_live ignores data.is_degraded and the age of the book. For Nifty and Bank Nifty the stale book still carried valid walls and a flip, so those checks did not stop it, and anything it produced would have been stamped with its old fetched_at. For Sensex the walls were zero and evaluate_live returned an empty list with no log line. All of the early returns for missing or invalid inputs are silent, the caller then logs commentary.evaluated with ok=true, and synthesize_session_narrative reports the missing tape only at INFO. An outage looks the same as a quiet market, and a degraded book can still reach the detectors and be saved with verified=True.
- Contributing factors: see backlog evidence
- What went well: the post-session evaluator caught it
- Action items: CI-0082
- Timeline (IST):

### CI-0083 [P0] Dhan token is expired or inside the 2 hour floor

- Status: PLANNED; triggers: P0 item
- Impact: {'sessions': ['2026-12-28'], 'occurrences': 1, 'workflow': 'topology', 'note': 'GO/paper trades touched are not computed here'}
- Detection: {'live_incidents': 1, 'first_alert_sent': True, 'note': 'seen live by the monitor'}
- Root cause: E1 shows the Dhan token was already expired when the monitor first saw it at 09:01:30, and it stayed dead through 14:40:16 with hours_left -7.82, reason token_dead and status OPEN at evaluation. The readiness probe in app/readiness.py reported this correctly, and the post-session audit agrees: every recorded in-session readiness minute was TOKEN_DEAD. The failure is that the opt-in auto-renewal never ran. Outside E1, the prod logs show auto-renew was switched on about a day before the token expired and contain no renewal attempt, success or failure. Two code gaps explain this. First, in app/admin/health_daemon.py the only caller of maybe_auto_renew_token is evaluate_alerts, gated on owns_sentinel_wal(). Prod runs split ingest and serve processes: serve runs evaluate_alerts but fails that gate, while ingest passes the gate but runs only run_wal_maintenance, which never calls renewal. So in prod no process renews the token. Second, renewal is attempted only in the last 4 hours of the token's life. The host's power log shows the Mac was asleep, apart from brief maintenance wakes, for that whole window. It had been awake the evening before with about 7 hours left, when the token was already certain to expire before the open. Dhan cannot renew an expired token, so once the window passed only a manual paste could recover it. The same sleep continued through the session, which fits the 3 monitor ticks in E1 and the sparse data in the audit. The sleep history is supporting context that E1 itself does not record.
- Contributing factors: see backlog evidence
- What went well: the live monitor caught it
- Action items: CI-0083
- Timeline (IST):
  - 2026-12-28T09:01:30+05:30 LIVE|readiness.token opened (P0)
  - 2026-12-28T09:01:30+05:30 first alert sent

### Window-level triggers

- {'trigger': 'chain_silence', 'symbol': 'BANKNIFTY', 'max_age_s': 3826.2}
- {'trigger': 'chain_silence', 'symbol': 'NIFTY', 'max_age_s': 2019.8}
- {'trigger': 'chain_silence', 'symbol': 'SENSEX', 'max_age_s': 978.2}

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
