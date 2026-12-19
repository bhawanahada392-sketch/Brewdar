"""Review only explicitly editable attributes and keep unapproved photos private."""
import io
import secrets
from pathlib import Path

from PIL import Image, ImageOps
from flask import abort, request
from models import ActivityLog, CafePhoto, ListingImage, db


FIELDS = {
    "name": "Name", "locality": "Locality", "address": "Address",
    "description": "Description", "contact": "Phone", "email": "Email",
    "cuisine": "Category", "price_range": "Price range", "avg_cost": "Cost for two (₹)",
    "facilities": "Features", "vibe": "Vibe", "opening_hours": "Hours",
    "maps_url": "Map link", "website_url": "Website", "instagram_url": "Instagram",
    "latitude": "Latitude", "longitude": "Longitude",
}
ALIASES = {"city": "locality", "contact_number": "contact", "category": "cuisine",
           "features": "facilities", "maps_link": "maps_url", "budget_range": "price_range"}


def lock(model, key):
    record = db.session.get(model, key, with_for_update=True, populate_existing=True)
    if record is None:
        abort(404)
    return record


def log(actor, action, kind, key, **details):
    db.session.add(ActivityLog(actor_id=actor.id, action=action, entity_type=kind,
                               entity_id=key, details=details))


def changes(cafe, values):
    submitted = {ALIASES.get(k, k) for k in request.form}
    old = {key: getattr(cafe, key) for key in FIELDS}
    old.update(price_range=cafe.display_price_range, opening_hours=cafe.display_hours)
    updates = {k: v for k, v in values.items() if k in FIELDS and k in submitted and old[k] != v}
    return {key: old[key] for key in updates}, updates


def apply_fields(cafe, values):
    for key, value in values.items():
        if key not in FIELDS:
            abort(400)
        setattr(cafe, key, value)
    # Legacy text columns are narrower. The full value lives in the public field.
    if "opening_hours" in values:
        cafe.open_hours = (cafe.opening_hours or "")[:120] or None
    if "price_range" in values:
        cafe.budget_range = (cafe.price_range or "")[:40] or None


def clean_image(upload):
    kind = {".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG", ".webp": "WEBP"}.get(
        Path(upload.filename).suffix.lower())
    if not kind or upload.mimetype != "image/" + kind.lower():
        raise ValueError("Choose a JPG, PNG or WebP with a matching file type.")
    try:
        with Image.open(upload.stream, formats=[kind]) as image:
            if image.width * image.height > 16000000 or getattr(image, "is_animated", False):
                raise ValueError("Choose a still photo of at most 16 megapixels.")
            image.load()
            result = ImageOps.exif_transpose(image).convert("RGB")
            result.thumbnail((1920, 1920))
            result.info.clear()
            buffer = io.BytesIO()
            result.save(buffer, "JPEG", quality=88)
            return buffer.getvalue()
    except (OSError, SyntaxError, OverflowError, Image.DecompressionBombError) as exc:
        raise ValueError("The photo could not be read. Choose a different JPG, PNG or WebP.") from exc


def stage_images(cafe, owner):
    main = request.files.get("main_photo")
    extras = [f for f in request.files.getlist("additional_photos") if f.filename]
    if len(extras) > 8:
        raise ValueError("Choose up to eight additional photos.")
    files = ([main] if main and main.filename else []) + extras
    images = [(file is main, clean_image(file)) for file in files]
    for cover, data in images:
        photo = CafePhoto(cafe_id=cafe.id, image_url="/cafe-photo/" + secrets.token_hex(16) + ".jpg",
                          is_approved=False, is_main=False)
        db.session.add(photo)
        db.session.flush()
        db.session.add(ListingImage(photo_id=photo.id, owner_id=owner.id, cover=cover, data=data))
        log(owner, "submit_photo", "photo", photo.id, cafe_id=cafe.id)
    return len(images)
