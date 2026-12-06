import {
  buildTownIndex, searchTowns, townRate,
  parseZipInput, formatZip, isMinnesotaZip, todayCentral, chooseDataset, lookup,
  dataWarnings, USPS_LOOKUP_URL, MN_CALCULATOR_URL,
} from "./lookup.js";

const DATA = "data/";
const $ = (id) => document.getElementById(id);
const el = { modeZip: $("modeZip"), modeTown: $("modeTown"), zipLabel: $("zipLabel"), help: $("zipHelp"), zip: $("zip"), clear: $("clear"), result: $("result"), banners: $("banners"),
  footer: $("footer"), txDate: $("txDate"), dateLabel: $("dateLabel"), dateBox: $("dateBox"),
  dateToday: $("dateToday") };

const state = {
  manifest: null, status: null, statusFromCache: false,
  towns: null,           // Promise<{zips: {...}}> Census cities/townships per ZIP
  townIndex: null,
  mode: "zip",           // "zip" or "town"
  suggestions: [],
  datasets: new Map(),   // id -> Promise<{combos, rates, names}>
  shards: new Map(),     // `${id}/${zip3}` -> Promise<object>
  date: null,            // ISO date, null = today
  seq: 0,
};

// ---------------------------------------------------------------- data ----

async function getJSON(url, { fresh = false } = {}) {
  const res = await fetch(url, { cache: fresh ? "no-cache" : "default" });
  if (!res.ok) throw new Error(`${res.status} ${url}`);
  return { json: await res.json(), fromCache: res.headers.get("x-sw-cache") === "1" };
}

function loadDataset(id) {
  if (!state.datasets.has(id)) {
    const base = `${DATA}datasets/${id}/`;
    const p = Promise.all(["combos", "rates", "names"].map((n) => getJSON(base + n + ".json")))
      .then(([c, r, n]) => ({ combos: c.json, rates: r.json, names: n.json }));
    p.catch(() => state.datasets.delete(id));
    state.datasets.set(id, p);
  }
  return state.datasets.get(id);
}

function loadShard(id, zip3) {
  const k = `${id}/${zip3}`;
  if (!state.shards.has(k)) {
    const p = getJSON(`${DATA}datasets/${id}/zips/${zip3}.json`)
      .then((r) => r.json)
      .catch((e) => { state.shards.delete(k); if (String(e.message).startsWith("404")) return null; throw e; });
    state.shards.set(k, p);
  }
  return state.shards.get(k);
}

/** Census list of cities and townships per ZIP (optional). */
function loadTowns() {
  if (!state.towns) {
    state.towns = getJSON(`${DATA}towns.json`).then((r) => r.json).catch(() => { state.towns = null; return null; });
  }
  return state.towns;
}

/** After startup, save the whole current dataset on the device for offline use. */
function warmOfflineCache(ds) {
  if (!("caches" in window) || !ds.shards) return;
  const urls = [`${DATA}towns.json`].concat(["combos", "rates", "names"].map((n) => `${DATA}datasets/${ds.id}/${n}.json`))
    .concat(ds.shards.map((s) => `${DATA}datasets/${ds.id}/zips/${s}.json`));
  const run = async () => {
    for (const u of urls) {
      try { await fetch(u); } catch { return; } // the service worker stores each response
    }
  };
  if ("requestIdleCallback" in window) requestIdleCallback(run, { timeout: 5000 });
  else setTimeout(run, 1500);
}

/** Once the service worker controls the page (on first visit that happens
 *  just after load), fetch the manifest, status and current dataset through it
 *  so everything needed offline is saved on the device. */
async function prepareOffline(ds) {
  if (!("serviceWorker" in navigator)) return;
  if (!navigator.serviceWorker.controller) {
    await new Promise((resolve) =>
      navigator.serviceWorker.addEventListener("controllerchange", resolve, { once: true }));
  }
  await fetch(DATA + "manifest.json", { cache: "no-cache" });
  await fetch(DATA + "status.json", { cache: "no-cache" }).catch(() => {});
  warmOfflineCache(ds);
}

/** Remove cached files for datasets no longer listed in the manifest. */
async function pruneOldCache() {
  if (!("caches" in window)) return;
  const keep = new Set(state.manifest.datasets.map((d) => d.id));
  const cache = await caches.open("mn-tax-data");
  for (const req of await cache.keys()) {
    const m = /\/datasets\/([^/]+)\//.exec(req.url);
    if (m && !keep.has(m[1])) await cache.delete(req);
  }
}

// ------------------------------------------------------------------ UI ----

const txIso = () => state.date || todayCentral();

const fmtDate = (iso) => new Date(iso + "T12:00:00").toLocaleDateString("en-US",
  { year: "numeric", month: "short", day: "numeric" });
const fmtStamp = (s) => new Date(s).toLocaleString("en-US",
  { timeZone: "America/Chicago", year: "numeric", month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });

function esc(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function renderBanners() {
  const warnings = dataWarnings({
    manifest: state.manifest, status: state.status, todayIso: todayCentral(),
    online: navigator.onLine, statusFromCache: state.statusFromCache,
  });
  el.banners.innerHTML = warnings.map((w) => `<div class="banner ${w.level}">${esc(w.text)}</div>`).join("");
}

function renderFooter(ds) {
  if (!state.manifest || !state.manifest.datasets.length) {
    el.footer.textContent = "No official tax data loaded.";
    return;
  }
  const d = ds || chooseDataset(state.manifest.datasets, txIso());
  const checked = state.status?.lastSuccessAt || state.status?.checkedAt;
  el.footer.innerHTML =
    `Rates in effect on ${esc(fmtDate(txIso()))}. ` +
    `Data file: ${esc(d.quarter.replace("Q", " Q"))} (effective ${esc(fmtDate(d.effective))}, ` +
    `published ${esc(fmtDate(d.posted))}). ` +
    `Updated ${esc(fmtStamp(d.processedAt))}` +
    (checked ? `. Last checked ${esc(fmtStamp(checked))}.` : ".");
}

function showResult(html) {
  el.result.innerHTML = html;
  el.result.hidden = !html;
}

function messageCard(title, text, link) {
  return `<div class="msg"><h2>${esc(title)}</h2><p>${text}</p>` +
    (link ? `<a class="btn" href="${link.href}" target="_blank" rel="noopener">${esc(link.label)}</a>` : "") +
    `</div>`;
}

const calculatorLink = { href: MN_CALCULATOR_URL, label: "Open the official MN calculator" };
const uspsLink = { href: USPS_LOOKUP_URL, label: "Find the ZIP+4 (USPS)" };

function renderChooser(zip5, options, towns) {
  const rate = (o) => (o ? `${o.percent}%` : "check ZIP+4");
  const townOpts = towns.map((t, i) =>
    `<option value="t${i}">${esc(t.label)} \u2014 ${esc(rate(t.option))}</option>`).join("");
  const areaOpts = options.map((o, i) =>
    `<option value="a${i}">${esc(o.label)} \u2014 ${esc(o.percent)}%</option>`).join("");
  const list = towns.length
    ? `<optgroup label="Cities and townships">${townOpts}</optgroup><optgroup label="By tax area">${areaOpts}</optgroup>`
    : areaOpts;
  return `<div class="msg">
      <h2>Choose the city or township</h2>
      <p>ZIP ${esc(zip5)} has ${options.length} different tax rates. Pick where the job is:</p>
      <select id="areaSelect" class="area-select" aria-label="City or township for ZIP ${esc(zip5)}">
        <option value="">Choose city or township\u2026</option>${list}
      </select>
      <p class="help">Go by city limits, not the mailing address. A rural address with a town's name is often in a township.
      Not sure? <a href="${USPS_LOOKUP_URL}" target="_blank" rel="noopener">Find the ZIP+4</a> or
      <a href="${MN_CALCULATOR_URL}" target="_blank" rel="noopener">use the official calculator</a>.</p>
    </div>
    <div id="areaResult" class="area-result"></div>`;
}

function chooseArea(value) {
  const box = document.getElementById("areaResult");
  const a = state.areaOptions;
  if (!box || !a) return;
  if (!value) { box.innerHTML = ""; return; }
  const i = Number(value.slice(1));
  if (value[0] === "t") {
    const t = a.towns[i];
    if (!t) { box.innerHTML = ""; return; }
    if (!t.option) {
      box.innerHTML = messageCard(`${t.name}: ZIP+4 needed`,
        `The official data doesn't show which rate applies to ${esc(t.name)} in ZIP ${esc(a.zip5)} from the town name alone (for example, a regional tax that covers only part of the area). Enter the full ZIP+4 or check the street address.`,
        calculatorLink);
      return;
    }
    box.innerHTML = renderOk({ ...t.option, source: "area", label: t.label }, a.zip5, a.ds);
  } else {
    const o = a.options[i];
    box.innerHTML = o ? renderOk({ ...o, source: "area" }, a.zip5, a.ds) : "";
  }
}

function renderOk(r, zipText, ds) {
  const source = r.source === "zip9" ? `ZIP+4 ${zipText}`
    : r.source === "area" ? `ZIP ${zipText.slice(0, 5)} \u00b7 ${r.label}`
    : r.source === "town" ? `${r.label} \u00b7 ${zipSummary(r.townZips)}`
    : `ZIP ${zipText.slice(0, 5)} (single rate for the whole ZIP)`;
  const rows = r.parts.map((p) => `
    <li><span class="what"><span class="cat">${esc(p.category)}</span>
      <span class="name">${esc(p.name)}</span><span class="code">${esc(p.code)}</span></span>
      <span class="pct">${esc(p.percent)}%</span></li>`).join("");
  return `
    <p class="label">Combined sales tax rate</p>
    <p class="rate" id="rateValue">${esc(r.percent)}<small>%</small></p>
    <div class="actions">
      <button class="btn" id="copyBtn" type="button" data-rate="${esc(r.percent)}">Copy ${esc(r.percent)}</button>
      <button class="btn secondary" id="newSearch" type="button">Clear</button>
    </div>
    <ul class="parts">${rows}</ul>
    <p class="meta">${esc(source)} · ${esc(fmtDate(txIso()))} · data file ${esc(ds.id)}</p>`;
}

async function update() {
  if (state.mode === "town") return updateTown();
  const seq = ++state.seq;
  const input = parseZipInput(el.zip.value);
  el.clear.hidden = el.zip.value.length === 0;
  const datasets = state.manifest?.datasets || [];

  if (input.invalid) return showResult(messageCard("Check the ZIP code", "Enter 5 digits, or 9 digits for ZIP+4."));
  if (input.stage === "empty") return showResult("");
  if (input.digits.length >= 3 && !isMinnesotaZip(input.digits.slice(0, 3) + "00")) {
    return showResult(messageCard("Not a Minnesota ZIP code", "Minnesota ZIP codes run from 55001 to 56763."));
  }
  if (input.stage === "partial") {
    if (input.digits.length > 5) return showResult(`<p class="help">Enter all 4 digits of the ZIP+4…</p>`);
    return showResult("");
  }
  if (!datasets.length) {
    return showResult(messageCard("No tax data available", "Official data hasn't been loaded yet, so no rate can be shown.", calculatorLink));
  }

  const iso = txIso();
  const ds = chooseDataset(datasets, iso);
  let r;
  try {
    const [data, shard, towns] = await Promise.all([
      loadDataset(ds.id), loadShard(ds.id, input.zip5.slice(0, 3)), loadTowns()]);
    if (seq !== state.seq) return;
    r = lookup(data, shard, input.zip5, input.plus4, iso, towns?.zips?.[input.zip5] || null);
  } catch (e) {
    if (seq !== state.seq) return;
    return showResult(messageCard("Couldn't load tax data",
      navigator.onLine ? "Please try again." : "You're offline and this area hasn't been saved on this device yet.",
      calculatorLink));
  }
  renderFooter(ds);
  const zipText = formatZip(input.digits);

  switch (r.status) {
    case "ok":
      return showResult(renderOk(r, zipText, ds));
    case "needZip4":
      state.areaOptions = { zip5: input.zip5, options: r.options, towns: r.towns || [], ds };
      return showResult(renderChooser(input.zip5, r.options, r.towns || []));
    case "useCalculator":
      return showResult(messageCard("Can't be resolved by ZIP code",
        `ZIP+4 ${esc(zipText)} can't be matched to a single rate area reliably. Look up the exact street address with the Minnesota Department of Revenue calculator.`,
        calculatorLink));
    case "noDataForDate":
      return showResult(messageCard("No rates for that date",
        `The saved official data doesn't cover ${esc(fmtDate(iso))} for this ZIP code.`, calculatorLink));
    case "notFound":
      return showResult(messageCard("ZIP code not found",
        `ZIP ${esc(zipText)} isn't in Minnesota's official rate and boundary data.`, calculatorLink));
    default:
      return showResult(messageCard("Data problem", esc(r.message || "Unexpected result."), calculatorLink));
  }
}

// ---------------------------------------------------------- town mode ----

const zipSummary = (zips) => (zips.length <= 4
  ? `ZIP ${zips.join(", ")}`
  : `ZIP ${zips.slice(0, 3).join(", ")} + ${zips.length - 3} more`);

function setMode(mode, { focus = true } = {}) {
  state.mode = mode;
  try { localStorage.setItem("searchMode", mode); } catch { /* storage unavailable */ }
  const town = mode === "town";
  el.modeZip.setAttribute("aria-selected", String(!town));
  el.modeTown.setAttribute("aria-selected", String(town));
  el.zip.value = "";
  el.zip.classList.toggle("town", town);
  el.zip.setAttribute("inputmode", town ? "text" : "numeric");
  el.zip.setAttribute("maxlength", town ? "40" : "10");
  el.zip.setAttribute("autocomplete", town ? "off" : "postal-code");
  el.zip.setAttribute("autocapitalize", town ? "words" : "off");
  if (town) el.zip.removeAttribute("pattern"); else el.zip.setAttribute("pattern", "[0-9\\-]*");
  el.zip.placeholder = town ? "City or township" : "ZIP code";
  el.zipLabel.textContent = town ? "City or township" : "ZIP code";
  el.help.textContent = town
    ? "Inside city limits? Pick the city. Rural? Pick the township."
    : "5-digit ZIP, or ZIP+4 for an exact match";
  showResult("");
  el.clear.hidden = true;
  if (focus) el.zip.focus();
}

async function getTownIndex() {
  if (!state.townIndex) {
    const towns = await loadTowns();
    if (!towns) return null;
    state.townIndex = buildTownIndex(towns.zips);
  }
  return state.townIndex;
}

async function updateTown() {
  const seq = ++state.seq;
  const q = el.zip.value;
  el.clear.hidden = q.length === 0;
  if (/^[\d\s-]{5,}$/.test(q.trim())) {   // typed a ZIP in town mode: switch over
    const v = q.trim();
    setMode("zip", { focus: true });
    el.zip.value = v;
    return update();
  }
  if (q.trim().length < 2) return showResult("");
  if (!(state.manifest?.datasets || []).length) {
    return showResult(messageCard("No tax data available", "Official data hasn't been loaded yet, so no rate can be shown.", calculatorLink));
  }
  const index = await getTownIndex();
  if (seq !== state.seq) return;
  if (!index) return showResult(messageCard("Town list unavailable", "The city and township list hasn't loaded. Search by ZIP code instead."));
  const hits = searchTowns(index, q);
  state.suggestions = hits;
  if (!hits.length) {
    return showResult(messageCard("No matching city or township", `Check the spelling, or search by ZIP code.`, calculatorLink));
  }
  showResult(`<ul class="suggestions">${hits.map((t, i) => `
    <li><button type="button" data-town="${i}">${esc(t.name)}
      <span class="sub">${esc(t.countyName)} \u00b7 ${esc(zipSummary(t.zips))}</span></button></li>`).join("")}</ul>`);
}

async function chooseTown(i) {
  const t = state.suggestions[i];
  if (!t) return;
  const seq = ++state.seq;
  el.zip.value = t.label;
  el.zip.blur();
  const iso = txIso();
  const ds = chooseDataset(state.manifest.datasets, iso);
  let r;
  try {
    const prefixes = [...new Set(t.zips.map((z) => z.slice(0, 3)))];
    const [data, ...shardList] = await Promise.all([loadDataset(ds.id), ...prefixes.map((p) => loadShard(ds.id, p))]);
    if (seq !== state.seq) return;
    const shards = Object.fromEntries(prefixes.map((p, k) => [p, shardList[k]]));
    r = townRate(data, shards, t, iso);
  } catch {
    return showResult(messageCard("Couldn't load tax data",
      navigator.onLine ? "Please try again." : "You're offline and this area hasn't been saved on this device yet.", calculatorLink));
  }
  renderFooter(ds);
  if (r.status === "ok") {
    return showResult(renderOk({ ...r.option, source: "town", label: t.label, townZips: r.zips }, r.zips[0], ds));
  }
  if (r.status === "none") {
    return showResult(messageCard(`No rate found for ${t.label}`,
      "The official data doesn't cover this town on that date. Search by ZIP code or use the official calculator.", calculatorLink));
  }
  const rows = r.perZip.map((p) => `<li><button type="button" data-zip="${esc(p.zip)}">ZIP ${esc(p.zip)}</button>
      <span>${p.option ? esc(p.option.percent) + "%" : "check ZIP+4"}</span></li>`).join("");
  showResult(`<div class="msg"><h2>${esc(t.label)}: rate depends on location</h2>
      <p>This ${/ \(city\)$/.test(t.name) ? "city" : "township"} has more than one tax rate. Here's what applies in each ZIP code. Tap a ZIP to look it up.</p>
      <ul class="zip-list">${rows}</ul>
      <p class="help" style="margin-top:10px">For an exact rate, enter the full ZIP+4 or <a href="${MN_CALCULATOR_URL}" target="_blank" rel="noopener">use the official calculator</a>.</p></div>`);
}

async function copyRate(btn) {
  const text = btn.dataset.rate;
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    const ta = document.createElement("textarea");
    ta.value = text; ta.setAttribute("readonly", ""); ta.style.position = "fixed"; ta.style.opacity = "0";
    document.body.appendChild(ta); ta.select(); document.execCommand("copy"); ta.remove();
  }
  btn.textContent = "Copied!";
  btn.classList.add("copied");
  setTimeout(() => { btn.textContent = `Copy ${text}`; btn.classList.remove("copied"); }, 1600);
}

function clearSearch() {
  el.zip.value = "";
  update();
  el.zip.focus();
}

function setDate(iso) {
  const today = todayCentral();
  state.date = !iso || iso === today ? null : iso;
  el.txDate.value = state.date || today;
  el.dateLabel.textContent = state.date ? fmtDate(state.date) : "Today";
  el.dateBox.classList.toggle("custom", !!state.date);
  renderFooter();
  update();
}

// --------------------------------------------------------------- start ----

el.zip.addEventListener("input", update);
el.modeZip.addEventListener("click", () => setMode("zip"));
el.modeTown.addEventListener("click", () => { setMode("town"); getTownIndex(); });
el.clear.addEventListener("click", clearSearch);
el.result.addEventListener("click", (e) => {
  if (e.target.id === "copyBtn") copyRate(e.target);
  if (e.target.id === "newSearch") clearSearch();
  const townBtn = e.target.closest("[data-town]");
  if (townBtn) chooseTown(Number(townBtn.dataset.town));
  const zipBtn = e.target.closest("[data-zip]");
  if (zipBtn) { setMode("zip", { focus: false }); el.zip.value = zipBtn.dataset.zip; update(); }
});
el.result.addEventListener("change", (e) => {
  if (e.target.id === "areaSelect") chooseArea(e.target.value);
});
el.txDate.addEventListener("change", () => setDate(el.txDate.value));
el.dateToday.addEventListener("click", () => setDate(null));
window.addEventListener("online", renderBanners);
window.addEventListener("offline", renderBanners);

async function start() {
  el.txDate.value = todayCentral();
  try { if (localStorage.getItem("searchMode") === "town") setMode("town", { focus: false }); } catch { /* ignore */ }
  try {
    const [m, s] = await Promise.all([
      getJSON(DATA + "manifest.json", { fresh: true }).catch(() => ({ json: { datasets: [] }, fromCache: false })),
      getJSON(DATA + "status.json", { fresh: true }).catch(() => ({ json: null, fromCache: true })),
    ]);
    state.manifest = m.json;
    state.status = s.json;
    state.statusFromCache = s.fromCache || m.fromCache;
  } catch {
    state.manifest = { datasets: [] };
  }
  renderBanners();
  renderFooter();
  if (state.manifest.datasets.length) {
    const ds = chooseDataset(state.manifest.datasets, todayCentral());
    loadDataset(ds.id).catch(() => {});
    prepareOffline(ds).catch(() => {});
    pruneOldCache().catch(() => {});
  }
  update();
}

if ("serviceWorker" in navigator) {
  navigator.serviceWorker.register("sw.js").catch(() => {});
}
start();
