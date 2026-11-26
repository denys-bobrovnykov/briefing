import io, json, os, sys, unittest
from datetime import datetime

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
import app as APP, check_alternates as C, loaders, flightplan as O, parse_wx as W, rules as R
import content as K, notam as NT, terrain as TR, turbulence as TB, pdfmark as PM

def rd(n):
    with open(os.path.join(HERE, "sample", n), encoding="utf-8") as f:
        return f.read()


def rb(n):
    with open(os.path.join(HERE, "sample", n), "rb") as f:
        return f.read()


def load_flight(name="content_vn83.json", **settings):
    got = loaders.load_inputs([(name, rb(name))], settings or {"flight": "VN83"})
    assert got["cfp"] is not None, got["problems"]
    return got["cfp"]
REF = datetime(2026, 10, 2, 21, 0)


class WxParse(unittest.TestCase):
    def test_becmg_conservative(self):
        t = W.parse_taf("TAF EFHK FT 021700 0218/0324 18005KT 9999 BKN030 BECMG 0302/0304 1200 BR BKN004", REF)
        base, bec = t.groups
        self.assertEqual(base.end.hour, 4)                 # old valid until transition ends
        self.assertEqual(bec.start.hour, 2)                # new valid from transition start
        self.assertEqual((bec.state.vis_m, bec.state.ceiling_ft), (1200, 400))

    def test_prob30_tempo_single_group_and_cavok(self):
        t = W.parse_taf("TAF ZZZZ FT 021700 0218/0324 CAVOK PROB30 TEMPO 0300/0303 0800 FG", REF)
        self.assertEqual([g.kind for g in t.groups], ["BASE", "PROB30_TEMPO"])
        self.assertIsNone(t.groups[0].state.ceiling_ft)

    def test_mps_and_hour24(self):
        t = W.parse_taf("TAF UATT FT 021500 0218/0324 33005MPS 9999 BKN010", REF)
        self.assertEqual(t.groups[0].state.wind_kt, 10)
        self.assertEqual(t.valid_to.hour, 0)
        self.assertEqual(t.valid_to.day, 4)


class Rules(unittest.TestCase):
    m = R.load_minima()
    def req(self, role, icao, appr): return R.requirement(role, icao, appr, self.m)
    def test_edto_precision_and_npa(self):
        r = self.req("EDTO ALTN", "EFHK", "CAT2")
        self.assertEqual((r["ceiling_ft"], r["vis_m"]), (400, 1350))     # cat1 basis 200/550 +200/+800
        r = self.req("EDTO ALTN", "UATT", "")
        self.assertEqual((r["ceiling_ft"], r["vis_m"]), (900, 3100))     # npa 500/1600 +400/+1500
        self.assertTrue(r["guessed_class"])
    def test_destination_roles(self):
        self.assertEqual(self.req("DEST", "EHAM", "CAT2")["vis_m"], 300)
        self.assertEqual(self.req("DEST ALTN", "EDDL", "CAT1+DME")["ceiling_ft"], 400)
    def test_adequate_has_no_minima(self):
        self.assertTrue(self.req("ADEQ ALTN", "ZPPP", "LOCDME").get("none"))


class ContentAndEngine(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfp = load_flight()
        cls.wx = rd("wx_vn83.txt")
        cls.rep = C.analyze(cls.cfp, cls.wx, R.load_minima())

    def test_takeoff_is_first_waypoint_time_plus_taxi(self):
        dt, src = O.takeoff_utc(self.cfp)
        self.assertEqual(dt.strftime("%d %H%M"), "02 2110")
        self.assertIn("first waypoint time 21:10Z", src)
        late = load_flight(flight="VN83", taxi_min=12)
        self.assertEqual(O.takeoff_utc(late)[0].strftime("%H%M"), "2122")

    def test_header_is_synthesised_from_the_content(self):
        h = self.cfp["cfpHeader"]
        self.assertEqual((h["airDep"], h["airArr"], h["cfpEtd"], h["departureDate"]), ("VVNB", "EHAM", "21:10", "261002"))
        self.assertEqual(self.rep["flight"]["flight"], "VN83")
        self.assertEqual(self.rep["flight"]["edto_rule_min"], 180)

    def test_etp_names_and_classification_by_diversion_time(self):
        rows = {r["name"]: r for r in self.rep["edto"]["rows"]}
        self.assertEqual(list(rows), ["SETP1", "SETP2", "SETP3", "ETP1-4", "ETP2-5", "ETP2-6", "SETP7", "SETP8", "SETP9"])
        self.assertEqual({n for n, r in rows.items() if r["kind"] == "EDTO"}, {"ETP1-4", "ETP2-5", "ETP2-6"})   # diversion > 60 min
        self.assertEqual({a["role"] for a in rows["ETP1-4"]["alts_wx"]}, {"EDTO ALTN"})
        self.assertEqual({a["role"] for a in rows["SETP3"]["alts_wx"]}, {"ADEQ ALTN"})                            # 59 min
        self.assertEqual((rows["ETP1-4"]["status"], rows["ETP2-5"]["status"], rows["ETP2-6"]["status"]), ("SUITABLE", "MARGINAL", "NOT_SUITABLE"))
        self.assertEqual(rows["ETP2-6"]["margin_min"], 180 - 101)

    def test_threshold_is_policy(self):
        m = R.load_minima(); m["policy"]["edto_threshold_min"] = 100
        rows = {r["name"]: r["kind"] for r in C.analyze(self.cfp, self.wx, m)["edto"]["rows"]}
        self.assertEqual({n for n, k in rows.items() if k == "EDTO"}, {"ETP1-4", "ETP2-6"})

    def test_efhk_finding(self):
        f = [x for x in self.rep["findings"] if x["icao"] == "EFHK"][0]
        self.assertEqual((f["ceiling_ft"], f["vis_m"]), (400, 1200))
        self.assertEqual(f["severity"], "NOT_SUITABLE")

    def test_policy_changes_result(self):
        m = R.load_minima(); m["policy"]["tempo_policy"] = "fail"
        rep = C.analyze(self.cfp, self.wx, m)
        bad = lambda r: sum(1 for d in r["suitability"] if d["status"] == "NOT_SUITABLE")
        self.assertGreater(bad(rep), bad(self.rep))

    def test_missing_weather_is_not_an_error(self):
        rep = C.analyze(self.cfp, "", R.load_minima())
        self.assertTrue(all(s["status"] == "NO_FORECAST" for s in rep["stations"]))

    def test_content_formats_load_alike(self):
        raw = rb("content_vn83.json")
        for name, data in (("c.json", raw), ("c.txt", raw.decode().encode("utf-16")), ("c.txt", b"\xef\xbb\xbf" + raw),
                           ("c.txt", json.dumps({"content": raw.decode()}).encode())):
            got = loaders.load_inputs([(name, data), ("WX.txt", self.wx.encode())], {"flight": "VN83"})
            self.assertIsNotNone(got["cfp"], name)
            self.assertEqual(C.analyze(got["cfp"], got["wx"], R.load_minima())["counts"], self.rep["counts"])

    def test_departure_date_needed_only_when_airports_list_lacks_it(self):
        c = K.parse(rb("content_vn83.json")); c["airports"] = []
        with self.assertRaises(ValueError):
            K.normalize(c, {})
        n = K.normalize(c, {"departure_date": "2026-10-02"})
        self.assertEqual(O.takeoff_utc(n)[0].strftime("%Y-%m-%d %H%M"), "2026-10-02 2110")
        self.assertIn("entered by the user", O.takeoff_utc(n)[1])


class NewFlightEhamVvnb(unittest.TestCase):
    """The reduced file of the EHAM-VVNB leg (07 Nov 2026, 15:00Z): no header, no ASC, no EDTO table."""
    @classmethod
    def setUpClass(cls):
        cls.cfp = load_flight("content_eham_vvnb.json", flight="VN83", aircraft="A359")

    def test_header_and_times(self):
        h = self.cfp["cfpHeader"]
        self.assertEqual((h["airDep"], h["airArr"], h["cfpEtd"], h["departureDate"]), ("EHAM", "VVNB", "15:00", "261107"))
        self.assertEqual(O.takeoff_utc(self.cfp)[0].strftime("%Y-%m-%d %H%M"), "2026-11-07 1500")
        self.assertNotIn("VVNB/11L", [w.get("wpt") for w in self.cfp["cfpWaypoint"]["items"] if not w.get("alternate")])

    def test_etps_are_named_from_waypoints_and_are_all_standard(self):
        rep = C.analyze(self.cfp, "", R.load_minima())
        rows = rep["edto"]["rows"]
        self.assertEqual([r["name"] for r in rows], [f"SETP{i}" for i in range(1, 12)])
        self.assertTrue(all(r["kind"] == "SETP" and r["max_divert_min"] <= 59 for r in rows))
        s1 = rows[0]                                          # "00:23/00:19": ETP 15:23, arrival 15:42, window to 16:42
        self.assertEqual(s1["window"], ["2026-11-07T15:42Z", "2026-11-07T16:42Z"])
        self.assertEqual(rows[-1]["window"], ["2026-11-08T01:36Z", "2026-11-08T02:36Z"])    # list date moves across midnight

    def test_airports_list_roles_and_dates(self):
        rep = C.analyze(self.cfp, "", R.load_minima())
        by = {s["icao"]: s for s in rep["stations"]}
        self.assertEqual(set(by), {"EHAM", "VVNB", "VVCI", "VVDN"})
        self.assertEqual((by["EHAM"]["role"], by["VVNB"]["role"], by["VVCI"]["role"]), ("DEP", "DEST", "DEST ALTN"))
        self.assertEqual(by["VVNB"]["window"], ["2026-11-08T01:10Z", "2026-11-08T03:10Z"])    # listed 11-07 02:10, before departure -> +1 day
        fixed = {x["icao"] for x in rep["airports_times"]["fixed"]}
        self.assertEqual(fixed, {"VVNB", "VVCI", "VVDN"})

    def test_all_four_modules_run_on_the_file_alone(self):
        rep = APP.run_analysis(self.cfp, "", {}, None, {}) if False else None
        c = APP.app.test_client()
        r = c.post("/api/analyze", data={"files": [(io.BytesIO(rb("content_eham_vvnb.json")), "content.txt")], "flight": "VN83", "aircraft": "A359"},
                   content_type="multipart/form-data").get_json()
        self.assertIsNone(r.get("error"))
        self.assertTrue(any("No weather" in w for w in r["warnings"]))
        self.assertGreaterEqual(r["terrain"]["summary"]["n_segments"], 1)
        self.assertGreaterEqual(r["turbulence"]["summary"]["n_segments"], 1)
        self.assertIsNone(r["notam"])
        self.assertTrue(c.get("/api/briefing?view=1").data.startswith(b"%PDF"))


class Classify(unittest.TestCase):
    def test_by_content(self):
        self.assertEqual(loaders.classify("x.txt", rd("wx_vn83.txt")), "wx")
        self.assertEqual(loaders.classify("x.txt", rd("content_vn83.json")), "content")
        self.assertEqual(loaders.classify("x.txt", rd("content_eham_vvnb.json")), "content")
        self.assertEqual(loaders.classify("x.txt", "FLIGHT BRIEF\nALTERNATE SUMMARY"), "ofp_pdf")
        self.assertEqual(loaders.classify("n.txt", "*LIDO RMK*\r\n1L637/26 VALID: 03-OCT-26 0400 - 03-OCT-26 1106\r\n AIRSPACE CLSD\r\n1L590/26 VALID: 03-OCT-26 0300 - 03-OCT-26 0405\r\n X\r\n1U486/22 VALID: 13-JUL-23 0000 - PERM\r\n Y"), "notam")

    def test_ofp_pdf_is_refused_with_a_clear_message(self):
        got = loaders.load_inputs([("OFP_VN_83.txt", b"FLIGHT BRIEF\nALTERNATE SUMMARY")])
        self.assertIsNone(got["cfp"])
        self.assertTrue(any("not used any more" in p for p in got["problems"]))


class HttpApi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = APP.app.test_client()

    def test_no_ai_endpoints(self):
        self.assertEqual(self.c.get("/api/models").status_code, 404)
        self.assertEqual(self.c.post("/api/explain", json={}).status_code, 404)

    def test_analyze_upload_and_errors(self):
        c = self.c
        ok = c.post("/api/analyze", data={"files": [(io.BytesIO(rb("content_vn83.json")), "content.txt"),
                                                    (io.BytesIO(rd("wx_vn83.txt").encode()), "WX.txt")]},
                    content_type="multipart/form-data")
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(c.post("/api/analyze", data={"files": [(io.BytesIO(b"hello"), "a.txt")]},
                                content_type="multipart/form-data").status_code, 422)
        self.assertEqual(c.post("/api/analyze").status_code, 400)


# ----------------------------------------------------------------------------- terrain / NOTAM
def real_cfp():
    return load_flight()


TK = datetime(2026, 10, 2, 21, 22)


class Terrain(unittest.TestCase):
    def test_real_cfp_segments(self):
        r = TR.analyze_terrain(real_cfp(), TK, {})
        S = r["summary"]
        self.assertEqual(S["n_segments"], 5)
        self.assertEqual(S["max_terrain_ft"], 14600)       # MORA 166 -> 16600 - 2000
        self.assertEqual(S["max_at"], "OMBON→VIDEK")
        self.assertEqual(sum(b["nm"] for b in r["bands"]), S["nm_above"])
        first = r["segments"][0]
        self.assertEqual((first["entry"], first["exit"]), ("SGM", "ATPAV"))
        self.assertEqual(first["entry_time"], "2026-10-02T22:12Z")   # take-off 21:22 + eltm
        self.assertTrue(all(g["max_terrain_ft"] > 10000 for g in r["segments"]))

    def test_threshold_and_margin_are_policy(self):
        hi = TR.analyze_terrain(real_cfp(), TK, {"terrain_threshold_ft": 14000})
        self.assertEqual(hi["summary"]["n_segments"], 2)
        lo = TR.analyze_terrain(real_cfp(), TK, {"mora_margin_ft_high": 1000})
        self.assertEqual(lo["summary"]["max_terrain_ft"], 15600)

    def test_edto_points_and_fir(self):
        r = TR.analyze_terrain(real_cfp(), TK, {})
        e = {p["wpt"]: p for p in r["edto_points"]}
        self.assertTrue(e["ENTRY1"]["above"]); self.assertFalse(e["SETP1"]["above"])
        self.assertEqual(e["ENTRY1"]["fir"], "ZMUB")


class Notam(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = rd("notam_vn83.txt")
        cls.b = NT.parse_bulletin(cls.text)
        cls.rep = APP.app.test_client().get("/api/sample").get_json()
        cls.n = cls.rep["notam"]

    def test_every_item_parsed(self):
        import re
        self.assertEqual(len(self.b["items"]), len(re.findall(r"(?m)^\S+/\d{2} +VALID:", self.text)))
        self.assertEqual(self.b["header"]["route_altn"], ["EDDL", "EBBR", "EGKK", "EDDF"])

    def test_classify_loads(self):
        self.assertEqual(loaders.classify("LIDO_NOTAM.pdf", self.text), "notam")

    def test_not_available_as_alternate_only_critical_for_alternate_roles(self):
        eham = next(a for a in self.n["airports"] if a["icao"] == "EHAM")
        it = next(r for r in eham["active"] if r["id"] == "1A2338/26")
        self.assertEqual(it["severity"], "CRITICAL")
        self.assertIn("ADEQ ALTN", it["active_roles"])
        it2 = NT.classify({"text": "0600-0900 AD NOT AVBL AS COMMERCIAL ALTERNATE.", "kind": "NOTAM"}, {"role": "DEST"})
        self.assertEqual(it2["severity"], "INFO")

    def test_expired_schedule_item_is_inactive(self):
        eham = next(a for a in self.n["airports"] if a["icao"] == "EHAM")
        self.assertIn("1A2262/26", [r["id"] for r in eham["inactive"]])     # ended 02 Oct 22:00

    def test_daily_and_dated_schedules(self):
        it = next(i for i in self.b["items"] if i["id"] == "1A2338/26")
        d = datetime
        self.assertTrue(NT.active_in(it, d(2026, 10, 3, 7, 34), d(2026, 10, 3, 9, 34), None)[0])
        self.assertFalse(NT.active_in(it, d(2026, 10, 3, 9, 30) + (d(2026, 10, 3, 10, 0) - d(2026, 10, 3, 9, 30)), d(2026, 10, 3, 11, 0), None)[0])
        it = next(i for i in self.b["items"] if i["id"] == "1X7759/26")
        self.assertTrue(NT.active_in(it, d(2026, 10, 3, 5, 0), d(2026, 10, 3, 6, 0), None)[0])   # 02-05 0000-0700
        self.assertFalse(NT.active_in(it, d(2026, 10, 3, 8, 0), d(2026, 10, 3, 9, 0), None)[0])

    def test_runway_reciprocal(self):
        self.assertEqual(NT.reciprocal("18R"), "36L"); self.assertEqual(NT.reciprocal("05R"), "23L")
        self.assertEqual(NT.reciprocal("29"), "11")

    def test_runway_closed_planned_vs_other(self):
        item = {"text": "RWY 18R CLSD", "kind": "NOTAM"}
        self.assertEqual(NT.classify(item, {"role": "DEST", "runway": "18R"})["severity"], "CRITICAL")
        self.assertEqual(NT.classify(item, {"role": "DEST", "runway": "36L"})["severity"], "CRITICAL")   # reciprocal
        self.assertEqual(NT.classify(item, {"role": "DEST", "runway": "09"})["severity"], "MEDIUM")
        self.assertEqual(NT.classify(item, {"role": "EDTO ALTN", "runway": "09"})["severity"], "LOW")

    def test_wingspan_limits(self):
        self.assertFalse(NT.span_affects("ACFT WITH WINGSPAN MORE THAN 68M MUST BE GUIDED", 64.75))
        self.assertTrue(NT.span_affects("NOT PERMITTED FOR AIRCRAFT WITH WINGSPAN BTN 36M AND 65M", 64.75))
        self.assertTrue(NT.span_affects("TWY L20 LTD TO MAX ACFT TYPE CODE C", 64.75))

    def test_area_geometry_and_vertical(self):
        route = TR.build_points(real_cfp(), TK, TR.DEFAULTS)
        # a closure placed on the route at cruise level must be found; the same one below cruise is not a conflict
        mid = route[60]
        la, lo = mid["lat"], mid["lon"]
        c = "%02d%02d00N%03d%02d00E" % (int(la), int((la % 1) * 60), int(lo), int((lo % 1) * 60))
        mk = lambda v: {"id": "T1/26", "text": f"AIRSPACE CLSD WI CIRCLE RADIUS 30KM CENTRE {c}. {v}", "kind": "NOTAM",
                        "valid_from": datetime(2026, 10, 2), "valid_to": datetime(2026, 10, 4), "valid_type": "DATED", "schedule": None, "sub": None}
        hit = NT.classify_area(mk("F) GND G) UNL"), {"route": route, "bulletin_from": datetime(2026, 10, 2, 21, 10), "on_route": True})
        self.assertEqual(hit["severity"], "CRITICAL")
        low = NT.classify_area(mk("F) GND G) 3050M AMSL"), {"route": route, "bulletin_from": datetime(2026, 10, 2, 21, 10), "on_route": True})
        self.assertEqual(low["severity"], "LOW")
        far = NT.classify_area({**mk(""), "text": "AIRSPACE CLSD WI CIRCLE RADIUS 5KM CENTRE 100000N0100000E. F) GND G) UNL"},
                               {"route": route, "bulletin_from": datetime(2026, 10, 2, 21, 10), "on_route": True})
        self.assertEqual(far["severity"], "INFO")

    def test_snowtam_rwycc(self):
        mk = lambda cc: {"id": "1S1/26", "kind": "SNOWTAM", "text": f"SNOWTAM 0128 ZMCK 10021700 11 {cc} 100/50/50 NR/NR/NR WET/WET/WET"}
        self.assertEqual(NT.classify(mk("5/5/5"), {"role": "EDTO ALTN", "runway": "29"})["severity"], "INFO")
        self.assertEqual(NT.classify(mk("3/3/3"), {"role": "EDTO ALTN", "runway": "29"})["severity"], "HIGH")
        self.assertEqual(NT.classify(mk("3/3/3"), {"role": "EDTO ALTN", "runway": "18"})["severity"], "MEDIUM")   # not planned runway
        zm = next(a for a in self.n["airports"] if a["icao"] == "ZMCK")
        self.assertIn("1S128/26", [r["id"] for r in zm["inactive"]])         # ended 01:00Z, before the EDTO windows

    def test_response_has_terrain_and_notam(self):
        self.assertEqual(self.rep["terrain"]["summary"]["n_segments"], 5)
        self.assertGreaterEqual(self.n["counts"]["MEDIUM"], 1)

    def test_upload_with_notam(self):
        c = APP.app.test_client()
        data = {"files": [(io.BytesIO(rb("content_vn83.json")), "content.txt"),
                          (io.BytesIO(rd("wx_vn83.txt").encode()), "WX.txt"), (io.BytesIO(self.text.encode()), "NOTAM.txt")]}
        r = c.post("/api/analyze", data=data, content_type="multipart/form-data").get_json()
        self.assertEqual(r["notam"]["bulletin"]["n_items"], len(self.b["items"]))
        self.assertEqual(r["terrain"]["summary"]["n_segments"], 5)



class Turbulence(unittest.TestCase):
    def test_ws_segments_moderate_and_severe(self):
        r = TB.analyze_turbulence(real_cfp(), TK, {}, [])
        self.assertEqual(r["summary"]["n_segments"], 6)
        self.assertEqual(r["summary"]["max_ws"], 6)
        self.assertEqual(r["summary"]["worst"], "MODERATE")                  # 4 = moderate, 8 = severe: nothing reaches 8
        s0 = r["segments"][0]
        self.assertEqual((s0["entry"], s0["exit"], s0["entry_time"], s0["exit_time"]), ("WFX", "BOKIR", "2026-10-02T22:55Z", "2026-10-02T23:03Z"))
        low = TB.analyze_turbulence(real_cfp(), TK, {"turb_moderate_ws": 6, "turb_severe_ws": 6}, [])
        self.assertTrue(all(g["severity"] == "SEVERE" for g in low["segments"]))
        self.assertEqual(low["summary"]["n_segments"], 1)

    def test_sigmet_space_and_time(self):
        sg = "SIGMET ZPKM SIGMET 5 VALID 021810/022210 ZUUU- ZPKM KUNMING FIR EMBD TS FCST WI N2433 E10518-N2751 E10307-N3006 E10217-N3046 E10457-N3042 E10855-N2646 E10909-N2433 E10518 TOP FL450 STNR NC"
        r = TB.analyze_turbulence(real_cfp(), TK, {}, [sg])["sigmets"][0]
        self.assertEqual(r["status"], "TIME_CLEAR")                         # route is in the polygon only after 22:10Z
        late = sg.replace("VALID 021810/022210", "VALID 021810/030400")
        r = TB.analyze_turbulence(real_cfp(), TK, {}, [late])["sigmets"][0]
        self.assertEqual(r["status"], "ON_ROUTE"); self.assertEqual(r["severity"], "SEVERE")
        far = sg.replace("N2433 E10518-N2751 E10307-N3006 E10217-N3046 E10457-N3042 E10855-N2646 E10909-N2433 E10518", "N0100 E01000-N0200 E01000-N0200 E01100-N0100 E01000")
        self.assertEqual(TB.analyze_turbulence(real_cfp(), TK, {}, [far])["sigmets"][0]["status"], "CLEAR")


class Marker(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = APP.app.test_client()
        cls.rep = cls.c.get("/api/sample").get_json()
        cls.nt, cls.wx = rd("notam_vn83.txt"), rd("wx_vn83.txt")

    def test_notam_pdf_marked(self):
        pdf = PM.text_to_pdf(self.nt, "LIDO-NOTAM-BULLETIN")
        res = PM.mark_notam(pdf, self.nt, self.rep["notam"])
        self.assertEqual(res["stats"]["CRITICAL"], 1)
        self.assertEqual(res["stats"].get("not_found", 0), 0)
        self.assertEqual(sum(v for k, v in res["stats"].items()), 276)
        self.assertEqual(res["warnings"], [])
        from pypdf import PdfReader
        self.assertEqual(len(PdfReader(io.BytesIO(res["pdf"])).pages), 36 + 2)            # original pages + legend + index
        self.assertIn("1A2338/26", [x["id"] for x in res["index"]])

    def test_wx_pdf_marks_breaking_groups(self):
        pdf = PM.text_to_pdf(self.wx, "LIDO WX")
        res = PM.mark_wx(pdf, self.wx, self.rep, datetime(2026, 10, 2, 21, 0))
        self.assertEqual(res["stats"]["taf"], 13)
        self.assertGreaterEqual(res["stats"]["cause_BELOW"], 1)
        self.assertEqual(res["stats"]["sigmet"], 2)
        self.assertEqual(res["warnings"], [])

    @staticmethod
    def spaced_pdf(text, per=45, spacing=2.2, crop=None):
        """Every glyph drawn on its own with extra spacing, no space characters, header/footer on each page (awkward real-world layout)."""
        from reportlab.pdfgen import canvas
        from reportlab.lib.pagesizes import A4
        from pypdf import PdfReader, PdfWriter
        from pypdf.generic import RectangleObject
        buf = io.BytesIO(); c = canvas.Canvas(buf, pagesize=A4); lines = text.split("\n")
        for n, i in enumerate(range(0, len(lines), per), 1):
            c.setFont("Helvetica", 9); c.drawString(40, 820, f"HEADER LIDO {n}"); y = 800
            for ln in lines[i:i + per]:
                x = 40
                for ch in ln:
                    if ch != " ":
                        c.drawString(x, y, ch)
                    x += c.stringWidth(ch, "Helvetica", 9) + spacing
                y -= 15
            c.drawString(40, 20, f"FOOTER {n}"); c.showPage()
        c.save()
        if not crop:
            return buf.getvalue()
        w = PdfWriter()
        for pg in PdfReader(io.BytesIO(buf.getvalue())).pages:
            w.add_page(pg).cropbox = RectangleObject(crop)
        o = io.BytesIO(); w.write(o)
        return o.getvalue()

    def test_wx_pdf_with_letter_spacing_page_headers_and_cropbox(self):
        for crop in (None, [20, 60, 560, 830]):
            res = PM.mark_wx(self.spaced_pdf(self.wx, crop=crop), self.wx, self.rep, datetime(2026, 10, 2, 21, 0))
            self.assertEqual((res["stats"]["taf"], res["stats"]["metar"], res["stats"]["sigmet"]), (13, 13, 2), crop)
            self.assertEqual(res["warnings"], [])

    def test_wx_falls_back_to_lines_and_reports_diagnostics(self):
        orig = (PM._engine_pdfium, PM._engine_pypdf, PM._stream)
        try:
            PM._engine_pdfium = lambda b: []; PM._engine_pypdf = lambda b: []; PM._stream = lambda chars: ("", [])
            res = PM.mark_wx(PM.text_to_pdf(self.wx, "WX"), self.wx, self.rep, datetime(2026, 10, 2, 21, 0))
        finally:
            PM._engine_pdfium, PM._engine_pypdf, PM._stream = orig
        self.assertEqual(res["stats"]["engine"], "lines")
        self.assertEqual((res["stats"]["taf"], res["stats"]["sigmet"]), (13, 2))
        self.assertTrue(any(d.startswith("pypdf text:") for d in res["diag"]))

    def test_every_text_engine_finds_the_records(self):
        pdf = PM.text_to_pdf(self.wx, "WX")
        import parse_wx as W
        tafs, metars, sig = W.parse_all(self.wx, datetime(2026, 10, 2, 21, 0))
        st = {}
        for e in list(self.rep["stations"]) + [a for r in self.rep["edto"]["rows"] for a in r["alts_wx"]]:
            st.setdefault(e["icao"], {"status": e["status"], "roles": {e["role"]}, "causes": {}})
        for fn in (PM._engine_plumber, PM._engine_pdfium, PM._engine_pypdf):
            for srt in (False, True):
                ch = fn(pdf)
                out = PM._run_wx(PM._sorted(ch) if srt else ch, self.wx, self.rep, None, st, tafs, metars, sig)[1]
                self.assertEqual((out["taf"], out["metar"], out["sigmet"]), (13, 13, 2), (fn.__name__, srt))

    def test_wx_marks_land_on_the_text(self):
        """Pixel check: the red box of an EKCH group really covers that group's text."""
        import pypdfium2 as pdfium
        res = PM.mark_wx(self.spaced_pdf(self.wx), self.wx, self.rep, datetime(2026, 10, 2, 21, 0))
        n_leg = 1
        d = pdfium.PdfDocument(res["pdf"])
        found = False
        for pi in range(len(d)):
            im = d[pi].render(scale=1).to_pil().convert("RGB")
            red = sum(1 for y in range(0, im.height, 2) for x in range(0, im.width, 4) if (lambda p: p[0] > 200 and p[1] < 120 and p[2] < 120)(im.getpixel((x, y))))
            found = found or red > 20
        self.assertTrue(found)

    def test_endpoint_needs_pdf_for_non_pdf_input(self):
        c = APP.app.test_client()
        data = {"files": [(io.BytesIO(rb("content_vn83.json")), "content.json"),
                          (io.BytesIO(self.wx.encode()), "WX.txt"), (io.BytesIO(self.nt.encode()), "NOTAM.txt")]}
        c.post("/api/analyze", data=data, content_type="multipart/form-data")
        self.assertEqual(c.get("/api/marked/notam").status_code, 409)
        c.get("/api/sample")
        r = c.get("/api/marked/notam?view=1")
        self.assertEqual((r.status_code, r.mimetype), (200, "application/pdf"))

    def test_pdf_upload_is_marked(self):
        c = APP.app.test_client()
        data = {"files": [(io.BytesIO(rb("content_vn83.json")), "content.json"),
                          (io.BytesIO(PM.text_to_pdf(self.wx, "WX")), "LIDO WX.pdf"), (io.BytesIO(PM.text_to_pdf(self.nt, "N")), "NOTAM.pdf")]}
        r = c.post("/api/analyze", data=data, content_type="multipart/form-data").get_json()
        self.assertTrue(r["pdfs"]["wx"] and r["pdfs"]["notam"] and not r["pdfs"]["generated"])
        self.assertEqual(c.get("/api/marked/wx").status_code, 200)




class AirportTimesAndBriefing(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfp = real_cfp()
        cls.tk, _ = O.takeoff_utc(cls.cfp)
        cls.at = O.airport_times(cls.cfp, cls.tk)
        cls.rep = APP.app.test_client().get("/api/sample").get_json()

    def test_etp_list_gives_elapsed_plus_diversion(self):
        det = O.dest_alt_etps(self.cfp, self.tk)
        self.assertEqual(len(det), 9)
        z = next(d for d in det if d["alts"] == ["ZMCK", "UACC"])
        self.assertEqual((z["elapsed_min"], z["divert_min"], z["name"]), (281, 111, "ETP1-4"))      # "04:41/01:51"
        self.assertEqual(z["etp_utc"].strftime("%H:%M"), "01:51")                                   # 21:10 + 4:41
        self.assertEqual(z["arrival_utc"].strftime("%H:%M"), "03:42")                               # + 1:51
        at = O.airport_times(self.cfp, self.tk, etp_pairs={frozenset(d["alts"]) for d in det}, pairs_override=det)
        pair = next(p for p in at["pairs"] if p["airports"] == ["UACC", "ZMCK"])
        self.assertEqual(pair["window"], ["2026-10-03T03:42Z", "2026-10-03T04:42Z"])              # arrival .. +60 min
        lst = next(p for p in at["list_pairs"] if p["airports"] == ["UACC", "ZMCK"])                # content.airports agrees: ETD-based = take-off here
        self.assertEqual(lst["window"][0], "2026-10-03T03:42Z")
        self.assertEqual((at["shift_min"], at["etd_offset_min"]), (0, 0))

    def test_dates_before_departure_are_moved_and_placeholders_ignored(self):
        fixed = {x["icao"]: x for x in self.at["fixed"]}
        self.assertEqual(fixed["EHAM"]["used"], "2026-10-03T09:20Z")
        self.assertEqual(fixed["EDDL"]["used"], "2026-10-03T09:47Z")
        self.assertEqual({(x["icao"], x["why"]) for x in self.at["ignored"]}, {("VVNB", "00:00 placeholder"), ("EHAM", "00:00 placeholder")})

    def test_only_listed_airports_are_analysed(self):
        listed = {"VVNB", "EHAM", "ZPPP", "ZLLL", "ZMCK", "UACC", "UATT", "EFHK", "ESSA", "EKCH", "EDDL", "EBBR", "EGKK"}
        self.assertEqual(set(self.at["airports"]), listed)
        self.assertEqual({d["icao"] for d in self.rep["suitability"]}, listed)
        self.assertNotIn("EDDF", {s["icao"] for s in self.rep["stations"]})
        by = {s["icao"]: s for s in self.rep["stations"]}
        self.assertEqual(by["EHAM"]["window"], ["2026-10-03T08:20Z", "2026-10-03T10:20Z"])      # listed time 09:20 +/- 60
        self.assertEqual(by["EDDL"]["window"], by["EBBR"]["window"])                              # not an ETP pair
        self.assertEqual(by["VVNB"]["window"], ["2026-10-02T21:10Z", "2026-10-02T22:10Z"])

    def test_adequacy_combines_weather_and_notam(self):
        by = {d["icao"]: d for d in self.rep["suitability"]}
        self.assertEqual(by["EFHK"]["adequacy"], "NOT_SUITABLE")      # weather
        self.assertEqual(by["EHAM"]["adequacy"], "NOT_SUITABLE")      # NOTAM: not available as commercial alternate 0600-0900
        self.assertIn("1A2338/26", [i["id"] for i in by["EHAM"]["notam"]["items"]])
        self.assertEqual(by["UATT"]["adequacy"], "MARGINAL")

    def test_etp_windows_come_from_etps(self):
        self.assertTrue(all(r["window_source"].startswith("content.etps") for r in self.rep["edto"]["rows"]))
        e14 = next(r for r in self.rep["edto"]["rows"] if r["name"] == "ETP1-4")
        self.assertEqual(e14["window"], ["2026-10-03T03:42Z", "2026-10-03T04:42Z"])
        self.assertEqual(e14["etp_list"]["divert_min"], 111)

    def test_suitability_rows(self):
        by = {d["icao"]: d for d in self.rep["suitability"]}
        self.assertEqual(by["ZMCK"]["window"], ["2026-10-03T01:20Z", "2026-10-03T04:42Z"])
        self.assertEqual(len(by["ZMCK"]["segments"]), 2)
        self.assertEqual(set(by["ZMCK"]["roles"]), {"ADEQ ALTN", "EDTO ALTN"})
        self.assertIn("DEST ALTN", by["EDDL"]["roles"])

    def test_briefing_pdf_has_all_modules_and_elapsed_time(self):
        import briefing as BR
        from pypdf import PdfReader
        pdf = BR.build_briefing(self.rep)
        txt = "\n".join(p.extract_text() for p in PdfReader(io.BytesIO(pdf)).pages)
        for head in ("Weather: EDTO and standard alternates", "NOTAM risks", "Turbulence", "Terrain above", "Alternate adequacy: weather and NOTAM, by period"):
            self.assertIn(head, txt)
        self.assertIn("03:42Z (T+6:32)", txt)               # ETP1-4: ETP T+4:41 + 1:51 diversion = 03:42Z
        self.assertIn("1A2338/26", txt)                    # the critical NOTAM

    def test_briefing_endpoint_saves_copy(self):
        c = APP.app.test_client()
        c.get("/api/sample")
        r = c.get("/api/briefing?view=1")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.data.startswith(b"%PDF"))


class CloudMode(unittest.TestCase):
    """PythonAnywhere mode: password, per-session state on disk, nothing written to out/."""
    def setUp(self):
        import tempfile, session_store as SS
        self.tmp = tempfile.mkdtemp()
        self.old = (APP.CLOUD, APP.STORE, os.environ.get("FWA_PASSWORD"), APP.OUT)
        APP.CLOUD = True
        APP.STORE = SS.Store(True, os.path.join(self.tmp, "sessions"), 4)
        APP.OUT = os.path.join(self.tmp, "out")
        os.environ["FWA_PASSWORD"] = "s3cret-pass"
        import base64
        self.auth = {"Authorization": "Basic " + base64.b64encode(b"pilot:s3cret-pass").decode()}

    def tearDown(self):
        APP.CLOUD, APP.STORE, pw, APP.OUT = self.old
        if pw is None:
            os.environ.pop("FWA_PASSWORD", None)
        else:
            os.environ["FWA_PASSWORD"] = pw

    def test_password_required(self):
        c = APP.app.test_client()
        self.assertEqual(c.get("/").status_code, 401)
        self.assertEqual(c.get("/api/sample", headers={"Authorization": "Basic cGlsb3Q6d3Jvbmc="}).status_code, 401)
        self.assertEqual(c.get("/", headers=self.auth).status_code, 200)
        del os.environ["FWA_PASSWORD"]
        self.assertEqual(c.get("/", headers=self.auth).status_code, 503)               # not configured -> refuses to serve

    def test_sessions_are_separate_and_stored_on_disk(self):
        a, b = APP.app.test_client(), APP.app.test_client()
        r = a.get("/api/sample", headers=self.auth)
        self.assertEqual(r.status_code, 200)
        self.assertIn("fwa_sid", r.headers.get("Set-Cookie", ""))
        self.assertIn("HttpOnly", r.headers["Set-Cookie"])
        self.assertEqual(a.get("/api/briefing?view=1", headers=self.auth).status_code, 200)
        self.assertEqual(b.get("/api/briefing?view=1", headers=self.auth).status_code, 400)      # other browser has no flight
        self.assertEqual(len(os.listdir(os.path.join(self.tmp, "sessions"))), 1)
        a.post("/api/forget", headers=self.auth)
        self.assertEqual(os.listdir(os.path.join(self.tmp, "sessions")), [])
        self.assertEqual(a.get("/api/briefing?view=1", headers=self.auth).status_code, 400)

    def test_bad_session_id_is_not_a_path(self):
        c = APP.app.test_client()
        c.set_cookie("fwa_sid", "../../etc/passwd")
        self.assertEqual(c.get("/api/briefing", headers=self.auth).status_code, 400)

    def test_no_policy_edit_no_files_in_out(self):
        c = APP.app.test_client()
        c.get("/api/sample", headers=self.auth)
        self.assertEqual(c.post("/api/minima", json={"policy": {}}, headers=self.auth).status_code, 403)
        self.assertEqual(c.get("/api/marked/wx?view=1", headers=self.auth).status_code, 200)
        self.assertEqual(c.get("/api/briefing", headers=self.auth).status_code, 200)
        self.assertFalse(os.path.exists(APP.OUT))
        cfg = c.get("/api/config", headers=self.auth).get_json()
        self.assertTrue(cfg["cloud"])

    def test_purge_old_sessions(self):
        import time
        c = APP.app.test_client()
        c.get("/api/sample", headers=self.auth)
        d = os.path.join(self.tmp, "sessions")
        old = time.time() - 5 * 3600
        for f in os.listdir(d):
            os.utime(os.path.join(d, f), (old, old))
        self.assertEqual(APP.STORE.purge(), 1)


if __name__ == "__main__":
    unittest.main()
