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
from functools import wraps
from urllib.parse import urlparse
from sqlalchemy import or_
from sqlalchemy.orm import selectinload
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.engine import URL
from dotenv import load_dotenv
from flask_migrate import Migrate
from flask import Flask, render_template, request, redirect, url_for, session, flash, abort, Response, jsonify
from markupsafe import Markup, escape
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
from models import (db, User, Cafe, CafeClaim, CafePhoto, MenuCategory, MenuItem, Favourite,
                    Offer, Event, Review, Notification, Booking, CafeView, ActivityLog,
                    MenuImport, MenuImportItem, ContactMessage, CafePhotoCandidate, utcnow)

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
load_dotenv(os.path.join(BASE_DIR, ".env"))
app = Flask(__name__)
runtime_environment = os.environ.get("FLASK_ENV", "development").lower()
configured_secret = os.environ.get("SECRET_KEY")
if runtime_environment == "production" and not configured_secret:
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
                  SESSION_COOKIE_HTTPONLY=True,
                  SESSION_COOKIE_SAMESITE="Lax",
                  SESSION_COOKIE_SECURE=runtime_environment == "production",
                  PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
                  UPLOAD_FOLDER=os.path.join(BASE_DIR, "uploads"),
                  CAFE_UPLOAD_FOLDER=os.path.join(BASE_DIR, "static", "uploads", "cafes"),
                  MAX_CONTENT_LENGTH=8 * 1024 * 1024)
db.init_app(app)
migrate = Migrate(app, db, directory=os.path.join(BASE_DIR, "migrations", "alembic"))
os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)
ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg", "webp"}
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


def current_user():
    user_id = session.get("user_id")
    return db.session.get(User, user_id) if user_id else None


@app.context_processor
def inject_user():
    return {"current_user": current_user(), "cafe_photo_src": cafe_photo_src, "cafe_cover": cafe_cover,
            "cafe_facilities": cafe_facilities,
            "owner_section": request.view_args.get("section", "overview") if request.view_args and current_user() and current_user().role == "owner" else "overview",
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


@app.before_request
def csrf_protect_mutations():
    if request.method != "POST":
        return None
    expected = session.get("csrf_token", "")
    submitted = request.form.get("csrf_token", "") or request.headers.get("X-CSRFToken", "")
    if not expected or not submitted or not hmac.compare_digest(expected, submitted):
        abort(400, description="The form expired or its security token is missing. Reload and try again.")


def login_required(role=None):
    def decorator(fn):
        @wraps(fn)
        def wrapped(*args, **kwargs):
            user = current_user()
            if not user:
                flash("Please log in to continue.", "warning")
                return redirect(url_for("login", next=request.path))
            if role and user.role != role:
                abort(403)
            return fn(*args, **kwargs)
        return wrapped
    return decorator


def visible_cafes():
    return Cafe.query.filter_by(is_active=True, approval_status="approved")


def get_or_404(model, record_id):
    record = db.session.get(model, record_id)
    if record is None:
        abort(404)
    return record


def owns(cafe, require_approved=False):
    user = current_user()
    if not user or (user.role != "admin" and cafe.owner_id != user.id):
        abort(403)
    if require_approved and user.role != "admin" and (cafe.approval_status != "approved" or cafe.claim_status != "claimed" or cafe.verification_status != "verified"):
        abort(403)


def safe_external_url(value):
    value = (value or "").strip()
    if not value:
        return None
    parsed = urlparse(value)
    return value if parsed.scheme in {"http", "https"} and parsed.netloc else None


def safe_next(value):
    return value if value and value.startswith("/") and not value.startswith("//") else None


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
    candidates = Cafe.query.filter(db.func.lower(Cafe.name) == name.strip().lower())
    if skip_id:
        candidates = candidates.filter(Cafe.id != skip_id)
    return next((cafe for cafe in candidates.all()
                 if same_cafe_identity(name, address, locality, cafe.name, cafe.address, cafe.locality)), None)


def cafe_form_values():
    name = request.form.get("name", "").strip()
    locality = request.form.get("city", request.form.get("locality", "")).strip() or None
    address = request.form.get("address", "").strip() or None
    contact = request.form.get("contact_number", request.form.get("contact", "")).strip() or None
    category = request.form.get("category", request.form.get("cuisine", "")).strip() or None
    price_range = request.form.get("price_range", request.form.get("budget_range", "")).strip() or None
    opening_hours = request.form.get("opening_hours", "").strip() or None
    facilities = request.form.get("features", request.form.get("facilities", "")).strip() or None
    raw_cost = request.form.get("avg_cost", "").strip()
    if not name or len(name) > 140:
        raise ValueError("Enter a café name of 1–140 characters.")
    if locality and len(locality) > 100:
        raise ValueError("City or locality must be 100 characters or fewer.")
    if address and len(address) > 240:
        raise ValueError("Address must be 240 characters or fewer.")
    if contact and len(contact) > 160:
        raise ValueError("Contact number must be 160 characters or fewer.")
    if contact and (not re.fullmatch(r"[0-9+().\-\s]{5,32}", contact) or sum(char.isdigit() for char in contact) < 5):
        raise ValueError("Enter a valid contact number using digits and common phone punctuation.")
    if category and len(category) > 160:
        raise ValueError("Café category must be 160 characters or fewer.")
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
        if avg_cost < 0:
            raise ValueError("Average cost cannot be negative.")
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
        "budget_range": price_range,
        "avg_cost": avg_cost,
        "facilities": facilities,
        "vibe": vibe,
        "opening_hours": opening_hours,
        "open_hours": opening_hours,
        "maps_url": optional_url("maps_link", "maps_url"),
        "website_url": optional_url("website_url"),
        "instagram_url": optional_url("instagram_url"),
    }
    if "rating" in request.form:
        raw_rating = request.form.get("rating", "").strip()
        try:
            rating = float(raw_rating) if raw_rating else None
        except ValueError as exc:
            raise ValueError("Rating must be a number from 0 to 5.") from exc
        if rating is not None and not 0 <= rating <= 5:
            raise ValueError("Rating must be between 0 and 5.")
        values["rating"] = rating
    if "menu_info" in request.form:
        values["menu_info"] = request.form.get("menu_info", "").strip() or None
    return values


def remove_saved_uploads(paths):
    for path in paths:
        try:
            os.remove(path)
        except OSError:
            app.logger.warning("Could not remove incomplete café photo %s", os.path.basename(path))


def allowed_file(filename):
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS


def valid_image_upload(upload):
    """Validate both the allowed filename suffix and the actual file signature."""
    if not upload or not upload.filename or not allowed_file(upload.filename):
        return False
    extension = secure_filename(upload.filename).rsplit(".", 1)[-1].lower()
    header = upload.stream.read(12)
    upload.stream.seek(0)
    if extension in {"jpg", "jpeg"}:
        return header.startswith(b"\xff\xd8\xff")
    if extension == "png":
        return header.startswith(b"\x89PNG\r\n\x1a\n")
    if extension == "webp":
        return header[:4] == b"RIFF" and header[8:12] == b"WEBP"
    return False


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
    """Extract simple clock ranges; return empty when the café's format is unknown."""
    bounds = []
    pattern = re.compile(r"(?i)(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\s*(?:-|–|to)\s*(\d{1,2})(?::(\d{2}))?\s*(am|pm)?")
    def minutes(hour, minute, meridiem):
        hour, minute = int(hour), int(minute or 0)
        if meridiem:
            hour = hour % 12 + (12 if meridiem.lower() == "pm" else 0)
        return hour * 60 + minute
    for match in pattern.finditer(hours_text or ""):
        start_hour, start_min, start_ampm, end_hour, end_min, end_ampm = match.groups()
        end_ampm = end_ampm or start_ampm
        if start_ampm and not end_ampm:
            end_ampm = start_ampm
        bounds.append((minutes(start_hour, start_min, start_ampm), minutes(end_hour, end_min, end_ampm)))
    return bounds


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
    if not expected or not submitted or not hmac.compare_digest(expected, submitted):
        abort(400)


def save_cafe_photo_uploads(cafe, main_photo=None, additional_photos=(), fallback_main_url=None):
    uploads = []
    if main_photo and main_photo.filename:
        uploads.append(main_photo)
    uploads.extend(photo for photo in additional_photos if photo and photo.filename)
    if len(uploads) > 9:
        raise ValueError("Upload no more than one main photo and eight additional photos.")
    for upload in uploads:
        if not valid_image_upload(upload):
            raise ValueError("Choose JPG, JPEG, PNG, or WEBP image files with valid image content.")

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
            safe_original = secure_filename(upload.filename)
            extension = os.path.splitext(safe_original)[1].lower()
            if not extension:
                extension = "." + upload.filename.rsplit(".", 1)[1].lower()
            filename = f"{uuid.uuid4().hex}{extension}"
            destination = os.path.join(cafe_directory, filename)
            upload.save(destination)
            saved_files.append(destination)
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
    if user.role == "owner":
        return redirect(url_for("owner_dashboard"))
    if user.role == "admin":
        return redirect(url_for("admin_dashboard"))
    cafes = visible_cafes().order_by(Cafe.rating.is_(None).asc(), Cafe.rating.desc(), Cafe.name.asc()).limit(8).all()
    vibe_options = sorted({token for cafe in visible_cafes().all() for token in cafe_vibes(cafe)}, key=str.casefold)
    offers = Offer.query.join(Cafe).filter(Cafe.approval_status == "approved", Cafe.is_active.is_(True),
                                            Offer.approval_status == "approved").order_by(Offer.valid_until.asc()).limit(2).all()
    events = Event.query.join(Cafe).filter(Cafe.approval_status == "approved", Cafe.is_active.is_(True),
                                           Event.approval_status == "approved",
                                           or_(Event.event_date.is_(None), Event.event_date >= date.today()))\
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
    rows = visible_cafes().options(selectinload(Cafe.sources)).all()
    filter_values = cafe_filter_values(rows)
    candidates = rows
    if search:
        needle = search.casefold()
        candidates = [c for c in candidates if needle in " ".join((c.name or "", c.locality or "", c.address or "")).casefold()]
    if locality:
        wanted = locality.casefold()
        candidates = [c for c in candidates if (c.locality or "").casefold() == wanted]
    if requested_vibe:
        candidates = [c for c in candidates if requested_vibe & {v.casefold() for v in cafe_vibes(c)}]
    if requested_cuisine:
        candidates = [c for c in candidates if requested_cuisine & text_tokens(c.cuisine)]
    if price_range:
        wanted = price_range.casefold()
        candidates = [c for c in candidates if wanted in {(c.price_range or "").casefold(), (c.budget_range or "").casefold()}]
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
    return render_template("cafes.html", cafes=candidates, filter_values=filter_values,
        selected_vibes=requested_vibe, selected_categories=requested_cuisine,
        selected_facilities=requested_facilities, excluded_unknown_budget=excluded_unknown_budget,
        match_reasons=match_reasons, today=date.today(), sort=sort)


def cafe_filter_values(rows=None):
    rows = rows if rows is not None else visible_cafes().options(selectinload(Cafe.sources)).all()
    def distinct(attr):
        return sorted({token.strip() for cafe in rows for token in re.split(r"[,;]", getattr(cafe, attr) or "") if token.strip()}, key=str.casefold)
    return {"city": distinct("locality"), "category": distinct("cuisine"),
            "vibe": sorted({token for cafe in rows for token in cafe_vibes(cafe)}, key=str.casefold),
            "facility": sorted({token for cafe in rows for token in cafe_facilities(cafe)}, key=str.casefold),
            "price_range": sorted({value.strip() for c in rows for value in (c.price_range, c.budget_range) if value and value.strip()}, key=str.casefold)}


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
        return jsonify(error="Café not found."), 404
    return jsonify(cafe=serialize_cafe(cafe, include_menu=True))


@app.get("/api/cafes/<int:cafe_id>/menu")
def api_cafe_menu(cafe_id):
    cafe = visible_cafes().filter_by(id=cafe_id).first()
    if cafe is None:
        return jsonify(error="Café not found."), 404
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
        if rating and 1 <= rating <= 5:
            existing = Review.query.filter_by(cafe_id=cafe.id, user_id=user.id).first()
            if existing:
                flash("You have already reviewed this café.", "warning")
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
    return render_template("cafe_detail.html", cafe=cafe, today_iso=date.today().isoformat())


@app.post("/cafe/<int:cafe_id>/booking")
@login_required("student")
def create_booking(cafe_id):
    cafe = visible_cafes().filter_by(id=cafe_id).first_or_404()
    values = {"date": request.form.get("date", ""), "time": request.form.get("time", ""), "party_size": request.form.get("party_size", "2"), "note": request.form.get("note", "")}
    def invalid():
        return render_template("cafe_detail.html", cafe=cafe, today_iso=date.today().isoformat(), form_values=values)
    try:
        booking_date = date.fromisoformat(request.form.get("date", ""))
        booking_time = time.fromisoformat(request.form.get("time", ""))
        party_size = int(request.form.get("party_size", "2"))
    except (TypeError, ValueError):
        flash("Choose a valid booking date, time, and group size.", "danger")
        return invalid()
    if datetime.combine(booking_date, booking_time) <= datetime.now() or not 1 <= party_size <= 20:
        flash("Choose a future date and time, and a group size from 1 to 20.", "danger")
        return invalid()
    hours = opening_time_bounds(cafe.display_hours)
    requested_minute = booking_time.hour * 60 + booking_time.minute
    if hours and not any(start <= requested_minute <= end for start, end in hours):
        flash("Choose a time within the café's listed opening hours.", "danger")
        return invalid()
    duplicate = Booking.query.filter_by(cafe_id=cafe.id, user_id=current_user().id, booking_date=booking_date, booking_time=booking_time).filter(Booking.status.in_(["pending", "confirmed"])).first()
    if duplicate:
        flash("You already have a pending or confirmed request for this date and time.", "danger")
        return invalid()
    booking = Booking(cafe_id=cafe.id, user_id=current_user().id, booking_date=booking_date,
                      booking_time=booking_time, party_size=party_size,
                      note=request.form.get("note", "").strip()[:500])
    db.session.add(booking)
    if cafe.owner_id and cafe.claim_status == "claimed" and cafe.verification_status == "verified":
        notify_user(cafe.owner_id, "booking", "New booking request", f"A booking request was made for {cafe.name}.", url_for("owner_workspace", section="bookings"))
    else:
        notify_admins("booking", "Booking request awaiting café ownership", f"A booking request for {cafe.name} is pending until the listing has a verified owner.", url_for("admin_cafes"))
    db.session.commit()
    flash("Your booking request has been sent.", "success")
    return redirect(url_for("bookings"))


@app.post("/owner/booking/<int:booking_id>/<action>")
@login_required("owner")
def owner_booking_action(booking_id, action):
    booking = get_or_404(Booking, booking_id)
    owns(booking.cafe, require_approved=True)
    valid = ((booking.status == "pending" and action in {"confirm", "reject"}) or
             (booking.status == "confirmed" and action == "complete" and booking.booking_date <= date.today()))
    if not valid:
        abort(400)
    booking.owner_note = request.form.get("owner_note", "").strip()[:300] or None
    booking.status = {"confirm": "confirmed", "reject": "rejected", "complete": "completed"}[action]
    notify_user(booking.user_id, "booking", f"Booking {booking.status}", f"Your booking for {booking.cafe.name} is {booking.status}.", url_for("bookings"))
    db.session.commit()
    flash(f"Booking {booking.status}.", "success")
    return redirect(url_for("owner_workspace", section="bookings", cafe_id=booking.cafe_id))


@app.post("/owner/review/<int:review_id>/respond")
@login_required("owner")
def owner_review_respond(review_id):
    review = get_or_404(Review, review_id)
    owns(review.cafe, require_approved=True)
    if review.status != "approved":
        abort(403)
    response = request.form.get("owner_response", "").strip()
    if not response or len(response) > 2000:
        flash("Write a response of 1 to 2,000 characters.", "danger")
        return redirect(url_for("owner_workspace", section="bookings"))
    review.owner_response = response
    review.responded_at = utcnow()
    notify_user(review.user_id, "review", f"A café replied to your review", f"{review.cafe.name} replied to your review.", url_for("cafe_detail", cafe_id=review.cafe_id))
    db.session.commit()
    flash("Your response was added to the café review.", "success")
    return redirect(url_for("owner_workspace", section="reviews", cafe_id=review.cafe_id))


@app.post("/booking/<int:booking_id>/cancel")
@login_required("student")
def cancel_booking(booking_id):
    booking = get_or_404(Booking, booking_id)
    if booking.user_id != current_user().id:
        abort(403)
    if booking.status not in {"pending", "confirmed"} or booking.booking_date < date.today():
        flash("This booking can no longer be cancelled here.", "warning")
        return redirect(url_for("bookings"))
    booking.status = "cancelled"
    if booking.cafe.owner_id:
        notify_user(booking.cafe.owner_id, "booking", "Booking cancelled", f"A booking request for {booking.cafe.name} was cancelled.", url_for("owner_workspace", section="bookings"))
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
        flash("This café is not available to claim.", "info")
        return redirect(url_for("cafe_detail", cafe_id=cafe.id))
    user = current_user()
    if request.method == "POST":
        if not user:
            flash("Log in or create an owner account to submit a claim.", "warning")
            return redirect(url_for("login", next=url_for("claim_cafe", cafe_id=cafe.id)))
        if user.role != "owner":
            flash("Café claims require an owner account. Register as a café owner to continue.", "warning")
            return redirect(url_for("register", next=url_for("claim_cafe", cafe_id=cafe.id)))
        if CafeClaim.query.filter(CafeClaim.cafe_id == cafe.id, CafeClaim.status.in_(["pending", "under_review", "info_required"])).first():
            flash("A claim is already being reviewed for this café.", "warning")
            return redirect(url_for("cafe_detail", cafe_id=cafe.id))
        details = request.form.get("verification_details", "").strip()
        if len(details) < 20:
            flash("Please provide at least 20 characters explaining how you can verify ownership.", "danger")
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
        db.session.add(claim)
        notify_admins("claim", "Ownership claim awaiting review", f"{user.username} submitted a claim for {cafe.name}.", url_for("admin_dashboard"))
        try:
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
    claim = get_or_404(CafeClaim, claim_id)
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
    claim.verification_details = f"{claim.verification_details}\n\nOwner follow-up: {details}"
    if evidence_path:
        claim.evidence_path = evidence_path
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
                                             or_(Offer.valid_until.is_(None), Offer.valid_until >= date.today()))\
                    .order_by(Offer.valid_until.asc()).all()
    return render_template("offers.html", offers=records)


@app.route("/events")
def events():
    records = Event.query.join(Cafe).filter(Cafe.approval_status == "approved", Cafe.is_active.is_(True),
                                             Event.approval_status == "approved",
                                             or_(Event.event_date.is_(None), Event.event_date >= date.today()))\
                    .order_by(Event.event_date.asc()).all()
    return render_template("events.html", events=records)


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
    fav = Favourite.query.filter_by(user_id=user.id, cafe_id=cafe.id).first()
    if fav:
        db.session.delete(fav)
        flash(f"{cafe.name} removed from your favourites.", "info")
    else:
        db.session.add(Favourite(user_id=user.id, cafe_id=cafe.id))
        flash(f"{cafe.name} saved to your favourites.", "success")
    db.session.commit()
    return redirect(request.referrer or url_for("cafes"))


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        user = User.query.filter_by(email=request.form.get("email", "").lower().strip()).first()
        if user and check_password_hash(user.password_hash, request.form.get("password", "")):
            session.clear(); session["user_id"] = user.id; session.permanent = True
            flash(f"Welcome back, {user.username}.", "success")
            return redirect(safe_next(request.args.get("next")) or (url_for("admin_dashboard") if user.role == "admin" else url_for("owner_dashboard") if user.role == "owner" else url_for("home")))
        flash("Email or password wasn’t recognized.", "danger")
    return render_template("login.html")


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        email = request.form.get("email", "").lower().strip()
        password = request.form.get("password", "")
        confirm_password = request.form.get("confirm_password", "")
        role = request.form.get("role", "student")
        if role not in {"student", "owner"}: role = "student"
        if not username or "@" not in email or len(password) < 12 or password != confirm_password:
            flash("Add a name and valid email, use a password with at least 12 characters, and confirm it correctly.", "danger")
        elif User.query.filter_by(email=email).first():
            flash("That email already has an account.", "warning")
        else:
            user = User(username=username, email=email, password_hash=generate_password_hash(password), role=role)
            db.session.add(user); db.session.commit(); session.clear(); session["user_id"] = user.id; session.permanent = True
            flash("Your account is ready. Café submissions are reviewed by our team.", "success")
            return redirect(url_for("owner_onboarding") if role == "owner" else (safe_next(request.args.get("next")) or url_for("home")))
    return render_template("register.html")


@app.post("/logout")
def logout():
    session.clear(); flash("You’re signed out.", "info"); return redirect(url_for("home"))


@app.route("/profile", methods=["GET", "POST"])
@login_required()
def profile():
    user = current_user()
    if request.method == "POST":
        user.username = request.form.get("username", user.username).strip()
        db.session.commit(); flash("Profile updated.", "success")
    return render_template("profile.html", user=user)


@app.get("/bookings")
@login_required("student")
def bookings():
    rows = Booking.query.filter_by(user_id=current_user().id).order_by(Booking.booking_date, Booking.booking_time).all()
    return render_template("bookings.html", upcoming_bookings=[b for b in rows if b.booking_date >= date.today() and b.status in {"pending", "confirmed"}], past_bookings=[b for b in rows if b not in [] and (b.booking_date < date.today() or b.status in {"rejected", "cancelled", "completed"})], bookings=rows, today=date.today())


@app.route("/owner")
@app.route("/owner/dashboard")
@login_required("owner")
def owner_dashboard():
    cafes = Cafe.query.filter_by(owner_id=current_user().id).order_by(Cafe.name).all()
    manageable = [cafe for cafe in cafes if cafe.approval_status == "approved" and cafe.claim_status == "claimed" and cafe.verification_status == "verified"]
    if not manageable:
        return redirect(url_for("owner_onboarding"))
    cafe_ids = [cafe.id for cafe in manageable]
    total_views = CafeView.query.filter(CafeView.cafe_id.in_(cafe_ids)).count()
    listed_ratings = [cafe.rating for cafe in manageable if cafe.rating is not None]
    average_rating = round(sum(listed_ratings) / len(listed_ratings), 1) if listed_ratings else None
    bookings = Booking.query.filter(Booking.cafe_id.in_(cafe_ids), Booking.status.in_(["pending", "confirmed"])).order_by(Booking.booking_date, Booking.booking_time).all() if cafe_ids else []
    return render_template("owner_dashboard.html", cafes=cafes, total_views=total_views,
                           total_bookings=len(bookings), pending_booking_count=sum(b.status == "pending" for b in bookings),
                           todays_bookings=[b for b in bookings if b.booking_date == date.today()],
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
    has_managed_cafes = Cafe.query.filter_by(owner_id=user.id, approval_status="approved", claim_status="claimed", verification_status="verified").first() is not None
    return render_template("owner_onboarding.html", candidates=candidates, owned_submissions=owned_submissions,
                           claims=claims, search=search, has_managed_cafes=has_managed_cafes)


@app.get("/owner/<section>")
@login_required("owner")
def owner_workspace(section):
    sections = {"cafes", "information", "menu", "photos", "offers", "events", "bookings", "reviews", "analytics"}
    if section not in sections:
        abort(404)
    user = current_user()
    cafes = Cafe.query.filter_by(owner_id=user.id).order_by(Cafe.name).all()
    manageable = [cafe for cafe in cafes if cafe.approval_status == "approved" and cafe.claim_status == "claimed" and cafe.verification_status == "verified"]
    if not manageable:
        return redirect(url_for("owner_onboarding"))
    if section == "cafes":
        return render_template("owner_workspace.html", section=section, cafes=cafes, managed_cafes=manageable, cafe=None)
    selected_id = request.args.get("cafe_id", type=int)
    cafe = next((item for item in manageable if item.id == selected_id), None) if selected_id else manageable[0]
    if selected_id and cafe is None:
        abort(403)
    if section == "information":
        return render_template("owner_cafe_form.html", cafe=cafe, cafes=manageable, selected_cafe=cafe)
    context = {"section": section, "cafes": cafes, "managed_cafes": manageable, "cafe": cafe}
    if section == "bookings":
        rows = Booking.query.filter_by(cafe_id=cafe.id).order_by(Booking.booking_date, Booking.booking_time).all()
        today = date.today()
        tab = request.args.get("tab", "pending")
        if tab not in {"pending", "upcoming", "past"}:
            tab = "pending"
        context["bookings"] = ([b for b in rows if b.status == "pending"] if tab == "pending" else
            [b for b in rows if b.status == "confirmed" and b.booking_date >= today] if tab == "upcoming" else
            [b for b in rows if b.status in {"rejected", "cancelled", "completed"} or b.booking_date < today])
        context["today"] = today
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
                                                ("description", "description"), ("cuisine", "café category"))
                   if not values.get(field)]
        if missing:
            flash("Please provide the café's " + ", ".join(missing) + " before submitting.", "danger")
            return render_template("owner_cafe_form.html", cafe=None), 400
        existing = cafe_duplicate(values["name"], values["address"], values["locality"])
        if existing:
            if existing.approval_status == "approved" and existing.claim_status == "unclaimed":
                flash("This café is already listed. Submit an ownership claim for the existing listing.", "info")
                return redirect(url_for("claim_cafe", cafe_id=existing.id))
            flash("A matching listing is already awaiting source validation or claim review.", "warning")
            return redirect(url_for("owner_onboarding"))
        verification_details = request.form.get("claim_verification_details", "").strip()
        if len(verification_details) < 20 or len(verification_details) > 4000:
            flash("Explain how you can verify your association with this café (20–4,000 characters).", "danger")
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
            notify_admins("claim", "Ownership claim awaiting review",
                          f"{current_user().username} submitted a new café listing and ownership claim for {cafe.name}.",
                          url_for("admin_dashboard"))
            db.session.add(ActivityLog(actor_id=current_user().id, action="submit_new_cafe_claim",
                                       entity_type="cafe_claim", details={"cafe_id": cafe.id}))
            db.session.commit()
        except Exception:
            db.session.rollback()
            if evidence_path:
                try: os.remove(os.path.join(CLAIM_EVIDENCE_FOLDER, evidence_path))
                except OSError: pass
            raise
        flash("Your café and ownership claim were submitted. Admin will review the claim; the listing publishes automatically only after source validation.", "success")
        session.pop("cafe_form_csrf", None)
        return redirect(url_for("owner_onboarding"))
    return render_template("owner_cafe_form.html", cafe=None)

@app.route("/owner/cafe/<int:cafe_id>/edit", methods=["GET", "POST"])
@login_required("owner")
def owner_edit_cafe(cafe_id):
    cafe = get_or_404(Cafe, cafe_id)
    owns(cafe, require_approved=True)
    if request.method == "POST":
        validate_cafe_form_csrf()
        try:
            values = cafe_form_values()
        except ValueError as exc:
            flash(str(exc), "danger")
            return render_template("owner_cafe_form.html", cafe=cafe), 400
        if cafe_duplicate(values["name"], values["address"], values["locality"], cafe.id):
            flash("A caf? with this name and location already exists.", "warning")
            return render_template("owner_cafe_form.html", cafe=cafe), 400
        for field, value in values.items():
            setattr(cafe, field, value)
        cafe.info_source = "verified_owner_update"
        try:
            commit_cafe_record(cafe, request.files.get("main_photo"), request.files.getlist("additional_photos"))
        except ValueError as exc:
            flash(str(exc), "danger")
            return render_template("owner_cafe_form.html", cafe=cafe), 400
        flash("Café information saved.", "success")
        session.pop("cafe_form_csrf", None)
        return redirect(url_for("owner_workspace", section="cafes"))
    return render_template("owner_cafe_form.html", cafe=cafe)


@app.post("/owner/cafe/<int:cafe_id>/menu")
@login_required("owner")
def owner_menu(cafe_id):
    cafe = get_or_404(Cafe, cafe_id); owns(cafe, require_approved=True)
    category_name = request.form.get("category", "Menu").strip()
    category = MenuCategory.query.filter_by(cafe_id=cafe.id, category_name=category_name).first()
    if not category: category = MenuCategory(cafe_id=cafe.id, category_name=category_name); db.session.add(category); db.session.flush()
    item_name = request.form.get("item", "").strip()
    price = request.form.get("price", type=int)
    if not item_name or price is None or price < 0:
        abort(400)
    db.session.add(MenuItem(category_id=category.id, item_name=item_name, price=price)); db.session.commit()
    flash("Menu item added.", "success"); return redirect(url_for("owner_workspace", section="menu", cafe_id=cafe.id))


@app.post("/owner/menu/<int:item_id>/edit")
@login_required("owner")
def owner_edit_menu_item(item_id):
    item = get_or_404(MenuItem, item_id)
    owns(item.category.cafe, require_approved=True)
    name = request.form.get("item_name", "").strip()
    price = request.form.get("price", type=int)
    if not name or price is None or price < 0:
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
    owns(item.category.cafe, require_approved=True)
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
    owns(photo.cafe, require_approved=True)
    cafe_id = photo.cafe_id
    if photo.is_main:
        replacement = next((candidate for candidate in photo.cafe.photos if candidate.id != photo.id), None)
        if replacement:
            replacement.is_main = True
    db.session.delete(photo)
    db.session.commit()
    flash("Photo removed from the café listing.", "info")
    return redirect(url_for("owner_workspace", section="photos", cafe_id=cafe_id))


@app.post("/owner/cafe/<int:cafe_id>/menu/import")
@login_required("owner")
def owner_menu_import(cafe_id):
    cafe = get_or_404(Cafe, cafe_id)
    owns(cafe, require_approved=True)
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
    owns(draft.cafe, require_approved=True)
    return render_template("menu_import_review.html", draft=draft)


@app.post("/owner/menu-import-item/<int:item_id>/save")
@login_required("owner")
def owner_menu_import_item_save(item_id):
    item = get_or_404(MenuImportItem, item_id)
    draft = item.menu_import
    owns(draft.cafe, require_approved=True)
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
    owns(item.menu_import.cafe, require_approved=True)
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
    owns(draft.cafe, require_approved=True)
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
    cafe = get_or_404(Cafe, cafe_id); owns(cafe, require_approved=True)
    title = request.form.get("title", "").strip()
    if not title:
        abort(400)
    valid_until_text = request.form.get("valid_until", "").strip()
    try:
        valid_until = date.fromisoformat(valid_until_text) if valid_until_text else None
    except ValueError:
        abort(400)
    db.session.add(Offer(cafe_id=cafe.id, title=title, description=request.form.get("description", ""), discount_details=request.form.get("discount", ""), valid_until=valid_until, approval_status="pending"))
    notify_admins("moderation", "Offer awaiting moderation", f"An offer for {cafe.name} is awaiting review.", url_for("admin_dashboard"))
    db.session.commit()
    flash("Offer submitted for admin review.", "success"); return redirect(url_for("owner_workspace", section="offers", cafe_id=cafe.id))


@app.post("/owner/cafe/<int:cafe_id>/event")
@login_required("owner")
def owner_event(cafe_id):
    cafe = get_or_404(Cafe, cafe_id); owns(cafe, require_approved=True)
    date_text = request.form.get("date")
    title = request.form.get("title", "").strip()
    try:
        event_date = date.fromisoformat(date_text) if date_text else None
    except ValueError:
        abort(400)
    if not title:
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
    item = get_or_404(model, item_id); owns(item.cafe, require_approved=True); cafe_id = item.cafe_id
    db.session.delete(item); db.session.commit(); flash("Removed.", "info")
    return redirect(url_for("owner_workspace", section=kind + "s", cafe_id=cafe_id))


@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    if request.method == "POST":
        user = User.query.filter_by(email=request.form.get("email", "").lower().strip(), role="admin").first()
        if user and check_password_hash(user.password_hash, request.form.get("password", "")):
            session.clear(); session["user_id"] = user.id; session.permanent = True; return redirect(url_for("admin_dashboard"))
        flash("Admin credentials were not recognized.", "danger")
    return render_template("admin_login.html")


@app.cli.command("create-admin")
def create_admin_command():
    """Create an administrator without shipping a hard-coded demo credential."""
    email = input("Admin email: ").strip().lower()
    username = input("Admin display name: ").strip()
    password = getpass.getpass("Admin password (12+ characters): ")
    if not username or "@" not in email or len(password) < 12:
        print("Provide a name, valid email, and password with at least 12 characters.")
        return
    if User.query.filter_by(email=email).first():
        print("That email is already in use.")
        return
    db.session.add(User(username=username, email=email, password_hash=generate_password_hash(password), role="admin"))
    db.session.commit()
    print("Administrator account created.")


@app.get("/admin")
@app.get("/admin/dashboard")
@login_required("admin")
def admin_dashboard():
    pending_claim_count = CafeClaim.query.filter(CafeClaim.status.in_(["pending", "under_review", "info_required"])).count()
    return render_template("admin_dashboard.html",
                           account_count=User.query.count(),
                           cafe_count=Cafe.query.count(),
                           active_cafe_count=Cafe.query.filter_by(is_active=True).count(),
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
    return render_template("admin_workspace.html", section="cafes", cafes=Cafe.query.order_by(Cafe.created_at.desc()).all())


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
    candidate = get_or_404(CafePhotoCandidate, candidate_id)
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
            flash("Confirm the café match and licence, then provide valid HTTPS image, source, and licence URLs.", "danger")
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
    return render_template("admin_workspace.html", section="activity", recent_activity=ActivityLog.query.order_by(ActivityLog.created_at.desc()).limit(100).all())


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
    record = get_or_404(model, record_id)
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
    cafe = get_or_404(Cafe, cafe_id) if cafe_id else None
    if request.method == "POST":
        validate_cafe_form_csrf()
        try:
            values = cafe_form_values()
        except ValueError as exc:
            flash(str(exc), "danger")
            return render_template("admin_cafe_form.html", cafe=cafe), 400
        if cafe_duplicate(values["name"], values["address"], values["locality"], cafe.id if cafe else None):
            flash("A caf? with this name, address, and city already exists.", "warning")
            return render_template("admin_cafe_form.html", cafe=cafe), 400
        if cafe is None:
            cafe = Cafe(approval_status="approved", claim_status="unclaimed",
                        verification_status="unverified", is_active=True)
        for field, value in values.items():
            setattr(cafe, field, value)
        cafe.info_source = request.form.get("info_source", "").strip() or (cafe.info_source if cafe.info_source else "admin_entry")
        cafe.rating_source = request.form.get("rating_source", "").strip() or None
        verification_url = request.form.get("verification_source_url", "").strip()
        if verification_url and not safe_external_url(verification_url):
            flash("Verification source must be a valid HTTP or HTTPS URL.", "danger")
            return render_template("admin_cafe_form.html", cafe=cafe), 400
        cafe.verification_source_url = safe_external_url(verification_url)
        try:
            verified_date = request.form.get("verified_date", "").strip()
            cafe.verified_date = date.fromisoformat(verified_date) if verified_date else None
        except ValueError:
            flash("Source check date must use YYYY-MM-DD.", "danger")
            return render_template("admin_cafe_form.html", cafe=cafe), 400
        image_url = request.form.get("image_url", "").strip()
        if image_url and not safe_external_url(image_url):
            flash("Image URL must be a valid HTTP or HTTPS URL.", "danger")
            return render_template("admin_cafe_form.html", cafe=cafe), 400
        try:
            commit_cafe_record(cafe, request.files.get("main_photo"), request.files.getlist("additional_photos"),
                               fallback_main_url=safe_external_url(image_url))
        except ValueError as exc:
            flash(str(exc), "danger")
            return render_template("admin_cafe_form.html", cafe=cafe), 400
        flash("Caf? record saved.", "success")
        session.pop("cafe_form_csrf", None)
        return redirect(url_for("admin_cafes"))
    return render_template("admin_cafe_form.html", cafe=cafe)


@app.post("/admin/cafe/<int:cafe_id>/<action>")
@login_required("admin")
def admin_cafe_action(cafe_id, action):
    cafe = get_or_404(Cafe, cafe_id)
    if action != "delete":
        abort(404)
    db.session.delete(cafe)
    db.session.commit(); flash("Listing updated.", "success"); return redirect(url_for("admin_cafes"))


@app.post("/admin/claim/<int:claim_id>/<action>")
@login_required("admin")
def admin_claim_action(claim_id, action):
    claim = get_or_404(CafeClaim, claim_id)
    if claim.status not in {"pending", "under_review", "info_required"}:
        flash("This claim has already been finalized.", "info")
        return redirect(url_for("admin_claims"))
    cafe = claim.cafe
    if action in {"under_review", "info_required"}:
        note = request.form.get("admin_note", "").strip()
        if action == "info_required" and not note:
            flash("Add a short note explaining what information is needed.", "danger")
            return redirect(url_for("admin_claims"))
        claim.status = action
        claim.admin_note = note or claim.admin_note
        claim.reviewed_at = utcnow()
        label = "under review" if action == "under_review" else "needs more information"
        notify_user(claim.claimant_id, "claim", "Café claim update", f"Your ownership request for {cafe.name} is {label}.", url_for("owner_onboarding"))
        db.session.add(ActivityLog(actor_id=current_user().id, action=f"{action}_cafe_claim", entity_type="cafe_claim", entity_id=claim.id,
                                   details={"cafe_id": cafe.id, "claimant_id": claim.claimant_id}))
        db.session.commit()
        flash("Claim status updated.", "success")
        return redirect(url_for("admin_claims"))
    if action == "approve":
        if cafe.claim_status != "pending" or cafe.owner_id is not None:
            abort(409)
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
        claim.admin_note = request.form.get("admin_note", "").strip() or None
        cafe.claim_status = "unclaimed"
        cafe.verification_status = "unverified"
    else:
        abort(404)
    claim.reviewed_at = utcnow()
    claim_result = {"approve": "approved", "reject": "rejected"}[action]
    notify_user(claim.claimant_id, "claim", f"Café claim {claim_result}", f"Your ownership claim for {cafe.name} was {claim_result}.", url_for("owner_onboarding"))
    db.session.add(ActivityLog(actor_id=current_user().id, action=f"{action}_cafe_claim", entity_type="cafe_claim", entity_id=claim.id,
                               details={"cafe_id": cafe.id, "claimant_id": claim.claimant_id}))
    db.session.commit()
    flash("Claim approved; café ownership verified." if action == "approve" else "Claim rejected; café remains unclaimed.", "success")
    return redirect(url_for("admin_claims"))


@app.post("/admin/cafe/<int:cafe_id>/active/<state>")
@login_required("admin")
def admin_cafe_active(cafe_id, state):
    if state not in {"activate", "deactivate"}:
        abort(404)
    cafe = get_or_404(Cafe, cafe_id)
    cafe.is_active = state == "activate"
    db.session.commit()
    flash("Café activated." if cafe.is_active else "Café deactivated.", "success")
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
            errors.append(f"Row {line}: duplicate café skipped.")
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
    message = f"Imported {imported} café(s)."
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
    for claim in CafeClaim.query.filter_by(claimant_id=user.id, status="pending").all():
        claim.cafe.claim_status = "unclaimed"
        claim.cafe.verification_status = "unverified"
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
        message = "The café database is temporarily unavailable. Check the MySQL setup and try again."
    if request.path.startswith("/api/"):
        return jsonify(error=message), 503
    return render_template("error.html", code=503, message=message), 503


@app.errorhandler(403)
def forbidden(_): return render_template("error.html", code=403, message="You don’t have access to this page."), 403


@app.errorhandler(404)
def not_found(_):
    if request.path.startswith("/api/"):
        return jsonify(error="Café not found or the café ID is invalid."), 404
    return render_template("error.html", code=404, message="We couldn’t find that page."), 404


if __name__ == "__main__":
    app.run(debug=os.environ.get("FLASK_DEBUG") == "1")
