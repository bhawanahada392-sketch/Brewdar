# BREWDAR

**Find Your Vibe. Discover Your Café.** Brewdar is a Flask café discovery, directory, and owner claiming platform for Kota, Rajasthan. Café entries share the existing `cafe` table whether they are unclaimed or owner verified. Public discovery only displays active, admin-approved records. Missing information stays blank in the database and uses a clear fallback in the UI.

## Requirements

- Windows 10/11, Python 3.11–3.13 recommended, and MySQL Server 8.0+
- Tesseract OCR for menu image/PDF recognition (manual menus work without it)
- Internet access in browsers for Bootstrap, Font Awesome, and Chart.js CDNs

Python 3.14 can work when wheels are available, but a Python 3.12 virtual environment is the safer choice for native MySQL/OCR dependencies.

## Windows installation

Open PowerShell in the project directory:

```powershell
py -3.12 -m venv .venv
\.venv\Scripts\python.exe -m pip install --upgrade pip
\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
```

Edit `.env` and set a private MySQL account, database, and random secret. Create the database and grant the app user access from a MySQL administrative prompt if they do not exist:

```sql
CREATE DATABASE brewdar_db CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE USER 'brewdar_app'@'localhost' IDENTIFIED BY 'choose-a-local-password';
GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, INDEX, REFERENCES ON brewdar_db.* TO 'brewdar_app'@'localhost';
```

Then use matching values in `.env`:

```dotenv
MYSQL_HOST=localhost
MYSQL_PORT=3306
MYSQL_USER=brewdar_app
MYSQL_PASSWORD=choose-a-local-password
MYSQL_DATABASE=brewdar_db
SECRET_KEY=generate-a-long-random-secret
FLASK_ENV=development
```

`.env` is local and ignored by Git. In production, set `FLASK_ENV=production`, a strong `SECRET_KEY`, and production MySQL credentials via environment variables. Brewdar refuses to start in production without a secret. Use HTTPS so secure session cookies can be sent.

For Tesseract on Windows, install the Tesseract OCR application from an official Windows installer/distribution, ensure it is on `PATH`, or set the full executable path in `.env`, for example:

```dotenv
TESSERACT_CMD=C:\Program Files\Tesseract-OCR\tesseract.exe
```

Menu digitization accepts JPG, PNG, and PDF files up to 8 MB (maximum 10 PDF pages). OCR extracts draft lines and only treats explicitly marked currency amounts as prices. Owners must edit/confirm rows before publication. No OCR result is automatically published and items/prices are never inferred when missing. Without the native Tesseract executable, the upload reports a setup message; manual menu editing remains available.

## Initialize and run

```powershell
\.venv\Scripts\python.exe init_db.py
\.venv\Scripts\python.exe app.py
```

`init_db.py` runs the Flask-Migrate/Alembic upgrades and idempotently imports the checked-in `static/kota_cafes_verified.csv`. It does not create demo users, fake cafés, or sample reviews. Source-checked public listings remain unclaimed and owner-unverified until an admin approves an ownership claim. Repeat initialization skips matching café records without overwriting them.

For manual migration commands:

```powershell
\.venv\Scripts\python.exe -m flask --app app db upgrade
\.venv\Scripts\python.exe -m flask --app app import-verified-cafes
```

Create the first administrator interactively (there are no shipped admin credentials):

```powershell
\.venv\Scripts\python.exe -m flask --app app create-admin
```

Students and café owners create their own accounts at `/register`; choose the corresponding role. `/admin/login` is the separate admin sign-in page. Never use a static, shared password outside disposable local testing.

## Existing SQLite data

If you have an existing SQLite database at `instance/brewdar.db`, first take a backup. After setting up the empty MySQL schema and applying migrations, copy useful rows using the safe one-time transfer script:

```powershell
\.venv\Scripts\python.exe scripts\migrate_sqlite_to_mysql.py
```

The script reads SQLite in read-only mode, copies matching tables/columns, refuses to write if any target application table already contains data, and leaves the source untouched. It will not reconcile conflicting MySQL data. It preserves existing source records; do not run after importing CSV data unless the target is still empty. Old café photos are referenced by paths in the database, so copy the referenced local files to the corresponding static upload folders if your source uses local uploads.

## Public verified café CSV

`static/kota_cafes_verified.csv` contains Kota café records with source links and checked dates. Empty cells mean the source did not provide a field. Do not fill unavailable prices, ratings, contact details, or opening hours with estimates. The admin dashboard also provides a blank import template. Imports validate values, skip duplicates, and do not update an existing café. Each café remains a single record when its ownership claim is approved.

## Main functionality

- Customer navigation: Home, Explore Cafés, Offers, Events, Bookings, Favorites, and Compare. `/discover` and `/recommendations` are compatibility redirects into the single Explore directory. Completed café bookings remain in Bookings; there is no separate Visits page.
- Public directory: `/cafes`, `/cafe/<id>`, database-backed search/filter/sort, comparison, favourites, and weighted recommendations from known café attributes.
- Owner onboarding: owner registration opens `/owner/onboarding`, where an owner searches existing unclaimed cafés or submits a new listing for review. Existing café claims require a written verification explanation and admin review; optional proof documents stay private in `instance/private_claim_evidence/` and are downloadable only by admins. Brewdar does not claim to perform OTP or phone verification.
- Owner workspace: Overview, My Cafés, Café Information, Menu Management, Photos & Gallery, Offers, Events, Bookings, Reviews, Analytics, and Account Settings are separated into role-protected pages. Only approved, claimed, verified cafés can be managed. Multiple cafés can be selected in the workspace.
- Claim review: admins can mark claims under review, request more information, approve, or reject. Owners can submit follow-up information; none of these pending states grants editing access.
- Student accounts: password hashing, favourites, café booking requests, reviews queued for moderation, profile, and notifications.
- Admin account: café CRUD and activate/deactivate, staged claim review, account management, verified CSV import, review/offer/event moderation, contact inbox, and activity log.
- All form mutations use a session-backed CSRF token. Role checks and café ownership checks are enforced on the server. Confirmation prompts for destructive actions use the shared themed dialog.

## Tests

Run the isolated workflow suite; it uses an in-memory SQLite database and leaves the configured MySQL database untouched:

```powershell
\.venv\Scripts\python.exe -m unittest discover -v
```

The tests cover public/unclaimed and claimed directory behavior, null fallbacks, claim review states and RBAC, owner onboarding and pending listing restrictions, review and offers/events moderation, bookings, CSV validation/idempotency, separated owner pages, and migration helpers. The Alembic upgrade was also exercised against SQLite in-memory. A MySQL-backed production check still requires a reachable MySQL server and valid credentials in `.env`.

## Project layout

```text
app.py                         Flask routes, auth, RBAC, APIs, and CLI commands
models.py                      SQLAlchemy tables and relationships
database.py                    MySQL connection helpers
init_db.py                     MySQL initialization and verified CSV import
menu_ocr.py                    OCR extraction and conservative menu parsing
scripts/migrate_sqlite_to_mysql.py
migrations/alembic/            Flask-Migrate/Alembic revisions
migrations/public_directory.py legacy schema compatibility migration
templates/                     Bootstrap/Jinja pages
static/                        CSS, JavaScript, and verified café CSV
uploads/                       Private upload staging area
tests/                         Workflow/integration tests
requirements.txt
.env.example
DATABASE_SCHEMA.md
```
