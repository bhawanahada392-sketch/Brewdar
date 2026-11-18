import os
import csv
import io
import getpass
import json
import hmac
import secrets
import uuid
import re
from datetime import date, datetime
from functools import wraps
from urllib.parse import urlparse
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.engine import URL
from dotenv import load_dotenv
from flask import Flask, render_template, request, redirect, url_for, session, flash, abort, Response, jsonify
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
from models import db, User, Cafe, CafeClaim, CafePhoto, MenuCategory, MenuItem, Favourite, Offer, Event, utcnow

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
load_dotenv(os.path.join(BASE_DIR, ".env"))
app = Flask(__name__)
app.config.update(SECRET_KEY=os.environ.get("SECRET_KEY", "change-this-secret-before-deploy"),
                  SQLALCHEMY_DATABASE_URI=URL.create(
                      "mysql+mysqlconnector",
                      username=os.environ.get("MYSQL_USER", "root"),
                      password=os.environ.get("MYSQL_PASSWORD", ""),
                      host=os.environ.get("MYSQL_HOST", "localhost"),
                      port=int(os.environ.get("MYSQL_PORT", "3306")),
                      database=os.environ.get("MYSQL_DATABASE", "brewdar_db"),
                  ),
                  SQLALCHEMY_TRACK_MODIFICATIONS=False,
                  SQLALCHEMY_ENGINE_OPTIONS={"pool_pre_ping": True},
                  UPLOAD_FOLDER=os.path.join(BASE_DIR, "uploads"),
                  CAFE_UPLOAD_FOLDER=os.path.join(BASE_DIR, "static", "uploads", "cafes"),
                  MAX_CONTENT_LENGTH=8 * 1024 * 1024)
db.init_app(app)
os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)
ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg", "webp"}


def current_user():
    user_id = session.get("user_id")
    return db.session.get(User, user_id) if user_id else None


@app.context_processor
def inject_user():
    return {"current_user": current_user(), "cafe_photo_src": cafe_photo_src,
            "cafe_form_csrf_token": issue_cafe_form_csrf_token}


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
    cafes = visible_cafes().order_by(Cafe.rating.is_(None).asc(), Cafe.rating.desc(), Cafe.name.asc()).limit(3).all()
    return render_template("home.html", cafes=cafes)


@app.route("/cafes")
def cafes():
    q = visible_cafes()
    search = request.args.get("q", "").strip()
    locality = request.args.get("city", request.args.get("locality", "")).strip()
    vibe = request.args.get("vibe", "").strip()
    cuisine = request.args.get("category", request.args.get("cuisine", "")).strip()
    price_range = request.args.get("price_range", "").strip()
    facility = request.args.get("facility", "").strip()
    max_cost = request.args.get("max_cost", type=int)
    min_rating = request.args.get("rating", type=float)
    if search:
        q = q.filter(db.or_(Cafe.name.ilike(f"%{search}%"), Cafe.locality.ilike(f"%{search}%"), Cafe.address.ilike(f"%{search}%")))
    if locality:
        q = q.filter(Cafe.locality.ilike(f"%{locality}%"))
    if vibe:
        q = q.filter(Cafe.vibe.ilike(f"%{vibe}%"))
    if cuisine:
        q = q.filter(Cafe.cuisine.ilike(f"%{cuisine}%"))
    if price_range:
        q = q.filter(db.or_(Cafe.price_range == price_range, Cafe.budget_range == price_range))
    if facility:
        q = q.filter(Cafe.facilities.ilike(f"%{facility}%"))
    if max_cost is not None:
        q = q.filter(Cafe.avg_cost.isnot(None), Cafe.avg_cost <= max_cost)
    if min_rating is not None:
        q = q.filter(Cafe.rating.isnot(None), Cafe.rating >= min_rating)
    return render_template("cafes.html", cafes=q.order_by(Cafe.rating.is_(None).asc(), Cafe.rating.desc(), Cafe.name.asc()).all())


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
        "features": cafe.facility_list,
        "opening_hours": cafe.display_hours,
        "contact": cafe.contact,
        "image": cafe_photo_src(cafe.photos[0]) if cafe.photos else None,
        "demo_data": cafe.info_source == "demo_seed_fictional",
    }
    if include_menu:
        data["menu"] = [serialize_menu_item(item) for category in cafe.categories for item in category.items]
    return data


@app.get("/discover")
def discover():
    return render_template("discover.html")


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
        if rating and 1 <= rating <= 5:
            from models import Review
            db.session.add(Review(cafe_id=cafe.id, user_id=user.id, rating=rating, body=request.form.get("body", "").strip()))
            cafe.rating = round(sum(r.rating for r in cafe.reviews) / (len(cafe.reviews) + 1), 1)
            db.session.commit()
            flash("Thanks for sharing your visit!", "success")
        return redirect(url_for("cafe_detail", cafe_id=cafe.id))
    return render_template("cafe_detail.html", cafe=cafe)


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
        if CafeClaim.query.filter_by(cafe_id=cafe.id, status="pending").first():
            flash("A claim is already being reviewed for this café.", "warning")
            return redirect(url_for("cafe_detail", cafe_id=cafe.id))
        details = request.form.get("verification_details", "").strip()
        if len(details) < 20:
            flash("Please provide at least 20 characters explaining how you can verify ownership.", "danger")
            return render_template("claim_cafe.html", cafe=cafe)
        claim = CafeClaim(cafe_id=cafe.id, active_cafe_id=cafe.id, claimant_id=user.id, verification_details=details,
                          evidence_url=safe_external_url(request.form.get("evidence_url")))
        db.session.add(claim)
        try:
            cafe.claim_status = "pending"
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            flash("A claim is already pending. The admin team will review it.", "warning")
            return redirect(url_for("cafe_detail", cafe_id=cafe.id))
        flash("Your claim was submitted for admin verification.", "success")
        return redirect(url_for("cafe_detail", cafe_id=cafe.id))
    if not user:
        return render_template("claim_cafe.html", cafe=cafe)
    if user.role != "owner":
        return render_template("claim_cafe.html", cafe=cafe)
    return render_template("claim_cafe.html", cafe=cafe)


@app.route("/recommendations")
def recommendations():
    cafes = visible_cafes().all()
    vibe = request.args.get("vibe", "").lower()
    budget = request.args.get("budget", type=int)
    facility = request.args.get("facility", "").lower()
    cuisine = request.args.get("cuisine", "").lower()
    def score(c):
        text_blob = " ".join([c.vibe or "", c.description or "", c.cuisine or "", c.facilities or "", " ".join(i.item_name for cat in c.categories for i in cat.items)]).lower()
        rating_score = (c.rating or 0) / 5 if c.rating is not None else 0
        return (4 if vibe and vibe in text_blob else 0) + (3 if budget is not None and c.avg_cost is not None and c.avg_cost <= budget else 0) + (2 if facility and facility in text_blob else 0) + (3 if cuisine and cuisine in text_blob else 0) + rating_score
    return render_template("recommendations.html", cafes=sorted(cafes, key=score, reverse=True), vibe=vibe, budget=budget, facility=facility, cuisine=cuisine)


@app.route("/compare")
def compare():
    ids = [int(x) for x in request.args.getlist("id") if x.isdigit()][:3]
    selected = visible_cafes().filter(Cafe.id.in_(ids)).all() if ids else []
    return render_template("compare.html", cafes=visible_cafes().order_by(Cafe.name).all(), selected=selected)


@app.route("/offers")
def offers():
    records = Offer.query.join(Cafe).filter(Cafe.approval_status == "approved", Cafe.is_active.is_(True)).order_by(Offer.valid_until.asc()).all()
    return render_template("offers.html", offers=records)


@app.route("/events")
def events():
    records = Event.query.join(Cafe).filter(Cafe.approval_status == "approved", Cafe.is_active.is_(True)).order_by(Event.event_date.asc()).all()
    return render_template("events.html", events=records)


@app.route("/favourites")
@login_required()
def favourites():
    user = current_user()
    return render_template("favourites.html", cafes=[f.cafe for f in user.favourites if f.cafe.approval_status == "approved" and f.cafe.is_active])


@app.post("/favourite/<int:cafe_id>")
@login_required()
def toggle_favourite(cafe_id):
    cafe = visible_cafes().filter_by(id=cafe_id).first_or_404()
    user = current_user()
    fav = Favourite.query.filter_by(user_id=user.id, cafe_id=cafe.id).first()
    if fav: db.session.delete(fav)
    else: db.session.add(Favourite(user_id=user.id, cafe_id=cafe.id))
    db.session.commit()
    return redirect(request.referrer or url_for("cafes"))


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        user = User.query.filter_by(email=request.form.get("email", "").lower().strip()).first()
        if user and check_password_hash(user.password_hash, request.form.get("password", "")):
            session.clear(); session["user_id"] = user.id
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
        role = request.form.get("role", "student")
        if role not in {"student", "owner"}: role = "student"
        if not username or "@" not in email or len(password) < 8:
            flash("Add a username, valid email, and password with at least 8 characters.", "danger")
        elif User.query.filter_by(email=email).first():
            flash("That email already has an account.", "warning")
        else:
            user = User(username=username, email=email, password_hash=generate_password_hash(password), role=role)
            db.session.add(user); db.session.commit(); session["user_id"] = user.id
            flash("Your account is ready. Café submissions are reviewed by our team.", "success")
            return redirect(safe_next(request.args.get("next")) or url_for("owner_dashboard" if role == "owner" else "home"))
    return render_template("register.html")


@app.get("/logout")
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


@app.route("/owner")
@app.route("/owner/dashboard")
@login_required("owner")
def owner_dashboard():
    return render_template("owner_dashboard.html", cafes=Cafe.query.filter_by(owner_id=current_user().id).all())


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
        if cafe_duplicate(values["name"], values["address"], values["locality"]):
            flash("A caf? with this name and location already exists.", "warning")
            return render_template("owner_cafe_form.html", cafe=None), 400
        cafe = Cafe(**values, owner_id=current_user().id, approval_status="pending",
                    claim_status="pending", verification_status="unverified", info_source="owner_submission")
        try:
            commit_cafe_record(cafe, request.files.get("main_photo"), request.files.getlist("additional_photos"))
        except ValueError as exc:
            flash(str(exc), "danger")
            return render_template("owner_cafe_form.html", cafe=None), 400
        flash("Caf? submitted for admin review. It will appear in discovery after approval.", "success")
        session.pop("cafe_form_csrf", None)
        return redirect(url_for("owner_dashboard"))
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
        cafe.info_source = "owner_updated"
        cafe.approval_status = "pending"
        try:
            commit_cafe_record(cafe, request.files.get("main_photo"), request.files.getlist("additional_photos"))
        except ValueError as exc:
            flash(str(exc), "danger")
            return render_template("owner_cafe_form.html", cafe=cafe), 400
        flash("Changes saved and sent for review.", "success")
        session.pop("cafe_form_csrf", None)
        return redirect(url_for("owner_dashboard"))
    return render_template("owner_cafe_form.html", cafe=cafe)


@app.post("/owner/cafe/<int:cafe_id>/menu")
@login_required("owner")
def owner_menu(cafe_id):
    cafe = get_or_404(Cafe, cafe_id); owns(cafe, require_approved=True)
    category_name = request.form.get("category", "Menu").strip()
    category = MenuCategory.query.filter_by(cafe_id=cafe.id, category_name=category_name).first()
    if not category: category = MenuCategory(cafe_id=cafe.id, category_name=category_name); db.session.add(category); db.session.flush()
    db.session.add(MenuItem(category_id=category.id, item_name=request.form.get("item", "").strip(), price=request.form.get("price", type=int) or 0)); db.session.commit()
    flash("Menu item added.", "success"); return redirect(url_for("owner_dashboard"))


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
    return redirect(url_for("owner_dashboard"))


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
    return redirect(url_for("owner_dashboard"))


@app.post("/owner/photo/<int:photo_id>/delete")
@login_required("owner")
def owner_delete_photo(photo_id):
    photo = get_or_404(CafePhoto, photo_id)
    owns(photo.cafe, require_approved=True)
    if photo.is_main:
        replacement = next((candidate for candidate in photo.cafe.photos if candidate.id != photo.id), None)
        if replacement:
            replacement.is_main = True
    db.session.delete(photo)
    db.session.commit()
    flash("Photo removed from the café listing.", "info")
    return redirect(url_for("owner_dashboard"))


@app.post("/owner/cafe/<int:cafe_id>/offer")
@login_required("owner")
def owner_offer(cafe_id):
    cafe = get_or_404(Cafe, cafe_id); owns(cafe, require_approved=True)
    db.session.add(Offer(cafe_id=cafe.id, title=request.form.get("title", "").strip(), description=request.form.get("description", ""), discount_details=request.form.get("discount", ""))); db.session.commit()
    flash("Offer published.", "success"); return redirect(url_for("owner_dashboard"))


@app.post("/owner/cafe/<int:cafe_id>/event")
@login_required("owner")
def owner_event(cafe_id):
    cafe = get_or_404(Cafe, cafe_id); owns(cafe, require_approved=True)
    date_text = request.form.get("date")
    db.session.add(Event(cafe_id=cafe.id, title=request.form.get("title", "").strip(), description=request.form.get("description", ""), event_date=date.fromisoformat(date_text) if date_text else None)); db.session.commit()
    flash("Event published.", "success"); return redirect(url_for("owner_dashboard"))


@app.post("/owner/<kind>/<int:item_id>/delete")
@login_required("owner")
def owner_delete_item(kind, item_id):
    model = Offer if kind == "offer" else Event if kind == "event" else None
    if not model: abort(404)
    item = get_or_404(model, item_id); owns(item.cafe); db.session.delete(item); db.session.commit(); flash("Removed.", "info")
    return redirect(url_for("owner_dashboard"))


@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    if request.method == "POST":
        user = User.query.filter_by(email=request.form.get("email", "").lower().strip(), role="admin").first()
        if user and check_password_hash(user.password_hash, request.form.get("password", "")):
            session.clear(); session["user_id"] = user.id; return redirect(url_for("admin_dashboard"))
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
    return render_template("admin_dashboard.html", pending=Cafe.query.filter_by(approval_status="pending").all(), cafes=Cafe.query.order_by(Cafe.created_at.desc()).all(), users=User.query.order_by(User.created_at.desc()).all(), pending_claims=CafeClaim.query.filter_by(status="pending").order_by(CafeClaim.created_at.asc()).all())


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
        return redirect(url_for("admin_dashboard"))
    return render_template("admin_cafe_form.html", cafe=cafe)


@app.post("/admin/cafe/<int:cafe_id>/<action>")
@login_required("admin")
def admin_cafe_action(cafe_id, action):
    cafe = get_or_404(Cafe, cafe_id)
    if action == "approve":
        cafe.approval_status = "approved"
        if cafe.owner_id:
            cafe.claim_status = "claimed"
            cafe.verification_status = "verified"
    elif action == "reject":
        cafe.approval_status = "rejected"
        if cafe.claim_status == "pending" and cafe.owner_id:
            cafe.owner_id = None
            cafe.claim_status = "unclaimed"
            cafe.verification_status = "unverified"
    elif action == "delete": db.session.delete(cafe)
    else: abort(404)
    db.session.commit(); flash("Listing updated.", "success"); return redirect(url_for("admin_dashboard"))


@app.post("/admin/claim/<int:claim_id>/<action>")
@login_required("admin")
def admin_claim_action(claim_id, action):
    claim = get_or_404(CafeClaim, claim_id)
    if claim.status != "pending":
        flash("This claim has already been reviewed.", "info")
        return redirect(url_for("admin_dashboard"))
    cafe = claim.cafe
    if action == "approve":
        if cafe.claim_status != "pending" or cafe.owner_id is not None:
            abort(409)
        cafe.owner_id = claim.claimant_id
        cafe.claim_status = "claimed"
        cafe.verification_status = "verified"
        claim.status = "approved"
        claim.active_cafe_id = None
    elif action == "reject":
        claim.status = "rejected"
        claim.active_cafe_id = None
        claim.admin_note = request.form.get("admin_note", "").strip() or None
        cafe.claim_status = "unclaimed"
        cafe.verification_status = "unverified"
    else:
        abort(404)
    claim.reviewed_at = utcnow()
    db.session.commit()
    flash("Claim approved; café ownership verified." if action == "approve" else "Claim rejected; café remains unclaimed.", "success")
    return redirect(url_for("admin_dashboard"))


@app.post("/admin/cafe/<int:cafe_id>/active/<state>")
@login_required("admin")
def admin_cafe_active(cafe_id, state):
    if state not in {"activate", "deactivate"}:
        abort(404)
    cafe = get_or_404(Cafe, cafe_id)
    cafe.is_active = state == "activate"
    db.session.commit()
    flash("Café activated." if cafe.is_active else "Café deactivated.", "success")
    return redirect(url_for("admin_dashboard"))


@app.get("/admin/cafes/sample.csv")
@login_required("admin")
def admin_csv_sample():
    headers = ["name", "address", "locality", "description", "contact", "opening_hours", "cuisine", "price_range", "avg_cost", "maps_url", "website_url", "instagram_url", "rating", "rating_source", "info_source", "image_url", "image_source_url", "menu", "menu_info", "verification_source_url", "verified_date"]
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(headers)
    return Response(output.getvalue(), mimetype="text/csv", headers={"Content-Disposition": "attachment; filename=brewdar_cafes_template.csv"})


@app.post("/admin/cafes/import")
@login_required("admin")
def admin_csv_import():
    upload = request.files.get("file")
    if not upload or not upload.filename.lower().endswith(".csv"):
        flash("Choose a .csv file to import.", "danger")
        return redirect(url_for("admin_dashboard"))
    try:
        text_data = upload.stream.read().decode("utf-8-sig")
        reader = csv.DictReader(io.StringIO(text_data))
        if not reader.fieldnames or "name" not in {h.strip().lower() for h in reader.fieldnames}:
            raise ValueError("CSV must include a name column.")
        accepted, errors, seen = [], [], set()
        for line, raw in enumerate(reader, start=2):
            row = {(key or "").strip().lower(): (value or "").strip() for key, value in raw.items()}
            name = row.get("name", "")
            address, locality = row.get("address") or None, row.get("locality") or None
            if not name:
                errors.append(f"Row {line}: name is required."); continue
            duplicate_in_file = any(same_cafe_identity(name, address, locality, *previous) for previous in seen)
            if duplicate_in_file or cafe_duplicate(name, address, locality):
                errors.append(f"Row {line}: duplicate café skipped."); continue
            seen.add((name, address, locality))
            try:
                rating = float(row["rating"]) if row.get("rating") else None
                cost = int(row["avg_cost"]) if row.get("avg_cost") else None
                verified_date = date.fromisoformat(row["verified_date"]) if row.get("verified_date") else None
                if rating is not None and not 0 <= rating <= 5: raise ValueError("rating must be between 0 and 5")
                if cost is not None and cost < 0: raise ValueError("avg_cost cannot be negative")
                menu = json.loads(row["menu"]) if row.get("menu") else []
                if not isinstance(menu, list): raise ValueError("menu must be a JSON array")
                for item in menu:
                    if not isinstance(item, dict) or not item.get("item") or not item.get("category") or int(item.get("price", -1)) < 0:
                        raise ValueError("each menu item needs category, item, and a non-negative price")
            except (TypeError, ValueError) as exc:
                errors.append(f"Row {line}: {exc}."); continue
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
    except (UnicodeDecodeError, csv.Error, ValueError) as exc:
        db.session.rollback()
        flash(f"CSV import stopped: {exc}", "danger")
        return redirect(url_for("admin_dashboard"))
    message = f"Imported {len(accepted)} café(s)."
    if errors: message += " " + " ".join(errors[:8])
    flash(message, "success" if not errors else "warning")
    return redirect(url_for("admin_dashboard"))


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
    db.session.delete(user); db.session.commit(); flash("Account removed.", "info"); return redirect(url_for("admin_dashboard"))


@app.get("/uploads/<path:filename>")
def uploaded_file(filename):
    from flask import send_from_directory
    return send_from_directory(app.config["UPLOAD_FOLDER"], filename)


@app.get("/about")
def about(): return render_template("about.html")


@app.route("/contact", methods=["GET", "POST"])
def contact():
    if request.method == "POST": flash("Thanks for reaching out. We’ll be in touch soon.", "success"); return redirect(url_for("contact"))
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
