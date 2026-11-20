"""Allow staged admin review statuses for café ownership claims."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = "0004_claim_review_statuses"
down_revision = "0003_owner_review_responses"
branch_labels = None
depends_on = None


def upgrade():
    inspector = inspect(op.get_bind())
    if not inspector.has_table("cafe_claims"):
        return
    checks = {item.get("name") for item in inspector.get_check_constraints("cafe_claims")}
    with op.batch_alter_table("cafe_claims") as batch:
        if "ck_cafe_claim_request_status" in checks:
            batch.drop_constraint("ck_cafe_claim_request_status", type_="check")
        batch.create_check_constraint(
            "ck_cafe_claim_request_status",
            "status IN ('pending', 'under_review', 'info_required', 'approved', 'rejected')",
        )


def downgrade():
    inspector = inspect(op.get_bind())
    if not inspector.has_table("cafe_claims"):
        return
    checks = {item.get("name") for item in inspector.get_check_constraints("cafe_claims")}
    with op.batch_alter_table("cafe_claims") as batch:
        if "ck_cafe_claim_request_status" in checks:
            batch.drop_constraint("ck_cafe_claim_request_status", type_="check")
        batch.create_check_constraint(
            "ck_cafe_claim_request_status",
            "status IN ('pending', 'approved', 'rejected')",
        )
