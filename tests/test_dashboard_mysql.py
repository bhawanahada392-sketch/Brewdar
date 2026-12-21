"""Run as python -m tests.test_dashboard_mysql on disposable private MySQL."""
from datetime import date, timedelta
from html.parser import HTMLParser
import io
import secrets
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PIL import Image
from tests.test_auth_mysql import prepare


class Fields(HTMLParser):
    """Read the actual listing forms, including both CSRF tokens."""
    def __init__(self, response):
        super().__init__()
        self.data = {}
        self.textarea = None
        self.feed(response.get_data(as_text=True))

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "input" and "name" in attrs and attrs.get("type") != "file":
            self.data[attrs["name"]] = attrs.get("value", "")
        if tag == "textarea":
            self.textarea = attrs["name"]
            self.data[self.textarea] = ""

    def handle_data(self, data):
        if self.textarea:
            self.data[self.textarea] += data

    def handle_endtag(self, tag):
        if tag == "textarea":
            self.textarea = None


def picture(color):
    file = io.BytesIO()
    Image.new("RGB", (82, 120), color).save(file, "PNG")
    file.seek(0)
    return file, "sample.png"


@unittest.skipUnless(__name__ == "__main__", "run separately with python -m tests.test_dashboard_mysql")
class DashboardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        global app, db, Cafe, CafeClaim, ListingChange, CafePhoto, ActivityLog, Offer, Event, Review
        from app import app
        from models import db, Cafe, CafeClaim, ListingChange, CafePhoto, ActivityLog, Offer, Event, Review
        app.config["TESTING"] = True
        assert "mail_outbox" in app.extensions

    def post(self, client, url, **data):
        with client.session_transaction() as state:
            data["csrf_token"] = state["csrf_token"]
        return client.post(url, data=data)

    def account(self, role):
        client = app.test_client()
        client.get("/register")
        email = secrets.token_hex(10) + "@example.test"
        result = self.post(client, "/register", username=role, email=email, password=self.pw,
                           confirm_password=self.pw, role=role)
        self.assertEqual(result.status_code, 302)
        self.assertEqual(client.get(result.location).status_code, 200)
        if role == "student":
            result = self.post(client, "/login", email=email, password=self.pw)
            for step, answer in enumerate([
                    dict(gender="Prefer not to say"), dict(age_group="Prefer not to say"),
                    dict(budget_min="0", budget_max="149"),
                    dict(category=["Coffee", "Bakery"], vibe="Sweet treats")], 1):
                self.assertEqual(result.location, f"/profile/onboarding/{step}")
                client.get(result.location)
                result = self.post(client, result.location, action="next", **answer)
            self.assertEqual(result.location, "/profile/onboarding/5")
            self.assertEqual(self.post(client, result.location, action="skip").location, "/")
        with client.session_transaction() as state:
            return client, state["user_id"]

    def administrator(self):
        email = secrets.token_hex(10) + "@example.test"
        with patch("app.getpass.getpass", return_value=self.pw):
            result = app.test_cli_runner().invoke(args=["create-admin","--email",email,"--name","Reviewer"])
        self.assertEqual(result.exit_code, 0)
        admin = app.test_client()
        admin.get("/login?view=login")
        login = self.post(admin, "/login", email=email, password=self.pw)
        self.assertEqual(login.location, "/admin")
        return admin

    def setUp(self):
        self.pw = secrets.token_urlsafe(28)
        self.unique = secrets.token_hex(6)
        self.admin = self.administrator()
        dashboard = self.admin.get("/admin")
        self.assertEqual(dashboard.status_code, 200)
        with self.admin.session_transaction() as session:
            self.aid = session["user_id"]
        self.owner, self.oid = self.account("owner")
        self.other, _ = self.account("owner")
        self.student, _ = self.account("student")
        self.visitor = app.test_client()
        for page in ["cafes","claims","moderation","photos","accounts","activity"]:
            path = "/admin/" + page
            self.assertIn(f'href="{path}"'.encode(),dashboard.data)
            self.assertEqual(self.admin.get(path).status_code,200)
            for wrong in [self.student, self.owner]:
                self.assertEqual(wrong.get(path).status_code,403)
        self.assertNotIn(b"password_hash", self.admin.get("/admin/accounts").data)

    def form(self, client, url, **values):
        page = client.get(url)
        self.assertEqual(page.status_code,200)
        data = Fields(page).data
        self.assertIn("cafe_form_csrf",data)
        data.update(values)
        return client.post(url,data=data)

    def submit(self, suffix=""):
        name = "Kota Sample " + self.unique + suffix
        response = self.form(self.owner,"/owner/cafe/new", name=name, locality="Kota",
                             address="1 Station Road", contact="9876543210", cuisine="Coffee",
                             description="Test café for the review workflow", avg_cost="321",
                             claim_verification_details="I manage this synthetic café and hold its records.",
                             claim_evidence_url="https://example.test/proof")
        self.assertEqual(response.location,"/owner/onboarding")
        with app.app_context():
            cafe = Cafe.query.filter_by(name=name).one()
            self.assertIsNone(cafe.owner_id)
            self.assertEqual(cafe.approval_status,"pending")
            return cafe.id, cafe.claims[0].id

    def action(self, path, **data):
        for wrong in [self.owner, self.student]:
            self.assertEqual(self.post(wrong,path,**data).status_code,403)
        self.assertEqual(self.admin.post(path).status_code,400)
        result = self.post(self.admin,path,**data)
        self.assertEqual(result.status_code,302,path)
        self.assertEqual(self.admin.get(result.location).status_code,200)

    def claim(self, cid, owner):
        result = self.post(owner, f"/cafe/{cid}/claim",
                           verification_details="I manage this café. Here are the registration details.",
                           evidence_url="https://example.test/registration")
        self.assertEqual(result.status_code,302)
        with app.app_context():
            return CafeClaim.query.filter_by(active_cafe_id=cid).one().id

    def current(self,cid):
        return self.visitor.get(f"/api/cafes/{cid}").json["cafe"]

    def test_existing_claim_details_and_source(self):
        with app.app_context():
            cafe = Cafe.query.filter_by(name="Cafe by Soul").one()
            cid = cafe.id
            source = (cafe.info_source,cafe.verified_date,cafe.rating,cafe.rating_source,cafe.verification_source_url)
            cost = cafe.avg_cost
        first = self.claim(cid,self.other)
        self.action(f"/admin/claim/{first}/reject",admin_note="A different business")
        self.assertEqual(self.current(cid)["average_cost_for_two"],cost)
        claim = self.claim(cid,self.owner)
        url = f"/owner/cafe/{cid}/edit"
        self.assertEqual(self.owner.get(url).status_code,403)
        self.action(f"/admin/claim/{claim}/under_review")
        self.action(f"/admin/claim/{claim}/info_required",admin_note="Provide the business number")
        self.assertIn(b"Provide the business number",self.owner.get("/owner/onboarding").data)
        response = self.post(self.owner,f"/owner/claim/{claim}/followup",verification_details="Here is our business number.")
        self.assertEqual(response.status_code,302)
        self.action(f"/admin/claim/{claim}/approve",admin_note="Ownership checked")
        with app.app_context():
            self.assertEqual(db.session.get(Cafe,cid).owner_id,self.oid)
            self.assertEqual(db.session.get(CafeClaim,claim).admin_note,"Ownership checked")
        response = self.form(self.owner,url,avg_cost="643",rating="1",rating_source="Owner",
                             latitude="25.17",longitude="75.82",email="contact@example.test")
        self.assertEqual(response.location,"/owner/cafes")
        self.assertEqual(self.current(cid)["average_cost_for_two"],cost)
        self.assertIn(b"643",self.admin.get("/admin/cafes").data)
        self.assertIn(b"Correction awaiting review",self.owner.get("/owner/cafes").data)
        with app.app_context():
            change = ListingChange.query.filter_by(cafe_id=cid).one()
            self.assertNotIn("rating",change.proposed)
            change_id = change.id
        self.action(f"/admin/correction/{change_id}/approve",admin_note="Cost verified")
        self.assertEqual(self.current(cid)["average_cost_for_two"],643)
        detail = self.visitor.get(f"/cafe/{cid}").get_data(as_text=True)
        self.assertIn("₹643",detail)
        self.assertIn("View map pin",detail)
        self.assertIn("contact@example.test",detail)
        with app.app_context():
            c=db.session.get(Cafe,cid)
            self.assertEqual((c.info_source,c.verified_date,c.rating,c.rating_source,c.verification_source_url),source)
            row=ActivityLog.query.filter_by(action="approve_correction",entity_id=cid).one()
            self.assertEqual((row.actor_id,row.details["proposed"]["avg_cost"]),(self.aid,643))
        self.assertIn(b"Cost verified",self.admin.get("/admin/activity").data)

    def test_new_listing_corrections_and_hiding(self):
        denied, req = self.submit(" denied")
        self.action(f"/admin/claim/{req}/reject",admin_note="Unverified")
        self.assertEqual(self.visitor.get(f"/cafe/{denied}").status_code,404)
        cid, req = self.submit()
        url = f"/owner/cafe/{cid}/edit"
        self.assertEqual(self.visitor.get(f"/api/cafes/{cid}").status_code,404)
        self.assertEqual(self.owner.get(url).status_code,403)
        self.assertIn(b"Approve and publish",self.admin.get("/admin/claims").data)
        self.action(f"/admin/claim/{req}/approve")
        self.assertEqual(self.current(cid)["average_cost_for_two"],321)
        second, second_req = self.submit(" other")
        self.action(f"/admin/claim/{second_req}/approve")
        self.assertEqual(self.other.get(url).status_code,403)
        self.assertEqual(self.post(self.other,url,name="Wrong café").status_code,403)
        self.assertEqual(self.form(self.owner,url,latitude="99",longitude="12").status_code,400)
        self.assertEqual(self.form(self.owner,url,avg_cost="472").status_code,302)
        self.assertEqual(self.form(self.owner,url,avg_cost="480").status_code,400)
        with app.app_context():
            pending = ListingChange.query.filter_by(cafe_id=cid).one().id
        admin_url=f"/admin/cafe/{cid}/edit"
        with TemporaryDirectory() as folder, patch.dict(app.config, CAFE_UPLOAD_FOLDER=folder):
            invalid = (io.BytesIO(b"\x89PNG\r\n\x1a\n"), "broken.png")
            self.assertEqual(self.form(self.admin,admin_url,avg_cost="514",main_photo=invalid).status_code,400)
            self.assertEqual(self.current(cid)["average_cost_for_two"],321)
            saved = self.form(self.admin,admin_url,avg_cost="512",main_photo=picture("blue"))
            self.assertEqual(saved.location,"/admin/cafes")
            with Image.open(next(Path(folder).rglob("*.jpg"))) as image:
                self.assertEqual(image.format, "JPEG")
                image.verify()
        self.action(f"/admin/correction/{pending}/approve")
        self.assertEqual(self.current(cid)["average_cost_for_two"],512)
        self.action(f"/admin/correction/{pending}/reject",admin_note="Price already corrected")
        new_name="Reviewed "+self.unique
        self.form(self.owner,url,name=new_name, opening_hours="09:00 to 18:00",facilities="Wi-Fi",vibe="Quiet")
        with app.app_context():
            pending = ListingChange.query.filter_by(cafe_id=cid).one().id
        self.action(f"/admin/correction/{pending}/approve")
        self.assertIn(new_name.encode(),self.visitor.get("/cafes").data)
        self.assertEqual(self.current(second)["average_cost_for_two"],321)
        self.action(f"/admin/cafe/{cid}/active/deactivate")
        for path in [f"/cafe/{cid}",f"/api/cafes/{cid}",f"/api/cafes/{cid}/menu"]:
            self.assertEqual(self.visitor.get(path).status_code,404)
        for path in ["/cafes","/api/cafes",f"/compare?id={cid}"]:
            self.assertNotIn(new_name.encode(), self.visitor.get(path).data)
        self.assertEqual(self.owner.get(url).status_code,403)
        self.action(f"/admin/cafe/{cid}/active/activate")
        self.assertEqual(self.current(cid)["name"],new_name)
        with app.app_context():
            for action in ("correct_listing","deactivate_listing","activate_listing"):
                self.assertTrue(ActivityLog.query.filter_by(actor_id=self.aid,action=action,entity_id=cid).first())

    def test_moderation_and_menu(self):
        cid, req = self.submit()
        self.action(f"/admin/claim/{req}/approve")
        url=f"/owner/cafe/{cid}"
        self.assertEqual(self.form(self.owner,url+"/edit",main_photo=(io.BytesIO(b"invalid"),"bad.png")).status_code,400)
        self.assertEqual(self.form(self.owner,url+"/edit",main_photo=picture("green"),additional_photos=picture("red")).status_code,302)
        with app.app_context():
            a,b=CafePhoto.query.filter_by(cafe_id=cid).order_by(CafePhoto.id).all()
            first,second,image=a.id,b.id,a.image_url
        self.assertEqual(self.visitor.get(image).status_code,404)
        self.assertEqual(self.other.get(image).status_code,404)
        self.assertEqual(self.admin.get(image).status_code,200)
        self.assertIn(image.encode(),self.admin.get("/admin/photos").data)
        self.action(f"/admin/photo/{second}/reject")
        self.action(f"/admin/photo/{first}/approve")
        self.assertEqual(self.current(cid)["image"],image)
        self.assertEqual(self.visitor.get(image).status_code,200)
        self.assertEqual(self.post(self.owner,url+"/menu",item="Mint latte",price="123").status_code,302)
        self.assertIn(b"Mint latte",self.visitor.get(f"/cafe/{cid}").data)
        day=(date.today()+timedelta(days=4)).isoformat()
        past = date.today() - timedelta(days=1)
        for kind in ("offer", "event"):
            invalid = self.post(self.owner,url+"/"+kind,title="Too late",date=past.isoformat(),valid_until=past.isoformat())
            self.assertIn(b"Choose today",self.owner.get(invalid.location).data)
        with app.app_context():
            for model,field in ((Offer,"valid_until"),(Event,"event_date")):
                self.assertFalse(model.query.filter_by(cafe_id=cid,title="Too late").first())
                db.session.add(model(cafe_id=cid,title="Expired sample",approval_status="approved",**{field:past}))
            db.session.commit()
        self.assertNotIn(b"Expired sample",self.visitor.get(f"/cafe/{cid}").data)
        for decision in ("approve","reject"):
            for kind, model in (("offer",Offer),("event",Event),("review",Review)):
                label=decision+" "+kind+" "+self.unique
                if kind=="review":
                    student=self.student if decision=="approve" else self.account("student")[0]
                    submitted=self.post(student,f"/cafe/{cid}",rating="4",body=label)
                else:
                    submitted=self.post(self.owner,url+"/"+kind,title=label,date=day,valid_until=day)
                self.assertEqual(submitted.status_code,302)
                self.assertIn(label.encode(),self.admin.get("/admin/moderation").data)
                self.assertNotIn(label.encode(),self.visitor.get(f"/cafe/{cid}").data)
                with app.app_context():
                    key=model.query.filter_by(cafe_id=cid).order_by(model.id.desc()).first().id
                self.action(f"/admin/moderate/{kind}/{key}/{decision}")
                self.assertEqual(label.encode() in self.visitor.get(f"/cafe/{cid}").data,decision=="approve")
                if kind != "review":
                    self.assertEqual(label.encode() in self.visitor.get("/"+kind+"s").data,decision=="approve")
        self.action(f"/admin/cafe/{cid}/active/deactivate")
        self.assertEqual(self.visitor.get(image).status_code,404)
        for page in ["/offers","/events"]:
            self.assertNotIn(self.unique.encode(),self.visitor.get(page).data)


if __name__ == "__main__":
    prepare()
    unittest.main(verbosity=2)
