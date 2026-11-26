"""Flight-plan times from the reduced content file (see content.py): take-off, ETP arrival times, airport periods.

All elapsed times are measured from TAKE-OFF (T+0 = first waypoint time + the taxi setting).
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone

UTC = timezone.utc


def load_cfp(src) -> dict:
    """Read a full LIDO cfpObject export (bytes / JSON text / path); its nested 'content' string is unwrapped.
    Only used to accept an old export, which content.from_legacy() then reduces to the content file."""
    if isinstance(src, (bytes, bytearray)):
        src = src.decode("utf-8-sig")
    if isinstance(src, str) and not src.lstrip().startswith("{"):
        with open(src, encoding="utf-8-sig") as f:
            src = f.read()
    obj = json.loads(src) if isinstance(src, str) else src
    inner = obj.get("content", obj)
    return json.loads(inner) if isinstance(inner, str) else inner


def _get(cfp: dict, *path, default=""):
    cur = cfp
    for p in path:
        if not isinstance(cur, dict) or p not in cur:
            return default
        cur = cur[p]
    return cur


# ----------------------------------------------------------------------------- times
def etd_utc(cfp: dict) -> datetime:
    h = cfp["cfpHeader"]
    d, (hh, mm) = h["departureDate"], h["cfpEtd"].split(":")
    return datetime(2000 + int(d[:2]), int(d[2:4]), int(d[4:6]), int(hh), int(mm), tzinfo=UTC)


def takeoff_utc(cfp: dict) -> tuple[datetime, str]:
    """Take-off time used as the zero of all elapsed times, and where it came from."""
    if cfp.get("_takeoff_dt"):
        return cfp["_takeoff_dt"], cfp.get("_takeoff_src", "content file")
    return etd_utc(cfp), "ETD"


# ----------------------------------------------------------------------------- content.etps
def dest_alt_etps(cfp: dict, takeoff: datetime) -> list[dict]:
    """ETPs between the airports of the plan: content.etps[] = {space1 "A/B", etp "elapsed/diversion" (hh:mm/hh:mm), ...}.
    elapsed = time after take-off at the ETP, diversion = flight time from the ETP to the alternate, so the aircraft reaches
    the alternate at take-off + elapsed + diversion."""
    out = []
    for e in (cfp.get("cfpDestAlternate") or {}).get("etps") or []:
        m = re.match(r"^\s*([A-Z]{4})\s*/\s*([A-Z]{4})", str(e.get("space1", "")))
        t = re.match(r"^\s*(\d{1,2}):(\d{2})\s*/\s*(\d{1,2}):(\d{2})", str(e.get("etp", "")))
        if not (m and t):
            continue
        el, dv = int(t[1]) * 60 + int(t[2]), int(t[3]) * 60 + int(t[4])
        etp = takeoff + timedelta(minutes=el)
        out.append({"name": e.get("name") or f"{m[1]}/{m[2]}", "alts": [m[1], m[2]], "elapsed_min": el, "divert_min": dv, "etp_utc": etp, "arrival_utc": etp + timedelta(minutes=dv),
                    "dist_nm": str(e.get("dist", "")), "wind": str(e.get("wc", ""))})
    return out


# ----------------------------------------------------------------------------- content.airports
def airport_times(cfp: dict, takeoff: datetime, after_min: int = 60, shift: bool = False, pm_min: int = 60,
                  etp_pairs: set | None = None, pairs_override: list | None = None) -> dict:
    """Alternate suitability periods from content.airports ([{airport, flightTime}, ...]).

    Each flightTime is a literal UTC date-time ("2026-10-03T03:54:00Z" = 3 Oct 03:54 UTC) and is used as is
    (shift=False). With shift=True it is moved by (take-off - ETD), which makes the periods match the OFP ASC
    periods exactly (the list is ETD-based on VN83) - kept as an option only.

    * two airports with the same time(s) = one ETP / SETP pair; one time per diversion scenario;
      period = earliest time .. latest time + after_min
    * one airport alone with the departure aerodrome's ETD = DEP: time .. time + after_min
    * one airport alone otherwise (destination, destination alternates) = time - pm_min .. time + pm_min
    * a group of airports that shares a time but is not an ETP pair of the EDTO table (etp_pairs) is split into
      single airports (EDDL and EBBR share 09:47: both are destination alternates)
    * pairs_override (from dest_alt_etps) replaces the pair periods of the list: arrival at the alternate = take-off +
      ETP elapsed + diversion time, period = arrival .. arrival + after_min; the list's own pair periods are kept as "list_pairs"
    * 00:00 entries are placeholders and are ignored
    * a time dated before the departure cannot be a flight time (EDDL/EBBR 09:47,
      EGKK 10:03 on 2 Oct): the date is wrong, the clock time is kept and moved to the next day (3 Oct)."""
    raw = cfp.get("airports") or []
    h = cfp.get("cfpHeader", {})
    etd = etd_utc(cfp).replace(tzinfo=None)
    off = (takeoff.replace(tzinfo=None) - etd) if shift else timedelta(0)
    fmt = "%Y-%m-%dT%H:%MZ"
    out = {"shift_min": int(off.total_seconds() // 60), "etd_offset_min": int((takeoff.replace(tzinfo=None) - etd).total_seconds() // 60),
           "entries": [], "pairs": [], "singles": [], "airports": {}, "ignored": [], "fixed": []}
    by_time: dict = {}
    for a in raw:
        try:
            icao, ft = a["airport"], datetime.strptime(a["flightTime"][:16], "%Y-%m-%dT%H:%M")
        except (KeyError, ValueError, TypeError):
            continue
        listed = ft.strftime(fmt)
        if ft.hour == 0 and ft.minute == 0:
            out["ignored"].append({"icao": icao, "time": listed, "why": "00:00 placeholder"})
            continue
        if ft < etd - timedelta(minutes=5):
            fixed = ft
            while fixed < etd - timedelta(minutes=5):
                fixed += timedelta(days=1)
            out["fixed"].append({"icao": icao, "listed": listed, "used": fixed.strftime(fmt),
                                 "why": "dated before departure - date wrong, clock time kept and moved to the next day"})
            ft = fixed
        t = ft + off
        out["entries"].append({"icao": icao, "time": t.strftime(fmt), "listed": listed})
        by_time.setdefault(ft, []).append(icao)
    pairs: dict = {}
    singles: dict = {}
    for ft, icaos in sorted(by_time.items()):
        icaos = sorted(set(icaos))
        t = ft + off
        if len(icaos) == 2 and (etp_pairs is None or frozenset(icaos) in etp_pairs):
            pairs.setdefault(tuple(icaos), []).append(t)
        else:
            for ic in icaos:
                singles.setdefault(ic, []).append(t)
    dep = h.get("airDep")
    segs: dict = {}
    out["list_pairs"] = [{"airports": list(k), "window": [min(v).strftime(fmt), (max(v) + timedelta(minutes=after_min)).strftime(fmt)]} for k, v in pairs.items()]
    if pairs_override is not None:
        pairs = {}
        for o in pairs_override:
            pairs.setdefault(tuple(sorted(o["alts"])), []).append(o["arrival_utc"].replace(tzinfo=None))
    for key, ts in pairs.items():
        w0, w1 = min(ts), max(ts) + timedelta(minutes=after_min)
        out["pairs"].append({"airports": list(key), "times": [t.strftime(fmt) for t in ts], "window": [w0.strftime(fmt), w1.strftime(fmt)]})
        for ic in key:
            segs.setdefault(ic, []).append([w0, w1])
    for ic, ts in singles.items():
        for t in ts:
            if ic == dep and abs((t - (etd + off)).total_seconds()) <= 120:
                w0, w1, kind = t, t + timedelta(minutes=after_min), "DEP"
            else:
                w0, w1, kind = t - timedelta(minutes=pm_min), t + timedelta(minutes=pm_min), "DEST" if ic == h.get("airArr") else "DEST ALTN"
            out["singles"].append({"icao": ic, "time": t.strftime(fmt), "kind": kind, "window": [w0.strftime(fmt), w1.strftime(fmt)]})
            segs.setdefault(ic, []).append([w0, w1])
    for ic, sg in segs.items():
        out["airports"][ic] = {
            "window": [min(x[0] for x in sg).strftime(fmt), max(x[1] for x in sg).strftime(fmt)],
            "segments": [[x[0].strftime(fmt), x[1].strftime(fmt)] for x in sg]}
    return out


# ----------------------------------------------------------------------------- rules
def edto_rule_min(cfp: dict) -> int | None:
    v = _get(cfp, "cfpHeader", "edtoFightTime", default=None)
    return int(v) if v else None
