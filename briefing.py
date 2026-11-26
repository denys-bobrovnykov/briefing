"""One-file PDF briefing guide: weather/EDTO, NOTAM, turbulence and terrain in a single document.

Built only from the computed report, so every number is traceable to the analysis tabs.
Every UTC time carries the elapsed time from take-off: "05:12Z (T+7:50)".
"""
from __future__ import annotations

import io
from datetime import datetime

from reportlab.graphics.shapes import Drawing, Line, PolyLine, Rect, String
from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (KeepTogether, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle)

INK, MUT, LINE = colors.HexColor("#1b2430"), colors.HexColor("#5b6877"), colors.HexColor("#d5dbe3")
SEV = {"CRITICAL": "#b42318", "HIGH": "#d9480f", "MEDIUM": "#b7791f", "LOW": "#2b6cb0", "INFO": "#718096",
       "NOT_SUITABLE": "#b42318", "MARGINAL": "#b7791f", "SUITABLE": "#2f855a", "NO_FORECAST": "#718096",
       "SEVERE": "#b42318", "MODERATE": "#d9480f", "LIGHT": "#2b6cb0", "NONE": "#a0aec0"}
FILL = {"CRITICAL": "#fde8e6", "HIGH": "#feeadd", "MEDIUM": "#fbf1d9", "LOW": "#e6eefa", "INFO": "#eef0f3",
        "NOT_SUITABLE": "#fde8e6", "MARGINAL": "#fbf1d9", "SUITABLE": "#e4f4ea", "NO_FORECAST": "#eef0f3",
        "SEVERE": "#fde8e6", "MODERATE": "#feeadd", "LIGHT": "#e6eefa"}
_ASCII = {"→": "->", "–": "-", "—": "-", "−": "-", "≈": "~", "≤": "<=", "≥": ">=",
          "·": "|", "’": "'", "‘": "'", "“": '"', "”": '"', "•": "-"}


def clean(s) -> str:
    s = "" if s is None else str(s)
    for k, v in _ASCII.items():
        s = s.replace(k, v)
    s = s.encode("latin-1", "replace").decode("latin-1")
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def rich(s) -> str:
    """Escape, with '\n' meaning a line break."""
    return "<br/>".join(clean(x) for x in ("" if s is None else str(s)).split("\n"))


def _z(iso: str) -> datetime:
    return datetime.strptime(iso[:16].replace(" ", "T"), "%Y-%m-%dT%H:%M")


class Ctx:
    def __init__(self, rep: dict):
        self.rep = rep
        self.tk = _z(rep["flight"]["takeoff_utc"]) if rep["flight"].get("takeoff_utc") else None

    def tp(self, iso) -> str:
        if not iso or not self.tk:
            return ""
        m = round((_z(iso) - self.tk).total_seconds() / 60)
        a = abs(m)
        return f"T{'-' if m < 0 else '+'}{a // 60}:{a % 60:02d}"

    def t(self, iso, day=False) -> str:
        """'05:12Z (T+7:50)'; with day: '03/05:12Z (T+7:50)'."""
        if not iso:
            return "-"
        d = iso[8:10] + "/" if day else ""
        return f"{d}{iso[11:16]}Z ({self.tp(iso)})" if self.tk else f"{d}{iso[11:16]}Z"

    def win(self, w, day=False) -> str:
        return f"{self.t(w[0], day)} - {self.t(w[1], day)}" if w else "-"


def _styles():
    b = getSampleStyleSheet()
    S = {
        "h1": ParagraphStyle("h1", parent=b["Title"], fontName="Helvetica-Bold", fontSize=20, leading=24, textColor=INK, alignment=TA_LEFT),
        "h2": ParagraphStyle("h2", parent=b["Heading2"], fontName="Helvetica-Bold", fontSize=14, leading=17, textColor=INK, spaceBefore=4, spaceAfter=5),
        "h3": ParagraphStyle("h3", parent=b["Heading3"], fontName="Helvetica-Bold", fontSize=10.5, leading=13, textColor=INK, spaceBefore=8, spaceAfter=3),
        "p": ParagraphStyle("p", parent=b["BodyText"], fontName="Helvetica", fontSize=8.8, leading=11.5, textColor=INK),
        "s": ParagraphStyle("s", parent=b["BodyText"], fontName="Helvetica", fontSize=7.6, leading=9.6, textColor=MUT),
        "c": ParagraphStyle("c", parent=b["BodyText"], fontName="Helvetica", fontSize=7.6, leading=9.4, textColor=INK),
        "cb": ParagraphStyle("cb", parent=b["BodyText"], fontName="Helvetica-Bold", fontSize=7.6, leading=9.4, textColor=INK),
        "th": ParagraphStyle("th", parent=b["BodyText"], fontName="Helvetica-Bold", fontSize=7.4, leading=9, textColor=colors.white),
    }
    return S


def _tbl(S, head, rows, widths, sev_col=None, zebra=True, repeat=1):
    data = [[Paragraph(clean(h), S["th"]) for h in head]]
    for r in rows:
        data.append([c if not isinstance(c, str) else Paragraph(rich(c), S["c"]) for c in r])
    t = Table(data, colWidths=widths, repeatRows=repeat)
    st = [("BACKGROUND", (0, 0), (-1, 0), INK), ("VALIGN", (0, 0), (-1, -1), "TOP"),
          ("LINEBELOW", (0, 0), (-1, -1), 0.25, LINE), ("LEFTPADDING", (0, 0), (-1, -1), 3), ("RIGHTPADDING", (0, 0), (-1, -1), 3),
          ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]
    if zebra:
        for i in range(2, len(data), 2):
            st.append(("BACKGROUND", (0, i), (-1, i), colors.HexColor("#f6f8fa")))
    t.setStyle(TableStyle(st))
    return t


def _pill(S, level, text=None):
    level = level or "INFO"
    p = ParagraphStyle("pl", parent=S["cb"], textColor=colors.HexColor(SEV.get(level, "#718096")), backColor=colors.HexColor(FILL.get(level, "#eef0f3")))
    return Paragraph(clean((text or level).replace("_", " ")), p)


def _kv(S, rows, widths=(40 * mm, 134 * mm)):
    t = Table([[Paragraph(f"<b>{clean(k)}</b>", S["c"]), Paragraph(clean(v), S["c"]) if isinstance(v, str) else v] for k, v in rows], colWidths=widths)
    t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LINEBELOW", (0, 0), (-1, -1), 0.25, LINE),
                           ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]))
    return t


# ----------------------------------------------------------------------------- charts
def _axis_elapsed(d, P, tk, X, top):
    if not tk:
        return
    pts = [((_z(p["time"]) - tk).total_seconds() / 60, p["dist_nm"]) for p in P if p.get("time") and p.get("dist_nm") is not None]
    if len(pts) < 2:
        return
    h = 0
    while h * 60 <= pts[-1][0]:
        m = h * 60
        i = next((k for k, q in enumerate(pts) if q[0] >= m), None)
        if i is None:
            break
        dist = pts[0][1] if i == 0 else pts[i - 1][1] + (m - pts[i - 1][0]) / ((pts[i][0] - pts[i - 1][0]) or 1) * (pts[i][1] - pts[i - 1][1])
        d.add(Line(X(dist), top + 2, X(dist), top + 6, strokeColor=colors.HexColor("#2b6cb0"), strokeWidth=0.6))
        d.add(String(X(dist), top + 9, f"T+{h}h", fontName="Helvetica", fontSize=6.5, fillColor=colors.HexColor("#2b6cb0"), textAnchor="middle"))
        h += 2


def terrain_chart(ctx: Ctx, w=174 * mm, h=62 * mm) -> Drawing:
    t = ctx.rep["terrain"]
    P = [p for p in t["profile"] if p.get("dist_nm") is not None]
    L, R, B, T = 26, 6, 16, 16
    d = Drawing(w, h)
    xmax = max(p["dist_nm"] for p in P) or 1
    fls = [p["fl"] for p in P if p.get("fl")]
    ymax = -(-(max(fls + [300]) * 100 + 2000) // 5000) * 5000
    X = lambda v: L + v / xmax * (w - L - R)
    Y = lambda f: B + f / ymax * (h - B - T)
    for f in range(0, ymax + 1, 10000):
        d.add(Line(L, Y(f), w - R, Y(f), strokeColor=LINE, strokeWidth=0.4))
        d.add(String(L - 3, Y(f) - 2, f"{f // 1000}k", fontName="Helvetica", fontSize=6.5, fillColor=MUT, textAnchor="end"))
    for dist in range(0, int(xmax) + 1, 1000):
        d.add(String(X(dist), B - 9, str(dist), fontName="Helvetica", fontSize=6.5, fillColor=MUT, textAnchor="middle"))
    d.add(String(w - R, 1, "distance, NM", fontName="Helvetica", fontSize=6.5, fillColor=MUT, textAnchor="end"))
    thr = t["threshold_ft"]
    prev = 0
    for p in P:
        if p.get("terrain_ft") is not None and p["dist_nm"] > prev:
            hi = p["terrain_ft"] > thr
            d.add(Rect(X(prev), Y(0), max(X(p["dist_nm"]) - X(prev), 0.5), Y(p["terrain_ft"]) - Y(0),
                       fillColor=colors.HexColor("#f1b9b2" if hi else "#c9d0d8"), strokeColor=colors.HexColor("#b42318" if hi else "#8a96a3"), strokeWidth=0.25))
        prev = p["dist_nm"]
    d.add(Line(L, Y(thr), w - R, Y(thr), strokeColor=colors.HexColor("#b7791f"), strokeWidth=0.8, strokeDashArray=[3, 2]))
    d.add(String(L + 2, Y(thr) + 2, f"{thr:,} ft".replace(",", " "), fontName="Helvetica", fontSize=6.5, fillColor=colors.HexColor("#b7791f")))
    pts = []
    for p in P:
        if p.get("fl"):
            pts += [X(p["dist_nm"]), Y(p["fl"] * 100)]
    if len(pts) >= 4:
        d.add(PolyLine(pts, strokeColor=colors.HexColor("#1f5fa8"), strokeWidth=1.1))
    for p in P:
        if p.get("edto"):
            d.add(Line(X(p["dist_nm"]), B, X(p["dist_nm"]), B + 6, strokeColor=colors.HexColor("#2f855a"), strokeWidth=0.8))
    lastx = -99
    lastf = None
    for p in P:
        if p.get("fir") and p["fir"] != lastf:
            x = X(p["dist_nm"])
            d.add(Line(x, B, x, h - T, strokeColor=colors.HexColor("#c4ccd6"), strokeWidth=0.3, strokeDashArray=[1, 2]))
            if x - lastx > 24:
                d.add(String(x + 1, h - T - 7, p["fir"], fontName="Helvetica", fontSize=6, fillColor=MUT))
                lastx = x
            lastf = p["fir"]
    _axis_elapsed(d, P, ctx.tk, X, h - T)
    return d


def turb_chart(ctx: Ctx, w=174 * mm, h=46 * mm) -> Drawing:
    t = ctx.rep["turbulence"]
    P = [p for p in t["profile"] if p.get("dist_nm") is not None]
    L, R, B, T = 18, 6, 16, 16
    d = Drawing(w, h)
    xmax = max(p["dist_nm"] for p in P) or 1
    ymax = 9
    X = lambda v: L + v / xmax * (w - L - R)
    Y = lambda v: B + v / ymax * (h - B - T)
    for v in range(0, ymax + 1):
        d.add(Line(L, Y(v), w - R, Y(v), strokeColor=LINE, strokeWidth=0.3))
        d.add(String(L - 3, Y(v) - 2, str(v), fontName="Helvetica", fontSize=6.5, fillColor=MUT, textAnchor="end"))
    for dist in range(0, int(xmax) + 1, 1000):
        d.add(String(X(dist), B - 9, str(dist), fontName="Helvetica", fontSize=6.5, fillColor=MUT, textAnchor="middle"))
    d.add(String(w - R, 1, "distance, NM", fontName="Helvetica", fontSize=6.5, fillColor=MUT, textAnchor="end"))
    prev = 0
    for p in P:
        if p.get("ws") is not None and p["dist_nm"] > prev:
            d.add(Rect(X(prev), Y(0), max(X(p["dist_nm"]) - X(prev) - 0.2, 0.5), max(Y(p["ws"]) - Y(0), 0.3),
                       fillColor=colors.HexColor(SEV.get(p.get("sev") or "NONE", "#a0aec0")), strokeColor=None, strokeWidth=0))
        prev = p["dist_nm"]
    pol = t["policy"]
    for v, c in ((pol["turb_moderate_ws"], "#d9480f"), (pol["turb_severe_ws"], "#b42318")):
        d.add(Line(L, Y(v), w - R, Y(v), strokeColor=colors.HexColor(c), strokeWidth=0.7, strokeDashArray=[3, 2]))
    _axis_elapsed(d, P, ctx.tk, X, h - T)
    return d


# ----------------------------------------------------------------------------- sections
def _sec_summary(ctx: Ctx, S, out):
    r = ctx.rep
    f = r["flight"]
    c = r["counts"]
    n = r.get("notam") or {}
    ad = {k: sum(1 for d in r.get("suitability", []) if d.get("adequacy") == k) for k in ("NOT_SUITABLE", "MARGINAL", "SUITABLE", "INFO")}
    tb = r.get("turbulence") or {}
    tr = r.get("terrain") or {}
    out.append(Paragraph(clean(f"{f.get('flight') or ''} {f['from']} - {f['to']}  |  Briefing guide"), S["h1"]))
    out.append(Paragraph(clean(f"Take-off {f['takeoff_utc'][11:16]}Z on {f['takeoff_utc'][:10]} = T+0:00 ({f.get('takeoff_source')}). "
                               f"ETD {f.get('etd_utc')}Z. Destination alternate {f.get('dest_alternate') or '-'}. EDTO rule time {f.get('edto_rule_min') or '-'} min. "
                               "Every UTC time in this guide is followed by the elapsed time from take-off in brackets."), S["s"]))
    out.append(Spacer(1, 5))
    nc = n.get("counts", {}) if n and not n.get("error") else {}
    rows = [
        ["Alternates (weather + NOTAM)", _pill(S, "NOT_SUITABLE" if ad["NOT_SUITABLE"] else "MARGINAL" if ad["MARGINAL"] else "SUITABLE"),
         f"{len(r.get('suitability', []))} airports from content.airports: {ad['NOT_SUITABLE']} not suitable, {ad['MARGINAL']} marginal, {ad['SUITABLE']} suitable"],
        ["NOTAM", _pill(S, "CRITICAL" if nc.get("CRITICAL") else "HIGH" if nc.get("HIGH") else "MEDIUM" if nc.get("MEDIUM") else "LOW") if nc else "-",
         (f"{nc.get('CRITICAL', 0)} critical, {nc.get('HIGH', 0)} high, {nc.get('MEDIUM', 0)} medium, {nc.get('LOW', 0)} low ({n['bulletin']['n_items']} items read)") if nc else "No NOTAM bulletin analysed"],
        ["Turbulence", _pill(S, tb.get("summary", {}).get("worst", "NONE")) if tb and not tb.get("error") else "-",
         (f"{tb['summary']['n_segments']} moderate-or-worse area(s), {tb['summary']['min_flagged']} min flagged, highest WS index {tb['summary']['max_ws']}, "
          f"{tb['summary']['n_sigmet_on_route']} SIGMET on route") if tb and not tb.get("error") else "No waypoint data"],
        ["Terrain > %s ft" % (f"{tr['threshold_ft']:,}".replace(",", " ") if tr and not tr.get("error") else "10 000"),
         _pill(S, "MEDIUM" if tr and not tr.get("error") and tr["summary"]["n_segments"] else "LOW") if tr and not tr.get("error") else "-",
         (f"{tr['summary']['n_segments']} segment(s), {tr['summary']['nm_above']} NM of {tr['summary']['route_nm']} NM; highest est. {tr['summary']['max_terrain_ft']:,} ft near {tr['summary']['max_at']} at {ctx.t(tr['summary']['max_time'])}".replace(",", " ")) if tr and not tr.get("error") else "No waypoint data"],
    ]
    t = Table([[Paragraph(f"<b>{clean(a)}</b>", S["p"]), b, Paragraph(clean(c_), S["c"])] for a, b, c_ in rows], colWidths=[34 * mm, 26 * mm, 114 * mm])
    t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LINEBELOW", (0, 0), (-1, -1), 0.4, LINE), ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]))
    out.append(t)

    out.append(Paragraph("Read first", S["h3"]))
    items = []
    seen = set()
    for x in r["findings"]:
        key = (x["icao"], x["severity"], x["from"], x["to"], tuple(x.get("causes") or []))
        if key in seen:
            continue
        seen.add(key)
        if x["severity"] in ("NOT_SUITABLE", "MARGINAL"):
            items.append((0 if x["severity"] == "NOT_SUITABLE" else 3, x["severity"], f"WX {x['icao']} ({x['role']}): {x['severity'].replace('_', ' ').lower()} {ctx.t(x['from'], True)} to {ctx.t(x['to'], True)} - {'; '.join(x.get('causes') or [])}"))
    for x in (n.get("findings") or []) if n and not n.get("error") else []:
        if x["severity"] in ("CRITICAL", "HIGH"):
            items.append((1 if x["severity"] == "CRITICAL" else 2, x["severity"], f"NOTAM {x['icao']} {x['id']} ({', '.join(x.get('roles') or [])}): {x['summary']} - {x.get('why', '')}"))
    for g in (tb.get("segments") or []) if tb and not tb.get("error") else []:
        if g["severity"] == "SEVERE":
            items.append((1, "SEVERE", f"TURB severe {g['entry']} to {g['exit']}: {ctx.t(g['entry_time'], True)} to {ctx.t(g['exit_time'], True)}"))
    for w in r.get("warnings", []):
        items.append((4, "MEDIUM", "Check: " + w))
    items.sort(key=lambda x: x[0])
    if not items:
        out.append(Paragraph("Nothing at critical / high level.", S["p"]))
    for _, lv, txt in items[:14]:
        out.append(Table([[_pill(S, lv, lv.replace("_", " ")), Paragraph(clean(txt), S["c"])]], colWidths=[24 * mm, 150 * mm],
                         style=TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("TOPPADDING", (0, 0), (-1, -1), 1.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 1.5)])))
    if len(items) > 14:
        out.append(Paragraph(f"... and {len(items) - 14} more in the sections below.", S["s"]))


def _sec_weather(ctx: Ctx, S, out):
    r = ctx.rep
    out.append(Spacer(1, 10))
    out.append(Paragraph("1. Weather: EDTO and standard alternates", S["h2"]))
    out.append(Paragraph("Window = arrival at the alternate (take-off + ETP elapsed time + diversion time, content.etps) to +60 min. A diversion longer than 60 min makes the pair "
                         "EDTO alternates (SPA.ETOPS.115 planning minima); shorter ones are adequate alternates. At an ETP either alternate may be used; the point is covered while one is suitable.", S["s"]))
    rows = []
    for e in r["edto"]["rows"]:
        pts = e.get("etp_all") or []
        sc = "\n".join(f"{x['name']} {ctx.t(x['etp_utc'])}" for x in pts)
        dv = " / ".join(f"{x['divert_min']}" for x in pts) + " min"
        alts = "\n".join(f"{x['icao']} {x['role']}: {x['status'].replace('_', ' ')}" for x in e["alts_wx"])
        rows.append([e["name"] + (" EDTO" if e["kind"] == "EDTO" else ""), sc, dv, ctx.win(e["window"]), alts, _pill(S, e["status"])])
    out.append(_tbl(S, ["Point", "ETP time", "Diversion", "Window needed", "Alternates", "Status"], rows,
                    [18 * mm, 37 * mm, 17 * mm, 46 * mm, 34 * mm, 22 * mm]))

    out.append(Paragraph("Weather below minima / marginal", S["h3"]))
    fs, seen = [], set()
    for x in r["findings"]:                      # one ETP window can be reported for two ETP rows
        key = (x["icao"], x["role"], x["severity"], x["from"], x["to"], tuple(x.get("causes") or []))
        if key not in seen:
            seen.add(key)
            fs.append(x)
    if not fs:
        out.append(Paragraph("No unsuitable or marginal windows found.", S["p"]))
    for x in fs:
        req = x.get("required") or {}
        txt = (f"<b>{clean(x['icao'])}</b> {clean(x['role'])} | {clean(x['where'])} | {clean(ctx.t(x['from'], True))} to {clean(ctx.t(x['to'], True))}<br/>"
               f"Forecast {'no ceiling' if x.get('ceiling_ft') is None else 'ceiling ' + str(x['ceiling_ft']) + ' ft'}, vis {x.get('vis_m', '-')} m; "
               f"planning minimum {req.get('ceiling_ft', '-')} ft / {req.get('vis_m', '-')} m<br/>{clean('; '.join(x.get('causes') or []))}")
        out.append(Table([[_pill(S, x["severity"]), Paragraph(txt, S["c"])]], colWidths=[24 * mm, 150 * mm],
                         style=TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LINEBELOW", (0, 0), (-1, -1), 0.25, LINE), ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2)])))

    out.append(Paragraph("Alternate adequacy: weather and NOTAM, by period", S["h3"]))
    at = r.get("airports_times", {})
    out.append(Paragraph(clean("Only the airports in content.airports are analysed. ETP / SETP pairs: take-off + ETP elapsed time + diversion time "
                               "(content.etps) to +60 min. Departure: ETD + 60 min; destination and destination alternates: time (content.airports) +/- 60 min."), S["s"]))
    rows = []
    for d in r.get("suitability", []):
        segs = "\n".join(f"{g['etp'] or g['role']}: {ctx.win(g['window'])} {g['status'].replace('_', ' ')}"
                          + (f" (ETP {ctx.tp(g['etp_list']['etp_utc'])[1:]} + {g['etp_list']['divert_min']} min)" if g.get("etp_list") else "") for g in d["segments"])
        nt = d.get("notam") or {}
        nots = "no NOTAM file" if not nt.get("checked") else "\n".join(f"{i['severity']} {i['id']} {i['category']}" for i in nt["items"][:4]) or "nothing medium or higher"
        if nt.get("checked") and len(nt["items"]) > 4:
            nots += f"\n+{len(nt['items']) - 4} more"
        rows.append([d["icao"], ", ".join(d["roles"]), segs, nots, _pill(S, d["adequacy"])])
    out.append(_tbl(S, ["Airport", "Role(s)", "Periods (UTC, T+) and weather", "NOTAM (medium+)", "Adequacy"], rows, [14 * mm, 24 * mm, 70 * mm, 44 * mm, 22 * mm]))
    if r.get("sigmets"):
        out.append(Paragraph("SIGMET in the weather bundle", S["h3"]))
        for sg in r["sigmets"]:
            out.append(Paragraph(clean(sg), S["s"]))


def _sec_notam(ctx: Ctx, S, out):
    n = ctx.rep.get("notam")
    out.append(PageBreak())
    out.append(Paragraph("2. NOTAM risks", S["h2"]))
    if not n or n.get("error"):
        out.append(Paragraph(clean(n["error"] if n else "No NOTAM bulletin was analysed."), S["p"]))
        return
    b, c = n["bulletin"], n["counts"]
    out.append(Paragraph(clean(f"Bulletin {b.get('flight') or ''}, valid {b['valid_from']} - {b['valid_to']}; {b['n_items']} items; aircraft {b.get('aircraft') or '-'}. "
                               f"Critical {c.get('CRITICAL', 0)}, high {c.get('HIGH', 0)}, medium {c.get('MEDIUM', 0)}, low {c.get('LOW', 0)}. "
                               "Items are judged against the time window of each role the aerodrome has."), S["s"]))

    def line(it, icao=None):
        def near(z):
            if not z or not ctx.tk or abs((_z(z) - ctx.tk).total_seconds()) > 36 * 3600:
                return z[5:16] if z else ""
            return f"{z[5:16]} ({ctx.tp(z)})"
        w = f"{near(it['valid_from'])} -> {near(it['valid_to']) if it.get('valid_to') else it['valid_type']}"
        if it.get("schedule"):
            w += f" ({it['schedule']})"
        return [_pill(S, it["severity"]), f"{icao or ''} {it['id']}", ", ".join(it.get("active_roles") or []), it.get("category", ""),
                (it.get("summary") or "")[:230], w]

    rows = []
    for a in n["airports"]:
        if not a.get("planned"):
            continue                       # only the aerodromes of content.airports
        for it in a["active"]:
            if it["severity"] in ("CRITICAL", "HIGH", "MEDIUM"):
                rows.append((a["icao"], it))
    for ar in n["areas"]:
        if ar.get("on_route"):
            for it in ar["items"]:
                if it["severity"] in ("CRITICAL", "HIGH", "MEDIUM"):
                    rows.append((ar["code"], it))
    order = {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2}
    rows.sort(key=lambda x: (order[x[1]["severity"]], x[0]))
    out.append(Paragraph("Items that matter (critical, high, medium; in force in the relevant window)", S["h3"]))
    if not rows:
        out.append(Paragraph("None.", S["p"]))
    else:
        data = []
        for icao, it in rows[:60]:
            ln = line(it, icao)
            data.append(ln)
        out.append(_tbl(S, ["Sev", "Where / ID", "Role", "Category", "Summary", "Validity (UTC)"], data,
                        [15 * mm, 24 * mm, 20 * mm, 22 * mm, 58 * mm, 35 * mm]))
        if len(rows) > 60:
            out.append(Paragraph(f"... {len(rows) - 60} more medium items in the NOTAM tab.", S["s"]))

    out.append(Paragraph("Aerodromes of content.airports", S["h3"]))
    data = []
    for a in n["airports"]:
        if not a.get("roles") or not a.get("planned"):
            continue
        roles = "\n".join(f"{r_['role']} {('rwy ' + r_['runway']) if r_.get('runway') else ''} {ctx.win(r_['window'])}" for r_ in a["roles"])
        k = a["counts"]
        data.append([f"{a['icao']} {a.get('iata') or ''}", roles, _pill(S, a["worst"]), f"{k.get('CRITICAL', 0)}/{k.get('HIGH', 0)}/{k.get('MEDIUM', 0)}/{k.get('LOW', 0)}"])
    out.append(_tbl(S, ["Airport", "Role, runway, window", "Worst", "C/H/M/L"], data, [26 * mm, 110 * mm, 20 * mm, 18 * mm]))

    areas = [a for a in n["areas"] if a.get("on_route") and a["worst"] not in ("INFO",)]
    if areas:
        out.append(Paragraph("FIRs on the route (time the aircraft is inside)", S["h3"]))
        data = [[f"{a['code']} {a['name']}", ctx.win(a["window"]) if a.get("window") else "-", _pill(S, a["worst"]), str(len([i for i in a["items"] if i["severity"] in ("CRITICAL", "HIGH", "MEDIUM")]))] for a in areas]
        out.append(_tbl(S, ["FIR", "Aircraft in FIR", "Worst", "C/H/M items"], data, [60 * mm, 80 * mm, 20 * mm, 14 * mm]))


def _sec_turb(ctx: Ctx, S, out):
    t = ctx.rep.get("turbulence")
    out.append(PageBreak())
    out.append(Paragraph("3. Turbulence", S["h2"]))
    if not t or t.get("error"):
        out.append(Paragraph(clean(t["error"] if t else "No waypoint data."), S["p"]))
        return
    pol = t["policy"]
    out.append(Paragraph(clean(f"Wind-shear index (ws) per leg: moderate >= {pol['turb_moderate_ws']}, severe >= {pol['turb_severe_ws']}. Highest index on route {t['summary']['max_ws']}; "
                               f"{t['nm']['MODERATE']} NM moderate, {t['nm']['SEVERE']} NM severe, {t['nm']['LIGHT']} NM light (2-3)."), S["s"]))
    out.append(Spacer(1, 6))
    out.append(turb_chart(ctx))
    out.append(Paragraph("Bars: red severe, orange moderate, blue light, grey none. Blue labels on top = elapsed time from take-off.", S["s"]))
    out.append(Paragraph("Areas of moderate or worse turbulence", S["h3"]))
    if not t["segments"]:
        out.append(Paragraph("No leg reaches the moderate threshold.", S["p"]))
    else:
        data = [[str(g["n"]), _pill(S, g["severity"]), f"{g['entry']}\n{ctx.t(g['entry_time'], True)}", f"{g['exit']}\n{ctx.t(g['exit_time'], True)}",
                 f"{g['dist_nm']} NM\n{g['duration_min']} min", str(g["max_ws"]),
                 f"FL{g['fl_min']}" if g["fl_min"] == g["fl_max"] else f"FL{g['fl_min']}-{g['fl_max']}", ", ".join(g["firs"])] for g in t["segments"]]
        out.append(_tbl(S, ["#", "Severity", "Entry (waypoint, UTC, T+)", "Exit (waypoint, UTC, T+)", "Length", "Peak WS", "FL", "FIR"], data,
                        [6 * mm, 20 * mm, 40 * mm, 40 * mm, 16 * mm, 11 * mm, 20 * mm, 21 * mm]))
    if t["sigmets"]:
        out.append(Paragraph("SIGMET check (position and time against the route)", S["h3"]))
        data = []
        for g in t["sigmets"]:
            v = f"{ctx.t(g['valid'][0], True)} -> {ctx.t(g['valid'][1], True)}" if g.get("valid") else "-"
            data.append([_pill(S, "HIGH" if g["status"] == "ON_ROUTE" else "MEDIUM" if g["status"] == "NOT_CHECKED" else "LOW", g["status"].replace("_", " ")),
                         f"{g.get('fir') or ''} {g.get('no') or ''}", v, f"FL{g['top_fl']}" if g.get("top_fl") else "-", g["why"]])
        out.append(_tbl(S, ["Result", "FIR / no.", "Valid", "Tops", "Why"], data, [22 * mm, 22 * mm, 56 * mm, 14 * mm, 60 * mm]))


def _sec_terrain(ctx: Ctx, S, out):
    t = ctx.rep.get("terrain")
    out.append(PageBreak())
    out.append(Paragraph("4. Terrain above %s ft" % ("10 000" if not t or t.get("error") else f"{t['threshold_ft']:,}".replace(",", " ")), S["h2"]))
    if not t or t.get("error"):
        out.append(Paragraph(clean(t["error"] if t else "No waypoint data."), S["p"]))
        return
    s = t["summary"]
    out.append(Paragraph(clean(f"Estimated terrain = leg MORA minus the obstacle margin (an upper bound, not measured). {s['n_segments']} segment(s) above the threshold, "
                               f"{s['nm_above']} NM of {s['route_nm']} NM. Highest: {s['max_terrain_ft']:,} ft on {s['max_at']} ({s.get('max_fir') or '-'}) at {ctx.t(s['max_time'])}.".replace(",", " ")), S["s"]))
    out.append(Spacer(1, 6))
    out.append(terrain_chart(ctx))
    out.append(Paragraph("Red = estimated terrain above threshold, grey = below; blue line = planned flight level; green ticks = SETP / ETP / entry / exit; dotted = FIR boundary; blue labels on top = elapsed time from take-off.", S["s"]))
    out.append(Paragraph("Segments above the threshold", S["h3"]))
    k = lambda n: f"{n:,}".replace(",", " ")
    data = []
    for g in t["segments"]:
        data.append([f"{g['entry']} - {g['exit']}", f"{ctx.t(g['entry_time'], True)}\n{ctx.t(g['exit_time'], True)}", f"{g['dist_nm']} NM\n{g['duration_min']} min",
                     f"{k(g['max_terrain_ft'])} ft\nMORA {k(g['max_mora_ft'])}", g["max_at_leg"], f"{k(g['min_clearance_ft'])} ft", ", ".join(g["firs"])])
    out.append(_tbl(S, ["Entry - exit", "UTC (T+)", "Length", "Highest est. / MORA", "Highest leg", "Min clearance at cruise", "FIR"], data,
                    [30 * mm, 38 * mm, 22 * mm, 30 * mm, 24 * mm, 18 * mm, 12 * mm]))
    out.append(Paragraph("Time and distance by band", S["h3"]))
    out.append(_tbl(S, ["Band", "Legs", "Distance"], [[b["label"], str(b["legs"]), f"{b['nm']} NM"] for b in t["bands"]], [50 * mm, 30 * mm, 40 * mm]))
    out.append(Paragraph("Terrain at SETP / ETP / entry / exit points", S["h3"]))
    data = [[p["wpt"], ctx.t(p["time"], True), str(p.get("fir") or "-"), f"FL{p['fl']}" if p.get("fl") else "-",
             ("%s ft" % f"{p['mora_ft']:,}".replace(",", " ")) if p.get("mora_ft") else "-",
             ("%s ft" % f"{p['terrain_ft']:,}".replace(",", " ")) if p.get("terrain_ft") is not None else "-", "ABOVE" if p.get("above") else ""] for p in t["edto_points"]]
    out.append(_tbl(S, ["Point", "Time (T+)", "FIR", "FL", "MORA", "Est. terrain", ""], data, [24 * mm, 46 * mm, 20 * mm, 18 * mm, 24 * mm, 26 * mm, 16 * mm]))


def _sec_assume(ctx: Ctx, S, out):
    r = ctx.rep
    out.append(PageBreak())
    out.append(Paragraph("Assumptions and limits", S["h2"]))
    a = r["assumptions"]
    blocks = [("Weather", (a.get("unverified_rules") or []) + ([f"Planning minima still on placeholder values: {', '.join(a['minima_placeholder_airports'])}"] if a.get("minima_placeholder_airports") else [])),
              ("Alternate times", [
                  "Airports come from content.airports; ETP / SETP periods from content.etps (elapsed + diversion time); departure, "
                  f"destination and destination alternates from content.airports (literal UTC; take-off is {r.get('airports_times', {}).get('etd_offset_min', 0)} min after the ETD the list is based on). "
                  "Runway and approach type are not in the content file: planning minima come from the minima policy (unknown approach treated as the policy setting).",
                  *[f"Date corrected: {x['icao']} {x['listed']} -> {x['used']} ({x['why']})" for x in r.get("airports_times", {}).get("fixed", [])],
                  *[f"Ignored: {x['icao']} {x['time']} ({x['why']})" for x in r.get("airports_times", {}).get("ignored", [])]]),
              ("NOTAM", (r.get("notam") or {}).get("assumptions", []) if r.get("notam") and not r["notam"].get("error") else []),
              ("Turbulence", (r.get("turbulence") or {}).get("assumptions", []) if r.get("turbulence") and not r["turbulence"].get("error") else []),
              ("Terrain", (r.get("terrain") or {}).get("assumptions", []) if r.get("terrain") and not r["terrain"].get("error") else [])]
    for title, items in blocks:
        if not items:
            continue
        out.append(Paragraph(title, S["h3"]))
        for it in items:
            out.append(Paragraph("- " + clean(it), S["c"]))
    out.append(Spacer(1, 8))
    out.append(Paragraph("This guide is a planning aid generated from the supplied flight-plan content, weather and NOTAM files. It does not replace the OFP, the operations manual or "
                         "the commander's judgement; check against current data before departure.", S["s"]))


def build_briefing(rep: dict) -> bytes:
    ctx = Ctx(rep)
    S = _styles()
    buf = io.BytesIO()
    f = rep["flight"]

    def footer(canv, doc):
        canv.saveState()
        canv.setFont("Helvetica", 7)
        canv.setFillColor(MUT)
        canv.drawString(18 * mm, 9 * mm, clean(f"{f.get('flight') or ''} {f['from']}-{f['to']} briefing guide | take-off {f['takeoff_utc'][11:16]}Z = T+0:00").replace("&amp;", "&"))
        canv.drawRightString(A4[0] - 18 * mm, 9 * mm, f"page {doc.page}")
        canv.restoreState()

    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=14 * mm, bottomMargin=16 * mm,
                            title=f"{f.get('flight') or ''} {f['from']}-{f['to']} briefing guide", author="Flight analysis assistant")
    out: list = []
    _sec_summary(ctx, S, out)
    _sec_weather(ctx, S, out)
    _sec_notam(ctx, S, out)
    _sec_turb(ctx, S, out)
    _sec_terrain(ctx, S, out)
    _sec_assume(ctx, S, out)
    doc.build(out, onFirstPage=footer, onLaterPages=footer)
    return buf.getvalue()
