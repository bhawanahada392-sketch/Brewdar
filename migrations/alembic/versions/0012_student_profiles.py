"""Optional student preferences and private profile images."""

import sqlalchemy as sa
from alembic import op

revision = "0012_student_profiles"
down_revision = "0011_auth_access"
branch_labels = None
depends_on = None


def upgrade():
    # No user-table rewrite or backfill. Only new student registrations start a flow.
    op.create_table(
        "student_profile",
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("user.id", ondelete="CASCADE"),
                  primary_key=True),
        sa.Column("step", sa.Integer()),
        sa.Column("gender", sa.String(32)),
        sa.Column("age_group", sa.String(20)),
        sa.Column("budget_min", sa.Integer()),
        sa.Column("budget_max", sa.Integer()),
        sa.Column("cuisines", sa.JSON()),
        sa.Column("vibes", sa.JSON()),
        sa.Column("photo_name", sa.String(40)),
        sa.Column("photo", sa.LargeBinary(length=1048576)),
        sa.CheckConstraint("step IS NULL OR step BETWEEN 1 AND 5", name="ck_student_step"),
        sa.CheckConstraint("(budget_min IS NULL AND budget_max IS NULL) OR "
                           "(budget_min IS NOT NULL AND budget_max IS NOT NULL AND "
                           "budget_min >= 0 AND budget_min <= budget_max AND budget_max <= 999999)",
                           name="ck_student_budget"),
    )


def downgrade():
    op.drop_table("student_profile")
