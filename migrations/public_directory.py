from sqlalchemy import MetaData, inspect, text
from sqlalchemy.schema import CreateIndex, CreateTable


CAFE_COLUMNS = {
    "address": "VARCHAR(240) NULL",
    "description": "TEXT NULL",
    "vibe": "VARCHAR(120) NULL",
    "budget_range": "VARCHAR(40) NULL",
    "avg_cost": "INTEGER NULL",
    "facilities": "TEXT NULL",
    "open_hours": "VARCHAR(120) NULL",
    "rating": "FLOAT NULL",
    "contact": "VARCHAR(160) NULL",
    "opening_hours": "TEXT NULL",
    "cuisine": "VARCHAR(160) NULL",
    "price_range": "VARCHAR(80) NULL",
    "maps_url": "VARCHAR(500) NULL",
    "website_url": "VARCHAR(500) NULL",
    "instagram_url": "VARCHAR(500) NULL",
    "rating_source": "VARCHAR(160) NULL",
    "info_source": "VARCHAR(240) NULL",
    "verification_source_url": "VARCHAR(500) NULL",
    "verified_date": "DATE NULL",
    "menu_info": "TEXT NULL",
    "claim_status": "VARCHAR(20) NOT NULL DEFAULT 'unclaimed'",
    "verification_status": "VARCHAR(30) NOT NULL DEFAULT 'unverified'",
    "is_active": "BOOLEAN NOT NULL DEFAULT 1",
    "updated_at": "DATETIME NULL",
}


def _add_missing_columns(engine, table_name, columns):
    inspector = inspect(engine)
    if table_name not in inspector.get_table_names():
        return
    existing = {column["name"] for column in inspector.get_columns(table_name)}
    with engine.begin() as connection:
        for name, type_sql in columns.items():
            if name not in existing:
                connection.execute(text(f"ALTER TABLE `{table_name}` ADD COLUMN `{name}` {type_sql}"))


def _ensure_index(engine, table_name, index_name, columns, unique=False, prefix_length=None):
    inspector = inspect(engine)
    if table_name not in inspector.get_table_names():
        return
    existing = {index["name"] for index in inspector.get_indexes(table_name)}
    existing.update(item["name"] for item in inspector.get_unique_constraints(table_name) if item.get("name"))
    if index_name in existing:
        return
    unique_sql = "UNIQUE " if unique else ""
    quote = "`" if engine.dialect.name == "mysql" else '"'
    columns_sql = ", ".join(
        f"{quote}{name}{quote}({prefix_length})" if engine.dialect.name == "mysql" and name == "facilities" and prefix_length
        else f"{quote}{name}{quote}"
        for name in columns
    )
    with engine.begin() as connection:
        connection.execute(text(f"CREATE {unique_sql}INDEX {quote}{index_name}{quote} ON {quote}{table_name}{quote} ({columns_sql})"))


def upgrade(engine):
    """Add public directory fields to older MySQL installations without replacing data."""
    _add_missing_columns(engine, "cafe", CAFE_COLUMNS)
    _add_missing_columns(engine, "cafe_photo", {
        "source_url": "VARCHAR(500) NULL",
        "is_main": "BOOLEAN NOT NULL DEFAULT 0",
    })
    _add_missing_columns(engine, "menu_item", {
        "description": "TEXT NULL",
        "image_url": "VARCHAR(500) NULL",
    })
    _add_missing_columns(engine, "cafe_claims", {"active_cafe_id": "INT NULL"})
    _add_missing_columns(engine, "review", {"status": "VARCHAR(20) NOT NULL DEFAULT 'approved'"})
    _add_missing_columns(engine, "offer", {"approval_status": "VARCHAR(20) NOT NULL DEFAULT 'approved'"})
    _add_missing_columns(engine, "event", {"approval_status": "VARCHAR(20) NOT NULL DEFAULT 'approved'"})

    tables = set(inspect(engine).get_table_names())
    if "cafe" not in tables:
        return
    with engine.begin() as connection:
        connection.execute(text("UPDATE `cafe` SET `updated_at` = `created_at` WHERE `updated_at` IS NULL"))
        connection.execute(text("""UPDATE `cafe` SET
            `claim_status` = CASE WHEN `owner_id` IS NULL THEN 'unclaimed'
                                  WHEN `approval_status` = 'approved' THEN 'claimed' ELSE 'pending' END,
            `verification_status` = CASE WHEN `owner_id` IS NOT NULL AND `approval_status` = 'approved'
                                          THEN 'verified' ELSE 'unverified' END"""))
        # Quarantine any records created by the old fictional demo seeder.
        connection.execute(text("""UPDATE `cafe` SET `is_active` = 0, `owner_id` = NULL,
            `claim_status` = 'unclaimed', `verification_status` = 'unverified',
            `info_source` = 'legacy_development_seed_unverified'
            WHERE `info_source` = 'demo_seed_fictional'
               OR `name` IN ('The Reading Room', 'Sunday Folks', 'Little Filter')"""))

    if "cafe_claims" in tables:
        with engine.begin() as connection:
            connection.execute(text("UPDATE `cafe_claims` SET `active_cafe_id` = CASE WHEN `status` = 'pending' THEN `cafe_id` ELSE NULL END"))

    if "cafe_photo" in tables:
        with engine.begin() as connection:
            unmarked = connection.execute(text("""SELECT `cafe_id`, MIN(`id`) AS `photo_id`
                FROM `cafe_photo` GROUP BY `cafe_id` HAVING SUM(`is_main`) = 0""")).all()
            for _cafe_id, photo_id in unmarked:
                connection.execute(text("UPDATE `cafe_photo` SET `is_main` = 1 WHERE `id` = :photo_id"), {"photo_id": photo_id})

    if "review" in tables:
        with engine.begin() as connection:
            connection.execute(text("UPDATE `review` SET `status` = 'approved' WHERE `status` IS NULL OR `status` = ''"))

    for name, table, columns, unique in (
        ("ix_cafe_is_active", "cafe", ("is_active",), False),
        ("ix_cafe_claim_status", "cafe", ("claim_status",), False),
        ("ix_cafe_cuisine", "cafe", ("cuisine",), False),
        ("ix_cafe_price_range", "cafe", ("price_range",), False),
        ("ix_cafe_locality", "cafe", ("locality",), False),
        ("ix_cafe_owner_id", "cafe", ("owner_id",), False),
        ("ix_cafe_name", "cafe", ("name",), False),
        ("ix_cafe_vibe", "cafe", ("vibe",), False),
        ("ix_cafe_avg_cost", "cafe", ("avg_cost",), False),
        ("ix_cafe_facilities", "cafe", ("facilities",), False),
        ("uq_cafe_claim_active_cafe", "cafe_claims", ("active_cafe_id",), True),
        ("ix_menu_category_cafe_name", "menu_category", ("cafe_id", "category_name"), False),
        ("ix_booking_cafe_date", "booking", ("cafe_id", "booking_date"), False),
        ("ix_notification_user_read", "notification", ("user_id", "read_at"), False),
        ("ix_cafe_view_cafe_time", "cafe_view", ("cafe_id", "viewed_at"), False),
        ("ix_activity_created", "activity_log", ("created_at",), False),
        ("ix_menu_import_item_review", "menu_import_item", ("menu_import_id", "needs_review"), False),
    ):
        _ensure_index(engine, table, name, columns, unique, prefix_length=191 if name == "ix_cafe_facilities" else None)

    _make_locality_nullable(engine)


def _make_locality_nullable(engine):
    """Rebuild legacy SQLite café tables so NULL localities remain supported."""
    if engine.dialect.name != "sqlite":
        return
    locality = next((c for c in inspect(engine).get_columns("cafe") if c["name"] == "locality"), None)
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
        values = []
        for column in target_columns:
            if column in old_columns:
                values.append(f'"{column}"')
            elif column == "claim_status":
                values.append("CASE WHEN owner_id IS NULL THEN 'unclaimed' WHEN approval_status = 'approved' THEN 'claimed' ELSE 'pending' END")
            elif column == "verification_status":
                values.append("CASE WHEN owner_id IS NOT NULL AND approval_status = 'approved' THEN 'verified' ELSE 'unverified' END")
            elif column == "is_active":
                values.append("1")
            elif column == "updated_at":
                values.append('"created_at"' if "created_at" in old_columns else "CURRENT_TIMESTAMP")
            else:
                values.append("NULL")
        target_sql = ", ".join(f'"{name}"' for name in target_columns)
        cursor.execute(
            f"INSERT INTO cafe_directory_new ({target_sql}) SELECT {', '.join(values)} FROM cafe_directory_old"
        )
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
