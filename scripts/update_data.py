#!/usr/bin/env python3
"""
Weekly updater for MN Sales Tax Lookup.

1. Finds Minnesota's newest official rate (MNR...) and boundary (MNB...) files
   on the Streamlined Sales Tax site that the MN Department of Revenue links to.
2. Downloads any file pair not yet processed.
3. Parses, validates and converts it into sharded JSON under data/datasets/<id>/.
4. Activates nothing early: every record keeps its official begin/end dates and
   the app only uses records effective on the transaction date.
5. Keeps the last validated datasets if anything fails, and writes
   data/status.json so the app can warn users when data cannot be verified.

Usage:
    python scripts/update_data.py                       # normal weekly run
    python scripts/update_data.py --boundary MNB.zip --rate MNR.zip   # local files
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
import time
import traceback
import urllib.request
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import urljoin

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mntax  # noqa: E402

MN_INFO_PAGE = "https://www.revenue.state.mn.us/local-sales-tax-information"
SST_BOUNDARY_DIR = "https://streamlinedsalestax.org/ratesandboundry/Boundary/"
SST_RATE_DIR = "https://streamlinedsalestax.org/ratesandboundry/Rates/"
USER_AGENT = "MN-Sales-Tax-Lookup/1.0 (+https://github.com; automated quarterly data update)"


def log(msg: str) -> None:
    print(msg, flush=True)


def http_get(url: str, attempts: int = 3) -> bytes:
    last = None
    for i in range(attempts):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=180) as resp:
                return resp.read()
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(5 * (i + 1))
    raise mntax.DataError(f"Download failed for {url}: {last}")


def list_sst_files(dir_url: str, kind: str) -> dict[str, str]:
    """Return {stem: absolute_url} for Minnesota files in an SST directory listing."""
    html = http_get(dir_url).decode("utf-8", "replace")
    out = {}
    for href in re.findall(r'href\s*=\s*"([^"]+)"', html, flags=re.I):
        name = href.split("/")[-1]
        if re.fullmatch(rf"MN{kind}\d{{4}}Q[1-4][A-Za-z]{{3}}\d{{2}}\.zip", name, flags=re.I):
            out[name[:-4].upper()] = urljoin(dir_url, href)
    return out


def pick_pairs(boundaries: dict, rates: dict) -> list[tuple]:
    """Pair boundary + rate files for the same quarter (newest posting of each)."""
    def newest_by_quarter(files):
        best = {}
        for stem, url in files.items():
            try:
                sn = mntax.parse_source_name(stem)
            except mntax.DataError:
                continue
            q = sn.quarter_id
            if q not in best or sn.posted > best[q][0].posted:
                best[q] = (sn, url)
        return best

    b, r = newest_by_quarter(boundaries), newest_by_quarter(rates)
    pairs = []
    for q in sorted(set(b) & set(r)):
        pairs.append((b[q][0], b[q][1], r[q][0], r[q][1]))
    return pairs


def find_mn_links() -> dict:
    """Links published on the MN DOR local sales tax page (names workbook, spreadsheet)."""
    html = http_get(MN_INFO_PAGE).decode("utf-8", "replace")
    links = {}
    for href in re.findall(r'href\s*=\s*"([^"]+\.xlsx)"', html, flags=re.I):
        url = urljoin(MN_INFO_PAGE, href)
        low = url.lower()
        if "tax-type-codes" in low:
            links.setdefault("taxTypeCodes", url)
        elif "zip" in low:
            links.setdefault("zipSpreadsheet", url)
    return links


def sha256(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, indent=1, sort_keys=True), encoding="utf-8")
    tmp.replace(path)


def process_pair(data_dir: Path, b_name, b_blob: bytes, r_name, r_blob: bytes,
                 names_extra: dict, min_zips: int, b_url=None, r_url=None) -> dict:
    if b_name.quarter_id != r_name.quarter_id:
        raise mntax.DataError(f"Boundary {b_name.stem} and rate {r_name.stem} are for different quarters")
    log(f"Parsing {r_name.stem} ...")
    rates = mntax.parse_rate_file(mntax.read_csv_from_zip(r_blob))
    log(f"  {len(rates)} rate jurisdictions")
    log(f"Parsing {b_name.stem} ...")
    boundary_rows = mntax.read_csv_from_zip(b_blob)
    result = mntax.build(boundary_rows, rates, {k: v for k, v in names_extra.items() if "*" not in k})
    mntax.apply_wildcard_names(result.names, names_extra)
    log(f"  {result.stats}")
    warnings = mntax.validate(result, b_name.effective, min_zip_codes=min_zips)
    for w in warnings:
        log(f"  warning: {w}")

    ds_id = b_name.dataset_id
    final_dir = data_dir / "datasets" / ds_id
    tmp_dir = data_dir / "datasets" / (ds_id + ".tmp")
    shutil.rmtree(tmp_dir, ignore_errors=True)
    meta = {
        "id": ds_id,
        "quarter": b_name.quarter_id,
        "effective": b_name.effective.isoformat(),
        "posted": b_name.posted.isoformat(),
        "boundaryFile": b_name.stem + ".zip",
        "rateFile": r_name.stem + ".zip",
        "boundaryUrl": b_url, "rateUrl": r_url,
        "sha256": {"boundary": sha256(b_blob), "rate": sha256(r_blob)},
        "processedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "warnings": warnings,
    }
    meta = mntax.write_dataset(result, tmp_dir, meta)
    shutil.rmtree(final_dir, ignore_errors=True)
    tmp_dir.rename(final_dir)
    return meta


def prune(manifest: dict, data_dir: Path, keep: int, today: date) -> None:
    ds = sorted(manifest["datasets"], key=lambda d: (d["effective"], d["posted"]))
    if len(ds) <= keep:
        return
    # Never prune the dataset in force today or anything newer.
    in_force = [d for d in ds if d["effective"] <= today.isoformat()]
    protected = {d["id"] for d in ds if d["effective"] > today.isoformat()}
    if in_force:
        protected.add(in_force[-1]["id"])
    removable = [d for d in ds if d["id"] not in protected]
    while len(ds) > keep and removable:
        victim = removable.pop(0)
        ds.remove(victim)
        shutil.rmtree(data_dir / "datasets" / victim["id"], ignore_errors=True)
        log(f"Pruned old dataset {victim['id']}")
    manifest["datasets"] = ds


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data-dir", default=str(Path(__file__).resolve().parent.parent / "data"))
    ap.add_argument("--boundary", help="Local MNB*.zip file (skips download)")
    ap.add_argument("--rate", help="Local MNR*.zip file (skips download)")
    ap.add_argument("--names-xlsx", help="Local Tax Type Codes .xlsx for jurisdiction names")
    ap.add_argument("--keep", type=int, default=8, help="Datasets (quarters) to retain")
    ap.add_argument("--min-zips", type=int, default=300, help="Minimum ZIP codes for validation")
    ap.add_argument("--today", help="Override today's date (YYYY-MM-DD), for testing")
    ap.add_argument("--towns-file", help="Local Census ZCTA-to-county-subdivision file")
    ap.add_argument("--refresh-towns", action="store_true", help="Rebuild data/towns.json even if present")
    ap.add_argument("--strict", action="store_true", help="Exit non-zero if the update fails")
    args = ap.parse_args(argv)

    data_dir = Path(args.data_dir)
    today = date.fromisoformat(args.today) if args.today else datetime.now().date()
    manifest = load_json(data_dir / "manifest.json", {"schema": 1, "datasets": []})
    previous_status = load_json(data_dir / "status.json", {})
    status = {
        "checkedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "ok": True, "error": None, "warnings": [], "available": [],
        "lastSuccessAt": previous_status.get("lastSuccessAt"),
        "sources": {"mnInfoPage": MN_INFO_PAGE, "sstBoundary": SST_BOUNDARY_DIR, "sstRates": SST_RATE_DIR},
    }
    changed = False
    try:
        names_extra = {}
        if args.names_xlsx:
            names_extra = mntax.names_from_tax_type_codes(Path(args.names_xlsx).read_bytes())
        elif not args.boundary:
            try:
                links = find_mn_links()
                status["sources"].update(links)
                if "taxTypeCodes" in links:
                    names_extra = mntax.names_from_tax_type_codes(http_get(links["taxTypeCodes"]))
                    log(f"Loaded {len(names_extra)} jurisdiction names from Tax Type Codes workbook")
            except Exception as e:  # names are optional labels
                status["warnings"].append(f"Could not read jurisdiction names from MN DOR: {e}")

        if args.boundary or args.rate:
            if not (args.boundary and args.rate):
                raise mntax.DataError("--boundary and --rate must be given together")
            bp, rp = Path(args.boundary), Path(args.rate)
            pairs = [(mntax.parse_source_name(bp.name), bp, mntax.parse_source_name(rp.name), rp)]
        else:
            b_files = list_sst_files(SST_BOUNDARY_DIR, "B")
            r_files = list_sst_files(SST_RATE_DIR, "R")
            log(f"Found boundary files: {sorted(b_files)}; rate files: {sorted(r_files)}")
            pairs = pick_pairs(b_files, r_files)
            if not pairs:
                raise mntax.DataError("No matching Minnesota boundary/rate file pair found on the SST site")
        status["available"] = [p[0].stem for p in pairs]

        known = {d["id"]: d for d in manifest["datasets"]}
        for b_name, b_src, r_name, r_src in pairs:
            ds_id = b_name.dataset_id
            if ds_id in known and known[ds_id].get("rateFile") == r_name.stem + ".zip" and not args.boundary:
                log(f"Dataset {ds_id} already processed; nothing to do")
                continue
            if isinstance(b_src, Path):
                b_blob, r_blob, b_url, r_url = b_src.read_bytes(), r_src.read_bytes(), None, None
            else:
                log(f"Downloading {b_src}")
                b_blob = http_get(b_src)
                log(f"Downloading {r_src}")
                r_blob = http_get(r_src)
                b_url, r_url = b_src, r_src
            meta = process_pair(data_dir, b_name, b_blob, r_name, r_blob, names_extra,
                                args.min_zips, b_url, r_url)
            manifest["datasets"] = [d for d in manifest["datasets"] if d["id"] != ds_id]
            manifest["datasets"].append({k: meta[k] for k in (
                "id", "quarter", "effective", "posted", "boundaryFile", "rateFile",
                "sha256", "processedAt", "shards", "stats", "warnings")})
            changed = True
            log(f"Dataset {ds_id} validated and saved")

        if changed:
            prune(manifest, data_dir, args.keep, today)
            manifest["datasets"].sort(key=lambda d: (d["effective"], d["posted"]))
            manifest["updatedAt"] = status["checkedAt"]
            write_json(data_dir / "manifest.json", manifest)
        status["lastSuccessAt"] = status["checkedAt"]
    except Exception as e:  # keep the last validated data
        status["ok"] = False
        status["error"] = str(e)
        log("UPDATE FAILED - keeping last validated dataset")
        traceback.print_exc()
        print(f"::error::MN tax data update failed: {e}")

    # City/township names per ZIP (Census, rarely changes). Optional: a failure
    # here never affects tax rates.
    towns_path = data_dir / "towns.json"
    try:
        if args.towns_file or args.refresh_towns or (not towns_path.exists() and not args.boundary):
            import towns
            raw = Path(args.towns_file).read_bytes() if args.towns_file else http_get(towns.CENSUS_URL)
            write_json(towns_path, towns.build_towns(raw))
            log(f"Wrote {towns_path}")
    except Exception as e:  # noqa: BLE001
        status["warnings"].append(f"Could not build city/township list: {e}")
        log(f"warning: city/township list not updated: {e}")

    status["datasets"] = [d["id"] for d in manifest["datasets"]]
    write_json(data_dir / "status.json", status)
    log(json.dumps({"changed": changed, "ok": status["ok"]}))
    return 1 if (args.strict and not status["ok"]) else 0


if __name__ == "__main__":
    sys.exit(main())
