import io
import unittest
import csv
from sqlalchemy import create_engine, text, inspect

from app import app, db
from models import Cafe, CafeClaim, User
from migrations.public_directory import upgrade


class PublicDirectoryTests(unittest.TestCase):
    def setUp(self):
        app.config.update(TESTING=True, SECRET_KEY="test-secret", SQLALCHEMY_DATABASE_URI="sqlite:///:memory:")
        with app.app_context():
            db.drop_all()
            db.create_all()
            self.student = User(username="Student", email="student@test.local", password_hash="x", role="student")
            self.owner = User(username="Owner", email="owner@test.local", password_hash="x", role="owner")
            self.other_owner = User(username="Other", email="other@test.local", password_hash="x", role="owner")
            self.admin = User(username="Admin", email="admin@test.local", password_hash="x", role="admin")
            db.session.add_all([self.student, self.owner, self.other_owner, self.admin])
            db.session.flush()
            self.unclaimed = Cafe(name="Kota Unclaimed", locality="Talwandi", approval_status="approved", claim_status="unclaimed", is_active=True)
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
            db.session.remove()
            db.drop_all()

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
        self.assertEqual(self.client.post(f"/owner/cafe/{self.unclaimed_id}/edit", data={"name": "Edited Kota Café", "locality": "Talwandi"}).status_code, 302)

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

    def test_migration_adds_directory_columns_and_quarantines_old_seed_records(self):
        engine = create_engine("sqlite:///:memory:")
        with engine.begin() as connection:
            connection.execute(text("CREATE TABLE user (id INTEGER PRIMARY KEY)"))
            connection.execute(text("CREATE TABLE cafe (id INTEGER PRIMARY KEY, owner_id INTEGER, name VARCHAR(140), locality VARCHAR(100) NOT NULL, approval_status VARCHAR(20), created_at DATETIME)"))
            connection.execute(text("CREATE TABLE cafe_photo (id INTEGER PRIMARY KEY, cafe_id INTEGER REFERENCES cafe(id), image_url TEXT)"))
            connection.execute(text("INSERT INTO cafe (id, owner_id, name, locality, approval_status, created_at) VALUES (1, NULL, 'The Reading Room', 'Kota', 'approved', '2025-01-01')"))
            connection.execute(text("INSERT INTO cafe (id, owner_id, name, locality, approval_status, created_at) VALUES (2, 7, 'Existing Owner Café', 'Kota', 'approved', '2025-01-01')"))
            connection.execute(text("INSERT INTO cafe_photo VALUES (1, 2, 'image')"))
        upgrade(engine)
        columns = {column["name"] for column in inspect(engine).get_columns("cafe")}
        self.assertTrue({"claim_status", "verification_status", "is_active", "info_source", "updated_at"}.issubset(columns))
        locality_column = next(column for column in inspect(engine).get_columns("cafe") if column["name"] == "locality")
        self.assertTrue(locality_column["nullable"])
        with engine.connect() as connection:
            rows = connection.execute(text("SELECT name, is_active, claim_status, verification_status FROM cafe ORDER BY id")).all()
            foreign_keys = connection.execute(text("PRAGMA foreign_key_list(cafe_photo)")).all()
            connection.execute(text("INSERT INTO cafe (name, locality, approval_status, claim_status, verification_status, is_active, created_at, updated_at) VALUES ('No locality', NULL, 'approved', 'unclaimed', 'unverified', 1, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"))
        self.assertEqual(tuple(rows[0]), ("The Reading Room", 0, "unclaimed", "unverified"))
        self.assertEqual(tuple(rows[1]), ("Existing Owner Café", 1, "claimed", "verified"))
        self.assertTrue(any(row[2] == "cafe" for row in foreign_keys))
        engine.dispose()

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
