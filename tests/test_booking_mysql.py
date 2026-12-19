"""Run separately via python -m tests.test_booking_mysql on private MySQL."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import secrets
from threading import Barrier
import unittest
from unittest.mock import patch

from sqlalchemy import event
from sqlalchemy.exc import IntegrityError
from werkzeug.security import generate_password_hash
from tests.test_auth_mysql import prepare


@unittest.skipUnless(__name__ == "__main__", "run separately with python -m tests.test_booking_mysql")
class InventoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        global app, db, Cafe, Booking, BookingMinute, User, Notification, inventory
        from app import app
        from models import db, Cafe, Booking, BookingMinute, User, Notification
        import booking_inventory as inventory
        app.config.update(TESTING=True)
        assert "mail_outbox" in app.extensions
        with app.app_context():
            cls.engine = db.engine
            assert db.engine.dialect.name == "mysql"
            tables = db.session.execute(db.text(
                "SELECT engine FROM information_schema.tables WHERE table_schema=DATABASE() "
                "AND table_name IN ('cafe','booking','cafe_table','booking_minute')")).scalars().all()
            assert tables == ["InnoDB"] * 4
            cls.password = secrets.token_urlsafe(26)
            hashed = generate_password_hash(cls.password)
            cls.accounts = {}
            for key in ("owner", "other", "student", "friend", "admin", "third"):
                role = {"other": "owner", "friend": "student", "third": "student"}.get(key, key)
                u = User(email=secrets.token_hex(9)+"@example.test", username=key, role=role, password_hash=hashed)
                db.session.add(u)
                db.session.flush()
                cls.accounts[key] = u.id, u.email
            db.session.commit()

    def setUp(self):
        self.day = inventory.now().date() + timedelta(days=3)
        self.clients = {}
        with app.app_context():
            cafe = Cafe(name="Test " + secrets.token_hex(6), owner_id=self.accounts["owner"][0],
                        is_active=True, approval_status="approved", claim_status="claimed",
                        verification_status="verified")
            db.session.add(cafe)
            db.session.commit()
            self.cid = cafe.id
        self.path = f"/cafe/{self.cid}"
        self.owner_path = f"/owner/bookings?cafe_id={self.cid}"

    def client(self, key):
        if key not in self.clients:
            c = app.test_client()
            c.get("/login")
            r = self.post(c, "/login", email=self.accounts[key.split("-")[0]][1], password=self.password)
            self.assertEqual(r.status_code, 302)
            self.assertEqual(c.get(r.location).status_code, 200)
            self.clients[key] = c
        return self.clients[key]

    def post(self, client, url, **fields):
        with client.session_transaction() as session:
            fields["csrf_token"] = session["csrf_token"]
        return client.post(url, data=fields)

    def config(self, minutes=None, seats=(), ok=True):
        args = ["configure-booking", "--cafe-id", str(self.cid)]
        if minutes is None:
            args.append("--request-only")
        else:
            args.extend(["--minutes", str(minutes)])
            for n in seats:
                args.extend(["--seats", str(n)])
        result = app.test_cli_runner().invoke(args=args)
        self.assertEqual(result.exit_code == 0, ok, (result.output, result.exception))

    def request(self, key, start="14:00", size=2, day=None):
        res = self.post(self.client(key), self.path+"/booking", date=(day or self.day).isoformat(),
                        time=start, party_size=str(size))
        self.assertEqual(res.location, "/bookings")
        with app.app_context():
            row = Booking.query.filter_by(cafe_id=self.cid, user_id=self.accounts[key][0]).order_by(Booking.id.desc()).first()
            self.assertEqual(row.status, "pending")
            self.assertIsNone(row.table_number)
            return row.id

    def state(self, key):
        with app.app_context():
            row = db.session.get(Booking, key)
            return (row.status, row.table_number, row.duration_minutes,
                    BookingMinute.query.filter_by(booking_id=key).count())

    def confirm(self, key):
        c = self.client("owner")
        response = self.post(c, f"/owner/booking/{key}/confirm", owner_note="Confirmed by owner")
        self.assertEqual(response.status_code, 302)
        page = c.get(response.location)
        self.assertEqual(page.status_code, 200)
        return page.data

    def race(self, *jobs):
        # Both transactions have authenticated and read their booking ID before
        # either issues the SELECT ... FOR UPDATE. Require different connections.
        gate = Barrier(len(jobs), timeout=12)
        connections = set()

        def synchronize(conn, cursor, statement, params, context, many):
            if context.execution_options.get("booking_lock"):
                self.assertIn("FOR UPDATE", statement)
                connections.add(conn.connection.driver_connection.connection_id)
                gate.wait()

        event.listen(self.engine, "before_cursor_execute", synchronize)
        try:
            with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
                results = [pool.submit(self.post, c, url) for c, url in jobs]
                codes = [job.result(timeout=25).status_code for job in results]
        finally:
            event.remove(self.engine, "before_cursor_execute", synchronize)
        self.assertEqual(len(connections), len(jobs))
        return sorted(codes)

    def test_last_table_two_students_and_cancellation(self):
        self.config(61, [3])
        a, b = self.request("student", size=3), self.request("friend")
        self.assertEqual(self.state(a), ("pending", None, None, 0))
        codes = self.race((self.client("owner"), f"/owner/booking/{a}/confirm"),
                          (self.client("owner-2"), f"/owner/booking/{b}/confirm"))
        self.assertEqual(codes, [302, 302])
        states = [self.state(x) for x in (a, b)]
        self.assertCountEqual(states, [("confirmed", 1, 61, 61), ("pending", None, None, 0)])
        winner = states.index(("confirmed", 1, 61, 61))
        first, waiting = (a, b) if winner == 0 else (b, a)
        with app.app_context():
            self.assertEqual(Notification.query.filter_by(title="Booking confirmed").filter(
                Notification.body.contains(db.session.get(Cafe, self.cid).name)).count(), 1)
        self.assertIn(b"still pending", self.confirm(waiting))
        self.config(10, [2], ok=False)
        self.config(ok=False)
        self.assertEqual(self.post(self.client("owner"), f"/owner/booking/{first}/complete").status_code, 400)
        self.assertEqual(self.state(first)[3], 61)
        cancel = f"/booking/{first}/cancel"
        self.assertEqual(self.post(self.client(("friend", "student")[winner]), cancel).status_code, 403)
        self.assertEqual(self.post(self.client(("student", "friend")[winner]), cancel).status_code, 302)
        self.assertEqual(self.state(first), ("cancelled", 1, 61, 0))
        self.confirm(waiting)
        self.assertEqual(self.state(waiting), ("confirmed", 1, 61, 61))

    def test_overnight_overlap_and_exact_boundary(self):
        self.config(75, [4])
        with app.app_context():
            db.session.get(Cafe, self.cid).opening_hours = "18:00 - 02:05"
            db.session.commit()
        tomorrow = self.day + timedelta(days=1)
        a = self.request("student", "23:35")
        b = self.request("friend", "00:49", day=tomorrow)
        c = self.request("third", "00:50", day=tomorrow)
        self.confirm(a)
        self.assertIn(b"still pending", self.confirm(b))
        self.confirm(c)
        self.assertEqual(self.state(a), ("confirmed", 1, 75, 75))
        self.assertEqual(self.state(b), ("pending", None, None, 0))
        self.assertEqual(self.state(c), ("confirmed", 1, 75, 75))
        for invalid in ("00:51", "01:00:03", "01:00+02:00"):
            self.assertEqual(self.post(self.client("friend"), self.path+"/booking", time=invalid,
                                       date=tomorrow.isoformat(), party_size="2").status_code, 200)
        with app.app_context():
            self.assertEqual(Booking.query.filter_by(cafe_id=self.cid).count(), 3)

    def test_concurrent_overlaps_use_separate_tables_when_possible(self):
        for count in (1, 2):
            self.config(60, [3] * count)
            a, b = self.request("student","11:15"), self.request("friend","11:39")
            self.assertEqual(self.race((self.client("owner"), f"/owner/booking/{a}/confirm"),
                                       (self.client("owner-2"), f"/owner/booking/{b}/confirm")), [302, 302])
            rows = [self.state(a), self.state(b)]
            self.assertCountEqual(rows, [("confirmed", n+1, 60, 60) for n in range(count)]
                                  + [("pending", None, None, 0)] * (2-count))
            for key, bid in (("student", a), ("friend", b)):
                self.post(self.client(key), f"/booking/{bid}/cancel")
                self.assertEqual(self.state(bid)[3], 0)

    def test_two_tables_capacity_and_completion(self):
        self.config(45, [5, 2])
        large = self.request("third", size=6)
        self.assertIn(b"No configured table", self.confirm(large))
        self.assertEqual(self.state(large)[0], "pending")
        a, b = self.request("student"), self.request("friend", size=5)
        self.confirm(a)
        self.confirm(b)
        self.assertEqual(self.state(a), ("confirmed", 2, 45, 45))
        self.assertEqual(self.state(b), ("confirmed", 1, 45, 45))
        extra = self.request("third", "14:05", size=1)
        self.assertIn(b"still pending", self.confirm(extra))
        self.assertIn(b"Table 2", self.client("owner").get(self.owner_path+"&tab=upcoming").data)
        self.assertIn(b"45 min", self.client("student").get("/bookings").data)
        with app.app_context():
            end = db.session.get(Booking, a).ends_at
        with patch.object(inventory, "now", return_value=end):
            self.assertEqual(self.post(self.client("owner"), f"/owner/booking/{a}/complete").status_code, 302)
            self.assertEqual(self.state(a), ("completed", 2, 45, 0))
            self.config()
        with app.app_context():
            self.assertIsNone(db.session.get(Cafe, self.cid).booking_minutes)

    def test_request_only_permissions_and_csrf(self):
        for minutes, seats in ((60, []), (0,[2]), (1441,[2]), (30,[0])):
            self.config(minutes, seats, ok=False)
        a = self.request("student")
        page = self.client("student").get(self.path).data
        self.assertIn(b"Request a table", page)
        self.assertIn(b"Request only", page)
        self.assertIn(b"disabled>Confirm", self.client("owner").get(self.owner_path).data)
        self.assertIn(b"Request only", self.confirm(a))
        self.assertEqual(self.state(a), ("pending", None, None, 0))
        self.config(45, [4])
        url = f"/owner/booking/{a}/"
        self.assertEqual(self.client("owner").post(url+"confirm").status_code, 400)
        with app.app_context():
            db.session.add(Cafe(name="Other " + secrets.token_hex(6), owner_id=self.accounts["other"][0],
                                is_active=True, approval_status="approved", claim_status="claimed",
                                verification_status="verified"))
            db.session.commit()
        self.assertEqual(self.client("other").get(self.owner_path).status_code, 403)
        self.assertEqual(self.client("student").post(f"/booking/{a}/cancel").status_code, 400)
        for user in ("other", "student", "admin"):
            for action in ("confirm", "reject", "complete"):
                self.assertEqual(self.post(self.client(user), url+action).status_code, 403)
        with app.app_context():
            cafe = db.session.get(Cafe, self.cid)
            cafe.verification_status = "unverified"
            db.session.commit()
        self.assertEqual(self.post(self.client("owner"), url+"confirm").status_code, 403)
        with app.app_context():
            db.session.get(Cafe, self.cid).verification_status = "verified"
            db.session.commit()
        self.assertEqual(self.post(self.client("owner"), url+"reject").status_code, 302)
        self.assertEqual(self.state(a), ("rejected", None, None, 0))

    def test_database_key_and_rollback(self):
        self.config(30, [4])
        a = self.request("student")
        b = self.request("friend")
        self.confirm(a)
        with app.app_context():
            # Exercise the database guard directly, independent of the availability query.
            other = db.session.get(Booking, b)
            other.table_number, other.duration_minutes = 1, 30
            db.session.flush()
            with self.assertRaises(IntegrityError) as caught:
                db.session.execute(BookingMinute.__table__.insert().values(
                    cafe_id=self.cid, table_number=1, booking_id=b, starts_at=other.starts_at))
            self.assertEqual(caught.exception.orig.errno, 1062)
            db.session.rollback()
        self.assertEqual(self.state(b), ("pending", None, None, 0))
        later = self.request("friend", "15:00")
        with patch("app.notify_user", side_effect=RuntimeError("simulated notification failure")):
            with self.assertRaisesRegex(RuntimeError, "simulated"):
                self.confirm(later)
        self.assertEqual(self.state(later), ("pending", None, None, 0))
        self.confirm(later)
        self.assertEqual(self.state(later), ("confirmed", 1, 30, 30))

    def test_cancel_racing_confirmation_and_duplicate_submission(self):
        self.config(45, [2])
        a = self.request("student")
        codes = self.race((self.client("student"), f"/booking/{a}/cancel"),
                          (self.client("owner"), f"/owner/booking/{a}/confirm"))
        self.assertIn(codes, ([302, 302], [302, 400]))
        self.assertEqual(self.state(a)[0::3], ("cancelled", 0))
        b = self.request("friend")
        url = f"/owner/booking/{b}/confirm"
        self.assertEqual(self.race((self.client("owner"), url), (self.client("owner-2"), url)), [302, 400])
        self.assertEqual(self.state(b), ("confirmed", 1, 45, 45))

    def test_legacy_reservation_is_never_assigned_an_invented_end(self):
        a = self.request("student")
        with app.app_context():
            db.session.get(Booking, a).status = "confirmed"
            db.session.commit()
        self.config(30, [2], ok=False)
        self.assertEqual(self.state(a), ("confirmed", None, None, 0))
        self.post(self.client("student"), f"/booking/{a}/cancel")
        self.config(30, [2])
        self.assertEqual(self.state(a), ("cancelled", None, None, 0))


if __name__ == "__main__":
    prepare()
    unittest.main(verbosity=2)

