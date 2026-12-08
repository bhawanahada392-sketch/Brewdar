"""Stage discovered photos separately from public café photos."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = "0007_cafe_photo_review_candidates"
down_revision = "0006_cafe_source_and_photo_licensing"
branch_labels = None
depends_on = None


def upgrade():
    if inspect(op.get_bind()).has_table("cafe_photo_candidate"):
        return
    op.create_table(
        "cafe_photo_candidate",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("cafe_id", sa.Integer(), sa.ForeignKey("cafe.id", ondelete="CASCADE"), nullable=False),
        sa.Column("image_url", sa.String(length=500), nullable=False),
        sa.Column("source_url", sa.String(length=500), nullable=True),
        sa.Column("image_title", sa.String(length=255), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("creator", sa.String(length=255), nullable=True),
        sa.Column("licence_name", sa.String(length=120), nullable=True),
        sa.Column("licence_url", sa.String(length=500), nullable=True),
        sa.Column("attribution", sa.String(length=500), nullable=True),
        sa.Column("mime_type", sa.String(length=80), nullable=True),
        sa.Column("discovery_method", sa.String(length=80), nullable=True),
        sa.Column("match_evidence", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="pending"),
        sa.Column("reviewed_by_id", sa.Integer(), sa.ForeignKey("user.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("reviewed_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint("status IN ('pending', 'approved', 'rejected')", name="ck_cafe_photo_candidate_status"),
        sa.UniqueConstraint("cafe_id", "image_url", name="uq_cafe_photo_candidate_cafe_image"),
    )
    op.create_index("ix_cafe_photo_candidate_cafe_id", "cafe_photo_candidate", ["cafe_id"])
    op.create_index("ix_cafe_photo_candidate_status", "cafe_photo_candidate", ["status"])


def downgrade():
    if inspect(op.get_bind()).has_table("cafe_photo_candidate"):
        op.drop_table("cafe_photo_candidate")
