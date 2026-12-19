"""Add OpenStreetMap identity and licensed-photo review metadata."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = "0006_cafe_source_and_photo_licensing"
down_revision = "0005_private_claim_evidence"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    inspector = inspect(bind)

    # This is the first revision ID longer than Alembic's default VARCHAR(32).
    # Widen before the version update, preserving the existing marker and key.
    if bind.dialect.name == "mysql":
        marker = next(c for c in inspector.get_columns("alembic_version")
                      if c["name"] == "version_num")
        if (getattr(marker["type"], "length", None) or 64) < 64:
            op.alter_column("alembic_version", "version_num",
                            existing_type=marker["type"], existing_nullable=False,
                            type_=sa.String(64))

    if inspector.has_table("cafe"):
        columns = {column["name"] for column in inspector.get_columns("cafe")}
        constraints = {item.get("name") for item in inspector.get_unique_constraints("cafe")}
        with op.batch_alter_table("cafe") as batch:
            if "osm_id" not in columns:
                batch.add_column(sa.Column("osm_id", sa.String(length=40), nullable=True))
            if "osm_type" not in columns:
                batch.add_column(sa.Column("osm_type", sa.String(length=12), nullable=True))
            if "latitude" not in columns:
                batch.add_column(sa.Column("latitude", sa.Float(), nullable=True))
            if "longitude" not in columns:
                batch.add_column(sa.Column("longitude", sa.Float(), nullable=True))
            if "uq_cafe_osm_identity" not in constraints:
                batch.create_unique_constraint("uq_cafe_osm_identity", ["osm_type", "osm_id"])

    if inspector.has_table("cafe_photo"):
        columns = {column["name"] for column in inspector.get_columns("cafe_photo")}
        with op.batch_alter_table("cafe_photo") as batch:
            if "image_title" not in columns:
                batch.add_column(sa.Column("image_title", sa.String(length=255), nullable=True))
            if "creator" not in columns:
                batch.add_column(sa.Column("creator", sa.String(length=255), nullable=True))
            if "licence_name" not in columns:
                batch.add_column(sa.Column("licence_name", sa.String(length=120), nullable=True))
            if "licence_url" not in columns:
                batch.add_column(sa.Column("licence_url", sa.String(length=500), nullable=True))
            if "attribution" not in columns:
                batch.add_column(sa.Column("attribution", sa.String(length=500), nullable=True))
            if "is_approved" not in columns:
                # Preserve the current gallery; discovery code will explicitly mark
                # newly collected images as unapproved until admin review.
                batch.add_column(sa.Column("is_approved", sa.Boolean(), nullable=False, server_default=sa.true()))


def downgrade():
    inspector = inspect(op.get_bind())
    if inspector.has_table("cafe_photo"):
        columns = {column["name"] for column in inspector.get_columns("cafe_photo")}
        with op.batch_alter_table("cafe_photo") as batch:
            for name in ("is_approved", "attribution", "licence_url", "licence_name", "creator", "image_title"):
                if name in columns:
                    batch.drop_column(name)

    if inspector.has_table("cafe"):
        columns = {column["name"] for column in inspector.get_columns("cafe")}
        constraints = {item.get("name") for item in inspector.get_unique_constraints("cafe")}
        with op.batch_alter_table("cafe") as batch:
            if "uq_cafe_osm_identity" in constraints:
                batch.drop_constraint("uq_cafe_osm_identity", type_="unique")
            for name in ("longitude", "latitude", "osm_type", "osm_id"):
                if name in columns:
                    batch.drop_column(name)
