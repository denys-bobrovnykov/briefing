"""Turbulence along the route.

1. Wind-shear index (`ws` per waypoint in the content file): >= moderate threshold (default 4) = MODERATE, >= severe (default 8) = SEVERE.
   The index is taken to describe the leg ENDING at that waypoint (same convention as MORA / airway / distance in the OFP row).
2. SIGMETs in the weather bundle (embedded TS / severe turbulence) are checked against the route in space (polygon or 'N OF' line)
   and time (aircraft position x SIGMET validity).
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta

import terrain as TR

DEFAULTS = {"turb_moderate_ws": 4, "turb_severe_ws": 8}
LIGHT_MIN = 2


def _z(dt):
    return dt.strftime("%Y-%m-%dT%H:%MZ") if dt else None


def sev_of(ws, pol):
    if ws is None:
        return None
    if ws >= pol["turb_severe_ws"]:
        return "SEVERE"
    if ws >= pol["turb_moderate_ws"]:
        return "MODERATE"
    return "LIGHT" if ws >= LIGHT_MIN else "NONE"


def _segments(pts, pol):
    segs, cur = [], None
    for i, p in enumerate(pts):
        sv = sev_of(p["ws"], pol)
        flagged = sv in ("MODERATE", "SEVERE")
        if flagged:
            if cur is None:
                st = pts[i - 1] if i else p
                cur = {"entry": st["wpt"], "entry_time": st["time"], "entry_dist": st["dist_nm"] or 0,
                       "entry_el": st["elapsed_min"], "legs": []}
            cur["legs"].append(p)
        elif cur:
            segs.append(cur); cur = None
    if cur:
        segs.append(cur)
    out = []
    for n, s in enumerate(segs, 1):
        L = s["legs"]; end = L[-1]
        mx = max(x["ws"] for x in L)
        firs = []
        for x in L:
            if x["fir"] and (not firs or firs[-1] != x["fir"]):
                firs.append(x["fir"])
        fls = [x["fl"] for x in L if x["fl"]]
        out.append({
            "n": n, "severity": sev_of(mx, pol), "max_ws": mx,
            "entry": s["entry"], "exit": end["wpt"], "entry_time": _z(s["entry_time"]), "exit_time": _z(end["time"]),
            "dist_nm": (end["dist_nm"] - s["entry_dist"]) if end["dist_nm"] is not None else None,
            "duration_min": (end["elapsed_min"] - s["entry_el"]) if None not in (end["elapsed_min"], s["entry_el"]) else None,
            "peak_at": [f'{x["prev"] or "?"}→{x["wpt"]}' for x in L if x["ws"] == mx][:4],
            "fl_min": min(fls, default=None), "fl_max": max(fls, default=None), "firs": firs, "n_legs": len(L),
            "legs": [{"from": x["prev"], "to": x["wpt"], "ws": x["ws"], "sev": sev_of(x["ws"], pol), "fl": x["fl"], "time": _z(x["time"])} for x in L]})
    return out


# ----------------------------------------------------------------------------- SIGMET
SIG_COORD = re.compile(r"([NS])(\d{2})(\d{2})\s*([EW])(\d{3})(\d{2})")


def parse_sigmet(text: str, takeoff: datetime) -> dict:
    t = " ".join(text.split())
    m = re.match(r"SIGMET\s+(\w{4})\s+SIGMET\s+(\w+)", t) or re.match(r"(\w{4})\s+SIGMET\s+(\w+)", t)
    d = {"text": t, "fir": m[1] if m else None, "no": m[2] if m else None, "valid": None, "shape": None, "top_fl": None, "kind": []}
    v = re.search(r"VALID\s+(\d{2})(\d{2})(\d{2})/(\d{2})(\d{2})(\d{2})", t)
    if v:
        def res(dd, hh, mi):
            base = takeoff.replace(day=1, hour=0, minute=0)
            for k in (0, 1, -1):
                mon = (base.month - 1 + k) % 12 + 1; yr = base.year + ((base.month - 1 + k) // 12)
                try:
                    c = datetime(yr, mon, int(dd), int(hh), int(mi))
                except ValueError:
                    continue
                if abs((c - takeoff).days) < 16:
                    return c
            return None
        d["valid"] = (res(v[1], v[2], v[3]), res(v[4], v[5], v[6]))
    tp = re.search(r"TOP\s+FL\s?(\d{3})", t)
    d["top_fl"] = int(tp[1]) if tp else None
    for k, rx in (("EMBD TS", r"EMBD TS|\bTS\b|TSGR"), ("SEV TURB", r"SEV TURB"), ("TC", r"\bTC\b"), ("MTW", r"\bMTW\b")):
        if re.search(rx, t):
            d["kind"].append(k)
    h = re.search(r"\b([NS]) OF ([NS])(\d{2})(\d{2})", t)
    pts = [((-1 if c[0] == "S" else 1) * (int(c[1]) + int(c[2]) / 60), (-1 if c[3] == "W" else 1) * (int(c[4]) + int(c[5]) / 60))
           for c in SIG_COORD.findall(t)]
    if h and len(pts) <= 1:
        lat = (-1 if h[2] == "S" else 1) * (int(h[3]) + int(h[4]) / 60)
        d["shape"] = {"type": "halfplane", "north": h[1] == "N", "lat": lat}
    elif len(pts) >= 3:
        d["shape"] = {"type": "polygon", "pts": pts}
    return d


def _inside(sh, la, lo):
    if sh["type"] == "halfplane":
        return la > sh["lat"] if sh["north"] else la < sh["lat"]
    c, P = False, sh["pts"]
    for i in range(len(P)):
        (y1, x1), (y2, x2) = P[i], P[(i + 1) % len(P)]
        if (y1 > la) != (y2 > la) and lo < (x2 - x1) * (la - y1) / (y2 - y1) + x1:
            c = not c
    return c


def check_sigmet(sig: dict, route: list[dict], firs_on_route: set) -> dict:
    out = {"fir": sig["fir"], "no": sig["no"], "text": sig["text"], "kinds": sig["kind"], "top_fl": sig["top_fl"],
           "valid": [_z(x) for x in sig["valid"]] if sig["valid"] and None not in sig["valid"] else None,
           "fir_on_route": sig["fir"] in firs_on_route, "status": "NOT_CHECKED", "inside": None, "why": ""}
    if not sig["shape"] or not sig["valid"] or None in sig["valid"]:
        out["why"] = "Area or validity could not be read - check manually"
        return out
    v0, v1 = sig["valid"]
    ins_time, spat = [], False
    for a, b in zip(route[:-1], route[1:]):
        if None in (a["lat"], b["lat"]) or a["time"] is None or b["time"] is None:
            continue
        n = max(2, int((b["time"] - a["time"]).total_seconds() // 60))
        for k in range(n + 1):
            f = k / n
            la, lo = a["lat"] + (b["lat"] - a["lat"]) * f, a["lon"] + (b["lon"] - a["lon"]) * f
            if _inside(sig["shape"], la, lo):
                spat = True
                t = a["time"] + (b["time"] - a["time"]) * f
                if v0 <= t <= v1:
                    ins_time.append((t, b["fl"] or a["fl"]))
    if ins_time:
        t0, t1 = ins_time[0][0], ins_time[-1][0]
        fl = max((x[1] for x in ins_time if x[1]), default=None)
        out.update(status="ON_ROUTE", inside=[_z(t0), _z(t1)], aircraft_fl=fl)
        above = sig["top_fl"] is not None and fl is not None and sig["top_fl"] >= fl
        out["why"] = ("Route inside the area %s-%sZ while the SIGMET is valid; tops FL%s %s the aircraft level (FL%s) - deviation / avoidance needed"
                      % (t0.strftime("%H:%M"), t1.strftime("%H:%M"), sig["top_fl"], "above" if above else "below", fl))
        out["severity"] = "SEVERE" if "EMBD TS" in sig["kind"] or "SEV TURB" in sig["kind"] else "MODERATE"
    elif spat:
        out.update(status="TIME_CLEAR", why="Route crosses the area but not while the SIGMET is valid (%s-%sZ)" % (v0.strftime("%d %H:%M"), v1.strftime("%d %H:%M")))
    else:
        out.update(status="CLEAR", why="Route does not enter the area")
    return out


# ----------------------------------------------------------------------------- main
def analyze_turbulence(cfp: dict, takeoff: datetime, policy: dict | None = None, sigmets: list[str] | None = None) -> dict:
    pol = {**DEFAULTS, **{k: v for k, v in (policy or {}).items() if k in DEFAULTS}}
    pts = TR.build_points(cfp, takeoff, {**TR.DEFAULTS})
    if not pts or all(p["ws"] is None for p in pts):
        return {"error": "No wind-shear index (ws) per waypoint found in the waypoint data of the content file.", "policy": pol}
    segs = _segments(pts, pol)
    firs = {p["fir"] for p in pts if p["fir"]}
    sig = [check_sigmet(parse_sigmet(x, takeoff), pts, firs) for x in (sigmets or [])]
    counts = {"SEVERE": 0, "MODERATE": 0, "LIGHT": 0, "NONE": 0}
    nm = {"SEVERE": 0, "MODERATE": 0, "LIGHT": 0}
    prev_d = 0
    for p in pts:
        ld = (p["dist_nm"] - prev_d) if p["dist_nm"] is not None else 0
        if p["dist_nm"] is not None:
            prev_d = p["dist_nm"]
        sv = sev_of(p["ws"], pol)
        if sv:
            counts[sv] += 1
            if sv in nm:
                nm[sv] += max(ld, 0)
    tot_min = sum(s["duration_min"] or 0 for s in segs)
    worst = max((s["max_ws"] for s in segs), default=None)
    return {
        "policy": pol, "segments": segs, "sigmets": sig, "counts": counts, "nm": nm,
        "summary": {"n_segments": len(segs), "min_flagged": tot_min, "max_ws": max((p["ws"] for p in pts if p["ws"] is not None), default=None),
                    "worst": sev_of(worst, pol) if worst is not None else "NONE", "n_points": len(pts),
                    "n_sigmet_on_route": sum(1 for s in sig if s["status"] == "ON_ROUTE")},
        "profile": [{"wpt": p["wpt"], "dist_nm": p["dist_nm"], "time": _z(p["time"]), "ws": p["ws"], "sev": sev_of(p["ws"], pol),
                     "fl": p["fl"], "fir": p["fir"]} for p in pts],
        "assumptions": [
            "Turbulence severity comes from the wind-shear index (ws) per waypoint: %d or more = MODERATE, %d or more = SEVERE (your scale; editable). Values 2-3 are shown as LIGHT in the chart only." % (pol["turb_moderate_ws"], pol["turb_severe_ws"]),
            "The index is applied to the leg ending at the waypoint; entry = previous waypoint, exit = last flagged waypoint. Times are take-off + elapsed time (UTC).",
            "The WS index is a shear forecast along the planned track, not a turbulence forecast: no SIGWX / GTG data was supplied, so clear-air and mountain-wave turbulence away from high-shear legs is not covered.",
            "SIGMETs are checked in space (straight lines between route waypoints) and time; their movement ('MOV E 30KMH') is not extrapolated. Convective SIGMETs are treated as SEVERE.",
            "Waypoints with no WS value (descent / alternate rows) break a flagged run; they are not assumed smooth or rough."],
    }
