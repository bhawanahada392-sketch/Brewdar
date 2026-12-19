"""Initialize the configured MySQL schema and import the verified Kota CSV."""
import os
import subprocess
import sys
from pathlib import Path

from database import get_connection, mysql_config, quote_database_identifier

BASE_DIR = Path(__file__).resolve().parent


def create_database_if_missing():
    settings = mysql_config()
    database_name = settings["database"]
    connection = get_connection(include_database=False)
    cursor = connection.cursor()
    try:
        cursor.execute(
            "SELECT SCHEMA_NAME FROM INFORMATION_SCHEMA.SCHEMATA WHERE SCHEMA_NAME = %s",
            (database_name,),
        )
        exists = cursor.fetchone() is not None
        if not exists:
            cursor.execute(
                f"CREATE DATABASE {quote_database_identifier(database_name)} "
                "CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
            )
            connection.commit()
        return database_name, not exists
    finally:
        cursor.close()
        connection.close()


def initialize_database():
    # database.py uses MYSQL_* while app.py gives DATABASE_URL precedence.
    # Refuse split targets before making any changes or starting a subprocess.
    if os.environ.get("DATABASE_URL"):
        raise ValueError("Unset DATABASE_URL and configure MYSQL_* before running init_db.py.")
    database_name, created = create_database_if_missing()
    print(f"MySQL database `{database_name}` {'created' if created else 'already exists'}.")
    subprocess.run(
        [sys.executable, "-m", "flask", "--app", "app", "db", "upgrade"],
        cwd=BASE_DIR, check=True,
    )
    subprocess.run(
        [sys.executable, "-m", "flask", "--app", "app", "import-verified-cafes"],
        cwd=BASE_DIR, check=True,
    )
    print("Initialization finished. No fictional café or menu records are seeded.")


if __name__ == "__main__":
    try:
        initialize_database()
    except Exception as exc:
        print(f"Database initialization failed: {exc}")
        raise SystemExit(1) from exc
