"""Structural reaction map — price levels already known to the cockpit.

Aggregates GEX concentrations, prior-session marks, day range, prior TPO value
area, futures volume-profile nodes (VPOC/HVN/LVN), and rule-based supply/demand
boxes into one reaction-candidate list. Overlaps are clusters within a
strike-step tolerance. This is a map, not a forecast that price will fade or
break a level.
"""

from __future__ import annotations

from typing import Any


def _f(raw: Any) -> float | None:
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    if val <= 0 or val != val:  # noqa: PLR0124 — NaN check
        return None
    return val


def _point(
    level_id: str,
    label: str,
    kind: str,
    price: float | None,
    *,
    source: str,
    date: str | None = None,
) -> dict | None:
    if price is None:
        return None
    out = {
        "id": level_id,
        "label": label,
        "kind": kind,
        "price": round(price, 1),
        "lo": None,
        "hi": None,
        "source": source,
    }
    if date:
        out["date"] = date
    return out


def _band(
    level_id: str,
    label: str,
    kind: str,
    lo: float | None,
    hi: float | None,
    *,
    source: str,
    poc: float | None = None,
    inside: bool | None = None,
    date: str | None = None,
) -> dict | None:
    if lo is None or hi is None or hi < lo:
        return None
    out = {
        "id": level_id,
        "label": label,
        "kind": kind,
        "price": round(poc if poc is not None else (lo + hi) / 2.0, 1),
        "lo": round(lo, 1),
        "hi": round(hi, 1),
        "source": source,
    }
    if poc is not None:
        out["poc"] = round(poc, 1)
    if inside is not None:
        out["inside"] = bool(inside)
    if date:
        out["date"] = date
    return out


def _anchor(level: dict) -> float:
    if level.get("lo") is not None and level.get("hi") is not None:
        return float(level["price"])
    return float(level["price"])


def _near(a: float, b: float, tol: float) -> bool:
    return abs(a - b) <= tol


def _level_near(level: dict, price: float, tol: float) -> bool:
    lo = level.get("lo")
    hi = level.get("hi")
    if lo is not None and hi is not None:
        return (float(lo) - tol) <= price <= (float(hi) + tol)
    return _near(float(level["price"]), price, tol)


def _member_prices(level: dict) -> list[float]:
    """Anchor only — a wide value-area band must not inflate overlap diameter."""
    return [float(level["price"])]


def _pair_near(left: dict, right: dict, tol: float) -> bool:
    """True when two levels share a price neighbourhood within ``tol``."""
    left_anchor = _anchor(left)
    right_anchor = _anchor(right)
    if _near(left_anchor, right_anchor, tol):
        return True
    # Point inside / near a band edge (not the whole band diameter).
    if left.get("lo") is not None and left.get("hi") is not None:
        if _level_near(left, right_anchor, tol):
            return True
    if right.get("lo") is not None and right.get("hi") is not None:
        if _level_near(right, left_anchor, tol):
            return True
    return False


def _find_overlaps(levels: list[dict], tol: float) -> list[dict]:
    """Cluster levels that sit in the same neighbourhood.

    Pairwise proximity uses ``tol``. Components are kept only when their
    price diameter is ≤ ``tol``, so a chain of steps does not merge the
    whole ladder into one fake overlap.
    """
    if len(levels) < 2:
        return []

    max_span = float(tol)
    parent = {lv["id"]: lv["id"] for lv in levels}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def component_of(root: str) -> list[dict]:
        return [lv for lv in levels if find(lv["id"]) == root]

    def diameter(members: list[dict]) -> float:
        prices = [p for m in members for p in _member_prices(m)]
        return max(prices) - min(prices) if prices else 0.0

    by_id = {lv["id"]: lv for lv in levels}
    ids = list(by_id)
    for i, left_id in enumerate(ids):
        left = by_id[left_id]
        for right_id in ids[i + 1 :]:
            right = by_id[right_id]
            if not _pair_near(left, right, tol):
                continue
            ra, rb = find(left_id), find(right_id)
            if ra == rb:
                continue
            merged = component_of(ra) + component_of(rb)
            if diameter(merged) <= max_span:
                parent[rb] = ra

    clusters: dict[str, list[dict]] = {}
    for lv in levels:
        clusters.setdefault(find(lv["id"]), []).append(lv)

    overlaps = []
    for members in clusters.values():
        if len(members) < 2:
            continue
        prices = [p for m in members for p in _member_prices(m)]
        lo, hi = min(prices), max(prices)
        # Prefer GEX / DEX / session labels first for a readable chip title.
        kind_rank = {"gex": 0, "dex": 1, "session": 2, "tpo": 3, "vp": 4, "sd": 5, "oi": 6}
        members_sorted = sorted(
            members,
            key=lambda m: (kind_rank.get(m.get("kind"), 9), m["label"]),
        )
        overlaps.append({
            "label": " · ".join(m["label"] for m in members_sorted),
            "lo": round(lo, 1),
            "hi": round(hi, 1),
            "mid": round((lo + hi) / 2.0, 1),
            "members": [m["id"] for m in members_sorted],
        })
    overlaps.sort(key=lambda row: row["mid"], reverse=True)
    return overlaps


def _chip_for(level: dict, spot: float, overlap_ids: set[str]) -> dict:
    dist = round(float(level["price"]) - float(spot), 1)
    sign = "+" if dist >= 0 else ""
    if level.get("lo") is not None and level.get("hi") is not None:
        display = f"{level['lo']:,.0f}–{level['hi']:,.0f}"
        if level.get("poc") is not None:
            display = f"POC {level['poc']:,.0f} · {display}"
    else:
        display = f"{level['price']:,.0f}"
    chip = {
        "id": level["id"],
        "tag": level["label"],
        "display": display,
        "price": level["price"],
        "lo": level.get("lo"),
        "hi": level.get("hi"),
        "source": level["source"],
        "kind": level["kind"],
        "overlap": level["id"] in overlap_ids,
        "dist_pts": dist,
        "dist_text": f"{sign}{dist:,.0f} pts",
    }
    if level.get("side"):
        chip["side"] = level["side"]
    if level.get("impulse_pts") is not None:
        chip["impulse_pts"] = level["impulse_pts"]
    return chip


def _summary(
    spot: float,
    levels: list[dict],
    overlaps: list[dict],
    value_area: dict | None,
    *,
    n_vp: int = 0,
    n_sd: int = 0,
) -> str:
    bits = []
    if value_area and value_area.get("inside") is True:
        bits.append("Spot inside prior value area")
    elif value_area and value_area.get("inside") is False:
        bits.append("Spot outside prior value area")
    if n_vp:
        bits.append(f"{n_vp} volume-profile node{'s' if n_vp != 1 else ''}")
    if n_sd:
        bits.append(f"{n_sd} supply/demand box{'es' if n_sd != 1 else ''}")
    if overlaps:
        bits.append(f"{len(overlaps)} overlap{'s' if len(overlaps) != 1 else ''} near concentration")
    else:
        bits.append("No multi-source overlaps within one strike step")
    above = sum(1 for lv in levels if float(lv["price"]) > float(spot))
    below = sum(1 for lv in levels if float(lv["price"]) < float(spot))
    bits.append(f"{above} above / {below} below spot")
    return " · ".join(bits) + ". Reaction candidates only."


def _vp_levels(volume_profile: dict | None, session_vpoc: dict | None) -> list[dict]:
    levels: list[dict] = []
    vp = volume_profile or {}
    vp_day = vp.get("day")
    vpoc = _f(vp.get("vpoc"))
    if vpoc is not None:
        # volume_profile is the sealed/prior profile — not today's session VPOC.
        levels.append(_point("vpoc", "Prior VPOC", "vp", vpoc, source="VP·prior", date=vp_day))
    for i, node in enumerate(vp.get("hvns") or []):
        levels.append(
            _point(f"hvn_{i}", f"HVN {i + 1}", "vp", _f(node.get("price")), source="VP", date=vp_day)
        )
    for i, node in enumerate(vp.get("lvns") or []):
        levels.append(
            _point(f"lvn_{i}", f"LVN {i + 1}", "vp", _f(node.get("price")), source="VP", date=vp_day)
        )
    vah, val = _f(vp.get("vah")), _f(vp.get("val"))
    if vah is not None and val is not None:
        levels.append(
            _band(
                "vp_value_area",
                "VP value area",
                "vp",
                val,
                vah,
                source="VP",
                poc=vpoc,
                date=vp_day,
            )
        )
    sess = session_vpoc or {}
    levels.append(
        _point(
            "session_vpoc",
            "Session VPOC",
            "vp",
            _f(sess.get("price")),
            source="VP·today",
            date=sess.get("day"),
        )
    )
    return [lv for lv in levels if lv is not None]


def _sd_levels(supply_demand: list[dict] | None) -> list[dict]:
    levels: list[dict] = []
    counters = {"supply": 0, "demand": 0}
    for zone in supply_demand or []:
        side = str(zone.get("side") or "").lower()
        if side not in ("supply", "demand"):
            continue
        label = "Supply" if side == "supply" else "Demand"
        idx = counters[side]
        counters[side] = idx + 1
        item = _band(
            f"{side}_{idx}",
            f"{label} zone",
            "sd",
            _f(zone.get("lo")),
            _f(zone.get("hi")),
            source="S/D",
            date=zone.get("day"),
        )
        if item is None:
            continue
        item["side"] = side
        item["impulse_pts"] = zone.get("impulse_pts")
        item["strength"] = zone.get("strength")
        item["rule"] = zone.get("rule")
        item["mitigated"] = bool(zone.get("mitigated"))
        levels.append(item)
    return levels


_BASE_TAG = {
    "call_wall": ("CW", "stop"),
    "put_wall": ("PW", "go"),
    "gamma_flip": ("G-Flip", "spark"),
    "dex_flip": ("D-Flip", "spark"),
    "call_delta_wall": ("CδW", "stop"),
    "put_delta_wall": ("PδW", "go"),
    "magnet": ("Mag", "purple"),
    "max_pain": ("MP", "mute"),
    "prior_high": ("PDH", "warn"),
    "prior_low": ("PDL", "warn"),
    "prior_close": ("PDC", "warn"),
    "day_high": ("DayH", "warn"),
    "day_low": ("DayL", "warn"),
    "day_open": ("Open", "warn"),
    "put_oi": ("PutOI", "mute"),
    "call_oi": ("CallOI", "mute"),
}


def _tag_and_tone(lv: dict) -> tuple[str, str]:
    lid = str(lv.get("id") or "")
    if lid in _BASE_TAG:
        return _BASE_TAG[lid]
    if lid.startswith("supply_"):
        return ("Supply", "stop")
    if lid.startswith("demand_"):
        return ("Demand", "go")
    if lid.startswith("hvn_") or lid.startswith("s_hvn_"):
        return ("HVN" if not lid.startswith("s_") else "sHVN", "spark")
    if lid.startswith("lvn_") or lid.startswith("s_lvn_"):
        return ("LVN" if not lid.startswith("s_") else "sLVN", "mute")
    if lid == "vpoc":
        return ("VPOC", "spark")
    if lid == "session_vpoc":
        return ("sVPOC", "spark")
    return (str(lv.get("tag") or lv.get("label") or lid), "mute")


def _build_chase_ladder(
    spot_f: float,
    step: float,
    tol: float,
    base_levels: list[dict],
    *,
    value_area: dict,
    developing_tpo: dict | None,
    volume_profile: dict | None,
    session_vp: dict | None,
    session_vpoc: dict | None,
    chase_state: dict | None,
) -> dict:
    """Build the unified Price-Sorted Chase Ladder for the Structural Map card."""
    nodes: list[dict] = []

    # 1. Live GEX, Session marks, OI, and S/D boxes (always current-session map marks)
    for lv in base_levels:
        lid = str(lv.get("id") or "")
        if lid in ("value_area", "vp_value_area", "poc", "vpoc", "session_vpoc"):
            continue
        if lid.startswith(("hvn_", "lvn_")):
            continue
        tag, tone = _tag_and_tone(lv)
        px = float(lv["price"])
        is_sd = lv.get("kind") == "sd"
        nodes.append({
            "id": lid,
            "tag": tag,
            "tone": tone,
            "kind": lv.get("kind") or "map",
            "price": round(px, 1),
            "lo": lv.get("lo"),
            "hi": lv.get("hi"),
            "status": "map" if is_sd else "live",
            "target_eligible": False,
            "map_only": is_sd,
            "session_date": lv.get("date"),
            "sub": f"{lv.get('source') or ''} {str(lv.get('date') or '')[5:]}".strip(),
            "mitigated_ts": None,
            "pending_run_ts": None,
            "unverified": False,
            "basis": None,
        })

    # 2. Persisted 10-session TPO + VP ledger (or fallback to stateless inputs)
    ledger_items = list((chase_state or {}).get("items") or [])
    if ledger_items:
        for it in ledger_items:
            kind = str(it.get("kind") or "vp")
            ltype = str(it.get("level_type") or "")
            tone = "purple" if kind == "tpo" else ("mute" if ltype.startswith("VP_LVN") else "spark")
            st = str(it.get("status") or "active")
            sd = str(it.get("session_date") or "")
            when = "today" if it.get("status") == "developing" else (f"prior · {sd[5:]}" if sd else "prior")
            if st in ("swept", "run") and it.get("mitigated_ts"):
                when = f"{st} {str(it['mitigated_ts'])[11:16]}"
            elif it.get("basis") is not None and kind == "vp":
                when = f"{when} cash-adj"
            nodes.append({
                "id": it["id"],
                "tag": it.get("tag") or it.get("label") or ltype,
                "tone": tone,
                "kind": kind,
                "price": float(it["price"]),
                "lo": None,
                "hi": None,
                "status": st,
                "target_eligible": bool(it.get("target_eligible")),
                "map_only": bool(it.get("map_only")),
                "session_date": sd or None,
                "sub": when,
                "mitigated_ts": it.get("mitigated_ts"),
                "pending_run_ts": it.get("pending_run_ts"),
                "unverified": bool(it.get("unverified")),
                "unchecked_days": list(it.get("unchecked_days") or []),
                "basis": it.get("basis"),
            })
    else:
        # Stateless fallback when ledger is absent (e.g. isolated unit tests)
        va_day = str(value_area.get("date") or "")
        for key, tag in (("vah", "TPO VAH"), ("poc", "TPO POC"), ("val", "TPO VAL")):
            px = _f(value_area.get(key))
            if px is not None:
                nodes.append({
                    "id": f"fallback_tpo_{key}",
                    "tag": tag,
                    "tone": "purple",
                    "kind": "tpo",
                    "price": round(px, 1),
                    "lo": None,
                    "hi": None,
                    "status": "active",
                    "target_eligible": True,
                    "map_only": False,
                    "session_date": va_day or None,
                    "sub": f"prior · {va_day[5:]}" if va_day else "prior",
                    "mitigated_ts": None,
                    "pending_run_ts": None,
                    "unverified": False,
                    "basis": None,
                })
        vp = volume_profile or {}
        vp_day = str(vp.get("day") or "")
        for key, tag in (("vah", "VP VAH"), ("vpoc", "VPOC"), ("val", "VP VAL")):
            px = _f(vp.get(key))
            if px is not None:
                nodes.append({
                    "id": f"fallback_vp_{key}",
                    "tag": tag,
                    "tone": "spark",
                    "kind": "vp",
                    "price": round(px, 1),
                    "lo": None,
                    "hi": None,
                    "status": "active",
                    "target_eligible": True,
                    "map_only": False,
                    "session_date": vp_day or None,
                    "sub": f"prior · {vp_day[5:]}" if vp_day else "prior",
                    "mitigated_ts": None,
                    "pending_run_ts": None,
                    "unverified": False,
                    "basis": vp.get("basis"),
                })
        for i, h in enumerate(vp.get("hvns") or [], start=1):
            px = _f(h.get("price"))
            if px is not None:
                nodes.append({
                    "id": f"fallback_hvn_{i}",
                    "tag": f"HVN {i}",
                    "tone": "spark",
                    "kind": "vp",
                    "price": round(px, 1),
                    "lo": None,
                    "hi": None,
                    "status": "active",
                    "target_eligible": True,
                    "map_only": False,
                    "session_date": vp_day or None,
                    "sub": f"prior · {vp_day[5:]}" if vp_day else "prior",
                    "mitigated_ts": None,
                    "pending_run_ts": None,
                    "unverified": False,
                    "basis": vp.get("basis"),
                })
        for i, lvn in enumerate(vp.get("lvns") or [], start=1):
            px = _f(lvn.get("price"))
            if px is not None:
                nodes.append({
                    "id": f"fallback_lvn_{i}",
                    "tag": f"LVN {i}",
                    "tone": "mute",
                    "kind": "vp",
                    "price": round(px, 1),
                    "lo": None,
                    "hi": None,
                    "status": "active",
                    "target_eligible": False,
                    "map_only": True,
                    "session_date": vp_day or None,
                    "sub": "prior · fast zone",
                    "mitigated_ts": None,
                    "pending_run_ts": None,
                    "unverified": False,
                    "basis": vp.get("basis"),
                })

    # Add developing TPO / VP when ledger didn't already supply them
    has_dev_tpo = any(n["kind"] == "tpo" and n["status"] == "developing" for n in nodes)
    if not has_dev_tpo and developing_tpo:
        for key, tag in (("vah", "dVAH"), ("poc", "dPOC"), ("val", "dVAL")):
            px = _f(developing_tpo.get(key))
            if px is not None:
                nodes.append({
                    "id": f"dev_tpo_{key}",
                    "tag": tag,
                    "tone": "purple",
                    "kind": "tpo",
                    "price": round(px, 1),
                    "lo": None,
                    "hi": None,
                    "status": "developing",
                    "target_eligible": False,
                    "map_only": True,
                    "session_date": None,
                    "sub": "today TPO · developing",
                    "mitigated_ts": None,
                    "pending_run_ts": None,
                    "unverified": False,
                    "basis": None,
                })

    has_dev_vp = any(n["kind"] == "vp" and n["status"] == "developing" for n in nodes)
    svp = session_vp or {}
    if not has_dev_vp and svp:
        for key, tag in (("vah", "sVAH"), ("vpoc", "sVPOC"), ("val", "sVAL")):
            px = _f(svp.get(key))
            if px is not None:
                nodes.append({
                    "id": f"dev_vp_{key}",
                    "tag": tag,
                    "tone": "spark",
                    "kind": "vp",
                    "price": round(px, 1),
                    "lo": None,
                    "hi": None,
                    "status": "developing",
                    "target_eligible": False,
                    "map_only": True,
                    "session_date": svp.get("day"),
                    "sub": "today VP · developing",
                    "mitigated_ts": None,
                    "pending_run_ts": None,
                    "unverified": False,
                    "basis": svp.get("basis"),
                })
    elif not has_dev_vp and session_vpoc and _f(session_vpoc.get("price")) is not None:
        nodes.append({
            "id": "dev_vp_vpoc",
            "tag": "sVPOC",
            "tone": "spark",
            "kind": "vp",
            "price": round(float(session_vpoc["price"]), 1),
            "lo": None,
            "hi": None,
            "status": "developing",
            "target_eligible": False,
            "map_only": True,
            "session_date": session_vpoc.get("day"),
            "sub": "today VP · developing",
            "mitigated_ts": None,
            "pending_run_ts": None,
            "unverified": False,
            "basis": session_vpoc.get("basis"),
        })

    # 3. Diameter-bounded clustering within tol (sorted low -> high, then reversed high -> low)
    nodes.sort(key=lambda n: n["price"])
    clusters: list[dict] = []
    for n in nodes:
        last = clusters[-1] if clusters else None
        if last is not None:
            cand_prices = [x["price"] for x in last["nodes"]] + [n["price"]]
            if (max(cand_prices) - min(cand_prices)) <= tol:
                last["nodes"].append(n)
                last["anchor"] = sum(cand_prices) / len(cand_prices)
                continue
        clusters.append({"nodes": [n], "anchor": n["price"]})

    chase_info = (chase_state or {}).get("chase")
    nxt_up = (chase_state or {}).get("next_above")
    nxt_dn = (chase_state or {}).get("next_below")
    chase_target_id = ((chase_info or {}).get("target") or {}).get("id")
    nxt_up_id = (nxt_up or {}).get("id")
    nxt_dn_id = (nxt_dn or {}).get("id")

    # Fallback NEXT/CHASE from stateless eligible nodes if chase_state was absent
    if not chase_state:
        elig = [n for n in nodes if n["status"] == "active" and n["target_eligible"]]
        above = [n for n in elig if n["price"] >= spot_f]
        below = [n for n in elig if n["price"] < spot_f]
        nxt_up = min(above, key=lambda n: n["price"]) if above else None
        nxt_dn = max(below, key=lambda n: n["price"]) if below else None
        nxt_up_id = nxt_up["id"] if nxt_up else None
        nxt_dn_id = nxt_dn["id"] if nxt_dn else None

    zones: list[dict] = []
    for c in clusters:
        c_nodes = c["nodes"]
        anchor = round(float(c["anchor"]), 1)
        dist = round(anchor - spot_f, 1)
        dist_steps = round(dist / max(step, 1.0), 1)
        seen_tags: set[str] = set()
        tags: list[dict] = []
        for n in c_nodes:
            if n["tag"] in seen_tags:
                continue
            seen_tags.add(n["tag"])
            tags.append({"text": n["tag"], "tone": n["tone"], "kind": n["kind"], "id": n["id"]})

        confluence = len(tags) >= 2
        is_tpovp = any(n["kind"] in ("tpo", "vp") for n in c_nodes)
        ids_in = {n["id"] for n in c_nodes}
        has_active = any(n["status"] == "active" for n in c_nodes)
        has_dev = any(n["status"] == "developing" for n in c_nodes)
        has_live = any(n["status"] == "live" for n in c_nodes)
        has_pending = any(n.get("pending_run_ts") for n in c_nodes)
        has_unverified = any(n.get("unverified") for n in c_nodes)
        mit_nodes = [n for n in c_nodes if n["status"] in ("swept", "run")]
        only_map = all(n.get("map_only") for n in c_nodes)

        is_chase = bool(chase_target_id and chase_target_id in ids_in)
        is_next = bool((nxt_up_id and nxt_up_id in ids_in) or (nxt_dn_id and nxt_dn_id in ids_in))

        badge = ""
        badge_tone = "mute"
        role = "target"
        status = "active" if (has_active or has_live) else ("developing" if has_dev else (mit_nodes[0]["status"] if mit_nodes else "map"))

        if is_chase and chase_info:
            badge = f"CHASE {chase_info['direction']}"
            badge_tone = "success"
            role = "chase"
        elif is_next:
            badge = "NEXT"
            badge_tone = "primary"
            role = "next"
        elif has_pending:
            badge = "RUN?"
            badge_tone = "warn"
        elif mit_nodes and not (has_active or has_live or has_dev):
            st_mit = mit_nodes[0]["status"]
            badge = st_mit.upper()
            badge_tone = "warn" if st_mit == "swept" else "stop"
            role = st_mit
        elif has_dev and not (has_active or has_live):
            badge = "DEV"
            badge_tone = "mute"
            role = "dev"
        elif only_map:
            badge = "MAP"
            badge_tone = "mute"
            role = "map"
        elif confluence:
            badge = "CONF"
            badge_tone = "warn"

        sd_band = next((n for n in c_nodes if n["kind"] == "sd" and n.get("lo") and n.get("hi")), None)
        price_text = (
            f"{int(round(sd_band['lo'])):,}–{int(round(sd_band['hi'])):,}"
            if (sd_band and len(c_nodes) == 1)
            else f"{int(round(anchor)):,}"
        )
        subs = []
        for n in c_nodes:
            if n.get("sub") and n["sub"] not in subs:
                subs.append(n["sub"])
        zones.append({
            "price": anchor,
            "price_text": price_text,
            "tags": tags,
            "confluence": confluence,
            "is_tpovp": is_tpovp,
            "status": status,
            "role": role,
            "badge": badge,
            "badge_tone": badge_tone,
            "unverified": has_unverified,
            "sub": " · ".join(subs[:2]),
            "dist_pts": dist,
            "dist_steps": dist_steps,
            "abs_dist": abs(dist),
        })

    zones.sort(key=lambda z: z["price"], reverse=True)

    # Mark top-7 nearest zones (prioritizing CHASE/NEXT + nearest to spot) for default compact view
    ranked = sorted(
        zones,
        key=lambda z: (
            0 if z["role"] in ("chase", "next") else (1 if z["confluence"] else 2),
            z["abs_dist"],
        ),
    )
    nearest_prices = {z["price"] for z in ranked[:8]}
    for z in zones:
        z["focus"] = z["price"] in nearest_prices

    vp_prior = volume_profile or {}
    vp_lo, vp_hi = _f(vp_prior.get("val")), _f(vp_prior.get("vah"))
    inside_vp = (vp_lo <= spot_f <= vp_hi) if (vp_lo is not None and vp_hi is not None) else None
    tpo_shape = None
    if developing_tpo and developing_tpo.get("shape"):
        tpo_shape = str(developing_tpo["shape"])
    basis_val = vp_prior.get("basis") if vp_prior.get("basis") is not None else svp.get("basis")
    basis_adj = bool(vp_prior.get("basis_adjusted") or svp.get("basis_adjusted"))
    basis_status = None
    basis_note = None
    if isinstance(chase_state, dict):
        basis_status = chase_state.get("basis_status")
        basis_note = chase_state.get("basis_note")
    # Prefer explicit status from volume_profile meta if present
    if vp_prior.get("basis_status"):
        basis_status = vp_prior.get("basis_status")
    if svp.get("basis_status"):
        basis_status = svp.get("basis_status") or basis_status
    if basis_adj and basis_val is not None:
        basis_status = "ok"

    return {
        "spot": round(spot_f, 1),
        "step": float(step),
        "zones": zones,
        "n_zones": len(zones),
        "n_confluence": sum(1 for z in zones if z["confluence"]),
        "next_above": nxt_up,
        "next_below": nxt_dn,
        "chase": chase_info,
        "inside_tpo_va": value_area.get("inside"),
        "inside_vp_va": inside_vp,
        "tpo_va": {
            "val": _f(value_area.get("val")),
            "vah": _f(value_area.get("vah")),
            "poc": _f(value_area.get("poc")),
        },
        "vp_va": {
            "val": vp_lo,
            "vah": vp_hi,
            "poc": _f(vp_prior.get("vpoc")),
        },
        "tpo_shape": tpo_shape,
        "basis": basis_val,
        "basis_adjusted": basis_adj,
        "basis_status": basis_status or ("ok" if basis_adj else None),
        "basis_note": basis_note,
        "rule": (
            "Map state only — not a trade cue or forecast. Names the next unmitigated level "
            "in the last mitigation's direction. 15m cash mitigation: SWEPT = wick & close "
            "back · RUN = close ≥1 strike beyond · LVN / DEV / S/D = MAP-only · TPO & VP carry up to 10 sessions."
        ),
    }


def build_structural_map(
    spot: float,
    *,
    call_wall: float | None = None,
    put_wall: float | None = None,
    gamma_flip: float | None = None,
    dex_flip: float | None = None,
    call_delta_wall: float | None = None,
    put_delta_wall: float | None = None,
    magnet: float | None = None,
    max_pain: float | None = None,
    prior_marks: dict | None = None,
    day_ohlc: dict | None = None,
    value_area: dict | None = None,
    standing_oi: dict | None = None,
    volume_profile: dict | None = None,
    session_vpoc: dict | None = None,
    supply_demand: list[dict] | None = None,
    developing_tpo: dict | None = None,
    session_vp: dict | None = None,
    chase_state: dict | None = None,
    basis_status: str | None = None,
    basis_note: str | None = None,
    strike_step: float = 50.0,
    overlap_tol: float | None = None,
) -> dict:
    """Build the structural reaction map from already-computed cockpit levels."""
    spot_f = _f(spot)
    if spot_f is None:
        return {
            "spot": None,
            "levels": [],
            "overlaps": [],
            "chips": [],
            "summary": "No spot for a structural map.",
            "overlap_tol": float(overlap_tol or strike_step),
            "volume_profile": None,
            "supply_demand": [],
            "chase_ladder": None,
            "basis_status": basis_status,
            "basis_note": basis_note,
        }

    tol = float(overlap_tol if overlap_tol is not None else max(float(strike_step), 1.0))
    prior = prior_marks or {}
    day = day_ohlc or {}
    va = value_area or {}
    oi = standing_oi or {}
    prior_day = prior.get("date")
    va_day = va.get("date")

    levels: list[dict] = []
    for item in (
        _point("call_wall", "Call wall", "gex", _f(call_wall), source="GEX"),
        _point("put_wall", "Put wall", "gex", _f(put_wall), source="GEX"),
        _point("gamma_flip", "Call−put balance", "gex", _f(gamma_flip), source="GEX"),
        _point("dex_flip", "DEX inventory balance", "dex", _f(dex_flip), source="DEX"),
        _point("call_delta_wall", "Call δ-wall", "dex", _f(call_delta_wall), source="DEX"),
        _point("put_delta_wall", "Put δ-wall", "dex", _f(put_delta_wall), source="DEX"),
        _point("magnet", "Magnet", "gex", _f(magnet), source="GEX"),
        _point("max_pain", "Max pain", "gex", _f(max_pain), source="GEX"),
        _point("prior_high", "Prior high", "session", _f(prior.get("high")), source="PDH", date=prior_day),
        _point("prior_low", "Prior low", "session", _f(prior.get("low")), source="PDL", date=prior_day),
        _point("prior_close", "Prior close", "session", _f(prior.get("close")), source="PDC", date=prior_day),
        _point("day_high", "Day high", "session", _f(day.get("high")), source="Session"),
        _point("day_low", "Day low", "session", _f(day.get("low")), source="Session"),
        _point("day_open", "Day open", "session", _f(day.get("open")), source="Session"),
        _point("put_oi", "Put OI centre", "oi", _f(oi.get("put_centre")), source="OI"),
        _point("call_oi", "Call OI centre", "oi", _f(oi.get("call_centre")), source="OI"),
        _band(
            "value_area",
            "Prior value area",
            "tpo",
            _f(va.get("val")),
            _f(va.get("vah")),
            source="TPO",
            poc=_f(va.get("poc")),
            inside=va.get("inside"),
            date=va_day,
        ),
        _point("poc", "Prior POC", "tpo", _f(va.get("poc")), source="TPO", date=va_day),
    ):
        if item is not None:
            levels.append(item)

    # Drop POC point when the value-area band already carries the same POC —
    # keep the band as the primary TPO object; POC remains on the band payload.
    if any(lv["id"] == "value_area" for lv in levels):
        levels = [lv for lv in levels if lv["id"] != "poc"]

    vp_levels = _vp_levels(volume_profile, session_vpoc)
    sd_levels = _sd_levels(supply_demand)
    levels.extend(vp_levels)
    levels.extend(sd_levels)

    overlaps = _find_overlaps(levels, tol)
    overlap_ids = {mid for row in overlaps for mid in row["members"]}
    chips = [_chip_for(lv, spot_f, overlap_ids) for lv in levels]
    chips.sort(key=lambda row: float(row["price"]), reverse=True)

    cs = dict(chase_state or {})
    if basis_status:
        cs["basis_status"] = basis_status
    if basis_note:
        cs["basis_note"] = basis_note
    vp_meta = dict(volume_profile) if isinstance(volume_profile, dict) else {}
    svp_meta = dict(session_vp) if isinstance(session_vp, dict) else {}
    if basis_status:
        if vp_meta:
            vp_meta["basis_status"] = basis_status
        if svp_meta:
            svp_meta["basis_status"] = basis_status

    chase_ladder = _build_chase_ladder(
        spot_f,
        float(strike_step),
        tol,
        levels,
        value_area=va,
        developing_tpo=developing_tpo,
        volume_profile=vp_meta or volume_profile,
        session_vp=svp_meta or session_vp,
        session_vpoc=session_vpoc,
        chase_state=cs,
    )
    if chase_ladder is not None:
        if basis_note and not chase_ladder.get("basis_note"):
            chase_ladder["basis_note"] = basis_note
        if basis_status and not chase_ladder.get("basis_status"):
            chase_ladder["basis_status"] = basis_status

    return {
        "spot": round(spot_f, 1),
        "levels": levels,
        "overlaps": overlaps,
        "chips": chips,
        "summary": _summary(
            spot_f,
            levels,
            overlaps,
            va if va.get("poc") is not None else None,
            n_vp=len(vp_levels),
            n_sd=len(sd_levels),
        ),
        "overlap_tol": tol,
        "volume_profile": volume_profile,
        "session_vpoc": session_vpoc,
        "session_vp": session_vp,
        "supply_demand": list(supply_demand or []),
        "chase_ladder": chase_ladder,
        "basis_status": (chase_ladder or {}).get("basis_status") or basis_status,
        "basis_note": (chase_ladder or {}).get("basis_note") or basis_note,
    }


def mark_ladder_structural(
    ladder: list[dict],
    structural_map: dict | None,
    strike_step: float,
) -> None:
    """Tag nearest ladder rows for value-area / day marks (mutates in place)."""
    if not ladder or not structural_map:
        return
    step = float(strike_step)
    level_flags = (
        ("prior_high", "is_prior_high"),
        ("prior_low", "is_prior_low"),
        ("prior_close", "is_prior_close"),
        ("day_high", "is_day_high"),
        ("day_low", "is_day_low"),
        ("poc", "is_poc"),
        ("value_area", None),  # handled via vah/val/poc below
    )
    by_id = {lv["id"]: lv for lv in structural_map.get("levels") or []}

    for row in ladder:
        row.setdefault("is_day_high", False)
        row.setdefault("is_day_low", False)
        row.setdefault("is_vah", False)
        row.setdefault("is_val", False)
        row.setdefault("is_poc", False)
        row.setdefault("is_vpoc", False)
        row.setdefault("is_hvn", False)
        row.setdefault("is_lvn", False)
        row.setdefault("is_supply", False)
        row.setdefault("is_demand", False)
        row.setdefault("is_structural_overlap", False)

    def _tag(price: float | None, flag: str) -> None:
        if price is None:
            return
        nearest = min(ladder, key=lambda row: abs(float(row["strike"]) - float(price)))
        if abs(float(nearest["strike"]) - float(price)) <= step:
            nearest[flag] = True

    for level_id, flag in level_flags:
        if flag is None:
            continue
        lv = by_id.get(level_id)
        if lv:
            _tag(lv.get("price"), flag)

    va = by_id.get("value_area")
    if va:
        _tag(va.get("hi"), "is_vah")
        _tag(va.get("lo"), "is_val")
        _tag(va.get("poc") or va.get("price"), "is_poc")

    for lv in structural_map.get("levels") or []:
        lid = str(lv.get("id") or "")
        if lid == "vpoc" or lid == "session_vpoc":
            _tag(lv.get("price"), "is_vpoc")
        elif lid.startswith("hvn_"):
            _tag(lv.get("price"), "is_hvn")
        elif lid.startswith("lvn_"):
            _tag(lv.get("price"), "is_lvn")
        elif lid.startswith("supply_"):
            _tag(lv.get("price"), "is_supply")
            _tag(lv.get("lo"), "is_supply")
            _tag(lv.get("hi"), "is_supply")
        elif lid.startswith("demand_"):
            _tag(lv.get("price"), "is_demand")
            _tag(lv.get("lo"), "is_demand")
            _tag(lv.get("hi"), "is_demand")

    overlap_mids = {float(row["mid"]) for row in structural_map.get("overlaps") or []}
    for mid in overlap_mids:
        nearest = min(ladder, key=lambda row: abs(float(row["strike"]) - mid))
        if abs(float(nearest["strike"]) - mid) <= step:
            nearest["is_structural_overlap"] = True
