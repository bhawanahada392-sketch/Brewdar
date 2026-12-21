"""Opt new students into guided setup without enrolling older profiles."""
from alembic import op
import sqlalchemy as sa

revision = "0016_student_setup"
down_revision = "0015_dining"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("student_profile", sa.Column(
        "guided_onboarding", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade():
    op.drop_column("student_profile", "guided_onboarding")
