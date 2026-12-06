// Frontend lookup tests. Run: node --test tests/
// Builds a dataset from FICTIONAL fixture files with the real pipeline, then
// checks the lookup rules end to end.
import { test } from "node:test";
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdtempSync, readFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, dirname } from "node:path";
import { fileURLToPath } from "node:url";
import {
  rateToUnits, unitsToPercent, parseZipInput, isMinnesotaZip, chooseDataset, lookup,
  dataWarnings, quarterStart, todayCentral, formatZip, displayName,
} from "../lookup.js";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const python = process.env.PYTHON || "python3";
const tmp = mkdtempSync(join(tmpdir(), "mntax-"));
execFileSync(python, [join(root, "tests/make_fixture_files.py"), tmp]);
execFileSync(python, [join(root, "scripts/update_data.py"), "--data-dir", join(tmp, "data"),
  "--boundary", join(tmp, "MNB2027Q1NOV20.zip"), "--rate", join(tmp, "MNR2027Q1NOV20.zip"),
  "--min-zips", "3", "--today", "2026-12-06"], { stdio: "ignore" });

const read = (p) => JSON.parse(readFileSync(join(tmp, "data", p), "utf8"));
const manifest = read("manifest.json");
const id = manifest.datasets[0].id;
const ds = { combos: read(`datasets/${id}/combos.json`), rates: read(`datasets/${id}/rates.json`), names: read(`datasets/${id}/names.json`) };
const shard = read(`datasets/${id}/zips/559.json`);
const look = (zip, date = "2026-12-06") => {
  const p = parseZipInput(zip);
  return lookup(ds, shard, p.zip5, p.plus4, date);
};

test("exact rate arithmetic", () => {
  assert.equal(rateToUnits("0.06875"), 687500);
  assert.equal(unitsToPercent(687500), "6.875");
  assert.equal(unitsToPercent(rateToUnits("0.005")), "0.5");
  assert.equal(unitsToPercent(rateToUnits("0.05") + rateToUnits("0.005") + rateToUnits("0.01")), "6.5");
  assert.equal(unitsToPercent(0), "0");
  assert.equal(unitsToPercent(rateToUnits("0.0890500")), "8.905");
  assert.throws(() => rateToUnits("abc"));
});

test("ZIP input parsing", () => {
  assert.equal(parseZipInput("55401").stage, "zip5");
  assert.deepEqual([parseZipInput("55401-1234").zip5, parseZipInput("55401-1234").plus4], ["55401", "1234"]);
  assert.equal(parseZipInput("554011234").stage, "zip9");
  assert.equal(parseZipInput("55401 12").stage, "partial");
  assert.equal(parseZipInput("5540a").invalid, true);
  assert.equal(parseZipInput("5540112345").invalid, true);
  assert.equal(formatZip("554011234"), "55401-1234");
  assert.ok(isMinnesotaZip("55001") && isMinnesotaZip("56763"));
  assert.ok(!isMinnesotaZip("54001") && !isMinnesotaZip("56800"));
});

test("single-rate ZIP shows immediately with breakdown", () => {
  const r = look("55991");
  assert.equal(r.status, "ok");
  assert.equal(r.percent, "6.5");
  assert.deepEqual(r.parts.map((p) => [p.category, p.percent]), [["State", "5"], ["County", "0.5"], ["City", "1"]]);
  assert.equal(r.parts[2].code, "Place FIPS 99001");
});

test("split ZIP asks for ZIP+4, never averages", () => {
  const r = look("55992");
  assert.equal(r.status, "needZip4");
  assert.equal(r.optionCount, 2);
  assert.equal(r.percent, undefined);
  assert.equal(look("55992-1000").percent, "6.5");
  const t = look("55992-6000");
  assert.equal(t.percent, "5.75");
  assert.equal(t.parts.find((p) => p.category === "Other").percent, "0.25");
});

test("ZIP+4 split at address level sends user to the official calculator", () => {
  assert.equal(look("55993-1234").status, "useCalculator");
  assert.equal(look("55993-1235").status, "ok");
  assert.equal(look("55993").status, "needZip4");
});

test("zero-rate jurisdiction differences are not treated as different rates", () => {
  assert.equal(look("55994").status, "ok");
  assert.equal(look("55994").percent, "5.5");
});

test("5-digit-only record works for ZIP and ZIP+4", () => {
  assert.equal(look("55995").percent, "6.5");
  assert.equal(look("55995-0001").percent, "6.5");
});

test("future rates are not applied before their effective date", () => {
  assert.equal(look("55991", "2026-12-31").percent, "6.5");
  assert.equal(look("55991", "2027-01-01").percent, "7");
  assert.equal(look("55996", "2026-12-31").percent, "5.5");
  assert.equal(look("55996", "2027-01-01").percent, "7");
});

test("unknown ZIP and dates without data", () => {
  assert.equal(look("55999").status, "notFound");
  assert.equal(look("55991", "2019-06-01").status, "noDataForDate");
});

test("dataset selection by transaction date", () => {
  const sets = [
    { id: "a", effective: "2026-10-01", posted: "2026-08-20" },
    { id: "b", effective: "2027-01-01", posted: "2026-11-20" },
  ];
  assert.equal(chooseDataset(sets, "2026-12-06").id, "a");
  assert.equal(chooseDataset(sets, "2027-01-01").id, "b");
  assert.equal(chooseDataset(sets, "2025-01-01").id, "a");
  assert.equal(chooseDataset([], "2027-01-01"), null);
});

test("warnings: no data, offline, failed check, stale, missing quarter", () => {
  const now = new Date("2027-01-10T18:00:00Z");
  const good = { ok: true, lastSuccessAt: "2027-01-10T12:00:00Z" };
  const m = { datasets: [{ id: "b", effective: "2027-01-01", posted: "2026-11-20" }] };
  assert.equal(dataWarnings({ manifest: { datasets: [] }, status: null, todayIso: "2027-01-10", online: true, now })[0].level, "error");
  assert.deepEqual(dataWarnings({ manifest: m, status: good, todayIso: "2027-01-10", online: true, now }), []);
  assert.equal(dataWarnings({ manifest: m, status: good, todayIso: "2027-01-10", online: false, now }).length, 1);
  assert.match(dataWarnings({ manifest: m, status: { ...good, ok: false }, todayIso: "2027-01-10", online: true, now })[0].text, /failed/);
  assert.match(dataWarnings({ manifest: m, status: { ok: true, lastSuccessAt: "2027-01-01T00:00:00Z" }, todayIso: "2027-01-10", online: true, now })[0].text, /verified/);
  assert.match(dataWarnings({ manifest: m, status: good, todayIso: "2027-04-02", online: true, now: new Date("2027-04-02T12:00:00Z") })
    .map((w) => w.text).join(" "), /current quarter/);
});

test("dates in Central time", () => {
  assert.equal(quarterStart("2027-05-17"), "2027-04-01");
  // 2027-01-01 03:00 UTC is still Dec 31 in Minnesota
  assert.equal(todayCentral(new Date("2027-01-01T03:00:00Z")), "2026-12-31");
});

test("jurisdiction display names", () => {
  assert.equal(displayName("Duluth Sales"), "Duluth");
  assert.equal(displayName("Golden Valley Sales Tax"), "Golden Valley");
  assert.equal(displayName("Hennepin County Transit Sales"), "Hennepin County Transit");
  assert.equal(displayName("Metro Area Sales Tax For Housing"), "Metro Area Sales Tax For Housing");
});

test("split ZIP offers labelled city choices, each with its own rate", () => {
  const r = look("55992");
  assert.deepEqual(r.options.map((o) => [o.label, o.percent]), [
    ["Testville · County 901", "6.5"],
    ["No city sales tax · County 901", "5.75"],
  ]);
  assert.equal(r.options[0].parts.find((p) => p.category === "City").name, "Testville");
});

test("every city and township in a split ZIP gets its own rate or a ZIP+4 prompt", async () => {
  const { townChoices } = await import("../lookup.js");
  const towns = [
    ["Testville (city)", 901, 99001, "County 901"],
    ["Quiet Lake (city)", 901, 55555, "County 901"],
    ["Lakeside Township", 901, 12345, "County 901"],
  ];
  const p = parseZipInput("55992");
  const r = lookup(ds, shard, p.zip5, null, "2026-12-06", towns);
  assert.deepEqual(r.towns.map((t) => [t.label, t.option?.percent ?? null]), [
    ["Testville (city)", "6.5"], ["Quiet Lake (city)", "5.75"], ["Lakeside Township", "5.75"],
  ]);
  // Two different no-city rates in the same county: town name isn't enough.
  const opts = r.options.map((o) => ({ ...o }));
  const fake = { ...opts[1], signature: "different", percent: "9" };
  const amb = townChoices(ds, [...opts, fake], [["Lakeside Township", 901, 12345, "County 901"]]);
  assert.equal(amb[0].option, null);
  // A taxing city that the state's data doesn't place in this ZIP is left out.
  assert.equal(townChoices(ds, opts.slice(1), [["Testville (city)", 901, 99001, "County 901"]]).length, 0);
});

test("town search and town rates", async () => {
  const { buildTownIndex, searchTowns, townRate, normalizeTown } = await import("../lookup.js");
  assert.equal(normalizeTown("Saint Cloud"), normalizeTown("St. Cloud (city)"));
  const index = buildTownIndex({
    "55991": [["Testville (city)", 901, 99001, "County 901"]],
    "55992": [["Testville (city)", 901, 99001, "County 901"], ["Lakeside Township", 901, 12345, "County 901"]],
    "55993": [["Lakeside Township", 901, 12345, "County 901"]],
  });
  assert.deepEqual(searchTowns(index, "test").map((t) => t.name), ["Testville (city)"]);
  assert.deepEqual(searchTowns(index, "lake").map((t) => t.name), ["Lakeside Township"]);
  assert.deepEqual(searchTowns(index, "t"), []);
  const shards = { "559": shard };
  const testville = index.find((t) => t.cousub === 99001);
  const r = townRate(ds, shards, testville, "2026-12-06");
  assert.equal(r.status, "ok");
  assert.equal(r.option.percent, "6.5");
  assert.deepEqual(r.zips, ["55991", "55992"]);
  const lake = townRate(ds, shards, index.find((t) => t.cousub === 12345), "2026-12-06");
  assert.equal(lake.status, "ok");
  assert.equal(lake.option.percent, "5.75");
  // A town whose ZIPs disagree is reported per ZIP, never merged.
  const odd = { name: "Lakeside Township", county: 901, cousub: 12345, countyName: "County 901", zips: ["55991", "55992", "55996"] };
  const v = townRate(ds, shards, odd, "2026-12-06");
  assert.equal(v.status, "varies");
  assert.deepEqual(v.perZip.map((p) => [p.zip, p.option?.percent ?? null]), [["55992", "5.75"], ["55996", "5.5"]]);
});
