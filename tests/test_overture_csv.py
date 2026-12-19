"""Offline input and filtering tests. No connection to Flask or MySQL."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from scripts.import_overture_csv import (COLUMNS, inspect_row, possible_match, read_input, geometry)


class OvertureChecks(unittest.TestCase):
    def setUp(self):
        self.polygons = [{"area": dict(name="Fixture", osm_type="way", osm_id="123"),
                          "ring": [[75, 25], [76, 25], [76, 26], [75, 26], [75, 25]]}]
        self.row = dict.fromkeys(COLUMNS, "")
        self.row.update(name="Synthetic Cafe", category="cafe", city="Kota area", state="Rajasthan",
                        latitude="25.12", longitude="75.83", overture_confidence="0.8",
                        overture_id="12345678-1234-1234-1234-123456781234", source_release="2026-11-18.0",
                        upstream_sources="Overture|meta", license="CDLA-Permissive-2.0",
                        source_url="https://explore.overturemaps.org/#map=17/25.12/75.83",
                        verification_status="unverified")

    def check_row(self, **fields):
        return inspect_row({**self.row, **fields}, 2, self.polygons)

    def test_bad_input_fails_closed(self):
        with TemporaryDirectory() as folder:
            file = Path(folder)/"sample.csv"
            with self.assertRaises(FileNotFoundError):
                read_input(file, COLUMNS, 1)
            for content in ("name,city\nTest,Kota", ",".join(COLUMNS)+"\ntoo,few", ",".join(COLUMNS)):
                file.write_text(content, encoding="utf8")
                with self.assertRaises(ValueError):
                    read_input(file, COLUMNS, 1)
            file.write_text(json.dumps(self.polygons), encoding="utf8")
            with self.assertRaises(ValueError):
                geometry(file)

    def test_location_and_category(self):
        self.assertFalse(self.check_row()["exclusions"])
        for change in [dict(category="restaurant"), dict(name="ABC Internet Café"),
                       dict(category="bar"), dict(name="Cybercafe"), dict(city="Other"),
                       dict(state="Other"), dict(source_operating_status="closed"),
                       dict(longitude="76.1",source_url="https://explore.overturemaps.org/#map=17/25.12/76.1")]:
            self.assertTrue(self.check_row(**change)["exclusions"], change)
        self.assertIn("verify business type", self.check_row(name="XYZ Lounge")["issues"])

    def test_metadata_and_merged_ids(self):
        for k, v in (("overture_confidence","NaN"),("latitude","inf"),("source_release",""),
                     ("source_url","https://example.test/"),("license",""),("upstream_sources",""),
                     ("merged_source_ids",self.row["overture_id"]),("overture_id","")):
            self.assertTrue(self.check_row(**{k:v})["exclusions"], k)
        alias = "11223344-1234-1234-1234-123456781234"
        self.assertEqual(self.check_row(merged_source_ids=alias)["ids"],[self.row["overture_id"],alias])
        self.assertTrue(self.check_row(overture_confidence="0.3")["issues"])

    def test_duplicates_are_review_signals(self):
        for a,b in [("Foodies' Arena","Foodies' Arena Cafe"), ("Sookshmas Café","Sookshmas Cafe - Talwandi"),
                    ("Mr Tea Cafe Uper","Mr. Tea Cafe - Shopping Center"),("moonlight_cafe","Moonlight Cafe")]:
            self.assertTrue(possible_match(dict(name=a),dict(name=b)))
        self.assertFalse(possible_match(dict(name="Unrelated Cafe"),dict(name="Other Cafe")))
        self.assertTrue(possible_match(self.check_row(),self.check_row(name="Other Cafe")))

