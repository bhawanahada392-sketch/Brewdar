from datetime import datetime, timezone
from flask_sqlalchemy import SQLAlchemy

db = SQLAlchemy()


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


class User(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), nullable=False)
    email = db.Column(db.String(160), unique=True, nullable=False, index=True)
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(20), nullable=False, default="student")
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    cafes = db.relationship("Cafe", back_populates="owner", passive_deletes=True)
    favourites = db.relationship("Favourite", back_populates="user", cascade="all, delete-orphan")
    cafe_claims = db.relationship("CafeClaim", back_populates="claimant", cascade="all, delete-orphan")


class Cafe(db.Model):
    __table_args__ = (
        db.CheckConstraint("claim_status IN ('unclaimed', 'pending', 'claimed')", name="ck_cafe_claim_status"),
        db.Index("ix_cafe_vibe", "vibe"),
        db.Index("ix_cafe_avg_cost", "avg_cost"),
        db.Index("ix_cafe_name", "name"),
        db.Index("ix_cafe_facilities", "facilities", mysql_length=191),
    )
    id = db.Column(db.Integer, primary_key=True)
    owner_id = db.Column(db.Integer, db.ForeignKey("user.id", ondelete="SET NULL"), nullable=True, index=True)
    name = db.Column(db.String(140), nullable=False)
    locality = db.Column(db.String(100), nullable=True, index=True)
    address = db.Column(db.String(240), nullable=True)
    description = db.Column(db.Text, nullable=True)
    vibe = db.Column(db.String(120), nullable=True)
    budget_range = db.Column(db.String(40), nullable=True)
    avg_cost = db.Column(db.Integer, nullable=True)
    facilities = db.Column(db.Text, nullable=True)
    approval_status = db.Column(db.String(20), default="approved", nullable=False)
    open_hours = db.Column(db.String(120), nullable=True)
    rating = db.Column(db.Float, nullable=True)
    # Public directory fields. Legacy columns remain available for compatibility.
    contact = db.Column(db.String(160), nullable=True)
    opening_hours = db.Column(db.Text, nullable=True)
    cuisine = db.Column(db.String(160), nullable=True, index=True)
    price_range = db.Column(db.String(80), nullable=True, index=True)
    maps_url = db.Column(db.String(500), nullable=True)
    website_url = db.Column(db.String(500), nullable=True)
    instagram_url = db.Column(db.String(500), nullable=True)
    rating_source = db.Column(db.String(160), nullable=True)
    info_source = db.Column(db.String(240), nullable=True)
    verification_source_url = db.Column(db.String(500), nullable=True)
    verified_date = db.Column(db.Date, nullable=True)
    menu_info = db.Column(db.Text, nullable=True)
    claim_status = db.Column(db.String(20), nullable=False, default="unclaimed", index=True)
    verification_status = db.Column(db.String(30), nullable=False, default="unverified")
    is_active = db.Column(db.Boolean, nullable=False, default=True, index=True)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow, nullable=False)
    owner = db.relationship("User", back_populates="cafes")
    photos = db.relationship("CafePhoto", back_populates="cafe", cascade="all, delete-orphan",
                             order_by=lambda: (CafePhoto.is_main.desc(), CafePhoto.id))
    categories = db.relationship("MenuCategory", back_populates="cafe", cascade="all, delete-orphan", order_by="MenuCategory.id")
    favourites = db.relationship("Favourite", back_populates="cafe", cascade="all, delete-orphan")
    offers = db.relationship("Offer", back_populates="cafe", cascade="all, delete-orphan")
    events = db.relationship("Event", back_populates="cafe", cascade="all, delete-orphan")
    reviews = db.relationship("Review", back_populates="cafe", cascade="all, delete-orphan")
    claims = db.relationship("CafeClaim", back_populates="cafe", cascade="all, delete-orphan")

    @property
    def facility_list(self):
        return [item.strip() for item in (self.facilities or "").split(",") if item.strip()]

    @property
    def display_hours(self):
        return self.opening_hours or self.open_hours

    @property
    def display_price_range(self):
        return self.price_range or self.budget_range


class CafeClaim(db.Model):
    __tablename__ = "cafe_claims"
    id = db.Column(db.Integer, primary_key=True)
    cafe_id = db.Column(db.Integer, db.ForeignKey("cafe.id", ondelete="CASCADE"), nullable=False, index=True)
    claimant_id = db.Column(db.Integer, db.ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True)
    verification_details = db.Column(db.Text, nullable=False)
    evidence_url = db.Column(db.String(500), nullable=True)
    status = db.Column(db.String(20), nullable=False, default="pending", index=True)
    active_cafe_id = db.Column(db.Integer, nullable=True)
    admin_note = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    reviewed_at = db.Column(db.DateTime, nullable=True)
    cafe = db.relationship("Cafe", back_populates="claims")
    claimant = db.relationship("User", back_populates="cafe_claims")
    __table_args__ = (
        db.CheckConstraint("status IN ('pending', 'approved', 'rejected')", name="ck_cafe_claim_request_status"),
        db.Index("uq_cafe_claim_active_cafe", "active_cafe_id", unique=True),
    )


class CafePhoto(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    cafe_id = db.Column(db.Integer, db.ForeignKey("cafe.id"), nullable=False)
    image_url = db.Column(db.String(500), nullable=False)
    source_url = db.Column(db.String(500), nullable=True)
    is_main = db.Column(db.Boolean, nullable=False, default=False)
    cafe = db.relationship("Cafe", back_populates="photos")


class MenuCategory(db.Model):
    __table_args__ = (db.Index("ix_menu_category_cafe_name", "cafe_id", "category_name"),)
    id = db.Column(db.Integer, primary_key=True)
    cafe_id = db.Column(db.Integer, db.ForeignKey("cafe.id", ondelete="CASCADE"), nullable=False, index=True)
    category_name = db.Column(db.String(100), nullable=False)
    cafe = db.relationship("Cafe", back_populates="categories")
    items = db.relationship("MenuItem", back_populates="category", cascade="all, delete-orphan", order_by="MenuItem.id")


class MenuItem(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    category_id = db.Column(db.Integer, db.ForeignKey("menu_category.id", ondelete="CASCADE"), nullable=False, index=True)
    item_name = db.Column(db.String(120), nullable=False)
    price = db.Column(db.Integer, nullable=False)
    description = db.Column(db.Text, nullable=True)
    image_url = db.Column(db.String(500), nullable=True)
    category = db.relationship("MenuCategory", back_populates="items")


class Favourite(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    cafe_id = db.Column(db.Integer, db.ForeignKey("cafe.id"), nullable=False)
    __table_args__ = (db.UniqueConstraint("user_id", "cafe_id"),)
    user = db.relationship("User", back_populates="favourites")
    cafe = db.relationship("Cafe", back_populates="favourites")


class Offer(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    cafe_id = db.Column(db.Integer, db.ForeignKey("cafe.id"), nullable=False)
    title = db.Column(db.String(140), nullable=False)
    description = db.Column(db.Text, default="")
    discount_details = db.Column(db.String(180), default="")
    valid_until = db.Column(db.Date)
    cafe = db.relationship("Cafe", back_populates="offers")


class Event(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    cafe_id = db.Column(db.Integer, db.ForeignKey("cafe.id"), nullable=False)
    title = db.Column(db.String(140), nullable=False)
    description = db.Column(db.Text, default="")
    event_date = db.Column(db.Date)
    cafe = db.relationship("Cafe", back_populates="events")


class Review(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    cafe_id = db.Column(db.Integer, db.ForeignKey("cafe.id"), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    rating = db.Column(db.Integer, nullable=False)
    body = db.Column(db.Text, default="")
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    cafe = db.relationship("Cafe", back_populates="reviews")
    user = db.relationship("User")
