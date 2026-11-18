from sqlalchemy import inspect, text


CAFE_COLUMNS = {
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
    columns_sql = ", ".join(
        f"`{name}`({prefix_length})" if name == "facilities" and prefix_length else f"`{name}`"
        for name in columns
    )
    with engine.begin() as connection:
        connection.execute(text(f"CREATE {unique_sql}INDEX `{index_name}` ON `{table_name}` ({columns_sql})"))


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
        # These names came from old development seed data, not a vetted directory.
        connection.execute(text("""UPDATE `cafe` SET `is_active` = 0, `owner_id` = NULL,
            `claim_status` = 'unclaimed', `verification_status` = 'unverified',
            `info_source` = 'legacy_development_seed_unverified'
            WHERE `name` IN ('The Reading Room', 'Sunday Folks', 'Little Filter')"""))

    if "cafe_claims" in tables:
        with engine.begin() as connection:
            connection.execute(text("UPDATE `cafe_claims` SET `active_cafe_id` = CASE WHEN `status` = 'pending' THEN `cafe_id` ELSE NULL END"))

    if "cafe_photo" in tables:
        with engine.begin() as connection:
            unmarked = connection.execute(text("""SELECT `cafe_id`, MIN(`id`) AS `photo_id`
                FROM `cafe_photo` GROUP BY `cafe_id` HAVING SUM(`is_main`) = 0""")).all()
            for _cafe_id, photo_id in unmarked:
                connection.execute(text("UPDATE `cafe_photo` SET `is_main` = 1 WHERE `id` = :photo_id"), {"photo_id": photo_id})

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
    ):
        _ensure_index(engine, table, name, columns, unique, prefix_length=191 if name == "ix_cafe_facilities" else None)
