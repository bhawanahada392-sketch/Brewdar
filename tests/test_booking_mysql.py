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
            c.get("/login?view=login")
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
                results = [pool.submit(self.post, job[0], job[1], **(job[2] if len(job) > 2 else {}))
                           for job in jobs]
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


    @property
    def settings(self):
        return f"/owner/cafe/{self.cid}/booking-settings"

    def settings_data(self, **overrides):
        fields = dict(version="0", operation="save", opening="10:00", closing="23:00",
                      minutes="60", label_new="Courtyard", seats_new="4", active_new="yes")
        fields.update(overrides)
        return fields

    def setup_table(self, **fields):
        response = self.post(self.client("owner"), self.settings, **self.settings_data(**fields))
        self.assertEqual(response.status_code, 302)
        self.assertIn(b"Courtyard", self.client("owner").get(response.location).data)

    def closure(self, start="14:30", end="15:30"):
        return dict(version="1", operation="block", block_start=f"{self.day}T{start}",
                    block_end=f"{self.day}T{end}", reason="Private")

    def discover(self, at, size=2, day=None):
        with app.app_context():
            name = db.session.get(Cafe, self.cid).name
        client = self.client("student")
        res = client.get("/cafes", query_string=dict(q=name, date=day or self.day,
                                                    time=at, party_size=size))
        self.assertEqual(res.status_code, 200)
        return res.data

    def test_discovery_inventory_hours_boundaries_and_prefill(self):
        self.assertIn(b"Availability not provided", self.discover("14:00"))
        self.config(60, [3])
        self.assertIn(b"Availability not provided", self.discover("14:00"))
        with app.app_context():
            cafe = db.session.get(Cafe, self.cid)
            cafe.opening_hours = "Mon 09:00 - 20:00"
            db.session.commit()
        self.assertIn(b"Availability not provided", self.discover("14:00"))
        with app.app_context():
            cafe = db.session.get(Cafe, self.cid)
            cafe.opening_hours = "18:00 - 02:00"
            db.session.commit()
        self.assertIn(b"Can request this time", self.discover("01:00"))
        self.assertIn(b"No matching table at this time", self.discover("01:01"))
        self.assertIn(b"No matching table at this time", self.discover("18:30", 4))
        bid = self.request("student", "23:30")
        self.confirm(bid)
        self.assertIn(b"No matching table at this time", self.discover("00:29", day=self.day+timedelta(days=1)))
        self.assertIn(b"Can request this time", self.discover("00:30", day=self.day+timedelta(days=1)))
        detail = self.client("student").get(self.path, query_string=dict(date=self.day,time="19:25",party_size=3))
        for val in (str(self.day), "19:25", "3"):
            self.assertIn(f'value="{val}"'.encode(), detail.data)
        self.assertNotIn(b"Can request this time", self.client("student").get("/cafes").data)
        self.assertIn(b"Choose a future date", self.discover("bad-time"))

    def test_native_time_format_and_locality_prefill(self):
        from models import BookingBlock

        owner = self.client("owner")
        with app.app_context():
            cafe = db.session.get(Cafe, self.cid)
            cafe.locality = "Talwandi, Kota"
            cafe.price_range = "₹350 – ₹600 //"
            db.session.commit()
        form = self.settings_data(opening="18:00:00", closing="02:00:00")
        self.assertEqual(self.post(owner, self.settings, **form).status_code, 302)
        fields = self.closure("18:30:00", "19:30:00")
        self.assertEqual(self.post(owner, self.settings, **fields).status_code, 302)
        with app.app_context():
            cafe = db.session.get(Cafe, self.cid)
            self.assertEqual((cafe.booking_from.hour, cafe.booking_until.hour), (18, 2))
            block = BookingBlock.query.filter_by(cafe_id=self.cid).one()
            self.assertEqual(block.starts_at.isoformat(), f"{self.day}T18:30:00")
            name = cafe.name
        invalid = self.post(owner, self.settings, **dict(fields, version="2",
                            block_end=f"{self.day}T18:20"))
        self.assertEqual(invalid.status_code, 400)
        self.assertIn(b'aria-describedby="block_end-error"', invalid.data)
        student = self.client("student")
        params = dict(q=name, city="Talwandi, Kota", date=str(self.day), time="01:00:00", party_size="3")
        page = student.get("/cafes", query_string=params)
        self.assertIn(b"can accept a request", page.data)
        self.assertIn(b'value="Talwandi, Kota" selected', page.data)
        self.assertNotIn("₹350 – ₹600 //".encode(), page.data)
        self.assertIn("₹350 – ₹600".encode(), page.data)
        self.assertIn(b"time=01:00", page.data)
        self.assertIn(b"Can request this time", page.data)
        error = student.get("/cafes", query_string=dict(params, time="25:00"))
        self.assertIn(b"Availability request error", error.data)
        miss = student.get("/cafes", query_string=dict(params, time="01:01"))
        self.assertIn(b"No matching table at this time", miss.data)
        self.assertIn(b"Clear visit", miss.data)

    def test_settings_permissions_validation_and_conflicts(self):
        for key in ["other", "admin", "student"]:
            self.assertEqual(self.post(self.client(key), self.settings, **self.settings_data()).status_code, 403)
        owner = self.client("owner")
        self.assertEqual(owner.post(self.settings).status_code, 400)
        for bad in [dict(seats_new="0"), dict(opening="25:00"), dict(minutes="0"), dict(closing="10:00"),
                    dict(active_new=""), dict(label_new="t"*61), dict(minutes="900"), dict(version="1")]:
            self.assertEqual(self.post(owner, self.settings, **self.settings_data(**bad)).status_code, 400)
        self.setup_table()
        bid = self.request("student", size=4)
        self.confirm(bid)
        edit = dict(operation="save", version="1", minutes="60", opening="10:00", closing="23:00",
                    seats_1="4", label_1="Courtyard", active_1="yes")
        for fields in [self.closure(),dict(operation="request",version="1"),
                       dict(edit,seats_1="3"),dict(edit,minutes="90"),dict(edit,closing="14:59"),
                       dict(edit,active_1="")]:
            r = self.post(owner, self.settings, **fields)
            self.assertEqual(r.status_code, 409)
            self.assertIn(f"#{bid}".encode(),r.data)
            self.assertEqual(self.state(bid), ("confirmed",1,60,60))
        self.assertEqual(self.post(owner,self.settings,**self.closure("15:00","15:59")).status_code,302)
        self.assertIn(b"No matching table",self.discover("15:50"))
        self.assertEqual(self.post(self.client("student"),self.path+"/booking",
                                   date=str(self.day),time="15:30",party_size=2).status_code,200)
        self.assertEqual(self.post(owner,self.settings,**dict(edit,version="2",label_1="Window")).status_code,302)

    def test_closure_vs_confirm_serialized(self):
        from models import BookingBlock
        self.setup_table()
        bid = self.request("student")
        codes = self.race((self.client("owner"), self.settings, self.closure()),
                          (self.client("owner-2"), f"/owner/booking/{bid}/confirm"))
        with app.app_context():
            blocked = BookingBlock.query.filter_by(cafe_id=self.cid).count()
        if blocked:
            self.assertEqual(codes,[302,302])
            self.assertEqual(self.state(bid), ("pending",None,None,0))
        else:
            self.assertEqual(codes,[302,409])
            self.assertEqual(self.state(bid), ("confirmed",1,60,60))

    def test_active_tables_and_request_mode(self):
        from models import BookingBlock
        self.setup_table()
        owner = self.client("owner")
        edit = self.settings_data(version="1", label_1="Window", seats_1="8", label_new="Garden",seats_new="2")
        self.assertEqual(self.post(owner,self.settings,**edit).status_code,302)
        self.assertIn(b"No matching table",self.discover("15:00",3))
        self.assertEqual(self.post(owner,self.settings,**dict(self.closure(),version="2")).status_code,302)
        with app.app_context():
            block = BookingBlock.query.filter_by(cafe_id=self.cid).one().id
        self.assertEqual(self.post(owner,self.settings,operation="unblock",block_id=block,version="3").status_code,302)
        self.assertIn(b"Can request",self.discover("15:00",2))
        self.assertEqual(self.post(owner,self.settings,operation="request",version="4").status_code,302)
        self.assertIn(b"Availability not provided",self.discover("15:00"))
        self.assertIn(b"Request only",self.confirm(self.request("student")))

    def test_reschedule_conflict_atomic_swap_and_reminder_idempotency(self):
        self.setup_table()
        original = self.request("student")
        other = self.request("friend", "16:00")
        self.confirm(original)
        self.confirm(other)
        student,owner = self.client("student"),self.client("owner")
        path = f"/booking/{original}/reschedule"
        approve = f"/owner/booking/{original}/approve-time"
        move = dict(date=str(self.day), time="16:00")
        expected = str(self.day)+"T16:00:00"
        for key in ["friend","admin","owner"]:
            self.assertEqual(self.post(self.client(key),path,**move).status_code,403)
        self.assertEqual(self.post(student,path,**move).status_code,302)
        self.assertEqual(self.post(student,path,**move).status_code,409)
        self.assertEqual(self.post(self.client("other"),approve,expected=expected).status_code,403)
        self.assertEqual(self.post(owner,approve,expected=expected).status_code,302)
        with app.app_context():
            booking = db.session.get(Booking, original)
            old = booking.starts_at
            self.assertEqual(old.hour,14)
            self.assertEqual(booking.requested_start.hour,16)
            self.assertEqual(BookingMinute.query.filter_by(booking_id=original,starts_at=old).count(),1)
        def reminders(count):
            with patch.object(inventory,"now",return_value=old-timedelta(hours=1)):
                for _ in range(2):
                    r = app.test_cli_runner().invoke(args=["booking-reminders"])
                    self.assertEqual(r.exit_code,0,r.exception)
            with app.app_context():
                self.assertEqual(Notification.query.filter_by(reminder_booking_id=original).count(),count)
        reminders(1)
        self.post(self.client("friend"),f"/booking/{other}/cancel")
        with patch.object(inventory,"clear_reminder",side_effect=RuntimeError("rollback")):
            with self.assertRaises(RuntimeError):
                self.post(owner,approve,expected=expected)
        with app.app_context():
            self.assertEqual(db.session.get(Booking,original).starts_at,old)
            self.assertEqual(BookingMinute.query.filter_by(booking_id=original,starts_at=old).count(),1)
        self.assertEqual(self.post(owner,approve,expected=expected).status_code,302)
        with app.app_context():
            self.assertEqual(db.session.get(Booking,original).starts_at.hour,16)
            self.assertFalse(Notification.query.filter_by(reminder_booking_id=original).first())
            self.assertEqual(BookingMinute.query.filter_by(booking_id=original).count(),60)
        reminders(1)
        self.assertIn(b"Can request",self.discover("14:00"))
        self.post(student,f"/booking/{original}/cancel")
        reminders(0)
        self.assertIn(b"Can request",self.discover("16:00"))

    def test_declined_move_and_protected_hours(self):
        self.setup_table()
        bid = self.request("student")
        self.confirm(bid)
        student, owner = self.client("student"), self.client("owner")
        self.post(student, f"/booking/{bid}/reschedule", date=str(self.day), time="15:30")
        decision = f"/owner/booking/{bid}/decline-time"
        self.assertEqual(self.post(owner, decision, expected="wrong").status_code,409)
        self.assertEqual(self.post(owner, decision, expected=f"{self.day}T15:30:00").status_code,302)
        with app.app_context():
            row = db.session.get(Booking, bid)
            self.assertIsNone(row.requested_start)
            self.assertEqual(row.starts_at.hour,14)
        self.assertEqual(self.state(bid), ("confirmed",1,60,60))
        admin = self.client("admin")
        url = f"/admin/cafe/{self.cid}/edit"
        admin.get(url)
        with admin.session_transaction() as session:
            token = session["cafe_form_csrf"]
        r = self.post(admin,url,cafe_form_csrf=token,opening_hours="10:00 - 14:30")
        self.assertEqual(r.status_code,400)
        self.assertIn(b"confirmed visits",r.data)

    def test_verified_visit_and_expiry(self):
        from models import Review, Offer, Event
        self.setup_table()
        bid = self.request("student")
        student = self.client("student")
        url = f"/booking/{bid}/review"
        fields = dict(rating="5", body="Synthetic visit note")
        self.assertEqual(self.post(student,url,**fields).status_code,403)
        self.confirm(bid)
        self.assertEqual(self.post(student,url,**fields).status_code,403)
        owner = self.client("owner")
        future = inventory.datetime.combine(self.day,inventory.datetime.min.time()) + timedelta(hours=16)
        with patch.object(inventory,"now",return_value=future):
            self.assertEqual(self.post(owner,f"/owner/booking/{bid}/complete").status_code,302)
            for bad in ["friend","owner","admin"]:
                self.assertEqual(self.post(self.client(bad),url,**fields).status_code,403)
            self.assertEqual(self.post(student,url,**fields).status_code,302)
            self.assertEqual(self.post(student,url,**fields).status_code,302)
            self.assertNotIn(b"Synthetic visit note",student.get(self.path).data)
            with app.app_context():
                rid = Review.query.filter_by(booking_id=bid).one().id
                yesterday = self.day - timedelta(days=1)
                db.session.add_all([Offer(cafe_id=self.cid,title="Expired coffee",valid_until=yesterday),
                                    Event(cafe_id=self.cid,title="Expired jazz",event_date=yesterday),
                                    Review(cafe_id=self.cid,user_id=self.accounts["student"][0],rating=3,
                                           body="Earlier review",status="approved")])
                db.session.commit()
            self.assertEqual(self.post(self.client("admin"),f"/admin/moderate/review/{rid}/approve").status_code,302)
            html = student.get(self.path).data
            for label in [b"Verified visit", b"Synthetic visit note", b"Community review", b"Earlier review"]:
                self.assertIn(label,html)
            for path in ["/",self.path,"/offers","/events"]:
                data = student.get(path).data
                self.assertNotIn(b"Expired coffee",data)
                self.assertNotIn(b"Expired jazz",data)


if __name__ == "__main__":
    prepare()
    unittest.main(verbosity=2)
