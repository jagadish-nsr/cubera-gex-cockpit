# Gamma-blast final window — notes and plan

Status: planning record, 18 Dec 2026. **Slice A + B implemented; Slice C era tag
landed; Slice C replay and Slice D still open.** Decision-support only —
not financial advice. Human confirms. No auto-execution.

This file keeps the review of a retail “expiry gamma blast” checklist, the senior
review of the first implementation plan, the correction that old blast research
is a prior rather than a veto, and the updated plan.

Related: `docs/gamma-blast-research.md`, `docs/gamma-blast-scoring-guide.md`,
`app/gammablast.py`, `app/expiry_desk.py`, `app/blast_risk.py`.

---

## 1. Source note (what was reviewed)

A practitioner note argued that in the expiry-day final window, spot and displayed
IV are poor entry anchors, and that traders should instead watch:

- Synthetic forward (`K + call LTP − put LTP`) as true ATM
- Combined ATM straddle as the cost of remaining movement
- After 15:00, a rolling settlement VWAP, because a late spike barely moves the
  30-minute average

It then proposed a four-condition “gamma blast” checklist, typically 13:45–14:45:

1. Tight multi-hour compression (example: Sensex range under 100–150 points for
   90–120 minutes) and a cheap ATM straddle
2. Heavy OI at one strike near spot
3. Synthetic forward breaks that strike while Put or Call OI falls
4. A 5- or 15-minute candle close beyond the afternoon box, with rising volume

Risk rails in the same note: ATM or 1-strike OTM from the synthetic, skip deep
OTM after 14:45, flatten around 15:00 if the break fails, take 1.5×–2.5× premium
rather than hold to the close, square ITM before exercise STT. It also said most
expiries pin, so a clock rule that buys naked options loses on the majority of
days.

The note is a useful **measurement list**. It is not a validated entry rule.

---

## 2. What this cockpit already has

Production GEX stays `short_call_short_put`. Walls are gamma-magnitude
concentration. POSITIVE / NEGATIVE is book balance, not a fade or chase.
Who hedges on NSE/BSE is unmeasured. OI is not buyer-versus-seller flow.

Already built, and reused rather than replaced:

| Piece | Where |
|---|---|
| Live location score, covering tape, pin/compress badge | `app/gammablast.py` |
| 13:45 freeze of ATM, magnet, parity; persistence cross; TRUE/WEAK/FAKE | `app/expiry_desk.py` |
| Paper flatten `FLAT_BY = 15:25` | `app/blast_study.py` |
| Size cut on coil / ACTIVE / PIN / FAKE; never a CE/PE quality boost | `app/blast_risk.py` |
| Parity spot `K + call − put` | `app/timeseries.py` `chain_parity_spot` |
| ATM straddle from the strike nearest **spot** | `web_server.py` `_atm_straddle_pts` |
| Max call OI / max put OI | `analytics/strikes.py` |
| Morning-range vs afternoon-range study | `scripts/analyze_blast_compression.py` |

Live blast capture on post-7-Dec expiries already ended near **15:29**
(Nifty 15 Dec, Sensex 10 Dec and 17 Dec). The blast card and
`FNO_CLOSE_MIN` still assume **15:40**.

---

## 3. Clock facts to VERIFY-LIVE before any constant changes

From NSE CAS 2.0 FAQ (applicable 7 Dec 2026) and the matching BSE notice.
Confirm on the circular and a live broker screen. Do not promote a news recap
into `config.py`.

| Contract | Expiry-day close | Settlement |
|---|---|---|
| Expiring index F&O | **15:30** | Constituent CTS VWAP **15:00–15:30** |
| Other index / stock F&O | **15:45** | Daily futures close uses the last-half-hour VWAP named in the circular |
| Cash | CTS to 15:30, then CAS | Official cash close can diverge from derivative settlement |

Two clock jobs, kept separate:

- **In this plan:** expiry-day cease of the **expiring** index book at 15:30,
  named and logged. After 15:30 the blast card must not score a dead 0-DTE ladder.
- **Out of this plan:** cockpit-wide move from 15:40 to 15:45 for non-expiring
  F&O, and CAS hour comments. That is a separate VERIFY-LIVE ops ticket.

At 15:31 on expiry day, check whether `dte_now` still marks 0-DTE or the chain
has rolled to next week. Either branch can print a stale map if the card still
thinks the session runs to 15:40.

Lots and steps stay in `config.INDICES`: Nifty 65 / step 50 / Tuesday;
Bank Nifty 30 / step 100 / last Tuesday of the month; Sensex 20 / step 100 /
Thursday. Never choose lot or weekday with `"NIFTY" in symbol`.

---

## 4. Review notes (kept)

### 4.1 First plan

The first plan mapped the retail note onto synthetic anchors, a four-condition
ALIGNED gate, strike/target rails, and a PIT study. Build order was clocks,
anchors, checklist, rails, then research.

### 4.2 Senior review

Approved the map-not-trade framing. Sent the plan back because:

- Phase 0 mixed the 0-DTE 15:30 cease with a cockpit-wide 15:45 rewrite.
- Switching `_atm_straddle_pts` to synthetic ATM would leak into commentary and
  shocks. Synthetic ATM belongs on the expiry desk only.
- Retargeting the frozen-K cross from spot to synthetic would silently change a
  calibrated study. Display synthetic; keep the current cross basis until a
  replay says otherwise.
- Suggested strikes, 1.5× targets, and box-height “targets” read as tickets on a
  card that already has a blast siren.
- Indicative settlement after 15:00 is the right third anchor **if the feed
  carries it**. This repo does not ingest it. Fail loud later; do not block the
  first slice.
- `NEGATIVE` / `spot < flip` already add blast points. New code does not add
  more sign-as-forecast. Leave the old scorer untouched in the first slice.

### 4.3 Correction: old research is a prior, not a veto

The senior review said the four-condition checklist “rebuilds a machine the
research already rejected.” That overstated the record.

`scripts/analyze_blast_compression.py` tested **morning** range 09:15–13:45
versus afternoon range after 13:45. The folklore was “quiet morning ⇒ blast.”
The result was vol persistence, including inside Sep25+. That is a prior against
**coil ⇒ expansion**. It is not a test of:

- a 90–120 minute **afternoon** box
- synthetic break
- short-window OI fall
- 5-minute futures close plus RVOL
- the four-way conjunction

Those labels were never the experiment. The July 2026 notes also predate
7 Dec 2026. `app/expiry_regime.py` still puts every day after 1 Sep 2025 in
`Sep25+`. Pooling post-CAS expiries into that bucket would hide a structural
break.

Nobody currently knows whether the old persistence result still holds after
CAS 2.0, or whether the four-condition rule has information. Uncertainty is a
reason to **measure**. It is not a reason to ship ALIGNED, and it is not a
reason to refuse to log the four facts.

Post-7-Dec weekly expiries known at planning time: Nifty 8 Dec and 15 Dec;
Sensex 10 Dec and 17 Dec. That sample can warn. It cannot calibrate thresholds.

---

## 5. Updated plan

Principle: **show the tape, journal the labels, withhold the verdict.**
Siren predicates, freeze, and `blast_risk` stay as they are until a
point-in-time study earns a change.

### Slice A — clock honesty for the expiring book

1. Empirical check on the next expiry: last print of the expiring chain, last
   blast tick, `is_market_open`, `dte_now` at 15:29 / 15:31 / 15:40.
2. Named constant: on an expiry day, the blast window for the **expiring**
   ladder ends at 15:30. Log it on every blast print.
3. After 15:30: no ACTIVE / COILING score on that dead ladder. Next-week
   contracts are a different book.
4. Non-expiry F&O close stays on the current cockpit clock until the separate
   15:45 ticket.

Hand tests: Sensex Thursday 15:31 does not score the expiring ladder. Nifty
Tuesday the same. Bank Nifty uses its own monthly flag. Off-expiry Wednesday is
unchanged by this slice.

Anchors in Slice B may land in parallel. The 15:30 cease must land before any
card still scores past 15:29.

### Slice B — expiry-desk anchors and the four measurements

Expiry-desk payload only. Rest of the cockpit keeps spot-ATM.

Print, with OI timestamp, lot, and step:

- Synthetic forward at the listed strike nearest spot: `K + C − P`. Log `DF ≈ 1`
  on expiry day. Prefer mid when last is stale. Missing call or put → blank.
- Spot − synthetic gap (same stale-spot idea as `chain_parity_spot`).
- Synthetic ATM = listed strike nearest that forward.
- Synthetic straddle = call + put at synthetic ATM, in points and as `%` of
  synthetic. No hardcoded “₹60–₹80 = blast.”
- Afternoon box: synthetic high−low over a named 90–120 minute window.
- Distance of synthetic to call-gamma wall, put-gamma wall, max call OI, max
  put OI.
- Short-window `cover_frac` at the relevant strike, plus a two-sided decay flag
  when call OI and put OI at that strike are both falling.
- 5-minute futures close versus the afternoon box, and futures time-of-day RVOL
  from sentinel. A 15-minute close is too slow once settlement averaging starts
  at 15:00.

Copy stays location language. No ALIGNED badge. No siren change. No suggested
strikes. No premium-multiple target. No CE/PE quality change.

Hand check: `K=83500`, `C=120`, `P=40` → synthetic `83580`, straddle `160`.
Spot `83520` is a 60-point gap.

Journal the new fields on the existing expiry-afternoon blast tape so the study
has live labels.

### Slice C — re-open the era and pre-register the study

1. Add a named era starting **2026-12-07** in `app/expiry_regime.py`. Keep
   `Sep25+` as the previous era. Do not mix 15:40-close days with 15:30-cease
   days.
2. Re-run the **old** morning-range compression test on post-7-Dec expiries as a
   health check of the prior. Report n. Do not fit new thresholds on that n.
3. Pre-register the four-condition labels **before** looking at premium P&L.
   Point-in-time: each label at minute t uses only data available at t.
4. Primary question: when all four labels are true, is the later premium path
   different from (a) any one label alone, (b) the existing persistence-cross +
   fast-TRUE read, and (c) a random expiry-afternoon minute at the same clock?
5. Costs: half-spread, not mid peak. Direction stays out. The rising leg is the
   location of the break.
6. Older 1-minute Dhan history may shape the measurement, labelled pre-CAS.
   Post-7-Dec days are the holdout. Do not tune on the holdout.
7. Two-sided OI fall is settlement-decay context, not ignition.

Promotion rule:

- Conjunction does not beat the controls after costs → stays a quiet map.
- Conjunction beats the controls **and** survives the new era split → a research
  strip may say the four boxes are checked, still with de-size, still with no
  auto-entry. 0-DTE premium buying stays a lottery until fill-realism says
  otherwise.
- Sample still tiny → print **insufficient n**, not a fitted cutoff.

Do not refit cover 30%, score 60, or Sensex 100–150 points on two December
expiries.

### Slice D — later, only after Slice C

- Indicative settlement ingest after 15:00, if the feed actually carries it.
  Otherwise fail loud: indicative settle unavailable. Do not invent a settle
  from last-tick spot.
- Clock and exercise-STT **reminders** on the expiry desk. No STT rupee amount
  until the current rate is verified.
- Optional research strip for “four boxes checked,” still off the siren unless
  Slice C promotion passed.
- Separate VERIFY-LIVE ticket for cockpit-wide 15:45 F&O close, CAS hours, and
  Muhurat clocks.

---

## 6. Out of scope

- Auto-entry, auto-exit, or staged 0-DTE buys
- “Dealers will defend / squeeze this wall”
- A second GEX sign model, a US pin playbook, or lot 100
- Replacing gamma walls with max OI
- ALIGNED / READY / BLAST language on the live card in Slices A–B
- Changing the frozen-K cross basis in the same change as the anchors
- Using displayed IV as the post-15:00 anchor
- Promoting lottery longs from blast journals

---

## 7. First implementation slice when coding starts

Slice A + Slice B. Slice C starts as soon as the new fields are journaled.
Slice D waits on evidence and on feed checks.

### Implemented 18 Dec 2026

- Named `EXPIRING_INDEX_CEASE_MIN` and `blast_close_min`. Expiry-day blast
  card, 1-min capture, and timeseries blast window stop at 15:30. Non-expiry
  F&O close unchanged.
- Empirical journals (score tape): Nifty 15 Dec and Sensex 10/17 Dec still
  printed COILING/ACTIVE at 15:30 and kept `in_blast_window=1` through 15:39.
  Nifty 8 Dec was already INACTIVE at 15:30.
- Expiry desk payload: synthetic, gap, ATM, straddle, afternoon box, wall/OI
  distances, two-sided decay, futures 5-min close vs box. No ALIGNED flag.
- Score journal columns added for those labels.
- `expiry_era` now splits `Dec26+` from 7 Dec 2026.

Slice C compression replay on post-7-Dec days is still a health check with
insufficient n. Slice D (indicative settle, STT, 15:45 cockpit clock) is open.

Capital and rupee stop remain user inputs. Until those exist, size stays the
current blast de-size multipliers, and every print stays “you confirm.”
