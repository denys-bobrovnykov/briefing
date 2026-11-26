"""LIDO NOTAM bulletin: parse -> match to the airports/roles/time windows of the content file -> rule-based risk classification.

Everything here is deterministic. Relevance windows come from the weather analysis (content.airports / content.etps periods). Severity is a rule-based triage, NOT an operational decision.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta

MON = {m: i + 1 for i, m in enumerate("JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split())}
WDAY = {d: i for i, d in enumerate("MON TUE WED THU FRI SAT SUN".split())}
SEV = ["INFO", "LOW", "MEDIUM", "HIGH", "CRITICAL"]
FOREVER = datetime(2100, 1, 1)

ITEM = re.compile(r"^(\S+/\d{2})\s+VALID:\s*(\d{2}-[A-Z]{3}-\d{2} \d{4})\s*-\s*(\d{2}-[A-Z]{3}-\d{2} \d{4}|UFN|PERM)(\s+EST)?\s*$")
AIRPORT_H = re.compile(r"^([A-Z]{4}) /([A-Z]{3}) (.+?)(?:\s+/ADEQ)?(?:\s+-\s+DETAILED INFO)?\s*$")
SECTION_TITLES = {
    "DEPARTURE AIRPORT": "DEP", "DESTINATION AIRPORT": "DEST", "DESTINATION ALTERNATE(S)": "DEST ALTN",
    "FUEL ENROUTE AIRPORT": "FUEL ERA", "EDTO SUITABLE ENROUTE AIRPORT(S)": "EDTO ALTN",
    "EDTO ADEQUATE ENROUTE AIRPORT(S)": "ADEQ ALTN", "ENROUTE AIRPORT(S)": "ENROUTE",
}
ALTN_ROLES = {"DEST ALTN", "FUEL ERA", "EDTO ALTN", "ADEQ ALTN"}


def _dt(s: str) -> datetime:
    d, m, y, hm = re.match(r"(\d{2})-([A-Z]{3})-(\d{2}) (\d{4})", s).groups()
    return datetime(2000 + int(y), MON[m], int(d), int(hm[:2]), int(hm[2:]))


def _hm(s: str) -> int:
    return int(s[:2]) * 60 + int(s[2:])


def _iso(s) -> datetime:
    return datetime.strptime(s, "%Y-%m-%dT%H:%MZ")


# ----------------------------------------------------------------------------- parsing
def parse_bulletin(text: str) -> dict:
    lines = text.replace("\r", "").split("\n")
    head = {"valid_from": None, "valid_to": None}
    m = re.search(r"VALID:\s*(\d{10})\s*-\s*(\d{10})", "\n".join(lines[:6]))
    if m:
        f = lambda s: datetime(2000 + int(s[:2]), int(s[2:4]), int(s[4:6]), int(s[6:8]), int(s[8:10]))
        head.update(valid_from=f(m[1]), valid_to=f(m[2]))
    m = re.search(r"^(\S+ \d+/\d{2}[A-Z]{3})", "\n".join(lines[:4]), re.M)
    head["flight"] = m[1] if m else None
    m = re.search(r"ALTN:([A-Z0-9 ]+)", "\n".join(lines[:6]))
    head["route_altn"] = m[1].split() if m else []

    items, places = [], []
    section, role, place, sub = None, None, None, None
    cur = None
    n = len(lines)

    def is_dash(i):
        return i < n and re.match(r"^-{5,}\s*$", lines[i]) is not None

    i = 0
    while i < n:
        ln = lines[i]
        s = ln.strip()
        if re.match(r"^={5,}\s*$", ln) and i + 2 < n and re.match(r"^={5,}\s*$", lines[i + 2]):
            if "END OF" not in lines[i + 1]:
                section = lines[i + 1].strip()
                role = SECTION_TITLES.get(section)
                place, sub, cur = None, None, None
            else:
                cur = None
            i += 3
            continue
        if re.match(r"^={5,}", ln):
            i += 1
            continue
        pm = re.match(r"^\+{5,}\s*(.+?)\s*\+{5,}\s*$", ln)
        if pm:
            sub, cur = pm[1], None
            i += 1
            continue
        if ln and not ln.startswith(" ") and not ITEM.match(ln) and (is_dash(i + 1) or AIRPORT_H.match(ln) and section):
            am = AIRPORT_H.match(ln)
            if am and (role or section):
                place = {"kind": "airport", "icao": am[1], "iata": am[2], "name": am[3].strip(), "section": section,
                         "group": role or "OTHER", "adeq": "/ADEQ" in ln, "nil": False, "items": []}
            else:
                code = ln.split()[0]
                place = {"kind": "area", "icao": code, "iata": "", "name": ln.strip(), "section": section,
                         "group": "AREA", "adeq": False, "nil": False, "items": []}
            places.append(place)
            sub, cur = None, None
            i += 2 if is_dash(i + 1) else 1
            continue
        if ln.startswith(" ") and s and is_dash(i + 1) and place is not None and not ITEM.match(s):
            sub, cur = s, None                                    # indented sub-heading (e.g. ' R9 HARSKAMP') under an area
            i += 2
            continue
        im = ITEM.match(ln)
        if im and place is not None:
            frm = _dt(im[2])
            vt = im[3]
            to = FOREVER if vt in ("UFN", "PERM") else _dt(vt)
            cur = {"id": im[1], "valid_from": frm, "valid_to": to,
                   "valid_type": vt if vt in ("UFN", "PERM") else ("EST" if im[4] else "DATED"),
                   "sub": sub, "place": place["icao"], "section": section, "body": []}
            if re.match(r"^S[XNX]?\d|^\d[A-Z]*S\d", im[1]) and False:
                pass
            place["items"].append(cur)
            items.append(cur)
            i += 1
            continue
        if place is not None and s == "NIL" and cur is None:
            place["nil"] = True
        elif cur is not None and s:
            cur["body"].append(s)
        i += 1
    for it in items:
        it["text"] = re.sub(r"\s+", " ", " ".join(it["body"])).strip()
        it["kind"] = _kind(it["id"], it["text"])
        it["schedule"] = parse_schedule(it["body"])
    return {"header": head, "places": places, "items": items}


def _kind(iid: str, text: str) -> str:
    if re.match(r"^\d?S\d+/", iid) or text.startswith("SNOWTAM"):
        return "SNOWTAM"
    if iid.startswith("SX") or "AIP SUPPLEMENT" in text[:60]:
        return "AIP SUP"
    if re.match(r"^\d?J\d+/", iid) or "GPS RAIM" in text[:40]:
        return "GNSS"
    return "NOTAM"


# ----------------------------------------------------------------------------- schedules
def parse_schedule(body: list[str]) -> dict | None:
    """Return {'kind':..., 'spec':...} for daily / date-list / weekday schedules, else None (continuous)."""
    sched = []
    for ln in body[:4]:
        u = ln.upper().strip()
        if re.fullmatch(r"(DAILY\s+)?\d{4}-\d{4}", u):
            return {"kind": "daily", "spec": [tuple(map(_hm, re.findall(r"\d{4}", u)))], "raw": u}
        if re.match(r"^(JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)\s+\d{1,2}", u) and re.search(r"\d{4}-\d{4}", u):
            sched.append(u)
        elif sched and re.match(r"^((JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)\s+)?\d{1,2}(-\d{1,2})?\s+\d{4}-\d{4}", u):
            sched.append(u)
    if sched:
        return {"kind": "dates", "spec": " ".join(sched), "raw": " ".join(sched)}
    DAYS = r"(?:(?:JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)\s+)?\d{1,2}(?:-\d{1,2})?\s+\d{4}-\d{4}(?:\s+\d{4}-\d{4})*"
    m = re.match(r"^(" + DAYS + r"(?:\s*,\s*" + DAYS + r")*)", body[0].upper().strip()) if body else None
    if m:
        spec = m[1]
        for ln in body[1:3]:
            m2 = re.match(r"^(,?\s*" + DAYS + r"(?:\s*,\s*" + DAYS + r")*)", ln.upper().strip())
            if not m2:
                break
            spec += " " + m2[1]
        return {"kind": "dates", "spec": spec, "raw": spec, "numeric": True}
    for ln in body:
        u = ln.upper().strip()
        m = re.match(r"^(?:APPLICABLE\s*-\s*)?((?:MON|TUE|WED|THU|FRI|SAT|SUN)(?:-(?:MON|TUE|WED|THU|FRI|SAT|SUN))?(?:\s+\d{4}-\d{4})?(?:\s*\(.*?\))?(?:\s*,\s*(?:MON|TUE|WED|THU|FRI|SAT|SUN)(?:-(?:MON|TUE|WED|THU|FRI|SAT|SUN))?\s+\d{4}-\d{4})*)\s*$", u)
        if m and re.search(r"\d{4}-\d{4}", u):
            return {"kind": "weekdays", "spec": u, "raw": u}
    return None


def _intervals(sched: dict | None, lo: datetime, hi: datetime, ref: datetime | None = None) -> list[tuple[datetime, datetime]]:
    """Active intervals of the schedule inside [lo, hi] (UTC)."""
    if not sched:
        return [(lo, hi)]
    out = []
    day0 = (lo - timedelta(days=1)).replace(hour=0, minute=0)
    days = int((hi - day0).days) + 2
    if sched["kind"] == "daily":
        for k in range(days):
            d = day0 + timedelta(days=k)
            for a, b in sched["spec"]:
                s, e = d + timedelta(minutes=a), d + timedelta(minutes=b if b > a else b + 1440)
                if b == a:
                    e = s + timedelta(days=1)
                out.append((s, e))
    elif sched["kind"] == "dates":
        ref = ref or lo
        mon, yr, prev_d = None, ref.year, 0
        spec = re.sub(r"\s+(?=(?:(?:JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)\s+)?\d{1,2}(?:-\d{1,2})?\s+\d{4}-\d{4})", ", ",
                      re.sub(r"(\d{4}-\d{4})\s+(?=\d{1,2}(?:-\d{1,2})?\s+\d{4}-\d{4})", r"\1, ", sched["spec"]))
        for tok in re.split(r",\s*", spec):
            tok = tok.strip()
            if not tok:
                continue
            m = re.match(r"^(?:(JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)\s+)?(\d{1,2})(?:-(\d{1,2}))?\s+((?:\d{4}-\d{4}\s*)+)$", tok)
            if not m:
                return [(lo, hi)]                                  # unparsable -> conservative
            if m[1]:
                mon = MON[m[1]]
            elif mon is None:
                mon = ref.month
            d1, d2 = int(m[2]), int(m[3] or m[2])
            if not m[1] and d1 < prev_d:                           # day numbers wrapped into next month
                mon += 1
                if mon > 12:
                    mon, yr = 1, yr + 1
            prev_d = d2
            for a_, b_ in re.findall(r"(\d{4})-(\d{4})", m[4]):
                a, b = _hm(a_), _hm(b_)
                for d in range(d1, d2 + 1):
                    try:
                        base = datetime(yr, mon, d)
                    except ValueError:
                        continue
                    out.append((base + timedelta(minutes=a), base + timedelta(minutes=b if b > a else b + 1440)))
    elif sched["kind"] == "weekdays":
        parts = []
        for seg in re.split(r",", re.sub(r"\(.*?\)", lambda mm: " " + mm.group(0)[1:-1] + " ", sched["spec"])):
            m = re.search(r"((?:MON|TUE|WED|THU|FRI|SAT|SUN)(?:-(?:MON|TUE|WED|THU|FRI|SAT|SUN))?)", seg)
            t = re.findall(r"(\d{4})-(\d{4})", seg)
            if not m or not t:
                continue
            w = m[1].split("-")
            a = WDAY[w[0]]; b = WDAY[w[-1]]
            wd = list(range(a, b + 1)) if a <= b else list(range(a, 7)) + list(range(0, b + 1))
            a_min = min(_hm(x[0]) for x in t); b_min = max(_hm(x[1]) for x in t)   # widen if a 2nd (local) pair is given
            parts.append((wd, a_min, b_min))
        if not parts:
            return [(lo, hi)]
        for k in range(days):
            d = day0 + timedelta(days=k)
            for wd, a, b in parts:
                if d.weekday() in wd:
                    out.append((d + timedelta(minutes=a), d + timedelta(minutes=b if b > a else b + 1440)))
    return out


def active_in(item: dict, w0: datetime, w1: datetime, bulletin_from: datetime | None) -> tuple[bool, str]:
    """Is the NOTAM in force at any moment of [w0, w1]? Returns (active, note)."""
    frm, to, note = item["valid_from"], item["valid_to"], ""
    if item["valid_type"] == "EST" and bulletin_from and to >= bulletin_from - timedelta(days=1):
        if to < w1:
            to, note = w1, "EST end time treated as continuing"
    lo, hi = max(frm, w0), min(to, w1)
    if lo > hi:
        return False, "outside validity"
    sched = item.get("schedule")
    for a, b in _intervals(sched, lo, hi, frm):
        if a <= hi and b >= lo:
            return True, note
    return False, "outside daily/dated schedule"


# ----------------------------------------------------------------------------- runway / approach
def _norm_rwy(r: str) -> str:
    r = r.upper().strip()
    m = re.match(r"^(\d{1,2})([LRC]?)$", r)
    return f"{int(m[1]):02d}{m[2]}" if m else r


def reciprocal(r: str) -> str:
    m = re.match(r"^(\d{2})([LRC]?)$", _norm_rwy(r))
    if not m:
        return ""
    n = (int(m[1]) + 18 - 1) % 36 + 1
    return f"{n:02d}" + {"L": "R", "R": "L", "C": "C", "": ""}[m[2]]


def runways_in(text: str) -> set[str]:
    out = set()
    for m in re.finditer(r"\bRWYS?\s*((?:\d{1,2}[LRC]?(?:\s*(?:/|,|AND|&)\s*)?)+)", text):
        for r in re.findall(r"\d{1,2}[LRC]?", m[1]):
            out.add(_norm_rwy(r))
    for m in re.finditer(r"\b(\d{2}[LRC]?)/(\d{2}[LRC]?)\b", text):
        if 1 <= int(m[1][:2]) <= 36 and 1 <= int(m[2][:2]) <= 36 and reciprocal(m[1]) == _norm_rwy(m[2]):
            out.update({_norm_rwy(m[1]), _norm_rwy(m[2])})
    return out


def approach_family(app: str) -> set[str]:
    a = (app or "").upper()
    f = set()
    if re.search(r"ILS|CAT\s?[123]|CAT[123]", a):
        f |= {"ILS", "LOC"}
    if "LOC" in a:
        f.add("LOC")
    if re.search(r"RNAV|RNP|LNAV|LPV|GNSS|GPS", a):
        f.add("RNP")
    if "VOR" in a:
        f.add("VOR")
    if "NDB" in a:
        f.add("NDB")
    if "DME" in a:
        f.add("DME")
    return f


def text_families(t: str) -> set[str]:
    f = set()
    if re.search(r"\bILS\b|\bGP\b|GLIDE", t): f |= {"ILS", "LOC"}
    if re.search(r"\bLOC\b", t): f.add("LOC")
    if re.search(r"LNAV|VNAV|\bLPV\b|\bRNP\b|\bRNAV\b|GNSS|\bGPS\b", t): f.add("RNP")
    if re.search(r"\bVOR\b", t): f.add("VOR")
    if re.search(r"\bNDB\b", t): f.add("NDB")
    return f


# ----------------------------------------------------------------------------- classification
RULES_AIDS = r"\b(ILS|LOC|GP|GLIDE ?PATH|D?DME|D?VOR|NDB|RNAV|GNSS|PAPI|ALS|APCH LGT|APPROACH LIGHT|MALS|RVR|TDZ|CENTRE ?LINE LGT|RCL LGT|HIAL)\b"
RULES_BAD = r"(U/S|UNSERVICEABLE|NOT AVBL|OUT OF SERVICE|DOWNGRADED|UNUSABLE|WITHDRAWN|NOT AUTH|NOT AVAILABLE|CLSD)"


def _bump(sev: str, k: int) -> str:
    return SEV[max(0, min(len(SEV) - 1, SEV.index(sev) + k))]


def classify(item: dict, ctx: dict) -> dict:
    """ctx: group, role, runway, approach, area(bool). Returns {category, severity, why, rwy_match}."""
    T = item["text"].upper()
    role, rwy, app = ctx.get("role"), ctx.get("runway") or "", ctx.get("approach") or ""
    is_alt = role in ALTN_ROLES
    area = ctx.get("area", False)
    rws = runways_in(T)
    planned = {_norm_rwy(rwy), reciprocal(rwy)} - {""} if rwy else set()
    if not rws:
        rm = "n/a"
    elif not rwy:
        rm = "unknown"
    elif rws & planned:
        rm = "planned"
    else:
        rm = "other"
    fam_item, fam_plan = text_families(T), approach_family(app)
    fam_hit = bool(fam_item & fam_plan) if fam_plan else None
    cat, sev, why = "Other", "LOW", ""
    if area:
        return _area_kw(item, T)

    def rw_adj(base: str, hit: str, other: str, unknown: str | None = None) -> str:
        return {"planned": hit, "other": other, "unknown": unknown or hit, "n/a": base}[rm]

    if re.search(r"NOT AVBL AS (A )?(COMMERCIAL )?ALTN|NOT AVBL AS .{0,20}ALTERNATE|NOT .{0,10}AVAILABLE AS .{0,20}ALTERNATE", T):
        cat = "Not available as alternate"
        sev = "CRITICAL" if is_alt else "INFO"
        why = ("Planned as %s - aerodrome cannot be used as alternate in this window" % role) if is_alt else \
              "Applies to alternate use only; this airport is planned as %s here" % role
    elif re.search(r"\b(AD|AERODROME|AIRPORT|ARPT)\b.{0,25}\b(CLSD|CLOSED)\b|\bAD CLSD\b", T) and "TWY" not in T[:40] and "RWY" not in T[:30]:
        cat, sev, why = "Aerodrome closed", "CRITICAL", "Aerodrome closed"
    elif re.search(r"\bRWY\b.{0,60}\b(CLSD|CLOSED)\b|\b(CLSD|CLOSED)\b.{0,15}\bRWY\b", T) and not re.search(r"\bTWY\b.{0,10}(CLSD)", T[:30]):
        part = bool(re.search(r"PARTIAL|BTN|\bTHR\b|FM .* TO|WIP|WORK", T))
        cat = "Runway closed"
        sev = rw_adj("MEDIUM", "HIGH" if part else "CRITICAL", "LOW" if is_alt else "MEDIUM", "MEDIUM")
        why = {"planned": "Planned runway %s affected" % rwy, "other": "Not the planned runway (%s) - matters if runway changes" % rwy,
               "unknown": "Planned runway unknown", "n/a": "Runway not stated"}[rm]
    elif re.search(r"TORA|TODA|ASDA|\bLDA\b|DECLARED DIST|DISPLACED THR|REDUCED (LEN|WIDTH)|RWY (LEN|LENGTH) (REDUCED|SHORTENED)", T):
        cat = "Declared distances / runway length"
        sev = rw_adj("MEDIUM", "HIGH", "LOW")
        why = "Check performance (take-off / landing distance)"
    elif re.search(r"CHANGE OF (OPERATING|CIRCLING)? ?MINIMA|OPERATING MINIMA|\bOCA\s*\(?OCH|MINIMA .{0,40}INCREASED|MNM .{0,40}INCREASED|CIRCLING MINIMA", T) and "INCREASE" in T:
        circ = "CIRCLING" in T
        cat = "Approach minima increased"
        if circ:
            sev, why = "LOW", "Circling minima only - relevant only if a circling approach is needed"
        elif rm == "planned" and fam_hit:
            sev, why = "HIGH", "Planned runway/approach (%s %s) - use the increased OCA/OCH for alternate/landing minima" % (rwy, app or "?")
        elif rm == "planned":
            sev, why = "MEDIUM", "Planned runway, other approach type than planned (%s)" % (app or "?")
        elif rm == "unknown":
            sev, why = "MEDIUM", "Planned runway unknown"
        else:
            sev, why = "LOW", "Other runway than planned (%s)" % (rwy or "?")
    elif re.search(RULES_AIDS, T) and re.search(RULES_BAD, T) and not re.search(r"VDGS|STAND|APRON|TWY", T[:60]):
        cat = "Approach / landing aid unserviceable"
        if rm == "planned" and fam_hit:
            sev, why = "HIGH", "Aid for planned runway %s / approach %s" % (rwy, app or "?")
        elif rm in ("planned", "unknown"):
            sev, why = "MEDIUM", "Planned runway; approach type differs or unknown"
        elif rm == "n/a":
            sev, why = "MEDIUM", "Runway not stated - check applicability"
        else:
            sev, why = "LOW", "Other runway than planned (%s)" % (rwy or "?")
    elif item["kind"] == "SNOWTAM":
        cat = "Runway condition (SNOWTAM)"
        cc = re.findall(r"\b(\d{2}[LRC]?)\s+([0-6])/([0-6])/([0-6])\b", T)
        low = [(r, min(map(int, c))) for r, *c in cc]
        worst = min((v for _, v in low), default=None)
        sev = "INFO" if worst is None or worst >= 5 else ("MEDIUM" if worst == 4 else "HIGH")
        hit = any(_norm_rwy(r) in planned for r, _ in low) if planned else None
        if cc:
            why = "RWYCC %s on %s%s" % ("/".join(cc[0][1:]), cc[0][0], "" if hit is not False else " (not planned runway)")
        else:
            why = "Contamination report - read the full text"; sev = "MEDIUM"
        if hit is False and sev != "INFO":
            sev = _bump(sev, -1)
    elif re.search(r"RAIM|GNSS|\bGPS\b", T) and re.search(r"OUTAGE|UNRELIABLE|JAMM|SPOOF|INTERFER|UNAVAILABLE|NOT AVBL|U/S", T):
        cat = "GNSS / RAIM"
        rnp = "RNP" in fam_plan
        sev = "MEDIUM" if rnp else "LOW"
        why = "Planned approach uses RNP/RNAV - GNSS outage matters" if rnp else "Planned approach is conventional - informational"
        if re.search(r"JAMM|SPOOF|INTERFER|UNRELIABLE", T) and rnp:
            sev = "HIGH"
    elif re.search(r"\bRFF\b|FIRE ?FIGHT|RESCUE|FIRE CAT|CAT \d+ RFF", T):
        cat = "Rescue & fire fighting"
        sev = "HIGH" if is_alt else "MEDIUM"
        why = "RFF category change - check EDTO/alternate RFF requirement for the aircraft" if is_alt else "RFF category change"
    elif re.search(r"CURFEW|\bPPR\b|PRIOR PERMISSION|OPS HR|HR OF (OPS|SERVICE)|OPERATING HOURS|AVBL ONLY|NIGHT RESTR|NOT AVBL H24|CLSD (BTN|FM) \d{4}", T):
        cat = "Operating hours / permission"
        sev = "HIGH" if is_alt else "MEDIUM"
        why = "Check hours against the planned time window"
    elif re.search(r"\bSIDS?\b|\bSTARS?\b|\bPDG\b|GRADIENT|NO TURNS|DEPARTURE PROCEDURE", T) and not area:
        dep_only = bool(re.search(r"\bSIDS?\b|DEPARTURE", T)) and not re.search(r"\bSTARS?\b|ARRIVAL|APCH|APPROACH", T)
        cat = "Departure / arrival procedure"
        if role == "DEP":
            sev, why = rw_adj("MEDIUM", "HIGH", "LOW"), "SID/departure change - check against the cleared SID and performance"
        elif dep_only:
            sev, why = "LOW", "Departure procedure change - not relevant for this arrival/alternate role"
        else:
            sev, why = rw_adj("MEDIUM", "MEDIUM", "LOW"), "Arrival procedure change"
    elif re.search(r"CRANE|OBST|\bMAST\b|TOWER|ANTENNA|BALLOON|\bUAS\b|DRONE|WIND TURBINE", T) and not area:
        cat = "Obstacle / cranes"
        sev, why = "LOW", "Obstacle - no procedure change stated"
        if re.search(r"SID|DEPARTURE|TKOF|TAKE-?OFF", T) and role == "DEP":
            sev, why = rw_adj("MEDIUM", "HIGH", "LOW"), "Departure obstacle - check climb gradient / SID"
        elif re.search(r"SID|DEPARTURE", T):
            sev, why = "LOW", "Departure obstacles - not relevant for this arrival/alternate role"
        elif re.search(r"APCH|APPROACH|LDG|LANDING|MINIMA", T):
            sev, why = rw_adj("MEDIUM", "MEDIUM", "LOW"), "Obstacle affecting approach"
    elif area and re.search(r"PROHIBITED TO ENTER|PROHIBITION OF FLIGHTS|OWNED, CHARTERED|CARRIERS HOLDING|REGISTERED IN|UKRAINE CRISIS|INVASION OF UKRAINE|SANCTION|OVERFLY AIRSPACE|OPERATING LICEN[CS]E|CAPTAINS OF AIRCRAFT", T):
        cat, sev = "State / operator airspace restriction", "MEDIUM"
        why = "Applies by registration / operator / AOC state - check applicability to this operator"
    elif area and re.search(r"PROHIBIT|DANGER|RESTRICTED|MILITARY|CONFLICT|INVASION|MISSILE|LASER|ROCKET|TEMPORARY|EXERCISE|AVOID|WARNING|\bTSA\b|\bTRA\b|NO FLY|AIRSPACE CLSD|UNMANNED|JAMM|SPOOF", T):
        cat = "Airspace restriction / security"
        sev = "HIGH" if re.search(r"PROHIBIT|CONFLICT|INVASION|MISSILE|AVOID DEVIATION|AIRSPACE CLSD|NO FLY|JAMM|SPOOF", T) else "MEDIUM"
        lv = [int(x) for x in re.findall(r"\bFL\s?(\d{3})\b|\b(\d{3})FL\b", T) for x in x if x]
        if lv and max(lv) < 290 and sev != "HIGH":
            sev, why = "LOW", "Vertical limits below cruise levels"
        else:
            why = "Area/FIR NOTAM - NOT geometry-checked against the route; compare with the flight plan"
    elif re.search(r"WINGSPAN|MAX ACFT|CODE [A-F]\b|ACFT TYPE CODE|A-?350|A359", T):
        cat = "Aircraft-size restriction"
        aff = span_affects(T, ctx.get("span_m"))
        taxi_role = role in ("DEP", "DEST")
        if aff is False:
            sev, why = "LOW", "Aircraft wingspan %.2f m is not affected by this limit" % ctx["span_m"]
        elif aff is True:
            sev, why = ("MEDIUM" if taxi_role else "LOW"), "Limit applies to this aircraft (wingspan %.2f m) - taxi routing" % ctx["span_m"]
        else:
            sev, why = ("MEDIUM" if taxi_role else "LOW"), "Check applicability to the aircraft (wingspan/code)"
    elif re.search(r"BIRD", T):
        cat, sev, why = "Bird activity", ("MEDIUM" if role in ("DEP", "DEST") and "INCREASED" in T else "LOW"), "Increased bird-strike potential"
    elif re.search(r"MARKING|\bPAPI\b|AIMING POINT|\bTDZ\b", T):
        cat = "Runway markings / visual aids"
        sev, why = rw_adj("LOW", "MEDIUM" if role in ("DEP", "DEST") else "LOW", "LOW"), "Visual aids / markings - awareness"
    elif re.search(r"VDGS|STAND|APRON|TWY|TAXI|MARSHALL|\bWIP\b|WORK IN PROGRESS|PAVEMENT|\bPCR\b|PARKING|\bBAY\b|GATE|DEICING|DE-ICING", T):
        cat, sev, why = "Taxiway / apron / stands", "LOW", "Ground movement - expect delays or marshalling"
        if re.search(r"TWY .{0,40}(CLSD|CLOSED)", T) and role == "DEP":
            sev = "MEDIUM"
    elif re.search(r"ADS-?B|\bSSR\b|\bPSR\b|RADAR|\bATC\b|FREQ|CPDLC|ATIS|VOLMET|SURVEILLANCE|TRANSPONDER|\bACC\b|\bAPP\b", T):
        cat, sev, why = "ATC / communications", "LOW", "Procedural / service information"
    elif item["kind"] == "AIP SUP":
        cat, sev, why = "AIP supplement", "INFO", "Read for relevance"
    if item["kind"] == "AIP SUP" and SEV.index(sev) > SEV.index("MEDIUM"):
        sev = "MEDIUM"
    return {"category": cat, "severity": sev, "why": why, "rwy_match": rm}



# ----------------------------------------------------------------------------- aircraft span
SPAN = {"A359": 64.75, "A35K": 66.89, "A333": 60.3, "A332": 60.3, "A388": 79.75, "B788": 60.12, "B789": 60.12, "B78X": 60.12,
        "B77W": 64.8, "B772": 60.9, "B744": 64.4, "A321": 35.8, "A320": 35.8, "A21N": 35.8, "A20N": 35.8}
CODE = {"A": 15, "B": 24, "C": 36, "D": 52, "E": 65, "F": 80}


def span_affects(T: str, span: float | None):
    """True / False if the wingspan/code limit in the text does / does not apply to the aircraft, None if unknown."""
    if not span:
        return None
    m = re.search(r"WINGSPAN\s+(?:MORE|GREATER|LARGER|EXCEEDING|OVER)\s+THAN\s+(\d+(?:\.\d+)?)\s*M", T) or re.search(r"WINGSPAN\s+(?:ABOVE|OVER)\s+(\d+(?:\.\d+)?)\s*M", T)
    if m:
        return span > float(m[1])
    m = re.search(r"WINGSPAN\s+(?:LESS|SMALLER)\s+THAN\s+(\d+(?:\.\d+)?)\s*M", T) or re.search(r"WINGSPAN\s+UP TO\s+(\d+(?:\.\d+)?)\s*M", T)
    if m:
        return span >= float(m[1])                    # only smaller aircraft allowed -> affects us if we are not smaller
    m = re.search(r"WINGSPAN\s+BTN\s+(\d+(?:\.\d+)?)\s*M\s+AND\s+(\d+(?:\.\d+)?)\s*M", T)
    if m:
        return float(m[1]) <= span <= float(m[2])
    m = re.search(r"MAX\s+ACFT\s+TYPE\s+CODE\s+([A-F])", T)
    if m:
        return span > CODE[m[1]]
    return None


# ----------------------------------------------------------------------------- geometry
COORD = re.compile(r"(\d{2})(\d{2})(\d{2})?([NS])\s?(\d{3})(\d{2})(\d{2})?([EW])")


def coords_in(t: str) -> list[tuple[float, float]]:
    out = []
    for m in COORD.finditer(t):
        la = int(m[1]) + int(m[2]) / 60 + (int(m[3]) / 3600 if m[3] else 0)
        lo = int(m[5]) + int(m[6]) / 60 + (int(m[7]) / 3600 if m[7] else 0)
        out.append((-la if m[4] == "S" else la, -lo if m[8] == "W" else lo))
    return out


def _proj(lat0, lon0):
    import math
    k = math.cos(math.radians(lat0))
    return lambda la, lo: ((lo - lon0) * k * 111.32, (la - lat0) * 110.57)


def _pt_seg(px, py, ax, ay, bx, by):
    dx, dy = bx - ax, by - ay
    L = dx * dx + dy * dy
    u = 0 if L == 0 else max(0, min(1, ((px - ax) * dx + (py - ay) * dy) / L))
    return ((px - ax - u * dx) ** 2 + (py - ay - u * dy) ** 2) ** 0.5


def _seg_x(a, b, c, d):
    def o(p, q, r): return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
    return o(a, b, c) * o(a, b, d) < 0 and o(c, d, a) * o(c, d, b) < 0


def _seg_seg(a, b, c, d):
    if _seg_x(a, b, c, d):
        return 0.0
    return min(_pt_seg(*a, *c, *d), _pt_seg(*b, *c, *d), _pt_seg(*c, *a, *b), _pt_seg(*d, *a, *b))


def _in_poly(p, poly):
    x, y, c = p[0], p[1], False
    for i in range(len(poly)):
        (x1, y1), (x2, y2) = poly[i], poly[(i + 1) % len(poly)]
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            c = not c
    return c


def _alt_ft(tok: str | None):
    if not tok:
        return None
    t = tok.upper().strip()
    if t.startswith("GND") or t.startswith("SFC"):
        return 0
    if t.startswith("UNL"):
        return 99999
    m = re.match(r"FL\s?(\d{3})", t)
    if m: return int(m[1]) * 100
    m = re.match(r"(\d+)\s?M", t)
    if m: return round(int(m[1]) * 3.2808)
    m = re.match(r"(\d+)\s?FT", t)
    if m: return int(m[1])
    return None


ALT = r"(GND|SFC|UNL|FL\s?\d{3}|\d+\s?M(?: AMSL| AGL)?|\d+\s?FT(?: AMSL| AGL)?)"


def vertical_of(t: str):
    m = re.search(r"F\)\s*" + ALT + r"\s*G\)\s*" + ALT, t)
    if m:
        return _alt_ft(m[1]), _alt_ft(m[2])
    m = re.search(r"\b(\d{3})FL\s*/\s*(\d{3})FL\b", t)
    if m:
        return int(m[1]) * 100, int(m[2]) * 100
    m = re.search(ALT + r"\s*-\s*" + ALT + r"\s*$", t.strip().rstrip("."))
    if m:
        return _alt_ft(m[1]), _alt_ft(m[2])
    return None, None


def split_shapes(text: str) -> list[dict]:
    """Circles, corridors and polygons found in a NOTAM text, each with its vertical limits."""
    T = text.upper()
    shapes = []
    parts = re.split(r"\b\d+\.\s*AREA:", T) if re.search(r"\b\d+\.\s*AREA:", T) else [T]
    for part in parts:
        lo, up = vertical_of(part)
        m = re.search(r"CIRCLE(?:\s+WITH)?\s+RADIUS\s+(\d+(?:\.\d+)?)\s*(KM|NM)\s+CENTRE\s+(\d{4,6}[NS]\s?\d{5,7}[EW])", part)
        if m:
            c = coords_in(m[3])
            if c:
                r = float(m[1]) * (1.852 if m[2] == "NM" else 1)
                shapes.append({"type": "circle", "c": c[0], "r": r, "lo": lo, "up": up})
                continue
        m = re.search(r"(\d+(?:\.\d+)?)\s*(KM|NM)\s+EITHER\s+SIDE\s+OF\s+(?:THE\s+)?LINE\s+JOINING\s+POINTS?:?(.*)", part)
        if m:
            c = coords_in(m[3])
            if len(c) >= 2:
                shapes.append({"type": "corridor", "pts": c, "w": float(m[1]) * (1.852 if m[2] == "NM" else 1), "lo": lo, "up": up})
                continue
        m = re.search(r"\bAREA\s*:?\s*((?:\d{4,6}[NS]\s?\d{5,7}[EW]\s*-?\s*){3,})", part) or (
            re.search(r"((?:\d{4,6}[NS]\s?\d{5,7}[EW]\s*-\s*){3,}\d{4,6}[NS]\s?\d{5,7}[EW])", part))
        if m:
            c = coords_in(m[1])
            if len(c) >= 3:
                shapes.append({"type": "polygon", "pts": c, "lo": lo, "up": up})
    return shapes


def check_geometry(text: str, item: dict, route: list[dict], bf) -> dict | None:
    """Route vs the NOTAM shapes, honouring the time the route is there and the vertical limits."""
    shapes = split_shapes(text)
    if not shapes or len(route) < 2:
        return None
    best = {"min_km": 1e9, "hit": False, "hit_vertical_clear": False, "seg": None, "when": None, "ever_in_force": False}
    for sh in shapes:
        pts = sh["pts"] if sh["type"] != "circle" else [sh["c"]]
        lat0 = sum(p[0] for p in pts) / len(pts); lon0 = sum(p[1] for p in pts) / len(pts)
        P = _proj(lat0, lon0)
        for a, b in zip(route[:-1], route[1:]):
            if None in (a["lat"], b["lat"]):
                continue
            A, B = P(a["lat"], a["lon"]), P(b["lat"], b["lon"])
            if sh["type"] == "circle":
                C = P(*sh["c"]); d = _pt_seg(*C, *A, *B) - sh["r"]
            elif sh["type"] == "corridor":
                Q = [P(*x) for x in sh["pts"]]
                d = min(_seg_seg(A, B, Q[i], Q[i + 1]) for i in range(len(Q) - 1)) - sh["w"]
            else:
                Q = [P(*x) for x in sh["pts"]]
                inside = _in_poly(A, Q) or _in_poly(B, Q) or any(_seg_x(A, B, Q[i], Q[(i + 1) % len(Q)]) for i in range(len(Q)))
                d = 0 if inside else min(_seg_seg(A, B, Q[i], Q[(i + 1) % len(Q)]) for i in range(len(Q)))
            if d < best["min_km"]:
                best["min_km"], best["seg"] = d, f'{a["wpt"]}→{b["wpt"]}'
            if d <= 0:
                t0, t1 = a["time"] - timedelta(minutes=10), b["time"] + timedelta(minutes=10)
                ok, _ = active_in(item, t0, t1, bf)
                if ok:
                    best["ever_in_force"] = True
                    fls = [x["fl"] for x in (a, b) if x.get("fl")]
                    lowest = min(fls) * 100 if fls else None
                    up = sh["up"]
                    clear = (lowest is not None and up is not None and up < lowest - 1000)
                    if not clear:
                        best["hit"], best["when"] = True, f'{a["time"]:%H:%MZ}–{b["time"]:%H:%MZ}'
                        best["vert"] = f'{sh["lo"]}-{up} ft' if up is not None else "vertical limits unknown"
                    else:
                        best["hit_vertical_clear"] = True
                        best.setdefault("vert", f'upper {up} ft < route {lowest} ft')
    best["min_km"] = round(best["min_km"], 1)
    best["n_shapes"] = len(shapes)
    return best


def classify_area(item: dict, ctx: dict) -> dict:
    """Area / FIR NOTAM: geometry check where coordinates exist, otherwise keyword triage + FIR relevance."""
    route, fir, on_route = ctx.get("route") or [], ctx.get("fir_window"), ctx.get("on_route")
    base = classify(item, {"role": "AREA", "area": True})
    g = check_geometry(item["text"], item, route, ctx.get("bulletin_from")) if route else None
    if g:
        if g["hit"]:
            base.update(category="Airspace closure on route", severity="CRITICAL",
                        why="Route enters the area (%s, %s); NOTAM in force then; vertical: %s" % (g["seg"], g["when"], g.get("vert")))
        elif g["hit_vertical_clear"]:
            base.update(category="Airspace closure - route above", severity="LOW",
                        why="Route crosses the area laterally but cruise level is above its upper limit (%s)" % g.get("vert"))
        elif g["min_km"] <= 0:
            base.update(category="Airspace closure - not in force", severity="INFO",
                        why="Route crosses the area but the NOTAM is not in force at that time")
        else:
            base.update(category="Airspace closure - route clear", severity="INFO" if g["min_km"] > 50 else "LOW",
                        why="Route clear by %.0f km (%s)" % (g["min_km"], g["seg"]))
        base["geometry"] = g
    else:
        base["geometry"] = None
        if on_route is False and SEV.index(base["severity"]) > SEV.index("LOW"):
            base["severity"], base["why"] = "LOW", "FIR not on the planned route - " + base["why"]
        elif base["category"] == "Airspace restriction / security":
            lo, up = vertical_of(item["text"].upper())
            floor = ctx.get("min_fl_ft")
            if up is not None and floor and up < floor - 1000:
                base["severity"], base["why"] = "LOW", "Upper limit %d ft is below route levels (matters in climb/descent only)" % up
    base["on_route"] = on_route
    return base


def _area_kw(item: dict, T: str) -> dict:
    cat, sev, why = "Other", "LOW", ""
    lo, up = vertical_of(T)
    if re.search(r"GNSS|\bGPS\b", T) and re.search(r"JAMM|SPOOF|INTERFER|UNRELIABLE|OUTAGE", T):
        cat, sev, why = "GNSS interference / spoofing", "HIGH", "Expect degraded GNSS in this FIR - plan IRS/NAV reversion, report to ATC"
    elif re.search(r"PROHIBITED TO ENTER|PROHIBITION OF FLIGHTS|OWNED, CHARTERED|CARRIERS HOLDING|REGISTERED IN|UKRAINE CRISIS|INVASION OF UKRAINE|SANCTION|OVERFLY AIRSPACE|OPERATING LICEN[CS]E|CAPTAINS OF AIRCRAFT", T):
        cat, sev, why = "State / operator airspace restriction", "MEDIUM", "Applies by registration / operator / AOC state - check applicability to this operator"
    elif re.search(r"AIRSPACE CLSD|PROHIBITED AREA|AREA PROHIBITED|CONFLICT|MISSILE|NO FLY|JAMM|SPOOF|GPS INTERFERENCE", T):
        cat, sev, why = "Airspace restriction / security", "HIGH", "Check position, times and vertical limits against the route"
    elif re.search(r"DANGER|RESTRICTED|MILITARY|LASER|ROCKET|LAUNCH|TEMPORARY|EXERCISE|WARNING|\bTSA\b|\bTRA\b|UNMANNED|BALLOON|PARACHUT|ACTIVATED|AVOID|PROHIBIT", T) and not re.search(r"^A[XC]\d+/\d+ AIC", T):
        cat, sev, why = "Airspace restriction / security", "MEDIUM", "Check position, times and vertical limits against the route"
    elif re.search(r"\bD?VOR\b|\bDME\b|\bNDB\b|\bDVOR/DME\b", T):
        cat, sev, why = "Navaid", "LOW", "En-route / terminal navaid information"
    elif re.search(r"ADS-?B|\bSSR\b|RADAR|\bATC\b|FREQ|CPDLC|SURVEILLANCE|\bAPP\b", T):
        cat, sev, why = "ATC / communications", "LOW", "Procedural / service information"
    elif item["kind"] == "AIP SUP" or re.search(r"\bAIC\b", T[:60]):
        cat, sev, why = "AIC / AIP supplement", "LOW", "Information - read for relevance"
    if up is not None and up >= 40000 and lo is not None and lo >= 40000 and sev in ("MEDIUM", "HIGH"):
        sev, why = "LOW", "Restricted volume is above the planned cruise levels (%d-%d ft)" % (lo, up)
    return {"category": cat, "severity": sev, "why": why, "rwy_match": "n/a"}


# ----------------------------------------------------------------------------- orchestration
def _short(t: str, n: int = 230) -> str:
    t = re.sub(r"^SX\d+/\d+ AIP SUPPLEMENT\s*", "AIP SUP: ", t)
    return t if len(t) <= n else t[:n].rsplit(" ", 1)[0] + " …"


def analyze_notam(bulletin: dict, stations: list[dict], route: list[dict] | None = None, span_m: float | None = None) -> dict:
    route = route or []
    head = bulletin["header"]
    bf, bt = head["valid_from"], head["valid_to"]
    by_icao: dict[str, list[dict]] = {}
    for s in stations:
        try:
            w = (_iso(s["window"][0]), _iso(s["window"][1]))
        except Exception:
            continue
        by_icao.setdefault(s["icao"], []).append({"role": s["role"], "runway": s.get("runway") or "", "approach": s.get("approach") or "",
                                                  "w0": w[0], "w1": w[1]})
    # merge sub-sections of the same aerodrome that appear more than once
    airports, areas = {}, []
    for p in bulletin["places"]:
        if p["kind"] == "area":
            areas.append(p)
        else:
            q = airports.setdefault(p["icao"], {**p, "items": [], "nil": True})
            q["items"] += p["items"]
            q["nil"] = q["nil"] and not p["items"]

    out_air, all_findings, counts = [], [], {k: 0 for k in SEV}
    for icao, p in airports.items():
        roles = by_icao.get(icao)
        planned = bool(roles)
        if not roles:
            roles = [{"role": "ENROUTE (not an alternate of the flight plan)", "runway": "", "approach": "", "w0": bf, "w1": bt}] if bf else []
        rec = {"icao": icao, "iata": p["iata"], "name": p["name"], "group": p["group"], "planned": planned,
               "roles": [{"role": r["role"], "runway": r["runway"], "approach": r["approach"],
                          "window": [r["w0"].strftime("%Y-%m-%dT%H:%MZ"), r["w1"].strftime("%Y-%m-%dT%H:%MZ")]} for r in roles],
               "nil": not p["items"], "active": [], "inactive": [], "counts": {k: 0 for k in SEV}, "worst": "INFO"}
        for it in p["items"]:
            best, act_roles, notes = None, [], set()
            for r in roles:
                ok, note = active_in(it, r["w0"], r["w1"], bf)
                if not ok:
                    continue
                if note:
                    notes.add(note)
                c = classify(it, {"role": r["role"], "runway": r["runway"], "approach": r["approach"], "span_m": span_m})
                act_roles.append(r["role"])
                if not planned and SEV.index(c["severity"]) > SEV.index("MEDIUM"):
                    c["severity"] = "MEDIUM"
                if best is None or SEV.index(c["severity"]) > SEV.index(best["severity"]):
                    best = c
            row = {"id": it["id"], "kind": it["kind"], "sub": it["sub"], "valid_type": it["valid_type"],
                   "valid_from": it["valid_from"].strftime("%Y-%m-%d %H:%MZ"),
                   "valid_to": None if it["valid_to"] == FOREVER else it["valid_to"].strftime("%Y-%m-%d %H:%MZ"),
                   "schedule": it["schedule"]["raw"] if it["schedule"] else None, "text": it["text"], "summary": _short(it["text"]),
                   "notes": sorted(notes)}
            if best:
                row.update(best, active_roles=sorted(set(act_roles)))
                rec["active"].append(row)
                rec["counts"][best["severity"]] += 1
            else:
                c = classify(it, {"role": roles[0]["role"] if roles else None, "runway": roles[0]["runway"] if roles else "",
                                  "approach": roles[0]["approach"] if roles else "", "span_m": span_m}) if roles else {"category": "Other", "severity": "INFO", "why": "", "rwy_match": "n/a"}
                row.update(category=c["category"], severity="INFO", why="Not in force in any relevant time window", active_roles=[], rwy_match=c["rwy_match"],
                           would_be=c["severity"])
                rec["inactive"].append(row)
        rec["active"].sort(key=lambda r: (-SEV.index(r["severity"]), r["id"]))
        rec["worst"] = max((r["severity"] for r in rec["active"]), key=SEV.index, default="INFO")
        if planned:
            for r in rec["active"]:
                counts[r["severity"]] += 1
                if SEV.index(r["severity"]) >= SEV.index("MEDIUM"):
                    all_findings.append({"icao": icao, "roles": r["active_roles"], "id": r["id"], "category": r["category"],
                                         "severity": r["severity"], "why": r["why"], "summary": r["summary"]})
        out_air.append(rec)
    order = {"DEP": 0, "DEST": 1, "DEST ALTN": 2, "FUEL ERA": 3, "EDTO ALTN": 4, "ADEQ ALTN": 5, "ENROUTE": 6}
    out_air.sort(key=lambda a: (not a["planned"], order.get(a["group"], 9), a["icao"]))

    # FIR transit windows / levels from the route
    fir_win, fir_fl = {}, {}
    for a, b in zip(route[:-1], route[1:]):
        f = b.get("fir")
        if not f:
            continue
        w = fir_win.setdefault(f, [a["time"], b["time"]])
        w[0], w[1] = min(w[0], a["time"]), max(w[1], b["time"])
        if b.get("fl"):
            fir_fl.setdefault(f, []).append(b["fl"] * 100)
    out_areas = []
    for p in areas:
        code = p["icao"]
        on_route = (code in fir_win) if fir_win else (p["section"] == "AREA ENROUTE DEPARTURE - DESTINATION")
        w = fir_win.get(code)
        w0, w1 = (w[0] - timedelta(minutes=15), w[1] + timedelta(minutes=15)) if w else (bf, bt)
        its = []
        for it in p["items"]:
            ok, note = active_in(it, w0, w1, bf) if w0 else (True, "")
            ctx = {"route": route if (on_route or not fir_win) else route, "fir_window": w, "on_route": on_route, "bulletin_from": bf,
                   "min_fl_ft": min(fir_fl[code]) if code in fir_fl else None}
            c = classify_area(it, ctx)
            if g := c.get("geometry"):
                ok = ok or g.get("hit") or g.get("ever_in_force", False)
            if not ok and p["section"] != "AREA ENROUTE DEPARTURE - DESTINATION" and not on_route:
                pass
            if not ok:
                c = {**c, "would_be": c["severity"], "severity": "INFO", "why": "Not in force while the aircraft is in this FIR"}
            its.append({"id": it["id"], "kind": it["kind"], "valid_from": it["valid_from"].strftime("%Y-%m-%d %H:%MZ"),
                        "valid_to": None if it["valid_to"] == FOREVER else it["valid_to"].strftime("%Y-%m-%d %H:%MZ"),
                        "valid_type": it["valid_type"], "schedule": it["schedule"]["raw"] if it["schedule"] else None,
                        "sub": it["sub"], "text": it["text"], "summary": _short(it["text"]), "active": ok,
                        "notes": [note] if note else [], **c})
        its.sort(key=lambda r: (not r["active"], -SEV.index(r["severity"]), r["id"]))
        out_areas.append({"code": code, "name": p["name"], "section": p["section"], "on_route": on_route, "nil": not p["items"], "items": its,
                          "window": [w0.strftime("%Y-%m-%dT%H:%MZ"), w1.strftime("%Y-%m-%dT%H:%MZ")] if w0 else None,
                          "worst": max((r["severity"] for r in its if r["active"]), key=SEV.index, default="INFO")})
        for r in its:
            if r["active"] and SEV.index(r["severity"]) >= SEV.index("MEDIUM") and (on_route or r["severity"] == "CRITICAL"):
                all_findings.append({"icao": code, "roles": ["AREA"], "id": r["id"], "category": r["category"], "severity": r["severity"],
                                     "why": r["why"], "summary": r["summary"]})
                counts[r["severity"]] += 1
    all_findings.sort(key=lambda f: (-SEV.index(f["severity"]), f["icao"], f["id"]))
    return {
        "bulletin": {"flight": head["flight"], "valid_from": bf.strftime("%Y-%m-%d %H:%MZ") if bf else None,
                     "valid_to": bt.strftime("%Y-%m-%d %H:%MZ") if bt else None, "route_altn": head["route_altn"],
                     "n_items": len(bulletin["items"])},
        "airports": out_air, "areas": out_areas, "findings": all_findings, "counts": counts,
        "assumptions": [
            "Each NOTAM is checked against the time window of every role the aerodrome has (e.g. EHAM as destination and as ADEQ alternate), using the weather-analysis windows; aerodromes not in the content file use the bulletin validity.",
            "Daily, dated (e.g. 'OCT 01 2200-2359') and weekday schedules are evaluated; a schedule that cannot be parsed is treated as continuous (conservative).",
            "NOTAMs marked EST are treated as still in force after their estimated end (they remain until cancelled).",
            "The content file has no runway or approach information, so runway-specific items are not tied to a planned runway and are shown at the lower (other-runway) level: read them against the runway in use.",
            "Severity is rule-based keyword triage - read the original NOTAM text. 'Not available as alternate' is CRITICAL only for alternate roles.",
            "Area NOTAMs with coordinates (circle / polygon / corridor) are checked against straight lines between the route waypoints, with the time the aircraft is there and the area's vertical limits. Named areas without coordinates, and 'ALONG BORDER' descriptions, are NOT geometry-checked.",
            "FIR-level NOTAMs are judged against the time the route is inside that FIR (+/-15 min); FIRs not on the route are capped at LOW.",
            "Wingspan / code restrictions are evaluated against the aircraft type entered in the settings (A359 = 64.75 m) when set.",
            "AIP Supplements are capped at MEDIUM. Items outside every relevant window are listed as inactive.",
        ],
    }
