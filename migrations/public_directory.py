from sqlalchemy import MetaData, inspect, text
from sqlalchemy.schema import CreateIndex, CreateTable


CAFE_COLUMNS = {
    "contact": "VARCHAR(160)",
    "opening_hours": "TEXT",
    "cuisine": "VARCHAR(160)",
    "price_range": "VARCHAR(80)",
    "maps_url": "VARCHAR(500)",
    "website_url": "VARCHAR(500)",
    "instagram_url": "VARCHAR(500)",
    "rating_source": "VARCHAR(160)",
    "info_source": "VARCHAR(240)",
    "verification_source_url": "VARCHAR(500)",
    "verified_date": "DATE",
    "menu_info": "TEXT",
    "claim_status": "VARCHAR(20) NOT NULL DEFAULT 'unclaimed'",
    "verification_status": "VARCHAR(30) NOT NULL DEFAULT 'unverified'",
    "is_active": "BOOLEAN NOT NULL DEFAULT 1",
    "updated_at": "DATETIME",
}

PHOTO_COLUMNS = {"source_url": "VARCHAR(500)"}


def upgrade(engine):
    """Add public-directory fields to older installations without replacing data."""
    inspector = inspect(engine)
    if "cafe" not in inspector.get_table_names():
        return
    existing = {column["name"] for column in inspector.get_columns("cafe")}
    with engine.begin() as connection:
        for name, type_sql in CAFE_COLUMNS.items():
            if name not in existing:
                connection.execute(text(f'ALTER TABLE cafe ADD COLUMN "{name}" {type_sql}'))
        connection.execute(text("UPDATE cafe SET updated_at = created_at WHERE updated_at IS NULL"))
        connection.execute(text("""UPDATE cafe SET
            claim_status = CASE WHEN owner_id IS NULL THEN 'unclaimed'
                                WHEN approval_status = 'approved' THEN 'claimed' ELSE 'pending' END,
            verification_status = CASE WHEN owner_id IS NOT NULL AND approval_status = 'approved'
                                        THEN 'verified' ELSE 'unverified' END"""))
        # These names came from the old development-only seed data, not a vetted directory.
        connection.execute(text("""UPDATE cafe SET is_active = 0, owner_id = NULL,
            claim_status = 'unclaimed', verification_status = 'unverified',
            info_source = 'legacy_development_seed_unverified'
            WHERE name IN ('The Reading Room', 'Sunday Folks', 'Little Filter')"""))
        connection.execute(text("CREATE INDEX IF NOT EXISTS ix_cafe_is_active ON cafe (is_active)"))
        connection.execute(text("CREATE INDEX IF NOT EXISTS ix_cafe_claim_status ON cafe (claim_status)"))
        connection.execute(text("CREATE INDEX IF NOT EXISTS ix_cafe_cuisine ON cafe (cuisine)"))
        connection.execute(text("CREATE INDEX IF NOT EXISTS ix_cafe_price_range ON cafe (price_range)"))
        connection.execute(text("CREATE INDEX IF NOT EXISTS ix_cafe_locality ON cafe (locality)"))
        connection.execute(text("CREATE INDEX IF NOT EXISTS ix_cafe_owner_id ON cafe (owner_id)"))
        if "cafe_photo" in inspect(engine).get_table_names():
            photo_columns = {column["name"] for column in inspect(engine).get_columns("cafe_photo")}
            for name, type_sql in PHOTO_COLUMNS.items():
                if name not in photo_columns:
                    connection.execute(text(f'ALTER TABLE cafe_photo ADD COLUMN "{name}" {type_sql}'))
    _make_locality_nullable(engine)


def _make_locality_nullable(engine):
    """Rebuild legacy SQLite cafe tables so missing localities can truly be NULL."""
    if engine.dialect.name != "sqlite":
        return
    locality = next((column for column in inspect(engine).get_columns("cafe") if column["name"] == "locality"), None)
    if not locality or locality.get("nullable", True):
        return
    from models import Cafe, User

    temporary_metadata = MetaData()
    User.__table__.to_metadata(temporary_metadata)
    temporary_table = Cafe.__table__.to_metadata(temporary_metadata, name="cafe_directory_new")
    create_table_sql = str(CreateTable(temporary_table).compile(dialect=engine.dialect))
    raw = engine.raw_connection()
    cursor = raw.cursor()
    try:
        cursor.execute("PRAGMA foreign_keys=OFF")
        cursor.execute("PRAGMA legacy_alter_table=ON")
        cursor.execute("BEGIN")
        old_columns = {row[1] for row in cursor.execute("PRAGMA table_info(cafe)").fetchall()}
        cursor.execute("ALTER TABLE cafe RENAME TO cafe_directory_old")
        cursor.execute(create_table_sql)
        target_columns = [column.name for column in temporary_table.columns]
        select_values = []
        for column in target_columns:
            if column in old_columns:
                select_values.append(f'"{column}"')
            elif column == "claim_status":
                select_values.append("CASE WHEN owner_id IS NULL THEN 'unclaimed' WHEN approval_status = 'approved' THEN 'claimed' ELSE 'pending' END")
            elif column == "verification_status":
                select_values.append("CASE WHEN owner_id IS NOT NULL AND approval_status = 'approved' THEN 'verified' ELSE 'unverified' END")
            elif column == "is_active":
                select_values.append("1")
            elif column == "updated_at":
                select_values.append('"created_at"' if "created_at" in old_columns else "CURRENT_TIMESTAMP")
            else:
                select_values.append("NULL")
        names_sql = ", ".join(f'"{name}"' for name in target_columns)
        values_sql = ", ".join(select_values)
        cursor.execute(f"INSERT INTO cafe_directory_new ({names_sql}) SELECT {values_sql} FROM cafe_directory_old")
        cursor.execute("DROP TABLE cafe_directory_old")
        for index in temporary_table.indexes:
            cursor.execute(str(CreateIndex(index).compile(dialect=engine.dialect)))
        cursor.execute("ALTER TABLE cafe_directory_new RENAME TO cafe")
        raw.commit()
    except Exception:
        raw.rollback()
        raise
    finally:
        cursor.execute("PRAGMA legacy_alter_table=OFF")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()
        raw.close()
