"""Create missing Brewdar tables and upgrade legacy columns safely.

Revision ID: 0001_brewdar_schema
Revises:
Create Date: 2026-11-18
"""
from alembic import op
from flask import current_app

revision = "0001_brewdar_schema"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    current_app.extensions["migrate"].db.metadata.create_all(bind=bind, checkfirst=True)
    from migrations.public_directory import upgrade as upgrade_legacy_schema
    upgrade_legacy_schema(bind.engine)


def downgrade():
    raise RuntimeError("This baseline migration is intentionally non-destructive; restore a database backup to roll it back.")
