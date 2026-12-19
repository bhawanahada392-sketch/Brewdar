from datetime import date, datetime, time, timedelta

from tests.test_public_directory import BrewdarWorkflowTests
from app import app, db
from models import Booking, Notification, Cafe, CafeTable


class BookingWorkflowTests(BrewdarWorkflowTests):
    def test_student_can_request_unclaimed_cafe_with_clear_pending_notice(self):
        self.login(self.student_id)
        path = f"/cafe/{self.public_id}/booking"
        day = (date.today() + timedelta(days=2)).isoformat()
        detail = self.client.get(f"/cafe/{self.public_id}")
        self.assertIn(b"saved as pending", detail.data)
        response = self.post(path, {"date": day, "time": "18:30", "party_size": "2"})
        self.assertEqual(response.status_code, 302)
        with app.app_context():
            booking = Booking.query.filter_by(cafe_id=self.public_id, user_id=self.student_id).one()
            self.assertEqual(booking.status, "pending")
            self.assertTrue(Notification.query.filter_by(user_id=self.admin_id, kind="booking").first())

    def test_create_valid_rejects_past_duplicate_and_invalid_size(self):
        self.login(self.student_id)
        day = (date.today() + timedelta(days=2)).isoformat()
        path = f"/cafe/{self.owned_id}/booking"
        self.assertEqual(self.post(path, {"date": day, "time": "18:30", "party_size": "3"}).status_code, 302)
        self.assertEqual(self.post(path, {"date": day, "time": "18:30", "party_size": "2"}).status_code, 200)
        self.assertEqual(self.post(path, {"date": (date.today()-timedelta(days=1)).isoformat(), "time": "18:30", "party_size": "2"}).status_code, 200)
        self.assertEqual(self.post(path, {"date": day, "time": "18:30", "party_size": "21"}).status_code, 200)
        with app.app_context():
            self.assertEqual(Booking.query.filter_by(cafe_id=self.owned_id).count(), 1)
            self.assertTrue(Notification.query.filter_by(user_id=self.owner_id, kind="booking").first())

    def test_owner_transitions_notes_ownership_and_user_cancel(self):
        with app.app_context():
            db.session.get(Cafe, self.owned_id).booking_minutes = 60
            db.session.add(CafeTable(cafe_id=self.owned_id, number=1, seats=2))
            booking = Booking(cafe_id=self.owned_id, user_id=self.student_id,
                              booking_date=date.today()+timedelta(days=1), booking_time=time(18), party_size=2)
            db.session.add(booking); db.session.commit(); booking_id=booking.id
        self.login(self.other_owner_id)
        self.assertEqual(self.post(f"/owner/booking/{booking_id}/confirm").status_code, 403)
        self.login(self.owner_id)
        self.assertEqual(self.post(f"/owner/booking/{booking_id}/complete").status_code, 400)
        self.assertEqual(self.post(f"/owner/booking/{booking_id}/confirm", {"owner_note":"See you soon"}).status_code, 302)
        with app.app_context():
            booking=db.session.get(Booking,booking_id)
            self.assertEqual(booking.status,"confirmed"); self.assertEqual(booking.owner_note,"See you soon")
        self.login(self.student_id)
        self.assertEqual(self.post(f"/booking/{booking_id}/cancel").status_code,302)
        with app.app_context():
            self.assertEqual(db.session.get(Booking,booking_id).status,"cancelled")

    def test_owner_can_reject_and_complete_only_after_booking_date(self):
        with app.app_context():
            booking=Booking(cafe_id=self.owned_id,user_id=self.student_id,booking_date=date.today()+timedelta(days=1),booking_time=time(17),party_size=2)
            db.session.add(booking); db.session.commit(); booking_id=booking.id
        self.login(self.owner_id)
        self.assertEqual(self.post(f"/owner/booking/{booking_id}/reject", {"owner_note":"Fully booked"}).status_code,302)
        with app.app_context():
            self.assertEqual(db.session.get(Booking,booking_id).status,"rejected")
            booking=Booking(cafe_id=self.owned_id,user_id=self.student_id,booking_date=date.today()-timedelta(days=1),booking_time=time(10),party_size=2,status="confirmed")
            db.session.add(booking); db.session.commit(); completed_id=booking.id
        self.assertEqual(self.post(f"/owner/booking/{completed_id}/complete").status_code,302)
        with app.app_context():
            self.assertEqual(db.session.get(Booking,completed_id).status,"completed")
