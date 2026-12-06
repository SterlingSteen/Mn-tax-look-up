"""
Parse, validate and convert Minnesota's official Streamlined Sales Tax (SST)
rate and boundary files into the compact JSON lookup format used by the app.

Source of truth: the Minnesota Department of Revenue publishes its rates and
boundaries through the Streamlined Sales Tax Governing Board, which the
department links from https://www.revenue.state.mn.us/local-sales-tax-information.
File layouts follow the SST Technology Guide, Chapter 5 ("Rate and Boundary
Files"): comma-delimited, no header row.

Only the Python standard library is required. openpyxl is optional and only
used to read jurisdiction names from the department's Tax Type Codes workbook.
"""

from __future__ import annotations

import csv
import io
import json
import re
import zipfile
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation

MN_STATE_FIPS = "27"
STATE_TYPE = "45"          # X12 1721: state taxing authority
COUNTY_TYPE = "00"         # X12 1721: county
PLACE_TYPES = {"01", "02", "03", "04", "05", "06"}  # city, town, village, borough, township, ...
FAR_FUTURE = 29991231
MAX_DECIMALS = 7           # the frontend does exact integer math in 1e-7 units

FILE_RE = re.compile(r"^MN([BR])(\d{4})Q([1-4])([A-Z]{3})(\d{2})$")
MONTHS = {m: i for i, m in enumerate(
    ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"], 1)}

# Census FIPS county names for Minnesota (reference labels only, never rates).
MN_COUNTIES = {
    1: "Aitkin", 3: "Anoka", 5: "Becker", 7: "Beltrami", 9: "Benton", 11: "Big Stone",
    13: "Blue Earth", 15: "Brown", 17: "Carlton", 19: "Carver", 21: "Cass", 23: "Chippewa",
    25: "Chisago", 27: "Clay", 29: "Clearwater", 31: "Cook", 33: "Cottonwood", 35: "Crow Wing",
    37: "Dakota", 39: "Dodge", 41: "Douglas", 43: "Faribault", 45: "Fillmore", 47: "Freeborn",
    49: "Goodhue", 51: "Grant", 53: "Hennepin", 55: "Houston", 57: "Hubbard", 59: "Isanti",
    61: "Itasca", 63: "Jackson", 65: "Kanabec", 67: "Kandiyohi", 69: "Kittson", 71: "Koochiching",
    73: "Lac qui Parle", 75: "Lake", 77: "Lake of the Woods", 79: "Le Sueur", 81: "Lincoln",
    83: "Lyon", 85: "McLeod", 87: "Mahnomen", 89: "Marshall", 91: "Martin", 93: "Meeker",
    95: "Mille Lacs", 97: "Morrison", 99: "Mower", 101: "Murray", 103: "Nicollet", 105: "Nobles",
    107: "Norman", 109: "Olmsted", 111: "Otter Tail", 113: "Pennington", 115: "Pine",
    117: "Pipestone", 119: "Polk", 121: "Pope", 123: "Ramsey", 125: "Red Lake", 127: "Redwood",
    129: "Renville", 131: "Rice", 133: "Rock", 135: "Roseau", 137: "St. Louis", 139: "Scott",
    141: "Sherburne", 143: "Sibley", 145: "Stearns", 147: "Steele", 149: "Stevens", 151: "Swift",
    153: "Todd", 155: "Traverse", 157: "Wabasha", 159: "Wadena", 161: "Waseca", 163: "Washington",
    165: "Watonwan", 167: "Wilkin", 169: "Winona", 171: "Wright", 173: "Yellow Medicine",
}


class DataError(Exception):
    """Raised when official data cannot be parsed or fails validation."""


# --------------------------------------------------------------------------- #
# File names
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class SourceName:
    kind: str            # "B" boundary or "R" rate
    year: int
    quarter: int
    posted_month: int
    posted_day: int
    stem: str

    @property
    def quarter_id(self) -> str:
        return f"{self.year}Q{self.quarter}"

    @property
    def effective(self) -> date:
        return date(self.year, 3 * (self.quarter - 1) + 1, 1)

    @property
    def posted(self) -> date:
        # Files are posted before the quarter starts (e.g. Q1 files in November
        # of the prior year). Pick the posting year that falls closest before
        # (or at most ~3 months after) the effective date.
        candidates = [date(y, self.posted_month, self.posted_day)
                      for y in (self.year - 1, self.year)]
        eff = self.effective
        best = None
        for c in candidates:
            delta = (eff - c).days
            if -100 <= delta <= 270:
                if best is None or abs(delta) < abs((eff - best).days):
                    best = c
        return best or candidates[-1]

    @property
    def sort_key(self):
        return (self.year, self.quarter, self.posted)

    @property
    def dataset_id(self) -> str:
        return f"{self.quarter_id}-{self.stem[-5:]}"


def parse_source_name(name: str) -> SourceName:
    stem = re.sub(r"\.(zip|csv|txt)$", "", name.strip().split("/")[-1], flags=re.I).upper()
    m = FILE_RE.match(stem)
    if not m:
        raise DataError(f"Unrecognized SST file name: {name!r}")
    kind, year, q, mon, day = m.groups()
    if mon not in MONTHS:
        raise DataError(f"Unrecognized month in file name: {name!r}")
    return SourceName(kind, int(year), int(q), MONTHS[mon], int(day), stem)


# --------------------------------------------------------------------------- #
# Low-level helpers
# --------------------------------------------------------------------------- #

def read_csv_from_zip(blob: bytes) -> list[list[str]]:
    try:
        zf = zipfile.ZipFile(io.BytesIO(blob))
    except zipfile.BadZipFile as e:
        raise DataError(f"Downloaded file is not a valid zip archive: {e}") from e
    members = [n for n in zf.namelist() if not n.endswith("/")]
    if not members:
        raise DataError("Zip archive is empty")
    preferred = [n for n in members if n.lower().endswith((".csv", ".txt"))] or members
    if len(preferred) > 1:
        preferred.sort(key=lambda n: zf.getinfo(n).file_size, reverse=True)
    raw = zf.read(preferred[0])
    return read_csv_bytes(raw)


def read_csv_bytes(raw: bytes) -> list[list[str]]:
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    rows = list(csv.reader(io.StringIO(text)))
    return [r for r in rows if any(c.strip() for c in r)]


def parse_date(value: str, what: str, line: int, default: int | None = None) -> int:
    v = value.strip()
    if not v:
        if default is not None:
            return default
        raise DataError(f"Line {line}: missing {what}")
    if not re.fullmatch(r"\d{8}", v):
        raise DataError(f"Line {line}: invalid {what} {v!r}")
    n = int(v)
    y, m, d = n // 10000, n // 100 % 100, n % 100
    try:
        date(y, m, d)
    except ValueError:
        if n != FAR_FUTURE:
            raise DataError(f"Line {line}: invalid {what} {v!r}")
    return n


def norm_code(code: str) -> str:
    c = code.strip().upper()
    return str(int(c)) if c.isdigit() else c


def parse_rate(value: str, line: int) -> str:
    v = value.strip().rstrip("%")
    try:
        d = Decimal(v)
    except InvalidOperation:
        raise DataError(f"Line {line}: invalid rate {value!r}")
    if d < 0 or d >= Decimal("0.2"):
        raise DataError(f"Line {line}: rate out of range {value!r}")
    exp = -d.as_tuple().exponent if d.as_tuple().exponent < 0 else 0
    if exp > MAX_DECIMALS:
        raise DataError(f"Line {line}: rate has more than {MAX_DECIMALS} decimals {value!r}")
    # canonical string such as "0.06875"
    s = format(d.normalize(), "f")
    return "0" if s in ("0", "-0") else s


# --------------------------------------------------------------------------- #
# Rate file
# --------------------------------------------------------------------------- #

def rate_key(jtype: str, code: str) -> str:
    """Map an X12 jurisdiction type + code to the key used in boundary combos."""
    t = jtype.strip().zfill(2)
    c = norm_code(code)
    if t == STATE_TYPE:
        return f"S:{c}"
    if t == COUNTY_TYPE:
        return f"C:{c}"
    if t in PLACE_TYPES:
        return f"P:{c}"
    return f"X:{t}:{c}"


def parse_rate_file(rows: list[list[str]]) -> dict[str, list[list]]:
    """Return {key: [[rate, begin, end], ...]} sorted by begin date."""
    if not rows:
        raise DataError("Rate file is empty")
    out: dict[str, list[list]] = defaultdict(list)
    for i, r in enumerate(rows, 1):
        if len(r) < 9:
            raise DataError(f"Rate file line {i}: expected 9 fields, found {len(r)}")
        state = r[0].strip().upper()
        if state not in ("MN", MN_STATE_FIPS):
            raise DataError(f"Rate file line {i}: unexpected state {state!r}")
        key = rate_key(r[1], r[2])
        rate = parse_rate(r[3], i)
        begin = parse_date(r[7], "begin date", i)
        end = parse_date(r[8], "end date", i, FAR_FUTURE)
        if end < begin:
            raise DataError(f"Rate file line {i}: end date before begin date")
        out[key].append([rate, begin, end])
    for key, entries in out.items():
        entries.sort(key=lambda e: e[1])
        # de-duplicate identical rows, then reject conflicting overlaps
        dedup = []
        for e in entries:
            if dedup and dedup[-1] == e:
                continue
            dedup.append(e)
        for a, b in zip(dedup, dedup[1:]):
            if b[1] <= a[2] and a[0] != b[0]:
                raise DataError(f"Rate file: overlapping, conflicting rates for {key}")
        out[key] = dedup
    return dict(out)


# --------------------------------------------------------------------------- #
# Boundary file
# --------------------------------------------------------------------------- #

@dataclass
class BoundaryRecord:
    kind: str            # "Z", "4" or "A"
    begin: int
    end: int
    zip_lo: str
    ext_lo: str
    zip_hi: str
    ext_hi: str
    zip5: str
    plus4: str
    city: str
    keys: tuple
    line: int


def _field(r: list[str], i: int) -> str:
    return r[i].strip() if i < len(r) else ""


def parse_boundary_row(r: list[str], line: int) -> BoundaryRecord:
    if len(r) < 32:
        raise DataError(f"Boundary file line {line}: expected at least 32 fields, found {len(r)}")
    kind = _field(r, 0).upper()
    if kind not in ("Z", "4", "A"):
        raise DataError(f"Boundary file line {line}: unknown record type {kind!r}")
    begin = parse_date(_field(r, 1), "begin date", line)
    end = parse_date(_field(r, 2), "end date", line, FAR_FUTURE)
    if end < begin:
        raise DataError(f"Boundary file line {line}: end date before begin date")

    keys = []
    state = _field(r, 22)
    state_ind = _field(r, 23)
    if state and state != MN_STATE_FIPS and state.zfill(2) != MN_STATE_FIPS:
        raise DataError(f"Boundary file line {line}: non-Minnesota state FIPS {state!r}")
    if state_ind and norm_code(state_ind) != "0":
        keys.append(f"S:{norm_code(state_ind)}")
    county = _field(r, 24)
    if county and norm_code(county) != "0":
        keys.append(f"C:{norm_code(county)}")
    place = _field(r, 25)
    if place and norm_code(place) != "0":
        keys.append(f"P:{norm_code(place)}")
    # Special taxing districts: up to 20 sets of (source, code, authority type)
    for j in range(29, min(len(r), 29 + 60), 3):
        code = _field(r, j + 1)
        atype = _field(r, j + 2)
        if code and norm_code(code) != "0":
            keys.append(f"X:{(atype or '??').zfill(2)}:{norm_code(code)}")

    return BoundaryRecord(
        kind=kind, begin=begin, end=end,
        zip_lo=_field(r, 17), ext_lo=_field(r, 18),
        zip_hi=_field(r, 19), ext_hi=_field(r, 20),
        zip5=_field(r, 15), plus4=_field(r, 16),
        city=_field(r, 14), keys=tuple(sorted(set(keys))), line=line,
    )


def _is_zip5(z: str) -> bool:
    return bool(re.fullmatch(r"\d{5}", z))


def _is_ext(e: str) -> bool:
    return bool(re.fullmatch(r"\d{4}", e))


def is_mn_zip(z: str) -> bool:
    return _is_zip5(z) and 550 <= int(z[:3]) <= 567


# --------------------------------------------------------------------------- #
# Build
# --------------------------------------------------------------------------- #

@dataclass
class BuildResult:
    combos: list
    zips: dict                      # zip5 -> {"z": [...], "r": [...]}
    rates: dict
    names: dict
    stats: dict
    warnings: list = field(default_factory=list)


def resolve_special_keys(combos: list[tuple], rates: dict) -> tuple[list[tuple], list[str]]:
    """Boundary special districts carry an authority type that should equal the
    rate file's jurisdiction type. If an exact match is missing but exactly one
    rate-file special district has the same code, use it."""
    by_code = defaultdict(set)
    for k in rates:
        if k.startswith("X:"):
            by_code[k.split(":")[2]].add(k)
    unresolved = set()
    fixed = []
    for combo in combos:
        new = []
        for k in combo:
            if k.startswith("X:") and k not in rates:
                cands = by_code.get(k.split(":")[2], set())
                if len(cands) == 1:
                    k = next(iter(cands))
                else:
                    unresolved.add(k)
            new.append(k)
        fixed.append(tuple(sorted(set(new))))
    return fixed, sorted(unresolved)


def build(boundary_rows: list[list[str]], rates: dict, names_extra: dict | None = None) -> BuildResult:
    combo_ids: dict[tuple, int] = {}
    combos: list[tuple] = []
    zips: dict[str, dict] = defaultdict(lambda: {"z": [], "r": []})
    counts = Counter()
    non_mn = 0
    city_votes: dict[str, Counter] = defaultdict(Counter)

    def cid(keys: tuple) -> int:
        if keys not in combo_ids:
            combo_ids[keys] = len(combos)
            combos.append(keys)
        return combo_ids[keys]

    for line, row in enumerate(boundary_rows, 1):
        rec = parse_boundary_row(row, line)
        counts[rec.kind] += 1
        if rec.city:
            for k in rec.keys:
                if k.startswith("P:"):
                    city_votes[k][rec.city.title()] += 1
        c = cid(rec.keys)

        if rec.kind == "Z":
            lo = rec.zip_lo or rec.zip5
            hi = rec.zip_hi or lo
            if not (_is_zip5(lo) and _is_zip5(hi)) or hi < lo:
                raise DataError(f"Boundary file line {line}: invalid 5-digit ZIP range {lo}-{hi}")
            for z in range(int(lo), int(hi) + 1):
                zs = f"{z:05d}"
                if not is_mn_zip(zs):
                    non_mn += 1
                    continue
                zips[zs]["z"].append([c, rec.begin, rec.end])

        elif rec.kind == "4":
            zlo, zhi = rec.zip_lo or rec.zip5, rec.zip_hi or rec.zip_lo or rec.zip5
            elo, ehi = rec.ext_lo or rec.plus4, rec.ext_hi or rec.ext_lo or rec.plus4
            if not (_is_zip5(zlo) and _is_zip5(zhi) and _is_ext(elo) and _is_ext(ehi)):
                raise DataError(f"Boundary file line {line}: invalid ZIP+4 range")
            if (zhi, ehi) < (zlo, elo):
                raise DataError(f"Boundary file line {line}: ZIP+4 range is reversed")
            for z in range(int(zlo), int(zhi) + 1):
                zs = f"{z:05d}"
                a = int(elo) if zs == zlo else 0
                b = int(ehi) if zs == zhi else 9999
                if not is_mn_zip(zs):
                    non_mn += 1
                    continue
                zips[zs]["r"].append([a, b, c, rec.begin, rec.end, 0])

        else:  # "A" address-level record: marks finer-than-ZIP+4 boundaries
            zs = rec.zip5 or rec.zip_lo
            if not _is_zip5(zs):
                raise DataError(f"Boundary file line {line}: address record without ZIP")
            if not is_mn_zip(zs):
                non_mn += 1
                continue
            p4 = rec.plus4
            if _is_ext(p4) and p4 != "0000":
                a = b = int(p4)
            else:
                a, b = 0, 9999
            zips[zs]["r"].append([a, b, c, rec.begin, rec.end, 1])

    # De-duplicate, merge adjacent ZIP+4 ranges that share the same
    # jurisdictions and dates (keeps files small), and sort.
    for z, d in zips.items():
        d["z"] = [list(e) for e in sorted({tuple(e) for e in d["z"]})]
        d["r"] = merge_ranges({tuple(e) for e in d["r"]})

    fixed, unresolved = resolve_special_keys(combos, rates)
    # Re-index combos if resolution merged any of them
    remap, new_combos, new_ids = {}, [], {}
    for old, keys in enumerate(fixed):
        if keys not in new_ids:
            new_ids[keys] = len(new_combos)
            new_combos.append(keys)
        remap[old] = new_ids[keys]
    if len(new_combos) != len(combos):
        for d in zips.values():
            for e in d["z"]:
                e[0] = remap[e[0]]
            for e in d["r"]:
                e[2] = remap[e[2]]

    names = build_names(new_combos, city_votes, names_extra or {})
    warnings = []
    if unresolved:
        warnings.append(f"{len(unresolved)} special district code(s) have no rate record "
                        f"and are treated as 0%: {', '.join(unresolved[:10])}")
    stats = {
        "boundaryRecords": sum(counts.values()),
        "zipRecords": counts["Z"], "zip4Records": counts["4"], "addressRecords": counts["A"],
        "zipCodes": len(zips), "jurisdictionCombos": len(new_combos),
        "rateJurisdictions": len(rates), "nonMinnesotaSkipped": non_mn,
    }
    return BuildResult([list(c) for c in new_combos], dict(zips), rates, names, stats, warnings)


def merge_ranges(entries) -> list:
    """entries: (lo, hi, combo, begin, end, kind). Merge touching/overlapping
    ranges with identical combo, dates and kind."""
    groups = defaultdict(list)
    for lo, hi, c, b, e, k in entries:
        groups[(c, b, e, k)].append((lo, hi))
    out = []
    for (c, b, e, k), ranges in groups.items():
        ranges.sort()
        cur_lo, cur_hi = ranges[0]
        for lo, hi in ranges[1:]:
            if lo <= cur_hi + 1:
                cur_hi = max(cur_hi, hi)
            else:
                out.append([cur_lo, cur_hi, c, b, e, k])
                cur_lo, cur_hi = lo, hi
        out.append([cur_lo, cur_hi, c, b, e, k])
    out.sort()
    return out


def build_names(combos, city_votes, names_extra) -> dict:
    keys = {k for c in combos for k in c}
    names = {}
    for k in sorted(keys):
        if k in names_extra:
            names[k] = names_extra[k]
        elif k.startswith("S:"):
            names[k] = "Minnesota"
        elif k.startswith("C:"):
            n = int(k[2:]) if k[2:].isdigit() else None
            names[k] = f"{MN_COUNTIES[n]} County" if n in MN_COUNTIES else f"County {k[2:]}"
        elif k.startswith("P:"):
            votes = city_votes.get(k)
            names[k] = votes.most_common(1)[0][0] if votes else f"Place {k[2:]}"
        else:
            names[k] = f"Special district {k.split(':')[-1]}"
    return names


# --------------------------------------------------------------------------- #
# Jurisdiction names from MN DOR "Tax Type Codes" workbook (optional)
# --------------------------------------------------------------------------- #

def names_from_tax_type_codes(xlsx_bytes: bytes) -> dict:
    """Best-effort: find a header row containing a FIPS column and a name column.
    Returns {"C:53": "Hennepin County Transit", "P:43000": "...", "X:*:code": ...}.
    Names are labels only; rates always come from the SST rate file."""
    try:
        import openpyxl  # type: ignore
    except ImportError:
        return {}
    wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), read_only=True, data_only=True)
    found = {}
    for ws in wb.worksheets:
        header_idx = None
        fips_col = name_col = None
        for idx, row in enumerate(ws.iter_rows(values_only=True)):
            cells = ["" if v is None else str(v).strip() for v in row]
            if header_idx is None:
                lower = [c.lower() for c in cells]
                f = next((i for i, c in enumerate(lower) if "fips" in c), None)
                n = next((i for i, c in enumerate(lower)
                          if i != f and re.search(r"(jurisdiction|tax name|local tax|description|name)", c)), None)
                if f is not None and n is not None:
                    header_idx, fips_col, name_col = idx, f, n
                continue
            if max(fips_col, name_col) >= len(cells):
                continue
            code, name = cells[fips_col], cells[name_col]
            code = re.sub(r"\.0$", "", code)
            if not code or not name or not re.fullmatch(r"[0-9A-Za-z]{1,6}", code):
                continue
            found.setdefault(code, name)
    out = {}
    for code, name in found.items():
        digits = code.isdigit()
        nc = norm_code(code)
        if digits and len(code) <= 3:
            out[f"C:{nc}"] = name
        else:
            out[f"P:{nc}"] = name
            out[f"X:*:{nc}"] = name
    return out


def apply_wildcard_names(names: dict, extra: dict) -> dict:
    for k in list(names):
        if k.startswith("X:"):
            w = f"X:*:{k.split(':')[2]}"
            if w in extra:
                names[k] = extra[w]
    return names


# --------------------------------------------------------------------------- #
# Validation
# --------------------------------------------------------------------------- #

def _active(entries, d):
    return [e for e in entries if e[1] <= d <= e[2]]


def validate(result: BuildResult, effective: date, min_zip_codes: int = 300) -> list[str]:
    """Raise DataError on anything that makes the dataset unsafe to publish.
    Returns non-fatal warnings."""
    warnings = list(result.warnings)
    d = int(effective.strftime("%Y%m%d"))
    rates = result.rates

    state_key = f"S:{norm_code(MN_STATE_FIPS)}"
    state_active = _active(rates.get(state_key, []), d)
    if not state_active:
        raise DataError("Rate file has no Minnesota state rate effective on the quarter start date")
    st = Decimal(state_active[0][0])
    if not (Decimal("0.04") <= st <= Decimal("0.10")):
        raise DataError(f"Implausible state rate {st}")

    for k, entries in rates.items():
        if k.startswith("S:"):
            continue
        for e in entries:
            if Decimal(e[0]) > Decimal("0.05"):
                raise DataError(f"Implausible local rate {e[0]} for {k}")

    if len(result.zips) < min_zip_codes:
        raise DataError(f"Only {len(result.zips)} ZIP codes found (minimum {min_zip_codes})")

    total_entries = result.stats["boundaryRecords"]
    if result.stats["nonMinnesotaSkipped"] > max(10, total_entries * 0.01):
        raise DataError("Too many non-Minnesota ZIP codes in boundary file")

    no_state = [i for i, c in enumerate(result.combos) if not any(k.startswith("S:") for k in c)]
    if no_state:
        used = set()
        for z in result.zips.values():
            used.update(e[0] for e in z["z"])
            used.update(e[2] for e in z["r"])
        if any(i in used for i in no_state):
            warnings.append(f"{len(no_state)} jurisdiction combination(s) do not include the state tax")

    for i, combo in enumerate(result.combos):
        total = Decimal(0)
        for k in combo:
            for e in _active(rates.get(k, []), d):
                total += Decimal(e[0])
        if total > Decimal("0.15"):
            raise DataError(f"Combined rate {total} implausible for combination {combo}")

    # Every ZIP with records active on the effective date must resolve to something
    active_zips = sum(1 for z in result.zips.values()
                      if any(e[1] <= d <= e[2] for e in z["z"]) or any(e[3] <= d <= e[4] for e in z["r"]))
    if active_zips < min_zip_codes:
        raise DataError(f"Only {active_zips} ZIP codes have records active on {effective}")
    return warnings


# --------------------------------------------------------------------------- #
# Output
# --------------------------------------------------------------------------- #

def write_dataset(result: BuildResult, out_dir, meta: dict) -> dict:
    """Write combos/rates/names + one shard per 3-digit ZIP prefix."""
    from pathlib import Path
    out = Path(out_dir)
    (out / "zips").mkdir(parents=True, exist_ok=True)

    def dump(path, obj):
        with open(path, "w", encoding="utf-8") as f:
            json.dump(obj, f, separators=(",", ":"), sort_keys=True)

    dump(out / "rates.json", result.rates)
    dump(out / "combos.json", result.combos)
    dump(out / "names.json", result.names)
    shards = defaultdict(dict)
    for z, d in result.zips.items():
        entry = {}
        if d["z"]:
            entry["z"] = d["z"]
        if d["r"]:
            entry["r"] = d["r"]
        shards[z[:3]][z] = entry
    for prefix, content in shards.items():
        dump(out / "zips" / f"{prefix}.json", content)
    meta = dict(meta, shards=sorted(shards), stats=result.stats)
    dump(out / "meta.json", meta)
    return meta
