"""Create the MySQL schema and add idempotent fictional demo café data."""

from sqlalchemy import func, inspect, select, text

from app import app, db
from database import get_connection, mysql_config, quote_database_identifier
from migrations.public_directory import upgrade
from seed_data import seed_demo_data


def create_database_if_missing():
    database_name = mysql_config()["database"]
    database_identifier = quote_database_identifier(database_name)
    connection = get_connection(include_database=False)
    cursor = None
    try:
        cursor = connection.cursor()
        cursor.execute(
            "SELECT SCHEMA_NAME FROM INFORMATION_SCHEMA.SCHEMATA WHERE SCHEMA_NAME = %s",
            (database_name,),
        )
        database_created = cursor.fetchone() is None
        cursor.close()
        cursor = connection.cursor()
        cursor.execute(
            f"CREATE DATABASE IF NOT EXISTS {database_identifier} "
            "CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
        )
        connection.commit()
    finally:
        if cursor is not None:
            cursor.close()
        connection.close()
    return database_name, database_created


def initialize_database():
    database_name, database_created = create_database_if_missing()
    print(f"MySQL database `{database_name}` {'created' if database_created else 'already exists' }.")
    with app.app_context():
        try:
            version = db.session.execute(text("SELECT VERSION()")).scalar_one()
            print(f"Connected to MySQL {version}.")
            tables_before = set(inspect(db.engine).get_table_names())
            db.create_all()
            upgrade(db.engine)
            tables = sorted(inspect(db.engine).get_table_names())
            tables_created = sorted(set(tables) - tables_before)
            database_is_empty = all(
                db.session.execute(select(func.count()).select_from(table)).scalar_one() == 0
                for table in db.metadata.sorted_tables
            )
            if database_is_empty:
                added_cafes, added_items = seed_demo_data()
                print(f"Sample data inserted: {added_cafes} cafés and {added_items} menu items.")
            else:
                added_cafes, added_items = 0, 0
                print("Sample data insertion skipped; existing application data was found.")
            cafe_count = db.session.execute(text("SELECT COUNT(*) FROM cafe WHERE info_source = :source"), {"source": "demo_seed_fictional"}).scalar_one()
            menu_count = db.session.execute(text("""SELECT COUNT(*) FROM menu_item AS mi
                JOIN menu_category AS mc ON mc.id = mi.category_id
                JOIN cafe AS c ON c.id = mc.cafe_id
                WHERE c.info_source = :source"""), {"source": "demo_seed_fictional"}).scalar_one()
            orphan_count = db.session.execute(text("""SELECT COUNT(*) FROM menu_item AS mi
                LEFT JOIN menu_category AS mc ON mc.id = mi.category_id
                LEFT JOIN cafe AS c ON c.id = mc.cafe_id
                WHERE mc.id IS NULL OR c.id IS NULL""")).scalar_one()
            minimum_items = db.session.execute(text("""SELECT MIN(item_count) FROM (
                SELECT c.id, COUNT(mi.id) AS item_count FROM cafe AS c
                LEFT JOIN menu_category AS mc ON mc.cafe_id = c.id
                LEFT JOIN menu_item AS mi ON mi.category_id = mc.id
                WHERE c.info_source = :source GROUP BY c.id
            ) AS demo_menu_counts"""), {"source": "demo_seed_fictional"}).scalar_one()
            db.session.commit()
            if tables_created:
                print(f"Created {len(tables_created)} tables: {', '.join(tables_created)}")
            else:
                print(f"All {len(tables)} project tables already existed.")
            print(f"Demo café records present: {cafe_count}.")
            print(f"Demo menu items present: {menu_count}.")
            print(f"Menu items without a café: {orphan_count}; fewest menu items per demo café: {minimum_items}.")
            if orphan_count or (cafe_count and (cafe_count < 20 or minimum_items is None or minimum_items < 6)):
                raise RuntimeError("Database verification did not meet the demo data requirements.")
        except Exception:
            db.session.rollback()
            raise
        finally:
            db.session.remove()


if __name__ == "__main__":
    try:
        initialize_database()
    except Exception as exc:
        print(f"Database initialization failed: {exc}")
        raise SystemExit(1) from exc
