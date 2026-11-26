"""Turn uploaded files (json / pdf / txt) into the inputs analyze() needs."""
from __future__ import annotations

import io
import json
import re

import content as K
import flightplan as O


def pdf_to_text(data: bytes) -> str:
    try:
        from pypdf import PdfReader
        r = PdfReader(io.BytesIO(data))
        return "\n".join((p.extract_text() or "") for p in r.pages)
    except Exception:                                   # fall back to pdfplumber
        import pdfplumber
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            return "\n".join((p.extract_text() or "") for p in pdf.pages)


def to_text(name: str, data: bytes) -> str:
    if name.lower().endswith(".pdf") or data[:5] == b"%PDF-":
        return pdf_to_text(data)
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):            # UTF-16 .txt exports
        return data.decode("utf-16", errors="replace")
    return data.decode("utf-8-sig", errors="replace")


def classify(name: str, text: str) -> str:
    """content | legacy_cfp | ofp_pdf | wx | notam | unknown - by content, filename is only a tie-break.
    content = the reduced flight-plan file (airports / cfpWaypoints / etps); legacy_cfp = a full cfpObject export
    (reduced to the same content on load); ofp_pdf = the OFP PDF, which is no longer an input."""
    head = text[:4000]
    s = text.lstrip().lstrip("\ufeff")
    if K.looks_like_content(s):
        return "content"
    if s.startswith("{") and ('"cfpHeader"' in text or '"cfpId"' in text or '\\"cfpHeader\\"' in text):
        return "legacy_cfp"
    if "ALTERNATE SUMMARY" in text or "FLIGHT BRIEF" in head:
        return "ofp_pdf"
    if len(re.findall(r"^(?:TAF|METAR)\s", text, re.M)) >= 3:
        return "wx"
    if len(re.findall(r"^\S+/\d{2}\s+VALID:\s*\d{2}-[A-Z]{3}-\d{2}", text, re.M)) >= 3:
        return "notam"                                  # LIDO bulletin: "1L637/26 VALID: 03-OCT-26 0400 - ..."
    if "NOTAM" in head.upper() and "VALID" in head.upper():
        return "notam"
    n = name.upper()
    if "OFP" in n:
        return "ofp_pdf"
    if "WX" in n:
        return "wx"
    if "NOTAM" in n:
        return "notam"
    return "unknown"


def load_inputs(files: list[tuple[str, bytes]], settings: dict | None = None) -> dict:
    """files: [(filename, bytes)]; settings: flight, aircraft, edto_rule_min, taxi_min, departure_date.
    Returns {'cfp': dict|None, 'wx': str|None, 'notam': str|None, 'seen': [...], 'raw': {...}, 'problems': [...]}."""
    out: dict = {"cfp": None, "wx": None, "notam": None, "seen": [], "raw": {}, "problems": []}
    for name, data in files:
        try:
            text = to_text(name, data)
        except Exception as e:                           # damaged / not a real PDF
            out["problems"].append(f"{name}: could not be read ({str(e)[:80]})")
            out["seen"].append({"file": name, "kind": "unreadable", "chars": 0})
            continue
        kind = classify(name, text)
        out["seen"].append({"file": name, "kind": kind, "chars": len(text)})
        if kind in ("wx", "notam") and (name.lower().endswith(".pdf") or data[:5] == b"%PDF-") and kind not in out["raw"]:
            out["raw"][kind] = {"name": name, "bytes": data, "text": text}      # kept so the marker can colour the original PDF
        if kind in ("content", "legacy_cfp"):
            try:
                c = K.parse(text) if kind == "content" else K.from_legacy(O.load_cfp(text))
                out["cfp"] = K.normalize(c, settings)
            except ValueError as e:
                out["problems"].append(f"{name}: {e}")
        elif kind == "ofp_pdf":
            out["problems"].append(f"{name}: the OFP PDF is not used any more - upload the reduced content file (airports, cfpWaypoints, etps).")
        elif kind == "wx":
            out["wx"] = (out["wx"] + "\n" if out["wx"] else "") + text
        elif kind == "notam":
            out["notam"] = text
    return out
