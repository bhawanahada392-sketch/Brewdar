import os
import csv
import io
import getpass
import json
import hmac
import secrets
import uuid
import re
from datetime import date, datetime, time
from datetime import timedelta
import click
from urllib.parse import urlparse
from sqlalchemy import or_
from sqlalchemy.orm import selectinload
from sqlalchemy.exc import DBAPIError, IntegrityError, SQLAlchemyError
from sqlalchemy.engine import URL
from dotenv import load_dotenv
from flask_migrate import Migrate
from flask import Flask, render_template, request, redirect, url_for, session, flash, abort, Response, jsonify
from markupsafe import Markup, escape
from werkzeug.security import generate_password_hash
from auth import (OWNER_SECTIONS, authenticate, configure_auth, current_user, issue_link,
                  landing, managed_cafes, revoke_current, safe_next, start_session, valid_email)
from werkzeug.utils import secure_filename
import student_profiles as profiles
from models import StudentProfile, ListingChange, ListingImage, clean_price_range
import listing_review as listings
import booking_inventory as inventory
import booking_settings
from models import (db, User, Cafe, CafeClaim, CafePhoto, MenuCategory, MenuItem, Favourite,
                    Offer, Event, Review, Notification, Booking, CafeView, ActivityLog,
                    MenuImport, MenuImportItem, ContactMessage, CafePhotoCandidate, utcnow)

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
load_dotenv(os.path.join(BASE_DIR, ".env"))
app = Flask(__name__)
runtime_environment = os.environ.get("FLASK_ENV", "development").lower()
configured_secret = os.environ.get("SECRET_KEY")
if runtime_environment == "production" and (not configured_secret or len(configured_secret) < 32
        or configured_secret == "replace-with-a-long-random-value"):
    raise RuntimeError("Set SECRET_KEY in the environment before running Brewdar in production.")
database_url = os.environ.get("DATABASE_URL") or URL.create(
                      "mysql+mysqlconnector",
                      username=os.environ.get("MYSQL_USER", "brewdar_app"),
                      password=os.environ.get("MYSQL_PASSWORD", ""),
                      host=os.environ.get("MYSQL_HOST", "localhost"),
                      port=int(os.environ.get("MYSQL_PORT", "3306")),
                      database=os.environ.get("MYSQL_DATABASE", "brewdar_db"),
                  )
app.config.update(SECRET_KEY=configured_secret or secrets.token_urlsafe(48),
                  SQLALCHEMY_DATABASE_URI=database_url,
                  SQLALCHEMY_TRACK_MODIFICATIONS=False,
                  SQLALCHEMY_ENGINE_OPTIONS={"pool_pre_ping": True},
                  SESSION_COOKIE_NAME=os.getenv("BREWDAR_COOKIE_NAME", "session"),
                  SESSION_COOKIE_HTTPONLY=True,
                  SESSION_COOKIE_SAMESITE="Lax",
                  SESSION_COOKIE_SECURE=runtime_environment == "production",
                  PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
                  UPLOAD_FOLDER=os.path.join(BASE_DIR, "uploads"),
                  CAFE_UPLOAD_FOLDER=os.path.join(BASE_DIR, "static", "uploads", "cafes"),
                  MAX_CONTENT_LENGTH=8 * 1024 * 1024)
db.init_app(app)
app.cli.add_command(inventory.configure_booking)
app.cli.add_command(inventory.reminders)
configure_auth(app, runtime_environment == "production")
migrate = Migrate(app, db, directory=os.path.join(BASE_DIR, "migrations", "alembic"))
os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)
CLAIM_EVIDENCE_FOLDER = os.path.join(BASE_DIR, "instance", "private_claim_evidence")
os.makedirs(CLAIM_EVIDENCE_FOLDER, exist_ok=True)


def save_claim_evidence(upload):
    if not upload or not upload.filename:
        return None
    extension = os.path.splitext(upload.filename)[1].lower()
    signatures = {
        ".pdf": lambda data: data.startswith(b"%PDF-"),
        ".png": lambda data: data.startswith(b"\x89PNG\r\n\x1a\n"),
        ".jpg": lambda data: data.startswith(b"\xff\xd8\xff"),
        ".jpeg": lambda data: data.startswith(b"\xff\xd8\xff"),
        ".webp": lambda data: len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP",
    }
    validator = signatures.get(extension)
    header = upload.stream.read(16)
    upload.stream.seek(0)
    if not validator or not validator(header):
        raise ValueError("Ownership evidence must be a valid PDF, JPG, PNG, or WEBP file.")
    filename = uuid.uuid4().hex + extension
    upload.save(os.path.join(CLAIM_EVIDENCE_FOLDER, filename))
    return filename


@app.after_request
def private_responses(response):
    if request.endpoint != "static":
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = (
            "no-referrer" if request.endpoint in {"reset_password", "forgot_password"} else "same-origin")
    return response


@app.template_test("current_or_undated")
def current_or_undated(day):
    return day is None or day >= inventory.now().date()


@app.context_processor
def inject_user():
    user = current_user()
    student = user and user.role == "student"
    return {"listing_fields": listings.FIELDS, "current_user": user,
            "avatar_name": db.session.scalar(db.select(StudentProfile.photo_name).where(
                StudentProfile.user_id == user.id)) if student and request.endpoint != "student_photo" else None,
            "saved_ids": saved_cafe_ids(user.id) if student else set(), "cafe_photo_src": cafe_photo_src, "cafe_cover": cafe_cover,
            "cafe_facilities": cafe_facilities,
            "owner_section": request.view_args.get("section", "overview") if request.view_args and user and user.role == "owner" else "overview",
            "cafe_form_csrf_token": issue_cafe_form_csrf_token,
            "csrf_field": csrf_field,
            "unread_notifications_count": unread_notifications_count}


def issue_csrf_token():
    token = session.get("csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["csrf_token"] = token
    return token


def csrf_field():
    return Markup('<input type="hidden" name="csrf_token" value="%s">' % escape(issue_csrf_token()))


def unread_notifications_count():
    user = current_user()
    if not user:
        return 0
    return Notification.query.filter_by(user_id=user.id, read_at=None).count()


def notify_user(user_id, kind, title, body, link_url=None):
    db.session.add(Notification(user_id=user_id, kind=kind, title=title, body=body, link_url=link_url))


def notify_admins(kind, title, body, link_url=None):
    for admin in User.query.filter_by(role="admin").all():
        notify_user(admin.id, kind, title, body, link_url)


def login_required(role=None):
    """Mark views for the central access check, which runs before form parsing."""
    def decorator(fn):
        fn.required_role = role
        return fn
    return decorator


@app.before_request
def enforce_access():
    view = app.view_functions.get(request.endpoint)
    if hasattr(view, "required_role"):
        user = current_user()
        if not user:
            flash("Please log in to continue.", "warning")
            target = request.full_path.rstrip("?") if request.method == "GET" else None
            return redirect(url_for("login", next=target))
        if view.required_role and user.role != view.required_role:
            abort(403)
    if request.method == "POST":
        expected = session.get("csrf_token", "")
        submitted = request.form.get("csrf_token", "") or request.headers.get("X-CSRFToken", "")
        if not expected or not submitted.isascii() or not hmac.compare_digest(expected, submitted):
            abort(400, description="The form expired or its security token is missing. Reload and try again.")

    # Check after role and CSRF validation, including deep links and student writes.
    if view and request.endpoint not in {
        "static", "logout", "student_onboarding", "student_photo", "listing_image",
        "login", "register", "admin_login", "forgot_password", "reset_password",
    } and not request.path.startswith("/api/"):
        step = profiles.required_step(current_user())
        if step:
            return redirect(url_for("student_onboarding", step=step), code=303)


def visible_cafes():
    return Cafe.query.filter_by(is_active=True, approval_status="approved")


def get_or_404(model, record_id):
    record = db.session.get(model, record_id)
    if record is None:
        abort(404)
    return record


def owns(cafe):
    user = current_user()
    if (not user or user.role != "owner" or cafe.owner_id != user.id or not cafe.is_active
            or cafe.approval_status != "approved" or cafe.claim_status != "claimed"
            or cafe.verification_status != "verified"):
        abort(403)


def owns_draft(draft):
    owns(draft.cafe)
    if draft.owner_id != current_user().id:
        abort(403)


def safe_external_url(value):
    value = (value or "").strip()
    if not value:
        return None
    if len(value) > 500 or re.search(r"[\\\s\x00-\x1f]", value):
        return None
    try:
        parsed = urlparse(value)
        _ = parsed.port
        if parsed.scheme in {"http", "https"} and parsed.hostname and not parsed.username:
            return value
    except ValueError:
        pass
    return None


def same_cafe_identity(name_a, address_a, locality_a, name_b, address_b, locality_b):
    if (name_a or "").strip().casefold() != (name_b or "").strip().casefold():
        return False
    address_a = (address_a or "").strip().casefold()
    address_b = (address_b or "").strip().casefold()
    locality_a = (locality_a or "").strip().casefold()
    locality_b = (locality_b or "").strip().casefold()
    if address_a and address_b:
        return address_a == address_b
    if locality_a and locality_b:
        return locality_a == locality_b
    return True


def cafe_duplicate(name, address=None, locality=None, skip_id=None):
    candidates = Cafe.query.filter(db.func.lower(Cafe.name) == name.strip().lower(),
                                   or_(Cafe.approval_status != "rejected", Cafe.is_active.is_(False)))
    if skip_id:
        candidates = candidates.filter(Cafe.id != skip_id)
    return next((cafe for cafe in candidates.all()
                 if same_cafe_identity(name, address, locality, cafe.name, cafe.address, cafe.locality)), None)


def cafe_form_values(cafe=None):
    name = request.form.get("name", "").strip()
    locality = request.form.get("city", request.form.get("locality", "")).strip() or None
    address = request.form.get("address", "").strip() or None
    contact = request.form.get("contact_number", request.form.get("contact", "")).strip() or None
    category = request.form.get("category", request.form.get("cuisine", "")).strip() or None
    price_range = request.form.get("price_range", request.form.get("budget_range", "")).strip() or None
    opening_hours = request.form.get("opening_hours", "").strip() or None
    facilities = request.form.get("features", request.form.get("facilities", "")).strip() or None
    raw_cost = request.form.get("avg_cost", "").strip()
    if cafe and "name" not in request.form:
        name = cafe.name
    if not name or len(name) > 140:
        raise ValueError("Enter a cafe name of 1–140 characters.")
    if locality and len(locality) > 100:
        raise ValueError("City or locality must be 100 characters or fewer.")
    if address and len(address) > 240:
        raise ValueError("Address must be 240 characters or fewer.")
    if contact and len(contact) > 160:
        raise ValueError("Contact number must be 160 characters or fewer.")
    if contact and (not re.fullmatch(r"[0-9+()./\-\s]{5,64}", contact) or sum(char.isdigit() for char in contact) < 5):
        raise ValueError("Enter a valid contact number using digits and common phone punctuation.")
    if category and len(category) > 160:
        raise ValueError("Cafe category must be 160 characters or fewer.")
    if price_range and len(price_range) > 80:
        raise ValueError("Price range must be 80 characters or fewer.")
    vibe = request.form.get("vibe", "").strip() or None
    if vibe and len(vibe) > 120:
        raise ValueError("Vibe must be 120 characters or fewer.")
    if raw_cost:
        try:
            avg_cost = int(raw_cost)
        except ValueError as exc:
            raise ValueError("Average cost must be a whole number in INR.") from exc
        if not 0 <= avg_cost <= 2147483647:
            raise ValueError("Enter a non-negative cost within the supported range.")
    else:
        avg_cost = None

    def optional_url(*field_names):
        raw = next((request.form.get(field, "").strip() for field in field_names if request.form.get(field, "").strip()), "")
        if len(raw) > 500:
            raise ValueError(f"{field_names[0].replace('_', ' ').title()} must be 500 characters or fewer.")
        if raw and not safe_external_url(raw):
            raise ValueError(f"{field_names[0].replace('_', ' ').title()} must be a valid HTTP or HTTPS URL.")
        return safe_external_url(raw)

    values = {
        "name": name,
        "locality": locality,
        "address": address,
        "description": request.form.get("description", "").strip() or None,
        "contact": contact,
        "cuisine": category,
        "price_range": price_range,
        "budget_range": (price_range or "")[:40] or None,
        "avg_cost": avg_cost,
        "facilities": facilities,
        "vibe": vibe,
        "opening_hours": opening_hours,
        "open_hours": (opening_hours or "")[:120] or None,
        "maps_url": optional_url("maps_link", "maps_url"),
        "website_url": optional_url("website_url"),
        "instagram_url": optional_url("instagram_url"),
    }
    if len(values["description"] or "") > 5000 or len(facilities or "") > 2000 or len(opening_hours or "") > 500:
        raise ValueError("Use up to 5,000 characters for the description, 2,000 for features and 500 for hours.")
    email = request.form.get("email", "").strip().lower()
    if email and not valid_email(email):
        raise ValueError("Enter a valid business email.")
    values["email"] = email or None
    if "latitude" in request.form or "longitude" in request.form:
        lat, lon = (request.form.get(k, "").strip() for k in ("latitude", "longitude"))
        if lat or lon:
            try:
                lat, lon = float(lat), float(lon)
                if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                    raise ValueError
            except ValueError:
                raise ValueError("Enter both map coordinates in degrees or leave both blank.")
        values.update(latitude=lat if lat != "" else None, longitude=lon if lon != "" else None)
    if current_user().role == "admin" and "rating" in request.form:
        raw_rating = request.form.get("rating", "").strip()
        try:
            rating = float(raw_rating) if raw_rating else None
        except ValueError as exc:
            raise ValueError("Rating must be a number from 0 to 5.") from exc
        if rating is not None and not 0 <= rating <= 5:
            raise ValueError("Rating must be between 0 and 5.")
        values["rating"] = rating
    if current_user().role == "admin" and "menu_info" in request.form:
        values["menu_info"] = request.form.get("menu_info", "").strip() or None
    if len(values.get("menu_info") or "") > 10000:
        raise ValueError("Use up to 10,000 characters for menu information.")
    # A partial form must not clear unrelated fields.
    if cafe:
        for key in listings.FIELDS:
            if key not in request.form and not any(
                    alias in request.form and target == key for alias, target in listings.ALIASES.items()):
                values[key] = getattr(cafe, key)
    return values


def remove_saved_uploads(paths):
    for path in paths:
        try:
            os.remove(path)
        except OSError:
            app.logger.warning("Could not remove incomplete café photo %s", os.path.basename(path))


def cafe_photo_src(photo_or_path):
    """Resolve a stored relative static path while retaining legacy URLs."""
    image_path = getattr(photo_or_path, "image_url", photo_or_path)
    if not image_path:
        return None
    if image_path.startswith(("http://", "https://", "/")):
        return image_path
    return url_for("static", filename=image_path)


def cafe_cover(cafe):
    """Return an approved photo belonging to this café, or the standard placeholder."""
    photo = CafePhoto.query.filter_by(cafe_id=cafe.id, is_approved=True).order_by(CafePhoto.is_main.desc(), CafePhoto.id).first()
    return cafe_photo_src(photo) if photo else url_for("static", filename="images/photo-coming-soon.svg")


def opening_time_bounds(hours_text):
    """Trust explicit daily ranges only. Never flatten named weekdays into every day."""
    bounds = []
    for part in re.split(r"[,;]", hours_text or ""):
        match = re.fullmatch(r"\s*(?:daily\s+)?(\d{1,2})(?::(\d\d))?\s*(am|pm)?\s*(?:-|–|to)\s*"
                             r"(\d{1,2})(?::(\d\d))?\s*(am|pm)?\s*", part, re.I)
        if not match:
            return []
        a, b, am, x, y, pm = match.groups()
        if bool(am) != bool(pm) or (not am and (b is None or y is None)):
            return []
        pair = []
        for h, m, suffix in [(int(a), int(b or 0), am), (int(x), int(y or 0), pm)]:
            if m > 59 or (not suffix and h > 23) or (suffix and not 1 <= h <= 12):
                return []
            if suffix:
                h = h % 12 + (12 if suffix.lower() == "pm" else 0)
            pair.append(60*h + m)
        if pair[0] == pair[1]:
            return []
        bounds.append(tuple(pair))
    return bounds


def visit_context(cafes):
    error = None
    try:
        visit = inventory.visit_input(request.args)
    except ValueError as exc:
        visit, error = None, str(exc)
    fields = dict(date=visit[0].date().isoformat(), time=visit[0].strftime("%H:%M"),
                  party_size=str(visit[1])) if visit else {}
    locality = request.args.get("city", request.args.get("locality", "")).strip()
    selection = dict(fields)
    if locality:
        selection["city"] = locality
    availability = inventory.availability(cafes, visit, opening_time_bounds)
    return dict(visit_args=fields, visit_error=error, visit_selection=selection,
                today_iso=inventory.now().date().isoformat(), availability=availability)



def text_tokens(value):
    return {part.strip().casefold() for part in re.split(r"[,;]", value or "") if part.strip()}


def cafe_vibes(cafe):
    """Keep owner-entered vibes and add transparent, cuisine-based discovery moods."""
    values = {part.strip() for part in re.split(r"[,;]", cafe.vibe or "") if part.strip()}
    food = text_tokens(cafe.cuisine)
    if food & {"coffee", "cafe", "café"}:
        values.add("Coffee & conversation")
    if food & {"tea", "chai"}:
        values.add("Tea & chai")
    if food & {"bakery", "desserts", "dessert", "shakes", "ice cream", "chocolate"}:
        values.add("Sweet treats")
    if food & {"snacks", "fast food", "momos", "rolls", "sandwich", "street food", "biryani"}:
        values.add("Quick bites")
    return sorted(values, key=str.casefold)


def cafe_facilities(cafe):
    """Return entered facility tags plus amenities explicitly stated in source text/tags."""
    values = {part.strip() for part in re.split(r"[,;]", cafe.facilities or "") if part.strip()}
    descriptions = [cafe.description or ""]
    osm_tags = {}
    for source in getattr(cafe, "sources", []):
        data = source.source_data or {}
        if isinstance(data, dict) and isinstance(data.get("osm_tags"), dict):
            osm_tags.update({str(k).casefold(): str(v).casefold() for k, v in data["osm_tags"].items()})
    text = " ".join(descriptions).casefold()
    evidence = {
        "Wi-Fi": bool(re.search(r"\bwi[ -]?fi\b", text)) or osm_tags.get("internet_access") in {"wlan", "yes"} or osm_tags.get("internet_access:wlan") == "yes",
        "Outdoor seating": bool(re.search(r"\b(outdoor seating|garden(?: seating)?|terrace|rooftop)\b", text)) or osm_tags.get("outdoor_seating") == "yes",
        "Parking": bool(re.search(r"\bparking\b", text)) or osm_tags.get("parking") not in {None, "no"},
        "Wheelchair accessible": bool(re.search(r"\bwheelchair accessible\b", text)) or osm_tags.get("wheelchair") == "yes",
        "Air conditioning": bool(re.search(r"\bair.condition(?:ing)?\b|\ba/c\b", text)) or osm_tags.get("air_conditioning") == "yes",
        "Restrooms": bool(re.search(r"\b(restroom|toilet)\b", text)) or osm_tags.get("toilets") == "yes",
        "Pet-friendly": bool(re.search(r"\bpet.friend(?:ly)?\b", text)) or osm_tags.get("pets") in {"yes", "outside"},
    }
    values.update(label for label, present in evidence.items() if present)
    return sorted(values, key=str.casefold)


def issue_cafe_form_csrf_token():
    token = session.get("cafe_form_csrf")
    if not token:
        token = secrets.token_urlsafe(32)
        session["cafe_form_csrf"] = token
    return token


def validate_cafe_form_csrf():
    expected = session.get("cafe_form_csrf", "")
    submitted = request.form.get("cafe_form_csrf", "")
    if not expected or not submitted.isascii() or not hmac.compare_digest(expected, submitted):
        abort(400)


def save_cafe_photo_uploads(cafe, main_photo=None, additional_photos=(), fallback_main_url=None):
    uploads = []
    if main_photo and main_photo.filename:
        uploads.append(main_photo)
    uploads.extend(photo for photo in additional_photos if photo and photo.filename)
    if len(uploads) - int(bool(main_photo and main_photo.filename)) > 8:
        raise ValueError("Upload no more than one main photo and eight additional photos.")
    cleaned = [listings.clean_image(upload) for upload in uploads]

    if main_photo and main_photo.filename:
        for existing_photo in cafe.photos:
            existing_photo.is_main = False
    elif fallback_main_url:
        main_record = next((photo for photo in cafe.photos if photo.image_url == fallback_main_url), None)
        for existing_photo in cafe.photos:
            existing_photo.is_main = existing_photo is main_record
        if main_record is None:
            cafe.photos.append(CafePhoto(image_url=fallback_main_url, is_main=True))
    has_main_photo = any(photo.is_main for photo in cafe.photos)

    cafe_directory = os.path.join(app.config["CAFE_UPLOAD_FOLDER"], str(cafe.id))
    os.makedirs(cafe_directory, exist_ok=True)
    relative_directory = f"uploads/cafes/{cafe.id}"
    saved_files = []
    try:
        for index, upload in enumerate(uploads):
            filename = f"{uuid.uuid4().hex}.jpg"
            destination = os.path.join(cafe_directory, filename)
            with open(destination, "xb") as output:
                saved_files.append(destination)
                output.write(cleaned[index])
            relative_path = f"{relative_directory}/{filename}"
            is_main = bool(upload is main_photo and main_photo and main_photo.filename)
            if not has_main_photo and index == 0:
                is_main = True
            if is_main:
                has_main_photo = True
            cafe.photos.append(CafePhoto(image_url=relative_path, is_main=is_main))
        return saved_files
    except Exception:
        for path in saved_files:
            try:
                os.remove(path)
            except OSError:
                app.logger.warning("Could not remove incomplete café photo %s", os.path.basename(path))
        raise


def commit_cafe_record(cafe, main_photo=None, additional_photos=(), fallback_main_url=None):
    saved_files = []
    try:
        db.session.add(cafe)
        db.session.flush()
        saved_files = save_cafe_photo_uploads(cafe, main_photo, additional_photos, fallback_main_url)
        db.session.commit()
        return saved_files
    except Exception:
        db.session.rollback()
        remove_saved_uploads(saved_files)
        raise


@app.route("/")
def home():
    user = current_user()
    if user is None:
        return redirect(url_for("login"))
    if user.role != "student":
        return redirect(landing(user))
    cafes = visible_cafes().order_by(Cafe.rating.is_(None).asc(), Cafe.rating.desc(), Cafe.name.asc()).limit(8).all()
    vibe_options = sorted({token for cafe in visible_cafes().all() for token in cafe_vibes(cafe)}, key=str.casefold)
    offers = Offer.query.join(Cafe).filter(Cafe.approval_status == "approved", Cafe.is_active.is_(True),
                                            Offer.approval_status == "approved", or_(Offer.valid_until.is_(None), Offer.valid_until >= inventory.now().date())).order_by(Offer.valid_until.asc()).limit(2).all()
    events = Event.query.join(Cafe).filter(Cafe.approval_status == "approved", Cafe.is_active.is_(True),
                                           Event.approval_status == "approved",
                                           Event.event_date >= inventory.now().date())\
                        .order_by(Event.event_date.asc()).limit(3).all()
    return render_template("home.html", cafes=cafes, offers=offers, events=events, vibe_options=vibe_options)


@app.route("/cafes")
def cafes():
    search = request.args.get("q", "").strip()
    locality = request.args.get("city", request.args.get("locality", "")).strip()
    price_range = request.args.get("price_range", "").strip()
    max_cost = request.args.get("max_cost", type=int)
    min_rating = request.args.get("rating", type=float)
    sort = request.args.get("sort", "rating")
    if max_cost is None:
        max_cost = request.args.get("budget", type=int)
    def selected_tokens(name, *legacy_names):
        values = request.args.getlist(name)
        if not values:
            values = [request.args.get(legacy, "") for legacy in legacy_names]
        return {token for value in values for token in text_tokens(value)}

    requested_vibe = selected_tokens("vibe")
    requested_cuisine = selected_tokens("category", "cuisine")
    requested_facilities = selected_tokens("facility", "feature", "features")
    rows = visible_cafes().options(selectinload(Cafe.sources), selectinload(Cafe.booking_tables),
        selectinload(Cafe.booking_blocks), selectinload(Cafe.offers), selectinload(Cafe.events)).all()
    filter_values = cafe_filter_values(rows)
    candidates = rows
    if search:
        needle = search.casefold()
        candidates = [c for c in candidates if needle in " ".join((c.name or "", c.locality or "", c.address or "")).casefold()]
    if locality:
        wanted = locality.casefold()
        candidates = [c for c in candidates if (c.locality or "").strip().casefold() == wanted]
    if requested_vibe:
        candidates = [c for c in candidates if requested_vibe & {v.casefold() for v in cafe_vibes(c)}]
    if requested_cuisine:
        candidates = [c for c in candidates if requested_cuisine & text_tokens(c.cuisine)]
    if price_range:
        wanted = clean_price_range(price_range)
        if wanted:
            candidates = [c for c in candidates if wanted.casefold() ==
                          (c.display_price_range or "").casefold()]
    if requested_facilities:
        candidates = [c for c in candidates if requested_facilities <= {v.casefold() for v in cafe_facilities(c)}]
    excluded_unknown_budget = max_cost is not None
    if max_cost is not None:
        candidates = [c for c in candidates if c.avg_cost is not None and c.avg_cost <= max_cost]
    if min_rating is not None:
        candidates = [c for c in candidates if c.rating is not None and c.rating >= min_rating]

    match_reasons = {}
    if sort == "match":
        def match_score(cafe):
            score = 4 * bool(requested_vibe & {v.casefold() for v in cafe_vibes(cafe)})
            score += 3 * bool(requested_cuisine & text_tokens(cafe.cuisine))
            score += 2 * bool(requested_facilities and requested_facilities <= {v.casefold() for v in cafe_facilities(cafe)})
            if max_cost is not None and cafe.avg_cost is not None:
                score += 3 * (1 - cafe.avg_cost / max_cost) if max_cost > 0 else 3
            score += (cafe.rating or 0) / 5
            return score

        candidates.sort(key=lambda c: (-match_score(c), -(c.rating or 0), c.name.casefold(), c.id))
        for cafe in candidates:
            reasons = []
            if requested_vibe & {v.casefold() for v in cafe_vibes(cafe)}: reasons.append("Vibe")
            if requested_cuisine & text_tokens(cafe.cuisine): reasons.append("Cuisine")
            if requested_facilities and requested_facilities <= {v.casefold() for v in cafe_facilities(cafe)}: reasons.append("Facilities")
            if max_cost is not None and cafe.avg_cost is not None: reasons.append("Budget")
            if not reasons and cafe.rating is not None: reasons.append("Rating")
            match_reasons[cafe.id] = reasons[:2]
    elif sort == "name":
        candidates.sort(key=lambda c: (c.name.casefold(), c.id))
    elif sort == "cost":
        candidates.sort(key=lambda c: (c.avg_cost is None, c.avg_cost or 0, c.name.casefold(), c.id))
    else:
        sort = "rating"
        candidates.sort(key=lambda c: (c.rating is None, -(c.rating or 0), c.name.casefold(), c.id))
    visit = visit_context(candidates)
    # Stable partition keeps the requested sort within each availability group.
    available = visit["availability"]
    if available:
        candidates.sort(key=lambda cafe: available[cafe.id] != inventory.CAN_REQUEST)
    counts = {status: list(available.values()).count(status)
              for status in (inventory.CAN_REQUEST, inventory.NO_TABLE, inventory.UNKNOWN)}
    filter_keys = ("q", "city", "locality", "nearby", "price_range", "max_cost", "budget",
                   "rating", "sort", "category", "cuisine", "vibe", "facility", "feature", "features")
    clear_visit = {key: request.args.getlist(key) for key in filter_keys if key in request.args}
    return render_template("cafes.html", cafes=candidates, filter_values=filter_values,
        locality=locality, visit_counts=counts, clear_visit=clear_visit,
        can_request=inventory.CAN_REQUEST, no_table=inventory.NO_TABLE, unknown=inventory.UNKNOWN,
        selected_vibes=requested_vibe, selected_categories=requested_cuisine,
        selected_facilities=requested_facilities, excluded_unknown_budget=excluded_unknown_budget,
        match_reasons=match_reasons, today=inventory.now().date(), sort=sort, **visit)


def cafe_filter_values(rows=None):
    rows = rows if rows is not None else visible_cafes().options(selectinload(Cafe.sources)).all()
    def distinct(attr):
        return sorted({token.strip() for cafe in rows for token in re.split(r"[,;]", getattr(cafe, attr) or "") if token.strip()}, key=str.casefold)
    return {"city": sorted({c.locality.strip() for c in rows if c.locality and c.locality.strip()}, key=str.casefold),
            "category": distinct("cuisine"),
            "vibe": sorted({token for cafe in rows for token in cafe_vibes(cafe)}, key=str.casefold),
            "facility": sorted({token for cafe in rows for token in cafe_facilities(cafe)}, key=str.casefold),
            "price_range": sorted({c.display_price_range for c in rows if c.display_price_range}, key=str.casefold)}


def serialize_menu_item(item):
    return {
        "id": item.id,
        "name": item.item_name,
        "category": item.category.category_name,
        "description": item.description,
        "price": item.price,
        "image": cafe_photo_src(item.image_url),
    }


def serialize_cafe(cafe, include_menu=False):
    data = {
        "id": cafe.id,
        "name": cafe.name,
        "location": cafe.address or cafe.locality,
        "locality": cafe.locality,
        "city": cafe.locality,
        "category": cafe.cuisine,
        "description": cafe.description,
        "price_range": cafe.display_price_range,
        "average_cost_for_two": cafe.avg_cost,
        "vibe": cafe.vibe,
        "features": cafe_facilities(cafe),
        "opening_hours": cafe.display_hours,
        "contact": cafe.contact,
        "maps_url": cafe.maps_url, "latitude": cafe.latitude, "longitude": cafe.longitude,
        "email": cafe.email, "info_source": cafe.info_source,
        "verified_date": cafe.verified_date.isoformat() if cafe.verified_date else None,
        "image": cafe_cover(cafe),
    }
    if include_menu:
        data["menu"] = [serialize_menu_item(item) for category in cafe.categories for item in category.items]
    return data


@app.get("/discover")
def discover():
    params = {
        "q": request.args.get("q"),
        "city": request.args.get("city", request.args.get("location")),
        "category": request.args.get("category"),
        "price_range": request.args.get("price_range"),
        "vibe": request.args.get("vibe"),
        "facility": request.args.get("facility", request.args.get("feature")),
        "max_cost": request.args.get("max_cost"),
        "rating": request.args.get("rating"),
        "sort": "match",
    }
    return redirect(url_for("cafes", **params))


@app.get("/api/cafes")
def api_cafes():
    query = visible_cafes()
    search = request.args.get("q", "").strip()
    location = request.args.get("location", "").strip()
    vibe = request.args.get("vibe", "").strip()
    feature = request.args.get("feature", request.args.get("features", "")).strip()
    category = request.args.get("category", "").strip()
    price_range = request.args.get("price_range", "").strip()
    max_cost_raw = request.args.get("max_cost", request.args.get("budget", "")).strip()
    if search:
        pattern = f"%{search}%"
        query = query.filter(or_(Cafe.name.ilike(pattern), Cafe.locality.ilike(pattern), Cafe.address.ilike(pattern)))
    if location:
        query = query.filter(or_(Cafe.locality.ilike(f"%{location}%"), Cafe.address.ilike(f"%{location}%")))
    if vibe:
        query = query.filter(Cafe.vibe.ilike(f"%{vibe}%"))
    if feature:
        query = query.filter(Cafe.facilities.ilike(f"%{feature}%"))
    if category:
        query = query.filter(Cafe.cuisine.ilike(f"%{category}%"))
    if price_range:
        query = query.filter(or_(Cafe.price_range == price_range, Cafe.budget_range == price_range))
    if max_cost_raw:
        try:
            max_cost = int(max_cost_raw)
            if max_cost < 0:
                raise ValueError
        except ValueError:
            return jsonify(error="max_cost must be a non-negative number."), 400
        query = query.filter(Cafe.avg_cost.isnot(None), Cafe.avg_cost <= max_cost)
    return jsonify(cafes=[serialize_cafe(cafe) for cafe in query.order_by(Cafe.name.asc()).all()])


@app.get("/api/cafes/<int:cafe_id>")
def api_cafe(cafe_id):
    cafe = visible_cafes().filter_by(id=cafe_id).first()
    if cafe is None:
        return jsonify(error="Cafe not found."), 404
    return jsonify(cafe=serialize_cafe(cafe, include_menu=True))


@app.get("/api/cafes/<int:cafe_id>/menu")
def api_cafe_menu(cafe_id):
    cafe = visible_cafes().filter_by(id=cafe_id).first()
    if cafe is None:
        return jsonify(error="Cafe not found."), 404
    return jsonify(cafe_id=cafe.id, menu=[serialize_menu_item(item) for category in cafe.categories for item in category.items])


@app.route("/cafe/<int:cafe_id>", methods=["GET", "POST"])
def cafe_detail(cafe_id):
    cafe = visible_cafes().filter_by(id=cafe_id).first_or_404()
    if request.method == "POST":
        user = current_user()
        if not user:
            return redirect(url_for("login", next=request.path))
        rating = request.form.get("rating", type=int)
        if user.role != "student":
            abort(403)
        if "booking_id" in request.form:
            abort(400)
        if len(request.form.get("body", "")) > 2000:
            abort(400)
        if rating and 1 <= rating <= 5:
            existing = Review.query.filter_by(cafe_id=cafe.id, user_id=user.id, booking_id=None).first()
            if existing:
                flash("You have already reviewed this cafe.", "warning")
                return redirect(url_for("cafe_detail", cafe_id=cafe.id))
            review = Review(cafe_id=cafe.id, user_id=user.id, rating=rating,
                            body=request.form.get("body", "").strip(), status="pending")
            db.session.add(review)
            notify_admins("review", "Review awaiting moderation", f"A review for {cafe.name} is awaiting review.", url_for("admin_dashboard"))
            db.session.commit()
            flash("Thanks! Your review is waiting for moderation.", "success")
        return redirect(url_for("cafe_detail", cafe_id=cafe.id))
    db.session.add(CafeView(cafe_id=cafe.id, viewer_id=current_user().id if current_user() else None))
    db.session.commit()
    context = visit_context([cafe])
    return render_template("cafe_detail.html", cafe=cafe, form_values=context["visit_args"] or None, **context)


@app.post("/booking/<int:booking_id>/review")
@login_required("student")
def visit_review(booking_id):
    cafe, booking = inventory.lock_booking(booking_id)
    if booking.user_id != current_user().id:
        abort(403)
    if (booking.status != "completed" or (booking.ends_at or booking.starts_at) > inventory.now()
            or not cafe.is_active or cafe.approval_status != "approved"):
        abort(403)
    rating = request.form.get("rating", type=int)
    body = request.form.get("body", "").strip()
    if rating not in range(1, 6) or len(body) > 2000:
        flash("Choose 1 to 5 stars and use up to 2,000 characters.", "warning")
        return redirect(url_for("bookings"))
    if db.session.scalar(db.select(Review.id).filter_by(booking_id=booking.id).with_for_update()):
        flash("You already reviewed this visit.", "warning")
        return redirect(url_for("bookings"))
    db.session.add(Review(booking_id=booking.id, user_id=booking.user_id, cafe_id=cafe.id,
                          rating=rating, body=body, status="pending"))
    notify_admins("review", "Verified visit review", f"Review for {cafe.name} awaits moderation.",
                  url_for("admin_moderation"))
    db.session.commit()
    flash("Thanks! Your verified visit review is awaiting moderation.", "success")
    return redirect(url_for("bookings"))


@app.post("/cafe/<int:cafe_id>/booking")
@login_required("student")
def create_booking(cafe_id):
    cafe = inventory.lock_cafe(cafe_id)
    if not cafe or not cafe.is_active or cafe.approval_status != "approved":
        abort(404)
    values = {"date": request.form.get("date", ""), "time": request.form.get("time", ""), "party_size": request.form.get("party_size", "2"), "note": request.form.get("note", "")}
    def invalid(message):
        return render_template("cafe_detail.html", cafe=cafe, today_iso=inventory.now().date().isoformat(),
                               form_values=values, booking_error=message)
    try:
        start = inventory.parse_wall_time(values["date"] + "T" + values["time"])
        booking_date, booking_time = start.date(), start.time()
        party_size = int(request.form.get("party_size", "2"))
    except (TypeError, ValueError):
        return invalid("Choose a valid booking date, time, and group size.")
    if start <= inventory.now() or not 1 <= party_size <= 20 or booking_date == date.max:
        return invalid("Choose a future date and time, and a group size from 1 to 20.")
    hours = opening_time_bounds(cafe.display_hours)
    if not inventory.fits_hours(cafe, start, hours) or inventory.blocked(cafe, start, lock=True):
        return invalid("Choose a visit within the cafe's bookable hours and outside closures.")
    duplicate = (Booking.query.filter_by(cafe_id=cafe.id, user_id=current_user().id,
                                         booking_date=booking_date, booking_time=booking_time)
                 .filter(Booking.status.in_(["pending", "confirmed"])).with_for_update().first())
    if duplicate:
        return invalid("You already have a pending or confirmed request for this date and time.")
    booking = Booking(cafe_id=cafe.id, user_id=current_user().id, booking_date=booking_date,
                      booking_time=booking_time, party_size=party_size,
                      note=request.form.get("note", "").strip()[:500])
    db.session.add(booking)
    if cafe.owner_id and cafe.claim_status == "claimed" and cafe.verification_status == "verified":
        notify_user(cafe.owner_id, "booking", "New booking request", f"A booking request was made for {cafe.name}.", url_for("owner_workspace", section="bookings", cafe_id=cafe.id))
    else:
        notify_admins("booking", "Booking request awaiting cafe ownership", f"A booking request for {cafe.name} is pending until the listing has a verified owner.", url_for("admin_cafes"))
    db.session.commit()
    flash("Your booking request has been sent.", "success")
    return redirect(url_for("bookings"))


def duplicate_visit(booking, start):
    return db.session.scalar(db.select(Booking.id).filter_by(
        cafe_id=booking.cafe_id, user_id=booking.user_id, booking_date=start.date(), booking_time=start.time()
    ).where(Booking.id != booking.id, Booking.status.in_(["pending", "confirmed"])).limit(1).with_for_update())


@app.post("/booking/<int:booking_id>/reschedule")
@login_required("student")
def reschedule_booking(booking_id):
    cafe, booking = inventory.lock_booking(booking_id)
    if booking.user_id != current_user().id:
        abort(403)
    if (booking.status != "confirmed" or booking.starts_at <= inventory.now()
            or booking.requested_start or not booking.table_number or not booking.duration_minutes
            or not cafe.is_active or cafe.approval_status != "approved" or not cafe.owner_id
            or cafe.verification_status != "verified" or cafe.claim_status != "claimed"):
        abort(409)
    try:
        day, clock = request.form.get("date", ""), request.form.get("time", "")
        if not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d", day+"T"+clock):
            raise ValueError
        start = datetime.fromisoformat(day+"T"+clock)
        if (start.date() == date.max or start <= inventory.now() or start == booking.starts_at
                or duplicate_visit(booking, start)
                or not inventory.fits_hours(cafe, start, opening_time_bounds(cafe.display_hours))
                or inventory.blocked(cafe, start, lock=True)):
            raise ValueError
    except ValueError:
        flash("Choose a different future visit within bookable hours. Your confirmation is unchanged.", "warning")
        return redirect(url_for("bookings"))
    booking.requested_start = start
    notify_user(cafe.owner_id, "booking", "Time change requested",
                f"{cafe.name} · Requested {start:%d %b %Y, %H:%M} IST",
                url_for("owner_workspace", section="bookings", cafe_id=cafe.id, tab="upcoming"))
    db.session.commit()
    flash("Time change requested. Your original table stays confirmed until approval.", "success")
    return redirect(url_for("bookings"))


@app.post("/owner/booking/<int:booking_id>/<action>")
@login_required("owner")
def owner_booking_action(booking_id, action):
    try:
        cafe, booking = inventory.lock_booking(booking_id)
        owns(cafe)
        moving = action in {"approve-time", "decline-time"}
        target = url_for("owner_workspace", section="bookings", cafe_id=cafe.id,
                         tab="upcoming" if moving else None)
        if booking.status == "pending" and action in {"confirm", "reject"}:
            if action == "confirm":
                inventory.allocate(cafe, booking, opening_time_bounds(cafe.display_hours))
            booking.owner_note = request.form.get("owner_note", "").strip()[:300] or None
            booking.status = "confirmed" if action == "confirm" else "rejected"
        elif booking.status == "confirmed" and moving and booking.requested_start:
            start = booking.requested_start
            if request.form.get("expected") != start.isoformat():
                abort(409)
            if action == "approve-time":
                if booking.starts_at <= inventory.now() or duplicate_visit(booking, start):
                    raise inventory.Unavailable("The original visit has started or the guest already has a request at that time.")
                inventory.allocate(cafe, booking, opening_time_bounds(cafe.display_hours), move_to=start)
                inventory.clear_reminder(booking)
            booking.requested_start = None
        elif booking.status == "confirmed" and action == "complete":
            if inventory.now() < (booking.ends_at or booking.starts_at):
                abort(400)
            inventory.release(booking)
            inventory.clear_reminder(booking)
            booking.requested_start = None
            booking.status = "completed"
        else:
            abort(400)
        title = {"approve-time": "Time change approved", "decline-time": "Time change declined"}.get(
            action, "Booking " + booking.status_label.lower())
        notify_user(booking.user_id, "booking", title,
                    f"{cafe.name} · {booking.status_label} · {booking.starts_at:%d %b %Y, %H:%M} IST",
                    url_for("bookings"))
        db.session.commit()
    except inventory.Unavailable as exc:
        db.session.rollback()
        flash(str(exc) + (" The original slot is still confirmed." if moving else ""), "warning")
    except DBAPIError as exc:
        db.session.rollback()
        if getattr(exc.orig, "errno", None) not in {1062, 1205, 1213}:
            raise
        flash("Inventory changed. Check the booking and try again.", "warning")
        return redirect(url_for("owner_workspace", section="bookings",
                                cafe_id=get_or_404(Booking, booking_id).cafe_id))
    else:
        flash(title + ".", "success")
    return redirect(target)


@app.post("/owner/review/<int:review_id>/respond")
@login_required("owner")
def owner_review_respond(review_id):
    review = get_or_404(Review, review_id)
    owns(review.cafe)
    if review.status != "approved":
        abort(403)
    response = request.form.get("owner_response", "").strip()
    if not response or len(response) > 2000:
        flash("Write a response of 1 to 2,000 characters.", "danger")
        return redirect(url_for("owner_workspace", section="bookings"))
    review.owner_response = response
    review.responded_at = utcnow()
    notify_user(review.user_id, "review", f"A cafe replied to your review", f"{review.cafe.name} replied to your review.", url_for("cafe_detail", cafe_id=review.cafe_id))
    db.session.commit()
    flash("Your response was added to the cafe review.", "success")
    return redirect(url_for("owner_workspace", section="reviews", cafe_id=review.cafe_id))


@app.post("/booking/<int:booking_id>/cancel")
@login_required("student")
def cancel_booking(booking_id):
    cafe, booking = inventory.lock_booking(booking_id)
    if booking.user_id != current_user().id:
        abort(403)
    if booking.status not in {"pending", "confirmed"} or booking.starts_at <= inventory.now():
        flash("This booking can no longer be cancelled here.", "warning")
        return redirect(url_for("bookings"))
    inventory.release(booking)
    inventory.clear_reminder(booking)
    booking.requested_start = None
    booking.status = "cancelled"
    notify_user(booking.user_id, "booking", "Booking cancelled",
                f"{cafe.name} · {booking.starts_at:%d %b %Y, %H:%M} IST", url_for("bookings"))
    if cafe.owner_id:
        notify_user(cafe.owner_id, "booking", "Booking cancelled",
                    f"A booking request for {cafe.name} was cancelled.",
                    url_for("owner_workspace", section="bookings", cafe_id=cafe.id, tab="past"))
    db.session.commit()
    flash("Your booking was cancelled.", "success")
    return redirect(url_for("bookings"))


@app.get("/notifications")
@login_required()
def notifications():
    return render_template("notifications.html", notifications=Notification.query.filter_by(user_id=current_user().id).order_by(Notification.created_at.desc()).all())


@app.post("/notifications/<int:notification_id>/read")
@login_required()
def notification_read(notification_id):
    notification = get_or_404(Notification, notification_id)
    if notification.user_id != current_user().id:
        abort(403)
    notification.read_at = utcnow()
    db.session.commit()
    return redirect(safe_next(request.form.get("next")) or url_for("notifications"))


@app.route("/cafe/<int:cafe_id>/claim", methods=["GET", "POST"])
def claim_cafe(cafe_id):
    cafe = Cafe.query.filter_by(id=cafe_id, is_active=True, approval_status="approved").first_or_404()
    if cafe.claim_status != "unclaimed" or cafe.owner_id is not None:
        flash("This cafe is not available to claim.", "info")
        return redirect(url_for("cafe_detail", cafe_id=cafe.id))
    user = current_user()
    if request.method == "POST":
        if not user:
            flash("Log in or create an owner account to submit a claim.", "warning")
            return redirect(url_for("login", next=url_for("claim_cafe", cafe_id=cafe.id)))
        if user.role != "owner":
            abort(403)
        if CafeClaim.query.filter(CafeClaim.cafe_id == cafe.id, CafeClaim.status.in_(["pending", "under_review", "info_required"])).first():
            flash("A claim is already being reviewed for this cafe.", "warning")
            return redirect(url_for("cafe_detail", cafe_id=cafe.id))
        details = request.form.get("verification_details", "").strip()
        if not 20 <= len(details) <= 4000:
            flash("Please use 20 to 4,000 characters to describe your ownership evidence.", "danger")
            return render_template("claim_cafe.html", cafe=cafe)
        evidence_text = request.form.get("evidence_url", "").strip()
        evidence_url = safe_external_url(evidence_text)
        if evidence_text and not evidence_url:
            flash("Evidence link must be a valid HTTP or HTTPS URL.", "danger")
            return render_template("claim_cafe.html", cafe=cafe)
        try:
            evidence_path = save_claim_evidence(request.files.get("evidence_file"))
        except ValueError as exc:
            flash(str(exc), "danger")
            return render_template("claim_cafe.html", cafe=cafe), 400
        if not evidence_url and not evidence_path:
            flash("Provide an evidence link or upload a supporting document for admin review.", "danger")
            return render_template("claim_cafe.html", cafe=cafe), 400
        claim = CafeClaim(cafe_id=cafe.id, active_cafe_id=cafe.id, claimant_id=user.id, verification_details=details,
                          evidence_url=evidence_url, evidence_path=evidence_path)
        try:
            db.session.add(claim)
            db.session.flush()
            listings.log(user, "submit_cafe_claim", "cafe_claim", claim.id, cafe_id=cafe.id)
            notify_admins("claim", "Ownership claim awaiting review", f"{user.username} submitted a claim for {cafe.name}.", url_for("admin_claims"))
            cafe.claim_status = "pending"
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            if evidence_path:
                try: os.remove(os.path.join(CLAIM_EVIDENCE_FOLDER, evidence_path))
                except OSError: pass
            flash("A claim is already pending. The admin team will review it.", "warning")
            return redirect(url_for("cafe_detail", cafe_id=cafe.id))
        flash("Your claim was submitted for admin verification.", "success")
        return redirect(url_for("cafe_detail", cafe_id=cafe.id))
    if not user:
        return render_template("claim_cafe.html", cafe=cafe)
    if user.role != "owner":
        return render_template("claim_cafe.html", cafe=cafe)
    return render_template("claim_cafe.html", cafe=cafe)


@app.post("/owner/claim/<int:claim_id>/followup")
@login_required("owner")
def owner_claim_followup(claim_id):
    claim = listings.lock(CafeClaim, claim_id)
    if claim.claimant_id != current_user().id:
        abort(403)
    if claim.status != "info_required":
        abort(409)
    details = request.form.get("verification_details", "").strip()
    if len(details) < 10 or len(details) > 2000:
        flash("Please provide the requested details (10 to 2,000 characters).", "danger")
        return redirect(url_for("owner_onboarding"))
    try:
        evidence_path = save_claim_evidence(request.files.get("evidence_file"))
    except ValueError as exc:
        flash(str(exc), "danger")
        return redirect(url_for("owner_onboarding"))
    old_evidence = claim.evidence_path
    if len(claim.verification_details) + len(details) > 15000:
        abort(400)
    claim.verification_details = f"{claim.verification_details}\n\nOwner follow-up: {details}"
    if evidence_path:
        claim.evidence_path = evidence_path
    listings.log(current_user(), "claim_followup", "cafe_claim", claim.id, cafe_id=claim.cafe_id)
    claim.status = "pending"
    claim.admin_note = None
    claim.reviewed_at = None
    claim.cafe.claim_status = "pending"
    notify_admins("claim", "Ownership claim updated", f"{current_user().username} added information for {claim.cafe.name}.", url_for("admin_dashboard"))
    db.session.commit()
    if evidence_path and old_evidence:
        try: os.remove(os.path.join(CLAIM_EVIDENCE_FOLDER, old_evidence))
        except OSError: pass
    flash("Additional details sent for admin review.", "success")
    return redirect(url_for("owner_onboarding"))


@app.route("/recommendations")
def recommendations():
    old = request.args
    def values(current, legacy=None):
        found = old.getlist(current)
        return found or (old.getlist(legacy) if legacy else [])
    params = {"q": old.get("q"), "city": old.get("city", old.get("location")),
        "category": values("category", "cuisine"), "vibe": values("vibe"),
        "facility": values("facility", "feature"), "price_range": old.get("price_range"),
        "max_cost": old.get("max_cost", old.get("budget")), "rating": old.get("rating"),
        "sort": old.get("sort", "match")}
    return redirect(url_for("cafes", **params))


@app.route("/compare")
def compare():
    ids = [int(x) for x in request.args.getlist("id") if x.isdigit()][:3]
    selected = visible_cafes().filter(Cafe.id.in_(ids)).all() if ids else []
    return render_template("compare.html", cafes=visible_cafes().order_by(Cafe.name).all(), selected=selected)


@app.route("/offers")
def offers():
    records = Offer.query.join(Cafe).filter(Cafe.approval_status == "approved", Cafe.is_active.is_(True),
                                             Offer.approval_status == "approved",
                                             or_(Offer.valid_until.is_(None), Offer.valid_until >= inventory.now().date()))\
                    .order_by(Offer.valid_until.asc()).all()
    return render_template("offers.html", offers=records)


@app.route("/events")
def events():
    records = Event.query.join(Cafe).filter(Cafe.approval_status == "approved", Cafe.is_active.is_(True),
                                             Event.approval_status == "approved",
                                             Event.event_date >= inventory.now().date())\
                    .order_by(Event.event_date.asc()).all()
    return render_template("events.html", events=records)


def saved_cafe_ids(user_id):
    query = (visible_cafes().join(Favourite, Favourite.cafe_id == Cafe.id)
             .filter(Favourite.user_id == user_id).with_entities(Cafe.id))
    return {cafe_id for cafe_id, in query}


@app.route("/favourites")
@login_required("student")
def favourites():
    user = current_user()
    return render_template("favourites.html", cafes=[f.cafe for f in user.favourites if f.cafe.approval_status == "approved" and f.cafe.is_active])


@app.post("/favourite/<int:cafe_id>")
@login_required("student")
def toggle_favourite(cafe_id):
    cafe = visible_cafes().filter_by(id=cafe_id).first_or_404()
    user = current_user()
    wants_json = request.accept_mimetypes.best == "application/json"
    desired = request.form.get("saved")
    if desired is not None and desired not in {"0", "1"}:
        abort(400)
    # Serialize this student's writes, including simultaneous requests from other tabs.
    db.session.get(User, user.id, with_for_update=True)
    fav = Favourite.query.filter_by(user_id=user.id, cafe_id=cafe.id).with_for_update().first()
    save = desired == "1" if desired is not None else fav is None
    if fav and not save:
        db.session.delete(fav)
    elif not fav and save:
        db.session.add(Favourite(user_id=user.id, cafe_id=cafe.id))
    db.session.commit()
    if wants_json:
        return jsonify(cafe_id=cafe_id, saved=save, count=len(saved_cafe_ids(user.id)))
    flash("Cafe saved to favorites." if save else "Removed from favorites.", "success")
    origin = request.host_url.rstrip("/")
    previous = request.referrer or ""
    target = safe_next(previous[len(origin):]) if previous.startswith(origin + "/") else None
    return redirect(target or url_for("cafes"))


@app.route("/login", methods=["GET", "POST"])
def login():
    return authenticate()


@app.route("/register", methods=["GET", "POST"])
def register():
    student_entry = request.args.get("entry") == "student" and request.args.get("role") != "owner"
    template = "student_register.html" if student_entry else "register.html"
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        email = request.form.get("email", "").lower().strip()
        password = request.form.get("password", "")
        confirm_password = request.form.get("confirm_password", "")
        role = request.form.get("role", "student")
        if role not in {"student", "owner"}:
            abort(400)
        if (not 1 <= len(username) <= 80 or not valid_email(email) or not password.strip()
                or not 12 <= len(password) <= 1024 or password != confirm_password):
            flash("Add a name and valid email, use a password with at least 12 characters, and confirm it correctly.", "danger")
        elif User.query.filter_by(email=email).first():
            flash("That email already has an account.", "warning")
        else:
            user = User(username=username, email=email, password_hash=generate_password_hash(password), role=role)
            db.session.add(user)
            try:
                db.session.flush()
                if role == "student":
                    db.session.add(StudentProfile(user_id=user.id, step=1, guided_onboarding=True))
                    db.session.commit()
                else:
                    start_session(user)
            except IntegrityError:
                db.session.rollback()
                flash("That email is already in use.", "warning")
                return render_template(template, student_entry=student_entry), 409
            if role == "student":
                flash("Account created. Log in to continue.", "success")
                return redirect(url_for("login", view="login", next=request.args.get("next")))
            flash("Your account is ready. Cafe submissions are reviewed by our team.", "success")
            return redirect(url_for("owner_onboarding"))
    return render_template(template, student_entry=student_entry)


@app.post("/logout")
def logout():
    revoke_current()
    db.session.commit()
    flash("You’re signed out.", "info")
    return redirect(url_for("home"))


@app.route("/profile", methods=["GET", "POST"])
@login_required()
def profile():
    user = current_user()
    if request.method == "POST":
        name = request.form.get("username", "").strip()
        if not 1 <= len(name) <= 80:
            return profile_page(user, name_error="Enter a display name of 1 to 80 characters."), 400
        user.username = name
        db.session.commit()
        flash("Profile updated.", "success")
    return profile_page(user)


def profile_page(user, name_error=None):
    if user.role != "student":
        return render_template("profile.html", user=user, name_error=name_error)
    return profiles.render_profile(user, cafe_filter_values, name_error=name_error)


@app.route("/profile/onboarding/<int:step>", methods=["GET", "POST"])
@login_required("student")
def student_onboarding(step):
    return profiles.question(current_user(), step, cafe_filter_values)


@app.post("/profile/preferences")
@login_required("student")
def student_preferences():
    return profiles.edit(current_user(), "preferences", cafe_filter_values)


@app.post("/profile/photo")
@login_required("student")
def student_upload_photo():
    return profiles.edit(current_user(), "upload", cafe_filter_values)


@app.post("/profile/photo/remove")
@login_required("student")
def student_remove_photo():
    return profiles.edit(current_user(), "remove", cafe_filter_values)


@app.get("/profile/photo/<filename>")
@login_required("student")
def student_photo(filename):
    return profiles.photo_response(current_user(), filename)


@app.errorhandler(413)
def request_too_large(error):
    if request.endpoint in {"student_upload_photo", "student_onboarding"}:
        flash("Choose a photo up to 2 MB and try again.", "danger")
        return redirect(url_for("profile") if request.endpoint == "student_upload_photo"
                        else url_for("student_onboarding", step=5), code=303)
    return error


@app.get("/bookings")
@login_required("student")
def bookings():
    rows = Booking.query.filter_by(user_id=current_user().id).order_by(Booking.booking_date, Booking.booking_time).all()
    stamp = inventory.now()
    upcoming, past = [], []
    for booking in rows:
        future = (booking.status in {"pending", "confirmed"} and (booking.ends_at or booking.starts_at) > stamp)
        (upcoming if future else past).append(booking)
    return render_template("bookings.html", upcoming_bookings=upcoming, past_bookings=past,
                           bookings=rows, today=stamp.date(), booking_now=stamp)


@app.route("/owner")
@app.route("/owner/dashboard")
@login_required("owner")
def owner_dashboard():
    cafes = Cafe.query.filter_by(owner_id=current_user().id).order_by(Cafe.name).all()
    manageable = [cafe for cafe in cafes if cafe.is_active and cafe.approval_status == "approved"
                  and cafe.claim_status == "claimed" and cafe.verification_status == "verified"]
    if not manageable:
        return redirect(url_for("owner_onboarding"))
    cafe_ids = [cafe.id for cafe in manageable]
    total_views = CafeView.query.filter(CafeView.cafe_id.in_(cafe_ids)).count()
    listed_ratings = [cafe.rating for cafe in manageable if cafe.rating is not None]
    average_rating = round(sum(listed_ratings) / len(listed_ratings), 1) if listed_ratings else None
    stamp = inventory.now()
    bookings = Booking.query.filter(Booking.cafe_id.in_(cafe_ids), Booking.status.in_(["pending", "confirmed"])).order_by(Booking.booking_date, Booking.booking_time).all() if cafe_ids else []
    bookings = [b for b in bookings if (b.ends_at or b.starts_at) > stamp]
    return render_template("owner_dashboard.html", cafes=manageable, total_views=total_views,
                           total_bookings=len(bookings), pending_booking_count=sum(b.status == "pending" for b in bookings),
                           todays_bookings=[b for b in bookings if b.booking_date == stamp.date()],
                           total_favourites=sum(len(cafe.favourites) for cafe in manageable),
                           average_rating=average_rating)


@app.get("/owner/onboarding")
@login_required("owner")
def owner_onboarding():
    user = current_user()
    search = request.args.get("q", "").strip()
    candidates = Cafe.query.filter_by(is_active=True, approval_status="approved", claim_status="unclaimed", owner_id=None)
    if search:
        candidates = candidates.filter(db.or_(Cafe.name.ilike(f"%{search}%"), Cafe.locality.ilike(f"%{search}%"), Cafe.address.ilike(f"%{search}%")))
    candidates = candidates.order_by(Cafe.name).limit(30).all()
    owned_submissions = Cafe.query.filter_by(owner_id=user.id).order_by(Cafe.created_at.desc()).all()
    claims = CafeClaim.query.filter_by(claimant_id=user.id).order_by(CafeClaim.created_at.desc()).all()
    has_managed_cafes = managed_cafes(user).first() is not None
    return render_template("owner_onboarding.html", candidates=candidates, owned_submissions=owned_submissions,
                           claims=claims, search=search, has_managed_cafes=has_managed_cafes)


@app.get("/owner/<section>")
@login_required("owner")
def owner_workspace(section):
    if section not in OWNER_SECTIONS:
        abort(404)
    user = current_user()
    cafes = Cafe.query.filter_by(owner_id=user.id).order_by(Cafe.name).all()
    manageable = [cafe for cafe in cafes if cafe.is_active and cafe.approval_status == "approved"
                  and cafe.claim_status == "claimed" and cafe.verification_status == "verified"]
    if not manageable:
        return redirect(url_for("owner_onboarding"))
    if section == "cafes":
        return render_template("owner_workspace.html", section=section, cafes=cafes, managed_cafes=manageable, cafe=None,
                               corrections={c.cafe_id: c for c in ListingChange.query.filter_by(owner_id=user.id).all()})
    selected_id = request.args.get("cafe_id", type=int)
    if "cafe_id" in request.args and (not selected_id or len(request.args.getlist("cafe_id")) != 1):
        abort(400)
    cafe = next((item for item in manageable if item.id == selected_id), None) if selected_id else manageable[0]
    if selected_id and cafe is None:
        abort(403)
    if section == "information":
        return render_template("owner_cafe_form.html", cafe=cafe, cafes=manageable, selected_cafe=cafe)
    context = {"section": section, "cafes": cafes, "managed_cafes": manageable, "cafe": cafe}
    if section == "booking-settings":
        context["booking_now"] = inventory.now()
    if section == "bookings":
        rows = Booking.query.filter_by(cafe_id=cafe.id).order_by(Booking.booking_date, Booking.booking_time).all()
        stamp = inventory.now()
        context["booking_now"] = stamp
        context["configured"] = bool(cafe.booking_minutes and any(t.active for t in cafe.booking_tables))
        tab = request.args.get("tab", "pending")
        if tab not in {"pending", "upcoming", "past"}:
            tab = "pending"
        groups = {"pending": [], "upcoming": [], "past": []}
        for booking in rows:
            if booking.status == "pending" and booking.starts_at > stamp:
                groups["pending"].append(booking)
            elif booking.status == "confirmed" and (booking.ends_at or booking.starts_at) > stamp:
                groups["upcoming"].append(booking)
            else:
                groups["past"].append(booking)
        context["bookings"] = groups[tab]
        context["today"] = stamp.date()
        context["booking_tab"] = tab
    elif section == "reviews":
        context["reviews"] = Review.query.filter_by(cafe_id=cafe.id, status="approved").order_by(Review.created_at.desc()).all()
    elif section == "analytics":
        today = date.today()
        views = CafeView.query.filter_by(cafe_id=cafe.id).all()
        booking_rows = Booking.query.filter(Booking.cafe_id == cafe.id, Booking.created_at >= datetime.combine(today - timedelta(days=6), datetime.min.time())).all()
        context["chart_labels"] = [(today - timedelta(days=offset)).strftime("%a") for offset in range(6, -1, -1)]
        context["chart_values"] = [sum(view.viewed_at.date() == today - timedelta(days=offset) for view in views) for offset in range(6, -1, -1)]
        context["chart_bookings"] = [sum(row.created_at.date() == today - timedelta(days=offset) for row in booking_rows) for offset in range(6, -1, -1)]
    return render_template("owner_workspace.html", **context)


@app.post("/owner/cafe/<int:cafe_id>/booking-settings")
@login_required("owner")
def save_booking_settings(cafe_id):
    user = current_user()
    cafe = inventory.lock_cafe(cafe_id)
    if not cafe:
        abort(404)
    owns(cafe)
    try:
        booking_settings.update(cafe, request.form, user)
        db.session.commit()
    except ValueError as exc:
        db.session.rollback()
        errors = getattr(exc, "fields", {})
        if not errors:
            flash(str(exc), "warning")
        conflicts = Booking.query.filter(Booking.id.in_(getattr(exc, "ids", [])),
                                         Booking.cafe_id == cafe_id).all()
        return render_template("owner_workspace.html", section="booking-settings", cafe=cafe,
                               managed_cafes=managed_cafes(user).all(), booking_now=inventory.now(),
                               conflicts=conflicts, field_errors=errors), 409 if conflicts else 400
    flash("Booking settings saved.", "success")
    return redirect(url_for("owner_workspace", section="booking-settings", cafe_id=cafe_id))


@app.route("/owner/cafe/new", methods=["GET", "POST"])
@login_required("owner")
def owner_new_cafe():
    if request.method == "POST":
        validate_cafe_form_csrf()
        try:
            values = cafe_form_values()
        except ValueError as exc:
            flash(str(exc), "danger")
            return render_template("owner_cafe_form.html", cafe=None), 400
        missing = [label for field, label in (("address", "full address"), ("contact", "contact number"),
                                                ("description", "description"), ("cuisine", "cafe category"))
                   if not values.get(field)]
        if missing:
            flash("Please provide the cafe's " + ", ".join(missing) + " before submitting.", "danger")
            return render_template("owner_cafe_form.html", cafe=None), 400
        existing = cafe_duplicate(values["name"], values["address"], values["locality"])
        if existing:
            if existing.is_active and existing.approval_status == "approved" and existing.claim_status == "unclaimed":
                flash("This cafe is already listed. Submit an ownership claim for the existing listing.", "info")
                return redirect(url_for("claim_cafe", cafe_id=existing.id))
            flash("A matching listing is already awaiting source validation or claim review.", "warning")
            return redirect(url_for("owner_onboarding"))
        verification_details = request.form.get("claim_verification_details", "").strip()
        if len(verification_details) < 20 or len(verification_details) > 4000:
            flash("Explain how you can verify your association with this cafe (20–4,000 characters).", "danger")
            return render_template("owner_cafe_form.html", cafe=None), 400
        evidence_text = request.form.get("claim_evidence_url", "").strip()
        evidence_url = safe_external_url(evidence_text)
        if evidence_text and not evidence_url:
            flash("Evidence link must be a valid HTTP or HTTPS URL.", "danger")
            return render_template("owner_cafe_form.html", cafe=None), 400
        try:
            evidence_path = save_claim_evidence(request.files.get("claim_evidence_file"))
        except ValueError as exc:
            flash(str(exc), "danger")
            return render_template("owner_cafe_form.html", cafe=None), 400
        if not evidence_url and not evidence_path:
            flash("Provide an evidence link or upload a supporting document for admin review.", "danger")
            return render_template("owner_cafe_form.html", cafe=None), 400
        cafe = Cafe(**values, owner_id=None, approval_status="pending", claim_status="pending",
                    verification_status="unverified", info_source="owner_submission", is_active=True)
        try:
            db.session.add(cafe)
            db.session.flush()
            claim = CafeClaim(cafe_id=cafe.id, active_cafe_id=cafe.id,
                              claimant_id=current_user().id, verification_details=verification_details,
                              evidence_url=evidence_url, evidence_path=evidence_path)
            db.session.add(claim)
            db.session.flush()
            notify_admins("claim", "Ownership claim awaiting review",
                          f"{current_user().username} submitted a new cafe listing and ownership claim for {cafe.name}.",
                          url_for("admin_dashboard"))
            db.session.add(ActivityLog(actor_id=current_user().id, action="submit_new_cafe_claim",
                                       entity_type="cafe_claim", entity_id=claim.id, details={"cafe_id": cafe.id}))
            db.session.commit()
        except Exception:
            db.session.rollback()
            if evidence_path:
                try: os.remove(os.path.join(CLAIM_EVIDENCE_FOLDER, evidence_path))
                except OSError: pass
            raise
        flash("Your cafe and ownership claim were submitted. An admin will review the listing and your ownership evidence before publication.", "success")
        session.pop("cafe_form_csrf", None)
        return redirect(url_for("owner_onboarding"))
    return render_template("owner_cafe_form.html", cafe=None)

@app.route("/owner/cafe/<int:cafe_id>/edit", methods=["GET", "POST"])
@login_required("owner")
def owner_edit_cafe(cafe_id):
    cafe = listings.lock(Cafe, cafe_id) if request.method == "POST" else get_or_404(Cafe, cafe_id)
    owns(cafe)
    if request.method == "POST":
        validate_cafe_form_csrf()
        try:
            values = cafe_form_values(cafe)
            before, proposed = listings.changes(cafe, values)
            if proposed and ListingChange.query.filter_by(cafe_id=cafe.id).first():
                raise ValueError("A correction is already in review. Check My cafes for updates.")
            if proposed and cafe_duplicate(values["name"], values["address"], values["locality"], cafe.id):
                raise ValueError("A cafe with this name and location already exists.")
            count = listings.stage_images(cafe, current_user())
            if proposed:
                correction = ListingChange(cafe_id=cafe.id, owner_id=current_user().id,
                                           before=before, proposed=proposed)
                db.session.add(correction)
                db.session.flush()
                listings.log(current_user(), "submit_correction", "cafe", cafe.id,
                             correction_id=correction.id, fields=list(proposed))
                notify_admins("listing", "Cafe correction", cafe.name, url_for("admin_cafes"))
            if count:
                notify_admins("photo", "New cafe photos", cafe.name, url_for("admin_photos"))
            db.session.commit()
        except ValueError as exc:
            db.session.rollback()
            flash(str(exc), "danger")
            return render_template("owner_cafe_form.html", cafe=cafe), 400
        flash("Submitted for admin review." if proposed or count else "No changes to submit.", "info")
        session.pop("cafe_form_csrf", None)
        return redirect(url_for("owner_workspace", section="cafes"))
    return render_template("owner_cafe_form.html", cafe=cafe)


@app.post("/owner/cafe/<int:cafe_id>/menu")
@login_required("owner")
def owner_menu(cafe_id):
    cafe = get_or_404(Cafe, cafe_id); owns(cafe)
    category_name = request.form.get("category", "Menu").strip()
    if not 1 <= len(category_name) <= 100:
        abort(400)
    category = MenuCategory.query.filter_by(cafe_id=cafe.id, category_name=category_name).first()
    if not category: category = MenuCategory(cafe_id=cafe.id, category_name=category_name); db.session.add(category); db.session.flush()
    item_name = request.form.get("item", "").strip()
    price = request.form.get("price", type=int)
    if not 1 <= len(item_name) <= 120 or price is None or not 0 <= price <= 2147483647:
        abort(400)
    db.session.add(MenuItem(category_id=category.id, item_name=item_name, price=price)); db.session.commit()
    flash("Menu item added.", "success"); return redirect(url_for("owner_workspace", section="menu", cafe_id=cafe.id))


@app.post("/owner/menu/<int:item_id>/edit")
@login_required("owner")
def owner_edit_menu_item(item_id):
    item = get_or_404(MenuItem, item_id)
    owns(item.category.cafe)
    name = request.form.get("item_name", "").strip()
    price = request.form.get("price", type=int)
    if not 1 <= len(name) <= 120 or price is None or not 0 <= price <= 2147483647:
        flash("Menu item needs a name and a non-negative price.", "danger")
    else:
        item.item_name, item.price = name, price
        db.session.commit()
        flash("Menu item updated.", "success")
    return redirect(url_for("owner_workspace", section="menu", cafe_id=item.category.cafe_id))


@app.post("/owner/menu/<int:item_id>/delete")
@login_required("owner")
def owner_delete_menu_item(item_id):
    item = get_or_404(MenuItem, item_id)
    owns(item.category.cafe)
    category = item.category
    db.session.delete(item)
    db.session.flush()
    if not category.items:
        db.session.delete(category)
    db.session.commit()
    flash("Menu item removed.", "info")
    return redirect(url_for("owner_workspace", section="menu", cafe_id=category.cafe_id))


@app.post("/owner/photo/<int:photo_id>/delete")
@login_required("owner")
def owner_delete_photo(photo_id):
    photo = get_or_404(CafePhoto, photo_id)
    owns(photo.cafe)
    cafe_id = photo.cafe_id
    if photo.is_main:
        replacement = next((candidate for candidate in photo.cafe.photos if candidate.id != photo.id), None)
        if replacement:
            replacement.is_main = True
    listings.log(current_user(), "remove_photo", "photo", photo.id, cafe_id=cafe_id)
    db.session.delete(photo)
    db.session.commit()
    flash("Photo removed from the cafe listing.", "info")
    return redirect(url_for("owner_workspace", section="photos", cafe_id=cafe_id))


@app.post("/owner/cafe/<int:cafe_id>/menu/import")
@login_required("owner")
def owner_menu_import(cafe_id):
    cafe = get_or_404(Cafe, cafe_id)
    owns(cafe)
    upload = request.files.get("menu_file")
    if not upload or not upload.filename:
        flash("Choose a menu image or PDF first.", "warning")
        return redirect(url_for("owner_workspace", section="menu", cafe_id=cafe.id))
    extension = upload.filename.rsplit(".", 1)[-1].lower() if "." in upload.filename else ""
    if extension not in {"png", "jpg", "jpeg", "pdf"}:
        flash("Menu uploads must be JPG, PNG, or PDF.", "danger")
        return redirect(url_for("owner_workspace", section="menu", cafe_id=cafe.id))
    data = upload.read()
    if not data or len(data) > 8 * 1024 * 1024:
        flash("The menu file must be smaller than 8 MB.", "danger")
        return redirect(url_for("owner_workspace", section="menu", cafe_id=cafe.id))
    try:
        from menu_ocr import extract_text, parse_menu_lines
        extracted, lines = extract_text(data, extension)
    except (RuntimeError, ValueError) as exc:
        flash(str(exc), "danger")
        return redirect(url_for("owner_workspace", section="menu", cafe_id=cafe.id))
    filename = secure_filename(upload.filename)[:255] or f"menu.{extension}"
    draft = MenuImport(cafe_id=cafe.id, owner_id=current_user().id, source_filename=filename,
                       status="review", extracted_text=extracted or None)
    db.session.add(draft)
    db.session.flush()
    candidates = parse_menu_lines(lines)
    for candidate in candidates:
        candidate["menu_import_id"] = draft.id
        db.session.add(MenuImportItem(**candidate))
    db.session.commit()
    if not extracted:
        flash("No text was detected. You can create menu items manually.", "warning")
    else:
        flash(f"OCR draft created with {len(candidates)} price lines. Confirm every item and price before publishing.", "success")
    return redirect(url_for("owner_menu_import_review", import_id=draft.id))


@app.get("/owner/menu-import/<int:import_id>")
@login_required("owner")
def owner_menu_import_review(import_id):
    draft = get_or_404(MenuImport, import_id)
    owns_draft(draft)
    return render_template("menu_import_review.html", draft=draft)


@app.post("/owner/menu-import-item/<int:item_id>/save")
@login_required("owner")
def owner_menu_import_item_save(item_id):
    item = get_or_404(MenuImportItem, item_id)
    draft = item.menu_import
    owns_draft(draft)
    if draft.status != "review":
        abort(409)
    name = request.form.get("item_name", "").strip()
    category = request.form.get("category_name", "").strip() or "Uncategorized"
    price = request.form.get("price", type=int)
    if not name or len(name) > 120 or price is None or price < 0:
        flash("Enter an item name and non-negative price to keep this draft row.", "danger")
        return redirect(url_for("owner_menu_import_review", import_id=draft.id))
    item.item_name, item.category_name, item.price = name, category[:100], price
    item.needs_review = False
    db.session.commit()
    flash("OCR row saved. Review the remaining rows before publishing.", "success")
    return redirect(url_for("owner_menu_import_review", import_id=draft.id))


@app.post("/owner/menu-import-item/<int:item_id>/delete")
@login_required("owner")
def owner_menu_import_item_delete(item_id):
    item = get_or_404(MenuImportItem, item_id)
    owns_draft(item.menu_import)
    if item.menu_import.status != "review":
        abort(409)
    import_id = item.menu_import_id
    db.session.delete(item)
    db.session.commit()
    flash("OCR row removed from this draft.", "info")
    return redirect(url_for("owner_menu_import_review", import_id=import_id))


@app.post("/owner/menu-import/<int:import_id>/publish")
@login_required("owner")
def owner_menu_import_publish(import_id):
    draft = get_or_404(MenuImport, import_id)
    owns_draft(draft)
    if draft.status != "review" or not draft.items:
        flash("This draft has no menu rows to publish.", "warning")
        return redirect(url_for("owner_menu_import_review", import_id=draft.id))
    unresolved = [item for item in draft.items if item.needs_review or not item.item_name or item.price is None]
    if unresolved:
        flash("Save or remove each low-confidence or incomplete row before publishing.", "danger")
        return redirect(url_for("owner_menu_import_review", import_id=draft.id))
    categories = {}
    for candidate in draft.items:
        category_name = candidate.category_name or "Uncategorized"
        category = categories.get(category_name)
        if category is None:
            category = MenuCategory(cafe_id=draft.cafe_id, category_name=category_name)
            db.session.add(category)
            db.session.flush()
            categories[category_name] = category
        db.session.add(MenuItem(category_id=category.id, item_name=candidate.item_name, price=candidate.price))
    draft.status = "published"
    draft.published_at = utcnow()
    db.session.commit()
    flash("Reviewed menu items are now published.", "success")
    return redirect(url_for("owner_workspace", section="menu", cafe_id=draft.cafe_id))


@app.post("/owner/cafe/<int:cafe_id>/offer")
@login_required("owner")
def owner_offer(cafe_id):
    cafe = get_or_404(Cafe, cafe_id); owns(cafe)
    title = request.form.get("title", "").strip()
    if not 1 <= len(title) <= 140 or len(request.form.get("discount", "")) > 180 or len(request.form.get("description", "")) > 1500:
        abort(400)
    valid_until_text = request.form.get("valid_until", "").strip()
    try:
        valid_until = date.fromisoformat(valid_until_text) if valid_until_text else None
        if not current_or_undated(valid_until):
            raise ValueError
    except ValueError:
        flash("Choose today or a later date, or leave the date blank.", "danger")
        return redirect(url_for("owner_workspace", section="offers", cafe_id=cafe.id))
    db.session.add(Offer(cafe_id=cafe.id, title=title, description=request.form.get("description", ""), discount_details=request.form.get("discount", ""), valid_until=valid_until, approval_status="pending"))
    notify_admins("moderation", "Offer awaiting moderation", f"An offer for {cafe.name} is awaiting review.", url_for("admin_dashboard"))
    db.session.commit()
    flash("Offer submitted for admin review.", "success"); return redirect(url_for("owner_workspace", section="offers", cafe_id=cafe.id))


@app.post("/owner/cafe/<int:cafe_id>/event")
@login_required("owner")
def owner_event(cafe_id):
    cafe = get_or_404(Cafe, cafe_id); owns(cafe)
    date_text = request.form.get("date")
    title = request.form.get("title", "").strip()
    try:
        event_date = date.fromisoformat(date_text) if date_text else None
        if not event_date or not current_or_undated(event_date):
            raise ValueError
    except ValueError:
        flash("Choose today or a later date for this event.", "danger")
        return redirect(url_for("owner_workspace", section="events", cafe_id=cafe.id))
    if not 1 <= len(title) <= 140 or len(request.form.get("description", "")) > 1500:
        abort(400)
    db.session.add(Event(cafe_id=cafe.id, title=title, description=request.form.get("description", ""), event_date=event_date, approval_status="pending"))
    notify_admins("moderation", "Event awaiting moderation", f"An event for {cafe.name} is awaiting review.", url_for("admin_dashboard"))
    db.session.commit()
    flash("Event submitted for admin review.", "success"); return redirect(url_for("owner_workspace", section="events", cafe_id=cafe.id))


@app.post("/owner/<kind>/<int:item_id>/delete")
@login_required("owner")
def owner_delete_item(kind, item_id):
    model = Offer if kind == "offer" else Event if kind == "event" else None
    if not model: abort(404)
    item = get_or_404(model, item_id); owns(item.cafe); cafe_id = item.cafe_id
    listings.log(current_user(), "remove_" + kind, kind, item.id, cafe_id=cafe_id)
    db.session.delete(item); db.session.commit(); flash("Removed.", "info")
    return redirect(url_for("owner_workspace", section=kind + "s", cafe_id=cafe_id))


@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    return authenticate(admin_only=True)


@app.cli.command("create-admin")
@click.option("--email", prompt="Admin email")
@click.option("--name", prompt="Admin display name")
def create_admin_command(email, name):
    """Use a private local prompt or send a production setup link."""
    email, name = email.strip().lower(), name.strip()
    if not valid_email(email) or not 1 <= len(name) <= 80:
        raise click.ClickException("Provide a valid email and a name of 1 to 80 characters.")
    if User.query.filter_by(email=email).first():
        raise click.ClickException("That email is already in use.")
    production = runtime_environment == "production"
    if production and email.endswith(".test"):
        raise click.ClickException("Test accounts are local only.")
    if production:
        password_hash = generate_password_hash(secrets.token_urlsafe(48))
    else:
        password = getpass.getpass("Admin password (12+ characters): ")
        if not 12 <= len(password) <= 1024 or not password.strip():
            raise click.ClickException("Use a password of 12 to 1,024 characters.")
        password_hash = generate_password_hash(password)
    admin = User(username=name, email=email, password_hash=password_hash, role="admin")
    db.session.add(admin)
    if production:
        issue_link(admin, setup=True)
        click.echo("Administrator created. Setup email queued.")
    else:
        db.session.commit()
        click.echo("Administrator account created.")


@app.get("/admin/dashboard")
@app.get("/admin")
@login_required("admin")
def admin_dashboard():
    pending_claim_count = CafeClaim.query.filter(CafeClaim.status.in_(["pending", "under_review", "info_required"])).count()
    return render_template("admin_dashboard.html",
                           correction_count=ListingChange.query.count(),
                           photo_count=CafePhoto.query.filter_by(is_approved=False).count()
                           + CafePhotoCandidate.query.filter_by(status="pending").count(),
                           account_count=User.query.count(),
                           cafe_count=Cafe.query.count(),
                           active_cafe_count=visible_cafes().count(),
                           claim_count=pending_claim_count,
                           pending_claim_count=pending_claim_count,
                           approved_claim_count=CafeClaim.query.filter_by(status="approved").count(),
                           rejected_claim_count=CafeClaim.query.filter_by(status="rejected").count(),
                           moderation_count=Review.query.filter_by(status="pending").count()
                           + Offer.query.filter_by(approval_status="pending").count()
                           + Event.query.filter_by(approval_status="pending").count(),
                           contact_count=ContactMessage.query.filter_by(status="open").count(),
                           latest_contact=ContactMessage.query.filter_by(status="open").order_by(ContactMessage.created_at.desc()).first())


@app.get("/admin/cafes")
@login_required("admin")
def admin_cafes():
    return render_template("admin_workspace.html", section="cafes", cafes=Cafe.query.order_by(Cafe.created_at.desc()).all(),
                           corrections=ListingChange.query.order_by(ListingChange.id).all())


@app.post("/admin/correction/<int:change_id>/<action>")
@login_required("admin")
def admin_correction(change_id, action):
    if action not in {"approve", "reject"}:
        abort(404)
    pending = get_or_404(ListingChange, change_id)
    cafe = listings.lock(Cafe, pending.cafe_id)
    change = listings.lock(ListingChange, change_id)
    note = request.form.get("admin_note", "").strip()
    if len(note) > 1000:
        abort(400)
    if action == "approve":
        if (cafe.owner_id != change.owner_id or not cafe.is_active or cafe.approval_status != "approved"
                or cafe.claim_status != "claimed" or cafe.verification_status != "verified"
                or change.owner.role != "owner"):
            flash("The cafe is hidden or ownership changed. Check the listing before approval.", "warning")
            return redirect(url_for("admin_cafes"))
        conflicts = [key for key, old in change.before.items() if
                     (cafe.display_hours if key == "opening_hours" else
                      cafe.display_price_range if key == "price_range" else getattr(cafe, key)) != old]
        if conflicts:
            flash("The listing changed during review. Reject the outdated request and ask for a new correction.", "warning")
            return redirect(url_for("admin_cafes"))
        new = change.proposed
        if cafe_duplicate(new.get("name", cafe.name), new.get("address", cafe.address),
                          new.get("locality", cafe.locality), cafe.id):
            flash("This correction would duplicate another listing. Review the name and address.", "warning")
            return redirect(url_for("admin_cafes"))
        try:
            booking_settings.protect_published_hours(cafe, new, opening_time_bounds)
        except ValueError as exc:
            flash(str(exc), "warning")
            return redirect(url_for("admin_cafes"))
        listings.apply_fields(cafe, new)
    listings.log(current_user(), action + "_correction", "cafe", cafe.id, correction_id=change.id,
                 owner_id=change.owner_id, before=change.before, proposed=change.proposed, note=note)
    result = "approved" if action == "approve" else "rejected"
    notify_user(change.owner_id, "listing", f"Correction {result}", f"{cafe.name}. {note}",
                url_for("owner_workspace", section="cafes"))
    db.session.delete(change)
    db.session.commit()
    flash(f"Correction {result}.", "success")
    return redirect(url_for("admin_cafes"))


@app.get("/cafe-photo/<filename>")
def listing_image(filename):
    photo = CafePhoto.query.filter_by(image_url="/cafe-photo/" + filename).first_or_404()
    image = db.session.get(ListingImage, photo.id)
    if not image:
        abort(404)
    cafe = photo.cafe
    if not (photo.is_approved and cafe.is_active and cafe.approval_status == "approved"):
        user = current_user()
        if not user or (user.role != "admin" and not (
                user.role == "owner" and image.owner_id == user.id and managed_cafes(user).filter_by(id=cafe.id).first())):
            abort(404)
    return Response(image.data, mimetype="image/jpeg", headers={"X-Content-Type-Options": "nosniff"})


@app.post("/admin/photo/<int:photo_id>/<action>")
@login_required("admin")
def admin_gallery_photo(photo_id, action):
    if action not in {"approve", "reject"}:
        abort(404)
    photo = get_or_404(CafePhoto, photo_id)
    cafe = listings.lock(Cafe, photo.cafe_id)
    photo = listings.lock(CafePhoto, photo_id)
    if photo.is_approved:
        abort(409)
    image = db.session.get(ListingImage, photo.id)
    if action == "approve":
        if image and (not image.owner_id or image.owner_id != cafe.owner_id or not cafe.is_active
                      or cafe.verification_status != "verified" or cafe.claim_status != "claimed"):
            abort(409)
        if (image and image.cover) or not cafe.approved_photos:
            for existing in cafe.photos:
                existing.is_main = existing.id == photo.id
        photo.is_approved = True
    else:
        db.session.delete(photo)
    listings.log(current_user(), action + "_photo", "photo", photo.id, cafe_id=cafe.id)
    if cafe.owner_id:
        result = "approved" if action == "approve" else "rejected"
        notify_user(cafe.owner_id, "photo", f"Photo {result}", cafe.name,
                    url_for("owner_workspace", section="photos", cafe_id=cafe.id))
    db.session.commit()
    flash("Photo approved." if action == "approve" else "Photo rejected.", "success")
    return redirect(url_for("admin_photos"))




@app.get("/admin/photos")
@login_required("admin")
def admin_photos():
    candidates = (CafePhotoCandidate.query.filter_by(status="pending")
                  .order_by(CafePhotoCandidate.created_at.asc()).all())
    review_photos = CafePhoto.query.filter_by(is_approved=False).order_by(CafePhoto.cafe_id, CafePhoto.id).all()
    return render_template("admin_photo_review.html", candidates=candidates, review_photos=review_photos)


@app.post("/admin/photo-candidate/<int:candidate_id>/<action>")
@login_required("admin")
def admin_photo_candidate_action(candidate_id, action):
    if action not in {"approve", "reject"}:
        abort(404)
    candidate = listings.lock(CafePhotoCandidate, candidate_id)
    if candidate.status != "pending":
        flash("This photograph candidate has already been reviewed.", "info")
        return redirect(url_for("admin_photos"))
    if action == "reject":
        candidate.status = "rejected"
    else:
        image_url = request.form.get("image_url", "").strip()
        source_url = request.form.get("source_url", "").strip()
        licence_name = request.form.get("licence_name", "").strip()
        licence_url = request.form.get("licence_url", "").strip()
        creator = request.form.get("creator", "").strip()
        attribution = request.form.get("attribution", "").strip()
        if (request.form.get("confirm_match") != "yes" or request.form.get("confirm_licence") != "yes"
                or not image_url.startswith("https://") or not safe_external_url(image_url)
                or not source_url.startswith("https://") or not safe_external_url(source_url)
                or not licence_name or not licence_url.startswith("https://")
                or not safe_external_url(licence_url)):
            flash("Confirm the cafe match and licence, then provide valid HTTPS image, source, and licence URLs.", "danger")
            return redirect(url_for("admin_photos"))
        if any(len(value) > limit for value, limit in ((image_url, 500), (source_url, 500),
                                                       (licence_name, 120), (licence_url, 500),
                                                       (creator, 255), (attribution, 500))):
            flash("One or more photograph details are too long.", "danger")
            return redirect(url_for("admin_photos"))
        candidate.image_url = image_url
        candidate.source_url = source_url
        candidate.licence_name = licence_name
        candidate.licence_url = licence_url
        candidate.creator = creator or None
        candidate.attribution = attribution or None
        is_primary = request.form.get("is_primary") == "yes"
        if is_primary:
            CafePhoto.query.filter_by(cafe_id=candidate.cafe_id, is_main=True).update({"is_main": False})
        photo = CafePhoto.query.filter_by(cafe_id=candidate.cafe_id, image_url=image_url).first()
        if photo is None:
            photo = CafePhoto(cafe_id=candidate.cafe_id, image_url=image_url)
            db.session.add(photo)
        photo.source_url = source_url
        photo.image_title = candidate.image_title
        photo.creator = creator or None
        photo.licence_name = licence_name
        photo.licence_url = licence_url
        photo.attribution = attribution or None
        photo.is_approved = True
        photo.is_main = is_primary
        candidate.status = "approved"
    candidate.reviewed_by_id = current_user().id
    candidate.reviewed_at = utcnow()
    db.session.add(ActivityLog(actor_id=current_user().id, action=f"{action}_cafe_photo_candidate",
                               entity_type="cafe_photo_candidate", entity_id=candidate.id,
                               details={"cafe_id": candidate.cafe_id}))
    db.session.commit()
    flash("Photograph candidate reviewed.", "success")
    return redirect(url_for("admin_photos"))


@app.get("/admin/claims")
@login_required("admin")
def admin_claims():
    claims = CafeClaim.query.order_by(CafeClaim.created_at.desc()).all()
    return render_template("admin_workspace.html", section="claims",
                           pending_claims=[claim for claim in claims if claim.status in {"pending", "under_review", "info_required"}],
                           approved_claims=[claim for claim in claims if claim.status == "approved"],
                           rejected_claims=[claim for claim in claims if claim.status == "rejected"])


@app.get("/admin/moderation")
@login_required("admin")
def admin_moderation():
    return render_template("admin_workspace.html", section="moderation",
                           pending_reviews=Review.query.filter_by(status="pending").order_by(Review.created_at.asc()).all(),
                           pending_offers=Offer.query.filter_by(approval_status="pending").order_by(Offer.id).all(),
                           pending_events=Event.query.filter_by(approval_status="pending").order_by(Event.id).all())


@app.get("/admin/activity")
@login_required("admin")
def admin_activity():
    return render_template("admin_workspace.html", section="activity", recent_activity=ActivityLog.query.order_by(ActivityLog.created_at.desc(), ActivityLog.id.desc()).limit(100).all())


@app.get("/admin/contacts")
@login_required("admin")
def admin_contacts():
    return render_template("admin_workspace.html", section="contacts", contact_messages=ContactMessage.query.filter_by(status="open").order_by(ContactMessage.created_at.asc()).all())


@app.get("/admin/accounts")
@login_required("admin")
def admin_accounts():
    return render_template("admin_workspace.html", section="accounts", users=User.query.order_by(User.created_at.desc()).all())


@app.get("/admin/claim/<int:claim_id>/evidence")
@login_required("admin")
def admin_claim_evidence(claim_id):
    claim = get_or_404(CafeClaim, claim_id)
    if not claim.evidence_path:
        abort(404)
    from flask import send_from_directory
    extension = os.path.splitext(claim.evidence_path)[1].lower()
    response = send_from_directory(CLAIM_EVIDENCE_FOLDER, claim.evidence_path, as_attachment=True,
                                   download_name=f"cafe-claim-{claim.id}{extension}")
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@app.post("/admin/contact/<int:message_id>/resolve")
@login_required("admin")
def admin_contact_resolve(message_id):
    message = get_or_404(ContactMessage, message_id)
    message.status = "resolved"
    message.resolved_at = utcnow()
    db.session.add(ActivityLog(actor_id=current_user().id, action="resolve_contact_message", entity_type="contact_message", entity_id=message.id))
    db.session.commit()
    flash("Contact message marked resolved.", "success")
    return redirect(url_for("admin_contacts"))


@app.post("/admin/moderate/<kind>/<int:record_id>/<action>")
@login_required("admin")
def admin_moderate(kind, record_id, action):
    model = {"review": Review, "offer": Offer, "event": Event}.get(kind)
    if model is None or action not in {"approve", "reject"}:
        abort(404)
    record = listings.lock(model, record_id)
    field = "status" if kind == "review" else "approval_status"
    if getattr(record, field) != "pending":
        flash("This item has already been reviewed.", "info")
        return redirect(url_for("admin_moderation"))
    setattr(record, field, "approved" if action == "approve" else "rejected")
    past_action = {"approve": "approved", "reject": "rejected"}[action]
    if kind == "review" and action == "approve" and (record.cafe.rating is None or record.cafe.rating_source == "Brewdar reviews"):
        approved_reviews = Review.query.filter_by(cafe_id=record.cafe_id, status="approved").all()
        record.cafe.rating = round(sum(review.rating for review in approved_reviews) / len(approved_reviews), 1)
        record.cafe.rating_source = "Brewdar reviews"
    if kind == "review":
        notify_user(record.user_id, "review", f"Review {past_action}", f"Your review for {record.cafe.name} was {past_action}.", url_for("cafe_detail", cafe_id=record.cafe_id))
    elif record.cafe.owner_id:
        notify_user(record.cafe.owner_id, kind, f"{kind.title()} {past_action}", f"Your {kind} for {record.cafe.name} was {past_action}.", url_for("owner_dashboard"))
    db.session.add(ActivityLog(actor_id=current_user().id, action=f"{action}_{kind}", entity_type=kind, entity_id=record.id,
                               details={"cafe_id": record.cafe_id}))
    db.session.commit()
    flash(f"{kind.title()} {past_action}.", "success")
    return redirect(url_for("admin_moderation"))


@app.route("/admin/cafe/new", methods=["GET", "POST"])
@app.route("/admin/cafe/<int:cafe_id>/edit", methods=["GET", "POST"])
@login_required("admin")
def admin_cafe_form(cafe_id=None):
    cafe = (listings.lock(Cafe, cafe_id) if request.method == "POST" else get_or_404(Cafe, cafe_id)) if cafe_id else None
    if request.method == "POST":
        validate_cafe_form_csrf()
        try:
            values = cafe_form_values(cafe)
            if cafe_duplicate(values["name"], values["address"], values["locality"], cafe_id):
                raise ValueError("A cafe with this name and location already exists.")
            if cafe:
                booking_settings.protect_published_hours(cafe, values, opening_time_bounds)
            for key, limit in (("info_source", 240), ("rating_source", 160), ("verification_source_url", 500)):
                if key in request.form:
                    value = request.form[key].strip()
                    if len(value) > limit or (key == "verification_source_url" and value and not safe_external_url(value)):
                        raise ValueError("Check the source text and verification link.")
                    values[key] = value or None
            if "verified_date" in request.form:
                raw = request.form["verified_date"].strip()
                if raw and (not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", raw)
                            or not date(1000, 1, 1) <= date.fromisoformat(raw) <= date.today()):
                    raise ValueError("Choose a valid source check date up to today.")
                values["verified_date"] = date.fromisoformat(raw) if raw else None
            image_url = request.form.get("image_url", "").strip()
            if image_url and not safe_external_url(image_url):
                raise ValueError("Image URL must be a valid HTTP or HTTPS URL.")
            rating = values.get("rating", cafe.rating if cafe else None)
            source = values.get("rating_source", cafe.rating_source if cafe else None)
            if source == "Brewdar reviews" or (cafe and cafe.rating_source == "Brewdar reviews"):
                if not cafe or source != cafe.rating_source or rating != cafe.rating:
                    raise ValueError("Brewdar ratings are calculated from approved reviews.")
            if rating is not None and not source and (not cafe or cafe.rating != rating or cafe.rating_source):
                raise ValueError("Provide a source for the rating.")
        except ValueError as exc:
            flash(str(exc), "danger")
            return render_template("admin_cafe_form.html", cafe=cafe), 400
        if cafe is None:
            cafe = Cafe(approval_status="approved", claim_status="unclaimed",
                        verification_status="unverified", is_active=True)
            values["info_source"] = values.get("info_source") or "admin_entry"
        before, updates = listings.changes(cafe, values)
        listings.apply_fields(cafe, updates)
        for key in ("info_source", "rating", "rating_source", "verification_source_url", "verified_date", "menu_info"):
            if key in values and values[key] != getattr(cafe, key):
                old = getattr(cafe, key)
                before[key] = old.isoformat() if isinstance(old, date) else old
                value = values[key]
                updates[key] = value.isoformat() if isinstance(value, date) else value
                setattr(cafe, key, value)
        db.session.add(cafe)
        db.session.flush()
        listings.log(current_user(), "correct_listing" if cafe_id else "create_listing",
                     "cafe", cafe.id, before=before, proposed=updates)
        try:
            commit_cafe_record(cafe, request.files.get("main_photo"), request.files.getlist("additional_photos"),
                               fallback_main_url=safe_external_url(image_url))
        except ValueError as exc:
            flash(str(exc), "danger")
            return render_template("admin_cafe_form.html", cafe=cafe), 400
        flash("Cafe record saved.", "success")
        session.pop("cafe_form_csrf", None)
        return redirect(url_for("admin_cafes"))
    return render_template("admin_cafe_form.html", cafe=cafe)


@app.post("/admin/cafe/<int:cafe_id>/<action>")
@login_required("admin")
def admin_cafe_action(cafe_id, action):
    cafe = get_or_404(Cafe, cafe_id)
    if action != "delete":
        abort(404)
    listings.log(current_user(), "delete_listing", "cafe", cafe.id, name=cafe.name)
    db.session.delete(cafe)
    db.session.commit(); flash("Listing updated.", "success"); return redirect(url_for("admin_cafes"))


@app.post("/admin/claim/<int:claim_id>/<action>")
@login_required("admin")
def admin_claim_action(claim_id, action):
    claim = listings.lock(CafeClaim, claim_id)
    if claim.status not in {"pending", "under_review", "info_required"}:
        flash("This claim has already been finalized.", "info")
        return redirect(url_for("admin_claims"))
    cafe = listings.lock(Cafe, claim.cafe_id)
    note = request.form.get("admin_note", "").strip()
    if len(note) > 1000:
        abort(400)
    if claim.active_cafe_id != cafe.id or cafe.owner_id is not None or cafe.claim_status != "pending":
        abort(409)
    if action in {"under_review", "info_required"}:
        if action == "info_required" and not note:
            flash("Add a short note explaining what information is needed.", "danger")
            return redirect(url_for("admin_claims"))
        claim.status = action
        claim.admin_note = note or claim.admin_note
        claim.reviewed_at = utcnow()
        label = "under review" if action == "under_review" else "needs more information"
        notify_user(claim.claimant_id, "claim", "Cafe claim update", f"Your ownership request for {cafe.name} is {label}.", url_for("owner_onboarding"))
        db.session.add(ActivityLog(actor_id=current_user().id, action=f"{action}_cafe_claim", entity_type="cafe_claim", entity_id=claim.id,
                                   details={"cafe_id": cafe.id, "claimant_id": claim.claimant_id, "note": note}))
        db.session.commit()
        flash("Claim status updated.", "success")
        return redirect(url_for("admin_claims"))
    if action == "approve":
        if not cafe.is_active or claim.claimant.role != "owner":
            flash("Cannot approve a hidden listing or a non-owner account.", "warning")
            return redirect(url_for("admin_claims"))
        if cafe.approval_status == "pending":
            if cafe_duplicate(cafe.name, cafe.address, cafe.locality, cafe.id):
                flash("A duplicate listing exists. Check the address before approval.", "warning")
                return redirect(url_for("admin_claims"))
            cafe.approval_status = "approved"
            if not cafe.verified_date:
                cafe.verified_date = date.today()
        elif cafe.approval_status != "approved":
            abort(409)
        claim.admin_note = note or None
        cafe.owner_id = claim.claimant_id
        cafe.claim_status = "claimed"
        cafe.verification_status = "verified"
        claim.status = "approved"
        claim.active_cafe_id = None
        for pending_booking in Booking.query.filter_by(cafe_id=cafe.id, status="pending").all():
            notify_user(claim.claimant_id, "booking", "Pending booking request", f"A booking request is waiting for your response at {cafe.name}.", url_for("owner_workspace", section="bookings", cafe_id=cafe.id))
    elif action == "reject":
        claim.status = "rejected"
        claim.active_cafe_id = None
        claim.admin_note = note or None
        if cafe.approval_status == "pending":
            cafe.approval_status = "rejected"
        cafe.claim_status = "unclaimed"
        cafe.verification_status = "unverified"
    else:
        abort(404)
    claim.reviewed_at = utcnow()
    claim_result = {"approve": "approved", "reject": "rejected"}[action]
    notify_user(claim.claimant_id, "claim", f"Cafe claim {claim_result}", f"Your ownership claim for {cafe.name} was {claim_result}.", url_for("owner_onboarding"))
    db.session.add(ActivityLog(actor_id=current_user().id, action=f"{action}_cafe_claim", entity_type="cafe_claim", entity_id=claim.id,
                               details={"cafe_id": cafe.id, "claimant_id": claim.claimant_id, "note": note}))
    db.session.commit()
    flash("Claim approved; cafe ownership verified." if action == "approve" else "Claim rejected; cafe remains unclaimed.", "success")
    return redirect(url_for("admin_claims"))


@app.post("/admin/cafe/<int:cafe_id>/active/<state>")
@login_required("admin")
def admin_cafe_active(cafe_id, state):
    if state not in {"activate", "deactivate"}:
        abort(404)
    cafe = listings.lock(Cafe, cafe_id)
    cafe.is_active = state == "activate"
    listings.log(current_user(), state + "_listing", "cafe", cafe.id, name=cafe.name)
    db.session.commit()
    flash("Cafe activated." if cafe.is_active else "Cafe deactivated.", "success")
    return redirect(url_for("admin_cafes"))


@app.get("/admin/cafes/sample.csv")
@login_required("admin")
def admin_csv_sample():
    headers = ["name", "address", "locality", "description", "contact", "opening_hours", "cuisine", "price_range", "avg_cost", "maps_url", "website_url", "instagram_url", "rating", "rating_source", "info_source", "image_url", "image_source_url", "menu", "menu_info", "verification_source_url", "verified_date"]
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(headers)
    return Response(output.getvalue(), mimetype="text/csv", headers={"Content-Disposition": "attachment; filename=brewdar_cafes_template.csv"})


def import_cafe_csv(file_obj):
    """Import verified café rows idempotently; preserve existing records on duplicates."""
    text_data = file_obj.read().decode("utf-8-sig")
    reader = csv.DictReader(io.StringIO(text_data))
    if not reader.fieldnames or "name" not in {h.strip().lower() for h in reader.fieldnames}:
        raise ValueError("CSV must include a name column.")
    headers = {h.strip().casefold() for h in reader.fieldnames}
    if headers.intersection({"overture_id", "overture_confidence", "merged_source_ids", "upstream_sources"}):
        raise ValueError("Overture candidates require the review-only import. Upload a verified cafe CSV here.")
    accepted, errors, seen = [], [], set()
    for line, raw in enumerate(reader, start=2):
        row = {(key or "").strip().lower(): (value or "").strip() for key, value in raw.items()}
        name = row.get("name", "")
        address, locality = row.get("address") or None, row.get("locality") or None
        if not name:
            errors.append(f"Row {line}: name is required.")
            continue
        duplicate_in_file = any(same_cafe_identity(name, address, locality, *previous) for previous in seen)
        if duplicate_in_file or cafe_duplicate(name, address, locality):
            errors.append(f"Row {line}: duplicate cafe skipped.")
            continue
        seen.add((name, address, locality))
        try:
            rating = float(row["rating"]) if row.get("rating") else None
            cost = int(row["avg_cost"]) if row.get("avg_cost") else None
            verified_date = date.fromisoformat(row["verified_date"]) if row.get("verified_date") else None
            if rating is not None and not 0 <= rating <= 5:
                raise ValueError("rating must be between 0 and 5")
            if cost is not None and cost < 0:
                raise ValueError("avg_cost cannot be negative")
            menu = json.loads(row["menu"]) if row.get("menu") else []
            if not isinstance(menu, list):
                raise ValueError("menu must be a JSON array")
            for item in menu:
                if not isinstance(item, dict) or not item.get("item") or not item.get("category") or int(item.get("price", -1)) < 0:
                    raise ValueError("each menu item needs category, item, and a non-negative price")
        except (TypeError, ValueError) as exc:
            errors.append(f"Row {line}: {exc}.")
            continue
        cafe = Cafe(name=name, address=address, locality=locality,
                    description=row.get("description") or None, contact=row.get("contact") or None,
                    opening_hours=row.get("opening_hours") or None, open_hours=row.get("opening_hours") or None,
                    cuisine=row.get("cuisine") or None, price_range=row.get("price_range") or None,
                    budget_range=row.get("price_range") or None, avg_cost=cost,
                    maps_url=safe_external_url(row.get("maps_url")), website_url=safe_external_url(row.get("website_url")),
                    instagram_url=safe_external_url(row.get("instagram_url")), rating=rating,
                    rating_source=row.get("rating_source") or None, info_source=row.get("info_source") or "csv_import",
                    verification_source_url=safe_external_url(row.get("verification_source_url")),
                    verified_date=verified_date, menu_info=row.get("menu_info") or None,
                    approval_status="approved", claim_status="unclaimed", verification_status="unverified", is_active=True)
        accepted.append((cafe, safe_external_url(row.get("image_url")), safe_external_url(row.get("image_source_url")), menu))
    try:
        for cafe, image_url, image_source_url, menu in accepted:
            db.session.add(cafe)
            db.session.flush()
            if image_url:
                db.session.add(CafePhoto(cafe_id=cafe.id, image_url=image_url, source_url=image_source_url, is_main=True))
            categories = {}
            for item in menu:
                category_name = item["category"].strip()
                category = categories.get(category_name)
                if category is None:
                    category = MenuCategory(cafe_id=cafe.id, category_name=category_name)
                    categories[category_name] = category
                    db.session.add(category)
                    db.session.flush()
                db.session.add(MenuItem(category_id=category.id, item_name=item["item"].strip(), price=int(item["price"])))
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    return len(accepted), errors


@app.cli.command("import-verified-cafes")
def import_verified_cafes_command():
    """Import the checked Kota directory CSV without touching existing listings."""
    from pathlib import Path
    csv_path = Path(BASE_DIR) / "static" / "kota_cafes_verified.csv"
    with csv_path.open("rb") as source:
        imported, errors = import_cafe_csv(source)
    print(f"Imported {imported} café(s); skipped {len(errors)} row(s).")
    for error in errors:
        print(error)


@app.post("/admin/cafes/import")
@login_required("admin")
def admin_csv_import():
    upload = request.files.get("file")
    if not upload or not upload.filename.lower().endswith(".csv"):
        flash("Choose a .csv file to import.", "danger")
        return redirect(url_for("admin_cafes"))
    try:
        imported, errors = import_cafe_csv(upload.stream)
    except (UnicodeDecodeError, csv.Error, ValueError) as exc:
        flash(f"CSV import stopped: {exc}", "danger")
        return redirect(url_for("admin_cafes"))
    message = f"Imported {imported} cafe{'' if imported == 1 else 's'}."
    if errors:
        message += " " + " ".join(errors[:8])
    flash(message, "success" if not errors else "warning")
    return redirect(url_for("admin_cafes"))

@app.post("/admin/user/<int:user_id>/delete")
@login_required("admin")
def admin_delete_user(user_id):
    user = get_or_404(User, user_id)
    if user.role == "admin": abort(400)
    if user.role == "owner":
        for cafe in Cafe.query.filter_by(owner_id=user.id).all():
            cafe.owner_id = None
            cafe.claim_status = "unclaimed"
            cafe.verification_status = "unverified"
    for claim in CafeClaim.query.filter_by(claimant_id=user.id).filter(CafeClaim.active_cafe_id.isnot(None)).all():
        if claim.cafe.approval_status == "pending":
            claim.cafe.approval_status = "rejected"
        claim.cafe.claim_status = "unclaimed"
        claim.cafe.verification_status = "unverified"
    listings.log(current_user(), "delete_account", "user", user.id, role=user.role)
    db.session.delete(user); db.session.commit(); flash("Account removed.", "info"); return redirect(url_for("admin_accounts"))


@app.get("/uploads/<path:filename>")
def uploaded_file(filename):
    from flask import send_from_directory
    return send_from_directory(app.config["UPLOAD_FOLDER"], filename)


@app.get("/about")
def about(): return render_template("about.html")


@app.route("/contact", methods=["GET", "POST"])
def contact():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        message = request.form.get("message", "").strip()
        if not name or len(name) > 120 or "@" not in email or len(email) > 160 or not message or len(message) > 5000:
            flash("Provide your name, a valid email, and a note of up to 5,000 characters.", "danger")
            return render_template("contact.html"), 400
        user = current_user()
        db.session.add(ContactMessage(user_id=user.id if user else None, name=name, email=email, message=message))
        notify_admins("contact", "New Brewdar contact message", f"A message was submitted by {name}.", url_for("admin_dashboard"))
        db.session.commit()
        flash("Thanks for reaching out. Your message has been sent to the Brewdar team.", "success")
        return redirect(url_for("contact"))
    return render_template("contact.html")


@app.errorhandler(SQLAlchemyError)
def database_error(error):
    db.session.rollback()
    mysql_error = getattr(error, "orig", None)
    mysql_errno = getattr(mysql_error, "errno", None)
    app.logger.error("Database operation failed (%s, MySQL %s): %s", error.__class__.__name__,
                     mysql_errno or "unknown", getattr(mysql_error, "msg", "database request failed"))
    if mysql_errno == 1045:
        message = "MySQL rejected the configured credentials. Set MYSQL_USER and MYSQL_PASSWORD in .env, then restart Flask."
    elif mysql_errno == 1049:
        message = "The brewdar_db database is missing. Run init_db.py to create it."
    elif mysql_errno in {2002, 2003, 2005}:
        message = "Could not reach MySQL. Check that MySQL Server is running and MYSQL_HOST and MYSQL_PORT are correct."
    elif mysql_errno == 1146:
        message = "The Brewdar tables are missing. Run init_db.py to create them."
    else:
        message = "The cafe database is temporarily unavailable. Check the MySQL setup and try again."
    if request.path.startswith("/api/"):
        return jsonify(error=message), 503
    return render_template("error.html", code=503, message=message), 503


@app.errorhandler(403)
def forbidden(_): return render_template("error.html", code=403, message="You don’t have access to this page."), 403


@app.errorhandler(404)
def not_found(_):
    if request.path.startswith("/api/"):
        return jsonify(error="Cafe not found or the cafe ID is invalid."), 404
    return render_template("error.html", code=404, message="We couldn’t find that page."), 404


if __name__ == "__main__":
    app.run(debug=os.environ.get("FLASK_DEBUG") == "1")
