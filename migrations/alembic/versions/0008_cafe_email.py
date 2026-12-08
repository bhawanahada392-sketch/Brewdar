"""Store café email separately from its phone/contact value."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = "0008_cafe_email"
down_revision = "0007_cafe_photo_review_candidates"
branch_labels = None
depends_on = None


def upgrade():
    inspector = inspect(op.get_bind())
    if not inspector.has_table("cafe"):
        return
    columns = {column["name"] for column in inspector.get_columns("cafe")}
    if "email" not in columns:
        op.add_column("cafe", sa.Column("email", sa.String(length=160), nullable=True))


def downgrade():
    inspector = inspect(op.get_bind())
    if inspector.has_table("cafe"):
        columns = {column["name"] for column in inspector.get_columns("cafe")}
        if "email" in columns:
            op.drop_column("cafe", "email")
