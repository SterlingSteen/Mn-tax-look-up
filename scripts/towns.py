"""
Cities and townships in each Minnesota ZIP code, from the U.S. Census Bureau's
official 2020 ZCTA-to-County-Subdivision relationship file. In Minnesota every
city and township is a "county subdivision", so this lists all of them,
including towns that have no local sales tax.

These are place names only. Tax rates always come from the Minnesota
Department of Revenue files; the app matches each town to one of those rate
areas and says so when it can't.

Output: data/towns.json
  {"source": url, "builtAt": iso, "zips": {"55362": [[name, county, cousub, countyName], ...]}}
"""
from __future__ import annotations

import csv
import io
import json
import re
from datetime import datetime, timezone

from mntax import MN_COUNTIES, DataError, is_mn_zip

CENSUS_URL = ("https://www2.census.gov/geo/docs/maps-data/data/rel2020/zcta520/"
              "tab20_zcta520_cousub20_natl.txt")

# A town is listed for a ZIP if the overlap is a real share of either the ZIP
# or the town (drops mapping slivers along borders).
MIN_SHARE_OF_ZIP = 0.01
MIN_SHARE_OF_TOWN = 0.10


def display_name(namelsad: str) -> tuple[str, int]:
    """("Monticello city") -> ("Monticello (city)", 0); townships sort after cities."""
    n = namelsad.strip()
    m = re.match(r"^(.*)\s+city$", n)
    if m:
        return f"{m.group(1)} (city)", 0
    m = re.match(r"^(.*)\s+township$", n, flags=re.I)
    if m:
        return f"{m.group(1)} Township", 1
    return n[:1].upper() + n[1:], 2


def parse_census(text: str) -> dict:
    reader = csv.DictReader(io.StringIO(text), delimiter="|")
    need = {"GEOID_ZCTA5_20", "GEOID_COUSUB_20", "NAMELSAD_COUSUB_20",
            "AREALAND_ZCTA5_20", "AREALAND_COUSUB_20", "AREALAND_PART"}
    if not reader.fieldnames or not need.issubset(set(reader.fieldnames)):
        raise DataError(f"Census file columns changed: {reader.fieldnames}")
    zips: dict[str, list] = {}
    for row in reader:
        zcta = (row["GEOID_ZCTA5_20"] or "").strip()
        geoid = (row["GEOID_COUSUB_20"] or "").strip()
        if not is_mn_zip(zcta) or not geoid.startswith("27") or len(geoid) != 10:
            continue
        try:
            part = int(row["AREALAND_PART"] or 0)
            zarea = int(row["AREALAND_ZCTA5_20"] or 0)
            tarea = int(row["AREALAND_COUSUB_20"] or 0)
        except ValueError:
            continue
        if part <= 0:
            continue
        if not ((zarea and part / zarea >= MIN_SHARE_OF_ZIP) or (tarea and part / tarea >= MIN_SHARE_OF_TOWN)):
            continue
        county, cousub = int(geoid[2:5]), int(geoid[5:])
        name, order = display_name(row["NAMELSAD_COUSUB_20"])
        county_name = f"{MN_COUNTIES[county]} County" if county in MN_COUNTIES else f"County {county}"
        zips.setdefault(zcta, []).append((order, name, county, cousub, county_name))
    out = {}
    for z, items in zips.items():
        items.sort()
        out[z] = [[name, county, cousub, cname] for _, name, county, cousub, cname in items]
    if len(out) < 300:
        raise DataError(f"Census file produced only {len(out)} Minnesota ZIP codes")
    return out


def build_towns(raw: bytes) -> dict:
    text = raw.decode("utf-8-sig", "replace")
    return {
        "source": CENSUS_URL,
        "builtAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "zips": parse_census(text),
    }
