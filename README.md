# Brewdar

**Find Your Vibe. Discover Your Café.** Brewdar is a Flask café directory and discovery site. It uses MySQL through SQLAlchemy and MySQL Connector/Python. The shared café records remain in the existing `cafe` table; photos and categorized menu items stay in their existing related tables so the owner, booking, recommendation, and admin modules can reuse them.

## Local setup on Windows

Requires Python 3.10+ and MySQL Server 8.0+. From PowerShell in the project folder:

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
```

Edit `.env` and set the MySQL account values. The default schema name is `brewdar_db`:

```dotenv
MYSQL_HOST=localhost
MYSQL_USER=root
MYSQL_PASSWORD=your_mysql_password
MYSQL_DATABASE=brewdar_db
MYSQL_PORT=3306
SECRET_KEY=replace-with-a-long-random-value
```

The `.env` file is local and ignored by Git. Database passwords are read only from environment variables; do not commit credentials.

Initialize the schema and insert the demo data:

```powershell
.\.venv\Scripts\python.exe init_db.py
```

`init_db.py` creates `brewdar_db` if needed and creates or upgrades the project tables. It inserts 20 fictional café listings with eight illustrative menu items apiece only when all application tables are empty. Every seeded listing is marked “Demo listing” in the interface and stored with `info_source=demo_seed_fictional`; the business names, details, hours, and prices are not real-world claims. Café and menu photos use generic hosted images. Repeated runs preserve existing application data.

Start the existing Flask application:

```powershell
.\.venv\Scripts\python.exe app.py
```

Open <http://127.0.0.1:5000/discover> or the **Cafés** directory at `/cafes`. Admins can create accounts with `python -m flask --app app create-admin`. Owners and students can register at `/register`. Admins can add immediately visible records at `/admin/cafe/new`; owner submissions at `/owner/cafe/new` remain pending until admin approval.

## Discovery routes

- `GET /discover` — responsive discovery page; browser filters request current database results.
- `GET /api/cafes` — café list. Optional query parameters: `q`, `location`, `budget` or `max_cost`, `price_range`, `vibe`, and `feature` or `features`.
- `GET /api/cafes/<cafe_id>` — café details and categorized menu.
- `GET /api/cafes/<cafe_id>/menu` — menu items for one café.
- `GET /cafe/<cafe_id>` — existing full café detail page, reviews, links, and menu.

Public discovery only returns active, admin-approved listings. Unknown café IDs return 404; database connection errors return 503. Searches use bound ORM parameters.

## Database schema

The project’s established `cafe` table is the canonical café record (one table, shared across modules). Its `locality`, `address`, `description`, `price_range`, `avg_cost`, `vibe`, `facilities`, `open_hours`, `contact`, and `created_at` fields cover the discovery data. `avg_cost` is displayed as the average cost for two. Café images are stored as `cafe_photo` rows. Menus use `menu_category` and `menu_item`; each menu item belongs to one category, which belongs to one café. Menu items include `description` and `image_url`.

Admin and café-owner forms accept one main photograph and up to eight additional JPG, JPEG, PNG, or WEBP images (8 MB total per request). Uploads are checked against the file signature, assigned random secure filenames, and stored under `static/uploads/cafes/<cafe_id>/`. MySQL stores relative paths in `cafe_photo.image_url`, and `is_main` selects the cover image. Café-management forms use a session CSRF token. Owner submissions retain the existing admin-review workflow.

See [DATABASE_SCHEMA.md](DATABASE_SCHEMA.md) for all tables, columns, indexes, and foreign-key relationships. `database.py` also exposes reusable MySQL connection, cursor, parameterized query, commit, rollback, and cleanup helpers for other modules.

## Existing modules and CSV imports

The existing authentication, owner, admin, claims, reviews, favourites, offers, events, and recommendation features remain in the same Flask application. Owners and admins continue to manage records through the same `cafe`, `cafe_photo`, `menu_category`, and `menu_item` tables.

Admin dashboard → **Download sample CSV** provides a header-only template. The optional `menu` field accepts JSON objects with `category`, `item`, and non-negative integer `price` values. Import validates rows and skips duplicates or malformed rows.

## Database verification

On successful initialization, the script prints the MySQL server version, table names, number of demo cafés and menu items, minimum menu count per demo café, and count of menu rows without a café. Expected demo totals on a fresh database are 20 cafés, 160 menu items, at least 6 items for every café, and zero orphan menu items. Database errors include setup guidance; update `.env` and rerun `init_db.py` after changing credentials.

The original missing-table 503 followed a partial `db.create_all()` failure: MySQL requires check-constraint names to be unique within the schema, while the café and claim tables originally shared one name. The constraint names are now distinct, and initialization creates all 10 project tables successfully. Connection/authentication errors, missing schemas/tables, and unreachable MySQL are reported separately.

## Tests

The integration tests use a separate MySQL schema. Set `MYSQL_TEST_DATABASE` to a disposable schema name that is different from `MYSQL_DATABASE` before running them; the tests recreate tables in that test schema.

```powershell
mysql --host=localhost --user=root --password --execute="CREATE DATABASE brewdar_test_db CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;"
$env:MYSQL_TEST_DATABASE = "brewdar_test_db"
.\.venv\Scripts\python.exe -m unittest discover -v
```

## Project layout

```text
app.py
models.py
database.py
init_db.py
seed_data.py
migrations/
templates/
static/
tests/
requirements.txt
DATABASE_SCHEMA.md
```
