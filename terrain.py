"""Terrain profile along the planned route, from the waypoint list of the content file (MORA per leg).

MORA is NOT terrain. It is the minimum off-route altitude (obstacle clearance 1000 ft below 6000 ft MORA,
2000 ft above, for Jeppesen-type MORAs). So 'estimated terrain' = MORA - margin is an UPPER BOUND of the highest
terrain in the leg corridor, not a measured elevation. Margins are configurable in the policy.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta

DEFAULTS = {"terrain_threshold_ft": 10000, "mora_margin_ft_low": 1000,
            "mora_margin_ft_high": 2000, "mora_margin_switch_ft": 6000}
EDTO_NAME = re.compile(r"^(SETP\d*|ETP[\d\-]*|ENTRY\d*|EXIT\d*)$")
BANDS = [(10000, 12000), (12000, 14000), (14000, 99999)]


def items_of(cfp: dict) -> list[dict]:
    return (cfp.get("cfpWaypoint") or {}).get("items") or []


def _int(v):
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return None


def est_terrain_ft(mora_ft: int, pol: dict) -> int:
    m = pol["mora_margin_ft_low"] if mora_ft <= pol["mora_margin_switch_ft"] else pol["mora_margin_ft_high"]
    return max(mora_ft - m, 0)


def _z(dt):
    return dt.strftime("%Y-%m-%dT%H:%MZ") if dt else None


def _hhmm(s) -> int | None:
    s = str(s or "")
    return int(s[:2]) * 60 + int(s[2:4]) if len(s) >= 4 and s[:4].isdigit() else None


def build_points(cfp: dict, takeoff: datetime, pol: dict) -> list[dict]:
    pts, fir, prev = [], None, None
    for it in items_of(cfp):
        if it.get("alternate"):
            continue
        t = it.get("wptTypeNumber")
        if t == 2:
            c = (it.get("wptContent") or "").split(None, 1)
            if c:
                fir = {"code": c[0], "name": c[1].strip() if len(c) > 1 else c[0]}
            continue
        if t != 0 or not it.get("wpt"):
            continue
        el = _hhmm(it.get("eltm"))
        mora = _int(it.get("mora"))
        fl = _int(it.get("fl"))
        dist = _int(it.get("dist"))
        p = {"seq": it.get("seq"), "wpt": it["wpt"], "awy": it.get("awy"),
             "lat": float(it["latt"]) if it.get("latt") else None, "lon": float(it["longt"]) if it.get("longt") else None,
             "elapsed_min": el, "time": (takeoff + timedelta(minutes=el)) if el is not None else None,
             "dist_nm": dist if dist is not None else (0 if prev is None else None),
             "ws": _int(it.get("ws")), "fl": fl, "mora_ft": mora * 100 if mora is not None else None,
             "fir": fir["code"] if fir else None, "fir_name": fir["name"] if fir else None, "prev": prev}
        p["terrain_est_ft"] = est_terrain_ft(p["mora_ft"], pol) if p["mora_ft"] is not None else None
        p["clearance_ft"] = (fl * 100 - p["mora_ft"]) if (fl and p["mora_ft"] is not None) else None
        pts.append(p)
        prev = p["wpt"]
    return pts


def analyze_terrain(cfp: dict, takeoff: datetime, policy: dict | None = None) -> dict:
    pol = {**DEFAULTS, **{k: v for k, v in (policy or {}).items() if k in DEFAULTS}}
    pts = build_points(cfp, takeoff, pol)
    if not pts:
        return {"error": "No waypoints with MORA found (cfpWaypoint.items missing).", "policy": pol}
    thr = pol["terrain_threshold_ft"]
    legs = [p for p in pts if p["terrain_est_ft"] is not None]

    segs, cur = [], None
    for i, p in enumerate(pts):
        above = p["terrain_est_ft"] is not None and p["terrain_est_ft"] > thr
        if above:
            if cur is None:
                st = pts[i - 1] if i else p
                cur = {"entry": st["wpt"], "entry_time": st["time"], "entry_dist": st["dist_nm"] or 0,
                       "entry_elapsed": st["elapsed_min"], "legs": []}
            cur["legs"].append(p)
        elif cur:
            segs.append(cur); cur = None
    if cur:
        segs.append(cur)
    out_segs = []
    for s in segs:
        L = s["legs"]
        mx = max(L, key=lambda x: x["terrain_est_ft"])
        end = L[-1]
        firs = []
        for x in L:
            if x["fir"] and (not firs or firs[-1] != x["fir"]):
                firs.append(x["fir"])
        d = (end["dist_nm"] - s["entry_dist"]) if end["dist_nm"] is not None else None
        dur = (end["elapsed_min"] - s["entry_elapsed"]) if None not in (end["elapsed_min"], s["entry_elapsed"]) else None
        out_segs.append({
            "entry": s["entry"], "exit": end["wpt"], "entry_time": _z(s["entry_time"]), "exit_time": _z(end["time"]),
            "dist_nm": d, "duration_min": dur, "max_terrain_ft": mx["terrain_est_ft"], "max_mora_ft": mx["mora_ft"],
            "max_at_leg": f'{mx["prev"] or "?"}→{mx["wpt"]}', "fl_min": min((x["fl"] for x in L if x["fl"]), default=None),
            "min_clearance_ft": min((x["clearance_ft"] for x in L if x["clearance_ft"] is not None), default=None),
            "firs": firs, "n_legs": len(L), "airways": sorted({x["awy"] for x in L if x["awy"]}),
            "legs": [{"from": x["prev"], "to": x["wpt"], "awy": x["awy"], "mora_ft": x["mora_ft"],
                      "terrain_ft": x["terrain_est_ft"], "fl": x["fl"], "time": _z(x["time"])} for x in L]})

    # distance spent per band (leg length = dist - previous dist)
    bands = []
    for lo, hi in BANDS:
        if lo < thr:
            lo = thr
        n = nm = mn = 0
        prev_d = 0
        for p in pts:
            ld = (p["dist_nm"] - prev_d) if p["dist_nm"] is not None else 0
            if p["dist_nm"] is not None:
                prev_d = p["dist_nm"]
            t = p["terrain_est_ft"]
            if t is not None and lo < t <= hi:
                n += 1; nm += max(ld, 0)
        bands.append({"label": f"{lo // 1000}–{hi // 1000} k ft" if hi < 99999 else f"> {lo // 1000} k ft",
                      "legs": n, "nm": nm})

    edto = [{"wpt": p["wpt"], "time": _z(p["time"]), "fl": p["fl"], "mora_ft": p["mora_ft"],
             "terrain_ft": p["terrain_est_ft"], "above": bool(p["terrain_est_ft"] and p["terrain_est_ft"] > thr),
             "fir": p["fir"]} for p in pts if EDTO_NAME.match(p["wpt"])]

    mx = max(legs, key=lambda x: x["terrain_est_ft"])
    total_nm = sum(s["dist_nm"] or 0 for s in out_segs)
    total_min = sum(s["duration_min"] or 0 for s in out_segs)
    route_nm = max((p["dist_nm"] for p in pts if p["dist_nm"] is not None), default=None)
    return {
        "policy": pol, "threshold_ft": thr, "segments": out_segs, "bands": bands, "edto_points": edto,
        "summary": {"n_segments": len(out_segs), "nm_above": total_nm, "min_above": total_min, "route_nm": route_nm,
                    "max_terrain_ft": mx["terrain_est_ft"], "max_mora_ft": mx["mora_ft"],
                    "max_at": f'{mx["prev"] or "?"}→{mx["wpt"]}', "max_time": _z(mx["time"]), "max_fir": mx["fir"],
                    "n_points": len(pts)},
        "profile": [{"wpt": p["wpt"], "dist_nm": p["dist_nm"], "time": _z(p["time"]), "fl": p["fl"],
                     "mora_ft": p["mora_ft"], "terrain_ft": p["terrain_est_ft"], "fir": p["fir"],
                     "edto": bool(EDTO_NAME.match(p["wpt"]))} for p in pts],
        "assumptions": [
            "Terrain is ESTIMATED from the leg MORA of the waypoint list, not measured: terrain ≈ MORA − %d ft (MORA ≤ %d ft) or − %d ft (above). "
            "Treat it as an upper bound; the real peak can be lower. Margins are editable in Minima & policy." %
            (pol["mora_margin_ft_low"], pol["mora_margin_switch_ft"], pol["mora_margin_ft_high"]),
            "Each MORA applies to the leg ending at that waypoint, so the profile is stepwise (one value per leg), not a true terrain trace.",
            "Only the main route is evaluated; alternate-route rows and the descent (no numeric MORA) are ignored.",
            "Take-off time is the zero of elapsed times; times are UTC.",
            "Use a terrain database / EFB charts for drift-down and depressurisation planning; this table does not replace the OFP or the route manual."],
    }
