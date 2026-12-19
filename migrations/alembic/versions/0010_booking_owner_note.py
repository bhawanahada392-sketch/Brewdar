"""Add owner note to bookings."""
from alembic import op
import sqlalchemy as sa

revision = "0010_booking_owner_note"
down_revision = "0009_cafe_source_provenance"
branch_labels = None
depends_on = None

def upgrade():
    # Old metadata-based installations can already contain notes. Never replace them.
    for column in sa.inspect(op.get_bind()).get_columns("booking"):
        if column["name"] == "owner_note":
            kind = column["type"]
            if not (isinstance(kind, sa.String) and (kind.length or 300) >= 300
                    and column["nullable"]):
                raise RuntimeError("Existing booking.owner_note is incompatible with 0010.")
            return
    op.add_column("booking", sa.Column("owner_note", sa.String(length=300), nullable=True))

def downgrade():
    op.drop_column("booking", "owner_note")
