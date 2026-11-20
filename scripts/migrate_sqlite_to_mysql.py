"""Copy an existing Brewdar SQLite database into an empty MySQL schema safely."""
import argparse
import json
import sqlite3
from datetime import date, datetime, time
from pathlib import Path

from sqlalchemy import Date, DateTime, JSON, Time, func, select, update

from app import app, db
from models import CafePhoto, Event, Offer, Review


BASE_DIR = Path(__file__).resolve().parents[1]
DEFAULT_SOURCE = BASE_DIR / "instance" / "brewdar.db"


def convert_value(value, column):
    if value is None:
        return None
    kind = column.type
    if isinstance(kind, DateTime) and isinstance(value, str):
        return datetime.fromisoformat(value)
    if isinstance(kind, Date) and isinstance(value, str):
        return date.fromisoformat(value)
    if isinstance(kind, Time) and isinstance(value, str):
        return time.fromisoformat(value)
    if isinstance(kind, JSON) and isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return value
    if isinstance(kind, db.Boolean):
        return bool(value)
    return value


def migrate(source_path):
    source_path = Path(source_path).resolve()
    if not source_path.is_file():
        raise FileNotFoundError(f"SQLite source database not found: {source_path}")
    source = sqlite3.connect(f"file:{source_path.as_posix()}?mode=ro", uri=True)
    source.row_factory = sqlite3.Row
    try:
        source_tables = {row[0] for row in source.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        source_tables.discard("alembic_version")
        target_tables = [table for table in db.metadata.sorted_tables if table.name in source_tables]
        with db.engine.begin() as target:
            populated = []
            for table in db.metadata.sorted_tables:
                count = target.execute(select(func.count()).select_from(table)).scalar_one()
                if count:
                    populated.append((table.name, count))
            if populated:
                summary = ", ".join(f"{name}={count}" for name, count in populated)
                raise RuntimeError(f"Refusing to overwrite populated MySQL tables: {summary}")

            copied = {}
            for table in target_tables:
                columns = {column.name: column for column in table.columns}
                source_columns = {row[1] for row in source.execute(f'PRAGMA table_info("{table.name}")')}
                records = source.execute(f'SELECT * FROM "{table.name}"').fetchall()
                copied[table.name] = len(records)
                for record in records:
                    values = {
                        key: convert_value(record[key], columns[key])
                        for key in record.keys()
                        if key in columns and key in source_columns
                    }
                    # Existing records should remain visible after import; newly submitted reviews remain pending.
                    if table is Review.__table__ and "status" not in values:
                        values["status"] = "approved"
                    if table is Offer.__table__ and "approval_status" not in values:
                        values["approval_status"] = "approved"
                    if table is Event.__table__ and "approval_status" not in values:
                        values["approval_status"] = "approved"
                    target.execute(table.insert().values(**values))

            if "cafe_photo" in copied:
                photo_rows = target.execute(
                    select(CafePhoto.cafe_id, CafePhoto.id, CafePhoto.is_main).order_by(CafePhoto.cafe_id, CafePhoto.id)
                ).all()
                grouped = {}
                for cafe_id, photo_id, is_main in photo_rows:
                    grouped.setdefault(cafe_id, []).append((photo_id, is_main))
                for cafe_id, photos in grouped.items():
                    if not any(is_main for _photo_id, is_main in photos):
                        target.execute(update(CafePhoto).where(CafePhoto.id == photos[0][0]).values(is_main=True))
        return copied
    finally:
        source.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE, help="SQLite database to copy (read only).")
    args = parser.parse_args()
    with app.app_context():
        copied = migrate(args.source)
    print("SQLite records copied to MySQL (source left intact):")
    for table, count in copied.items():
        print(f"  {table}: {count}")


if __name__ == "__main__":
    main()
