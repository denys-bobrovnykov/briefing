"""The flight-plan input of the app: a reduced "content" file with only what the analysis needs.

    {
      "airports":          [{"airport": "EHAM", "flightTime": "2026-11-07T15:00:00Z"}, ...],
      "cfpWaypoints":      [ {seq, wpt, latt, longt, eltm, fl, mora, ws, alternate, wptTypeNumber, ...}, ... ],
      "etps":              [ {space1 "EHAM/EDDF", space2/space3 lat/lon, dist, wc, etp "hh:mm/hh:mm", ...}, ... ],
      "cfpWindInformation": "<text>"
    }

normalize() turns it into the small internal dict ("cfp") that the analysis modules use. Nothing else is read
from a flight plan: no crew, no header, no ASC block and no EDTO table.
"""
from __future__ import annotations

import json
import math
import re
from datetime import datetime, timedelta, timezone

UTC = timezone.utc
REQUIRED = ("cfpWaypoints",)
KEYS = ("airports", "cfpWaypoints", "etps", "cfpWindInformation")

DEFAULTS = {"flight": "", "aircraft": "", "edto_rule_min": 180, "taxi_min": 0, "departure_date": ""}


# ----------------------------------------------------------------------------- loading / detection
def _unwrap(obj):
    """Accept the bare content, {"content": {...}} and {"content": "<json string>"}."""
    for _ in range(3):
        if isinstance(obj, dict) and "cfpWaypoints" not in obj and "content" in obj:
            obj = obj["content"]
        if isinstance(obj, str):
            obj = json.loads(obj)
    return obj


def parse(src) -> dict:
    """src: bytes / JSON text / dict -> the raw content dict. Raises ValueError when it is not a content file."""
    if isinstance(src, (bytes, bytearray)):
        src = src.decode("utf-8-sig")
    if isinstance(src, str):
        src = src.strip().lstrip("﻿")
    try:
        obj = _unwrap(json.loads(src) if isinstance(src, str) else src)
    except (json.JSONDecodeError, TypeError) as e:
        raise ValueError(f"not valid JSON: {e}") from e
    if not isinstance(obj, dict) or not isinstance(obj.get("cfpWaypoints"), list):
        raise ValueError("not a content file: the key 'cfpWaypoints' (list) is missing")
    return obj


def looks_like_content(text: str) -> bool:
    s = text.lstrip().lstrip("﻿")
    return s.startswith("{") and ('"cfpWaypoints"' in s[:2_000_000] or '\\"cfpWaypoints\\"' in s[:2_000_000])


def from_legacy(cfp: dict) -> dict:
    """Reduce a full LIDO cfpObject.content to the content file (so old exports still load)."""
    return {"airports": cfp.get("airports") or [],
            "cfpWaypoints": (cfp.get("cfpWaypoint") or {}).get("items") or [],
            "etps": (cfp.get("cfpDestAlternate") or {}).get("etps") or [],
            "cfpWindInformation": cfp.get("cfpWindInformation") or ""}


# ----------------------------------------------------------------------------- helpers
def _coord(s: str, hemi_deg_digits: int):
    s = (s or "").strip()
    m = re.match(r"^([NSEW])\s*(\d{%d})(\d{2}(?:\.\d+)?)$" % hemi_deg_digits, s)
    if not m:
        return None
    v = int(m[2]) + float(m[3]) / 60
    return -v if m[1] in "SW" else v


def _etp_latlon(e: dict):
    return _coord(e.get("space2"), 2), _coord(e.get("space3"), 3)


def _wp_latlon(w: dict):
    try:
        return float(w["latt"]), float(w["longt"])
    except (KeyError, TypeError, ValueError):
        return None, None


def _nm(la1, lo1, la2, lo2) -> float:
    dlo = (lo1 - lo2 + 180) % 360 - 180
    return 60 * math.hypot(la1 - la2, dlo * math.cos(math.radians((la1 + la2) / 2)))


def _main_route(wps: list[dict]) -> list[dict]:
    return [w for w in wps if not w.get("alternate")]


def _hhmm(s) -> tuple[int, int] | None:
    m = re.match(r"^(\d{1,2}):?(\d{2})$", str(s or "").strip())
    return (int(m[1]), int(m[2])) if m else None


def name_etps(etps: list[dict], wps: list[dict]) -> list[dict]:
    """Give every ETP the name of the waypoint at its position (SETP1.. in the OFP); falls back to ETP-n."""
    named = []
    pts = [(w, *_wp_latlon(w)) for w in _main_route(wps) if w.get("wptTypeNumber") == 0 and w.get("wpt")]
    etp_pts = [(w, a, b) for w, a, b in pts if re.match(r"^S?ETP", str(w["wpt"]).upper())]
    for i, e in enumerate(etps, 1):
        la, lo = _etp_latlon(e)
        name = None
        if la is not None and lo is not None:
            # the list position can sit some NM off the OFP's ETP waypoint: nearest ETP/SETP waypoint within 30 NM,
            # otherwise any waypoint within 3 NM
            for cand, tol in ((etp_pts, 30), (pts, 3)):
                best = min(((_nm(la, lo, a, b), w) for w, a, b in cand if a is not None and b is not None),
                           key=lambda x: x[0], default=None)
                if best and best[0] < tol:
                    name = best[1]["wpt"]
                    break
        named.append(dict(e, name=name or f"ETP-{i}"))
    return named


def departure_date(content: dict, dep: str | None, hhmm: tuple[int, int] | None, override: str = ""):
    """(date, source). The waypoint list carries clock times only; the date is the one of the departure
    aerodrome's entry in content.airports at the first waypoint time."""
    if override:
        try:
            return datetime.strptime(override[:10], "%Y-%m-%d").date(), "entered by the user"
        except ValueError:
            pass
    cand = []
    for a in content.get("airports") or []:
        if a.get("airport") != dep:
            continue
        try:
            t = datetime.strptime(str(a["flightTime"])[:16], "%Y-%m-%dT%H:%M")
        except (KeyError, ValueError):
            continue
        if t.hour == 0 and t.minute == 0:
            continue
        cand.append(t)
    if hhmm:
        for t in cand:
            if (t.hour, t.minute) == hhmm:
                return t.date(), f"content.airports {dep} {t:%H:%M}Z"
    if cand:
        t = min(cand)
        return t.date(), f"content.airports {dep} (earliest entry)"
    return None, None


# ----------------------------------------------------------------------------- normalise
def normalize(content: dict, settings: dict | None = None) -> dict:
    """Content file + user settings -> the cfp dict used by the analysis modules."""
    st = {**DEFAULTS, **{k: v for k, v in (settings or {}).items() if v not in (None, "")}}
    wps = list(content.get("cfpWaypoints") or [])
    main = [w for w in _main_route(wps) if w.get("wptTypeNumber") == 0 and w.get("wpt")]
    if not main:
        raise ValueError("the content file has no route waypoints (cfpWaypoints)")
    alt_route = [w for w in wps if w.get("alternate") and w.get("wptTypeNumber") == 0 and w.get("wpt")]
    dep = main[0]["wpt"].split("/")[0]
    arr = alt_route[0]["wpt"].split("/")[0] if alt_route else ""
    hm = _hhmm(main[0].get("eta"))
    date, dsrc = departure_date(content, dep, hm, str(st["departure_date"]))
    if date is None or hm is None:
        raise ValueError("cannot work out the departure date/time: enter the departure date in the settings "
                         "(content.airports has no entry for " + dep + ")")
    etd = datetime(date.year, date.month, date.day, hm[0], hm[1], tzinfo=UTC)
    taxi = int(st["taxi_min"] or 0)
    takeoff = etd + timedelta(minutes=taxi)
    rule = int(st["edto_rule_min"] or 0)
    return {
        "cfpHeader": {"fltNumber": str(st["flight"] or "").strip(), "fltNo": "", "airDep": dep, "airArr": arr, "alternate": "",
                      "cfpEtd": f"{hm[0]:02d}:{hm[1]:02d}", "departureDate": etd.strftime("%y%m%d"),
                      "edtoFightTime": rule or None, "cfpEta": ""},
        "cfpWaypoint": {"items": wps},
        "cfpDestAlternate": {"etps": name_etps(content.get("etps") or [], wps)},
        "airports": content.get("airports") or [],
        "cfpWindInformation": content.get("cfpWindInformation") or "",
        "_takeoff_dt": takeoff,
        "_takeoff_src": f"first waypoint time {hm[0]:02d}:{hm[1]:02d}Z" + (f" + {taxi} min taxi" if taxi else "") + f" (date: {dsrc})",
        "_aircraft": str(st["aircraft"] or "").strip().upper(),
        "_alternate_route": [w["wpt"] for w in alt_route],
    }


def load(src, settings: dict | None = None) -> dict:
    return normalize(parse(src), settings)
