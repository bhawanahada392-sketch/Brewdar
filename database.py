"""Reusable MySQL Connector/Python helpers for Brewdar modules."""

from contextlib import contextmanager
import os
from pathlib import Path
import re

import mysql.connector
from dotenv import load_dotenv


BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


class DatabaseConnectionError(RuntimeError):
    """Raised when Brewdar cannot open a MySQL connection."""


def mysql_config(include_database=True):
    config = {
        "host": os.environ.get("MYSQL_HOST", "localhost"),
        "user": os.environ.get("MYSQL_USER", "brewdar_app"),
        "password": os.environ.get("MYSQL_PASSWORD", ""),
        "port": int(os.environ.get("MYSQL_PORT", "3306")),
        "charset": "utf8mb4",
        "use_unicode": True,
    }
    if include_database:
        config["database"] = os.environ.get("MYSQL_DATABASE", "brewdar_db")
    return config


def get_connection(include_database=True):
    """Open a MySQL connection and report credential/host problems clearly."""
    try:
        return mysql.connector.connect(**mysql_config(include_database=include_database))
    except mysql.connector.Error as exc:
        raise DatabaseConnectionError(
            "Could not connect to MySQL. Check MYSQL_HOST, MYSQL_PORT, MYSQL_USER, "
            "MYSQL_PASSWORD, and MYSQL_DATABASE in the local .env file. "
            f"MySQL reported: {exc.msg or 'connection failed'}"
        ) from exc


@contextmanager
def managed_connection(include_database=True, commit=False):
    """Yield a connection, committing writes or rolling back failures, then close it."""
    connection = get_connection(include_database=include_database)
    try:
        yield connection
        if commit:
            connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


@contextmanager
def managed_cursor(dictionary=True, include_database=True, commit=False):
    """Yield a cursor and close both cursor and connection on every code path."""
    with managed_connection(include_database=include_database, commit=commit) as connection:
        cursor = connection.cursor(dictionary=dictionary)
        try:
            yield cursor
        finally:
            cursor.close()


def execute_query(sql, params=(), fetch="all"):
    """Execute a parameterized query and return rows, one row, or the row count."""
    with managed_cursor() as cursor:
        cursor.execute(sql, params)
        if fetch == "one":
            return cursor.fetchone()
        if fetch == "all":
            return cursor.fetchall()
        if fetch == "none":
            return cursor.rowcount
        raise ValueError("fetch must be 'one', 'all', or 'none'")


def quote_database_identifier(name):
    """Validate an environment-provided schema name before using it in DDL."""
    if not re.fullmatch(r"[A-Za-z0-9_$]+", name or ""):
        raise ValueError("MYSQL_DATABASE may contain only letters, digits, underscores, and dollar signs")
    return f"`{name}`"
