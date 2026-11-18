import io
import unittest
import csv
import os
import re
import base64
from pathlib import Path
from sqlalchemy import inspect

from app import app, db
from models import Cafe, CafeClaim, CafePhoto, MenuCategory, MenuItem, User
from migrations.public_directory import upgrade
from seed_data import seed_demo_data


TEST_DATABASE = os.environ.get("MYSQL_TEST_DATABASE", "").strip()
configured_uri = app.config["SQLALCHEMY_DATABASE_URI"]
configured_database = configured_uri.database
if TEST_DATABASE and TEST_DATABASE == configured_database:
    raise RuntimeError("MYSQL_TEST_DATABASE must differ from MYSQL_DATABASE.")
if TEST_DATABASE:
    app.config["SQLALCHEMY_DATABASE_URI"] = configured_uri.set(database=TEST_DATABASE)


@unittest.skipUnless(TEST_DATABASE, "Set MYSQL_TEST_DATABASE to a disposable MySQL schema before running integration tests.")
class PublicDirectoryTests(unittest.TestCase):
    TEST_PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+j3ioAAAAASUVORK5CYII=")

    def setUp(self):
        app.config.update(TESTING=True, SECRET_KEY="test-secret")
        with app.app_context():
            db.drop_all()
            db.create_all()
            self.student = User(username="Student", email="student@test.local", password_hash="x", role="student")
            self.owner = User(username="Owner", email="owner@test.local", password_hash="x", role="owner")
            self.other_owner = User(username="Other", email="other@test.local", password_hash="x", role="owner")
            self.admin = User(username="Admin", email="admin@test.local", password_hash="x", role="admin")
            db.session.add_all([self.student, self.owner, self.other_owner, self.admin])
            db.session.flush()
            self.unclaimed = Cafe(name="Kota Unclaimed", locality="Talwandi", approval_status="approved", claim_status="unclaimed", is_active=True, avg_cost=550, vibe="Study-friendly", facilities="Wi-Fi, Power outlets")
            self.claimed = Cafe(name="Kota Claimed", locality="Vigyan Nagar", owner_id=self.owner.id, approval_status="approved", claim_status="claimed", verification_status="verified", is_active=True)
            self.inactive = Cafe(name="Inactive record", locality="Talwandi", approval_status="approved", claim_status="unclaimed", is_active=False)
            db.session.add_all([self.unclaimed, self.claimed, self.inactive])
            db.session.commit()
            self.student_id = self.student.id
            self.owner_id = self.owner.id
            self.other_owner_id = self.other_owner.id
            self.admin_id = self.admin.id
            self.unclaimed_id = self.unclaimed.id
            self.claimed_id = self.claimed.id
            self.client = app.test_client()

    def tearDown(self):
        with app.app_context():
            local_photos = [photo.image_url for photo in CafePhoto.query.all()
                            if photo.image_url.startswith("uploads/cafes/")]
            db.session.remove()
            db.drop_all()
        upload_root = Path(app.config["CAFE_UPLOAD_FOLDER"]).resolve()
        for relative_path in local_photos:
            target = (Path(app.static_folder) / Path(*relative_path.split("/"))).resolve()
            if target.is_relative_to(upload_root):
                target.unlink(missing_ok=True)

    def cafe_form_token(self, path):
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200)
        match = re.search(r'name="cafe_form_csrf" value="([^"]+)"', response.get_data(as_text=True))
        self.assertIsNotNone(match)
        return match.group(1)

    def login_as(self, user_id):
        with self.client.session_transaction() as sess:
            sess["user_id"] = user_id

    def test_claimed_and_unclaimed_both_list_once_and_recommend(self):
        response = self.client.get("/cafes")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data.count(b"Kota Unclaimed"), 1)
        self.assertEqual(response.data.count(b"Kota Claimed"), 1)
        self.assertNotIn(b"Inactive record", response.data)
        recs = self.client.get("/recommendations")
        self.assertEqual(recs.status_code, 200)
        self.assertEqual(recs.data.count(b"Kota Unclaimed"), 1)
        self.assertEqual(recs.data.count(b"Kota Claimed"), 1)
        with app.app_context():
            cafe = db.session.get(Cafe, self.unclaimed_id)
            cafe.owner_id = self.owner_id
            cafe.claim_status = "claimed"
            cafe.verification_status = "verified"
            db.session.commit()
        self.assertEqual(self.client.get("/cafes").data.count(b"Kota Unclaimed"), 1)

    def test_discovery_page_and_mysql_api_search_menu_and_invalid_ids(self):
        with app.app_context():
            category = MenuCategory(cafe_id=self.unclaimed_id, category_name="Coffee")
            db.session.add(category)
            db.session.flush()
            db.session.add(MenuItem(category_id=category.id, item_name="Cappuccino", price=150,
                                    description="Espresso with steamed milk.", image_url="https://images.example/cappuccino.jpg"))
            db.session.commit()

        self.assertEqual(self.client.get("/discover").status_code, 200)
        response = self.client.get("/api/cafes?q=Unclaimed&location=Talwandi&max_cost=600&vibe=Study&features=Wi-Fi")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json["cafes"]), 1)
        cafe_id = response.json["cafes"][0]["id"]
        detail = self.client.get(f"/api/cafes/{cafe_id}")
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.json["cafe"]["menu"][0]["name"], "Cappuccino")
        self.assertEqual(self.client.get(f"/api/cafes/{cafe_id}/menu").json["menu"][0]["price"], 150)
        self.assertEqual(self.client.get("/api/cafes?q=no-such-café-name").json["cafes"], [])
        self.assertEqual(self.client.get("/api/cafes/999999").status_code, 404)
        invalid_id = self.client.get("/api/cafes/not-an-id")
        self.assertEqual(invalid_id.status_code, 404)
        self.assertIn("error", invalid_id.json)
        self.assertEqual(self.client.get("/api/cafes?budget=not-a-number").status_code, 400)

    def test_admin_can_add_cafe_and_multiple_secure_photo_uploads(self):
        self.login_as(self.admin_id)
        token = self.cafe_form_token("/admin/cafe/new")
        response = self.client.post("/admin/cafe/new", data={
            "cafe_form_csrf": token,
            "name": "Admin Photo Test Café",
            "city": "Jaipur",
            "address": "2 Test Street, Jaipur",
            "category": "Coffee shop",
            "price_range": "Budget-friendly",
            "avg_cost": "700",
            "maps_url": "https://maps.google.com/?q=test-cafe",
            "opening_hours": "Daily 9 AM–9 PM",
            "contact": "+91 98765 43210",
            "facilities": "Wi-Fi, AC, outdoor seating",
            "main_photo": (io.BytesIO(self.TEST_PNG), "main.png", "image/png"),
            "additional_photos": [
                (io.BytesIO(self.TEST_PNG), "inside.png", "image/png"),
                (io.BytesIO(self.TEST_PNG), "patio.png", "image/png"),
            ],
        }, content_type="multipart/form-data")
        self.assertEqual(response.status_code, 302)
        with app.app_context():
            cafe = Cafe.query.filter_by(name="Admin Photo Test Café").one()
            photos = list(cafe.photos)
            self.assertEqual(cafe.approval_status, "approved")
            self.assertEqual(cafe.locality, "Jaipur")
            self.assertEqual(cafe.cuisine, "Coffee shop")
            self.assertEqual(len(photos), 3)
            self.assertEqual(sum(photo.is_main for photo in photos), 1)
            self.assertTrue(all(photo.image_url.startswith(f"uploads/cafes/{cafe.id}/") for photo in photos))
            relative_path = photos[0].image_url
            cafe_id = cafe.id
        image_response = self.client.get(f"/static/{relative_path}")
        image_data = image_response.data
        image_response.close()
        self.assertEqual(image_response.status_code, 200)
        self.assertTrue(image_data.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertIn(b"Admin Photo Test Caf", self.client.get("/cafes").data)
        self.assertEqual(self.client.get(f"/cafe/{cafe_id}").status_code, 200)

    def test_owner_cafe_form_requires_csrf_and_rejects_fake_image(self):
        self.login_as(self.owner_id)
        response = self.client.post("/owner/cafe/new", data={"name": "No CSRF café"})
        self.assertEqual(response.status_code, 400)
        token = self.cafe_form_token("/owner/cafe/new")
        response = self.client.post("/owner/cafe/new", data={
            "cafe_form_csrf": token,
            "name": "Rejected Fake Photo Café",
            "main_photo": (io.BytesIO(b"not an image"), "fake.png", "image/png"),
        }, content_type="multipart/form-data")
        self.assertEqual(response.status_code, 400)
        with app.app_context():
            self.assertIsNone(Cafe.query.filter_by(name="No CSRF café").first())
            self.assertIsNone(Cafe.query.filter_by(name="Rejected Fake Photo Café").first())
        response = self.client.post("/owner/cafe/new", data={
            "cafe_form_csrf": token,
            "name": "Owner Photo Test Café",
            "locality": "Kota",
            "address": "3 Owner Lane, Kota",
            "cuisine": "Bakery café",
            "price_range": "Budget-friendly",
            "avg_cost": "500",
            "main_photo": (io.BytesIO(self.TEST_PNG), "owner-main.png", "image/png"),
            "additional_photos": [(io.BytesIO(self.TEST_PNG), "owner-inside.png", "image/png")],
        }, content_type="multipart/form-data")
        self.assertEqual(response.status_code, 302)
        with app.app_context():
            cafe = Cafe.query.filter_by(name="Owner Photo Test Café").one()
            self.assertEqual(cafe.approval_status, "pending")
            self.assertEqual(len(cafe.photos), 2)
            cafe.approval_status = "approved"
            db.session.commit()
        self.assertIn(b"Owner Photo Test Caf", self.client.get("/cafes").data)

    def test_demo_seed_is_idempotent_and_has_eight_items_per_cafe(self):
        with app.app_context():
            self.assertEqual(seed_demo_data(), (20, 160))
            self.assertEqual(seed_demo_data(), (0, 0))
            cafes = Cafe.query.filter_by(info_source="demo_seed_fictional").all()
            self.assertEqual(len(cafes), 20)
            self.assertTrue(all(len(cafe.photos) >= 1 for cafe in cafes))
            self.assertTrue(all(sum(len(category.items) for category in cafe.categories) == 8 for cafe in cafes))

    def test_null_details_render_fallbacks(self):
        page = self.client.get(f"/cafe/{self.unclaimed_id}")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"Photo not available", page.data)
        self.assertIn(b"Information source: Not specified", page.data)
        self.assertIn(b"Opening hours not available", page.data)

    def test_home_and_role_dashboards_render(self):
        self.assertEqual(self.client.get("/").status_code, 200)
        with self.client.session_transaction() as sess:
            sess["user_id"] = self.owner_id
        self.assertEqual(self.client.get("/owner/dashboard").status_code, 200)
        with self.client.session_transaction() as sess:
            sess["user_id"] = self.admin_id
        self.assertEqual(self.client.get("/admin/dashboard").status_code, 200)
        self.assertEqual(self.client.get("/admin/cafe/new").status_code, 200)

    def test_claim_lifecycle_and_edit_authorization(self):
        self.login_as(self.owner_id)
        response = self.client.post(f"/cafe/{self.unclaimed_id}/claim", data={"verification_details": "I manage this café and can verify it with business records."})
        self.assertEqual(response.status_code, 302)
        with app.app_context():
            cafe = db.session.get(Cafe, self.unclaimed_id)
            claim = CafeClaim.query.filter_by(cafe_id=self.unclaimed_id).one()
            self.assertEqual(claim.status, "pending")
            self.assertIsNone(cafe.owner_id)
            self.assertEqual(cafe.claim_status, "pending")
        self.assertEqual(self.client.post(f"/owner/cafe/{self.unclaimed_id}/edit").status_code, 403)
        self.assertEqual(self.client.post(f"/cafe/{self.unclaimed_id}/claim", data={"verification_details": "Another pending claim attempt with enough characters."}).status_code, 302)
        with self.client.session_transaction() as sess:
            sess["user_id"] = self.admin_id
        with app.app_context():
            claim_id = CafeClaim.query.filter_by(cafe_id=self.unclaimed_id).one().id
        self.assertEqual(self.client.post(f"/admin/claim/{claim_id}/approve").status_code, 302)
        with app.app_context():
            cafe = db.session.get(Cafe, self.unclaimed_id)
            self.assertEqual(cafe.owner_id, self.owner_id)
            self.assertEqual(cafe.claim_status, "claimed")
            self.assertEqual(cafe.verification_status, "verified")
        with self.client.session_transaction() as sess:
            sess["user_id"] = self.other_owner_id
        self.assertEqual(self.client.post(f"/owner/cafe/{self.unclaimed_id}/edit").status_code, 403)
        with self.client.session_transaction() as sess:
            sess["user_id"] = self.owner_id
        edit_path = f"/owner/cafe/{self.unclaimed_id}/edit"
        token = self.cafe_form_token(edit_path)
        self.assertEqual(self.client.post(edit_path, data={"cafe_form_csrf": token, "name": "Edited Kota Café", "locality": "Talwandi"}).status_code, 302)

    def test_csv_import_keeps_valid_rows_and_skips_duplicate_or_malformed_rows(self):
        self.login_as(self.admin_id)
        stream = io.StringIO()
        writer = csv.writer(stream)
        writer.writerow(["name", "address", "locality", "rating", "info_source", "menu"])
        writer.writerow(["CSV Kota", "1 Main", "Talwandi", "4.2", "owner supplied", '[{"category":"Drinks","item":"Test item","price":10}]'])
        writer.writerow(["CSV Kota", "1 Main", "Talwandi", "4.2", "duplicate", ""])
        writer.writerow(["Bad Rating", "2 Main", "Talwandi", "excellent", "provided", ""])
        body = stream.getvalue()
        response = self.client.post("/admin/cafes/import", data={"file": (io.BytesIO(body.encode()), "cafes.csv")}, content_type="multipart/form-data")
        self.assertEqual(response.status_code, 302)
        with app.app_context():
            self.assertEqual(Cafe.query.filter_by(name="CSV Kota").count(), 1)
            self.assertEqual(Cafe.query.filter_by(name="Bad Rating").count(), 0)
            self.assertEqual(Cafe.query.filter_by(name="CSV Kota").one().categories[0].items[0].price, 10)
        self.assertEqual(self.client.get("/admin/cafes/sample.csv").status_code, 200)

    def test_mysql_migration_is_idempotent_and_keeps_directory_columns(self):
        with app.app_context():
            upgrade(db.engine)
            upgrade(db.engine)
            columns = {column["name"] for column in inspect(db.engine).get_columns("cafe")}
            claim_columns = {column["name"] for column in inspect(db.engine).get_columns("cafe_claims")}
            item_columns = {column["name"] for column in inspect(db.engine).get_columns("menu_item")}
            locality = next(column for column in inspect(db.engine).get_columns("cafe") if column["name"] == "locality")
            self.assertTrue({"claim_status", "verification_status", "is_active", "info_source", "updated_at"}.issubset(columns))
            self.assertIn("active_cafe_id", claim_columns)
            self.assertTrue({"description", "image_url"}.issubset(item_columns))
            self.assertTrue(locality["nullable"])

    def test_admin_can_reject_claim_and_reopen_claim_button(self):
        self.login_as(self.owner_id)
        self.client.post(f"/cafe/{self.unclaimed_id}/claim", data={"verification_details": "I can verify my café management relationship."})
        with app.app_context():
            claim_id = CafeClaim.query.filter_by(cafe_id=self.unclaimed_id).one().id
        with self.client.session_transaction() as sess:
            sess["user_id"] = self.admin_id
        self.client.post(f"/admin/claim/{claim_id}/reject")
        with app.app_context():
            cafe = db.session.get(Cafe, self.unclaimed_id)
            self.assertEqual(cafe.claim_status, "unclaimed")
            self.assertIsNone(cafe.owner_id)
        self.assertIn(b"Claim this caf\xc3\xa9", self.client.get(f"/cafe/{self.unclaimed_id}").data)


if __name__ == "__main__":
    unittest.main()
