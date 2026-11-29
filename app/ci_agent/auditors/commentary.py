"""W7 commentary: entry volume, text source, wall-claim sanity, and duplicates.

Source: ``commentary.db`` ``commentary_entries``. ``facts_json.text_source`` says whether
the sentence came from the model or the deterministic fallback.
"""
from __future__ import annotations

import collections

from .base import AuditContext, AuditResult, SourceMissing, hhmm_to_min, no_data, safe_json

WORKFLOW = "commentary"
TITLE = "Commentary"
DB = "data/journal/commentary.db"

MIN_ENTRIES_FOR_RATIOS = 20
GENAI_MIN_SHARE_PCT = 10.0
DUPLICATE_WINDOW_MIN = 2
DUPLICATE_MAX = 5
# CLAUDE.md: never write "dealers will defend this wall". Banned phrases are checked verbatim.
BANNED_PHRASES = ("dealers will defend", "dealers must defend", "guaranteed pin", "will pin")


def audit(ctx: AuditContext) -> AuditResult:
    r = AuditResult(WORKFLOW, TITLE)
    try:
        conn = ctx.ro(DB)
    except SourceMissing as exc:
        return no_data(r, str(exc), files=["commentary/engine.py"]).finalize()
    try:
        rows = conn.execute("SELECT entry_id, ts, symbol, phase, headline, body, facts_json FROM commentary_entries "
                            "WHERE ts >= ? AND ts < ?", (ctx.session_date, ctx.next_day)).fetchall()
    finally:
        conn.close()

    if not rows:
        if ctx.is_session_day:
            r.add(category="availability", key="no-entries", severity="P1",
                  title="No commentary entries on a session day", evidence={"session_date": ctx.session_date},
                  files=["commentary/engine.py"])
        r.metrics["entries"] = 0
        return r.finalize()

    src = collections.Counter()
    for x in rows:
        facts = safe_json(x["facts_json"])
        src[facts.get("text_source") or "none"] += 1
    r.metrics.update({
        "entries": len(rows), "by_symbol": dict(collections.Counter(x["symbol"] for x in rows)),
        "by_phase": dict(collections.Counter(x["phase"] for x in rows)), "text_source": dict(src),
    })
    llm = src.get("genai", 0)
    scored = sum(v for k, v in src.items() if k != "none")
    if scored >= MIN_ENTRIES_FOR_RATIOS:
        r.metrics["genai_share_pct"] = round(100.0 * llm / scored, 1)
        if r.metrics["genai_share_pct"] < GENAI_MIN_SHARE_PCT:
            r.add(category="reliability", key="narrator-fallback-dominant", severity="P2",
                  title=f"Only {llm} of {scored} commentary lines came from the model; the rest used the fallback",
                  evidence=r.metrics["text_source"], files=["commentary/narrator/client.py"],
                  checks=["narrator timeout and model availability"])

    banned = [x["entry_id"] for x in rows
              if any(p in f"{x['headline'] or ''} {x['body'] or ''}".lower() for p in BANNED_PHRASES)]
    r.metrics["banned_phrase_entries"] = len(banned)
    if banned:
        r.add(category="rules", key="banned-hedge-claim", severity="P1",
              title=f"{len(banned)} commentary lines make an unconditional dealer-defence claim",
              evidence={"examples": banned[:5]}, files=["commentary/engine.py"],
              checks=["CLAUDE.md: never write 'dealers will defend this wall'"])

    # Same headline repeated for one symbol inside a short window: noise the trader has to read.
    seen = collections.defaultdict(list)
    for x in rows:
        seen[(x["symbol"], (x["headline"] or "").strip())].append(hhmm_to_min(x["ts"]) or 0)
    dup = 0
    for times in seen.values():
        times.sort()
        dup += sum(1 for a, b in zip(times, times[1:]) if b - a <= DUPLICATE_WINDOW_MIN)
    r.metrics["near_duplicate_lines"] = dup
    if dup > DUPLICATE_MAX:
        r.add(category="noise", key="duplicate-lines", severity="P3",
              title=f"{dup} commentary lines repeated the same headline within {DUPLICATE_WINDOW_MIN} min",
              evidence={"count": dup}, files=["commentary/engine.py"])
    return r.finalize()
