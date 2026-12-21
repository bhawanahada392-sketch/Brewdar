"""Opt-in integration tests. Only run on a private, disposable MySQL instance."""
import os
from pathlib import Path
import secrets
import subprocess
import sys
import unittest
from contextlib import closing

import mysql.connector

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(os.getenv("BREWDAR_TEST_MYSQL_DIR"), "private MySQL instance required")
class MySQLInitializationTests(unittest.TestCase):
    def setUp(self):
        # Never inherit a database URL, schema name, or connection from Flask.
        self.assertEqual(os.environ["MYSQL_HOST"], "127.0.0.1")
        port = int(os.environ["MYSQL_PORT"])
        self.assertNotEqual(port, 3306)
        self.config = dict(host="127.0.0.1", port=port, user=os.environ["MYSQL_USER"],
                           password=os.environ["MYSQL_PASSWORD"], autocommit=True)
        self.schema = "brew_test_" + secrets.token_hex(8)
        self.env = dict(os.environ, MYSQL_DATABASE=self.schema, DATABASE_URL="",
                        FLASK_ENV="development", FLASK_SKIP_DOTENV="1", PYTHONUTF8="1")
        with closing(mysql.connector.connect(**self.config)) as con, closing(con.cursor()) as cur:
            cur.execute("SELECT @@datadir, @@port")
            directory, actual_port = cur.fetchone()
            self.assertEqual(Path(directory).resolve(), Path(os.environ["BREWDAR_TEST_MYSQL_DIR"]).resolve())
            self.assertEqual(actual_port, port)
            cur.execute("SELECT COUNT(*) FROM information_schema.schemata WHERE schema_name=%s",
                        (self.schema,))
            self.assertEqual(cur.fetchone()[0], 0)

    def run_python(self, *args):
        result = subprocess.run([sys.executable, *args], cwd=ROOT, env=self.env,
                                capture_output=True, encoding="utf8")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout

    def query(self, sql, params=()):
        with closing(mysql.connector.connect(database=self.schema, **self.config)) as con:
            with closing(con.cursor()) as cur:
                cur.execute(sql, params)
                if cur.with_rows:
                    return cur.fetchall()

    def upgrade(self, target="head"):
        self.run_python("-m", "flask", "--app", "app", "db", "upgrade", target)

    def assert_schema(self):
        self.assertEqual(self.query("SELECT version_num FROM alembic_version"),
                         [("0016_student_setup",)])
        self.assertEqual(self.query("SELECT COUNT(*) FROM cafe WHERE booking_minutes IS NOT NULL"), [(0,)])
        for sql in ("SELECT COUNT(*) FROM cafe_table", "SELECT COUNT(*) FROM booking_minute"):
            self.assertEqual(self.query(sql), [(0,)])
        self.assertEqual(self.query("SELECT COUNT(*) FROM student_profile"), [(0,)])
        self.assertEqual(self.query(
            "SELECT character_maximum_length,is_nullable FROM information_schema.columns "
            "WHERE table_schema=DATABASE() AND table_name='booking' AND column_name='owner_note'"),
            [(300, "YES")])
        self.assertEqual(self.query(
            "SELECT column_name FROM information_schema.statistics WHERE table_schema=DATABASE() "
            "AND table_name='cafe_source' AND index_name='uq_cafe_source_provider_id' "
            "AND non_unique=0 ORDER BY seq_in_index"), [("provider",), ("source_id",)])

    def test_fresh_then_repeat(self):
        self.run_python("init_db.py")
        self.assert_schema()
        rows = self.query("SELECT id,name FROM cafe ORDER BY id")
        self.assertEqual(len(rows), 19)
        self.run_python("init_db.py")
        self.assertEqual(self.query("SELECT id,name FROM cafe ORDER BY id"), rows)
        self.assertEqual(self.query("SELECT COUNT(*) FROM cafe_photo"), [(5,)])

    def prepare_legacy(self):
        self.run_python("-c", "from init_db import create_database_if_missing; "
                        "assert create_database_if_missing()[1]")
        self.upgrade("0005_private_claim_evidence")
        self.assertFalse(self.query(
            "SELECT table_name FROM information_schema.tables WHERE table_schema=DATABASE() "
            "AND table_name='cafe_source'"))
        self.assertFalse(self.query(
            "SELECT column_name FROM information_schema.columns WHERE table_schema=DATABASE() "
            "AND table_name='booking' AND column_name='owner_note'"))
        self.query("INSERT INTO cafe (name,approval_status,claim_status,verification_status,"
                   "is_active,created_at,updated_at) VALUES (%s,'approved','unclaimed',"
                   "'unverified',1,NOW(),NOW())", ("Existing fixture",))

    def test_dining_upgrade_preserves_inventory(self):
        self.prepare_legacy()
        self.upgrade("0014_booking_inventory")
        self.query("UPDATE cafe SET booking_minutes=1 WHERE id=1")
        self.query("INSERT INTO cafe_table (cafe_id,number,seats) VALUES (1,1,3)")
        self.query("INSERT INTO user (username,email,role,password_hash,created_at) "
                   "VALUES ('Guest','fixture@example.test','student',%s,NOW())", (secrets.token_hex(32),))
        self.query("INSERT INTO booking (cafe_id,user_id,booking_date,booking_time,party_size,"
                   "status,created_at,updated_at,table_number,duration_minutes) "
                   "VALUES (1,1,'2030-03-05','12:00',2,'confirmed',NOW(),NOW(),1,1)")
        self.query("INSERT INTO booking_minute (cafe_id,table_number,starts_at,booking_id) "
                   "VALUES (1,1,'2030-03-05 12:00:00',1)")
        self.query("INSERT INTO review (user_id,cafe_id,rating,body,status,created_at) "
                   "VALUES (1,1,4,'Earlier review','approved',NOW())")
        self.upgrade()
        self.assertEqual(self.query("SELECT number,seats,active,label FROM cafe_table"), [(1,3,1,None)])
        self.assertEqual(self.query("SELECT booking_id,table_number FROM booking_minute"), [(1,1)])
        self.assertEqual(self.query("SELECT status,requested_start FROM booking"), [("confirmed",None)])
        self.assertEqual(self.query("SELECT body,booking_id FROM review"), [("Earlier review",None)])
        self.assertEqual(self.query("SELECT booking_from,booking_until FROM cafe"), [(None,None)])

    def test_existing_students_keep_optional_setup(self):
        self.prepare_legacy()
        self.upgrade("0015_dining")
        self.query("INSERT INTO user (username,email,role,password_hash,created_at) "
                   "VALUES ('Guest','legacy@example.test','student',%s,NOW())", (secrets.token_hex(32),))
        self.query("INSERT INTO student_profile (user_id,step,gender) VALUES (1,2,'Non-binary')")
        self.upgrade()
        self.assertEqual(self.query("SELECT step,gender,guided_onboarding FROM student_profile"),
                         [(2, "Non-binary", 0)])

    def test_upgrade_from_0005(self):
        self.prepare_legacy()
        self.upgrade()
        self.assert_schema()
        self.assertEqual(self.query("SELECT name FROM cafe"), [("Existing fixture",)])

    def test_existing_schema_and_notes(self):
        self.prepare_legacy()
        self.upgrade("0008_cafe_email")
        # Pre-fix 0001 could leave both later objects present before 0009.
        self.run_python("-c", """
from app import app
from models import db, CafeSource
from sqlalchemy import MetaData, Table
from werkzeug.security import generate_password_hash
from datetime import datetime, date, time
import secrets
with app.app_context():
    CafeSource.__table__.create(db.engine)
    db.session.execute(db.text("ALTER TABLE booking ADD COLUMN owner_note VARCHAR(300) NULL"))
    tables = MetaData()
    users = Table("user", tables, autoload_with=db.engine)
    bookings = Table("booking", tables, autoload_with=db.engine)
    now = datetime.now()
    uid = db.session.execute(users.insert().values(
        username="Fixture", email="test@example.test", role="student", created_at=now,
        password_hash=generate_password_hash(secrets.token_urlsafe(32)))).inserted_primary_key[0]
    db.session.execute(CafeSource.__table__.insert().values(
        cafe_id=1, provider="fixture", source_id="existing"))
    db.session.execute(bookings.insert().values(cafe_id=1, user_id=uid, booking_date=date.today(),
        booking_time=time(11), owner_note="Existing note", party_size=2, status="pending",
        created_at=now, updated_at=now))
    db.session.commit()
""")
        self.upgrade()
        self.assert_schema()
        self.assertEqual(self.query("SELECT email,role FROM user"), [("test@example.test", "student")])
        self.assertEqual(self.query("SELECT c.name,s.source_id,b.owner_note FROM cafe c "
                                    "JOIN cafe_source s ON s.cafe_id=c.id JOIN booking b ON b.cafe_id=c.id"),
                         [("Existing fixture", "existing", "Existing note")])
