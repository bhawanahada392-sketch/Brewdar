"""Allow verified café owners to respond to approved reviews."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = "0003_owner_review_responses"
down_revision = "0002_contact_inbox"
branch_labels = None
depends_on = None


def upgrade():
    inspector = inspect(op.get_bind())
    if not inspector.has_table("review"):
        return
    columns = {column["name"] for column in inspector.get_columns("review")}
    if "owner_response" not in columns:
        op.add_column("review", sa.Column("owner_response", sa.Text(), nullable=True))
    if "responded_at" not in columns:
        op.add_column("review", sa.Column("responded_at", sa.DateTime(), nullable=True))


def downgrade():
    inspector = inspect(op.get_bind())
    if inspector.has_table("review"):
        columns = {column["name"] for column in inspector.get_columns("review")}
        if "responded_at" in columns:
            op.drop_column("review", "responded_at")
        if "owner_response" in columns:
            op.drop_column("review", "owner_response")
