"""Colour-mark the parts of the LIDO WX and NOTAM PDFs that the analysis used, and write new PDFs.

No PDF-editing engine needed: pdfplumber finds the text positions, reportlab draws translucent boxes on an overlay page,
pypdf merges the overlay onto the original page and prepends a legend/index page. The original files are never changed.
"""
from __future__ import annotations

import io
import re
from datetime import datetime
from collections import Counter

import pdfplumber
from pypdf import PdfReader, PdfWriter
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

import notam as NT
import parse_wx as W

SEV_RGB = {"CRITICAL": (0.90, 0.10, 0.10, 0.50), "HIGH": (1.00, 0.50, 0.00, 0.50), "MEDIUM": (1.00, 0.90, 0.10, 0.55),
           "LOW": (0.45, 0.70, 1.00, 0.30), "INFO": (0.60, 0.60, 0.60, 0.22)}
WX_RGB = {"NOT_SUITABLE": (0.90, 0.10, 0.10, 0.20), "MARGINAL": (1.00, 0.75, 0.10, 0.22), "SUITABLE": (0.20, 0.70, 0.30, 0.18),
          "NO_FORECAST": (0.60, 0.60, 0.60, 0.22), "INFO": (0.60, 0.60, 0.60, 0.15)}
CAUSE_RGB = {"BELOW": (0.90, 0.10, 0.10, 0.55), "TEMPO": (1.00, 0.60, 0.00, 0.55), "PROB30": (1.00, 0.90, 0.10, 0.60)}
METAR_RGB = (0.30, 0.60, 1.00, 0.28)
SIGMET_RGB = (0.60, 0.25, 0.85, 0.35)
WORST = ["NOT_SUITABLE", "MARGINAL", "NO_FORECAST", "SUITABLE", "INFO"]


# ----------------------------------------------------------------------------- reading positions
def _norm(t: str) -> str:
    return t.strip().rstrip("=").upper()


def read_layout(pdf_bytes: bytes) -> dict:
    """Characters in content-stream order (the same order a text extractor reads, so it matches the analysed text) and text lines.
    All boxes are in PDF user space (y up), so cropped / offset pages are handled."""
    pages, chars, lines = [], [], []
    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        for pi, pg in enumerate(pdf.pages):
            mb = [float(v) for v in pg.mediabox]
            pages.append({"w": float(pg.width), "h": float(pg.height), "rot": int(pg.rotation or 0), "mb": mb})
            for ch in pg.chars:
                if ch["text"].strip():
                    chars.append({"p": pi, "x0": ch["x0"], "x1": ch["x1"], "y0": ch["y0"], "y1": ch["y1"], "text": ch["text"]})
            for ln in pg.extract_text_lines(return_chars=True):
                cs = [c for c in ln["chars"] if c["text"].strip()] or ln["chars"]
                lines.append({"p": pi, "x0": min(c["x0"] for c in cs), "x1": max(c["x1"] for c in cs),
                              "y0": min(c["y0"] for c in cs), "y1": max(c["y1"] for c in cs), "text": ln["text"]})
    return {"pages": pages, "chars": chars, "lines": lines}


def boilerplate(lay: dict) -> set[str]:
    """Lines repeated on many pages (page headers / footers) - never part of a NOTAM."""
    n = len(lay["pages"])
    c = Counter()
    for pi in range(n):
        seen = {re.sub(r"\d+", "#", ln["text"].strip()) for ln in lay["lines"] if ln["p"] == pi}
        c.update(seen)
    return {t for t, k in c.items() if n >= 3 and k >= max(3, 0.5 * n) and len(t) > 3}


# ----------------------------------------------------------------------------- drawing
class Marks:
    def __init__(self):
        self.rects: dict[int, list] = {}
        self.index: list[dict] = []

    def add(self, page, x0, y0, x1, y1, rgba, pad=1.0):
        self.rects.setdefault(page, []).append((x0 - pad, y0 - 0.6, x1 + pad, y1 + 0.6, rgba))

    def add_chars(self, chars: list[dict], rgba):
        """Boxes over characters; consecutive characters on one line become one box."""
        run = None
        for c in chars:
            if run and run["p"] == c["p"] and abs(run["y0"] - c["y0"]) < 2.5 and -4 < c["x0"] - run["x1"] < 20:
                run["x1"] = max(run["x1"], c["x1"]); run["y0"] = min(run["y0"], c["y0"]); run["y1"] = max(run["y1"], c["y1"])
            else:
                if run:
                    self.add(run["p"], run["x0"], run["y0"], run["x1"], run["y1"], rgba)
                run = dict(c)
        if run:
            self.add(run["p"], run["x0"], run["y0"], run["x1"], run["y1"], rgba)

    def add_lines(self, lines: list[dict], rgba):
        for ln in lines:
            self.add(ln["p"], ln["x0"], ln["y0"], ln["x1"], ln["y1"], rgba)


def _legend_pdf(title: str, subtitle: str, legend: list[tuple[str, tuple]], summary: list[str], table: list[list[str]], heads: list[str]) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    W_, H_ = A4
    y = H_ - 48

    def newpage():
        nonlocal y
        c.showPage(); y = H_ - 48
    c.setFont("Helvetica-Bold", 16); c.drawString(40, y, title); y -= 18
    c.setFont("Helvetica", 9); c.setFillGray(0.35); c.drawString(40, y, subtitle); c.setFillGray(0); y -= 22
    c.setFont("Helvetica-Bold", 10); c.drawString(40, y, "Colour key"); y -= 14
    c.setFont("Helvetica", 9)
    for name, rgba in legend:
        c.setFillColorRGB(*rgba[:3], alpha=min(1.0, rgba[3] + 0.25)); c.rect(40, y - 2, 28, 10, stroke=0, fill=1)
        c.setFillGray(0); c.drawString(76, y, name); y -= 13
    y -= 6
    import textwrap
    for s_ in summary:
        for k, part in enumerate(textwrap.wrap(s_, 108) or [""]):
            if y < 50:
                newpage(); c.setFont("Helvetica", 9)
            c.drawString(40 + (10 if k else 0), y, part); y -= 11.5
    y -= 8
    widths = [56, 40, 110, 150, 56, 120] if len(heads) == 6 else [60, 62, 150, 60, 200]
    cols = [40 + sum(widths[:i]) for i in range(len(heads))]
    c.setFont("Helvetica-Bold", 8.5)
    for x, h in zip(cols, heads):
        c.drawString(x, y, h)
    y -= 11
    c.setFont("Helvetica", 8)
    for row in table:
        if y < 50:
            newpage(); c.setFont("Helvetica", 8)
        for x, cell in zip(cols, row):
            c.drawString(x, y, str(cell)[:60 if x == cols[-1] else (38 if len(heads) == 6 and x == cols[3] else 28)])
        y -= 10.5
    c.showPage(); c.save()
    return buf.getvalue()


def render(pdf_bytes: bytes, marks: Marks, lay: dict, legend_bytes: bytes | None) -> bytes:
    src = PdfReader(io.BytesIO(pdf_bytes))
    out = PdfWriter()
    n_legend = 0
    if legend_bytes:
        lr = PdfReader(io.BytesIO(legend_bytes))
        for pg in lr.pages:
            out.add_page(pg)
        n_legend = len(lr.pages)
    for pi, page in enumerate(src.pages):
        wpage = out.add_page(page)                 # attach to the writer FIRST (pypdf >= 6/7 no longer merges into detached pages)
        rects = marks.rects.get(pi)
        if rects:
            mb = lay["pages"][pi]["mb"]
            ov = io.BytesIO()
            c = canvas.Canvas(ov, pagesize=(max(mb[2], 10), max(mb[3], 10)))
            for x0, y0, x1, y1, (r, g, b, a) in rects:
                c.setFillColorRGB(r, g, b, alpha=a)
                c.rect(x0, y0, x1 - x0, y1 - y0, stroke=0, fill=1)
            c.showPage(); c.save()
            ov.seek(0)
            wpage.merge_page(PdfReader(ov).pages[0])
    buf = io.BytesIO()
    out.write(buf)
    return buf.getvalue(), n_legend


# ----------------------------------------------------------------------------- NOTAM
def mark_notam(pdf_bytes: bytes, notam_text: str, report: dict) -> dict:
    """report = rep['notam'] from notam.analyze_notam. Returns {'pdf': bytes, 'stats': {...}, 'warnings': [...]}."""
    bulletin = NT.parse_bulletin(notam_text)
    lay = read_layout(pdf_bytes)
    warn = []
    if any(p["rot"] for p in lay["pages"]):
        warn.append("Some pages are rotated - positions may be off.")
    bp = boilerplate(lay)
    lines = [ln for ln in lay["lines"] if re.sub(r"\d+", "#", ln["text"].strip()) not in bp]
    hdr = re.compile(r"^(\S+/\d{2})\s+VALID:")
    heads = [i for i, ln in enumerate(lines) if hdr.match(ln["text"].strip())]
    items = bulletin["items"]
    if len(heads) != len(items):
        warn.append(f"The PDF shows {len(heads)} NOTAM headers but the text parser found {len(items)}; matching by ID.")
    # severity per (place, id)
    sev = {}
    for a in report["airports"]:
        for r in a["active"]:
            sev[(a["icao"], r["id"])] = (r["severity"], r["category"], True, a["planned"])
        for r in a["inactive"]:
            sev[(a["icao"], r["id"])] = ("INFO", r["category"], False, a["planned"])
    for a in report["areas"]:
        for r in a["items"]:
            sev[(a["code"], r["id"])] = (r["severity"], r["category"], r["active"], a["on_route"])
    by_id: dict[str, list[int]] = {}
    for hi in heads:
        by_id.setdefault(hdr.match(lines[hi]["text"].strip())[1], []).append(hi)
    used: dict[str, int] = {}
    marks = Marks()
    stats = Counter()
    brk = re.compile(r"^(={3,}|\+{3,}|-{5,})")
    page_of = lambda ln: ln["p"]
    for it in items:
        cand = by_id.get(it["id"], [])
        k = used.get(it["id"], 0)
        if k >= len(cand):
            stats["not_found"] += 1
            continue
        used[it["id"]] = k + 1
        hi = cand[k]
        end = hi + 1
        nxt = heads[heads.index(hi) + 1] if heads.index(hi) + 1 < len(heads) else len(lines)
        while end < nxt:
            t = lines[end]["text"].strip()
            if brk.match(t) or (end + 1 < len(lines) and brk.match(lines[end + 1]["text"].strip()) and lines[end + 1]["text"].strip().startswith("-----")):
                break
            end += 1
        sv, cat, active, rel = sev.get((it["place"], it["id"]), ("INFO", "", False, False))
        block = lines[hi:end]
        if active and sv != "INFO":
            marks.add_lines(block, SEV_RGB[sv]); stats[sv] += 1
        else:
            marks.add_lines(block[:1], SEV_RGB["INFO"]); stats["INFO/inactive"] += 1
        marks.index.append({"id": it["id"], "place": it["place"], "sev": sv if active else "INFO", "cat": cat, "page": lines[hi]["p"],
                            "active": active})
    legend = _legend_pdf(
        "NOTAM bulletin - marked for flight analysis", f'{report["bulletin"].get("flight") or ""}  valid {report["bulletin"]["valid_from"]} - {report["bulletin"]["valid_to"]}',
        [("CRITICAL - blocks planned use (closure, not available as alternate, route closure)", SEV_RGB["CRITICAL"]),
         ("HIGH - affects the planned runway/approach or the route", SEV_RGB["HIGH"]),
         ("MEDIUM - check / awareness", SEV_RGB["MEDIUM"]), ("LOW - minor ground / informational", SEV_RGB["LOW"]),
         ("Grey (header line only) - assessed, not in force in the relevant window, or no impact", SEV_RGB["INFO"])],
        [f"Items assessed: {len(items)}   critical {stats['CRITICAL']}  high {stats['HIGH']}  medium {stats['MEDIUM']}  low {stats['LOW']}  grey {stats['INFO/inactive']}",
         "Severity is rule-based triage. Read the original text for anything marked."] + [f"Warning: {w}" for w in warn],
        [], [])
    # index of MEDIUM+ items with the page they sit on (legend pages are added in front)
    top = [x for x in marks.index if x["active"] and x["sev"] in ("CRITICAL", "HIGH", "MEDIUM")]
    top.sort(key=lambda x: (-["INFO", "LOW", "MEDIUM", "HIGH", "CRITICAL"].index(x["sev"]), x["page"]))
    idx_pdf = None
    n_extra = 1
    legend_all = _merge_legend(legend, top)
    pdf, n_leg = render(pdf_bytes, marks, lay, legend_all)
    for x in top:
        x["page_out"] = x["page"] + 1 + n_leg
    return {"pdf": pdf, "stats": dict(stats), "warnings": warn, "pages": len(lay["pages"]), "marked_pages": len(marks.rects),
            "index": top}


def _merge_legend(first_page_pdf: bytes, rows: list[dict]) -> bytes:
    """Append an index table (as extra legend pages) to the legend."""
    # build the table pages separately and merge
    table = [[x["sev"], x["place"], x["id"], f'p.{x["page"] + 1}', x["cat"]] for x in rows]
    t = _legend_pdf("Items to read first (medium and above)", "page numbers refer to the original PDF pages (add the legend pages in front)", [], [], table,
                    ["Severity", "Place", "NOTAM", "Page", "Category"])
    w = PdfWriter()
    for b in (first_page_pdf, t):
        for pg in PdfReader(io.BytesIO(b)).pages:
            w.add_page(pg)
    buf = io.BytesIO(); w.write(buf)
    return buf.getvalue()


# ----------------------------------------------------------------------------- WX
def _stream(chars: list[dict]):
    """Whitespace-free upper-case text of the whole PDF in stream order, and the character behind every position."""
    S, owner = [], []
    for c in chars:
        for ch in c["text"]:
            S.append(ch.upper()); owner.append(c)
    return "".join(S), owner


def _locate(S: str, tokens: list[str], lookahead: int = 300):
    """Find a record (TAF / METAR / SIGMET) by its tokens. Tolerates page headers/footers and odd spacing in the PDF.
    Returns the (start, end) span of every token (None where a token was not found) or None."""
    toks = [t.strip().rstrip("=").upper() for t in tokens]
    toks = [t for t in toks if t]
    if not toks:
        return None
    key = "".join(toks[:min(4, len(toks))])
    best, at = None, S.find(key)
    while at >= 0:
        j, spans = at, []
        for t in toks:
            k = S.find(t, j, j + lookahead + len(t))
            if k < 0:
                spans.append(None)
            else:
                spans.append((k, k + len(t))); j = k + len(t)
        ok = sum(x is not None for x in spans) / len(toks)
        if ok >= 0.8 and (best is None or ok > best[0]):
            best = (ok, spans)
            if ok == 1.0:
                break
        at = S.find(key, at + 1)
    return best[1] if best else None


def _chars(owner, spans):
    return [owner[i] for sp in spans if sp for i in range(sp[0], sp[1])]


def _engine_plumber(pdf_bytes):
    return read_layout(pdf_bytes)["chars"]


def _engine_pdfium(pdf_bytes):
    import pypdfium2 as pdfium
    out = []
    doc = pdfium.PdfDocument(pdf_bytes)
    for pi in range(len(doc)):
        tp = doc[pi].get_textpage()
        for i in range(tp.count_chars()):
            t = tp.get_text_range(i, 1)
            if not t or not t.strip():
                continue
            l, b, r, tt = tp.get_charbox(i)
            out.append({"p": pi, "x0": l, "x1": r, "y0": b, "y1": tt, "text": t})
    return out


def _engine_pypdf(pdf_bytes):
    """Same text reader as the analysis uses; box widths are estimated (font size x 0.55 per character)."""
    out = []
    rd = PdfReader(io.BytesIO(pdf_bytes))
    for pi, pg in enumerate(rd.pages):
        def vis(text, cm, tm, fd, fs, pi=pi):
            if not text or not text.strip():
                return
            x = tm[4] * cm[0] + tm[5] * cm[2] + cm[4]
            y = tm[4] * cm[1] + tm[5] * cm[3] + cm[5]
            fs = float(fs or 8) * (abs(cm[0]) if cm[0] else 1) * (abs(tm[0]) if tm[0] else 1)
            for k, ch in enumerate(text):
                if ch.strip():
                    out.append({"p": pi, "x0": x + k * fs * 0.55, "x1": x + (k + 1) * fs * 0.55, "y0": y - 0.2 * fs, "y1": y + 0.8 * fs, "text": ch})
        pg.extract_text(visitor_text=vis)
    return out


def score_raw_sample(lay, pdf_bytes):
    """What the PDF text really looks like to each reader (first lines) - for diagnosing a layout I have not seen."""
    out = []
    try:
        out.append("pdfplumber lines: " + " | ".join(l["text"][:60] for l in lay["lines"][:4]))
    except Exception:
        pass
    try:
        out.append("pypdf text: " + (PdfReader(io.BytesIO(pdf_bytes)).pages[0].extract_text() or "")[:160].replace("\n", " | "))
    except Exception:
        pass
    try:
        import pypdfium2 as pdfium
        out.append("pdfium text: " + pdfium.PdfDocument(pdf_bytes)[0].get_textpage().get_text_range()[:160].replace("\r\n", " | "))
    except Exception:
        pass
    return out


def _sorted(chars):
    """Geometric reading order: top to bottom, then left to right (lines clustered by their mid-height)."""
    out = []
    for pi in sorted({c["p"] for c in chars}):
        cs = sorted((c for c in chars if c["p"] == pi), key=lambda c: -(c["y0"] + c["y1"]) / 2)
        line, ref = [], None
        for c in cs:
            mid = (c["y0"] + c["y1"]) / 2
            if ref is not None and abs(ref - mid) > 0.5 * max(c["y1"] - c["y0"], 5):
                out += sorted(line, key=lambda x: x["x0"]); line = []
            if not line:
                ref = mid
            line.append(c)
        out += sorted(line, key=lambda x: x["x0"])
    return out


def _run_wx(chars, wx_text, report, takeoff_ref, st, tafs, metars, sigmets):
    S, owner = _stream(chars)
    marks, stats, rows = Marks(), Counter(), []
    for icao, d in sorted(st.items()):
        taf = tafs.get(icao)
        found = False
        if taf and S:
            toks = taf.raw.split()
            spans = _locate(S, toks)
            if spans:
                found = True
                marks.add_chars(_chars(owner, spans), WX_RGB[d["status"]])
                for craw, lvl in d["causes"].items():
                    ct = craw.split()
                    for s0 in range(len(toks) - len(ct) + 1):
                        if toks[s0:s0 + len(ct)] == ct:
                            marks.add_chars(_chars(owner, spans[s0:s0 + len(ct)]), CAUSE_RGB[lvl])
                            stats["cause_" + lvl] += 1
                stats["taf"] += 1
        m = (metars.get(icao) or [None])[0]
        if m and S:
            mp = _locate(S, m["raw"].split())
            if mp:
                marks.add_chars(_chars(owner, mp), METAR_RGB); stats["metar"] += 1
        rows.append([d["status"], icao, ", ".join(sorted(d["roles"]))[:28], f'{len(d["causes"])} group(s)', "TAF found" if found else "TAF not found"])
    for sg in sigmets:
        sp = _locate(S, sg.split()) if S else None
        if sp:
            marks.add_chars(_chars(owner, sp), SIGMET_RGB); stats["sigmet"] += 1
    return marks, stats, rows, S


def _run_wx_lines(lines, st, tafs, metars, sigmets):
    """Fallback that works on whole text lines (as the NOTAM marker does): a record runs from its 'TAF ICAO' line to the line ending in '='."""
    N = [re.sub(r"\s+", "", ln["text"]).upper() for ln in lines]
    marks, stats, rows = Marks(), Counter(), []

    def record(key):
        for i, n in enumerate(N):
            if n.startswith(key):
                j = i
                while j < len(N) and not N[j].endswith("="):
                    if j > i and re.match(r"^(TAF|METAR|SPECI|SIGMET)[A-Z]{4}", N[j]):
                        j -= 1; break
                    j += 1
                return i, min(j, len(N) - 1)
        return None

    for icao, d in sorted(st.items()):
        found = False
        rec = record("TAF" + icao) if tafs.get(icao) else None
        if rec:
            found = True
            marks.add_lines(lines[rec[0]:rec[1] + 1], WX_RGB[d["status"]]); stats["taf"] += 1
            for craw, lvl in d["causes"].items():
                key = re.sub(r"\s+", "", craw).upper()
                for k in range(rec[0], rec[1] + 1):
                    if N[k].startswith(key) or (k > rec[0] and key in N[k]):
                        marks.add_lines([lines[k]], CAUSE_RGB[lvl]); stats["cause_" + lvl] += 1; break
        if metars.get(icao):
            mr = record("METAR" + icao) or record("SPECI" + icao)
            if mr:
                marks.add_lines(lines[mr[0]:mr[1] + 1], METAR_RGB); stats["metar"] += 1
        rows.append([d["status"], icao, ", ".join(sorted(d["roles"]))[:28], f'{len(d["causes"])} group(s)', "TAF found" if found else "TAF not found"])
    for sg in sigmets:
        t = sg.split()
        rec = record("SIGMET" + t[1] + "SIGMET") if len(t) > 3 else None
        if rec:
            marks.add_lines(lines[rec[0]:rec[1] + 1], SIGMET_RGB); stats["sigmet"] += 1
    return marks, stats, rows, "\n".join(l["text"] for l in lines[:3])


def mark_wx(pdf_bytes: bytes, wx_text: str, report: dict, takeoff_ref) -> dict:
    lay = read_layout(pdf_bytes)
    tafs, metars, sigmets = W.parse_all(wx_text, takeoff_ref)
    st: dict[str, dict] = {}
    entries = list(report["stations"]) + [a for r in report["edto"]["rows"] for a in r.get("alts_wx", [])]
    for e in entries:
        d = st.setdefault(e["icao"], {"status": "INFO", "roles": set(), "causes": {}})
        d["roles"].add(e["role"])
        if WORST.index(e["status"]) < WORST.index(d["status"]):
            d["status"] = e["status"]
        for iv in e.get("intervals", []):
            lvl = iv["level"]
            if lvl in CAUSE_RGB:
                for c in iv["causes"]:
                    if c and c != "BASE":
                        prev = d["causes"].get(c)
                        if prev is None or list(CAUSE_RGB).index(lvl) < list(CAUSE_RGB).index(prev):
                            d["causes"][c] = lvl
    # Several text readers: the PDF may encode its text in a way one of them cannot decode or order. Use the one that finds most.
    engines = [("pdfplumber", lambda: lay["chars"]), ("pdfium", lambda: _engine_pdfium(pdf_bytes)), ("pypdf", lambda: _engine_pypdf(pdf_bytes))]
    runs, diag = [], []
    for name, fn in engines:
        for variant in ("", "+sorted"):
            try:
                ch = fn()
                if variant:
                    ch = _sorted(ch)
                res = _run_wx(ch, wx_text, report, takeoff_ref, st, tafs, metars, sigmets)
            except Exception as e:                       # an engine failing must not stop the others
                diag.append(f"{name}{variant}: error {type(e).__name__}: {str(e)[:80]}")
                continue
            score = res[1]["taf"] + res[1]["metar"] + res[1]["sigmet"]
            S = res[3]
            i = S.find("TAF")
            diag.append(f"{name}{variant}: {len(ch)} chars, located TAF {res[1]['taf']}, METAR {res[1]['metar']}, SIGMET {res[1]['sigmet']}; text sample: {S[max(i, 0):max(i, 0) + 90] if S else '(empty)'}")
            runs.append((score, name + variant, res))
            if score >= len(tafs) + len(sigmets) + len([1 for k in metars if k in st]):
                break
        else:
            continue
        break
    want = len(tafs) + len(sigmets) + len([1 for k in metars if k in st])
    if not runs or max(r[0] for r in runs) < want:
        try:
            res = _run_wx_lines(lay["lines"], st, tafs, metars, sigmets)
            sc = res[1]["taf"] + res[1]["metar"] + res[1]["sigmet"]
            diag.append(f"lines: {len(lay['lines'])} lines, located TAF {res[1]['taf']}, METAR {res[1]['metar']}, SIGMET {res[1]['sigmet']}")
            runs.append((sc - 0.5, "lines", res))                    # slightly less preferred than an exact character match
        except Exception as e:
            diag.append(f"lines: error {type(e).__name__}: {str(e)[:80]}")
    if score_raw_sample(lay, pdf_bytes) and (not runs or max(r[0] for r in runs) < want):
        diag.extend(score_raw_sample(lay, pdf_bytes))
    if not runs:
        raise RuntimeError("; ".join(diag) or "no text reader could open the PDF")
    runs.sort(key=lambda r: -r[0])
    score, engine, (marks, stats, rows, S) = runs[0]
    warn = []
    for icao, d in sorted(st.items()):
        if tafs.get(icao) and not any(r[0] == icao and r[4] == "TAF found" for r in [[x[1]] + x for x in rows]):
            pass
    for r in rows:
        if r[4] == "TAF not found":
            warn.append(f"{r[1]}: TAF not located in the PDF text")
    if score == 0:
        warn.insert(0, "Nothing could be matched - see the diagnostics on the first page of the marked PDF")
    stats["engine"] = engine
    suit = {d["icao"]: d for d in report.get("suitability", [])}
    tk = takeoff_ref

    def _tp(z):
        m = round((datetime.strptime(z[:16], "%Y-%m-%dT%H:%M") - tk).total_seconds() / 60) if tk else None
        return "" if m is None else f" T{'-' if m < 0 else '+'}{abs(m) // 60}:{abs(m) % 60:02d}"
    rows = [r[:3] + [(f"{suit[r[1]]['window'][0][11:16]}Z{_tp(suit[r[1]]['window'][0])} - {suit[r[1]]['window'][1][11:16]}Z{_tp(suit[r[1]]['window'][1])}"
                      if r[1] in suit else "")] + r[3:] for r in rows]
    legend = _legend_pdf(
        "Weather bundle - marked for flight analysis", f'{report["flight"].get("flight") or ""} {report["flight"].get("from")}-{report["flight"].get("to")}  take-off {report["flight"].get("takeoff_utc")}',
        [("TAF of a station used in the flight plan - SUITABLE", WX_RGB["SUITABLE"]), ("TAF - MARGINAL (TEMPO/PROB below minima)", WX_RGB["MARGINAL"]),
         ("TAF - NOT SUITABLE (below minima in the relevant window)", WX_RGB["NOT_SUITABLE"]), ("TAF - no forecast / information only", WX_RGB["NO_FORECAST"]),
         ("Group that breaks the minima (BECMG / FM / base)", CAUSE_RGB["BELOW"]), ("TEMPO group below minima", CAUSE_RGB["TEMPO"]),
         ("PROB30/40 group below minima", CAUSE_RGB["PROB30"]), ("Latest METAR used", METAR_RGB), ("SIGMET read", SIGMET_RGB)],
        [f"Stations used: {len(st)}   TAFs located {stats['taf']}   groups marked {stats['cause_BELOW'] + stats['cause_TEMPO'] + stats['cause_PROB30']}   METAR {stats['metar']}   SIGMET {stats['sigmet']}",
         "Airports in the PDF that the flight plan does not use (not an alternate, EDTO or route airport) are left unmarked.",
         "Minima behind the colours: see the Minima & policy tab - airport minima may still be placeholders."] + [f"Warning: {w}" for w in warn[:6]] +
        ([f"Text reader used: {engine}"] + (["Diagnostics (send this to the developer if marks are missing):"] + [" - " + x[:150] for x in diag] if score < max(len(tafs), 1) else [])),
        rows, ["Status", "ICAO", "Roles", "Needed from - until (UTC, elapsed)", "Groups", "PDF"])
    pdf, n_leg = render(pdf_bytes, marks, lay, legend)
    return {"pdf": pdf, "stats": dict(stats), "warnings": warn, "pages": len(lay["pages"]), "marked_pages": len(marks.rects), "diag": diag}


def text_to_pdf(text: str, header: str = "") -> bytes:
    """Make a plain monospaced PDF from text (used for the bundled sample, so the marker can be demonstrated offline)."""
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    W_, H_ = A4
    per, y, n = 66, 0, 0
    lines = text.replace("\r", "").split("\n")
    for i in range(0, len(lines), per):
        n += 1
        c.setFont("Courier", 7.5)
        c.drawString(36, H_ - 24, f"{header}  Page {n}")
        y = H_ - 44
        for ln in lines[i:i + per]:
            c.drawString(36, y, ln[:105]); y -= 11.4
        c.drawString(36, 20, f"{header}  Page {n}")
        c.showPage()
    c.save()
    return buf.getvalue()
