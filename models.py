from datetime import datetime, timezone
import re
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
    bookings = db.relationship("Booking", back_populates="user", cascade="all, delete-orphan")
    notifications = db.relationship("Notification", back_populates="user", cascade="all, delete-orphan")


class Cafe(db.Model):
    __table_args__ = (
        db.CheckConstraint("claim_status IN ('unclaimed', 'pending', 'claimed')", name="ck_cafe_claim_status"),
        db.UniqueConstraint("osm_type", "osm_id", name="uq_cafe_osm_identity"),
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
    email = db.Column(db.String(160), nullable=True)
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
    # OpenStreetMap source identity and point location; absent for manually added cafés.
    osm_id = db.Column(db.String(40), nullable=True)
    osm_type = db.Column(db.String(12), nullable=True)
    latitude = db.Column(db.Float, nullable=True)
    longitude = db.Column(db.Float, nullable=True)
    menu_info = db.Column(db.Text, nullable=True)
    claim_status = db.Column(db.String(20), nullable=False, default="unclaimed", index=True)
    verification_status = db.Column(db.String(30), nullable=False, default="unverified")
    is_active = db.Column(db.Boolean, nullable=False, default=True, index=True)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow, nullable=False)
    owner = db.relationship("User", back_populates="cafes")
    photos = db.relationship("CafePhoto", back_populates="cafe", cascade="all, delete-orphan",
                             order_by=lambda: (CafePhoto.is_main.desc(), CafePhoto.id))
    photo_candidates = db.relationship("CafePhotoCandidate", back_populates="cafe", cascade="all, delete-orphan",
                                      order_by="CafePhotoCandidate.id")
    sources = db.relationship("CafeSource", back_populates="cafe", cascade="all, delete-orphan",
                             order_by="CafeSource.id")
    categories = db.relationship("MenuCategory", back_populates="cafe", cascade="all, delete-orphan", order_by="MenuCategory.id")
    favourites = db.relationship("Favourite", back_populates="cafe", cascade="all, delete-orphan")
    offers = db.relationship("Offer", back_populates="cafe", cascade="all, delete-orphan")
    events = db.relationship("Event", back_populates="cafe", cascade="all, delete-orphan")
    reviews = db.relationship("Review", back_populates="cafe", cascade="all, delete-orphan")
    claims = db.relationship("CafeClaim", back_populates="cafe", cascade="all, delete-orphan")
    bookings = db.relationship("Booking", back_populates="cafe", cascade="all, delete-orphan")
    views = db.relationship("CafeView", back_populates="cafe", cascade="all, delete-orphan")
    menu_imports = db.relationship("MenuImport", back_populates="cafe", cascade="all, delete-orphan")

    @property
    def facility_list(self):
        return [item.strip() for item in re.split(r"[,;]", self.facilities or "") if item.strip()]

    @property
    def display_hours(self):
        return self.opening_hours or self.open_hours

    @property
    def display_price_range(self):
        return self.price_range or self.budget_range

    @property
    def approved_photos(self):
        """Photos safe for public templates; owner/admin tools keep using photos."""
        return [photo for photo in self.photos if photo.cafe_id == self.id and photo.is_approved]


class CafeClaim(db.Model):
    __tablename__ = "cafe_claims"
    id = db.Column(db.Integer, primary_key=True)
    cafe_id = db.Column(db.Integer, db.ForeignKey("cafe.id", ondelete="CASCADE"), nullable=False, index=True)
    claimant_id = db.Column(db.Integer, db.ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True)
    verification_details = db.Column(db.Text, nullable=False)
    evidence_url = db.Column(db.String(500), nullable=True)
    evidence_path = db.Column(db.String(80), nullable=True)
    status = db.Column(db.String(20), nullable=False, default="pending", index=True)
    active_cafe_id = db.Column(db.Integer, nullable=True)
    admin_note = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    reviewed_at = db.Column(db.DateTime, nullable=True)
    cafe = db.relationship("Cafe", back_populates="claims")
    claimant = db.relationship("User", back_populates="cafe_claims")
    __table_args__ = (
        db.CheckConstraint("status IN ('pending', 'under_review', 'info_required', 'approved', 'rejected')", name="ck_cafe_claim_request_status"),
        db.Index("uq_cafe_claim_active_cafe", "active_cafe_id", unique=True),
    )


class CafePhoto(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    cafe_id = db.Column(db.Integer, db.ForeignKey("cafe.id"), nullable=False)
    image_url = db.Column(db.String(500), nullable=False)
    source_url = db.Column(db.String(500), nullable=True)
    image_title = db.Column(db.String(255), nullable=True)
    creator = db.Column(db.String(255), nullable=True)
    licence_name = db.Column(db.String(120), nullable=True)
    licence_url = db.Column(db.String(500), nullable=True)
    attribution = db.Column(db.String(500), nullable=True)
    is_main = db.Column(db.Boolean, nullable=False, default=False)
    # Existing gallery photos remain approved. Importers must explicitly set False
    # for newly discovered photographs awaiting admin review.
    is_approved = db.Column(db.Boolean, nullable=False, default=True)
    cafe = db.relationship("Cafe", back_populates="photos")


class CafePhotoCandidate(db.Model):
    """Discovered image awaiting review; deliberately separate from public photos."""
    __tablename__ = "cafe_photo_candidate"
    __table_args__ = (
        db.CheckConstraint("status IN ('pending', 'approved', 'rejected')", name="ck_cafe_photo_candidate_status"),
        db.UniqueConstraint("cafe_id", "image_url", name="uq_cafe_photo_candidate_cafe_image"),
        db.Index("ix_cafe_photo_candidate_status", "status"),
    )
    id = db.Column(db.Integer, primary_key=True)
    cafe_id = db.Column(db.Integer, db.ForeignKey("cafe.id", ondelete="CASCADE"), nullable=False, index=True)
    image_url = db.Column(db.String(500), nullable=False)
    source_url = db.Column(db.String(500), nullable=True)
    image_title = db.Column(db.String(255), nullable=True)
    description = db.Column(db.Text, nullable=True)
    creator = db.Column(db.String(255), nullable=True)
    licence_name = db.Column(db.String(120), nullable=True)
    licence_url = db.Column(db.String(500), nullable=True)
    attribution = db.Column(db.String(500), nullable=True)
    mime_type = db.Column(db.String(80), nullable=True)
    discovery_method = db.Column(db.String(80), nullable=True)
    match_evidence = db.Column(db.Text, nullable=True)
    status = db.Column(db.String(20), nullable=False, default="pending")
    reviewed_by_id = db.Column(db.Integer, db.ForeignKey("user.id", ondelete="SET NULL"), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    reviewed_at = db.Column(db.DateTime, nullable=True)
    cafe = db.relationship("Cafe", back_populates="photo_candidates")
    reviewed_by = db.relationship("User")


class CafeSource(db.Model):
    """Source identity and provenance for imported café facts."""
    __tablename__ = "cafe_source"
    __table_args__ = (
        db.UniqueConstraint("provider", "source_id", name="uq_cafe_source_provider_id"),
        db.CheckConstraint("confidence IS NULL OR (confidence >= 0 AND confidence <= 1)",
                           name="ck_cafe_source_confidence_range"),
    )
    id = db.Column(db.Integer, primary_key=True)
    cafe_id = db.Column(db.Integer, db.ForeignKey("cafe.id", ondelete="CASCADE"),
                        nullable=False, index=True)
    provider = db.Column(db.String(40), nullable=False)
    source_id = db.Column(db.String(180), nullable=False)
    source_url = db.Column(db.String(500), nullable=True)
    confidence = db.Column(db.Float, nullable=True)
    licence_name = db.Column(db.String(160), nullable=True)
    licence_url = db.Column(db.String(500), nullable=True)
    attribution = db.Column(db.String(500), nullable=True)
    source_data = db.Column(db.JSON, nullable=True)
    collected_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    cafe = db.relationship("Cafe", back_populates="sources")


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
    approval_status = db.Column(db.String(20), nullable=False, default="approved", index=True)
    cafe = db.relationship("Cafe", back_populates="offers")


class Event(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    cafe_id = db.Column(db.Integer, db.ForeignKey("cafe.id"), nullable=False)
    title = db.Column(db.String(140), nullable=False)
    description = db.Column(db.Text, default="")
    event_date = db.Column(db.Date)
    approval_status = db.Column(db.String(20), nullable=False, default="approved", index=True)
    cafe = db.relationship("Cafe", back_populates="events")


class Review(db.Model):
    __table_args__ = (
        db.CheckConstraint("rating BETWEEN 1 AND 5", name="ck_review_rating_range"),
        db.CheckConstraint("status IN ('pending', 'approved', 'rejected')", name="ck_review_status"),
    )
    id = db.Column(db.Integer, primary_key=True)
    cafe_id = db.Column(db.Integer, db.ForeignKey("cafe.id"), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    rating = db.Column(db.Integer, nullable=False)
    body = db.Column(db.Text, default="")
    status = db.Column(db.String(20), nullable=False, default="pending", index=True)
    owner_response = db.Column(db.Text, nullable=True)
    responded_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    cafe = db.relationship("Cafe", back_populates="reviews")
    user = db.relationship("User")


class Booking(db.Model):
    __table_args__ = (
        db.CheckConstraint("status IN ('pending', 'confirmed', 'rejected', 'cancelled', 'completed')", name="ck_booking_status"),
        db.CheckConstraint("party_size BETWEEN 1 AND 20", name="ck_booking_party_size"),
        db.Index("ix_booking_cafe_date", "cafe_id", "booking_date"),
    )
    id = db.Column(db.Integer, primary_key=True)
    cafe_id = db.Column(db.Integer, db.ForeignKey("cafe.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True)
    booking_date = db.Column(db.Date, nullable=False, index=True)
    booking_time = db.Column(db.Time, nullable=False)
    party_size = db.Column(db.Integer, nullable=False, default=2)
    note = db.Column(db.String(500), nullable=True)
    owner_note = db.Column(db.String(300), nullable=True)
    status = db.Column(db.String(20), nullable=False, default="pending", index=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow, onupdate=utcnow)
    cafe = db.relationship("Cafe", back_populates="bookings")
    user = db.relationship("User", back_populates="bookings")


class Notification(db.Model):
    __table_args__ = (db.Index("ix_notification_user_read", "user_id", "read_at"),)
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True)
    kind = db.Column(db.String(40), nullable=False)
    title = db.Column(db.String(160), nullable=False)
    body = db.Column(db.String(500), nullable=False)
    link_url = db.Column(db.String(300), nullable=True)
    read_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    user = db.relationship("User", back_populates="notifications")


class CafeView(db.Model):
    __table_args__ = (db.Index("ix_cafe_view_cafe_time", "cafe_id", "viewed_at"),)
    id = db.Column(db.Integer, primary_key=True)
    cafe_id = db.Column(db.Integer, db.ForeignKey("cafe.id", ondelete="CASCADE"), nullable=False, index=True)
    viewer_id = db.Column(db.Integer, db.ForeignKey("user.id", ondelete="SET NULL"), nullable=True, index=True)
    viewed_at = db.Column(db.DateTime, nullable=False, default=utcnow, index=True)
    cafe = db.relationship("Cafe", back_populates="views")


class ActivityLog(db.Model):
    __table_args__ = (db.Index("ix_activity_created", "created_at"),)
    id = db.Column(db.Integer, primary_key=True)
    actor_id = db.Column(db.Integer, db.ForeignKey("user.id", ondelete="SET NULL"), nullable=True, index=True)
    action = db.Column(db.String(80), nullable=False)
    entity_type = db.Column(db.String(40), nullable=False)
    entity_id = db.Column(db.Integer, nullable=True)
    details = db.Column(db.JSON, nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    actor = db.relationship("User")


class MenuImport(db.Model):
    __table_args__ = (db.CheckConstraint("status IN ('review', 'published', 'failed')", name="ck_menu_import_status"),)
    id = db.Column(db.Integer, primary_key=True)
    cafe_id = db.Column(db.Integer, db.ForeignKey("cafe.id", ondelete="CASCADE"), nullable=False, index=True)
    owner_id = db.Column(db.Integer, db.ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True)
    source_filename = db.Column(db.String(255), nullable=False)
    status = db.Column(db.String(20), nullable=False, default="review", index=True)
    extracted_text = db.Column(db.Text, nullable=True)
    error_message = db.Column(db.String(500), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    published_at = db.Column(db.DateTime, nullable=True)
    cafe = db.relationship("Cafe", back_populates="menu_imports")
    owner = db.relationship("User")
    items = db.relationship("MenuImportItem", back_populates="menu_import", cascade="all, delete-orphan", order_by="MenuImportItem.id")


class MenuImportItem(db.Model):
    __table_args__ = (
        db.CheckConstraint("confidence >= 0 AND confidence <= 100", name="ck_menu_import_item_confidence"),
        db.Index("ix_menu_import_item_review", "menu_import_id", "needs_review"),
    )
    id = db.Column(db.Integer, primary_key=True)
    menu_import_id = db.Column(db.Integer, db.ForeignKey("menu_import.id", ondelete="CASCADE"), nullable=False, index=True)
    raw_text = db.Column(db.String(1000), nullable=False)
    item_name = db.Column(db.String(120), nullable=True)
    category_name = db.Column(db.String(100), nullable=True)
    price = db.Column(db.Integer, nullable=True)
    confidence = db.Column(db.Float, nullable=False, default=0)
    needs_review = db.Column(db.Boolean, nullable=False, default=True)
    menu_import = db.relationship("MenuImport", back_populates="items")


class ContactMessage(db.Model):
    __table_args__ = (db.Index("ix_contact_message_status_created", "status", "created_at"),)
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id", ondelete="SET NULL"), nullable=True, index=True)
    name = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(160), nullable=False)
    message = db.Column(db.Text, nullable=False)
    status = db.Column(db.String(20), nullable=False, default="open", index=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    resolved_at = db.Column(db.DateTime, nullable=True)
    user = db.relationship("User")
