"""Add owner note to bookings."""
from alembic import op
import sqlalchemy as sa

revision = "0010_booking_owner_note"
down_revision = "0009_cafe_source_provenance"
branch_labels = None
depends_on = None

def upgrade():
    op.add_column("booking", sa.Column("owner_note", sa.String(length=300), nullable=True))

def downgrade():
    op.drop_column("booking", "owner_note")
