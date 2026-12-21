"""Private student onboarding and editing. No preferences feed discovery or ranking."""
import io
from pathlib import Path
import re
import secrets

from flask import abort, flash, redirect, render_template, request, send_file, url_for
from PIL import Image, ImageOps

from models import StudentProfile, User, db


GENDER_ICONS = {"Male": "mars", "Female": "venus", "Prefer not to say": "lock"}
GENDERS = ("Woman", "Man", "Non-binary", "Another gender", "Prefer not to say")
AGES = ("Under 18", "18–24", "25–34", "35–44", "45+", "Prefer not to say")
QUESTIONS = (
    "What’s your gender?",
    "What’s your age group?",
    "What’s your usual cafe budget?",
    "What do you look for in a cafe?",
    "Would you like a profile photo?",
)
PRESETS = ((0, 149), (150, 299), (300, 499), (500, 799), (800, 1499))
PHOTO_TYPES = {
    ".jpg": ("JPEG", "image/jpeg"), ".jpeg": ("JPEG", "image/jpeg"),
    ".png": ("PNG", "image/png"), ".webp": ("WEBP", "image/webp"),
}
PHOTO_LIMIT = 2 * 1024 * 1024


class InputError(ValueError):
    def __init__(self, message, group=None):
        super().__init__(message)
        self.group = group


def required_step(user):
    """Only new registrations opt in. The last step is always optional."""
    if user and user.role == "student":
        return db.session.scalar(db.select(StudentProfile.step).where(
            StudentProfile.user_id == user.id, StudentProfile.guided_onboarding.is_(True),
            StudentProfile.step.between(1, 4)))


def _record(user, *, writing=False):
    # The authenticated account is the only identifier used, including on first edit.
    if writing:
        if "user_id" in request.form or "user_id" in request.args:
            abort(400)
        db.session.get(User, user.id, with_for_update=True)
    return db.session.get(StudentProfile, user.id, with_for_update=writing)


def _choices(values, saved, kind):
    # Previously saved choices can be kept or deselected if directory tags change.
    tags = {value.casefold(): value for value in sorted(values[kind], reverse=True)}
    tags.update({value.casefold(): value for value in saved or []})
    return sorted(tags.values(), key=str.casefold)


def _context(profile, filters, step=None):
    values = filters() if step in (None, 4) else {"category": [], "vibe": []}
    categories = _choices(values, profile.cuisines, "category")
    vibes = _choices(values, profile.vibes, "vibe")
    guided = profile.guided_onboarding
    if guided and step in (None, 4):
        # Keep setup possible on a sparse directory with Brewdar's existing tags.
        if not categories or not vibes or len(categories) + len(vibes) < 3:
            categories = _choices({"category": ["Coffee", "Bakery"]}, categories, "category")
            vibes = _choices({"vibe": ["Coffee & conversation", "Sweet treats"]}, vibes, "vibe")
    return dict(prefs=profile, genders=tuple(GENDER_ICONS) if guided else GENDERS,
                gender_icons=GENDER_ICONS, ages=AGES, presets=PRESETS,
                categories=categories, vibes=vibes, guided=guided,
                step=step, questions=QUESTIONS)


def _single(field):
    values = request.form.getlist(field)
    if len(values) > 1:
        raise InputError("Choose one answer and try again.")
    return values[0] if values else ""


def _choice(field, options, required=False):
    value = _single(field)
    if required and value not in options:
        raise InputError("Choose one option to continue. You can select Prefer not to say.")
    if value and value not in options:
        raise InputError("Choose a listed option or leave the question unanswered.")
    return value or None


def _multiple(field, options):
    values = request.form.getlist(field)
    if len(values) > len(options) or not set(values).issubset(options):
        raise InputError("Choose cuisines and vibes from the list and try again.", "tastes")
    return list(dict.fromkeys(values))


def _answers(context, step=None):
    data = {}
    guided = context["guided"]
    required = guided and step is not None
    if step in (None, 1):
        data["gender"] = _choice("gender", context["genders"], required)
    if step in (None, 2):
        data["age_group"] = _choice("age_group", AGES, required)
    if step in (None, 3):
        low, high = _single("budget_min"), _single("budget_max")
        if low or high or required:
            if not all(re.fullmatch("[0-9]{1,6}", n) for n in (low, high)):
                raise InputError("Enter both amounts in whole rupees from ₹0 to ₹9,99,999.", "budget")
            if int(low) > int(high):
                raise InputError("The minimum budget can’t be higher than the maximum. Check both amounts.", "budget")
            low, high = int(low), int(high)
        else:
            low = high = None
        data.update(budget_min=low, budget_max=high)
    if step in (None, 4):
        data.update(cuisines=_multiple("category", context["categories"]),
                    vibes=_multiple("vibe", context["vibes"]))
        if guided:
            cuisines, vibes = data["cuisines"], data["vibes"]
            if (not cuisines or not vibes or len(cuisines) + len(vibes) != 3
                    or len(request.form.getlist("category")) + len(request.form.getlist("vibe")) != 3):
                raise InputError("Choose exactly three preferences, including at least one cuisine and one vibe.", "tastes")
    return data


def _photo(required):
    files = request.files.getlist("photo")
    if len(files) > 1:
        raise InputError("Choose one photo at a time.")
    if not files or not files[0].filename:
        if required:
            raise InputError("Choose a photo to upload.")
        return {}
    upload = files[0]
    expected = PHOTO_TYPES.get(Path(upload.filename).suffix.lower())
    if not expected or upload.mimetype != expected[1]:
        raise InputError("Choose a JPG, PNG or WebP photo with a matching file type.")
    content = upload.stream.read(PHOTO_LIMIT + 1)
    if len(content) > PHOTO_LIMIT:
        raise InputError("Choose a photo up to 2 MB and try again.")
    try:
        with Image.open(io.BytesIO(content), formats=[expected[0]]) as source:
            if max(source.size) > 4096 or source.width * source.height > 12_000_000:
                raise InputError("Choose a photo up to 4096 pixels per side and 12 megapixels.")
            if getattr(source, "is_animated", False):
                raise InputError("Choose a still photo.")
            source.verify()
        with Image.open(io.BytesIO(content), formats=[expected[0]]) as source:
            source.load()
            oriented = ImageOps.exif_transpose(source)
            square = ImageOps.fit(oriented.convert("RGBA"), (512, 512), Image.Resampling.LANCZOS)
            # A fresh image discards original metadata, GPS, filename and trailing data.
            clean = Image.new("RGB", square.size, "white")
            clean.paste(square, mask=square.getchannel("A"))
            output = io.BytesIO()
            clean.save(output, "JPEG", quality=85)
    except InputError:
        raise
    except (OSError, SyntaxError, ValueError, OverflowError, Image.DecompressionBombError) as exc:
        raise InputError("This photo could not be read. Try another JPG, PNG or WebP.") from exc
    return {"photo": output.getvalue(), "photo_name": secrets.token_hex(16) + ".jpg"}


def photo_response(user, filename):
    profile = _record(user)
    if not profile or filename != profile.photo_name or not profile.photo:
        abort(404)
    response = send_file(io.BytesIO(profile.photo), mimetype="image/jpeg",
                         download_name=profile.photo_name, conditional=False, etag=False)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
    return response


def render_profile(user, filters, name_error=None):
    profile = _record(user) or StudentProfile(user_id=user.id)
    return render_template("profile.html", user=user, name_error=name_error, **_context(profile, filters))


def _save(profile, changes):
    for key, value in changes.items():
        setattr(profile, key, value)
    db.session.add(profile)
    db.session.commit()


def edit(user, section, filters):
    profile = _record(user, writing=True) or StudentProfile(user_id=user.id)
    context = _context(profile, filters)
    try:
        if section == "preferences":
            changes = _answers(context)
            message = "Preferences saved."
        elif section == "upload":
            changes = _photo(required=True)
            message = "Profile photo saved."
        else:
            changes = {"photo": None, "photo_name": None}
            message = "Profile photo removed."
    except InputError as exc:
        return render_template("profile.html", user=user, retry=section, field_error=str(exc),
                               error_group=exc.group or section, **context), 400
    _save(profile, changes)
    flash(message, "success")
    return redirect(url_for("profile"))


def question(user, step, filters):
    if not 1 <= step <= len(QUESTIONS):
        abort(404)
    writing = request.method == "POST"
    profile = _record(user, writing=writing)
    if not profile or not profile.step:
        return redirect(url_for("home"))
    # A guided student may revisit answers, never jump over a missing one.
    if step > profile.step or (not profile.guided_onboarding and step != profile.step):
        return redirect(url_for("student_onboarding", step=profile.step))
    context = _context(profile, filters, step)
    if not writing:
        return render_template("onboarding.html", user=user, **context)
    try:
        action = _single("action")
        if action == "skip" and (step == 5 or not profile.guided_onboarding):
            _save(profile, {"step": None})
            flash("You can edit your answers in Profile at any time.", "info")
            return redirect(url_for("home"))
        if action == "back" and step > 1:
            if profile.guided_onboarding:
                return redirect(url_for("student_onboarding", step=step - 1))
            changes = {"step": step - 1}
        elif action == "next" and step < 5:
            changes = _answers(context, step)
            changes["step"] = max(step + 1, profile.step)
        elif action == "finish" and step == 5:
            changes = _photo(required=False)
            changes["step"] = None
        else:
            abort(400)
    except InputError as exc:
        flash(str(exc), "danger")
        return render_template("onboarding.html", user=user, retry="preferences", **context), 400
    _save(profile, changes)
    if not profile.step:
        flash("Your profile is ready. You can change your answers in Profile.", "success")
        return redirect(url_for("home"))
    next_step = step + 1 if action == "next" else profile.step
    return redirect(url_for("student_onboarding", step=next_step))
