"""Run separately with python -m tests.test_auth_mysql on private MySQL only."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date, time, timedelta
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from sqlalchemy.exc import DatabaseError
from werkzeug.security import generate_password_hash, check_password_hash


def prepare():
    import mysql.connector
    assert "app" not in sys.modules
    host, port = os.environ["MYSQL_HOST"], int(os.environ["MYSQL_PORT"])
    if host != "127.0.0.1" or port == 3306:
        raise RuntimeError("Use an isolated, non-default loopback MySQL instance.")
    with closing(mysql.connector.connect(host=host, port=port, user=os.environ["MYSQL_USER"],
                                         password=os.environ["MYSQL_PASSWORD"])) as conn:
        with closing(conn.cursor()) as cur:
            cur.execute("SELECT @@datadir, @@port")
            directory, actual = cur.fetchone()
            if actual != port or Path(directory).resolve() != Path(os.environ["BREWDAR_TEST_MYSQL_DIR"]).resolve():
                raise RuntimeError("Unexpected MySQL data directory or port.")
            schema = "brew_test_auth_" + secrets.token_hex(8)
            cur.execute("SELECT COUNT(*) FROM information_schema.schemata WHERE schema_name=%s", (schema,))
            if cur.fetchone()[0]:
                raise RuntimeError("Test database already exists")
    os.environ.update(FLASK_ENV="development", FLASK_SKIP_DOTENV="1", DATABASE_URL="",
                      MYSQL_DATABASE=schema, SECRET_KEY=secrets.token_hex(32),
                      BREWDAR_ORIGIN="http://localhost:5056", BREWDAR_COOKIE_NAME="auth_test")
    subprocess.run([sys.executable, "init_db.py"], check=True, cwd=Path(__file__).resolve().parents[1])


@unittest.skipUnless(__name__ == "__main__", "run separately with python -m tests.test_auth_mysql")
class AuthTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app.config["TESTING"] = True
        cls.mail = app.extensions["mail_outbox"]
        cls.guard = patch("smtplib.SMTP_SSL", side_effect=AssertionError("network mail forbidden"))
        cls.guard.start()
        cls.addClassCleanup(cls.guard.stop)

    def setUp(self):
        self.mail.clear()
        self.pw = secrets.token_urlsafe(24)
        self.names = {}
        self.ids = {}
        self.run_id = secrets.token_hex(4)
        with app.app_context():
            db.session.execute(db.delete(AuthLimit))
            hashed = generate_password_hash(self.pw)
            for name in ["student", "friend", "owner", "other", "pending", "admin"]:
                role = {"friend": "student", "other": "owner", "pending": "owner"}.get(name, name)
                email = f"{name}-{self.run_id}@example.test"
                u = User(role=role, username=name, email=email, password_hash=hashed)
                db.session.add(u)
                db.session.flush()
                self.names[name], self.ids[name] = email, u.id
            for key in ["owner", "other", "pending"]:
                c = Cafe(name=key + self.run_id, owner_id=self.ids[key], is_active=True,
                         claim_status="claimed", verification_status="verified",
                         approval_status="pending" if key == "pending" else "approved")
                db.session.add(c)
                db.session.flush()
                self.ids[key + "_cafe"] = c.id
            db.session.commit()

    def post(self, c, url, **data):
        with c.session_transaction() as state:
            data.setdefault("csrf_token", state.get("csrf_token"))
        return c.post(url, data=data)

    def login(self, key, next_path=None, pw=None, path="/login"):
        c = app.test_client()
        page = c.get("/login?view=login" if path == "/login" else path)
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"Forgot password?", page.data)
        with c.session_transaction() as state:
            csrf = state["csrf_token"]
        r = c.post(path, query_string={"next": next_path} if next_path else {},
                   data=dict(csrf_token=csrf, email=self.names[key], password=pw or self.pw))
        self.assertEqual(r.status_code, 302)
        self.assertEqual(c.get(r.location).status_code, 200)
        with c.session_transaction() as state:
            self.assertNotEqual(state.get("csrf_token"), csrf)
        return c, r.location

    def request_link(self, key):
        c = app.test_client()
        c.get("/forgot-password")
        count = len(self.mail)
        r = self.post(c, "/forgot-password", email=self.names[key])
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(self.mail), count + 1)
        msg = self.mail[-1]
        self.assertEqual(msg["To"], self.names[key])
        self.assertTrue(self.pw not in msg.get_content())
        url = urlsplit(next(line for line in msg.get_content().splitlines() if line.startswith("http")))
        self.assertTrue(url.netloc == "localhost:5056" and url.path == "/reset-password" and not url.query)
        self.assertTrue(len(url.fragment) == 43)
        return url.fragment

    def open_link(self, token):
        c = app.test_client()
        first = c.get("/reset-password")
        self.assertEqual(first.headers["Referrer-Policy"], "no-referrer")
        self.assertIn(b"recovery.js", first.data)
        r = self.post(c, "/reset-password", token=token)
        self.assertEqual(r.status_code, 302)
        return c, c.get(r.location)

    def save(self, c, pw):
        with c.session_transaction() as state:
            key = state.get("reset_form", "")
        return self.post(c, "/reset-password", password=pw, confirm_password=pw, reset_form=key)

    def test_destinations_and_roles(self):
        for key, target in [("admin", "/admin"), ("student", "/"), ("owner", "/owner/dashboard"),
                            ("pending", "/owner/onboarding")]:
            c, path = self.login(key)
            self.assertEqual(path, target)
            if key == "admin":
                self.assertEqual(c.get("/admin/dashboard").status_code, 200)
                self.assertNotIn(b"password_hash", c.get("/admin/accounts").data)
        self.assertEqual(self.login("admin", path="/admin/login")[1], "/admin")
        c = app.test_client()
        for path in ["/admin", "/admin/dashboard", "/owner", "/profile", "/bookings"]:
            self.assertTrue(c.get(path).location.startswith("/login?next="))
        self.assertEqual(c.get("/cafes").status_code, 200)
        c.get("/register")
        r = self.post(c, "/register", role="admin", email="new@example.test",
                      username="Test", password=self.pw, confirm_password=self.pw)
        self.assertEqual(r.status_code, 400)
        with app.app_context():
            self.assertIsNone(User.query.filter_by(email="new@example.test").first())
            db.session.add(User(role="unexpected", username="Invalid",
                                email="unexpected@example.test", password_hash=generate_password_hash(self.pw)))
            with self.assertRaises(DatabaseError) as rejected:
                db.session.commit()
            self.assertEqual(rejected.exception.orig.errno, 3819)
            db.session.rollback()

    def test_safe_returns(self):
        for bad in ("https://example.test/away", "//example.test", "/not-a-route", "/admin",
                    "/owner/menu", "/logout", "/profile#fragment", "/bad path", "/cafes?q=%"):
            self.assertEqual(self.login("student", bad)[1], "/")
        for good in ["/profile", "/bookings", "/cafes?q=Coffee%20house", "/cafe/1"]:
            self.assertEqual(self.login("student", good)[1], good)
        self.assertEqual(self.login("admin", "/admin/claims")[1], "/admin/claims")
        self.assertEqual(self.login("owner", "/admin")[1], "/owner/dashboard")
        target = "/owner/menu?cafe_id=" + str(self.ids["owner_cafe"])
        self.assertEqual(self.login("owner", target)[1], target)
        self.assertEqual(self.login("other", target)[1], "/owner/dashboard")
        self.assertEqual(self.login("pending", target)[1], "/owner/onboarding")

    def test_logout_replay_profile_and_csrf(self):
        c, _ = self.login("student")
        second, _ = self.login("student")
        for path in ["/profile", "/logout", "/forgot-password", "/reset-password",
                     "/login", "/admin/login", "/register", "/favourite/1"]:
            self.assertEqual(c.post(path).status_code, 400, path)
        self.assertEqual(c.get("/logout").status_code, 405)
        self.assertEqual(self.post(c, "/profile", username=" ").status_code, 400)
        self.assertEqual(self.post(c, "/profile", username="O'Neil", user_id=self.ids["friend"],
                                   role="admin", email="other@example.test").status_code, 200)
        self.assertEqual(c.get("/cafes?q=O%27Neil").status_code, 200)
        with app.app_context():
            u = db.session.get(User, self.ids["student"])
            self.assertEqual((u.username, u.email, u.role), ("O'Neil", self.names["student"], "student"))
            self.assertEqual(db.session.get(User, self.ids["friend"]).username, "friend")
        cookie_name = app.config["SESSION_COOKIE_NAME"]
        old_cookie = c.get_cookie(cookie_name)
        self.assertTrue(old_cookie.http_only and old_cookie.same_site == "Lax")
        self.assertEqual(self.post(c, "/logout").status_code, 302)
        self.assertEqual(c.get("/profile").status_code, 302)
        c.set_cookie(cookie_name, old_cookie.value)
        self.assertEqual(c.get("/profile").status_code, 302)
        self.assertEqual(second.get("/profile").status_code, 200)
        self.assertEqual(second.get("/profile").headers["Cache-Control"], "no-store")

    def test_route_matrix(self):
        clients = {role:self.login(role)[0] for role in ["admin", "student", "owner"]}
        count = 0
        for rule in app.url_map.iter_rules():
            fn = app.view_functions[rule.endpoint]
            if rule.rule.startswith(("/admin", "/owner")) and rule.endpoint != "admin_login":
                required = "admin" if rule.rule.startswith("/admin") else "owner"
            elif rule.endpoint in {"create_booking", "visit_review", "reschedule_booking", "bookings", "cancel_booking", "favourites", "toggle_favourite"}:
                required = "student"
            else:
                continue
            self.assertEqual(fn.required_role, required)
            path = re.sub(r"<int:[^>]+>", "1", rule.rule)
            path = path.replace("<action>", "approve").replace("<kind>", "offer").replace(
                "<section>", "menu").replace("<state>", "inactive")
            for role, client in clients.items():
                if role == required:
                    continue
                for method in ("GET", "POST"):
                    if method not in rule.methods:
                        continue
                    response = self.post(client, path) if method == "POST" else client.get(path)
                    self.assertEqual(response.status_code, 403, (role, method, path))
                    count += 1
        self.assertGreater(count, 80)
        print("Wrong-role denials:", count)
        for role in ("admin", "student"):
            self.assertEqual(self.post(clients[role], "/cafe/1/claim").status_code, 403)
        self.assertEqual(self.post(clients["owner"], "/cafe/1", rating=4).status_code, 403)

    def test_record_ownership(self):
        ids = self.ids
        target = ids["other_cafe"]
        with app.app_context():
            booking = Booking(cafe_id=target, user_id=ids["friend"], booking_date=date.today()+timedelta(days=2),
                              booking_time=time(15), note="Other booking")
            photo = CafePhoto(cafe_id=target, image_url="fixture.jpg")
            offer = Offer(cafe_id=target, title="Other offer")
            event = Event(cafe_id=target, title="Other event")
            menu = MenuItem(category=MenuCategory(cafe_id=target, category_name="Coffee"), item_name="Other item", price=120)
            note = Notification(user_id=ids["friend"], kind="booking", title="Other notice", body="Other notice")
            review = Review(cafe_id=target, user_id=ids["friend"], rating=4, status="approved")
            claim = CafeClaim(cafe_id=target, claimant_id=ids["other"], verification_details="Other claim",
                              status="info_required")
            draft = MenuImport(cafe_id=target, owner_id=ids["other"], source_filename="other.png")
            row = MenuImportItem(menu_import=draft, raw_text="other item")
            prior = MenuImport(cafe_id=ids["owner_cafe"], owner_id=ids["other"], source_filename="prior-owner.png")
            records = [booking, photo, offer, event, menu, note, review, claim, draft, row, prior]
            db.session.add_all(records)
            db.session.commit()
            b,p,o,e,m,n,r,h,d,i,old = [rec.id for rec in records]
        owner, _ = self.login("owner")
        for path in [f"/owner/menu?cafe_id={target}", f"/owner/cafe/{target}/edit",
                     f"/owner/menu-import/{d}", f"/owner/menu-import/{old}"]:
            self.assertEqual(owner.get(path).status_code, 403, path)
        self.assertNotIn(b"prior-owner.png", owner.get("/owner/menu").data)
        for part in [f"booking/{b}/confirm", f"photo/{p}/delete", f"offer/{o}/delete", f"event/{e}/delete",
                     f"menu/{m}/edit", f"menu/{m}/delete", f"review/{r}/respond", f"claim/{h}/followup",
                     f"menu-import-item/{i}/save", f"menu-import-item/{i}/delete", f"menu-import/{d}/publish",
                     f"menu-import/{old}/publish", *[f"cafe/{target}/{action}" for action in
                     ["edit","menu","menu/import","offer","event"]]]:
            self.assertEqual(self.post(owner, "/owner/"+part).status_code, 403, part)
        student, _ = self.login("student")
        self.assertNotIn(b"Other booking", student.get("/bookings").data)
        self.assertNotIn(b"Other notice", student.get("/notifications").data)
        self.assertEqual(self.post(student, f"/booking/{b}/cancel").status_code, 403)
        self.assertEqual(self.post(student, f"/notifications/{n}/read").status_code, 403)
        with app.app_context():
            self.assertEqual(db.session.get(Booking,b).status, "pending")
            self.assertIsNone(db.session.get(Notification,n).read_at)
            self.assertEqual(db.session.get(MenuItem,m).price, 120)
            self.assertIsNotNone(db.session.get(CafePhoto,p))
            self.assertIsNotNone(db.session.get(Offer,o))
            self.assertIsNotNone(db.session.get(Event,e))
            self.assertEqual(db.session.get(CafeClaim,h).status,"info_required")
            self.assertIsNone(db.session.get(Review,r).owner_response)
            self.assertEqual(db.session.get(MenuImport,d).status,"review")
            db.session.get(Cafe,ids["owner_cafe"]).is_active = False
            db.session.commit()
        self.assertEqual(owner.get(f"/owner/cafe/{ids['owner_cafe']}/edit").status_code, 403)
        self.assertEqual(self.login("owner")[1], "/owner/onboarding")

    def test_throttles_and_generic_response(self):
        c = app.test_client()
        c.get("/login?view=login")
        for path in ["/login","/admin/login","/login","/admin/login","/login"]:
            self.assertEqual(self.post(c,path,email=self.names["admin"],password="incorrect").status_code,200)
        for path in ["/login","/admin/login"]:
            response=self.post(c,path,email=self.names["admin"].upper(),password=self.pw)
            self.assertEqual(response.status_code,429)
            self.assertIn("Retry-After", response.headers)
        for _ in range(4):
            known=self.post(c,"/forgot-password",email=self.names["admin"])
            unknown=self.post(c,"/forgot-password",email="nobody@example.test")
            self.assertEqual(known.status_code,200)
            self.assertEqual(known.data,unknown.data)
        self.assertEqual(len(self.mail),3)
        with app.app_context():
            db.session.execute(db.update(AuthLimit).values(expires_at=utcnow()-timedelta(seconds=1)))
            db.session.commit()
        self.assertEqual(self.login("admin")[1],"/admin")

    def test_login_ip_limit_across_accounts(self):
        client = app.test_client()
        client.get("/login?view=login")
        for attempt in range(30):
            email = f"login-{attempt}@example.test"
            self.assertEqual(self.post(client, "/login", email=email, password="incorrect").status_code, 200)
        blocked = self.post(client, "/admin/login", email=self.names["admin"], password=self.pw)
        self.assertEqual(blocked.status_code, 429)
        self.assertEqual(client.get("/admin").status_code, 302)
        with client.session_transaction() as state:
            csrf = state["csrf_token"]
        other = client.post("/login", data=dict(email=self.names["admin"], password=self.pw,
                                                 csrf_token=csrf), environ_overrides={"REMOTE_ADDR":"127.0.0.2"})
        self.assertEqual(other.location, "/admin")

    def test_session_expiry_and_owner_verification(self):
        owner, _ = self.login("owner")
        with app.app_context():
            cafe = db.session.get(Cafe, self.ids["owner_cafe"])
            cafe.verification_status = "unverified"
            db.session.commit()
        self.assertEqual(owner.get("/owner").location, "/owner/onboarding")
        self.assertEqual(owner.get(f"/owner/cafe/{self.ids['owner_cafe']}/edit").status_code, 403)
        self.assertEqual(self.login("owner")[1], "/owner/onboarding")
        with app.app_context():
            db.session.execute(db.update(LoginSession).where(
                LoginSession.user_id == self.ids["owner"]).values(expires_at=utcnow()-timedelta(minutes=1)))
            db.session.commit()
        self.assertTrue(owner.get("/profile").location.startswith("/login"))
        for path in ["/admin", "/owner", "/profile"]:
            self.assertTrue(owner.get(path).location.startswith("/login"))

    def test_reset_by_ip_and_no_token_disclosure(self):
        c = app.test_client()
        c.get("/forgot-password")
        for num in range(15):
            r = self.post(c, "/forgot-password", email=f"absent{num}@example.test")
            self.assertEqual(r.status_code, 200)
        blocked = self.post(c, "/forgot-password", email=self.names["admin"])
        self.assertEqual(blocked.data, r.data)
        self.assertEqual(len(self.mail), 0)

    def test_create_admin_local_and_setup_link(self):
        email = f"console-{self.run_id}@example.test"
        self.names["console"] = email
        runner = app.test_cli_runner()
        with patch("app.getpass.getpass", return_value=self.pw):
            created = runner.invoke(args=["create-admin", "--email", email, "--name", "Test admin"])
        self.assertEqual(created.exit_code, 0)
        self.assertFalse(self.pw in created.output)
        self.assertEqual(self.login("console")[1], "/admin")
        with app.app_context():
            user = User.query.filter_by(email=email).one()
            self.assertTrue(check_password_hash(user.password_hash, self.pw))
        setup_email = f"setup-{self.run_id}@example.org"
        with patch("app.runtime_environment", "production"):
            result = runner.invoke(args=["create-admin", "--email", setup_email, "--name", "Setup"])
            denied = runner.invoke(args=["create-admin", "--email", "admin@brewdar.test", "--name", "Test"])
        self.assertNotEqual(denied.exit_code, 0)
        self.assertEqual(result.exit_code, 0)
        self.assertEqual(len(self.mail), 1)
        self.assertEqual(self.mail[0]["To"], setup_email)
        token = next(line for line in self.mail[0].get_content().splitlines() if line.startswith("http")).split("#")[1]
        invite, _ = self.open_link(token)
        pw = secrets.token_urlsafe(32)
        self.assertEqual(self.save(invite, pw).status_code, 302)
        self.assertIn(b"link is unavailable", self.open_link(token)[1].data)
        self.names["setup"] = setup_email
        self.assertEqual(self.login("setup", pw=pw)[1], "/admin")

    def test_reset_all_roles(self):
        for key in ["admin","student","owner"]:
            c, _ = self.login(key)
            other, _ = self.login(key)
            token = self.request_link(key)
            with app.app_context():
                u=db.session.get(User,self.ids[key])
                self.assertTrue(u.reset_digest == digest(token))
                self.assertTrue(utcnow() < u.reset_expires_at <= utcnow()+timedelta(minutes=30))
            form, page=self.open_link(token)
            self.assertIn(b"Confirm new password",page.data)
            self.assertEqual(self.save(form,"short").status_code,400)
            with form.session_transaction() as state:
                form_id = state["reset_form"]
            self.assertEqual(self.post(form,"/reset-password", password=self.pw,
                                       confirm_password="different", reset_form=form_id).status_code,400)
            new=secrets.token_urlsafe(24)
            response=self.save(form,new)
            self.assertEqual(response.location,"/login")
            self.assertEqual(c.get("/profile").status_code,302)
            self.assertEqual(other.get("/profile").status_code,302)
            self.assertIn(b"link is unavailable",self.open_link(token)[1].data)
            self.assertEqual(self.save(form,new).status_code,400)
            with app.app_context():
                u=db.session.get(User,self.ids[key])
                self.assertIsNone(u.reset_digest)
                self.assertIsNone(u.reset_expires_at)
                self.assertFalse(check_password_hash(u.password_hash,self.pw))
                self.assertEqual(LoginSession.query.filter_by(user_id=u.id).count(),0)
            check = app.test_client()
            check.get("/login?view=login")
            failed = self.post(check, "/login", email=self.names[key], password=self.pw)
            self.assertEqual(failed.status_code, 200)
            self.assertEqual(check.get("/profile").status_code, 302)
            self.login(key,pw=new)

    def test_expired_replaced_and_concurrent(self):
        first=self.request_link("student")
        second=self.request_link("student")
        self.assertIn(b"link is unavailable",self.open_link(first)[1].data)
        form,_=self.open_link(second)
        with app.app_context():
            db.session.get(User,self.ids["student"]).reset_expires_at = utcnow()-timedelta(seconds=1)
            db.session.commit()
        self.assertEqual(self.save(form,secrets.token_urlsafe(24)).status_code,400)
        self.assertIn(b"link is unavailable",self.open_link(second)[1].data)
        self.login("student")
        token=self.request_link("student")
        forms=[self.open_link(token)[0] for _ in range(2)]
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(lambda c:self.save(c,secrets.token_urlsafe(24)).status_code, forms))
        self.assertEqual(sorted(results),[302,400])


if __name__ == "__main__":
    prepare()
    from app import app
    from auth import digest
    from models import (db, AuthLimit, LoginSession, User, Cafe, CafeClaim, Booking, CafePhoto,
                        Event, Offer, Review, MenuImport, MenuImportItem, MenuCategory, MenuItem,
                        Notification, utcnow)
    unittest.main(verbosity=2)
