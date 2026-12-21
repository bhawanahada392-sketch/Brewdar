"""Run separately on private MySQL with python -m tests.test_profile_mysql."""
import io
import secrets
import unittest

from PIL import Image
from werkzeug.security import generate_password_hash
from tests.test_auth_mysql import prepare


def step(n):
    return f"/profile/onboarding/{n}"


def picture(color="green", kind="PNG", size=(60, 80)):
    out = io.BytesIO()
    img = Image.new("RGB", size, color)
    exif = img.getexif()
    exif[270] = "Private description"
    img.save(out, kind, exif=exif.tobytes())
    out.seek(0)
    return out


@unittest.skipUnless(__name__ == "__main__", "run separately with python -m tests.test_profile_mysql")
class StudentTests(unittest.TestCase):
    def setUp(self):
        app.config["TESTING"] = True
        self.password = secrets.token_urlsafe(30)
        self.client, self.uid, self.email = self.register()

    def post(self, path, client=None, **data):
        client = client or self.client
        with client.session_transaction() as sess:
            data["csrf_token"] = sess["csrf_token"]
        response = client.post(path, data=data)
        # Werkzeug spools large multipart test bodies to a temporary stream.
        response.request.input_stream.close()
        return response

    def register(self, role="student"):
        client = app.test_client()
        client.get("/register")
        email = secrets.token_hex(10) + "@example.test"
        response = self.post("/register", client, email=email, role=role, username="Test",
                             password=self.password, confirm_password=self.password)
        if role == "student":
            self.assertEqual(response.location, "/login?view=login")
            with client.session_transaction() as state:
                self.assertNotIn("user_id", state)
            with app.app_context():
                row = db.session.get(StudentProfile, User.query.filter_by(email=email).one().id)
                self.assertTrue(row.guided_onboarding)
                self.assertEqual(row.step, 1)
            response = self.post("/login?next=/cafes", client, email=email, password=self.password)
        self.assertEqual(response.location, step(1) if role == "student" else "/owner/onboarding")
        self.assertEqual(client.get(response.location).status_code, 200)
        with app.app_context():
            return client, User.query.filter_by(email=email).one().id, email

    def sign_in(self, email, target="/"):
        client = app.test_client()
        client.get("/login?view=login")
        response = self.post("/login", client, email=email, password=self.password)
        self.assertEqual(response.location, target)
        client.get(response.location)
        return client

    def legacy(self, role="student"):
        with app.app_context():
            user = User(username="Legacy", role=role, email=secrets.token_hex(10)+"@example.test",
                        password_hash=generate_password_hash(self.password))
            db.session.add(user)
            db.session.commit()
            return user.id, user.email

    def advance(self, n, **values):
        response = self.post(step(n), action="finish" if n == 5 else "next", **values)
        self.assertEqual(response.location, "/" if n == 5 else step(n+1))
        page = self.client.get(response.location)
        self.assertEqual(page.status_code, 200)
        return page

    def test_five_screens_and_home(self):
        page = self.client.get(step(1))
        answers = [dict(gender="Prefer not to say"), dict(age_group="18–24"),
                   dict(budget_min=155, budget_max=310),
                   dict(category=["Coffee", "Bakery"], vibe=["Sweet treats"]), {}]
        for n, data in enumerate(answers, 1):
            body = page.get_data(as_text=True)
            self.assertIn(f"Step {n} of 5", body)
            self.assertEqual("Skip photo" in body, n == 5)
            self.assertEqual(">Back</button>" in body, n > 1)
            self.assertIn("Finish" if n == 5 else "Continue", body)
            for value in ("app-sidebar", "<footer", "Leave unanswered", "app-primary-nav"):
                self.assertNotIn(value, body)
            for number, field in enumerate(["gender", "age_group", "budget_min", "category", "photo"], 1):
                self.assertEqual(f'name="{field}"' in body, number == n)
            if n == 2:
                for band in ["Under 18","18–24","25–34","35–44","45+","Prefer not to say"]:
                    self.assertIn(band, body)
            if n == 3:
                self.assertIn("per person (INR)", body)
            page = self.advance(n, **data)
        self.assertNotIn(b"Step 1 of 5", page.data)
        self.assertEqual(self.client.get(step(1)).location, "/")
        self.assertNotIn(b"Resume setup", self.client.get("/profile").data)
        with app.app_context():
            row = db.session.get(StudentProfile, self.uid)
            self.assertEqual((row.gender, row.age_group, row.budget_min, row.budget_max),
                             ("Prefer not to say","18–24",155,310))
            self.assertEqual(row.cuisines, ["Coffee","Bakery"])
            self.assertEqual(row.vibes, ["Sweet treats"])
            self.assertIsNone(row.photo)
            self.assertIsNone(row.step)

    def reach_preferences(self):
        self.advance(1, gender="Prefer not to say")
        self.advance(2, age_group="Prefer not to say")
        self.advance(3, budget_min=0, budget_max=149)

    def reach_photo(self):
        self.reach_preferences()
        self.advance(4, category=["Coffee", "Bakery"], vibe="Sweet treats")

    def test_back_resume_and_direct_access(self):
        self.advance(1, gender="Male")
        self.advance(2, age_group="35–44")
        self.assertEqual(self.post(step(3), action="back").location, step(2))
        self.assertIn('value="35–44" required checked', self.client.get(step(2)).get_data(as_text=True))
        self.assertEqual(self.client.get("/").location, step(3))
        self.advance(2, age_group="25–34")
        self.post("/logout")
        self.assertTrue(self.client.get(step(3)).location.startswith("/login"))
        self.client = self.sign_in(self.email, step(3))
        self.assertEqual(self.client.get("/profile").location, step(3))
        self.assertEqual(self.client.get(step(5)).location, step(3))
        self.assertEqual(self.post(step(5), action="skip").location, step(3))
        self.advance(3, budget_min="10", budget_max="150")
        self.advance(4, category="Indian", vibe=["Quick bites", "Sweet treats"])
        self.assertEqual(self.post(step(5), action="back").location, step(4))
        self.assertRegex(self.client.get(step(4)).data, rb'value="Indian"\s+checked')
        with app.app_context():
            row = db.session.get(StudentProfile, self.uid)
            self.assertEqual((row.gender, row.age_group), ("Male", "25–34"))

    def test_student_area_gate_and_photo_skip(self):
        self.assertEqual(app.test_client().get("/cafes").status_code, 200)
        for path in ["/", "/cafes", "/offers", "/profile", "/notifications", "/bookings", "/favourites"]:
            self.assertEqual(self.client.get(path).location, step(1))
        self.assertEqual(self.post("/profile", username="Ignored").location, step(1))
        self.assertEqual(self.post("/cafe/1/booking", party_size="2").location, step(1))
        self.assertEqual(self.client.get("/admin").status_code, 403)
        self.assertEqual(self.post(step(1), action="skip").status_code, 400)
        self.reach_photo()
        self.assertEqual(self.client.get("/").status_code, 200)
        self.assertEqual(self.post(step(5), action="skip").location, "/")
        self.assertEqual(self.sign_in(self.email).get(step(1)).location, "/")
        with app.app_context():
            row = db.session.get(StudentProfile, self.uid)
            self.assertIsNone(row.step)
            self.assertIsNone(row.photo)
            self.assertEqual(Booking.query.filter_by(user_id=self.uid).count(), 0)
            self.assertEqual(db.session.get(User,self.uid).username, "Test")

    def test_existing_unfinished_profile_is_not_gated(self):
        uid, address = self.legacy()
        with app.app_context():
            db.session.add(StudentProfile(user_id=uid, step=2, gender="Another gender"))
            db.session.commit()
        client = self.sign_in(address)
        self.assertEqual(client.get("/bookings").status_code, 200)
        self.assertIn(b'value="Another gender" selected', client.get("/profile").data)
        self.assertEqual(client.get(step(2)).status_code, 200)
        self.assertEqual(self.post(step(2), client, action="skip").location, "/")
        with app.app_context():
            self.assertEqual(db.session.get(StudentProfile, uid).gender, "Another gender")

    def test_edit_existing_and_privacy(self):
        uid, self.email = self.legacy()
        self.client = self.sign_in(self.email)
        self.assertEqual(self.client.get(step(1)).location, "/")
        self.assertNotIn(b"Resume setup", self.client.get("/profile").data)
        before = self.client.get("/api/cafes").json
        self.assertEqual(self.post("/profile", username="My name").status_code, 200)
        self.assertEqual(self.post("/profile/preferences", gender="Non-binary", age_group="Under 18",
                                   budget_min="0", budget_max="180", category=["Bakery", "Coffee"],
                                   vibe=["Sweet treats"]).location, "/profile")
        self.assertIn(b'value="Under 18" selected', self.client.get("/profile").data)
        self.assertEqual(before, self.client.get("/api/cafes").json)
        for path in ["/", "/cafes", "/api/cafes", "/recommendations"]:
            self.assertNotIn(b"Non-binary", self.client.get(path).data)
        with app.app_context():
            self.assertEqual(db.session.get(User,uid).username, "My name")
            self.assertEqual(db.session.get(StudentProfile, uid).budget_min, 0)
        self.post("/profile/preferences", gender="", age_group="", budget_min="", budget_max="")
        with app.app_context():
            row = db.session.get(StudentProfile,uid)
            self.assertEqual((row.gender,row.age_group,row.cuisines,row.vibes), (None,None,[],[]))

    def test_choice_validation_and_csrf(self):
        for path in [step(1), "/profile/preferences", "/profile/photo", "/profile/photo/remove"]:
            self.assertEqual(self.client.post(path).status_code, 400)
            self.assertTrue(app.test_client().get(step(1)).location.startswith("/login"))
        self.assertEqual(self.post(step(1),action="finish").status_code, 400)
        self.assertEqual(self.post(step(1),action="next",gender="Unlisted").status_code, 400)
        self.assertEqual(self.post(step(1),action="next").status_code, 400)
        self.advance(1, gender="Female")
        for age in ["", "18"]:
            self.assertEqual(self.post(step(2),action="next",age_group=age).status_code, 400)
        self.advance(2, age_group="18–24")
        for low,high in [("",""),("3","2"),("-1","9"),("2.5","4"),("1",""),("0","1000000")]:
            self.assertEqual(self.post(step(3), action="next", budget_min=low, budget_max=high).status_code, 400)
        self.advance(3, budget_min=1, budget_max=5)
        for cuisines,vibes in [([], []), (["Coffee"],["Sweet treats"]),
                              (["Coffee","Indian","Bakery"],[]), (["Coffee","Bakery"],["Sweet treats","Quick bites"]),
                              (["Coffee","Coffee"],["Sweet treats"]), (["Unlisted","Bakery"],["Sweet treats"])]:
            self.assertEqual(self.post(step(4),action="next",category=cuisines,vibe=vibes).status_code,400)
        self.assertEqual(self.post(step(4), action="skip").status_code, 400)
        self.assertEqual(self.post("/profile/preferences",vibe="Unlisted").location, step(4))
        with app.app_context():
            row = db.session.get(StudentProfile,self.uid)
            self.assertEqual((row.step,row.gender,row.age_group,row.cuisines),(4,"Female","18–24",None))

    def test_photo_replace_remove_and_cross_student(self):
        self.reach_photo()
        self.advance(5, photo=(picture(), "my original.png"))
        with app.app_context():
            name = db.session.get(StudentProfile,self.uid).photo_name
        self.assertRegex(name, r"^[0-9a-f]{32}\.jpg$")
        path = "/profile/photo/" + name
        response = self.client.get(path)
        self.assertEqual(response.content_type, "image/jpeg")
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        with Image.open(io.BytesIO(response.data)) as saved:
            self.assertEqual(saved.size,(512,512))
            self.assertFalse(saved.getexif())
        other, _, _ = self.register()
        self.assertEqual(other.get(path).status_code,404)
        self.assertTrue(app.test_client().get(path).location.startswith("/login"))
        self.assertEqual(self.post(step(1),other,user_id=self.uid,action="next").status_code,400)
        for url in ["/profile/preferences","/profile/photo","/profile/photo/remove"]:
            self.assertEqual(self.post(url,other,user_id=self.uid).location,step(1))
            self.assertEqual(self.post(url,user_id=self.uid).status_code,400)
        self.assertEqual(self.client.get(path).data,response.data)
        self.assertEqual(self.post("/profile/photo",photo=(picture("blue","JPEG"),"two.jpg")).location,"/profile")
        self.assertEqual(self.client.get(path).status_code,404)
        with app.app_context():
            second = db.session.get(StudentProfile,self.uid).photo_name
        self.assertNotEqual(second,name)
        self.assertEqual(self.client.get("/profile/photo/"+second).status_code,200)
        self.assertEqual(self.post("/profile/photo/remove").location,"/profile")
        self.assertEqual(self.client.get("/profile/photo/"+second).status_code,404)
        with app.app_context():
            row = db.session.get(StudentProfile,self.uid)
            self.assertIsNone(row.photo)
            self.assertIsNone(row.photo_name)

    def test_profile_saves_preserve_uploaded_photo_and_navigation(self):
        self.reach_photo()
        self.advance(5, photo=(picture(), "avatar.png"))
        with app.app_context():
            path = "/profile/photo/" + db.session.get(StudentProfile, self.uid).photo_name
        saved = self.client.get(path).data
        self.assertEqual(self.post("/profile/preferences", category="Bakery",
                                   vibe=["Sweet treats", "Quick bites"]).location, "/profile")
        self.assertEqual(self.post("/profile", username="Updated").status_code, 200)
        self.assertEqual(self.client.get(path).data, saved)
        self.assertEqual(self.client.get("/profile").data.count(path.encode()), 2)
        self.assertIn(path.encode(), self.client.get("/cafes").data)

    def test_bad_photos_are_atomic(self):
        self.reach_photo()
        self.assertEqual(self.post(step(5),action="finish",photo=(io.BytesIO(b"not a photo"),"bad.jpg")).status_code,400)
        self.assertIn(b"Step 5 of 5",self.client.get(step(5)).data)
        self.advance(5,photo=(picture(kind="WEBP"),"ok.webp"))
        with app.app_context():
            original=db.session.get(StudentProfile,self.uid).photo_name
        for file in [(picture(),"bad.jpg"),(picture(),"bad.png","text/plain"), (picture(),"bad.svg"),
                     (picture(size=(4097,2)),"wide.png"), (io.BytesIO(b"0"*2097153),"large.jpg"),
                     (io.BytesIO(b"broken"),"bad.png")]:
            self.assertEqual(self.post("/profile/photo",photo=file).status_code,400)
        self.assertEqual(self.post("/profile/photo",photo=(io.BytesIO(b"0"*8500000),"too.jpg")).status_code,303)
        with app.app_context():
            self.assertEqual(db.session.get(StudentProfile,self.uid).photo_name,original)

    def test_guided_profile_edits_keep_the_selection_rule(self):
        self.reach_photo()
        self.post(step(5), action="skip")
        self.assertEqual(self.post("/profile/preferences", category="Coffee", vibe="Sweet treats").status_code, 400)
        with app.app_context():
            self.assertEqual(db.session.get(StudentProfile, self.uid).cuisines, ["Coffee", "Bakery"])
        result = self.post("/profile/preferences", gender="Female", category="Bakery",
                           vibe=["Sweet treats", "Quick bites"])
        self.assertEqual(result.location, "/profile")
        self.assertIn(b'value="Female" selected', self.client.get("/profile").data)
        self.assertEqual(self.client.get("/").status_code, 200)

    def test_sparse_catalogue_has_usable_choices(self):
        from unittest.mock import patch
        with patch("app.cafe_filter_values", return_value={"category": [], "vibe": []}):
            self.reach_photo()

    def test_owner_admin_excluded(self):
        owner, owner_id, _ = self.register("owner")
        admin_id, address = self.legacy("admin")
        admin = self.sign_in(address, "/admin")
        self.advance(1, gender="Prefer not to say")
        self.assertNotIn(b"Prefer not to say", admin.get("/admin/accounts").data)
        for client in (owner,admin):
            self.assertNotIn(b"Save preferences",client.get("/profile").data)
            for n in range(1,6):
                self.assertEqual(client.get(step(n)).status_code,403)
                self.assertEqual(self.post(step(n),client,action="skip").status_code,403)
            for path in ["/profile/preferences","/profile/photo","/profile/photo/remove"]:
                self.assertEqual(self.post(path,client).status_code,403)
            self.assertEqual(client.get("/profile/photo/test.jpg").status_code,403)
        with app.app_context():
            for uid in [admin_id,owner_id]:
                self.assertIsNone(db.session.get(StudentProfile,uid))


if __name__ == "__main__":
    prepare()
    from app import app
    from models import db, User, Cafe, Booking, StudentProfile
    unittest.main(verbosity=2)
