"""Store private owner-provided claim evidence references."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = "0005_private_claim_evidence"
down_revision = "0004_claim_review_statuses"
branch_labels = None
depends_on = None


def upgrade():
    inspector = inspect(op.get_bind())
    if not inspector.has_table("cafe_claims"):
        return
    columns = {column["name"] for column in inspector.get_columns("cafe_claims")}
    if "evidence_path" not in columns:
        op.add_column("cafe_claims", sa.Column("evidence_path", sa.String(length=80), nullable=True))


def downgrade():
    inspector = inspect(op.get_bind())
    if inspector.has_table("cafe_claims"):
        columns = {column["name"] for column in inspector.get_columns("cafe_claims")}
        if "evidence_path" in columns:
            op.drop_column("cafe_claims", "evidence_path")
