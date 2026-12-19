from tests.test_public_directory import BrewdarWorkflowTests
from app import app, db
from models import Cafe


class RecommendationFilterTests(BrewdarWorkflowTests):
    def test_hard_filters_and_combined_filters(self):
        with app.app_context():
            target = db.session.get(Cafe, self.owned_id)
            target.cuisine = "Coffee, Bakery"
            target.vibe = "Cozy, Study Friendly"
            target.facilities = "Wifi, Outlets"
            target.avg_cost = 400
            target.price_range = "₹₹"
            target.rating = 4.5
            other = db.session.get(Cafe, self.public_id)
            other.cuisine, other.vibe, other.facilities = "Tea", "Quiet", "Parking"
            other.avg_cost, other.rating = 250, 3.5
            db.session.commit()
        cases = [
            ({"category": "coffee"}, self.owned_id),
            ({"vibe": "study friendly"}, self.owned_id),
            ({"facility": "wifi,outlets"}, self.owned_id),
            ({"max_cost": "300"}, self.public_id),
            ({"rating": "4"}, self.owned_id),
            ({"city": "Vigyan Nagar"}, self.owned_id),
            ({"price_range": "₹₹"}, self.owned_id),
            ({"q": "Kota Claimed"}, self.owned_id),
            ({"category": "coffee", "vibe": "cozy", "facility": "wifi,outlets", "max_cost": "500", "rating": "4", "city": "Vigyan Nagar", "price_range": "₹₹"}, self.owned_id),
        ]
        for params, expected in cases:
            response = self.client.get("/cafes", query_string=params)
            self.assertEqual(response.status_code, 200)
            expected_name = b"Kota Claimed" if expected == self.owned_id else b"Kota Unclaimed"
            other_name = b"Kota Unclaimed" if expected == self.owned_id else b"Kota Claimed"
            self.assertIn(expected_name, response.data)
            self.assertNotIn(other_name, response.data)

    def test_match_order_is_deterministic_and_unknown_budget_is_excluded(self):
        with app.app_context():
            db.session.get(Cafe, self.owned_id).avg_cost = 400
            db.session.get(Cafe, self.public_id).avg_cost = None
            db.session.commit()
        first = self.client.get("/cafes", query_string={"sort": "match", "max_cost": 500})
        second = self.client.get("/cafes", query_string={"sort": "match", "max_cost": 500})
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.data, second.data)
        self.assertIn(b"without an average cost", first.data)
        self.assertNotIn(b"Kota Unclaimed", first.data)

    def test_discovery_moods_are_derived_from_recorded_cuisine(self):
        with app.app_context():
            cafe = db.session.get(Cafe, self.owned_id)
            cafe.cuisine = "coffee; bakery"
            db.session.commit()
        options = self.client.get("/cafes")
        self.assertIn(b"Coffee &amp; conversation", options.data)
        matched = self.client.get("/cafes", query_string={"vibe": "Coffee & conversation", "sort": "match"})
        self.assertIn(b"Kota Claimed", matched.data)

    def test_facility_options_and_filters_use_explicit_description_evidence(self):
        with app.app_context():
            cafe = db.session.get(Cafe, self.owned_id)
            cafe.description = "A quiet café with garden seating and Wi-Fi."
            db.session.commit()
        options = self.client.get("/cafes")
        self.assertIn(b"Outdoor seating", options.data)
        self.assertIn(b"Wi-Fi", options.data)
        matched = self.client.get("/cafes", query_string=[("facility", "Outdoor seating"), ("facility", "Wi-Fi")])
        self.assertIn(b"Kota Claimed", matched.data)
        self.assertNotIn(b"Kota Unclaimed", matched.data)
