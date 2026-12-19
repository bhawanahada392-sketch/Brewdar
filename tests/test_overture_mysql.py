"""Run explicitly after the dry run. No existing schema is accepted."""
from datetime import date
from copy import deepcopy
import json
import secrets
import unittest
from unittest.mock import patch

from werkzeug.security import generate_password_hash
from scripts import import_osm_cafes as osm
from scripts.import_overture_csv import arguments, audit, stage_five
from tests.test_auth_mysql import prepare


@unittest.skipUnless(__name__ == "__main__", "run separately with python -m tests.test_overture_mysql")
class OvertureMySQL(unittest.TestCase):
    def test_five_candidates_and_replay(self):
        from app import app, import_cafe_csv
        from models import (db, Cafe, CafePhoto, CafePhotoCandidate, CafeSource, CafeTable,
                            Booking, MenuCategory, MenuItem, User)

        def snapshot(model):
            return db.session.execute(db.select(model.__table__).order_by(model.id)).all()

        selected = {r["source"]["overture_id"]: r for r in plan["records"] if r["line"] in plan["selected"]}
        self.assertEqual(len(selected), 5)
        client = app.test_client()
        original = client.get("/api/cafes").get_json()["cafes"]
        self.assertEqual(len(original), 19)
        with app.app_context():
            self.assertIn("mail_outbox", app.extensions)
            seed = snapshot(Cafe)
            self.assertEqual(len(seed), 19)
            extras = {m:snapshot(m) for m in (CafePhoto,CafePhotoCandidate,MenuCategory,MenuItem,Booking)}
            self.assertEqual(CafeSource.query.filter_by(provider="overture").count(), 0)
            with args.csv.open("rb") as wrong_file, self.assertRaisesRegex(ValueError,"review-only"):
                import_cafe_csv(wrong_file)
            self.assertEqual(snapshot(Cafe), seed)

            first = stage_five(plan)
            self.assertCountEqual(first["imported"], plan["selected"])
            self.assertEqual((first["skipped"],first["flagged"]), ([],[]))
            self.assertEqual(Cafe.query.count(), 24)
            self.assertEqual(snapshot(Cafe)[:19], seed)
            sources = CafeSource.query.filter_by(provider="overture").all()
            self.assertEqual({s.source_id for s in sources}, {i for r in selected.values() for i in r["ids"]})
            self.assertEqual(len({s.cafe_id for s in sources}), 5)
            ids = [s.cafe_id for s in sources]
            for source in sources:
                raw = source.source_data["csv_row"]
                record = selected[raw["overture_id"]]
                self.assertEqual(raw, record["source"])
                self.assertEqual(source.source_data["matched_search_areas"], record["areas"])
                self.assertTrue(source.source_data["review_only"])
                self.assertEqual(source.source_data["csv_sha256"],plan["csv_sha256"])
                self.assertEqual(source.source_url,raw["source_url"])
                self.assertEqual(source.licence_name,raw["license"])
                self.assertAlmostEqual(source.confidence,record["confidence"],places=5)
                for credit in ["Overture Maps Foundation",raw["upstream_sources"],raw["source_release"]]:
                    self.assertIn(credit,source.attribution)
                cafe = source.cafe
                self.assertEqual((cafe.name,cafe.approval_status,cafe.verification_status,cafe.is_active),
                                 (raw["name"],"pending","unverified",False))
                for field in ("avg_cost","budget_range","price_range","menu_info","rating","owner_id",
                              "booking_minutes","verified_date","locality","address","contact","opening_hours"):
                    self.assertIsNone(getattr(cafe,field), field)
                self.assertFalse(cafe.photos or cafe.photo_candidates or cafe.categories or cafe.booking_tables)
            after = (snapshot(Cafe), snapshot(CafeSource))
            repeat = stage_five(plan)
            self.assertEqual((repeat["imported"],repeat["flagged"]),([],[]))
            self.assertCountEqual(repeat["skipped"], plan["selected"])
            self.assertEqual((snapshot(Cafe), snapshot(CafeSource)), after)
            print("First pass",first,"Replay",repeat,flush=True)

        # Exercise the pre-existing JSON importer with an otherwise eligible repeated source.
        sid = next(iter(selected))
        with patch.object(osm, "publication_decision", return_value=(True, [])):
            report = osm.import_into_database({"cafes":[{"name":selected[sid]["name"],
                                             "source_records":[{"provider":"overture","source_id":sid}]}]})
        self.assertEqual(report["automatically_published_cafes"],0)
        self.assertEqual(report["skipped_existing_source"],1)

        with app.app_context():
            self.assertEqual((snapshot(Cafe), snapshot(CafeSource)),after)
            # Roll back this synthetic ownership fixture. Actual first and repeat commits above
            # are independent, and the 19 seed records are never edited.
            try:
                owner = User(role="owner",username="Fixture",email="owner@example.test",
                             password_hash=generate_password_hash(secrets.token_urlsafe(32)))
                db.session.add(owner)
                db.session.flush()
                item = db.session.get(Cafe, ids[0])
                item.name, item.owner_id = "Owner corrected name", owner.id
                item.claim_status, item.verification_status = "claimed", "verified"
                item.contact, item.avg_cost, item.verified_date = "Fixture", 345, date.today()
                item.menu_info, item.info_source = "Owner menu", "Verified owner"
                db.session.flush()
                protected = (snapshot(Cafe),snapshot(CafeSource))
                with patch.object(db.session, "commit", side_effect=db.session.flush):
                    self.assertEqual(stage_five(plan),repeat)
                    self.assertEqual((snapshot(Cafe),snapshot(CafeSource)),protected)
                    # A different ID at a known café must be held for review, never merged.
                    changed = deepcopy(plan)
                    row = next(r for r in changed["records"] if r["line"] in plan["selected"])
                    row["ids"] = [secrets.token_hex(16)]
                    row["name"] = item.name
                    res = stage_five(changed)
                    self.assertEqual(res["flagged"],[row["line"]])
                    self.assertFalse(res["imported"])
                    self.assertEqual((snapshot(Cafe),snapshot(CafeSource)),protected)
            finally:
                db.session.rollback()
            self.assertEqual((snapshot(Cafe),snapshot(CafeSource)),after)
            self.assertEqual(snapshot(Cafe)[:19],seed)
            self.assertEqual({m:snapshot(m) for m in extras},extras)
            self.assertEqual(CafeTable.query.count(),0)
            self.assertEqual(User.query.count(),0)
        self.assertEqual(client.get("/api/cafes").get_json()["cafes"],original)
        directory = client.get("/cafes")
        self.assertEqual(directory.status_code,200)
        for row in selected.values():
            self.assertNotIn(row["name"],directory.get_data(as_text=True))
        for key in ids:
            for path in (f"/cafe/{key}", f"/api/cafes/{key}", f"/api/cafes/{key}/menu"):
                self.assertEqual(client.get(path).status_code,404,path)
        print("19 unchanged public listings, 5 inactive pending candidates, 0 new bookings or inventory")


if __name__ == "__main__":
    args = arguments().parse_args()
    plan = audit(args.csv, args.seed, args.geometry)
    if plan != json.loads(args.report.read_text(encoding="utf8")) or len(plan["selected"]) != 5:
        raise ValueError("Re-run the dry run and review its five candidates before staging")
    prepare()
    unittest.main(argv=["overture"], verbosity=2)

