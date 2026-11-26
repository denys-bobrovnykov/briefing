"""Deterministic weather-vs-minima engine (output 1).

analyze(cfp, wx_text, minima) -> report dict (JSON-serialisable). Every status is decided here, in code.
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta

import flightplan as O
import parse_wx as W
import rules as R

PREV = {"BASE", "FM", "BECMG"}
TEMP = {"TEMPO", "PROB40", "PROB40_TEMPO"}
INFO = {"PROB30", "PROB30_TEMPO"}
RANK = {"SUITABLE": 0, "INFO": 0, "MARGINAL": 1, "NO_FORECAST": 2, "NOT_SUITABLE": 3}


def iso(dt: datetime | None) -> str | None:
    return dt.strftime("%Y-%m-%dT%H:%MZ") if dt else None


def hhmm(dt: datetime) -> str:
    return dt.strftime("%H%M")


# ----------------------------------------------------------------------------- core checks
def breach(state: W.State, req: dict) -> list[str]:
    out = []
    if req.get("vis_m") and state.vis_m is not None and state.vis_m < req["vis_m"]:
        out.append("vis")
    if req.get("ceiling_ft") and state.ceiling_ft is not None and state.ceiling_ft < req["ceiling_ft"]:
        out.append("ceiling")
    return out


def crosswind(state: W.State, rwy: str | None) -> float | None:
    if not rwy or state.wind_kt is None:
        return None
    hdg = int(rwy[:2]) * 10
    spd = state.gust_kt or state.wind_kt
    if state.wind_dir == "VRB" or state.wind_dir is None:
        return float(spd)                              # unknown direction: assume all crosswind
    ang = abs(state.wind_dir - hdg) % 360
    return abs(spd * math.sin(math.radians(ang)))


def _describe(states: list[W.State]) -> dict:
    vis = [s.vis_m for s in states if s.vis_m is not None]
    cig = [s.ceiling_ft for s in states if s.ceiling_ft is not None]
    wx = sorted({w for s in states for w in s.wx})
    return {"vis_m": min(vis) if vis else None, "ceiling_ft": min(cig) if cig else None,
            "wx": wx, "cb": any(s.cb for s in states)}


def evaluate_window(taf: W.Taf | None, req: dict, start: datetime, end: datetime,
                    rwy: str | None, minima: dict) -> dict:
    pol = minima["policy"]
    if taf is None:
        return {"status": "NO_FORECAST", "intervals": [], "max_xw_kt": None, "prob30": False,
                "note": "No TAF in the weather bundle"}
    if req.get("none"):
        d = _describe([g.state for g in taf.groups if g.start < end and g.end > start and g.kind in PREV])
        return {"status": "INFO", "intervals": [], "worst": d, "max_xw_kt": None, "prob30": False}

    pts = {start, end}
    for g in taf.groups:
        for t in (g.start, g.end):
            if start < t < end:
                pts.add(t)
    pts = sorted(pts)

    raw, max_xw, max_xw_raw = [], None, None
    for a, b in zip(pts, pts[1:]):
        active = [g for g in taf.groups if g.start <= a and g.end >= b]
        prev = [g for g in active if g.kind in PREV]
        if not prev:
            raw.append([a, b, "NO_FORECAST", (), {}])
            continue
        pb = [g for g in prev if breach(g.state, req)]
        tb = [g for g in active if g.kind in TEMP and breach(g.state, req)]
        ib = [g for g in active if g.kind in INFO and breach(g.state, req)]
        if pb:
            level, causes = "BELOW", pb
        elif tb:
            level, causes = "TEMPO", tb
        elif ib:
            level, causes = "PROB30", ib
        else:
            level, causes = "OK", []
        desc = _describe([g.state for g in active if g.kind in PREV | TEMP | INFO])
        for g in active:
            if g.kind in PREV | TEMP:
                x = crosswind(g.state, rwy)
                if x is not None and (max_xw is None or x > max_xw):
                    max_xw, max_xw_raw = x, g.raw or "BASE"
        raw.append([a, b, level, tuple(g.raw or "BASE" for g in causes), desc])

    merged: list[list] = []
    for r in raw:                                   # merge neighbours with identical verdict
        if merged and merged[-1][1] == r[0] and merged[-1][2] == r[2] and merged[-1][3] == r[3]:
            merged[-1][1] = r[1]
            m = merged[-1][4]
            for k in ("vis_m", "ceiling_ft"):
                vals = [v for v in (m.get(k), r[4].get(k)) if v is not None]
                m[k] = min(vals) if vals else None
            m["wx"] = sorted(set(m.get("wx", [])) | set(r[4].get("wx", [])))
        else:
            merged.append([r[0], r[1], r[2], r[3], dict(r[4])])

    levels = {m[2] for m in merged}
    if "BELOW" in levels:
        status = "NOT_SUITABLE"
    elif "TEMPO" in levels:
        status = "NOT_SUITABLE" if pol.get("tempo_policy") == "fail" else "MARGINAL"
    elif "NO_FORECAST" in levels:
        status = "NO_FORECAST"
    else:
        status = "SUITABLE"
    bad = [m for m in merged if m[2] != "OK"]
    return {
        "status": status,
        "prob30": "PROB30" in levels,
        "intervals": [{"from": iso(m[0]), "to": iso(m[1]), "level": m[2], "causes": list(m[3]),
                       **{k: m[4].get(k) for k in ("vis_m", "ceiling_ft", "wx")}} for m in bad],
        "worst": _describe([g.state for g in taf.groups if g.start < end and g.end > start]),
        "max_xw_kt": round(max_xw) if max_xw is not None else None,
        "max_xw_group": max_xw_raw,
        "xw_exceeds": bool(max_xw is not None and max_xw > pol.get("crosswind_limit_kt", 30)),
    }


# ----------------------------------------------------------------------------- helpers
def _metar_now(metars: dict, icao: str, req: dict) -> dict | None:
    lst = metars.get(icao)
    if not lst:
        return None
    m = lst[0]
    b = [] if req.get("none") else breach(m["state"], req)
    s = m["state"]
    return {"time": iso(m["time"]), "raw": m["raw"], "vis_m": s.vis_m, "ceiling_ft": s.ceiling_ft,
            "below_now": b}


def _station_result(role, icao, iata, rwy, approach, start, end, tafs, metars, minima) -> dict:
    req = R.requirement(role, icao, approach, minima)
    ev = evaluate_window(tafs.get(icao), req, start, end, rwy or None, minima)
    clean_req = {k: v for k, v in req.items() if k != "auth"}
    return {"role": role, "icao": icao, "iata": iata, "runway": rwy, "approach": approach,
            "window": [iso(start), iso(end)], "req": clean_req, "auth": req.get("auth"),
            "metar": _metar_now(metars, icao, req), "taf": tafs[icao].raw if icao in tafs else None, **ev}


def _worst(statuses) -> str:
    return max(statuses, key=lambda s: RANK[s]) if statuses else "INFO"


# ----------------------------------------------------------------------------- main entry
def analyze(cfp: dict, wx_text: str, minima: dict | None = None) -> dict:
    """cfp = content.normalize(...). Aerodromes and periods come only from content.airports and content.etps."""
    minima = minima or R.load_minima()
    pol = minima["policy"]
    takeoff, tsrc = O.takeoff_utc(cfp)
    tafs, metars, sigmets = W.parse_all(wx_text, takeoff)
    rule_min = O.edto_rule_min(cfp)
    warnings: list[str] = []
    # runway and approach type are not in the content file: planning minima come from the policy / per-airport defaults

    # 1) aerodromes and periods: content.airports (dep / dest / destination alternates), content.etps (ETP pairs)
    detps = O.dest_alt_etps(cfp, takeoff)
    etp_pairs = {frozenset(d["alts"]) for d in detps} or None
    at = O.airport_times(cfp, takeoff, pol.get("edto_window_after_min", 60), bool(pol.get("airports_shift_to_takeoff", 0)),
                         pol.get("alt_window_pm_min", 60), etp_pairs, detps or None)
    psrc = "content.etps (ETP elapsed + diversion time)" if detps else "content.airports"
    from_list = bool(at["airports"])
    if not from_list:
        warnings.append("content.airports has no usable entries: only the ETP pairs are analysed.")
    stations = []
    for sg in at["singles"]:
        w0, w1 = (datetime.strptime(x, "%Y-%m-%dT%H:%MZ").replace(tzinfo=takeoff.tzinfo) for x in sg["window"])
        stations.append(_station_result(sg["kind"], sg["icao"], "", "", "", w0, w1, tafs, metars, minima))
        stations[-1]["source"] = "content.airports"
    etps: list = []
    detp_by = {tuple(sorted(d["alts"])): d for d in detps}

    # ETP / SETP pairs of the content file: one row per alternate pair; the role follows the diversion time
    # (> edto_threshold_min = EDTO alternate, otherwise an adequate alternate for the fuel ETP)
    edto_thr = pol.get("edto_threshold_min", 60)
    done = {tuple(sorted(e["alts"])) for e in etps}
    for pw in at["pairs"]:
        key = tuple(sorted(pw["airports"]))
        if key in done:
            continue
        w0, w1 = (datetime.strptime(x, "%Y-%m-%dT%H:%MZ").replace(tzinfo=takeoff.tzinfo) for x in pw["window"])
        ds = [d for d in detps if tuple(sorted(d["alts"])) == key]
        dmax = max((d["divert_min"] for d in ds), default=0)
        is_edto = dmax > edto_thr
        role = "EDTO ALTN" if is_edto else "ADEQ ALTN"
        per_alt = []
        for icao in pw["airports"]:
            per_alt.append(_station_result(role, icao, "", "", "", w0, w1, tafs, metars, minima))
        d0 = ds[0] if ds else None
        name = "/".join(d["name"] for d in ds) if ds else "/".join(pw["airports"])
        etps.append({"name": name, "alts": list(pw["airports"]), "lat": None, "lon": None, "critical": is_edto,
                     "scenarios": [], "max_divert_min": dmax, "margin_min": (rule_min - dmax) if rule_min and ds else None,
                     "etp_list": ({"elapsed_min": d0["elapsed_min"], "divert_min": d0["divert_min"], "etp_utc": iso(d0["etp_utc"]),
                                   "arrival_utc": iso(d0["arrival_utc"])} if d0 else None),
                     "etp_all": [{"name": d["name"], "elapsed_min": d["elapsed_min"], "divert_min": d["divert_min"],
                                  "etp_utc": iso(d["etp_utc"]), "arrival_utc": iso(d["arrival_utc"])} for d in ds],
                     "kind": "EDTO" if is_edto else "SETP",
                     "window": pw["window"], "window_source": psrc, "alts_wx": per_alt,
                     "coverage": ("BOTH_OK" if all(a["status"] == "SUITABLE" for a in per_alt)
                                  else "ONE_OK" if any(a["status"] == "SUITABLE" for a in per_alt) else "NONE_OK") if is_edto else "n/a",
                     "status": _worst([a["status"] for a in per_alt])})
        if rule_min and dmax > rule_min:
            warnings.append(f"{name}: diversion time {dmax} min exceeds EDTO rule time {rule_min} min")

    suitability = _suitability(at, stations, etps)
    assumed_airports = sorted({s["icao"] for s in stations if (s.get("auth") or {}).get("assumed")}
                              | {a["icao"] for e in etps for a in e["alts_wx"] if (a.get("auth") or {}).get("assumed")})

    findings = _findings(stations, etps)
    h = cfp.get("cfpHeader") or {}
    return {
        "flight": {"flight": h.get("fltNumber"), "callsign": h.get("fltNo"), "from": h.get("airDep"),
                   "to": h.get("airArr"), "dest_alternate": h.get("alternate"),
                   "etd_utc": h.get("cfpEtd"), "takeoff_utc": iso(takeoff), "takeoff_source": tsrc,
                   "edto_rule_min": rule_min, "date": h.get("departureDate")},
        "policy": pol,
        "assumptions": {
            "minima_placeholder_airports": assumed_airports,
            "unverified_rules": ["Destination-alternate / ERA planning increments (from memory)",
                                 "Take-off visibility placeholder", "Crosswind limit is advisory (TAF winds true)"],
            "verified_rules": ["EDTO alternate planning minima: SPA.ETOPS.115 Table 1"],
        },
        "stations": stations, "edto": {"rows": etps},
        "suitability": suitability,
        "airports_times": {"shift_min": at["shift_min"], "etd_offset_min": at["etd_offset_min"], "from_list": from_list,
                           "ignored": at["ignored"], "fixed": at["fixed"],
                           "pairs": at["pairs"], "singles": at["singles"], "airports": sorted(at["airports"])},
        "sigmets": sigmets, "findings": findings, "warnings": warnings,
        "counts": {s: sum(1 for st in stations if st["status"] == s) for s in RANK},
    }


def _suitability(at: dict, stations: list[dict], etps: list[dict]) -> list[dict]:
    """One row per alternate: every window it must be suitable in (content.airports / content.etps, take-off based)
    and the weather verdict in each."""
    out: dict[str, dict] = {}
    for e in etps:
        for a in e["alts_wx"]:
            d = out.setdefault(a["icao"], {"icao": a["icao"], "segments": [], "roles": []})
            d["segments"].append({"etp": e["name"], "role": a["role"], "window": list(a["window"]), "status": a["status"],
                                  "pair": [x for x in e["alts"] if x != a["icao"]], "etp_list": e.get("etp_list")})
            if a["role"] not in d["roles"]:
                d["roles"].append(a["role"])
    for st in stations:
        if st["role"] in ("DEP", "DEST", "DEST ALTN", "FUEL ERA"):
            d = out.setdefault(st["icao"], {"icao": st["icao"], "segments": [], "roles": []})
            d["segments"].append({"etp": "", "role": st["role"], "window": list(st["window"]), "status": st["status"], "pair": [], "etp_list": None})
            if st["role"] not in d["roles"]:
                d["roles"].append(st["role"])
    res = []
    for icao, d in out.items():
        segs = sorted(d["segments"], key=lambda x: x["window"][0])
        d["segments"] = segs
        d["window"] = [min(x["window"][0] for x in segs), max(x["window"][1] for x in segs)]
        d["status"] = _worst([x["status"] for x in segs])
        ac = at["airports"].get(icao)
        d["airports_window"] = ac["window"] if ac else None
        d["from_airports"] = bool(ac)
        res.append(d)
    res.sort(key=lambda x: x["window"][0])
    return res


def _findings(stations: list[dict], etps: list[dict]) -> list[dict]:
    out = []

    def add(sev, where, st, role, icao):
        for iv in st.get("intervals", []):
            out.append({"severity": sev if iv["level"] != "PROB30" else "INFO", "where": where, "icao": icao,
                        "role": role, "from": iv["from"], "to": iv["to"], "level": iv["level"],
                        "vis_m": iv.get("vis_m"), "ceiling_ft": iv.get("ceiling_ft"),
                        "causes": iv["causes"], "required": {"vis_m": st["req"].get("vis_m"),
                                                            "ceiling_ft": st["req"].get("ceiling_ft")}})

    for s in stations:
        if s["status"] in ("NOT_SUITABLE", "MARGINAL") or s.get("prob30"):
            add(s["status"], f"{s['role']} window", s, s["role"], s["icao"])
        if s.get("xw_exceeds"):
            out.append({"severity": "MARGINAL", "where": f"{s['role']} window", "icao": s["icao"], "role": s["role"],
                        "level": "XWIND", "max_xw_kt": s["max_xw_kt"], "causes": [s.get("max_xw_group")]})
    for e in etps:
        for a in e["alts_wx"]:
            if a["status"] in ("NOT_SUITABLE", "MARGINAL"):
                add(a["status"], f"{e['name']} diversion window", a, "EDTO ALTN", a["icao"])
    out.sort(key=lambda f: (-RANK.get(f["severity"], 0), f.get("from") or ""))
    return out
