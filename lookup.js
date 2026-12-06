// Pure lookup logic for MN Sales Tax Lookup. No DOM access, so it is shared by
// the app (app.js) and the automated tests (tests/lookup.test.mjs).
//
// Rates are handled as exact integers in units of 1e-7 (0.06875 -> 687500)
// so combined rates never suffer floating-point rounding.

export const USPS_LOOKUP_URL = "https://tools.usps.com/zip-code-lookup.htm?byaddress";
export const MN_CALCULATOR_URL = "https://www.revenue.state.mn.us/sales-tax-rate-calculator";
export const STALE_AFTER_HOURS = 24 * 9; // weekly check + 2 days grace

const SCALE_DIGITS = 7;

export function rateToUnits(rate) {
  const m = /^(\d+)(?:\.(\d{1,7}))?$/.exec(String(rate).trim());
  if (!m) throw new Error(`Invalid rate: ${rate}`);
  return Number(m[1]) * 10 ** SCALE_DIGITS + Number((m[2] || "").padEnd(SCALE_DIGITS, "0"));
}

/** 687500 -> "6.875" (a percentage, ready to paste into Jobber). */
export function unitsToPercent(units) {
  const s = String(units).padStart(6, "0");
  const intPart = s.slice(0, -5);
  const frac = s.slice(-5).replace(/0+$/, "");
  return frac ? `${Number(intPart)}.${frac}` : String(Number(intPart));
}

/** Parse what the user typed. Accepts 55401, 554011234, 55401-1234, "55401 1234". */
export function parseZipInput(raw) {
  const text = String(raw ?? "");
  const invalidChars = /[^\d\s-]/.test(text);
  const digits = text.replace(/\D/g, "");
  const tooLong = digits.length > 9;
  const d = digits.slice(0, 9);
  let stage = "partial";
  if (d.length === 0) stage = "empty";
  else if (d.length === 5) stage = "zip5";
  else if (d.length === 9) stage = "zip9";
  return {
    digits: d,
    zip5: d.length >= 5 ? d.slice(0, 5) : null,
    plus4: d.length === 9 ? d.slice(5) : null,
    stage,
    invalid: invalidChars || tooLong,
  };
}

export function formatZip(digits) {
  return digits.length > 5 ? `${digits.slice(0, 5)}-${digits.slice(5)}` : digits;
}

export function isMinnesotaZip(zip5) {
  if (!/^\d{5}$/.test(zip5 || "")) return false;
  const p = Number(zip5.slice(0, 3));
  return p >= 550 && p <= 567;
}

export function isoToInt(iso) {
  return Number(String(iso).replaceAll("-", ""));
}

/** Today's date in Minnesota (America/Chicago), as YYYY-MM-DD. */
export function todayCentral(now = new Date()) {
  const parts = new Intl.DateTimeFormat("en-US", {
    timeZone: "America/Chicago", year: "numeric", month: "2-digit", day: "2-digit",
  }).formatToParts(now);
  const get = (t) => parts.find((p) => p.type === t).value;
  return `${get("year")}-${get("month")}-${get("day")}`;
}

export function quarterStart(iso) {
  const [y, m] = iso.split("-").map(Number);
  const qm = Math.floor((m - 1) / 3) * 3 + 1;
  return `${y}-${String(qm).padStart(2, "0")}-01`;
}

/**
 * Pick the dataset to use for a transaction date: the newest file whose quarter
 * has started on that date. Records inside every file also carry their own
 * begin/end dates, so a file published early never applies a rate before its
 * official effective date. If the date is older than every retained file, the
 * oldest file is used (official files include recent historical records).
 */
export function chooseDataset(datasets, iso) {
  if (!datasets || datasets.length === 0) return null;
  const sorted = [...datasets].sort((a, b) =>
    a.effective === b.effective ? a.posted.localeCompare(b.posted) : a.effective.localeCompare(b.effective));
  const started = sorted.filter((d) => d.effective <= iso);
  return started.length ? started[started.length - 1] : sorted[0];
}

export function rateUnitsOn(rates, key, dateInt) {
  const entries = rates[key];
  if (!entries) return null;
  for (const [rate, begin, end] of entries) {
    if (begin <= dateInt && dateInt <= end) return rateToUnits(rate);
  }
  return null;
}

export function categorize(key, name) {
  const transit = /transit|transportation/i.test(name || "");
  if (key.startsWith("S:")) return "State";
  if (key.startsWith("P:")) return transit ? "Transit" : "City";
  if (key.startsWith("C:")) return transit ? "Transit" : "County";
  return transit ? "Transit" : "Other";
}

/** "Duluth Sales" -> "Duluth", "Golden Valley Sales Tax" -> "Golden Valley".
 *  Names where "Sales Tax" is mid-phrase (e.g. "Metro Area Sales Tax For Housing") are kept. */
export function displayName(name) {
  return String(name).replace(/\s+Sales(\s+Tax)?$/i, "").trim() || String(name);
}

const CATEGORY_ORDER = { State: 0, County: 1, City: 2, Transit: 3, Other: 4 };

export function codeLabel(key) {
  const parts = key.split(":");
  const code = parts[parts.length - 1];
  if (key.startsWith("S:")) return `State FIPS ${code.padStart(2, "0")}`;
  if (key.startsWith("C:")) return `County FIPS ${code.padStart(3, "0")}`;
  if (key.startsWith("P:")) return `Place FIPS ${code.padStart(5, "0")}`;
  return `District ${code} (type ${parts[1]})`;
}

/** Breakdown for one jurisdiction combination on a date. */
export function breakdown(ds, comboId, dateInt) {
  const keys = ds.combos[comboId];
  if (!keys) throw new Error(`Unknown jurisdiction combination ${comboId}`);
  const parts = [];
  let total = 0;
  let missingState = true;
  for (const key of keys) {
    const units = rateUnitsOn(ds.rates, key, dateInt);
    if (key.startsWith("S:") && units !== null) missingState = false;
    if (!units) continue; // no tax (or 0%) for this jurisdiction on this date
    const raw = ds.names[key] || key;
    parts.push({ key, name: displayName(raw), category: categorize(key, raw), units, percent: unitsToPercent(units), code: codeLabel(key) });
    total += units;
  }
  parts.sort((a, b) => CATEGORY_ORDER[a.category] - CATEGORY_ORDER[b.category] || a.name.localeCompare(b.name));
  const signature = parts.map((p) => `${p.key}=${p.units}`).sort().join("|");
  return { total, percent: unitsToPercent(total), parts, signature, missingState, keys: [...keys] };
}

const NO_CITY = "No city sales tax";

/** Human label for one rate area: "Monticello · Wright County". */
export function areaLabel(ds, b) {
  const cities = b.parts.filter((p) => p.key.startsWith("P:")).map((p) => p.name);
  const countyKey = b.keys.find((k) => k.startsWith("C:"));
  const county = countyKey ? displayName(ds.names[countyKey] || "").replace(/\s+Transit$/i, "") : "";
  // Regional local taxes (e.g. "St. Cloud Area") name the area when no city tax applies.
  const regional = b.parts.filter((p) => p.key.startsWith("X:") && p.category === "Other"
    && !/metro|housing|sewer|sanitary|county|^special district/i.test(p.name)).map((p) => p.name);
  const place = cities.length ? cities.join(" / ") : regional.length ? regional.join(" / ") : NO_CITY;
  if (county) return `${place} · ${county}`;
  return place === NO_CITY && b.parts.length <= 1 ? "No local sales tax" : place;
}

/**
 * Match every city and township in a ZIP (Census list) to one of the ZIP's
 * official rate areas. A town is matched only when exactly one rate area fits:
 *  - a city with its own sales tax -> the area(s) that include that city's tax
 *  - any other city or township    -> the areas with no city tax in its county
 * If no single rate fits (for example a regional tax covers only part of the
 * county), the town is returned with option = null so the app can ask for
 * the ZIP+4 instead of guessing. Taxing cities that the state's data doesn't
 * place in this ZIP are left out (Census and ZIP boundaries differ slightly).
 */
export function townChoices(ds, options, towns) {
  if (!towns || !towns.length) return [];
  const multiCounty = new Set(towns.map((t) => t[1])).size > 1;
  const nameToPlace = new Map();
  for (const [k, v] of Object.entries(ds.names)) {
    if (k.startsWith("P:") && ds.rates[k]) nameToPlace.set(displayName(v).toLowerCase(), k);
  }
  const out = [];
  for (const [name, county, cousub, countyName] of towns) {
    const countyKey = `C:${county}`;
    const wantCounty = ds.rates[countyKey] ? countyKey : null;
    const isCity = / \(city\)$/.test(name);
    let placeKey = ds.rates[`P:${cousub}`] ? `P:${cousub}` : null;
    if (!placeKey && isCity) placeKey = nameToPlace.get(name.replace(/ \(city\)$/, "").toLowerCase()) || null;
    const countyOf = (o) => o.keys.find((k) => k.startsWith("C:")) || null;
    const taxedCity = (o) => o.parts.some((p) => p.key.startsWith("P:"));
    let fits;
    if (placeKey) {
      fits = options.filter((o) => o.keys.includes(placeKey) && (countyOf(o) === wantCounty || !countyOf(o)));
      if (fits.length === 0) continue; // state data doesn't put this city in this ZIP
    } else {
      fits = options.filter((o) => !taxedCity(o) && countyOf(o) === wantCounty);
    }
    const sigs = new Set(fits.map((o) => o.signature));
    const label = multiCounty ? `${name}, ${countyName}` : name;
    out.push({ label, name, county: countyName, option: sigs.size === 1 ? fits[0] : null });
  }
  return out;
}

/** Labelled, sorted choices for a ZIP with several rate areas. Labels are unique. */
export function areaOptions(ds, list) {
  const opts = list.map((b) => ({ ...b, label: areaLabel(ds, b) }));
  const groups = new Map();
  for (const o of opts) groups.set(o.label, [...(groups.get(o.label) || []), o]);
  for (const group of groups.values()) {
    if (group.length < 2) continue;
    const common = group.map((o) => new Set(o.parts.map((p) => p.key)))
      .reduce((a, b) => new Set([...a].filter((k) => b.has(k))));
    group.forEach((o, i) => {
      const extra = o.parts.filter((p) => !common.has(p.key) && !p.key.startsWith("P:")).map((p) => p.name);
      o.label += extra.length ? ` (with ${extra.join(", ")})` : "";
    });
    const seen = new Map();
    for (const o of group) {
      const n = (seen.get(o.label) || 0) + 1;
      seen.set(o.label, n);
      if (n > 1) o.label += ` (area ${n})`;
    }
  }
  return opts.sort((a, b) => {
    const an = /^No (city|local) sales tax/.test(a.label), bn = /^No (city|local) sales tax/.test(b.label);
    return an - bn || a.label.localeCompare(b.label) || a.total - b.total;
  });
}

function uniqueBreakdowns(ds, comboIds, dateInt) {
  const bySig = new Map();
  for (const id of new Set(comboIds)) {
    const b = breakdown(ds, id, dateInt);
    if (!bySig.has(b.signature)) bySig.set(b.signature, b);
  }
  return [...bySig.values()];
}

function finish(list, source) {
  const b = list[0];
  if (b.missingState) return { status: "error", message: "State rate missing for this location in the official data." };
  return { status: "ok", source, ...b };
}

/**
 * Look up a ZIP (and optional +4) in one dataset.
 *  ds:    { combos, rates, names }
 *  shard: contents of zips/<first 3 digits>.json
 *  townsForZip: optional Census list [[name, county, cousub, countyName], ...]
 * Statuses: ok | needZip4 | useCalculator | notFound | noDataForDate | error
 */
export function lookup(ds, shard, zip5, plus4, iso, townsForZip = null) {
  const d = isoToInt(iso);
  const entry = shard ? shard[zip5] : null;
  if (!entry) return { status: "notFound" };
  const z = (entry.z || []).filter((e) => e[1] <= d && d <= e[2]);
  const r = (entry.r || []).filter((e) => e[3] <= d && d <= e[4]);
  const allCombos = [...z.map((e) => e[0]), ...r.map((e) => e[2])];
  if (allCombos.length === 0) return { status: "noDataForDate" };
  const zip5Options = uniqueBreakdowns(ds, allCombos, d);

  if (plus4 == null) {
    if (zip5Options.length === 1) return finish(zip5Options, "zip5");
    if (zip5Options.some((o) => o.missingState)) return { status: "error", message: "State rate missing for this location in the official data." };
    // The drop-down lists real rate areas from ZIP+4 records. The 5-digit
    // "lowest rate" record is a fallback, not an area, so it is listed only
    // when the ZIP+4 records alone don't give a choice.
    const areas = uniqueBreakdowns(ds, r.map((e) => e[2]), d);
    const choices = areas.length >= 2 ? areas : zip5Options;
    const options = areaOptions(ds, choices);
    return { status: "needZip4", optionCount: choices.length, options, towns: townChoices(ds, options, townsForZip) };
  }

  const p = Number(plus4);
  const hits = r.filter((e) => e[0] <= p && p <= e[1]);
  if (hits.length > 0) {
    const options = uniqueBreakdowns(ds, hits.map((e) => e[2]), d);
    if (options.length === 1) return finish(options, "zip9");
    return { status: "useCalculator", reason: "split", optionCount: options.length };
  }
  // No ZIP+4 record: only safe if the whole 5-digit ZIP has a single rate.
  if (zip5Options.length === 1) return finish(zip5Options, "zip5");
  return { status: "useCalculator", reason: "noZip4Record" };
}

/** Warnings shown above the app. Pure so it can be tested. */
export function dataWarnings({ manifest, status, todayIso, online, statusFromCache, now = new Date() }) {
  const out = [];
  const datasets = manifest?.datasets || [];
  if (datasets.length === 0) {
    out.push({ level: "error", text: "No official tax data has been loaded yet. The automatic updater has not completed its first successful run, so no rates can be shown." });
    return out;
  }
  if (!online || statusFromCache) {
    out.push({ level: "info", text: "You're offline. Showing rates saved on this device." });
  }
  if (status && status.ok === false) {
    out.push({ level: "warn", text: "The latest automatic check for new tax data failed. Showing the last verified data, which may be outdated. Confirm with the official MN calculator if in doubt." });
  }
  const checked = status?.lastSuccessAt || status?.checkedAt;
  if (!checked) {
    out.push({ level: "warn", text: "Can't verify when the tax data was last checked. Rates may be outdated." });
  } else if ((now - new Date(checked)) / 36e5 > STALE_AFTER_HOURS) {
    out.push({ level: "warn", text: `Tax data hasn't been verified since ${new Date(checked).toLocaleDateString("en-US", { timeZone: "America/Chicago" })}. Rates may be outdated.` });
  }
  const latest = [...datasets].sort((a, b) => a.effective.localeCompare(b.effective)).at(-1);
  if (latest.effective < quarterStart(todayIso)) {
    out.push({ level: "warn", text: "Rate data for the current quarter hasn't been loaded yet. Rates may be outdated. Check the official MN calculator." });
  }
  return out;
}

// ------------------------------------------------------------ town search --

/** "Saint Cloud" / "st cloud" / "St. Cloud" all normalize the same way. */
export function normalizeTown(s) {
  return String(s).toLowerCase()
    .replace(/\(city\)/g, " ")
    .replace(/\bsaint\b/g, "st").replace(/\bst\./g, "st")
    .replace(/[^a-z0-9 ]/g, " ").replace(/\s+/g, " ").trim();
}

/** Turn towns.json {zip: [[name, county, cousub, countyName], ...]} into a searchable list. */
export function buildTownIndex(zips) {
  const byId = new Map();
  for (const [zip, list] of Object.entries(zips || {})) {
    for (const [name, county, cousub, countyName] of list) {
      const id = `${county}:${cousub}`;
      if (!byId.has(id)) byId.set(id, { id, name, county, cousub, countyName, zips: [], norm: normalizeTown(name) });
      byId.get(id).zips.push(zip);
    }
  }
  const all = [...byId.values()];
  all.forEach((t) => t.zips.sort());
  // Same town name in two counties -> show the county to tell them apart.
  const counts = new Map();
  all.forEach((t) => counts.set(t.name, (counts.get(t.name) || 0) + 1));
  all.forEach((t) => { t.label = counts.get(t.name) > 1 ? `${t.name}, ${t.countyName}` : t.name; });
  return all;
}

export function searchTowns(index, query, limit = 8) {
  const q = normalizeTown(query);
  if (q.length < 2) return [];
  const scored = [];
  for (const t of index) {
    let score = -1;
    if (t.norm === q) score = 0;
    else if (t.norm.startsWith(q)) score = 1;
    else if (t.norm.split(" ").some((w) => w.startsWith(q))) score = 2;
    if (score >= 0) scored.push([score, / \(city\)$/.test(t.name) ? 0 : 1, t.name, t]);
  }
  scored.sort((a, b) => a[0] - b[0] || a[1] - b[1] || a[2].localeCompare(b[2]));
  return scored.slice(0, limit).map((s) => s[3]);
}

function townPlaceKey(ds, name, cousub) {
  if (ds.rates[`P:${cousub}`]) return `P:${cousub}`;
  if (!/ \(city\)$/.test(name)) return null;
  const want = name.replace(/ \(city\)$/, "").toLowerCase();
  for (const [k, v] of Object.entries(ds.names)) {
    if (k.startsWith("P:") && ds.rates[k] && displayName(v).toLowerCase() === want) return k;
  }
  return null;
}

/**
 * Rate for a whole city or township, checked in every ZIP it overlaps.
 *  shards: {zip3: shard} for all of the town's ZIPs
 * Returns status "ok" (one rate everywhere), "varies" (depends on ZIP or
 * address; perZip lists what is known) or "none" (no data).
 */
export function townRate(ds, shards, town, iso) {
  const tuple = [town.name, town.county, town.cousub, town.countyName];
  const placeKey = townPlaceKey(ds, town.name, town.cousub);
  const perZip = [];
  for (const zip of town.zips) {
    const r = lookup(ds, shards[zip.slice(0, 3)], zip, null, iso, [tuple]);
    if (r.status === "ok") {
      // Skip Census slivers the state's data contradicts: a taxing city whose tax
      // isn't in this ZIP, or a non-taxing town in a ZIP that is all city-taxed.
      if (placeKey && !r.keys.includes(placeKey)) continue;
      if (!placeKey && r.parts.some((p) => p.key.startsWith("P:"))) continue;
      perZip.push({ zip, option: r });
    } else if (r.status === "needZip4") {
      const t = r.towns && r.towns[0];
      if (!t) continue;
      perZip.push({ zip, option: t.option });
    }
  }
  if (perZip.length === 0) return { status: "none" };
  const sigs = new Set(perZip.map((p) => (p.option ? p.option.signature : "?")));
  if (sigs.size === 1 && !sigs.has("?") && !perZip[0].option.missingState) {
    return { status: "ok", option: perZip[0].option, zips: perZip.map((p) => p.zip) };
  }
  return { status: "varies", perZip };
}
