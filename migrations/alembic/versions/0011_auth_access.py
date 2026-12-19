"""Revocable logins, password recovery and shared request limits."""
from alembic import op
import sqlalchemy as sa

revision = "0011_auth_access"
down_revision = "0010_booking_owner_note"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    roles = "role IN ('student', 'owner', 'admin')"
    if bind.dialect.name == "mysql":
        roles = "CAST(role AS BINARY) IN ('student', 'owner', 'admin')"
    if bind.execute(sa.text("SELECT COUNT(*) FROM user WHERE NOT (" + roles + ")")).scalar():
        raise RuntimeError("Resolve unsupported account roles before applying 0011.")
    columns = {c["name"] for c in sa.inspect(bind).get_columns("user")}
    checks = {c["name"] for c in sa.inspect(bind).get_check_constraints("user")}
    with op.batch_alter_table("user") as batch:
        if "reset_digest" not in columns:
            batch.add_column(sa.Column("reset_digest", sa.String(64)))
        if "reset_expires_at" not in columns:
            batch.add_column(sa.Column("reset_expires_at", sa.DateTime()))
        if "ck_user_role" not in checks:
            batch.create_check_constraint("ck_user_role", roles)
    if not any(i["name"] == "ix_user_reset_digest" for i in sa.inspect(bind).get_indexes("user")):
        op.create_index("ix_user_reset_digest", "user", ["reset_digest"], unique=True)
    if not sa.inspect(bind).has_table("login_session"):
        op.create_table(
            "login_session",
            sa.Column("digest", sa.String(64), primary_key=True),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("user.id", ondelete="CASCADE"), nullable=False),
            sa.Column("expires_at", sa.DateTime(), nullable=False),
        )
    if not sa.inspect(bind).has_table("auth_limit"):
        op.create_table(
            "auth_limit",
            sa.Column("bucket", sa.String(64), primary_key=True),
            sa.Column("attempts", sa.Integer(), nullable=False),
            sa.Column("expires_at", sa.DateTime(), nullable=False),
        )
    for table, column in (("login_session", "user_id"), ("login_session", "expires_at"),
                          ("auth_limit", "expires_at")):
        name = f"ix_{table}_{column}"
        if not any(i["name"] == name for i in sa.inspect(bind).get_indexes(table)):
            op.create_index(name, table, [column])


def downgrade():
    op.drop_table("auth_limit")
    op.drop_table("login_session")
    with op.batch_alter_table("user") as batch:
        batch.drop_index("ix_user_reset_digest")
        batch.drop_constraint("ck_user_role", type_="check")
        batch.drop_column("reset_expires_at")
        batch.drop_column("reset_digest")

