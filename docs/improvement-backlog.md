# Improvement backlog

Generated from `~/.cubera/ci_agent.db`. Do not edit by hand.
Two human gates apply to every item: approval to implement, then a manual `scripts/promote.sh`.

Status counts: PROPOSED 16

## PROPOSED

### CI-0002 [P1] Dhan rate-gate wait p50 is 29.9s (limit 5s)

- Workflow: topology; category: latency
- Seen 2 time(s), first 2026-11-26, last 2026-11-27
- Fingerprint: `aedfdabb73cc79db`

### CI-0003 [P1] 204 minutes were CHAIN_DEGRADED but still reported ready

- Workflow: topology; category: data-truth
- Seen 1 time(s), first 2026-11-26, last 2026-11-26
- Fingerprint: `b3ccc639303abfdc`

### CI-0006 [P1] NIFTY tape has 34 of ~76 rows (last 13:02)

- Workflow: market_data; category: completeness
- Seen 1 time(s), first 2026-11-26, last 2026-11-26
- Fingerprint: `36de2d8f7b5ffc8a`

### CI-0007 [P1] BANKNIFTY tape has 33 of ~76 rows (last 13:03)

- Workflow: market_data; category: completeness
- Seen 1 time(s), first 2026-11-26, last 2026-11-26
- Fingerprint: `d7aca58c538b4838`

### CI-0008 [P1] SENSEX tape has 32 of ~76 rows (last 13:04)

- Workflow: market_data; category: completeness
- Seen 1 time(s), first 2026-11-26, last 2026-11-26
- Fingerprint: `a13ea97213c7ed29`

### CI-0009 [P1] Pre-open digest sealed at 2026-11-26 13:13:25 IST, after the open

- Workflow: premarket; category: timeliness
- Seen 1 time(s), first 2026-11-26, last 2026-11-26
- Fingerprint: `f5c1af05ed1b9d9b`

### CI-0012 [P1] 3 paper buys filled below Rs 1 (quote artefact)

- Workflow: go_paper; category: data-truth
- Seen 1 time(s), first 2026-11-26, last 2026-11-26
- Fingerprint: `1544923cc7c87684`

### CI-0014 [P1] commentary.narrator.client logged 107 errors: Narrator generation error: Object of type datetime is not JSON serializable

- Workflow: log_errors; category: errors
- Seen 1 time(s), first 2026-11-26, last 2026-11-26
- Fingerprint: `a0ea22fa97ba71a6`

### CI-0001 [P2] Spot was held on 7.04% of chain publishes

- Workflow: topology; category: data-quality
- Seen 1 time(s), first 2026-11-26, last 2026-11-26
- Fingerprint: `7c6931d3aa14ccf6`

### CI-0004 [P2] /api/wall-chase-watch logged 1542 slow responses in one session

- Workflow: topology; category: latency
- Seen 1 time(s), first 2026-11-26, last 2026-11-26
- Fingerprint: `af5463d6fa25002c`

### CI-0005 [P2] /api/cockpit-data logged 536 slow responses in one session

- Workflow: topology; category: latency
- Seen 1 time(s), first 2026-11-26, last 2026-11-26
- Fingerprint: `ed5b41d44d1b751f`

### CI-0010 [P2] The Sentinel stream went silent and was resynced 20 times

- Workflow: order_flow; category: reliability
- Seen 2 time(s), first 2026-11-26, last 2026-11-27
- Fingerprint: `89562c25104b18c5`

### CI-0011 [P2] 4 paper entries were opened at or after 15:30

- Workflow: go_paper; category: rules
- Seen 1 time(s), first 2026-11-26, last 2026-11-26
- Fingerprint: `9c8ca31a1eabe5cc`

### CI-0013 [P2] Only 1 of 101 commentary lines came from the model; the rest used the fallback

- Workflow: commentary; category: reliability
- Seen 1 time(s), first 2026-11-26, last 2026-11-26
- Fingerprint: `c08a878bff36bd11`

### CI-0016 [P2] 1 watch episodes were still ACTIVE after the session

- Workflow: watch; category: data-truth
- Seen 1 time(s), first 2026-11-27, last 2026-11-27
- Fingerprint: `ddfdd8b47b053412`

### CI-0015 [P3] NIFTY tape carries 1 rows flagged stale

- Workflow: market_data; category: data-quality
- Seen 1 time(s), first 2026-11-27, last 2026-11-27
- Fingerprint: `0d8ffd4625bb2349`
