"""Add database-backed contact inbox."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = "0002_contact_inbox"
down_revision = "0001_brewdar_schema"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    if not inspect(bind).has_table("contact_message"):
        op.create_table(
            "contact_message",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("user.id", ondelete="SET NULL"), nullable=True),
            sa.Column("name", sa.String(length=120), nullable=False),
            sa.Column("email", sa.String(length=160), nullable=False),
            sa.Column("message", sa.Text(), nullable=False),
            sa.Column("status", sa.String(length=20), nullable=False, server_default="open"),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("resolved_at", sa.DateTime(), nullable=True),
        )
        op.create_index("ix_contact_message_status_created", "contact_message", ["status", "created_at"])
        op.create_index("ix_contact_message_status", "contact_message", ["status"])
        op.create_index("ix_contact_message_user_id", "contact_message", ["user_id"])


def downgrade():
    if inspect(op.get_bind()).has_table("contact_message"):
        op.drop_table("contact_message")
