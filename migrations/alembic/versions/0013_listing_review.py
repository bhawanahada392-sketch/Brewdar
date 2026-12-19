"""Keep the published listing separate from pending corrections and owner images."""
from alembic import op
import sqlalchemy as sa

revision = "0013_listing_review"
down_revision = "0012_student_profiles"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "listing_change",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("cafe_id", sa.Integer(), sa.ForeignKey("cafe.id", ondelete="CASCADE"),
                  nullable=False, unique=True),
        sa.Column("owner_id", sa.Integer(), sa.ForeignKey("user.id", ondelete="CASCADE"), nullable=False),
        sa.Column("before", sa.JSON(), nullable=False),
        sa.Column("proposed", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_table(
        "listing_image",
        sa.Column("photo_id", sa.Integer(), sa.ForeignKey("cafe_photo.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("owner_id", sa.Integer(), sa.ForeignKey("user.id", ondelete="SET NULL")),
        sa.Column("cover", sa.Boolean(), nullable=False),
        sa.Column("data", sa.LargeBinary(length=8388608), nullable=False),
    )


def downgrade():
    op.drop_table("listing_image")
    op.drop_table("listing_change")
