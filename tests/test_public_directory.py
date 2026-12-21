import csv
import io
import os
import re
import sys
import unittest
from datetime import date, time, timedelta
from pathlib import Path

os.environ["DATABASE_URL"] = "sqlite:///:memory:"

from app import app, db
from models import (ActivityLog, Booking, CafeTable, Cafe, CafeClaim, CafePhoto, CafeView, Event,
                    CafePhotoCandidate, Favourite, MenuCategory, MenuImport, MenuImportItem, MenuItem,
                    Notification, Offer, Review, User)
from migrations.public_directory import upgrade

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from import_osm_cafes import publication_decision


class BrewdarWorkflowTests(unittest.TestCase):
    def setUp(self):
        app.config.update(TESTING=True, SECRET_KEY="test-secret", WTF_CSRF_ENABLED=True)
        self.client = app.test_client()
        with app.app_context():
            db.drop_all()
            db.create_all()
            self.student = User(username="Student", email="student@test.local", password_hash="x", role="student")
            self.owner = User(username="Owner", email="owner@test.local", password_hash="x", role="owner")
            self.other_owner = User(username="Other", email="other@test.local", password_hash="x", role="owner")
            self.admin = User(username="Admin", email="admin@test.local", password_hash="x", role="admin")
            db.session.add_all([self.student, self.owner, self.other_owner, self.admin])
            db.session.flush()
            self.student_id, self.owner_id = self.student.id, self.owner.id
            self.other_owner_id, self.admin_id = self.other_owner.id, self.admin.id
            self.public = Cafe(name="Kota Unclaimed", locality="Talwandi", approval_status="approved", claim_status="unclaimed", is_active=True)
            self.owned = Cafe(name="Kota Claimed", locality="Vigyan Nagar", owner_id=self.owner.id, approval_status="approved", claim_status="claimed", verification_status="verified", is_active=True)
            self.nulls = Cafe(name="Null fields café", approval_status="approved", claim_status="unclaimed", is_active=True)
            self.inactive = Cafe(name="Inactive café", approval_status="approved", claim_status="unclaimed", is_active=False)
            db.session.add_all([self.public, self.owned, self.nulls, self.inactive])
            db.session.commit()
            self.public_id, self.owned_id, self.nulls_id = self.public.id, self.owned.id, self.nulls.id

    def tearDown(self):
        with app.app_context():
            db.session.remove()
            db.drop_all()

    def login(self, user_id):
        with self.client.session_transaction() as session:
            from auth import LoginSession, digest, utcnow
            nonce = os.urandom(32).hex()
            with app.app_context():
                db.session.add(LoginSession(user_id=user_id, digest=digest(nonce),
                                            expires_at=utcnow() + timedelta(hours=1)))
                db.session.commit()
            session["login_nonce"] = nonce
            session["user_id"] = user_id
            session["csrf_token"] = "csrf-test"

    def post(self, path, data=None, **kwargs):
        data = dict(data or {})
        with self.client.session_transaction() as session:
            session.setdefault("csrf_token", "csrf-test")
            data.setdefault("csrf_token", session["csrf_token"])
        return self.client.post(path, data=data, **kwargs)

    def test_public_and_claimed_list_once_and_recommend_with_null_fields(self):
        self.login(self.student_id)
        for path in ("/cafes", "/"):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.data.count(b"Kota Unclaimed"), 1)
            self.assertEqual(response.data.count(b"Kota Claimed"), 1)
            self.assertNotIn(b"Inactive caf\xc3\xa9", response.data)
        filtered = self.client.get("/cafes", query_string={"q": "Kota Unclaimed", "city": "Talwandi", "sort": "name"})
        self.assertEqual(filtered.status_code, 200)
        self.assertIn(b"Kota Unclaimed", filtered.data)
        recommendation = self.client.get("/recommendations")
        self.assertEqual(recommendation.status_code, 302)
        self.assertIn("/cafes?sort=match", recommendation.location)
        detail = self.client.get(f"/cafe/{self.nulls_id}")
        self.assertEqual(detail.status_code, 200)
        self.assertIn(b"Address not available", detail.data)
        self.assertIn(b"Photo coming soon", detail.data)

    def test_claim_lifecycle_and_duplicate_or_unauthorized_claims(self):
        self.login(self.owner_id)
        details = "I operate this cafe and can provide business registration evidence."
        evidence = "https://example.test/business-verification"
        self.assertEqual(self.post(f"/cafe/{self.public_id}/claim", {"verification_details": details}).status_code, 400)
        self.assertEqual(self.post(f"/cafe/{self.public_id}/claim", {"verification_details": details, "evidence_url": evidence}).status_code, 302)
        self.assertIn(b"Kota Unclaimed", self.client.get("/cafes").data)
        with app.app_context():
            cafe = db.session.get(Cafe, self.public_id)
            claim = CafeClaim.query.filter_by(cafe_id=self.public_id).one()
            self.assertEqual(cafe.claim_status, "pending")
            self.assertIsNone(cafe.owner_id)
            claim_id = claim.id
        self.assertEqual(self.post(f"/cafe/{self.public_id}/claim", {"verification_details": details, "evidence_url": evidence}).status_code, 302)
        self.assertEqual(self.post(f"/owner/cafe/{self.public_id}/menu", {"item": "x", "price": "2"}).status_code, 403)
        self.login(self.admin_id)
        self.assertEqual(self.post(f"/admin/claim/{claim_id}/approve").status_code, 302)
        self.assertIn(b"Approved claims", self.client.get("/admin/claims").data)
        with app.app_context():
            cafe = db.session.get(Cafe, self.public_id)
            self.assertEqual(cafe.owner_id, self.owner_id)
            self.assertEqual(cafe.claim_status, "claimed")
            self.assertEqual(cafe.approval_status, "approved")
        self.login(self.other_owner_id)
        self.assertEqual(self.client.get(f"/owner/cafe/{self.public_id}/edit").status_code, 403)
        self.login(self.owner_id)
        self.assertEqual(self.client.get(f"/owner/cafe/{self.public_id}/edit").status_code, 200)

    def test_auto_publication_requires_area_cafe_classification_and_conflict_free_sources(self):
        geometry = [{"geometry": {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]}}]
        record = {
            "name": "Source café", "latitude": 0.5, "longitude": 0.5,
            "matched_search_areas": [{"osm_id": "42"}],
            "source_records": [{"provider": "overture", "source_id": "venue-1", "confidence": 0.91,
                                "source_data": {"taxonomy_primary": "cafe", "basic_category": "cafe"}}],
        }
        self.assertEqual(publication_decision(record, {"42"}, geometry), (True, []))
        outside = dict(record, longitude=1.5)
        self.assertFalse(publication_decision(outside, {"42"}, geometry)[0])
        conflicted = dict(record, source_conflicts=["address"])
        self.assertFalse(publication_decision(conflicted, {"42"}, geometry)[0])
        weak_source = dict(record, source_records=[{"provider": "overture", "source_id": "venue-1", "confidence": 0.69,
                                                      "source_data": {"taxonomy_primary": "cafe", "basic_category": "cafe"}}])
        self.assertFalse(publication_decision(weak_source, {"42"}, geometry)[0])
        duplicate = dict(record, possible_duplicate_review=True)
        self.assertFalse(publication_decision(duplicate, {"42"}, geometry)[0])
        internet_cafe = dict(record, source_records=[{"provider": "overture", "source_id": "venue-2", "confidence": 0.95,
                                                        "source_data": {"taxonomy_primary": "internet_cafe", "basic_category": "cafe"}}])
        self.assertFalse(publication_decision(internet_cafe, {"42"}, geometry)[0])

    def test_claim_review_states_and_owner_followup_require_admin_approval(self):
        self.login(self.owner_id)
        details = "I manage this café and can share ownership records for admin review."
        self.post(f"/cafe/{self.public_id}/claim", {"verification_details": details,
                                                     "evidence_url": "https://example.test/owner-proof"})
        with app.app_context():
            claim = CafeClaim.query.filter_by(cafe_id=self.public_id).one()
            claim_id = claim.id
        self.login(self.admin_id)
        self.post(f"/admin/claim/{claim_id}/under_review")
        with app.app_context():
            self.assertEqual(db.session.get(CafeClaim, claim_id).status, "under_review")
        self.post(f"/admin/claim/{claim_id}/info_required", {"admin_note": "Please share the registered business contact."})
        self.login(self.owner_id)
        self.assertEqual(self.client.get("/owner/dashboard").status_code, 200)
        self.assertEqual(self.client.get(f"/owner/cafe/{self.public_id}/edit").status_code, 403)
        self.assertIn(b"Info Required", self.client.get("/owner/onboarding").data)
        self.post(f"/owner/claim/{claim_id}/followup", {"verification_details": "Registered contact is available for verification."})
        with app.app_context():
            self.assertEqual(db.session.get(CafeClaim, claim_id).status, "pending")
            self.assertIn("Owner follow-up", db.session.get(CafeClaim, claim_id).verification_details)
        self.login(self.admin_id)
        self.post(f"/admin/claim/{claim_id}/approve")
        self.login(self.owner_id)
        self.assertEqual(self.client.get(f"/owner/cafe/{self.public_id}/edit").status_code, 200)

    def test_claim_evidence_is_private_and_admin_only(self):
        import io
        from app import CLAIM_EVIDENCE_FOLDER
        self.login(self.owner_id)
        response = self.post(f"/cafe/{self.public_id}/claim", {
            "verification_details": "I have business records to verify this café relationship.",
            "evidence_file": (io.BytesIO(b"%PDF-1.7 evidence"), "registration.pdf"),
        })
        self.assertEqual(response.status_code, 302)
        with app.app_context():
            claim = CafeClaim.query.filter_by(cafe_id=self.public_id).one()
            evidence_path = claim.evidence_path
            self.assertTrue(evidence_path)
            self.assertTrue(os.path.isfile(os.path.join(CLAIM_EVIDENCE_FOLDER, evidence_path)))
        self.login(self.student_id)
        self.assertEqual(self.client.get(f"/admin/claim/{claim.id}/evidence").status_code, 403)
        self.login(self.admin_id)
        download = self.client.get(f"/admin/claim/{claim.id}/evidence")
        self.assertEqual(download.status_code, 200)
        self.assertIn("attachment", download.headers.get("Content-Disposition", ""))
        self.assertEqual(self.client.get(f"/uploads/{evidence_path}").status_code, 404)
        download.close()
        os.remove(os.path.join(CLAIM_EVIDENCE_FOLDER, evidence_path))

    def test_owner_registration_goes_to_onboarding_and_new_listing_stays_read_only(self):
        response = self.post("/register", {"username": "New Partner", "email": "partner@test.local",
                                           "password": "secure-test-password", "confirm_password": "secure-test-password",
                                           "role": "owner"})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.location.endswith("/owner/onboarding"))
        form = self.client.get("/owner/cafe/new")
        form_token = re.search(rb'name="cafe_form_csrf" value="([^"]+)"', form.data).group(1).decode()
        submitted = self.post("/owner/cafe/new", {"cafe_form_csrf": form_token, "name": "Submitted Café", "address": "7 Main Road",
                                                   "locality": "Talwandi", "contact": "+911234567890",
                                                   "description": "A new café submission for review.",
                                                   "cuisine": "Coffee shop",
                                                   "claim_verification_details": "I operate Submitted Café and can provide the business registration proof for review.",
                                                   "claim_evidence_url": "https://example.test/registration"})
        self.assertEqual(submitted.status_code, 302)
        with app.app_context():
            cafe = Cafe.query.filter_by(name="Submitted Café").one()
            self.assertEqual(cafe.approval_status, "pending")
            self.assertEqual(cafe.verification_status, "unverified")
            self.assertIsNone(cafe.owner_id)
            claim = CafeClaim.query.filter_by(cafe_id=cafe.id).one()
            self.assertEqual(claim.status, "pending")
            claim_id = claim.id
            cafe_id = cafe.id
        self.assertTrue(self.client.get("/owner/dashboard").location.endswith("/owner/onboarding"))
        self.assertEqual(self.client.get(f"/owner/cafe/{cafe_id}/edit").status_code, 403)
        self.login(self.admin_id)
        self.assertEqual(self.post(f"/admin/cafe/{cafe_id}/approve").status_code, 404)
        claims_page = self.client.get("/admin/claims")
        self.assertEqual(claims_page.status_code, 200)
        self.assertIn(b"Submitted Caf", claims_page.data)
        self.post(f"/admin/claim/{claim_id}/reject")
        self.assertIn(b"Rejected claims", self.client.get("/admin/claims").data)
        with app.app_context():
            self.assertEqual(db.session.get(Cafe, cafe_id).approval_status, "rejected")
            self.assertIsNone(db.session.get(Cafe, cafe_id).owner_id)
            partner_id = User.query.filter_by(email="partner@test.local").one().id
        self.login(partner_id)
        self.assertIn(b"Rejected", self.client.get("/owner/onboarding").data)
        self.assertIn(b"Kota Unclaimed", self.client.get("/cafes").data)
        self.assertEqual(self.client.get(f"/owner/cafe/{cafe_id}/edit").status_code, 403)

    def test_reviews_are_moderated_and_internal_rating_never_overwrites_source_rating(self):
        self.login(self.student_id)
        self.assertEqual(self.post(f"/cafe/{self.public_id}", {"rating": "5", "body": "Nice coffee."}).status_code, 302)
        with app.app_context():
            review = Review.query.one()
            self.assertEqual(review.status, "pending")
            review_id = review.id
        self.assertNotIn(b"Nice coffee", self.client.get(f"/cafe/{self.public_id}").data)
        self.login(self.admin_id)
        self.assertEqual(self.post(f"/admin/moderate/review/{review_id}/approve").status_code, 302)
        with app.app_context():
            cafe = db.session.get(Cafe, self.public_id)
            self.assertEqual(cafe.rating, 5)
            self.assertEqual(cafe.rating_source, "Brewdar reviews")
        self.assertIn(b"Nice coffee", self.client.get(f"/cafe/{self.public_id}").data)

    def test_only_verified_cafe_owner_can_respond_to_approved_review(self):
        with app.app_context():
            review = Review(cafe_id=self.owned_id, user_id=self.student_id, rating=4, body="Good espresso", status="approved")
            db.session.add(review)
            db.session.commit()
            review_id = review.id
        self.login(self.other_owner_id)
        self.assertEqual(self.post(f"/owner/review/{review_id}/respond", {"owner_response": "Thanks for visiting."}).status_code, 403)
        self.login(self.owner_id)
        self.assertEqual(self.post(f"/owner/review/{review_id}/respond", {"owner_response": "Thanks for visiting."}).status_code, 302)
        self.assertIn(b"Thanks for visiting", self.client.get(f"/cafe/{self.owned_id}").data)

    def test_booking_requests_owner_decisions_and_notifications(self):
        with app.app_context():
            db.session.get(Cafe, self.owned_id).booking_minutes = 45
            db.session.add(CafeTable(cafe_id=self.owned_id, number=1, seats=4))
            db.session.commit()
        self.login(self.student_id)
        response = self.post(f"/cafe/{self.owned_id}/booking", {"date": (date.today() + timedelta(days=1)).isoformat(), "time": "14:30", "party_size": "3", "note": "Window table"})
        self.assertEqual(response.status_code, 302)
        with app.app_context():
            booking = Booking.query.one()
            booking_id = booking.id
            self.assertEqual(booking.status, "pending")
            self.assertEqual(Notification.query.filter_by(user_id=self.owner_id).count(), 1)
        self.login(self.owner_id)
        self.assertEqual(self.post(f"/owner/booking/{booking_id}/confirm").status_code, 302)
        with app.app_context():
            self.assertEqual(db.session.get(Booking, booking_id).status, "confirmed")
            self.assertEqual(Notification.query.filter_by(user_id=self.student_id).count(), 1)
        self.assertEqual(self.client.get("/owner/dashboard").status_code, 200)

    def test_completed_bookings_are_in_bookings_and_visits_route_is_removed(self):
        with app.app_context():
            db.session.add_all([
                Booking(user_id=self.student_id, cafe_id=self.owned_id,
                        booking_date=date.today() + timedelta(days=2), booking_time=time(12, 30),
                        party_size=2, status="confirmed"),
                Booking(user_id=self.student_id, cafe_id=self.owned_id,
                        booking_date=date.today() - timedelta(days=2), booking_time=time(15, 0),
                        party_size=1, status="completed"),
            ])
            db.session.commit()
        self.login(self.student_id)
        upcoming = self.client.get("/bookings")
        self.assertEqual(upcoming.status_code, 200)
        self.assertEqual(upcoming.data.count(b"Kota Claimed"), 2)
        self.assertIn(b"Confirmed", upcoming.data)
        self.assertIn(b"Completed", upcoming.data)
        self.assertEqual(self.client.get("/visits").status_code, 404)

    def test_csv_import_valid_duplicate_malformed_safe_and_idempotent(self):
        from app import import_cafe_csv
        body = "name,address,locality,rating,info_source\nValid Cafe,1 Main,Talwandi,,source\nValid Cafe,1 Main,Talwandi,,duplicate\nBad Rating,2 Main,Talwandi,excellent,source\n"
        with app.app_context():
            imported, errors = import_cafe_csv(io.BytesIO(body.encode()))
            self.assertEqual(imported, 1)
            self.assertEqual(len(errors), 2)
            imported_again, errors_again = import_cafe_csv(io.BytesIO(body.encode()))
            self.assertEqual(imported_again, 0)
            self.assertEqual(Cafe.query.filter_by(name="Valid Cafe").count(), 1)
            self.assertIsNone(Cafe.query.filter_by(name="Valid Cafe").one().rating)

    def test_favourite_json_is_private_idempotent_and_counts_visible_cafes(self):
        url = f"/favourite/{self.public_id}"
        headers = {"Accept": "application/json"}
        self.login(self.student_id)
        self.assertEqual(self.client.post(url, headers=headers).status_code, 400)
        self.assertEqual(self.post(url, {"saved": "invalid"}, headers=headers).status_code, 400)
        for state, count in [(True, 1), (True, 1), (False, 0), (False, 0)]:
            result = self.post(url, {"saved": str(int(state))}, headers=headers)
            self.assertEqual(result.json, dict(saved=state, count=count, cafe_id=self.public_id))
            for path in ("/", "/cafes", "/favourites", f"/cafe/{self.public_id}"):
                html = self.client.get(path).get_data(as_text=True)
                self.assertIn(f'data-saved-count>{count}</span>', html)
                if path != "/favourites" or state:
                    self.assertIn(f'data-favourite="{self.public_id}"', html)
        self.login(self.owner_id)
        self.assertEqual(self.post(url, {"saved": "1"}, headers=headers).status_code, 403)

    def test_csrf_required_and_favourite_unique(self):
        self.login(self.student_id)
        self.assertEqual(self.client.post(f"/favourite/{self.public_id}").status_code, 400)
        self.assertEqual(self.post(f"/favourite/{self.public_id}").status_code, 302)
        self.assertEqual(self.post(f"/favourite/{self.public_id}").status_code, 302)
        with app.app_context():
            self.assertEqual(Favourite.query.count(), 0)

    def test_owner_metrics_only_use_database_counts_and_admin_dashboard_renders(self):
        with app.app_context():
            db.session.add_all([CafeView(cafe_id=self.owned_id), Favourite(user_id=self.student_id, cafe_id=self.owned_id),
                                Review(cafe_id=self.owned_id, user_id=self.student_id, rating=4, body="Good", status="approved")])
            db.session.commit()
        self.login(self.owner_id)
        dashboard = self.client.get("/owner/dashboard")
        self.assertEqual(dashboard.status_code, 200)
        self.assertIn(b"Profile views", dashboard.data)
        for section in ("cafes", "information", "menu", "photos", "offers", "events", "bookings", "reviews", "analytics"):
            with self.subTest(owner_section=section):
                page = self.client.get(f"/owner/{section}")
                self.assertEqual(page.status_code, 200)
                self.assertIn(b'aria-label="Owner navigation"', page.data)
        self.assertEqual(self.client.get("/owner/settings").status_code, 404)
        self.login(self.admin_id)
        admin_dashboard = self.client.get("/admin/dashboard")
        self.assertEqual(admin_dashboard.status_code, 200)
        self.assertIn(b"Pending claims", admin_dashboard.data)
        self.assertIn(b"Approved / rejected claims", admin_dashboard.data)

    def test_contact_form_persists_and_admin_can_resolve_message(self):
        response = self.post("/contact", {"name": "Visitor", "email": "visitor@example.test", "message": "Please add a café suggestion."})
        self.assertEqual(response.status_code, 302)
        with app.app_context():
            from models import ContactMessage
            message = ContactMessage.query.one()
            message_id = message.id
            self.assertEqual(message.status, "open")
        self.login(self.admin_id)
        self.assertIn(b"Please add a caf", self.client.get("/admin/dashboard").data)
        self.assertEqual(self.post(f"/admin/contact/{message_id}/resolve").status_code, 302)
        with app.app_context():
            self.assertEqual(db.session.get(ContactMessage, message_id).status, "resolved")

    def test_ocr_menu_parser_requires_explicit_currency_and_never_guesses_price(self):
        from menu_ocr import parse_menu_lines
        entries = parse_menu_lines([("Latte ₹180", 96), ("Masala chai", 99), ("Brownie Rs. 120", 60)])
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0]["item_name"], "Latte")
        self.assertEqual(entries[0]["price"], 180)
        self.assertEqual(entries[1]["price"], 120)
        self.assertTrue(entries[1]["needs_review"])
        self.assertEqual(entries[1]["category_name"], "desserts")

    def test_public_auth_and_static_routes_render(self):
        self.assertEqual(self.client.get("/").status_code, 302)
        paths = ["/cafes", "/compare", "/offers", "/events",
                 "/about", "/contact", "/login", "/register", "/admin/login", f"/cafe/{self.public_id}"]
        for path in paths:
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                if path in ("/login", "/register"):
                    self.assertIn(b'class="auth-form"', response.data)
                    self.assertNotIn(b'class="auth-card"', response.data)
                elif path in ("/cafes", "/compare", "/offers", "/events", "/about", "/contact", f"/cafe/{self.public_id}"):
                    self.assertIn(b'aria-label="Customer navigation"', response.data)
        for legacy_path in ("/discover", "/recommendations"):
            with self.subTest(legacy_path=legacy_path):
                legacy = self.client.get(legacy_path)
                self.assertEqual(legacy.status_code, 302)
                self.assertTrue(legacy.location.startswith("/cafes"))
        self.login(self.student_id)
        directory = self.client.get("/cafes")
        self.assertEqual(directory.data.count(b'class="app-primary-nav"'), 1)
        for item in (b"Home", b"Explore caf", b"Offers", b"Events", b"Bookings", b"Favorites", b"Compare"):
            self.assertIn(item, directory.data)
        self.assertNotIn(b"<span>Visits</span>", directory.data)
        self.assertNotIn(b'class="customer-topbar"', directory.data)
        response = self.post("/register", {"username": "New Student", "email": "new@test.local",
                                            "password": "secure-test-password", "confirm_password": "secure-test-password", "role": "student"})
        self.assertEqual(response.status_code, 302)
        with app.app_context():
            user = User.query.filter_by(email="new@test.local").one()
            self.assertEqual(user.role, "student")

    def test_customer_editorial_pages_and_home_search_order(self):
        with app.app_context():
            db.session.add_all([
                Offer(cafe_id=self.public_id, title="A real offer", description="Recorded offer details.", approval_status="approved"),
                Event(cafe_id=self.public_id, title="A real event", description="Recorded event details.", event_date=date.today() + timedelta(days=3), approval_status="approved"),
                Booking(user_id=self.student_id, cafe_id=self.public_id, booking_date=date.today() + timedelta(days=4),
                        booking_time=time(13, 30), party_size=2, status="confirmed"),
                CafePhoto(cafe_id=self.public_id, image_url="images/customer-hero-cafe.jpg", is_main=True),
            ])
            db.session.commit()
        self.login(self.student_id)
        home = self.client.get("/")
        self.assertEqual(home.status_code, 200)
        self.assertIn(b'name="q"', home.data)
        self.assertIn(b'Search cafes, locations and experiences', home.data)
        self.assertLess(home.data.index(b"home-search-section"), home.data.index(b"home-discovery-highlights"))
        self.assertLess(home.data.index(b"home-mood-section"), home.data.index(b"home-cafe-section"))
        self.assertRegex(home.data, rb'class="customer-cafes">\s*<article class="cafe-card"')
        self.assertIn(b'class="photo-wrap"', home.data)
        self.assertIn(b"A real offer", home.data)
        self.assertIn(b"A real event", home.data)
        self.assertIn(b'data-favourite=', home.data)
        self.assertLess(home.data.index(b"home-discovery-highlights"), home.data.index(b"home-mood-section"))
        explore = self.client.get("/cafes?q=Kota")
        self.assertEqual(explore.status_code, 200)
        self.assertIn(b'class="home-search-form"', explore.data)
        self.assertEqual(explore.data.count(b'name="q"'), 1)
        for path, hero in (("/cafes", b"editorial-hero--explore"), ("/offers", b"editorial-hero--offers"),
                            ("/events", b"editorial-hero--events"), ("/bookings", b"editorial-hero--bookings"),
                            ("/favourites", b"editorial-hero--favorites"), ("/compare", b"editorial-hero--compare")):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertIn(hero, response.data)
        bookings = self.client.get("/bookings")
        self.assertIn(b"--editorial-hero-image: url('/static/images/customer-hero-cafe.jpg')", bookings.data)
        compared = self.client.get(f"/compare?id={self.public_id}&id={self.owned_id}")
        self.assertEqual(compared.status_code, 200)
        self.assertIn(b"comparison-table", compared.data)
        self.assertIn(b"Kota Unclaimed", compared.data)
        self.assertIn(b"Kota Claimed", compared.data)

    def test_root_routes_anonymous_students_owners_and_admins_to_their_entry_page(self):
        self.assertEqual(self.client.get("/", follow_redirects=True).request.path, "/login")
        self.login(self.student_id)
        with app.app_context():
            db.session.add(Event(cafe_id=self.owned_id, title="Community coffee hour",
                                 description="A listed gathering", event_date=date.today() + timedelta(days=3),
                                 approval_status="approved"))
            db.session.commit()
        student_response = self.client.get("/")
        self.assertEqual(student_response.status_code, 200)
        self.assertIn(b"Explore by mood", student_response.data)
        self.assertIn(b"Your next favourite corner is waiting", student_response.data)
        self.assertIn(b"Community coffee hour", student_response.data)
        self.assertIn(b'aria-label="Customer navigation"', student_response.data)
        self.login(self.owner_id)
        owner_response = self.client.get("/")
        self.assertEqual(owner_response.status_code, 302)
        self.assertIn("/owner/dashboard", owner_response.location)
        self.assertIn(b'aria-label="Owner navigation"', self.client.get(owner_response.location).data)
        self.login(self.admin_id)
        admin_response = self.client.get("/")
        self.assertEqual(admin_response.status_code, 302)
        self.assertEqual("/admin", admin_response.location)
        self.assertIn(b'aria-label="Administrator navigation"', self.client.get(admin_response.location).data)

    def test_pending_offers_and_events_are_not_public_until_admin_approval(self):
        self.login(self.owner_id)
        self.post(f"/owner/cafe/{self.owned_id}/offer", {"title": "Student offer", "discount": "10%"})
        self.post(f"/owner/cafe/{self.owned_id}/event", {"title": "Study session", "date": (date.today() + timedelta(days=5)).isoformat()})
        self.assertNotIn(b"Student offer", self.client.get("/offers").data)
        self.assertNotIn(b"Study session", self.client.get("/events").data)
        with app.app_context():
            offer_id, event_id = Offer.query.one().id, Event.query.one().id
        self.login(self.admin_id)
        self.post(f"/admin/moderate/offer/{offer_id}/approve")
        self.post(f"/admin/moderate/event/{event_id}/approve")
        self.assertIn(b"Student offer", self.client.get("/offers").data)
        self.assertIn(b"Study session", self.client.get("/events").data)

    def test_pending_cafes_and_photo_candidates_stay_private_until_admin_review(self):
        with app.app_context():
            pending = Cafe(name="Pending source café", locality="Kunadi", approval_status="pending",
                           claim_status="unclaimed", is_active=True)
            db.session.add(pending)
            db.session.flush()
            candidate = CafePhotoCandidate(cafe_id=pending.id,
                image_url="https://images.example.test/cafe.jpg",
                source_url="https://commons.wikimedia.org/wiki/File:Cafe.jpg",
                image_title="File:Cafe.jpg", creator="Photo author", licence_name="CC BY 4.0",
                licence_url="https://creativecommons.org/licenses/by/4.0/", attribution="Photo author, CC BY 4.0",
                mime_type="image/jpeg", status="pending", discovery_method="test candidate")
            db.session.add(candidate)
            db.session.commit()
            pending_id, candidate_id = pending.id, candidate.id
        self.assertNotIn("Pending source café".encode("utf-8"), self.client.get("/cafes").data)
        self.assertEqual(self.client.get(f"/cafe/{pending_id}").status_code, 404)
        self.login(self.student_id)
        self.assertEqual(self.client.get("/admin/photos").status_code, 403)
        self.login(self.admin_id)
        self.assertEqual(self.client.get("/admin/photos").status_code, 200)
        self.post(f"/admin/photo-candidate/{candidate_id}/approve", {
            "image_url": "https://images.example.test/cafe.jpg",
            "source_url": "https://commons.wikimedia.org/wiki/File:Cafe.jpg",
            "licence_name": "CC BY 4.0",
            "licence_url": "https://creativecommons.org/licenses/by/4.0/",
        })
        with app.app_context():
            self.assertEqual(db.session.get(CafePhotoCandidate, candidate_id).status, "pending")
        self.post(f"/admin/photo-candidate/{candidate_id}/approve", {
            "image_url": "https://images.example.test/cafe.jpg",
            "source_url": "https://commons.wikimedia.org/wiki/File:Cafe.jpg",
            "licence_name": "CC BY 4.0",
            "licence_url": "https://creativecommons.org/licenses/by/4.0/",
            "confirm_match": "yes", "confirm_licence": "yes", "is_primary": "yes",
        })
        with app.app_context():
            self.assertEqual(db.session.get(CafePhotoCandidate, candidate_id).status, "approved")
            approved_photo = CafePhoto.query.filter_by(cafe_id=pending_id).one()
            self.assertTrue(approved_photo.is_approved)
            self.assertTrue(approved_photo.is_main)

    def test_migrations_idempotent_on_existing_schema(self):
        with app.app_context():
            upgrade(db.engine)
            upgrade(db.engine)


if __name__ == "__main__":
    unittest.main()
