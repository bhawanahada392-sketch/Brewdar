"""Optional café inventory. Existing requests and reservations keep their original data."""
from alembic import op
import sqlalchemy as sa

revision = "0014_booking_inventory"
down_revision = "0013_listing_review"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("cafe", sa.Column("booking_minutes", sa.Integer(), nullable=True))
    op.create_check_constraint("ck_cafe_minutes", "cafe", "booking_minutes BETWEEN 1 AND 1440")
    op.add_column("booking", sa.Column("duration_minutes", sa.Integer(), nullable=True))
    op.add_column("booking", sa.Column("table_number", sa.Integer(), nullable=True))
    op.create_check_constraint("ck_booking_minutes", "booking", "duration_minutes BETWEEN 1 AND 1440")
    op.create_unique_constraint("uq_booking_table", "booking", ["id", "cafe_id", "table_number"])
    op.create_table(
        "cafe_table",
        sa.Column("cafe_id", sa.Integer(), sa.ForeignKey("cafe.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("number", sa.Integer(), primary_key=True),
        sa.Column("seats", sa.Integer(), nullable=False),
        sa.CheckConstraint("number > 0 AND seats > 0", name="ck_cafe_table_size"),
        mysql_engine="InnoDB",
    )
    op.create_table(
        "booking_minute",
        sa.Column("cafe_id", sa.Integer(), primary_key=True),
        sa.Column("table_number", sa.Integer(), primary_key=True),
        sa.Column("starts_at", sa.DateTime(), primary_key=True),
        sa.Column("booking_id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["cafe_id", "table_number"], ["cafe_table.cafe_id", "cafe_table.number"],
                                name="fk_minute_inventory"),
        sa.ForeignKeyConstraint(["booking_id", "cafe_id", "table_number"],
                                ["booking.id", "booking.cafe_id", "booking.table_number"],
                                name="fk_minute_booking", ondelete="CASCADE"),
        mysql_engine="InnoDB",
    )


def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM cafe_table LIMIT 1")).first():
        raise RuntimeError("Retire the configured inventory before removing booking safeguards.")
    op.drop_table("booking_minute")
    op.drop_table("cafe_table")
    op.drop_constraint("uq_booking_table", "booking", type_="unique")
    op.drop_constraint("ck_booking_minutes", "booking", type_="check")
    op.drop_column("booking", "table_number")
    op.drop_column("booking", "duration_minutes")
    op.drop_constraint("ck_cafe_minutes", "cafe", type_="check")
    op.drop_column("cafe", "booking_minutes")

