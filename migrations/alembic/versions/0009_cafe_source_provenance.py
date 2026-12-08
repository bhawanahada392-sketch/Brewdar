"""Store external café source identities and provenance."""
from alembic import op
import sqlalchemy as sa


revision = "0009_cafe_source_provenance"
down_revision = "0008_cafe_email"
branch_labels = None
depends_on = None


def upgrade():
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
