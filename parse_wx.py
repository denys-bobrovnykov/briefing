"""Parse METAR / TAF / SIGMET text (LIDO WX bundle) into time-aware forecast groups.

Everything here is deterministic. A TAF becomes a list of Groups:
  BASE / FM / BECMG  -> "prevailing" conditions
  TEMPO / PROB40     -> temporary conditions (reported separately)
  PROB30             -> low-probability conditions (reported separately)
BECMG is treated conservatively: the old group stays valid until the transition
ends and the new group is valid from the *start* of the transition.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

MPS_TO_KT = 1.94384
WX_RE = re.compile(
    r"^[+-]?(VC)?(MI|BC|PR|DR|BL|SH|TS|FZ)?(DZ|RA|SN|SG|PL|GR|GS|UP|BR|FG|FU|VA|DU|SA|HZ|SQ|FC|SS|DS)+$"
)
CLD_RE = re.compile(r"^(FEW|SCT|BKN|OVC)(\d{3})(CB|TCU)?$")
WIND_RE = re.compile(r"^(\d{3}|VRB)(\d{2,3})(?:G(\d{2,3}))?(KT|MPS)$")
CHANGE_TOKENS = ("BECMG", "TEMPO", "PROB30", "PROB40")


@dataclass
class State:
    vis_m: int | None = None
    ceiling_ft: int | None = None      # lowest BKN/OVC/VV; None = no ceiling
    wx: tuple = ()
    cb: bool = False
    wind_dir: int | str | None = None  # degrees (as reported) or "VRB"
    wind_kt: int | None = None
    gust_kt: int | None = None

    def copy(self) -> "State":
        return replace(self)


@dataclass
class Group:
    kind: str          # BASE FM BECMG TEMPO PROB30 PROB40 PROB30_TEMPO PROB40_TEMPO
    start: datetime
    end: datetime
    state: State
    raw: str = ""


@dataclass
class Taf:
    station: str
    valid_from: datetime
    valid_to: datetime
    groups: list = field(default_factory=list)
    raw: str = ""


def resolve_dh(dd: int, hh: int, ref: datetime, minute: int = 0) -> datetime:
    """Resolve a TAF day/hour (hour 24 allowed) to the datetime closest to `ref`."""
    best = None
    for dm in (-1, 0, 1):
        y, m = ref.year, ref.month + dm
        if m == 0:
            y, m = y - 1, 12
        elif m == 13:
            y, m = y + 1, 1
        try:
            cand = ref.replace(year=y, month=m, day=dd, hour=0, minute=0, second=0, microsecond=0)
        except ValueError:
            continue
        if best is None or abs(cand - ref) < abs(best - ref):
            best = cand
    if best is None:
        raise ValueError(f"cannot resolve day {dd}")
    return best + timedelta(hours=hh, minutes=minute)


def apply_tokens(tokens: list[str], st: State) -> State:
    """Overlay TAF/METAR tokens on a state. CAVOK/NSC clear clouds, NSW clears weather."""
    st = st.copy()
    clouds_seen, clouds = False, []
    wx_seen, wx = False, []
    cb_in_group = False
    for t in tokens:
        if t == "CAVOK":
            st.vis_m, st.ceiling_ft, st.wx, st.cb = 9999, None, (), False
            continue
        if t in ("NSC", "NCD", "SKC"):
            st.ceiling_ft, st.cb = None, False
            continue
        if t == "NSW":
            st.wx = ()
            continue
        m = WIND_RE.match(t)
        if m:
            f = MPS_TO_KT if m.group(4) == "MPS" else 1
            st.wind_dir = "VRB" if m.group(1) == "VRB" else int(m.group(1))
            st.wind_kt = round(int(m.group(2)) * f)
            st.gust_kt = round(int(m.group(3)) * f) if m.group(3) else None
            continue
        if re.fullmatch(r"\d{4}", t):
            st.vis_m = int(t)
            continue
        m = CLD_RE.match(t)
        if m:
            clouds_seen = True
            if m.group(1) in ("BKN", "OVC"):
                clouds.append(int(m.group(2)) * 100)
            if m.group(3) == "CB":
                cb_in_group = True
            continue
        m = re.match(r"^VV(\d{3}|///)$", t)
        if m:
            clouds_seen = True
            clouds.append(0 if m.group(1) == "///" else int(m.group(1)) * 100)
            continue
        if WX_RE.match(t):
            wx_seen = True
            wx.append(t)
    if clouds_seen:
        st.ceiling_ft = min(clouds) if clouds else None
        st.cb = cb_in_group
    if wx_seen:
        st.wx = tuple(wx)
    return st


def split_records(text: str) -> list[str]:
    return [r.strip() for r in text.replace("\r", "").split("=") if r.strip()]


def _split_change_groups(tokens: list[str]) -> list[list[str]]:
    chunks: list[list[str]] = []
    cur: list[str] = []
    for t in tokens:
        is_fm = bool(re.fullmatch(r"FM\d{6}", t))
        if t == "TEMPO" and len(cur) == 1 and cur[0] in ("PROB30", "PROB40"):
            cur.append(t)                  # "PROB30 TEMPO" is one group
            continue
        if t in CHANGE_TOKENS or is_fm:
            if cur:
                chunks.append(cur)
            cur = [t]
        else:
            cur.append(t)
    if cur:
        chunks.append(cur)
    return chunks


def parse_taf(rec: str, ref: datetime) -> Taf | None:
    toks = rec.replace("\n", " ").split()
    if len(toks) < 5 or toks[0] != "TAF":
        return None
    i = 1
    if toks[i] in ("AMD", "COR"):
        i += 1
    station = toks[i]
    i += 1
    if toks[i] in ("FT", "FC"):
        i += 1
    i += 1                                   # issue time ddhhmm
    vm = re.match(r"^(\d{2})(\d{2})/(\d{2})(\d{2})$", toks[i]) if i < len(toks) else None
    if not vm:
        return None
    vfrom = resolve_dh(int(vm[1]), int(vm[2]), ref)
    vto = resolve_dh(int(vm[3]), int(vm[4]), ref)
    i += 1
    chunks = _split_change_groups(toks[i:])

    taf = Taf(station, vfrom, vto, raw=" ".join(toks))
    first_is_change = bool(chunks) and (chunks[0][0] in CHANGE_TOKENS or chunks[0][0].startswith("FM"))
    base_toks = [] if first_is_change or not chunks else chunks[0]
    if not first_is_change and chunks:
        chunks = chunks[1:]
    prevailing = apply_tokens(base_toks, State())
    last = Group("BASE", vfrom, vto, prevailing, " ".join(base_toks))
    taf.groups.append(last)

    for ch in chunks:
        head, rest = ch[0], ch[1:]
        if head.startswith("FM"):
            s = resolve_dh(int(head[2:4]), int(head[4:6]), ref, int(head[6:8]))
            st = apply_tokens(rest, State())          # FM replaces everything
            last.end = min(last.end, s)
            last = Group("FM", s, vto, st, " ".join(ch))
            taf.groups.append(last)
            prevailing = st
            continue
        kind = head
        if head.startswith("PROB") and rest and rest[0] == "TEMPO":
            kind = head + "_TEMPO"
            rest = rest[1:]
        pm = re.match(r"^(\d{2})(\d{2})/(\d{2})(\d{2})$", rest[0]) if rest else None
        if not pm:
            continue
        s = resolve_dh(int(pm[1]), int(pm[2]), ref)
        e = resolve_dh(int(pm[3]), int(pm[4]), ref)
        st = apply_tokens(rest[1:], prevailing)
        if kind == "BECMG":
            last.end = min(last.end, e)               # old valid until transition ends
            last = Group("BECMG", s, vto, st, " ".join(ch))   # new valid from transition start
            taf.groups.append(last)
            prevailing = st
        else:
            taf.groups.append(Group(kind, s, e, st, " ".join(ch)))
    return taf


def parse_metar(rec: str, ref: datetime) -> dict | None:
    toks = rec.replace("\n", " ").split()
    if len(toks) < 4 or toks[0] not in ("METAR", "SPECI"):
        return None
    station = toks[1]
    i = 2
    if toks[i] in ("SA", "SP"):
        i += 1
    tm = re.match(r"^(\d{2})(\d{2})(\d{2})Z?$", toks[i])
    if not tm:
        return None
    obs = resolve_dh(int(tm[1]), int(tm[2]), ref, int(tm[3]))
    body = []
    for t in toks[i + 1:]:
        if t in ("RMK", "NOSIG", "TEMPO", "BECMG"):
            break
        body.append(t)
    st = apply_tokens([t for t in body if t not in ("AUTO", "COR")], State())
    return {"station": station, "time": obs, "state": st, "raw": " ".join(toks)}


def parse_all(text: str, ref: datetime):
    """Return (tafs {icao: Taf}, metars {icao: [dict newest first]}, sigmets [raw str])."""
    tafs: dict[str, Taf] = {}
    metars: dict[str, list] = {}
    sigmets: list[str] = []
    for rec in split_records(text):
        head = rec.split()[0] if rec.split() else ""
        if head == "TAF":
            t = parse_taf(rec, ref)
            if t:
                tafs[t.station] = t
        elif head in ("METAR", "SPECI"):
            m = parse_metar(rec, ref)
            if m:
                metars.setdefault(m["station"], []).append(m)
        elif "SIGMET" in rec.split("\n")[0]:
            sigmets.append(" ".join(rec.split()))
    for lst in metars.values():
        lst.sort(key=lambda m: m["time"], reverse=True)
    return tafs, metars, sigmets
