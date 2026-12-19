"""Exercise visible strings without replacing restaurant data."""
import unittest
from tests.test_public_directory import BrewdarWorkflowTests as Fixture
from app import app, db
from models import Cafe


class CopyTests(unittest.TestCase):
    setUp = Fixture.setUp
    tearDown = Fixture.tearDown
    login = Fixture.login

    def test_brand_and_counts(self):
        with app.app_context():
            for i in range(9):
                db.session.add(Cafe(name=f"Café Example {i}",is_active=True,approval_status="approved"))
            db.session.commit()
        for query, label in [("Example 0","1 cafe found"),("Example","9 cafes found"),("absent","0 cafes found")]:
            result = self.client.get("/cafes",query_string={"q":query})
            self.assertEqual(result.status_code,200)
            html = result.get_data(as_text=True)
            self.assertIn("<h2>"+label+"</h2>",html)
            self.assertIn("Search cafes",html)
            self.assertIn("Explore Kota cafes · Brewdar</title>",html)
            self.assertIn(">Brewdar<",html)
            self.assertNotIn(">brewdar<",html)
            if query!="absent":
                self.assertIn("Café Example 0",html)

    def test_shared_pages(self):
        for role, paths in [(None,["/login","/register","/offers","/events","/compare"]),
                            (self.student_id,["/","/profile","/favourites","/bookings"]),
                            (self.owner_id,["/owner/dashboard","/owner/cafes"]),
                            (self.admin_id,["/admin","/admin/cafes"])]:
            if role:
                self.login(role)
            for path in paths:
                with self.subTest(path=path):
                    res=self.client.get(path)
                    self.assertEqual(res.status_code,200)
                    html=res.get_data(as_text=True)
                    self.assertIn(" · Brewdar</title>",html)
                    self.assertNotIn(">brewdar<",html)
                    # The fixture has two actual names ending in café. Preserve both.
                    generic = html.replace("Null fields café", "").replace("Inactive café", "")
                    self.assertNotIn("café",generic.casefold())


