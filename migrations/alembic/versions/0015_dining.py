"""Daily bookable times, closures, proposed moves, visit reviews and reminders."""
from alembic import op
import sqlalchemy as sa

revision = "0015_dining"
down_revision = "0014_booking_inventory"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("cafe", sa.Column("settings_version", sa.Integer, nullable=False, server_default="0"))
    for key in ("booking_from", "booking_until"):
        op.add_column("cafe", sa.Column(key, sa.Time))
    op.add_column("cafe_table", sa.Column("label", sa.String(60)))
    op.add_column("cafe_table", sa.Column("active", sa.Boolean, nullable=False, server_default=sa.true()))
    op.create_table("booking_block",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("cafe_id", sa.Integer, sa.ForeignKey("cafe.id", ondelete="CASCADE"), nullable=False),
        sa.Column("starts_at", sa.DateTime, nullable=False),
        sa.Column("ends_at", sa.DateTime, nullable=False),
        sa.Column("reason", sa.String(120)),
        sa.CheckConstraint("starts_at < ends_at", name="ck_block_range"), mysql_engine="InnoDB")
    op.create_index("ix_block_visit", "booking_block", ["cafe_id", "starts_at", "ends_at"])
    op.add_column("booking", sa.Column("requested_start", sa.DateTime))
    for table, column in (("review", "booking_id"), ("notification", "reminder_booking_id")):
        op.add_column(table, sa.Column(column, sa.Integer))
        op.create_unique_constraint("uq_" + column, table, [column])
        op.create_foreign_key("fk_" + column, table, "booking", [column], ["id"],
                              ondelete="CASCADE" if table == "notification" else None)


def downgrade():
    for query in ("SELECT 1 FROM booking_block", "SELECT 1 FROM review WHERE booking_id IS NOT NULL",
                  "SELECT 1 FROM notification WHERE reminder_booking_id IS NOT NULL",
                  "SELECT 1 FROM booking WHERE requested_start IS NOT NULL",
                  "SELECT 1 FROM cafe WHERE booking_from IS NOT NULL OR settings_version <> 0",
                  "SELECT 1 FROM cafe_table WHERE active = 0 OR label IS NOT NULL"):
        if op.get_bind().execute(sa.text(query + " LIMIT 1")).first():
            raise RuntimeError("Resolve or archive the dining data before downgrading.")
    for table, column in (("review", "booking_id"), ("notification", "reminder_booking_id")):
        op.drop_constraint("fk_" + column, table, type_="foreignkey")
        op.drop_constraint("uq_" + column, table, type_="unique")
        op.drop_column(table, column)
    op.drop_column("booking", "requested_start")
    op.drop_table("booking_block")
    for key in ("active", "label"):
        op.drop_column("cafe_table", key)
    for key in ("booking_from", "booking_until", "settings_version"):
        op.drop_column("cafe", key)
