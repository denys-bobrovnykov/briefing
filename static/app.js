"use strict";
// Offline UI. No external assets. All statuses come from the server.

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
// Elapsed time from take-off: set by render(); every UTC time shown carries "T+h:mm".
let TK = null;
const parseZ = (iso) => Date.parse(iso.slice(0, 16).replace(" ", "T") + ":00Z");
const tplus = (iso) => {
  if (!iso || TK == null) return "";
  const m = Math.round((parseZ(iso) - TK) / 60000), a = Math.abs(m);
  return `T${m < 0 ? "-" : "+"}${Math.floor(a / 60)}:${String(a % 60).padStart(2, "0")}`;
};
const rawHm = (iso) => (iso ? iso.slice(11, 16) + "Z" : "");
const hhmm = (iso) => (iso ? rawHm(iso) + (TK == null ? "" : " (" + tplus(iso) + ")") : "");
const dhm = (iso) => (iso ? iso.slice(8, 10) + "/" + rawHm(iso) + (TK == null ? "" : " (" + tplus(iso) + ")") : "");
const emm = (m) => (m == null ? "" : `T+${Math.floor(m / 60)}:${String(m % 60).padStart(2, "0")}`);
const pill = (s) => `<span class="pill ${esc(s)}">${esc(String(s).replace("_", " "))}</span>`;
const fmtReq = (r) => {
  if (!r) return "";
  if (r.none) return "open only";
  const c = r.ceiling_ft == null ? "-" : r.ceiling_ft + " ft";
  const v = r.vis_m == null ? "-" : r.vis_m + " m";
  return `${c} / ${v}${r.assumed ? " <span title='built on placeholder minima'>*</span>" : ""}`;
};

let report = null;
let picked = [];
let minima = null;

// ---------- tabs ----------
$("tabs").addEventListener("click", (e) => {
  const b = e.target.closest("button[data-tab]");
  if (!b) return;
  document.querySelectorAll("#tabs button").forEach((x) => x.classList.toggle("on", x === b));
  document.querySelectorAll(".tab").forEach((t) => (t.hidden = t.id !== "tab-" + b.dataset.tab));
  if (b.dataset.tab === "set") loadMinima();
});

// ---------- loading ----------
function setPicked(files) {
  picked = [...files];
  $("picked").textContent = picked.map((f) => f.name).join("  |  ");
  $("run").disabled = picked.length === 0;
}
$("pick").onclick = () => $("files").click();
$("files").onchange = (e) => setPicked(e.target.files);
const drop = $("drop");
["dragenter", "dragover"].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.add("over"); }));
["dragleave", "drop"].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.remove("over"); }));
drop.addEventListener("drop", (e) => setPicked(e.dataTransfer.files));

async function api(url, opt) {
  const r = await fetch(url, opt);
  let j = null;
  try { j = await r.json(); } catch (_) { /* non-JSON */ }
  if (!r.ok) throw new Error((j && j.error) || r.status + " " + r.statusText);
  return j;
}
function busy(on, text) {
  ["run", "sample", "savemin"].forEach((id) => { if ($(id)) $(id).disabled = on || (id === "run" && !picked.length); });
  $("msg").textContent = text || "";
}
async function load(promise) {
  busy(true, "Analysing...");
  try { render(await promise); $("msg").textContent = ""; }
  catch (e) { $("msg").textContent = "Error: " + e.message; }
  finally { busy(false, $("msg").textContent); }
}
const SET_IDS = ["flight", "aircraft", "edto_rule_min", "taxi_min", "departure_date"];
function saveSettings() { try { localStorage.setItem("fwa_settings", JSON.stringify(Object.fromEntries(SET_IDS.map((k) => [k, $("set_" + k).value])))); } catch (_) { /* private mode */ } }
function restoreSettings() {
  try { const o = JSON.parse(localStorage.getItem("fwa_settings") || "{}"); SET_IDS.forEach((k) => { if (o[k] != null && $("set_" + k)) $("set_" + k).value = o[k]; }); } catch (_) { /* none */ }
}
SET_IDS.forEach((k) => $("set_" + k).addEventListener("change", saveSettings));
$("run").onclick = () => {
  const fd = new FormData();
  picked.forEach((f) => fd.append("files", f, f.name));
  SET_IDS.forEach((k) => fd.append(k, $("set_" + k).value));
  saveSettings();
  load(api("/api/analyze", { method: "POST", body: fd }));
};
let CONFIG = { cloud: false, aircraft: [], minima_editable: true };
async function loadConfig() {
  try { CONFIG = await api("/api/config"); } catch (_) { /* keep defaults */ }
  $("aclist").innerHTML = (CONFIG.aircraft || []).map((a) => `<option value="${esc(a)}">`).join("");
  restoreSettings();
  if ($("set_edto_rule_min") && !$("set_edto_rule_min").value) $("set_edto_rule_min").value = (CONFIG.settings || {}).edto_rule_min || 180;
  if ($("set_taxi_min") && !$("set_taxi_min").value) $("set_taxi_min").value = (CONFIG.settings || {}).taxi_min || 0;
  document.body.classList.toggle("cloud", !!CONFIG.cloud);
  $("cloudnote").hidden = !CONFIG.cloud;
}
if ($("forget")) $("forget").onclick = async () => { await api("/api/forget", { method: "POST" }); location.reload(); };
$("sample").onclick = () => load(api("/api/sample"));

// ---------- render ----------
function render(r) {
  report = r;
  $("empty").hidden = true;
  $("result").hidden = false;
  const f = r.flight;
  TK = f.takeoff_utc ? parseZ(f.takeoff_utc) : null;
  $("brief").disabled = false;
  $("flightline").textContent =
    `${f.flight || ""} ${f.from}-${f.to}  |  ETD ${f.etd_utc}Z, take-off ${rawHm(f.takeoff_utc)} = T+0:00 (${f.takeoff_source})  |  dest ALTN ${f.dest_alternate || "-"}  |  EDTO ${f.edto_rule_min || "-"} min`;

  const c = { NOT_SUITABLE: 0, MARGINAL: 0, SUITABLE: 0, INFO: 0, NO_FORECAST: 0 };
  (r.suitability && r.suitability.length ? r.suitability.map((d) => d.adequacy) : r.stations.map((d) => d.status)).forEach((k) => { c[k] = (c[k] || 0) + 1; });
  $("kpis").innerHTML =
    kpi("Airports not suitable (WX + NOTAM)", c.NOT_SUITABLE, c.NOT_SUITABLE ? "bad" : "ok") +
    kpi("Airports marginal", c.MARGINAL, c.MARGINAL ? "warn" : "ok") +
    kpi("Airports suitable", c.SUITABLE, "ok") +
    kpi("Info only", c.INFO, "") +
    kpi("No forecast", c.NO_FORECAST, c.NO_FORECAST ? "warn" : "");

  const w = $("warnings");
  w.hidden = !r.warnings.length;
  w.innerHTML = "<h2>Check</h2>" + r.warnings.map((x) => `<div>&bull; ${esc(x)}</div>`).join("");

  $("findings").innerHTML = r.findings.length
    ? r.findings.map(findingHtml).join("")
    : "<div class='sub'>No unsuitable or marginal windows found.</div>";

  $("rulemin").textContent = f.edto_rule_min ? `(rule time ${f.edto_rule_min} min)` : "";
  renderEtp(r.edto.rows);
  renderSuit(r);
  renderStations(r.stations);

  $("sigbody").innerHTML = r.sigmets.length ? r.sigmets.map((s) => `<p>${esc(s)}</p>`).join("") : "<span class='sub'>None in the bundle.</span>";
  const a = r.assumptions;
  $("assumebody").innerHTML =
    list("Planning minima still on placeholder values (airports)", a.minima_placeholder_airports.join(", ")) +
    list("Unverified rules", a.unverified_rules) +
    list("Verified rules", a.verified_rules);
  renderNotam(r.notam);
  renderTerrain(r.terrain);
  renderTurb(r.turbulence);
  ["wx", "notam"].forEach((k) => { const m = $("mkmsg-" + k); if (m) m.textContent = r.pdfs && r.pdfs[k] ? (r.pdfs.generated ? "sample text turned into a PDF for the demo" : "") : "upload the original PDF to enable"; });
}
const kpi = (l, n, cls) => `<div class="kpi ${cls}"><b>${n}</b><span>${l}</span></div>`;
function list(title, v) {
  const items = Array.isArray(v) ? v : v ? [v] : [];
  if (!items.length) return "";
  return `<p><b>${esc(title)}</b></p><ul>${items.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>`;
}
function findingHtml(x) {
  const req = x.required || {};
  return `<div class="find ${esc(x.severity)}">
    <div class="t">${pill(x.severity)} ${esc(x.icao)} &middot; ${esc(x.role)} &middot; ${esc(x.where)} &middot; ${dhm(x.from)} &ndash; ${hhmm(x.to)}</div>
    <div>Forecast ${x.ceiling_ft == null ? "no ceiling" : "ceiling " + x.ceiling_ft + " ft"}, visibility ${x.vis_m ?? "-"} m
      ${req.ceiling_ft != null || req.vis_m != null ? `&mdash; planning minimum ${req.ceiling_ft ?? "-"} ft / ${req.vis_m ?? "-"} m` : ""}</div>
    <div class="f">${(x.causes || []).map(esc).join("<br>")}</div></div>`;
}

// timeline bar: coloured segments where the forecast is below minima inside the window
function bar(window, intervals) {
  if (!window) return "";
  const t0 = Date.parse(window[0]), t1 = Date.parse(window[1]), span = t1 - t0 || 1;
  const segs = (intervals || []).map((i) => {
    const a = Math.max(0, (Date.parse(i.from) - t0) / span), b = Math.min(1, (Date.parse(i.to) - t0) / span);
    const tip = `${i.level} ${hhmm(i.from)}-${hhmm(i.to)}: ${i.causes ? i.causes.join("; ") : ""}`;
    return `<i class="${esc(i.level)}" style="left:${(a * 100).toFixed(1)}%;width:${(Math.max(b - a, 0.02) * 100).toFixed(1)}%" title="${esc(tip)}"></i>`;
  });
  return `<div class="bar">${segs.join("")}</div>`;
}

function renderEtp(rows) {
  const head = "<tr><th>Point</th><th>ETP time</th><th>Diversion</th><th>Window</th><th>Cover</th><th>Status</th><th>Alternate</th><th>Role</th><th>Needs (ceil/vis)</th><th>Forecast worst</th><th>Timeline</th><th>Status</th></tr>";
  const body = rows.map((r) => {
    const pts = r.etp_all || [];
    const sc = pts.map((s) => `${esc(s.name)} ${emm(s.elapsed_min)} (${rawHm(s.etp_utc)})`).join("<br>");
    const dv = pts.map((s) => `${s.divert_min} min`).join("<br>");
    const n = r.alts_wx.length || 1;
    return r.alts_wx.map((a, i) => {
      const first = i === 0
        ? `<td rowspan="${n}"><b>${esc(r.name)}</b>${r.kind === "EDTO" ? "<span class='crit'>EDTO</span>" : ""}</td>
           <td rowspan="${n}">${sc}</td><td rowspan="${n}">${dv}</td>
           <td rowspan="${n}">${hhmm(r.window[0])}&ndash;${hhmm(r.window[1])}</td>
           <td rowspan="${n}">${esc(r.coverage)}</td><td rowspan="${n}">${pill(r.status)}</td>` : "";
      const w = a.worst || {};
      return `<tr>${first}<td><b>${esc(a.icao)}</b> <span class="sub">${esc(a.approach || "")}</span></td><td>${esc(a.role)}</td>
        <td>${fmtReq(a.req)}</td>
        <td>${w.ceiling_ft == null ? "-" : w.ceiling_ft + " ft"} / ${w.vis_m ?? "-"} m${(w.wx || []).length ? " " + esc(w.wx.join(" ")) : ""}${w.cb ? " CB" : ""}</td>
        <td>${bar(a.window, a.intervals)}</td><td>${pill(a.status)}${a.prob30 ? " <span class='sub'>PROB30</span>" : ""}</td></tr>`;
    }).join("");
  }).join("");
  $("etp").innerHTML = head + body;
}

function renderSuit(r) {
  const S = r.suitability || [], at = r.airports_times || {};
  const head = "<tr><th>Alternate</th><th>Role(s)</th><th>Needed from &ndash; until</th><th>Periods (ETP list: elapsed + diversion)</th><th>NOTAM in those windows</th><th>Adequacy<br>weather + NOTAM</th></tr>";
  const body = S.map((d) => {
    const segs = d.segments.map((g) => `<div>${esc(g.etp || g.role)}${g.pair.length ? " <span class='sub'>with " + esc(g.pair.join("/")) + "</span>" : ""}: ${hhmm(g.window[0])} &ndash; ${hhmm(g.window[1])} ${pill(g.status)}${g.etp_list ? `<div class="sub">ETP ${emm(g.etp_list.elapsed_min)} (${rawHm(g.etp_list.etp_utc)}) + diversion ${g.etp_list.divert_min} min = arrival ${rawHm(g.etp_list.arrival_utc)}</div>` : ""}</div>`).join("");
    const nt = d.notam || {};
    const nots = !nt.checked ? "<span class='sub'>no NOTAM file</span>"
      : nt.items.length ? nt.items.slice(0, 4).map((i) => `<div>${pill(i.severity)} <b>${esc(i.id)}</b> <span class='sub'>${esc(i.category)}</span></div>`).join("") + (nt.items.length > 4 ? `<div class='sub'>+${nt.items.length - 4} more</div>` : "")
      : "<span class='sub'>nothing medium or higher</span>";
    const why = (d.adequacy_why || []).length ? `<div class="sub">${d.adequacy_why.map(esc).join("; ")}</div>` : "";
    return `<tr><td><b>${esc(d.icao)}</b></td><td>${d.roles.map(esc).join(", ")}</td><td>${hhmm(d.window[0])}<br>&ndash; ${hhmm(d.window[1])}</td><td class="wrap">${segs}</td><td class="wrap">${nots}</td><td>${pill(d.adequacy)}${why}</td></tr>`;
  }).join("");
  $("suit").innerHTML = head + body;
  const fx = (at.fixed || []).map((x) => `${x.icao} ${x.listed.slice(5, 16).replace("T", " ")}Z &rarr; ${x.used.slice(5, 16).replace("T", " ")}Z${x.why.includes("cfpEta") ? " (= cfpEta)" : ""}`);
  const ig = (at.ignored || []).map((x) => `${x.icao} ${x.time.slice(5, 16).replace("T", " ")}Z (${x.why})`);
  $("suitnote").innerHTML = at.from_list
    ? `Airports: only those in <b>content.airports</b> (${(at.airports || []).join(", ")}). ETP / SETP pairs: arrival at the alternate = take-off + ETP elapsed time + diversion time (<b>content.etps</b>), needed from that arrival for ${r.policy.edto_window_after_min} min. Departure, destination and destination alternates: times from content.airports (literal UTC${at.shift_min ? ", shifted " + at.shift_min + " min" : ""}); departure ETD + 60 min, others time &plusmn; ${r.policy.alt_window_pm_min} min.` +
      (fx.length ? ` Date before departure, clock time kept and moved to the next day: ${fx.join("; ")}.` : "") + (ig.length ? ` Ignored: ${ig.map(esc).join("; ")}.` : "")
    : "content.airports has no usable entries: only the ETP pairs are analysed.";
}

function renderStations(st) {
  const head = "<tr><th>Airport</th><th>Role</th><th>Window</th><th>Rwy / approach</th><th>Needs</th><th>Forecast worst</th><th>Crosswind</th><th>Latest METAR</th><th>Status</th></tr>";
  const body = st.map((s) => {
    const w = s.worst || {}, m = s.metar || {};
    const xw = s.max_xw_kt == null ? "-" : `${s.max_xw_kt} kt${s.xw_exceeds ? " <b class='crit'>&gt; limit</b>" : ""}`;
    return `<tr><td><b>${esc(s.icao)}</b> <span class="sub">${esc(s.iata || "")}</span></td><td>${esc(s.role)}</td>
      <td>${s.window ? hhmm(s.window[0]) + "&ndash;" + hhmm(s.window[1]) : ""}</td>
      <td>${esc(s.runway || "")} ${esc(s.approach || "")}</td><td>${fmtReq(s.req)}</td>
      <td>${w.ceiling_ft == null ? "-" : w.ceiling_ft + " ft"} / ${w.vis_m ?? "-"} m ${(w.wx || []).map(esc).join(" ")}</td>
      <td>${xw}</td>
      <td class="wrap mono small" title="${esc(m.raw || "")}">${m.raw ? esc(m.raw.replace(/^METAR /, "")) : "-"}</td>
      <td>${pill(s.status)}</td></tr>`;
  }).join("");
  $("stations").innerHTML = head + body;
}

// ---------- minima / policy editor ----------
const POLICY_LABELS = {
  edto_window_after_min: "EDTO window extension after last arrival (min)",
  alt_window_pm_min: "Destination / destination-alternate window: time +/- (min)",
  airports_shift_to_takeoff: "Shift content.airports times to take-off basis (0 = literal UTC, 1 = shift by take-off minus ETD)",
  tempo_policy: "TEMPO / PROB40 below minima counts as",
  cat2_planning_basis: "CAT II/III approach planned on",
  unknown_approach_as: "Approach type unknown: treat as",
  takeoff_vis_m: "Take-off visibility (m)",
  crosswind_limit_kt: "Crosswind limit, advisory (kt)",
  terrain_threshold_ft: "Terrain report threshold (ft AMSL)",
  mora_margin_ft_low: "MORA-to-terrain margin when MORA <= switch (ft)",
  mora_margin_ft_high: "MORA-to-terrain margin above switch (ft)",
  mora_margin_switch_ft: "MORA switch altitude (ft)",
  turb_moderate_ws: "Wind-shear index counted as MODERATE turbulence (>=)",
  turb_severe_ws: "Wind-shear index counted as SEVERE turbulence (>=)",
  edto_threshold_min: "Diversion time above which an ETP pair is an EDTO alternate (min)",
};
const POLICY_CHOICES = { tempo_policy: ["marginal", "fail"], cat2_planning_basis: ["cat1", "cat2"], unknown_approach_as: ["npa", "circling", "cat1"] };

async function loadMinima() {
  try { minima = await api("/api/minima"); } catch (e) { $("minmsg").textContent = e.message; return; }
  $("policy").innerHTML = Object.keys(POLICY_LABELS).map((k) => {
    const v = minima.policy[k];
    const ctl = POLICY_CHOICES[k]
      ? `<select data-p="${k}">${POLICY_CHOICES[k].map((o) => `<option ${o === v ? "selected" : ""}>${o}</option>`).join("")}</select>`
      : `<input data-p="${k}" type="number" value="${esc(v)}">`;
    return `<label>${POLICY_LABELS[k]}${ctl}</label>`;
  }).join("");
  $("defaults").innerHTML = Object.entries(minima.defaults).map(([k, v]) =>
    `<label>${k.toUpperCase()} (height ft / vis m)<span class="row" style="margin:0"><input data-d="${k}" data-f="h_ft" type="number" value="${v.h_ft}" style="width:50%"><input data-d="${k}" data-f="vis_m" type="number" value="${v.vis_m}" style="width:50%"></span></label>`).join("");
  renderApt();
}
function renderApt() {
  const rows = Object.entries(minima.airports || {});
  $("aptmin").innerHTML = rows.length
    ? "<tr><th>ICAO</th><th>Class</th><th>Height ft</th><th>Vis m</th><th>Confirmed</th><th></th></tr>" +
      rows.map(([icao, cls]) => Object.entries(cls).filter(([k]) => k !== "confirmed").map(([c, v]) =>
        `<tr><td>${esc(icao)}</td><td>${esc(c)}</td>
         <td><input data-a="${icao}" data-c="${c}" data-f="h_ft" type="number" value="${v.h_ft}" style="width:90px"></td>
         <td><input data-a="${icao}" data-c="${c}" data-f="vis_m" type="number" value="${v.vis_m}" style="width:90px"></td>
         <td><input data-a="${icao}" data-conf type="checkbox" ${cls.confirmed ? "checked" : ""}></td>
         <td><button data-del="${icao}">remove</button></td></tr>`).join("")).join("")
    : "<tr><td class='sub'>No airport-specific minima yet. Add the alternates from your charts.</td></tr>";
}
$("addapt").onclick = () => {
  const icao = $("newicao").value.trim().toUpperCase();
  if (!/^[A-Z]{4}$/.test(icao)) { $("minmsg").textContent = "Enter a 4-letter ICAO code."; return; }
  minima.airports = minima.airports || {};
  minima.airports[icao] = minima.airports[icao] || { cat1: { h_ft: 200, vis_m: 550 }, npa: { h_ft: 500, vis_m: 1600 }, confirmed: false };
  $("newicao").value = "";
  renderApt();
};
$("aptmin").addEventListener("click", (e) => {
  const d = e.target.dataset.del;
  if (d) { delete minima.airports[d]; renderApt(); }
});
$("savemin").onclick = async () => {
  const num = (v) => (v === "" ? null : Number(v));
  const body = { policy: {}, defaults: JSON.parse(JSON.stringify(minima.defaults)), airports: JSON.parse(JSON.stringify(minima.airports || {})) };
  document.querySelectorAll("[data-p]").forEach((el) => { body.policy[el.dataset.p] = el.tagName === "SELECT" ? el.value : num(el.value); });
  document.querySelectorAll("[data-d]").forEach((el) => { body.defaults[el.dataset.d][el.dataset.f] = num(el.value); });
  document.querySelectorAll("[data-a][data-f]").forEach((el) => { body.airports[el.dataset.a][el.dataset.c][el.dataset.f] = num(el.value); });
  document.querySelectorAll("[data-a][data-conf]").forEach((el) => { body.airports[el.dataset.a].confirmed = el.checked; });
  try {
    await api("/api/minima", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    $("minmsg").textContent = "Saved.";
    if (report) { render(await api("/api/rerun", { method: "POST" })); $("minmsg").textContent = "Saved and re-run."; }
  } catch (e) { $("minmsg").textContent = "Error: " + e.message; }
};

loadConfig().then(() => { if ($("savemin") && CONFIG.minima_editable === false) $("savemin").hidden = true; });


// ======================= NOTAM tab =======================
const SEVORD = ["INFO", "LOW", "MEDIUM", "HIGH", "CRITICAL"];
const near = (z) => (z && TK != null && Math.abs(parseZ(z) - TK) < 36 * 3600e3 ? ` (${tplus(z)})` : "");
const fmtV = (r) => {
  const a = (r.valid_from || "").slice(5, 16) + near(r.valid_from), b = r.valid_to ? r.valid_to.slice(5, 16) + near(r.valid_to) : r.valid_type;
  return `${a} &rarr; ${esc(b)}${r.valid_type === "EST" ? " <span class='tag2'>EST</span>" : ""}${r.schedule ? `<div class='why'>${esc(r.schedule)}</div>` : ""}`;
};
function notamRow(r) {
  return `<tr class="${r.severity === "INFO" && r.would_be ? "inact" : ""}"><td>${pill(r.severity)}</td>
    <td class="id">${esc(r.id)}<br><span class="tag2">${esc(r.kind)}</span></td>
    <td>${esc(r.category)}<div class="why">${esc(r.why || "")}${r.would_be ? ` (would be ${esc(r.would_be)})` : ""}</div></td>
    <td>${esc((r.active_roles || []).join(", "))}${r.rwy_match && r.rwy_match !== "n/a" ? `<div class='why'>rwy: ${esc(r.rwy_match)}</div>` : ""}</td>
    <td>${fmtV(r)}</td>
    <td class="wrap">${esc(r.summary)}<details><summary>full text</summary><div class="full">${esc(r.text)}</div></details></td></tr>`;
}
function notamTable(rows) {
  if (!rows.length) return "<div class='sub'>Nothing to show with the current filters.</div>";
  return `<div class="scroll"><table class="nt"><tr><th>Severity</th><th>Item</th><th>Category / why</th><th>Role</th><th>Valid (UTC)</th><th>Text</th></tr>${rows.map(notamRow).join("")}</table></div>`;
}
function cntPills(c) {
  return ["CRITICAL", "HIGH", "MEDIUM", "LOW"].filter((k) => c[k]).map((k) => `<span class="pill ${k}">${c[k]}</span>`).join(" ");
}
function renderNotam(n) {
  const empty = $("notam-empty"), body = $("notam-body");
  if (!n || n.error) {
    empty.hidden = false; body.hidden = true;
    empty.innerHTML = "<h2>NOTAM risks</h2><p class='sub'>" + esc(n && n.error ? n.error : "No NOTAM bulletin was loaded. Upload the LIDO NOTAM PDF (or its text) together with the content file and weather.") + "</p>";
    return;
  }
  empty.hidden = true; body.hidden = false;
  const c = n.counts;
  $("nkpis").innerHTML = kpi("Critical", c.CRITICAL, c.CRITICAL ? "bad" : "ok") + kpi("High", c.HIGH, c.HIGH ? "bad" : "ok") +
    kpi("Medium", c.MEDIUM, c.MEDIUM ? "warn" : "ok") + kpi("Low", c.LOW, "") + kpi("Items in bulletin", n.bulletin.n_items, "");
  $("nbulletin").textContent = `${n.bulletin.flight || ""} | valid ${n.bulletin.valid_from} - ${n.bulletin.valid_to}${n.bulletin.aircraft ? " | " + n.bulletin.aircraft : ""}`;
  $("nfind").innerHTML = n.findings.length ? n.findings.map((f) => `<div class="find ${esc(f.severity)}">
      <div class="t">${pill(f.severity)} ${esc(f.icao)} &middot; ${esc(f.roles.join(", "))} &middot; ${esc(f.id)} &middot; ${esc(f.category)}</div>
      <div>${esc(f.why)}</div><div class="f">${esc(f.summary)}</div></div>`).join("") : "<div class='sub'>No MEDIUM or higher NOTAM items for the planned aerodromes and route.</div>";
  const showLow = $("nlow").checked, showIn = $("ninact").checked;
  const vis = (r) => SEVORD.indexOf(r.severity) >= 2 || showLow;
  const apHtml = (a) => {
    const act = a.active.filter(vis);
    const inact = showIn ? a.inactive : [];
    const hidden = a.active.length - act.length;
    return `<details class="ap" ${SEVORD.indexOf(a.worst) >= 2 ? "open" : ""}><summary>
      <b>${esc(a.icao)}</b> ${esc(a.name)} ${pill(a.worst)}
      <span class="sub">${a.roles.map((r) => esc(r.role) + (r.runway ? " rwy " + esc(r.runway) : "") + " " + hhmm(r.window[0]) + "-" + hhmm(r.window[1])).join(" | ")}</span>
      <span class="cnt">${cntPills(a.counts)}<span class="sub">${a.nil ? "NIL" : a.active.length + " active / " + a.inactive.length + " inactive"}</span></span></summary>
      <div class="body">${a.nil ? "<div class='sub'>NIL.</div>" : notamTable(act.concat(inact))}
      ${hidden ? `<div class="sub">${hidden} LOW/INFO item(s) hidden - tick "show LOW / INFO items".</div>` : ""}</div></details>`;
  };
  $("nair").innerHTML = n.airports.filter((a) => a.planned).map(apHtml).join("");
  $("nother").innerHTML = n.airports.filter((a) => !a.planned).map(apHtml).join("") || "<div class='sub'>None.</div>";
  $("narea").innerHTML = n.areas.filter((a) => !a.nil).map((a) => {
    const rows = a.items.filter((r) => (r.active && vis(r)) || (showIn && !r.active));
    if (!rows.length && !a.on_route) return "";
    return `<details class="ap" ${SEVORD.indexOf(a.worst) >= 2 && a.on_route ? "open" : ""}><summary><b>${esc(a.code)}</b> ${esc(a.name.replace(a.code, "").trim())}
      ${pill(a.worst)} <span class="tag2">${a.on_route ? "on route" : "not on route"}</span>
      <span class="sub">${a.window ? "aircraft in FIR " + hhmm(a.window[0]) + "-" + hhmm(a.window[1]) : ""}</span>
      <span class="cnt"><span class="sub">${a.items.length} item(s)</span></span></summary>
      <div class="body">${notamTable(rows.map((r) => ({ ...r, active_roles: r.active ? ["route"] : [], would_be: r.active ? null : r.would_be })))}</div></details>`;
  }).join("") || "<div class='sub'>None.</div>";
  $("nassume").innerHTML = "<ul>" + n.assumptions.map((x) => `<li>${esc(x)}</li>`).join("") + "</ul>";
}
$("nlow").onchange = $("ninact").onchange = () => report && renderNotam(report.notam);

// ======================= Terrain tab =======================
const ftk = (v) => (v == null ? "-" : v.toLocaleString("en-US").replace(/,/g, " "));
const mm = (m) => (m == null ? "-" : Math.floor(m / 60) + "h" + String(m % 60).padStart(2, "0"));
function renderTerrain(t) {
  const empty = $("terr-empty"), body = $("terr-body");
  if (!t || t.error) {
    empty.hidden = false; body.hidden = true;
    empty.innerHTML = "<h2>Terrain profile</h2><p class='sub'>" + esc(t && t.error ? t.error : "No terrain data.") + "</p>";
    return;
  }
  empty.hidden = true; body.hidden = false;
  const S = t.summary;
  $("tkpis").innerHTML = kpi("Highest estimated terrain", ftk(S.max_terrain_ft) + " ft", S.max_terrain_ft > 14000 ? "warn" : "") +
    kpi("Segments above " + ftk(t.threshold_ft) + " ft", S.n_segments, S.n_segments ? "warn" : "ok") +
    kpi("Distance above threshold", S.nm_above + " NM", "") + kpi("Time above threshold", mm(S.min_above), "");
  $("tthr").textContent = `threshold ${ftk(t.threshold_ft)} ft | highest: ${S.max_at} (${S.max_fir || "-"}) at ${hhmm(S.max_time)}`;
  $("tchart").innerHTML = terrainSvg(t);
  $("tseg").innerHTML = t.segments.length
    ? `<tr><th>From</th><th>To</th><th>UTC in &ndash; out</th><th>NM</th><th>Time</th><th>Max est. terrain</th><th>Max MORA</th><th>Where</th><th>FL</th><th>Min clearance</th><th>FIR</th><th>Airways</th></tr>` +
      t.segments.map((g) => `<tr><td>${esc(g.entry)}</td><td>${esc(g.exit)}</td><td>${dhm(g.entry_time)} &ndash; ${hhmm(g.exit_time)}</td>
        <td>${g.dist_nm ?? "-"}</td><td>${mm(g.duration_min)}</td><td><b>${ftk(g.max_terrain_ft)}</b></td><td>${ftk(g.max_mora_ft)}</td>
        <td>${esc(g.max_at_leg)}</td><td>${g.fl_min ?? "-"}</td><td>${ftk(g.min_clearance_ft)}</td><td>${esc(g.firs.join(", "))}</td><td>${esc(g.airways.join(" "))}</td></tr>`).join("")
    : "<tr><td class='sub'>No leg exceeds the threshold.</td></tr>";
  $("tband").innerHTML = "<tr><th>Estimated terrain</th><th>Legs</th><th>NM</th></tr>" + t.bands.map((b) => `<tr><td>${esc(b.label)}</td><td>${b.legs}</td><td>${b.nm}</td></tr>`).join("");
  $("tedto").innerHTML = "<tr><th>Point</th><th>UTC</th><th>FL</th><th>MORA</th><th>Est. terrain</th><th>FIR</th></tr>" +
    t.edto_points.map((p) => `<tr><td>${esc(p.wpt)}</td><td>${dhm(p.time)}</td><td>${p.fl ?? "-"}</td><td>${ftk(p.mora_ft)}</td>
      <td>${p.above ? `<b style="color:var(--warn)">${ftk(p.terrain_ft)}</b>` : ftk(p.terrain_ft)}</td><td>${esc(p.fir || "")}</td></tr>`).join("");
  $("tassume").innerHTML = "<ul>" + t.assumptions.map((x) => `<li>${esc(x)}</li>`).join("") + "</ul>";
}
// secondary axis on top of a chart: elapsed time from take-off, one tick every 2 h, placed by interpolating (dist, time)
function elapsedAxis(P, X, T) {
  if (TK == null) return "";
  const pts = P.filter((p) => p.time && p.dist_nm != null).map((p) => [(parseZ(p.time) - TK) / 60000, p.dist_nm]);
  if (pts.length < 2) return "";
  let g = "";
  const mx = pts[pts.length - 1][0];
  for (let h = 0; h * 60 <= mx; h += 2) {
    const m = h * 60;
    let i = pts.findIndex((q) => q[0] >= m);
    if (i < 0) break;
    const d = i === 0 ? pts[0][1] : pts[i - 1][1] + ((m - pts[i - 1][0]) / ((pts[i][0] - pts[i - 1][0]) || 1)) * (pts[i][1] - pts[i - 1][1]);
    g += `<line class="ax" x1="${X(d)}" x2="${X(d)}" y1="${T - 12}" y2="${T - 8}"/><text class="tx el" x="${X(d)}" y="${T - 14}" text-anchor="middle">T+${h}h</text>`;
  }
  return g;
}
function terrainSvg(t) {
  const P = t.profile.filter((p) => p.dist_nm != null);
  const W = 1000, H = 330, L = 56, R = 12, T = 30, B = 34;
  const xmax = Math.max(...P.map((p) => p.dist_nm)) || 1;
  const fls = P.map((p) => p.fl).filter(Boolean);
  const ymax = Math.ceil((Math.max(...fls, 300) * 100 + 2000) / 5000) * 5000;
  const X = (d) => L + (d / xmax) * (W - L - R), Y = (f) => H - B - (f / ymax) * (H - T - B);
  const thr = t.threshold_ft;
  let g = "";
  for (let f = 0; f <= ymax; f += 10000) g += `<line class="ax" x1="${L}" x2="${W - R}" y1="${Y(f)}" y2="${Y(f)}"/><text class="tx" x="${L - 6}" y="${Y(f) + 4}" text-anchor="end">${f / 1000}k</text>`;
  for (let d = 0; d <= xmax; d += 1000) g += `<line class="ax" x1="${X(d)}" x2="${X(d)}" y1="${H - B}" y2="${H - B + 4}"/><text class="tx" x="${X(d)}" y="${H - B + 16}" text-anchor="middle">${d}</text>`;
  g += `<text class="tx" x="${W - R}" y="${H - 2}" text-anchor="end">distance, NM</text>` + elapsedAxis(P, X, T);
  // FIR boundaries
  let lastFir = null, lastX = -99;
  P.forEach((p) => {
    if (p.fir && p.fir !== lastFir) {
      const x = X(p.dist_nm), lab = x - lastX > 34;
      g += `<line class="firl" x1="${x}" x2="${x}" y1="${T}" y2="${H - B}"/>${lab ? `<text class="tx" x="${x + 2}" y="${T + 9}">${esc(p.fir)}</text>` : ""}`;
      if (lab) lastX = x;
      lastFir = p.fir;
    }
  });
  // stepwise terrain estimate: the leg ending at each point
  let prev = 0;
  P.forEach((p) => {
    if (p.terrain_ft != null && p.dist_nm > prev) {
      const hi = p.terrain_ft > thr;
      g += `<rect class="ter ${hi ? "hi" : ""}" x="${X(prev)}" y="${Y(p.terrain_ft)}" width="${Math.max(X(p.dist_nm) - X(prev), 0.8)}" height="${Y(0) - Y(p.terrain_ft)}">
        <title>${esc(p.wpt)}: MORA ${ftk(p.mora_ft)} ft, est. terrain ${ftk(p.terrain_ft)} ft, FL${p.fl ?? "-"}, ${dhm(p.time)}</title></rect>`;
    }
    if (p.dist_nm != null) prev = p.dist_nm;
  });
  g += `<line class="thr" x1="${L}" x2="${W - R}" y1="${Y(thr)}" y2="${Y(thr)}"/><text class="tx" x="${L + 4}" y="${Y(thr) - 4}">${ftk(thr)} ft</text>`;
  const pts = P.filter((p) => p.fl).map((p) => `${X(p.dist_nm)},${Y(p.fl * 100)}`).join(" ");
  g += `<polyline class="fl" points="${pts}"/>`;
  P.filter((p) => p.edto).forEach((p) => {
    g += `<line class="tick" x1="${X(p.dist_nm)}" x2="${X(p.dist_nm)}" y1="${H - B}" y2="${H - B - 14}"/><text class="tl" x="${X(p.dist_nm)}" y="${H - B - 17}" text-anchor="middle" transform="rotate(-60 ${X(p.dist_nm)} ${H - B - 17})">${esc(p.wpt)}</text>`;
  });
  return `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Estimated terrain along the route">${g}</svg>
    <div class="sub">Grey/red steps = estimated terrain per leg (red above threshold) &middot; blue line = planned flight level &middot; green ticks = EDTO points &middot; dotted lines = FIR boundaries.</div>`;
}


// ======================= briefing guide =======================
$("brief").onclick = async () => {
  const b = $("brief");
  b.disabled = true; $("msg").textContent = "Building briefing guide...";
  try {
    const res = await fetch("/api/briefing?view=1");
    if (!res.ok) throw new Error((await res.json()).error || res.statusText);
    const url = URL.createObjectURL(await res.blob());
    window.open(url, "_blank");
    $("msg").textContent = "Briefing guide opened (a copy is in the out folder).";
  } catch (e) { $("msg").textContent = "Error: " + e.message; }
  finally { b.disabled = false; }
};

// ======================= marked PDFs =======================
document.addEventListener("click", async (e) => {
  const b = e.target.closest("button.mk");
  if (!b) return;
  const kind = b.dataset.kind, msg = $("mkmsg-" + kind);
  b.disabled = true; msg.textContent = "Marking...";
  try {
    const res = await fetch(`/api/marked/${kind}?view=1`);
    if (!res.ok) throw new Error((await res.json()).error || res.statusText);
    const st = JSON.parse(res.headers.get("X-Marked-Stats") || "{}");
    const blob = await res.blob();
    window.open(URL.createObjectURL(blob), "_blank");
    const nums = Object.entries(st).filter(([k]) => k !== "warnings").map(([k, v]) => k.replace("_", " ") + " " + v).join(", ");
    msg.textContent = (st.engine ? "[" + st.engine + "] " : "") + "Opened (marked: " + (nums || "nothing") + "). Saved in the out folder." + (st.warnings && st.warnings.length ? " Notes: " + st.warnings.join("; ") : "");
  } catch (err) { msg.textContent = err.message; }
  finally { b.disabled = false; }
});

// ======================= Turbulence tab =======================
const TCOL = { SEVERE: "var(--bad)", MODERATE: "var(--warn)", LIGHT: "var(--acc)", NONE: "var(--line)" };
function renderTurb(t) {
  const empty = $("turb-empty"), body = $("turb-body");
  if (!t || t.error) {
    empty.hidden = false; body.hidden = true;
    empty.innerHTML = "<h2>Turbulence</h2><p class='sub'>" + esc(t && t.error ? t.error : "No data.") + "</p>";
    return;
  }
  empty.hidden = true; body.hidden = false;
  const S = t.summary, c = t.counts;
  $("bkpis").innerHTML = kpi("Severe areas", t.segments.filter((x) => x.severity === "SEVERE").length, t.segments.some((x) => x.severity === "SEVERE") ? "bad" : "ok") +
    kpi("Moderate areas", t.segments.filter((x) => x.severity === "MODERATE").length, S.n_segments ? "warn" : "ok") +
    kpi("Time in flagged areas", mm(S.min_flagged), "") + kpi("Distance moderate+", (t.nm.MODERATE + t.nm.SEVERE) + " NM", "") +
    kpi("SIGMET on route", S.n_sigmet_on_route, S.n_sigmet_on_route ? "bad" : "ok");
  $("bthr").textContent = `moderate >= ${t.policy.turb_moderate_ws}, severe >= ${t.policy.turb_severe_ws} | highest index on route ${S.max_ws}`;
  $("bchart").innerHTML = turbSvg(t);
  $("bseg").innerHTML = t.segments.length
    ? `<tr><th>#</th><th>Severity</th><th>Enter at</th><th>UTC</th><th>Exit at</th><th>UTC</th><th>NM</th><th>Time</th><th>Peak WS</th><th>Peak leg(s)</th><th>FL</th><th>FIR</th></tr>` +
      t.segments.map((g) => `<tr><td>${g.n}</td><td>${pill(g.severity)}</td><td>${esc(g.entry)}</td><td>${dhm(g.entry_time)}</td><td>${esc(g.exit)}</td><td>${dhm(g.exit_time)}</td>
        <td>${g.dist_nm ?? "-"}</td><td>${mm(g.duration_min)}</td><td><b>${g.max_ws}</b></td><td class="wrap">${esc(g.peak_at.join(", "))}</td>
        <td>${g.fl_min === g.fl_max ? g.fl_min : g.fl_min + "-" + g.fl_max}</td><td>${esc(g.firs.join(", "))}</td></tr>`).join("")
    : "<tr><td class='sub'>No leg reaches the moderate threshold.</td></tr>";
  $("bsig").innerHTML = t.sigmets.length
    ? "<tr><th>Status</th><th>FIR</th><th>Valid (UTC)</th><th>Tops</th><th>Result</th><th>Text</th></tr>" + t.sigmets.map((g) =>
      `<tr><td><span class="pill ${g.status === "ON_ROUTE" ? "NOT_SUITABLE" : g.status === "NOT_CHECKED" ? "MARGINAL" : "SUITABLE"}">${esc(g.status.replace("_", " "))}</span></td>
       <td>${esc(g.fir || "")}${g.fir_on_route ? "" : " <span class='tag2'>not on route</span>"}</td><td>${g.valid ? dhm(g.valid[0]) + " &rarr; " + dhm(g.valid[1]) : "-"}</td>
       <td>${g.top_fl ? "FL" + g.top_fl : "-"}</td><td class="wrap">${esc(g.why)}${g.inside ? `<div class="why">inside ${hhmm(g.inside[0])}-${hhmm(g.inside[1])}</div>` : ""}</td>
       <td class="wrap"><details><summary>text</summary><div class="full">${esc(g.text)}</div></details></td></tr>`).join("")
    : "<tr><td class='sub'>No SIGMET in the bundle.</td></tr>";
  $("bassume").innerHTML = "<ul>" + t.assumptions.map((x) => `<li>${esc(x)}</li>`).join("") + "</ul>";
}
function turbSvg(t) {
  const P = t.profile.filter((p) => p.dist_nm != null);
  const W = 1000, H = 250, L = 40, R = 12, T = 30, B = 30, ymax = 9;
  const xmax = Math.max(...P.map((p) => p.dist_nm)) || 1;
  const X = (d) => L + (d / xmax) * (W - L - R), Y = (v) => H - B - (v / ymax) * (H - T - B);
  let g = "";
  for (let v = 0; v <= ymax; v += 1) g += `<line class="ax" x1="${L}" x2="${W - R}" y1="${Y(v)}" y2="${Y(v)}"/><text class="tx" x="${L - 6}" y="${Y(v) + 4}" text-anchor="end">${v}</text>`;
  for (let d = 0; d <= xmax; d += 1000) g += `<text class="tx" x="${X(d)}" y="${H - B + 16}" text-anchor="middle">${d}</text>`;
  g += `<text class="tx" x="${W - R}" y="${H - 2}" text-anchor="end">distance, NM</text>` + elapsedAxis(P, X, T);
  let lastFir = null, lastX = -99;
  P.forEach((p) => {
    if (p.fir && p.fir !== lastFir) {
      const x = X(p.dist_nm), lab = x - lastX > 34;
      g += `<line class="firl" x1="${x}" x2="${x}" y1="${T}" y2="${H - B}"/>${lab ? `<text class="tx" x="${x + 2}" y="${T + 9}">${esc(p.fir)}</text>` : ""}`;
      if (lab) lastX = x;
      lastFir = p.fir;
    }
  });
  let prev = 0;
  P.forEach((p) => {
    if (p.ws != null && p.dist_nm > prev) {
      const col = TCOL[p.sev] || TCOL.NONE;
      g += `<rect x="${X(prev)}" y="${Y(p.ws)}" width="${Math.max(X(p.dist_nm) - X(prev) - 0.4, 0.8)}" height="${Math.max(Y(0) - Y(p.ws), 0.5)}" fill="${col}" fill-opacity="${p.sev === "NONE" ? 0.5 : 0.75}">
        <title>${esc(p.wpt)}: WS ${p.ws} (${p.sev.toLowerCase()}), FL${p.fl ?? "-"}, ${dhm(p.time)}</title></rect>`;
    }
    if (p.dist_nm != null) prev = p.dist_nm;
  });
  const lines = [[t.policy.turb_moderate_ws, "moderate", "var(--warn)"], [t.policy.turb_severe_ws, "severe", "var(--bad)"]];
  lines.forEach(([v, n, c]) => (g += `<line x1="${L}" x2="${W - R}" y1="${Y(v)}" y2="${Y(v)}" stroke="${c}" stroke-dasharray="6 4"/><text class="tx" x="${L + 4}" y="${Y(v) - 4}" style="fill:${c}">${n} (${v})</text>`));
  t.sigmets.filter((s) => s.status === "ON_ROUTE" && s.inside).forEach((s) => {
    const a = P.find((p) => p.time >= s.inside[0]), b = [...P].reverse().find((p) => p.time <= s.inside[1]);
    if (a && b) g += `<rect x="${X(a.dist_nm)}" y="${T}" width="${Math.max(X(b.dist_nm) - X(a.dist_nm), 2)}" height="${H - B - T}" fill="#8a3ffc" fill-opacity="0.2"><title>SIGMET ${esc(s.fir)} ${esc(s.no)}</title></rect>`;
  });
  P.filter((p) => /^(SETP|ETP|ENTRY|EXIT)/.test(p.wpt)).forEach((p) => (g += `<line x1="${X(p.dist_nm)}" x2="${X(p.dist_nm)}" y1="${H - B}" y2="${H - B + 5}" stroke="var(--ok)" stroke-width="1.5"/>`));
  return `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Wind-shear index along the route">${g}</svg>
    <div class="sub">Bars = wind-shear index (ws) per leg: <span style="color:var(--bad)">severe</span>, <span style="color:var(--warn)">moderate</span>, <span style="color:var(--acc)">light (2-3)</span>, grey = none/low &middot; purple band = SIGMET on route &middot; green ticks = EDTO points.</div>`;
}
