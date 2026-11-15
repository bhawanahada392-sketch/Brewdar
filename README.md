# Brewdar

**Find Your Vibe. Discover Your Café.** Brewdar is a Kota, Rajasthan café directory and discovery site built with Flask, SQLAlchemy, SQLite, and Bootstrap. Café records are entered by admins or imported from a supplied CSV; the app does not scrape third-party listings or seed fictional cafés.

## Run locally on Windows

Requires Python 3.10 or later. If PowerShell blocks activation scripts, keep the virtual environment and call its executables directly:

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe app.py
```

Open http://127.0.0.1:5000. Startup creates `instance/brewdar.db`, applies the idempotent public-directory schema migration, and creates the upload directory. No café or account demo data is inserted.

To create the first administrator, open a second PowerShell window in the project folder and run:

```powershell
.\.venv\Scripts\python.exe -m flask --app app create-admin
```

Choose a unique email and a password with at least 12 characters. Admin sign-in is at `/admin/login`. Café owners can register through `/register`; student accounts can register there too.

Set a persistent, random `SECRET_KEY` environment variable before deployment. `DATABASE_URL` can override the SQLite URL. Uploaded images are limited to PNG, JPG, JPEG, and WebP files up to 8 MB. Images can also be linked by URL; provide only image URLs you have permission to use.

## Directory CSV import

Admin dashboard → **Download sample CSV** provides a header-only template. Required field: `name`. Other columns can be left blank and stay `NULL` in the database. Supported columns include address, locality, contact, opening hours, cuisine, price range, cost, map/site/social links, rating attribution, information source, image URL, and menu.

The optional `menu` cell accepts a JSON array of objects with `category`, `item`, and non-negative integer `price` fields. Import validates rows, skips duplicates and malformed rows, and reports skipped row numbers. Duplicate detection uses café name plus address when both addresses exist, otherwise name plus locality. Review the report and correct skipped rows before re-importing.

## Access and ownership

- Public directory pages show active, admin-approved listings, whether claimed or unclaimed.
- A claim creates a pending verification request. It does not change café ownership. Only an admin approval assigns `owner_id` and marks ownership verified.
- Owners may edit details, photos, menu prices, offers, and events only for cafés they own that are approved and verified. Detail edits return to admin review.
- Admins can edit, activate/deactivate, approve/reject, or remove records, manage accounts, review claims, and import CSV.

## Migrations and existing data

The app runs `migrations/public_directory.py` at startup and adds missing columns/indexes without replacing existing café, menu, or photo records. Existing approved owner-managed listings are migrated as claimed based on their prior admin approval. The three known development seed cafés are marked inactive and detached from the demo owner so they cannot appear as real Kota listings. Back up `instance/brewdar.db` before the first upgraded run.

For a clean local reset, stop the server and remove `instance/brewdar.db`; the next launch creates an empty database with the current schema. Do not remove a database containing production records.

## Tests

Run the integration tests with:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -v
```

The tests cover claimed and unclaimed directory visibility, null-field rendering, claim approval/rejection and access control, duplicate claims, and CSV validation/deduplication.

## Project layout

```text
app.py
models.py
migrations/
templates/
static/
uploads/
tests/
requirements.txt
```
