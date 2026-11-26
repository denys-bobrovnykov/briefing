# Flight Weather Assistant - Weather/EDTO, NOTAM risks, Turbulence, Terrain, marked PDFs

Runs on your Windows PC (fully offline) or, optionally, on PythonAnywhere. No AI / language model is used anywhere.

## Inputs (only these three)
1. **Flight-plan content file** - the reduced JSON with 4 keys (`.json` or `.txt`, UTF-8 or UTF-16):
   `airports` (airport + flightTime), `cfpWaypoints`, `etps`, `cfpWindInformation`.
2. **LIDO WX PDF** (TAF / METAR / SIGMET).
3. **LIDO NOTAM PDF** (bulletin).

The OFP PDF and the full `cfpObject` are no longer needed (an old full `cfpObject` export is still accepted and reduced to the same four
keys on load). Settings next to the drop zone: flight number, aircraft type (wingspan checks in NOTAMs), EDTO rule time (default 180 min),
taxi-to-take-off minutes (default 0), departure date (only if `airports` has no entry for the departure aerodrome).
Weather and NOTAM are optional: without WX you still get NOTAM, turbulence and terrain.

## Run on Windows
Double-click `run.bat` (first start creates a venv and installs 4 small packages, needs internet once). Chrome opens
http://127.0.0.1:8765.
PDFs you open from the app are also saved in the `out` folder.

## How the content file is read (`content.py`)
* **Route**: `cfpWaypoints` with `alternate: false`; `wptTypeNumber` 0 = waypoint, 2 = FIR marker, 1 = RVSM marker. Waypoints with `alternate: true`
  are the route to the destination alternate and are left out of terrain/turbulence.
* **Departure / destination**: departure = first waypoint (EHAM/36L -> EHAM); destination = first alternate-route waypoint (VVNB/11L -> VVNB).
* **Date and T+0**: waypoints carry clock times only. The date is that of the departure aerodrome's entry in `airports` at the first waypoint
  time (EHAM 15:00 -> 2026-11-07). **T+0 = first waypoint time + the taxi setting.** `airports` and `etps` are ETD-based (ETD + elapsed + diversion
  = the listed time), so keep taxi = 0 unless your waypoint times already start after taxi.
* **ETPs** (`etps`): `etp "00:23/00:19"` = 23 min after take-off, 19 min diversion; arrival at the alternate = take-off + elapsed + diversion,
  needed from that arrival for 60 min. ETP points are named after the nearest SETPn/ETPn waypoint (within 30 NM).
* **EDTO or standard**: a pair whose diversion time is **longer than 60 min** (`edto_threshold_min`, Minima & policy) is checked as **EDTO ALTN**
  (SPA.ETOPS.115 planning minima, coverage "one alternate open"); 60 min or less = **ADEQ ALTN** (open only). Margin = EDTO rule time minus diversion.
  EHAM-VVNB sample: all 11 SETPs are 19-59 min, so there is no EDTO point on that leg.
* **Airports**: only those in `airports`. Single airport at the departure ETD = DEP (ETD to +60 min); other singles = time +/- 60 min
  (destination, destination alternates). Entries dated before departure (EHAM-VVNB: VVNB 02:10, VVCI 02:37, VVDN 03:10 listed 7 Nov) have a wrong
  date: clock time kept, moved to the next day. 00:00 entries are placeholders.
* **Not in the file**: runway, approach type, ASC weather periods, EDTO table scenarios (DX/DC), crew. Planning minima therefore come from `minima.json`
  (unknown approach treated as the policy setting, default NPA); enter real minima per airport on the Minima & policy tab.

## What is computed in code (not by the model)
Take-off time, ETP times, windows, TAF/METAR parsing, conditions versus planning minima, crosswind (advisory), NOTAM triage, turbulence from the
wind-shear index, terrain from MORA, adequacy (weather + NOTAM), briefing PDF, marked PDFs. There is no language model: every status, time and text comes from rules.

## Modules
* **1 Weather / EDTO** (`check_alternates.py`, `rules.py`, `parse_wx.py`): ETP table, per-alternate adequacy table, departure/destination/alternates.
* **2 NOTAM** (`notam.py`): every item checked against the windows of each role the aerodrome has; schedules, runway/reciprocal, approach, wingspan
  limit, area NOTAMs against the route (time and vertical limits). Severity is keyword triage: read the original for MEDIUM and above.
* **3 Turbulence** (`turbulence.py`): wind-shear index `ws` per waypoint, >= 4 moderate, >= 8 severe (editable); runs of flagged legs with entry/exit
  waypoint and time, peak ws, FL, FIR. A shear index is not a turbulence forecast (no SIGWX/GTG); SIGMETs in the WX bundle are checked in space and time.
* **4 Terrain** (`terrain.py`): estimated as leg MORA minus 1000 ft (MORA <= 6000 ft) or 2000 ft; an upper bound, not an elevation. `P10`-style
  MORA values are not numbers and are skipped.
* **Marked PDFs** (`pdfmark.py`): colour-marked copies of the WX and NOTAM PDFs with legend and index. Image-only PDFs cannot be marked.
* **Briefing guide** (`briefing.py`): one PDF with all four modules and every UTC time followed by `(T+h:mm)`.

## Optional: deploy on PythonAnywhere
1. Upload the project folder (zip, then unzip in a Bash console) to `/home/<user>/vn83_weather`.
2. Bash console: `cd vn83_weather && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt`.
3. Web tab -> add a web app (manual configuration, same Python version as the venv). Virtualenv: `/home/<user>/vn83_weather/.venv`.
4. Open the WSGI file and put the snippet from `wsgi.py` in it, with your own long random `FWA_PASSWORD` (the app refuses to serve without it).
5. Reload. Open the site over **https** (PythonAnywhere provides it); the browser asks for user `pilot` and the password.

Hosted mode (`FWA_MODE=cloud`, set by `wsgi.py`): password on every request; each browser gets a random session id; its flight data is stored in
`sessions/` and deleted after 4 h (`FWA_SESSION_TTL_H`) or at once with "Delete my data now"; no PDFs are written to disk; the policy editor is read-only (settings are shared by all users; edit `minima.json`
on the server). Remember: LIDO WX/NOTAM files are licensed content and the file lives on a third-party server while the session lasts; free accounts
have limited CPU seconds and no outbound internet except allow-listed sites.

## Check before relying on it
* `minima.json` defaults are placeholders: enter real DA/H and RVR per alternate and tick Confirmed.
* EDTO alternate increments follow SPA.ETOPS.115 Table 1; destination-alternate planning increments are from memory: verify against your OM-A.
* The marker has been tested on PDFs generated from text extracts, not on your real LIDO PDFs; if a TAF or NOTAM is not found, the legend page warns.
* Decision support, not an approved dispatch tool.

## Tests
`python -m unittest discover -s tests` (61 tests; samples: `sample/content_vn83.json` with WX/NOTAM text for the same flight, and
`sample/content_eham_vvnb.json` - the 07 Nov 2026 EHAM-VVNB leg, which has no matching WX/NOTAM files here).
