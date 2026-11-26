"""Offline flight-weather assistant - Flask app. Run: python app.py  (then open http://127.0.0.1:8765)."""
from __future__ import annotations

import hmac
import io
import json
import os
import traceback

from datetime import datetime

from flask import Flask, Response, g, jsonify, render_template, request, send_file

import briefing as BR
import check_alternates as C
import content as K
import loaders
import notam as NT
import pdfmark as PM
import terrain as TR
import turbulence as TB
import flightplan as O
import rules as R
import session_store as SS

HERE = os.path.dirname(os.path.abspath(__file__))
SAMPLE = os.path.join(HERE, "sample")
USER_MINIMA = os.path.join(HERE, "minima.user.json")

# FWA_MODE=cloud (PythonAnywhere, see wsgi.py): password protected, per-session state on disk, nothing saved to out/,
# policy editor read-only. Default "local": the Windows PC, files saved in out/.
CLOUD = os.environ.get("FWA_MODE", "local").lower() == "cloud"
OUT = os.path.join(HERE, "out")

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = (32 if CLOUD else 64) * 1024 * 1024
STORE = SS.Store(CLOUD, os.path.join(HERE, "sessions"), float(os.environ.get("FWA_SESSION_TTL_H", "4")))
COOKIE = "fwa_sid"


def _setting_defaults() -> dict:
    return dict(K.DEFAULTS)


@app.before_request
def _guard():
    """Cloud mode: HTTP Basic password (FWA_PASSWORD) on every request, and a random session id cookie."""
    if CLOUD:
        pw = os.environ.get("FWA_PASSWORD", "")
        if not pw:
            return Response("Server not configured: set the FWA_PASSWORD environment variable.", 503)
        a = request.authorization
        user = os.environ.get("FWA_USER", "pilot")
        if not (a and a.password is not None and hmac.compare_digest(a.password.encode(), pw.encode())
                and hmac.compare_digest((a.username or "").encode(), user.encode())):
            return Response("Login required", 401, {"WWW-Authenticate": 'Basic realm="Flight weather assistant"'})
        STORE.purge()
    sid = request.cookies.get(COOKIE, "")
    g.new_sid = False
    if CLOUD and not SS.SID_RE.match(sid):
        sid, g.new_sid = SS.new_sid(), True
    g.sid = sid or "local"


@app.after_request
def _headers(resp):
    if CLOUD:
        if getattr(g, "new_sid", False):
            resp.set_cookie(COOKIE, g.sid, httponly=True, secure=request.is_secure, samesite="Strict", max_age=4 * 3600)
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "no-referrer"
    return resp


def _state() -> dict:
    return STORE.get(g.sid)


def current_minima() -> dict:
    base = R.load_minima()
    if os.path.exists(USER_MINIMA):
        with open(USER_MINIMA, encoding="utf-8") as f:
            return R.merge_minima(base, json.load(f))
    return base


def _naive(dt):
    return dt.replace(tzinfo=None) if getattr(dt, "tzinfo", None) else dt


def _ac_type(cfp: dict) -> str | None:
    import re
    if cfp.get("_aircraft"):
        return cfp["_aircraft"]
    blob = json.dumps(cfp.get("cfpAtcFlightPlan") or "") + json.dumps(cfp.get("cfpHeader") or "")
    m = re.search(r"-([A-Z]\d{2}[0-9A-Z])/[LMHJ]", blob) or re.search(r"\b(A3[1-9]\d|A35[0-9K]|B7[0-9]{2}|B7[0-9]W)\b", blob)
    return m[1] if m else None


def _notam_roles(rep: dict) -> list[dict]:
    """Every (aerodrome, role, time window) the OFP relies on: ASC stations plus the EDTO-point alternates."""
    merged: dict = {}
    for st in rep.get("stations", []):
        merged[(st["icao"], st["role"])] = dict(st)
    for row in rep.get("edto", {}).get("rows", []):
        for a in row.get("alts_wx", []):
            k = (a["icao"], a["role"])
            if k not in merged:
                merged[k] = {"icao": a["icao"], "role": a["role"], "runway": a.get("runway") or "",
                             "approach": a.get("approach") or "", "window": list(a["window"])}
            elif k not in {(x["icao"], x["role"]) for x in rep.get("stations", [])}:
                w = merged[k]["window"]
                merged[k]["window"] = [min(w[0], a["window"][0]), max(w[1], a["window"][1])]
                merged[k]["runway"] = merged[k]["runway"] or a.get("runway") or ""
                merged[k]["approach"] = merged[k]["approach"] or a.get("approach") or ""
    return list(merged.values())


def _adequacy(rep: dict) -> None:
    """Combine weather and NOTAM verdicts per alternate (rows of rep['suitability'])."""
    n = rep.get("notam")
    by = {a["icao"]: a for a in (n or {}).get("airports", []) if not (n or {}).get("error")}
    order = {"CRITICAL": 4, "HIGH": 3, "MEDIUM": 2, "LOW": 1, "INFO": 0}
    for d in rep.get("suitability", []):
        items = []
        a = by.get(d["icao"])
        if a:
            for it in a["active"]:
                roles = [r for r in (it.get("active_roles") or []) if r in d["roles"]]
                if roles and order.get(it["severity"], 0) >= 2:
                    items.append({"id": it["id"], "severity": it["severity"], "roles": roles, "category": it.get("category", ""),
                                  "summary": (it.get("summary") or "")[:200]})
        items.sort(key=lambda x: -order[x["severity"]])
        worst = items[0]["severity"] if items else ("LOW" if a else None)
        d["notam"] = {"checked": bool(a), "worst": worst, "items": items}
        wx = d["status"]
        if wx == "NOT_SUITABLE" or worst == "CRITICAL":
            d["adequacy"] = "NOT_SUITABLE"
        elif wx == "MARGINAL" or worst == "HIGH":
            d["adequacy"] = "MARGINAL"
        elif wx == "SUITABLE" or (wx == "INFO" and a):
            d["adequacy"] = "SUITABLE"
        elif wx == "NO_FORECAST":
            d["adequacy"] = "NO_FORECAST"                  # weather unknown: neither suitable nor unsuitable
        else:
            d["adequacy"] = "INFO"
        d["adequacy_why"] = ([f"weather {wx.replace('_', ' ').lower()}"] if wx in ("NOT_SUITABLE", "MARGINAL") else []) + \
                            [f"NOTAM {i['id']} ({i['severity'].lower()})" for i in items if i["severity"] in ("CRITICAL", "HIGH")]


def run_analysis(cfp: dict, wx: str, extra: dict, notam_text: str | None = None, raw: dict | None = None) -> dict:
    minima = current_minima()
    rep = C.analyze(cfp, wx, minima)
    rep["inputs"] = extra
    takeoff = None
    try:
        takeoff = _naive(O.takeoff_utc(cfp)[0])
    except Exception:
        traceback.print_exc()
    # output 4: terrain
    try:
        rep["terrain"] = TR.analyze_terrain(cfp, takeoff, minima.get("policy", {})) if takeoff else {"error": "Take-off time unknown."}
    except Exception as e:
        traceback.print_exc()
        rep["terrain"] = {"error": f"Terrain analysis failed: {e}"}
    # output 3: turbulence
    try:
        rep["turbulence"] = TB.analyze_turbulence(cfp, takeoff, minima.get("policy", {}), rep.get("sigmets", [])) if takeoff else {"error": "Take-off time unknown."}
    except Exception as e:
        traceback.print_exc()
        rep["turbulence"] = {"error": f"Turbulence analysis failed: {e}"}
    # output 2: NOTAM risks
    if notam_text:
        try:
            route = TR.build_points(cfp, takeoff, {**TR.DEFAULTS, **minima.get("policy", {})}) if takeoff else []
            actype = _ac_type(cfp)
            rep["notam"] = NT.analyze_notam(NT.parse_bulletin(notam_text), _notam_roles(rep), route, NT.SPAN.get(actype))
            rep["notam"]["bulletin"]["aircraft"] = actype
        except Exception as e:
            traceback.print_exc()
            rep["notam"] = {"error": f"NOTAM analysis failed: {e}"}
    else:
        rep["notam"] = None
    _adequacy(rep)
    nb = (rep.get("notam") or {}).get("bulletin") or {}
    if not rep["flight"].get("flight") and nb.get("flight"):
        rep["flight"]["flight"] = nb["flight"]
    if not wx.strip():
        rep["warnings"].insert(0, "No weather (TAF/METAR) file loaded: weather statuses are not available. NOTAM, turbulence and terrain were analysed.")
    raw = raw or {}
    rep["pdfs"] = {"wx": "wx" in raw, "notam": "notam" in raw and bool(notam_text), "generated": bool(extra.get("generated_pdfs"))}
    STORE.put(g.sid, report=rep, inputs=(cfp, wx, extra, notam_text, raw))
    return rep


@app.get("/")
def index():
    return render_template("index.html")


@app.get("/api/config")
def config():
    import notam as _n
    return jsonify({"cloud": CLOUD, "settings": _setting_defaults(),
                    "aircraft": sorted(_n.SPAN), "minima_editable": not CLOUD})


def _settings_from_request() -> dict:
    f = request.form
    out = {}
    for k in ("flight", "aircraft", "departure_date"):
        if f.get(k, "").strip():
            out[k] = f[k].strip()
    for k in ("edto_rule_min", "taxi_min"):
        v = f.get(k, "").strip()
        if v:
            try:
                out[k] = max(0, min(int(float(v)), 600))
            except ValueError:
                raise ValueError(f"setting {k} must be a number of minutes")
    return out


@app.get("/api/sample")
def sample():
    """Bundled demo: VN83 HAN-AMS 02OCT2026 as a reduced content file with its WX and NOTAM text turned into PDFs."""
    with open(os.path.join(SAMPLE, "content_vn83.json"), "rb") as f:
        cfp = loaders.load_inputs([("content_vn83.json", f.read())], {"flight": "VN83", "aircraft": "A359"})["cfp"]
    with open(os.path.join(SAMPLE, "wx_vn83.txt"), encoding="utf-8") as f:
        wx = f.read()
    with open(os.path.join(SAMPLE, "notam_vn83.txt"), encoding="utf-8") as f:
        nt = f.read()
    raw = {"wx": {"name": "WX_sample.pdf", "bytes": PM.text_to_pdf(wx, "LIDO WX (sample)"), "text": wx},
           "notam": {"name": "NOTAM_sample.pdf", "bytes": PM.text_to_pdf(nt, "LIDO-NOTAM-BULLETIN (sample)"), "text": nt}}
    return jsonify(run_analysis(cfp, wx, {"source": "bundled sample (VN83 HAN-AMS 02OCT2026)", "generated_pdfs": True}, nt, raw))


@app.post("/api/analyze")
def analyze():
    files = [(f.filename or "upload", f.read()) for f in request.files.getlist("files")]
    if not files:
        return jsonify({"error": "No files uploaded"}), 400
    try:
        got = loaders.load_inputs(files, _settings_from_request())
        if got["cfp"] is None:
            why = " ".join(got["problems"]) or "Upload the reduced flight-plan content file (JSON with airports, cfpWaypoints and etps)."
            return jsonify({"error": "No flight plan found. " + why, "seen": got["seen"]}), 422
        extra = {"files": got["seen"]}
        return jsonify(run_analysis(got["cfp"], got["wx"] or "", extra, got.get("notam"), got.get("raw")))
    except ValueError as e:
        return jsonify({"error": str(e)}), 422
    except Exception as e:                                 # surface parser problems to the UI
        traceback.print_exc()
        return jsonify({"error": f"Could not analyse the files: {e}"}), 500


@app.get("/api/minima")
def get_minima():
    return jsonify(current_minima())


@app.post("/api/minima")
def set_minima():
    if CLOUD:
        return jsonify({"error": "The policy editor is read-only on the hosted version (settings are shared by all users). Edit minima.json on the server."}), 403
    data = request.get_json(force=True)
    allowed = {k: data[k] for k in ("policy", "defaults", "airports") if k in data}
    with open(USER_MINIMA, "w", encoding="utf-8") as f:
        json.dump(allowed, f, indent=1)
    return jsonify(current_minima())


@app.post("/api/rerun")
def rerun():
    """Re-run the last loaded flight with the current minima/policy."""
    inp = _state().get("inputs")
    if not inp:
        return jsonify({"error": "Load a flight first."}), 400
    cfp, wx, extra, nt, raw = inp
    return jsonify(run_analysis(cfp, wx, extra, nt, raw))


def _send_pdf(data: bytes, fn: str, local_copy: bool):
    """Local mode keeps a copy in out/ (as before); cloud mode never writes PDFs to disk."""
    view = request.args.get("view") == "1"
    if local_copy and not CLOUD:
        os.makedirs(OUT, exist_ok=True)
        path = os.path.join(OUT, fn)
        with open(path, "wb") as fh:
            fh.write(data)
        return send_file(path, mimetype="application/pdf", as_attachment=not view, download_name=fn)
    return send_file(io.BytesIO(data), mimetype="application/pdf", as_attachment=not view, download_name=fn)


@app.get("/api/briefing")
def briefing_pdf():
    """One PDF briefing guide with all modules (weather/EDTO, NOTAM, turbulence, terrain)."""
    rep = _state().get("report")
    if not rep:
        return jsonify({"error": "Run an analysis first."}), 400
    try:
        data = BR.build_briefing(rep)
    except Exception as e:
        traceback.print_exc()
        return jsonify({"error": f"Could not build the briefing: {e}"}), 500
    f = rep["flight"]
    fn = f"{f.get('flight') or 'flight'}_{f.get('from')}-{f.get('to')}_{(f.get('takeoff_utc') or '')[:10].replace('-', '')}_briefing.pdf"
    return _send_pdf(data, fn, True)


@app.get("/api/marked/<kind>")
def marked(kind):
    """Colour-marked copy of the uploaded WX or NOTAM PDF. Local mode also saves it to the out/ folder."""
    st = _state()
    rep, inp = st.get("report"), st.get("inputs")
    if not rep or not inp or kind not in ("wx", "notam"):
        return jsonify({"error": "Run an analysis first."}), 400
    raw = inp[4].get(kind)
    if not raw:
        return jsonify({"error": f"The {kind.upper()} input was not a PDF. Upload the original {kind.upper()} PDF to get it marked."}), 409
    try:
        if kind == "notam":
            if not rep.get("notam") or rep["notam"].get("error"):
                return jsonify({"error": "No NOTAM analysis to mark."}), 409
            res = PM.mark_notam(raw["bytes"], raw["text"], rep["notam"])
        else:
            res = PM.mark_wx(raw["bytes"], raw["text"], rep, datetime.strptime(rep["flight"]["takeoff_utc"], "%Y-%m-%dT%H:%MZ"))
    except Exception as e:
        traceback.print_exc()
        return jsonify({"error": f"Could not mark the PDF: {e}"}), 500
    base = os.path.splitext(os.path.basename(raw["name"]))[0]
    fn = f"{base}_MARKED.pdf"
    if res.get("diag") and not CLOUD:
        os.makedirs(OUT, exist_ok=True)
        with open(os.path.join(OUT, f"{base}_diagnostics.txt"), "w", encoding="utf-8") as f:
            f.write("\n".join(res["diag"]) + "\n" + "\n".join(res["warnings"]))
    resp = _send_pdf(res["pdf"], fn, True)
    resp.headers["X-Marked-Stats"] = json.dumps({**res["stats"], "warnings": res["warnings"][:5]})[:900]
    return resp


@app.post("/api/forget")
def forget():
    """Delete this session's stored flight data now (cloud: the pickle on the server)."""
    STORE.delete(g.sid)
    return jsonify({"ok": True})


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", 8765)), debug=False)
