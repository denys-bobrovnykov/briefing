"""Planning-minima rules. Pure functions, no I/O except load_minima().

Sources / status of each rule (shown in the UI so nothing is silently assumed):
  EDTO alternate  : EASA Part-SPA SPA.ETOPS.115 Table 1  -> VERIFIED against the regulation text
                    precision  : ceiling DA/H + 200 ft, RVR/VIS + 800 m
                    non-prec / circling : ceiling MDA/H + 400 ft, VIS + 1500 m
  Dest alt / ERA  : EASA CAT.OP.MPA.182 style table      -> NOT VERIFIED (from memory), configurable
                    CAT I   : DA/H + 200 ft, RVR + 400 m
                    NPA     : MDA/H + 200 ft, VIS + 1000 m
                    circling: circling minima
  Destination     : landing minima for the approach, no increment (visibility only).
  Departure       : take-off visibility from policy.takeoff_vis_m.
Your operator (CAAV) manual (OM-A) governs - confirm before relying on the results.
"""
from __future__ import annotations

import copy
import json
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_PATH = os.path.join(HERE, "minima.json")


def load_minima(path: str | None = None) -> dict:
    with open(path or DEFAULT_PATH, encoding="utf-8") as f:
        return json.load(f)


def merge_minima(base: dict, override: dict | None) -> dict:
    """Shallow-recursive merge so the UI can post a partial document."""
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = merge_minima(out[k], v)
        else:
            out[k] = v
    return out


def classify_approach(text: str | None, unknown_as: str = "npa") -> tuple[str, bool]:
    """OFP approach string -> (class, guessed). class in cat3 cat2 cat1 npa circling none."""
    t = (text or "").upper().replace(" ", "")
    if not t:
        return unknown_as, True
    if "TKOF" in t:
        return "none", False
    if "CAT3" in t or "CATIII" in t:
        return "cat3", False
    if "CAT2" in t or "CATII" in t:
        return "cat2", False
    if "CAT1" in t or "ILS" in t or "CATI" in t:
        return "cat1", False
    if "CIRC" in t:
        return "circling", False
    if re.search(r"LOC|VOR|NDB|SRE|RNAV|RNP|DME|GLS|LNAV|VNAV", t):
        return "npa", False
    return unknown_as, True


def authorised(minima: dict, icao: str, cls: str) -> dict:
    """DA/H and RVR/VIS for the class at this airport; flags placeholders."""
    ap = minima.get("airports", {}).get(icao, {})
    own = ap.get(cls)
    base = own or minima["defaults"][cls]
    return {"h_ft": base["h_ft"], "vis_m": base["vis_m"],
            "assumed": not (own and ap.get("confirmed", False))}


def requirement(role: str, icao: str, approach: str, minima: dict) -> dict:
    """Planning requirement for one station in one role.

    Returns {ceiling_ft, vis_m, basis, verified, assumed, class, auth, guessed_class} or
    {none: True, ...} when the role has no weather requirement.
    """
    pol = minima["policy"]
    cls, guessed = classify_approach(approach, pol.get("unknown_approach_as", "npa"))
    if role == "ADEQ ALTN":
        return {"none": True, "basis": "Adequate aerodrome - must be open, no weather minima", "class": cls}
    if role == "DEP":
        return {"ceiling_ft": None, "vis_m": pol["takeoff_vis_m"], "class": "tkof", "verified": False,
                "assumed": True, "guessed_class": False, "auth": None,
                "basis": f"Take-off visibility {pol['takeoff_vis_m']} m (policy.takeoff_vis_m, placeholder)"}
    if cls == "none":
        cls, guessed = pol.get("unknown_approach_as", "npa"), True

    # CAT II/III planning basis
    plan_cls = cls
    if role in ("EDTO ALTN", "DEST ALTN", "FUEL ERA") and cls in ("cat2", "cat3") \
            and pol.get("cat2_planning_basis", "cat1") == "cat1":
        plan_cls = "cat1"
    auth = authorised(minima, icao, plan_cls)
    prec = plan_cls in ("cat1", "cat2", "cat3")

    if role == "EDTO ALTN":
        ceil = auth["h_ft"] + (200 if prec else 400)
        vis = auth["vis_m"] + (800 if prec else 1500)
        basis, verified = "SPA.ETOPS.115 Table 1: " + ("precision DA/H+200 ft, RVR/VIS+800 m" if prec
                                                       else "non-precision/circling MDA/H+400 ft, VIS+1500 m"), True
    elif role in ("DEST ALTN", "FUEL ERA"):
        if plan_cls == "circling":
            ceil, vis = auth["h_ft"], auth["vis_m"]
            basis = "Circling minima (no increment)"
        elif prec:
            ceil, vis = auth["h_ft"] + 200, auth["vis_m"] + 400
            basis = "Dest-alternate table (UNVERIFIED): precision DA/H+200 ft, RVR+400 m"
        else:
            ceil, vis = auth["h_ft"] + 200, auth["vis_m"] + 1000
            basis = "Dest-alternate table (UNVERIFIED): NPA MDA/H+200 ft, VIS+1000 m"
        verified = False
    elif role == "DEST":
        ceil = None if prec else auth["h_ft"]
        vis = auth["vis_m"]
        basis, verified = "Landing minima of the planned approach (no increment)", False
    else:
        return {"none": True, "basis": f"No rule for role {role}", "class": cls}

    if plan_cls != cls:
        basis += f" [CAT II/III planned on {plan_cls.upper()} minima]"
    return {"ceiling_ft": ceil, "vis_m": vis, "basis": basis, "verified": verified,
            "assumed": auth["assumed"], "class": cls, "plan_class": plan_cls,
            "guessed_class": guessed, "auth": auth}
