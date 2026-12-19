"""Store external café source identities and provenance."""
from alembic import op
import sqlalchemy as sa


revision = "0009_cafe_source_provenance"
down_revision = "0008_cafe_email"
branch_labels = None
depends_on = None


def upgrade():
    # Earlier 0001 builds sometimes created this table from live models.
    # Also handle MySQL interruptions between CREATE TABLE and CREATE INDEX.
    inspector = sa.inspect(op.get_bind())
    if inspector.has_table("cafe_source"):
        required = {"id", "cafe_id", "provider", "source_id", "source_url", "confidence",
                    "licence_name", "licence_url", "attribution", "source_data",
                    "collected_at", "created_at"}
        columns = {c["name"] for c in inspector.get_columns("cafe_source")}
        identities = [u["column_names"] for u in inspector.get_unique_constraints("cafe_source")]
        links = inspector.get_foreign_keys("cafe_source")
        if (not required <= columns or ["provider", "source_id"] not in identities
                or not any(f["constrained_columns"] == ["cafe_id"] and
                           f["referred_table"] == "cafe" and f["referred_columns"] == ["id"]
                           for f in links)):
            raise RuntimeError("Existing cafe_source does not match 0009. Inspect it before upgrading.")
        if not any(i["name"] == "ix_cafe_source_cafe_id"
                   for i in inspector.get_indexes("cafe_source")):
            op.create_index("ix_cafe_source_cafe_id", "cafe_source", ["cafe_id"])
        return

    op.create_table(
        "cafe_source",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("cafe_id", sa.Integer(),
                  sa.ForeignKey("cafe.id", ondelete="CASCADE"), nullable=False),
        sa.Column("provider", sa.String(length=40), nullable=False),
        sa.Column("source_id", sa.String(length=180), nullable=False),
        sa.Column("source_url", sa.String(length=500), nullable=True),
        sa.Column("confidence", sa.Float(), nullable=True),
        sa.Column("licence_name", sa.String(length=160), nullable=True),
        sa.Column("licence_url", sa.String(length=500), nullable=True),
        sa.Column("attribution", sa.String(length=500), nullable=True),
        sa.Column("source_data", sa.JSON(), nullable=True),
        sa.Column("collected_at", sa.DateTime(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "confidence IS NULL OR (confidence >= 0 AND confidence <= 1)",
            name="ck_cafe_source_confidence_range",
        ),
        sa.UniqueConstraint("provider", "source_id", name="uq_cafe_source_provider_id"),
    )
    op.create_index("ix_cafe_source_cafe_id", "cafe_source", ["cafe_id"])


def downgrade():
    # Keep source provenance by default; removing this table would erase import lineage.
    pass
