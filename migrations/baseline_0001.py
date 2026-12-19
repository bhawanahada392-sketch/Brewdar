"""Frozen schema used by revision 0001 (original models at d8be76f).

Keep this snapshot independent of the runtime ORM. Later columns and tables
belong in their own revisions. Python-side defaults are not database DDL.
"""
import sqlalchemy as sa

metadata = sa.MetaData()

sa.Table(
    'user', metadata,
    sa.Column('id', sa.Integer, primary_key=True),
    sa.Column('username', sa.String(80), nullable=False),
    sa.Column('email', sa.String(160), unique=True, nullable=False, index=True),
    sa.Column('password_hash', sa.String(255), nullable=False),
    sa.Column('role', sa.String(20), nullable=False),
    sa.Column('created_at', sa.DateTime, nullable=False),
)

sa.Table(
    'cafe', metadata,
    sa.Column('id', sa.Integer, primary_key=True),
    sa.Column('owner_id', sa.Integer, sa.ForeignKey('user.id', ondelete='SET NULL'), index=True),
    sa.Column('name', sa.String(140), nullable=False),
    sa.Column('locality', sa.String(100), index=True),
    sa.Column('address', sa.String(240)),
    sa.Column('description', sa.Text),
    sa.Column('vibe', sa.String(120)),
    sa.Column('budget_range', sa.String(40)),
    sa.Column('avg_cost', sa.Integer),
    sa.Column('facilities', sa.Text),
    sa.Column('approval_status', sa.String(20), nullable=False),
    sa.Column('open_hours', sa.String(120)),
    sa.Column('rating', sa.Float),
    sa.Column('contact', sa.String(160)),
    sa.Column('opening_hours', sa.Text),
    sa.Column('cuisine', sa.String(160), index=True),
    sa.Column('price_range', sa.String(80), index=True),
    sa.Column('maps_url', sa.String(500)),
    sa.Column('website_url', sa.String(500)),
    sa.Column('instagram_url', sa.String(500)),
    sa.Column('rating_source', sa.String(160)),
    sa.Column('info_source', sa.String(240)),
    sa.Column('verification_source_url', sa.String(500)),
    sa.Column('verified_date', sa.Date),
    sa.Column('menu_info', sa.Text),
    sa.Column('claim_status', sa.String(20), nullable=False, index=True),
    sa.Column('verification_status', sa.String(30), nullable=False),
    sa.Column('is_active', sa.Boolean, nullable=False, index=True),
    sa.Column('created_at', sa.DateTime, nullable=False),
    sa.Column('updated_at', sa.DateTime, nullable=False),
    sa.CheckConstraint("claim_status IN ('unclaimed', 'pending', 'claimed')", name='ck_cafe_claim_status'),
    sa.Index('ix_cafe_vibe', 'vibe'),
    sa.Index('ix_cafe_avg_cost', 'avg_cost'),
    sa.Index('ix_cafe_name', 'name'),
    sa.Index('ix_cafe_facilities', 'facilities', mysql_length=191),
)

sa.Table(
    'cafe_claims', metadata,
    sa.Column('id', sa.Integer, primary_key=True),
    sa.Column('cafe_id', sa.Integer, sa.ForeignKey('cafe.id', ondelete='CASCADE'), nullable=False, index=True),
    sa.Column('claimant_id', sa.Integer, sa.ForeignKey('user.id', ondelete='CASCADE'), nullable=False, index=True),
    sa.Column('verification_details', sa.Text, nullable=False),
    sa.Column('evidence_url', sa.String(500)),
    sa.Column('evidence_path', sa.String(80)),
    sa.Column('status', sa.String(20), nullable=False, index=True),
    sa.Column('active_cafe_id', sa.Integer),
    sa.Column('admin_note', sa.Text),
    sa.Column('created_at', sa.DateTime, nullable=False),
    sa.Column('reviewed_at', sa.DateTime),
    sa.CheckConstraint("status IN ('pending', 'under_review', 'info_required', 'approved', 'rejected')", name='ck_cafe_claim_request_status'),
    sa.Index('uq_cafe_claim_active_cafe', 'active_cafe_id', unique=True),
)

sa.Table(
    'cafe_photo', metadata,
    sa.Column('id', sa.Integer, primary_key=True),
    sa.Column('cafe_id', sa.Integer, sa.ForeignKey('cafe.id'), nullable=False),
    sa.Column('image_url', sa.String(500), nullable=False),
    sa.Column('source_url', sa.String(500)),
    sa.Column('is_main', sa.Boolean, nullable=False),
)

sa.Table(
    'menu_category', metadata,
    sa.Column('id', sa.Integer, primary_key=True),
    sa.Column('cafe_id', sa.Integer, sa.ForeignKey('cafe.id', ondelete='CASCADE'), nullable=False, index=True),
    sa.Column('category_name', sa.String(100), nullable=False),
    sa.Index('ix_menu_category_cafe_name', 'cafe_id', 'category_name'),
)

sa.Table(
    'menu_item', metadata,
    sa.Column('id', sa.Integer, primary_key=True),
    sa.Column('category_id', sa.Integer, sa.ForeignKey('menu_category.id', ondelete='CASCADE'), nullable=False, index=True),
    sa.Column('item_name', sa.String(120), nullable=False),
    sa.Column('price', sa.Integer, nullable=False),
    sa.Column('description', sa.Text),
    sa.Column('image_url', sa.String(500)),
)

sa.Table(
    'favourite', metadata,
    sa.Column('id', sa.Integer, primary_key=True),
    sa.Column('user_id', sa.Integer, sa.ForeignKey('user.id'), nullable=False),
    sa.Column('cafe_id', sa.Integer, sa.ForeignKey('cafe.id'), nullable=False),
    sa.UniqueConstraint('user_id', 'cafe_id'),
)

sa.Table(
    'offer', metadata,
    sa.Column('id', sa.Integer, primary_key=True),
    sa.Column('cafe_id', sa.Integer, sa.ForeignKey('cafe.id'), nullable=False),
    sa.Column('title', sa.String(140), nullable=False),
    sa.Column('description', sa.Text),
    sa.Column('discount_details', sa.String(180)),
    sa.Column('valid_until', sa.Date),
    sa.Column('approval_status', sa.String(20), nullable=False, index=True),
)

sa.Table(
    'event', metadata,
    sa.Column('id', sa.Integer, primary_key=True),
    sa.Column('cafe_id', sa.Integer, sa.ForeignKey('cafe.id'), nullable=False),
    sa.Column('title', sa.String(140), nullable=False),
    sa.Column('description', sa.Text),
    sa.Column('event_date', sa.Date),
    sa.Column('approval_status', sa.String(20), nullable=False, index=True),
)

sa.Table(
    'review', metadata,
    sa.Column('id', sa.Integer, primary_key=True),
    sa.Column('cafe_id', sa.Integer, sa.ForeignKey('cafe.id'), nullable=False),
    sa.Column('user_id', sa.Integer, sa.ForeignKey('user.id'), nullable=False),
    sa.Column('rating', sa.Integer, nullable=False),
    sa.Column('body', sa.Text),
    sa.Column('status', sa.String(20), nullable=False, index=True),
    sa.Column('owner_response', sa.Text),
    sa.Column('responded_at', sa.DateTime),
    sa.Column('created_at', sa.DateTime, nullable=False),
    sa.CheckConstraint('rating BETWEEN 1 AND 5', name='ck_review_rating_range'),
    sa.CheckConstraint("status IN ('pending', 'approved', 'rejected')", name='ck_review_status'),
)

sa.Table(
    'booking', metadata,
    sa.Column('id', sa.Integer, primary_key=True),
    sa.Column('cafe_id', sa.Integer, sa.ForeignKey('cafe.id', ondelete='CASCADE'), nullable=False, index=True),
    sa.Column('user_id', sa.Integer, sa.ForeignKey('user.id', ondelete='CASCADE'), nullable=False, index=True),
    sa.Column('booking_date', sa.Date, nullable=False, index=True),
    sa.Column('booking_time', sa.Time, nullable=False),
    sa.Column('party_size', sa.Integer, nullable=False),
    sa.Column('note', sa.String(500)),
    sa.Column('status', sa.String(20), nullable=False, index=True),
    sa.Column('created_at', sa.DateTime, nullable=False),
    sa.Column('updated_at', sa.DateTime, nullable=False),
    sa.CheckConstraint("status IN ('pending', 'confirmed', 'rejected', 'cancelled', 'completed')", name='ck_booking_status'),
    sa.CheckConstraint('party_size BETWEEN 1 AND 20', name='ck_booking_party_size'),
    sa.Index('ix_booking_cafe_date', 'cafe_id', 'booking_date'),
)

sa.Table(
    'notification', metadata,
    sa.Column('id', sa.Integer, primary_key=True),
    sa.Column('user_id', sa.Integer, sa.ForeignKey('user.id', ondelete='CASCADE'), nullable=False, index=True),
    sa.Column('kind', sa.String(40), nullable=False),
    sa.Column('title', sa.String(160), nullable=False),
    sa.Column('body', sa.String(500), nullable=False),
    sa.Column('link_url', sa.String(300)),
    sa.Column('read_at', sa.DateTime),
    sa.Column('created_at', sa.DateTime, nullable=False),
    sa.Index('ix_notification_user_read', 'user_id', 'read_at'),
)

sa.Table(
    'cafe_view', metadata,
    sa.Column('id', sa.Integer, primary_key=True),
    sa.Column('cafe_id', sa.Integer, sa.ForeignKey('cafe.id', ondelete='CASCADE'), nullable=False, index=True),
    sa.Column('viewer_id', sa.Integer, sa.ForeignKey('user.id', ondelete='SET NULL'), index=True),
    sa.Column('viewed_at', sa.DateTime, nullable=False, index=True),
    sa.Index('ix_cafe_view_cafe_time', 'cafe_id', 'viewed_at'),
)

sa.Table(
    'activity_log', metadata,
    sa.Column('id', sa.Integer, primary_key=True),
    sa.Column('actor_id', sa.Integer, sa.ForeignKey('user.id', ondelete='SET NULL'), index=True),
    sa.Column('action', sa.String(80), nullable=False),
    sa.Column('entity_type', sa.String(40), nullable=False),
    sa.Column('entity_id', sa.Integer),
    sa.Column('details', sa.JSON),
    sa.Column('created_at', sa.DateTime, nullable=False),
    sa.Index('ix_activity_created', 'created_at'),
)

sa.Table(
    'menu_import', metadata,
    sa.Column('id', sa.Integer, primary_key=True),
    sa.Column('cafe_id', sa.Integer, sa.ForeignKey('cafe.id', ondelete='CASCADE'), nullable=False, index=True),
    sa.Column('owner_id', sa.Integer, sa.ForeignKey('user.id', ondelete='CASCADE'), nullable=False, index=True),
    sa.Column('source_filename', sa.String(255), nullable=False),
    sa.Column('status', sa.String(20), nullable=False, index=True),
    sa.Column('extracted_text', sa.Text),
    sa.Column('error_message', sa.String(500)),
    sa.Column('created_at', sa.DateTime, nullable=False),
    sa.Column('published_at', sa.DateTime),
    sa.CheckConstraint("status IN ('review', 'published', 'failed')", name='ck_menu_import_status'),
)

sa.Table(
    'menu_import_item', metadata,
    sa.Column('id', sa.Integer, primary_key=True),
    sa.Column('menu_import_id', sa.Integer, sa.ForeignKey('menu_import.id', ondelete='CASCADE'), nullable=False, index=True),
    sa.Column('raw_text', sa.String(1000), nullable=False),
    sa.Column('item_name', sa.String(120)),
    sa.Column('category_name', sa.String(100)),
    sa.Column('price', sa.Integer),
    sa.Column('confidence', sa.Float, nullable=False),
    sa.Column('needs_review', sa.Boolean, nullable=False),
    sa.CheckConstraint('confidence >= 0 AND confidence <= 100', name='ck_menu_import_item_confidence'),
    sa.Index('ix_menu_import_item_review', 'menu_import_id', 'needs_review'),
)

sa.Table(
    'contact_message', metadata,
    sa.Column('id', sa.Integer, primary_key=True),
    sa.Column('user_id', sa.Integer, sa.ForeignKey('user.id', ondelete='SET NULL'), index=True),
    sa.Column('name', sa.String(120), nullable=False),
    sa.Column('email', sa.String(160), nullable=False),
    sa.Column('message', sa.Text, nullable=False),
    sa.Column('status', sa.String(20), nullable=False, index=True),
    sa.Column('created_at', sa.DateTime, nullable=False),
    sa.Column('resolved_at', sa.DateTime),
    sa.Index('ix_contact_message_status_created', 'status', 'created_at'),
)
