"""Automated tests for the data pipeline. Run: python -m unittest discover -s tests"""
import json
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import mntax  # noqa: E402
import update_data  # noqa: E402
import fixture_data as fx  # noqa: E402


class FileNames(unittest.TestCase):
    def test_parse_name(self):
        n = mntax.parse_source_name("MNB2027Q1NOV20.zip")
        self.assertEqual(n.kind, "B")
        self.assertEqual(n.quarter_id, "2027Q1")
        self.assertEqual(n.effective, date(2027, 1, 1))
        self.assertEqual(n.posted, date(2026, 11, 20))
        self.assertEqual(n.dataset_id, "2027Q1-NOV20")

    def test_posted_same_year(self):
        n = mntax.parse_source_name("MNR2027Q3MAY28")
        self.assertEqual(n.posted, date(2027, 5, 28))
        self.assertEqual(n.effective, date(2027, 7, 1))

    def test_bad_name(self):
        with self.assertRaises(mntax.DataError):
            mntax.parse_source_name("WIB2027Q1NOV20.zip")

    def test_pick_pairs_prefers_newest_posting(self):
        b = {"MNB2027Q1NOV20": "b1", "MNB2027Q1DEC05": "b2"}
        r = {"MNR2027Q1NOV20": "r1", "MNR2027Q1DEC05": "r2", "MNR2027Q2FEB20": "r3"}
        pairs = update_data.pick_pairs(b, r)
        self.assertEqual(len(pairs), 1)
        self.assertEqual(pairs[0][1], "b2")
        self.assertEqual(pairs[0][3], "r2")


class RateFile(unittest.TestCase):
    def test_parse(self):
        rates = mntax.parse_rate_file(fx.rate_rows())
        self.assertEqual(rates["S:27"], [["0.05", 20200101, 29991231]])
        self.assertEqual(rates["C:901"][0][0], "0.005")
        self.assertEqual(len(rates["P:99001"]), 2)
        self.assertIn("X:63:88001", rates)

    def test_rejects_out_of_range(self):
        rows = fx.rate_rows()
        rows[1][3] = "0.25"
        with self.assertRaises(mntax.DataError):
            mntax.parse_rate_file(rows)

    def test_rejects_bad_date(self):
        rows = fx.rate_rows()
        rows[1][7] = "20271340"
        with self.assertRaises(mntax.DataError):
            mntax.parse_rate_file(rows)

    def test_rejects_conflicting_overlap(self):
        rows = fx.rate_rows() + [["MN", "00", "901", "0.006", "", "", "", "20250101", "29991231"]]
        with self.assertRaises(mntax.DataError):
            mntax.parse_rate_file(rows)

    def test_rejects_short_row(self):
        with self.assertRaises(mntax.DataError):
            mntax.parse_rate_file([["MN", "45", "27"]])


class Build(unittest.TestCase):
    def setUp(self):
        self.rates = mntax.parse_rate_file(fx.rate_rows())
        self.res = mntax.build(fx.boundary_rows(), self.rates)

    def test_zip_entries(self):
        self.assertEqual(set(self.res.zips), {"55991", "55992", "55993", "55994", "55995", "55996"})
        self.assertEqual(len(self.res.zips["55992"]["r"]), 2)
        self.assertEqual(self.res.zips["55995"]["z"][0][1:], [20200101, 29991231])
        addr = [e for e in self.res.zips["55993"]["r"] if e[5] == 1]
        self.assertEqual(addr[0][:2], [1234, 1234])

    def test_jurisdiction_keys_preserved(self):
        combo = self.res.combos[self.res.zips["55991"]["r"][0][2]]
        self.assertEqual(combo, ["C:901", "P:99001", "S:27"])
        transit = self.res.combos[self.res.zips["55992"]["r"][1][2]]
        self.assertIn("X:63:88001", transit)

    def test_names(self):
        self.assertEqual(self.res.names["P:99001"], "Testville")
        self.assertEqual(self.res.names["S:27"], "Minnesota")

    def test_special_district_type_mismatch_is_resolved(self):
        rows = fx.boundary_rows()
        rows[2][31] = "79"  # authority type differs from rate file's "63"
        res = mntax.build(rows, self.rates)
        keys = {k for c in res.combos for k in c}
        self.assertIn("X:63:88001", keys)
        self.assertEqual(res.warnings, [])

    def test_zip4_range_spanning_zips(self):
        rows = [fx.boundary_row("4", "20200101", "29991231", zip_lo="55997", ext_lo="5000",
                                zip_hi="55998", ext_hi="0100")]
        res = mntax.build(rows, self.rates)
        self.assertEqual(res.zips["55997"]["r"][0][:2], [5000, 9999])
        self.assertEqual(res.zips["55998"]["r"][0][:2], [0, 100])

    def test_non_minnesota_zip_skipped(self):
        rows = [fx.boundary_row("Z", "20200101", "29991231", zip_lo="54001", zip_hi="54001")]
        res = mntax.build(rows, self.rates)
        self.assertEqual(res.stats["nonMinnesotaSkipped"], 1)
        self.assertEqual(res.zips, {})

    def test_validate_ok(self):
        warnings = mntax.validate(self.res, date(2027, 1, 1), min_zip_codes=3)
        self.assertEqual(warnings, [])

    def test_validate_requires_state_rate(self):
        rates = {k: v for k, v in self.rates.items() if k != "S:27"}
        res = mntax.build(fx.boundary_rows(), rates)
        with self.assertRaises(mntax.DataError):
            mntax.validate(res, date(2027, 1, 1), min_zip_codes=3)

    def test_validate_min_zips(self):
        with self.assertRaises(mntax.DataError):
            mntax.validate(self.res, date(2027, 1, 1), min_zip_codes=300)

    def test_bad_record_type(self):
        rows = fx.boundary_rows()
        rows[0][0] = "Q"
        with self.assertRaises(mntax.DataError):
            mntax.build(rows, self.rates)


class EndToEnd(unittest.TestCase):
    def run_update(self, tmp, b_rows=None, r_rows=None, b_name="MNB2027Q1NOV20", r_name="MNR2027Q1NOV20", today="2026-12-06"):
        tmp = Path(tmp)
        bz = tmp / f"{b_name}.zip"
        rz = tmp / f"{r_name}.zip"
        bz.write_bytes(fx.to_zip(b_name, b_rows or fx.boundary_rows()))
        rz.write_bytes(fx.to_zip(r_name, r_rows or fx.rate_rows()))
        data = tmp / "data"
        rc = update_data.main(["--data-dir", str(data), "--boundary", str(bz), "--rate", str(rz),
                               "--min-zips", "3", "--today", today])
        return rc, data

    def test_full_run_writes_dataset(self):
        with tempfile.TemporaryDirectory() as tmp:
            rc, data = self.run_update(tmp)
            self.assertEqual(rc, 0)
            manifest = json.loads((data / "manifest.json").read_text())
            status = json.loads((data / "status.json").read_text())
            self.assertTrue(status["ok"])
            self.assertEqual(manifest["datasets"][0]["id"], "2027Q1-NOV20")
            self.assertEqual(manifest["datasets"][0]["effective"], "2027-01-01")
            shard = json.loads((data / "datasets/2027Q1-NOV20/zips/559.json").read_text())
            self.assertIn("55992", shard)

    def test_failed_update_keeps_last_good_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            rc, data = self.run_update(tmp)
            before = (data / "manifest.json").read_text()
            bad_rates = [r for r in fx.rate_rows() if r[1] != "45"]  # no state rate -> invalid
            rc, data = self.run_update(tmp, r_rows=bad_rates, b_name="MNB2027Q2FEB20", r_name="MNR2027Q2FEB20")
            self.assertEqual(rc, 0)
            self.assertEqual((data / "manifest.json").read_text(), before)
            status = json.loads((data / "status.json").read_text())
            self.assertFalse(status["ok"])
            self.assertIn("state rate", status["error"])
            self.assertFalse((data / "datasets/2027Q2-FEB20").exists())

    def test_retains_history_and_prunes(self):
        with tempfile.TemporaryDirectory() as tmp:
            quarters = [("2025Q2", "FEB20"), ("2025Q3", "MAY20"), ("2025Q4", "AUG20"), ("2026Q1", "NOV20")]
            for q, p in quarters:
                self.run_update(tmp, b_name=f"MNB{q}{p}", r_name=f"MNR{q}{p}", today="2026-02-01")
            data = Path(tmp) / "data"
            ids = [d["id"] for d in json.loads((data / "manifest.json").read_text())["datasets"]]
            self.assertEqual(len(ids), 4)
            # keep=2 prunes oldest, never the one in force today
            manifest = json.loads((data / "manifest.json").read_text())
            update_data.prune(manifest, data, 2, date(2026, 2, 1))
            self.assertEqual([d["id"] for d in manifest["datasets"]], ["2025Q4-AUG20", "2026Q1-NOV20"])
            self.assertFalse((data / "datasets/2025Q2-FEB20").exists())


if __name__ == "__main__":
    unittest.main()


class Merge(unittest.TestCase):
    def test_merge_adjacent_same_combo_only(self):
        e = {(0, 99, 1, 20200101, 29991231, 0), (100, 199, 1, 20200101, 29991231, 0),
             (200, 299, 2, 20200101, 29991231, 0), (300, 399, 1, 20200101, 29991231, 0)}
        self.assertEqual(mntax.merge_ranges(e), [
            [0, 199, 1, 20200101, 29991231, 0], [200, 299, 2, 20200101, 29991231, 0],
            [300, 399, 1, 20200101, 29991231, 0]])


class Towns(unittest.TestCase):
    HEADER = ("OID_ZCTA5_20|GEOID_ZCTA5_20|NAMELSAD_ZCTA5_20|AREALAND_ZCTA5_20|AREAWATER_ZCTA5_20|MTFCC_ZCTA5_20|"
              "CLASSFP_ZCTA5_20|FUNCSTAT_ZCTA5_20|OID_COUSUB_20|GEOID_COUSUB_20|NAMELSAD_COUSUB_20|AREALAND_COUSUB_20|"
              "AREAWATER_COUSUB_20|MTFCC_COUSUB_20|CLASSFP_COUSUB_20|FUNCSTAT_COUSUB_20|AREALAND_PART|AREAWATER_PART")

    def row(self, zcta, geoid, name, zarea, tarea, part):
        return f"1|{zcta}|ZCTA5 {zcta}|{zarea}|0|G6350|B5|S|2|{geoid}|{name}|{tarea}|0|G4040|25|A|{part}|0"

    def test_parse(self):
        import towns
        rows = [self.HEADER,
                self.row("55990", "2790199001", "Testville city", 1000, 100, 100),
                self.row("55990", "2790112345", "Lakeside township", 1000, 5000, 880),
                self.row("55990", "2790177777", "Sliver township", 1000, 90000, 5),       # dropped
                self.row("54001", "5500100001", "Elsewhere town", 1000, 100, 100)]       # not MN
        # pad to pass the minimum-size check
        rows += [self.row(f"{55000 + i:05d}", f"27901{i:05d}", f"Town{i} township", 10, 10, 10) for i in range(1, 400)]
        out = towns.parse_census("\n".join(rows))
        self.assertEqual(out["55990"], [["Testville (city)", 901, 99001, "County 901"],
                                        ["Lakeside Township", 901, 12345, "County 901"]])
        self.assertNotIn("54001", out)

    def test_rejects_changed_columns(self):
        import towns
        with self.assertRaises(mntax.DataError):
            towns.parse_census("A|B|C\n1|2|3")
