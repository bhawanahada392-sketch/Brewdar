"""Authentication helpers for Brewdar. No reset secrets in URL paths or logs."""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from email.message import EmailMessage
import hashlib
import hmac
import os
import re
import secrets
import smtplib
import ssl
from urllib.parse import parse_qs, urlsplit

from flask import (current_app, flash, g, redirect, render_template,
                   request, session, url_for)
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from werkzeug.exceptions import HTTPException
from werkzeug.security import check_password_hash, generate_password_hash

from student_profiles import required_step
from models import AuthLimit, Cafe, LoginSession, MenuImport, User, db, utcnow

ROLES = {"student", "owner", "admin"}
WINDOW = timedelta(minutes=15)
RESET_LIFETIME = timedelta(minutes=30)
DUMMY_HASH = generate_password_hash(secrets.token_urlsafe(32))
CONFIRMATION = "If that email is registered, we’ll send a password reset link. Check your inbox and spam folder."


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def valid_email(value):
    return len(value) <= 160 and re.fullmatch(
        r"[a-z0-9.!#$%&'*+/=?^_`{|}~-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)+", value)


def current_user():
    if "account" not in g:
        nonce = session.get("login_nonce")
        user_id = session.get("user_id")
        g.account = None
        if nonce and user_id:
            user = db.session.scalar(db.select(User).join(LoginSession).where(
                LoginSession.digest == digest(nonce), LoginSession.expires_at > utcnow(),
                User.id == user_id))
            if user and user.role in ROLES:
                g.account = user
        if user_id and not g.account:
            session.clear()
    return g.account


def revoke_current():
    if session.get("login_nonce"):
        db.session.execute(db.delete(LoginSession).where(
            LoginSession.digest == digest(session["login_nonce"])))
    session.clear()
    g.pop("account", None)


def start_session(user):
    revoke_current()
    nonce = secrets.token_urlsafe(32)
    db.session.add(LoginSession(user_id=user.id, digest=digest(nonce),
                                expires_at=utcnow() + current_app.permanent_session_lifetime))
    db.session.commit()
    session.update(user_id=user.id, login_nonce=nonce)
    session.permanent = True
    g.account = user


def managed_cafes(user):
    return Cafe.query.filter_by(owner_id=user.id, is_active=True, approval_status="approved",
                                claim_status="claimed", verification_status="verified")


def landing(user):
    if user.role == "admin":
        return url_for("admin_dashboard")
    if user.role == "owner":
        return url_for("owner_dashboard" if managed_cafes(user).first() else "owner_onboarding")
    return url_for("home")


PUBLIC = {"cafes", "cafe_detail", "compare", "offers", "events", "about", "contact",
          "discover", "recommendations", "notifications", "profile"}
DESTINATIONS = {
    "student": {"home", "bookings", "favourites"},
    "owner": {"owner_dashboard", "owner_workspace", "owner_onboarding", "owner_new_cafe",
              "owner_edit_cafe", "owner_menu_import_review", "claim_cafe"},
    "admin": {"admin_dashboard", "admin_cafes", "admin_photos", "admin_claims",
              "admin_moderation", "admin_activity", "admin_contacts", "admin_accounts",
              "admin_cafe_form"},
}
OWNER_SECTIONS = {"cafes", "information", "menu", "photos", "offers", "events",
                  "bookings", "booking-settings", "reviews", "analytics"}


def safe_next(value):
    user = current_user()
    if not user or not value or len(value) > 2048 or not value.startswith("/"):
        return None
    if (re.search(r"[\\#\x00-\x20\x7f]|%(?![0-9a-fA-F]{2})", value)
            or not value.isascii()):
        return None
    path, _, query = value.partition("?")
    if not re.fullmatch(r"/[a-zA-Z0-9_/-]*", path) or "//" in path:
        return None
    try:
        endpoint, args = current_app.url_map.bind("localhost").match(path, method="GET")
        params = parse_qs(query, keep_blank_values=True, errors="strict", max_num_fields=80)
    except (HTTPException, ValueError):
        return None
    if endpoint not in PUBLIC | DESTINATIONS[user.role]:
        return None
    if any(re.search(r"[\\\x00-\x1f\x7f]", v) for key, vs in params.items() for v in [key, *vs]):
        return None
    if any(isinstance(v, int) and v > 2147483647 for v in args.values()):
        return None
    if endpoint == "admin_dashboard":
        return url_for(endpoint)
    if endpoint in {"owner_dashboard", "owner_workspace", "owner_edit_cafe", "owner_menu_import_review"}:
        owned = managed_cafes(user)
        if endpoint == "owner_workspace" and args["section"] not in OWNER_SECTIONS:
            return None
        if endpoint == "owner_menu_import_review":
            draft = db.session.get(MenuImport, args["import_id"])
            if not draft or draft.owner_id != user.id:
                return None
            owned = owned.filter_by(id=draft.cafe_id)
        if args.get("cafe_id") is not None:
            owned = owned.filter_by(id=args["cafe_id"])
        if "cafe_id" in params:
            ids = params["cafe_id"]
            if len(ids) != 1 or not re.fullmatch(r"[0-9]{1,10}", ids[0]):
                return None
            owned = owned.filter_by(id=int(ids[0]))
        if not owned.first():
            return None
    if endpoint in {"cafe_detail", "claim_cafe"}:
        cafe = Cafe.query.filter_by(id=args["cafe_id"], approval_status="approved", is_active=True).first()
        if not cafe or (endpoint == "claim_cafe" and (cafe.owner_id or cafe.claim_status != "unclaimed")):
            return None
    if endpoint == "admin_cafe_form" and "cafe_id" in args and not db.session.get(Cafe, args["cafe_id"]):
        return None
    return value


def _bucket(kind, scope, value):
    return hmac.new(current_app.secret_key.encode(), f"{kind}:{scope}:{value}".encode(),
                    hashlib.sha256).hexdigest()


def _reserve(key, maximum, now):
    # Upsert locks the bucket even on the first concurrent request. Both
    # counters are reserved before hashing or delivery, across all workers.
    fields = dict(bucket=key, attempts=0, expires_at=now + WINDOW)
    if db.engine.dialect.name == "mysql":
        stmt = mysql_insert(AuthLimit).values(**fields).on_duplicate_key_update(bucket=key)
    else:
        stmt = sqlite_insert(AuthLimit).values(**fields).on_conflict_do_nothing()
    db.session.execute(stmt)
    row = db.session.get(AuthLimit, key, with_for_update=True, populate_existing=True)
    if row.expires_at <= now:
        row.attempts, row.expires_at = 0, now + WINDOW
    if row.attempts >= maximum:
        return False
    row.attempts += 1
    return True


def reserve(kind, email):
    login = kind == "login"
    now = utcnow()
    # Occasionally reclaim old, indexed rows without keeping an address log.
    if secrets.randbelow(100) == 0:
        db.session.execute(db.delete(AuthLimit).where(AuthLimit.expires_at < now - WINDOW))
        db.session.execute(db.delete(LoginSession).where(LoginSession.expires_at < now))
        db.session.commit()
    ip = _bucket(kind, "ip", request.remote_addr or "local")
    account = _bucket(kind, "email", email)
    allowed = (_reserve(ip, 30 if login else 15, now)
               and _reserve(account, 5 if login else 3, now))
    db.session.commit()
    return (ip, account) if allowed else None


def authenticate(admin_only=False):
    template = "admin_login.html" if admin_only else "login.html"
    if request.method == "GET":
        return render_template(template)
    email = request.form.get("email", "").strip().lower()
    password = request.form.get("password", "")
    keys = reserve("login", email)
    if not keys:
        flash("Too many login attempts. Try again in 15 minutes.", "warning")
        return render_template(template), 429, {"Retry-After": "900"}
    user = User.query.filter_by(email=email).first() if len(email) <= 160 else None
    original = user.password_hash if user else DUMMY_HASH
    valid = len(password) <= 1024 and check_password_hash(original, password)
    if valid and user and user.email.lower() == email and user.role in ROLES and (not admin_only or user.role == "admin"):
        # Serialize new sessions with password changes. Re-check after hashing.
        user = db.session.get(User, user.id, with_for_update=True, populate_existing=True)
        if user and user.password_hash == original and user.role in ROLES and (
                not admin_only or user.role == "admin"):
            ip, account = keys
            db.session.execute(db.update(AuthLimit).where(
                AuthLimit.bucket == ip, AuthLimit.attempts > 0).values(attempts=AuthLimit.attempts - 1))
            db.session.execute(db.delete(AuthLimit).where(AuthLimit.bucket == account))
            start_session(user)
            step = required_step(user)
            if step:
                return redirect(url_for("student_onboarding", step=step))
            flash(f"Welcome back, {user.username}.", "success")
            destination = safe_next(request.args.get("next"))
            return redirect(destination or landing(user))
    flash("Email or password wasn’t recognized.", "danger")
    return render_template(template)


def _smtp(app, message):
    try:
        with smtplib.SMTP_SSL(app.config["SMTP_HOST"], app.config["SMTP_PORT"],
                              context=ssl.create_default_context(), timeout=10) as client:
            if app.config["SMTP_USER"]:
                client.login(app.config["SMTP_USER"], app.config["SMTP_PASSWORD"])
            client.send_message(message)
    except (OSError, smtplib.SMTPException, ValueError):
        app.logger.error("Recovery mail delivery failed. Check SMTP configuration.")


def issue_link(user, setup=False):
    app = current_app._get_current_object()
    token = secrets.token_urlsafe(32)
    user.reset_digest = digest(token)
    # MySQL DATETIME can round fractional seconds up. Never extend the deadline.
    user.reset_expires_at = utcnow().replace(microsecond=0) + RESET_LIFETIME
    message = EmailMessage()
    message["From"] = app.config["MAIL_FROM"]
    message["To"] = user.email
    verb = "Set" if setup else "Reset"
    message["Subject"] = f"{verb} your Brewdar password"
    link = app.config["BREWDAR_ORIGIN"] + "/reset-password#" + token
    message.set_content(f"{verb} your Brewdar password using this single-use link within 30 minutes:\n\n"
                        f"{link}\n\nIf you didn't request this, ignore this email.")
    db.session.commit()
    if "mail_outbox" in app.extensions:
        app.extensions["mail_outbox"].append(message)
    else:
        app.extensions["mail_executor"].submit(_smtp, app, message)


def forgot_password():
    if request.method == "GET":
        return render_template("recovery.html", stage="request")
    email = request.form.get("email", "").strip().lower()
    if reserve("reset", email) and valid_email(email):
        user = User.query.filter_by(email=email).with_for_update().first()
        if user and user.email.lower() == email and user.role in ROLES:
            issue_link(user)
    return render_template("recovery.html", stage="sent", confirmation=CONFIRMATION)


def reset_user(key, lock=False):
    if not key:
        return None
    q = User.query.filter_by(reset_digest=key)
    if lock:
        q = q.populate_existing().with_for_update()
    user = q.first()
    if user and user.role in ROLES and user.reset_expires_at and user.reset_expires_at > utcnow():
        return user
    return None


def reset_password():
    # The fragment is exchanged by POST so tokens never appear in access logs.
    if request.method == "POST" and "token" in request.form:
        token = request.form["token"]
        session.pop("reset_digest", None)
        session.pop("reset_form", None)
        if re.fullmatch(r"[A-Za-z0-9_-]{43}", token) and reset_user(digest(token)):
            session["reset_digest"] = digest(token)
            session["reset_form"] = secrets.token_urlsafe(24)
        return redirect(url_for("reset_password"))
    key = session.get("reset_digest")
    if not reset_user(key):
        session.pop("reset_digest", None)
        return render_template("recovery.html", stage="invalid"), 400 if request.method == "POST" else 200
    if request.method == "GET":
        return render_template("recovery.html", stage="change")
    if request.form.get("reset_form") != session.get("reset_form") or not session.get("reset_form"):
        return render_template("recovery.html", stage="invalid"), 400
    pw = request.form.get("password", "")
    if not 12 <= len(pw) <= 1024 or not pw.strip() or pw != request.form.get("confirm_password"):
        flash("Enter matching passwords of 12 to 1,024 characters.", "danger")
        return render_template("recovery.html", stage="change"), 400
    new_hash = generate_password_hash(pw)
    user = reset_user(key, lock=True)
    if not user:
        session.pop("reset_digest", None)
        return render_template("recovery.html", stage="invalid"), 400
    user.password_hash = new_hash
    user.reset_digest = user.reset_expires_at = None
    db.session.execute(db.delete(LoginSession).where(LoginSession.user_id == user.id))
    db.session.execute(db.delete(AuthLimit).where(
        AuthLimit.bucket == _bucket("login", "email", user.email.lower())))
    revoke_current()
    db.session.commit()
    flash("Your password has been updated. Please log in again.", "success")
    return redirect(url_for("login"))


def configure_auth(app, production):
    origin = os.getenv("BREWDAR_ORIGIN", "" if production else "http://localhost:5000").rstrip("/")
    parsed = urlsplit(origin)
    if (not parsed.hostname or parsed.username or parsed.password or parsed.path or parsed.query
            or parsed.fragment or parsed.scheme not in ("https", "http")
            or (production and parsed.scheme != "https")
            or (not production and parsed.hostname not in {"127.0.0.1", "localhost", "::1"})):
        raise RuntimeError("Set BREWDAR_ORIGIN to the trusted site origin (HTTPS in production).")
    app.config.update(BREWDAR_ORIGIN=origin, MAIL_FROM=os.getenv("MAIL_FROM", "noreply@brewdar.test"))
    if production:
        if not os.getenv("SMTP_HOST") or not os.getenv("MAIL_FROM"):
            raise RuntimeError("Configure SMTP_HOST and MAIL_FROM for production recovery.")
        app.config.update(SMTP_HOST=os.environ["SMTP_HOST"], SMTP_PORT=int(os.getenv("SMTP_PORT", "465")),
                          SMTP_USER=os.getenv("SMTP_USER"), SMTP_PASSWORD=os.getenv("SMTP_PASSWORD"))
        app.extensions["mail_executor"] = ThreadPoolExecutor(max_workers=2)
    else:
        # Process-local test catcher only. No network or inbox HTTP endpoint.
        app.extensions["mail_outbox"] = deque(maxlen=100)
    app.add_url_rule("/forgot-password", view_func=forgot_password, methods=["GET", "POST"])
    app.add_url_rule("/reset-password", view_func=reset_password, methods=["GET", "POST"])
