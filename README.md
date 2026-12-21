# Brewdar

**Find Your Vibe. Discover Your Café.** Brewdar is a Flask café discovery, directory, and owner claiming platform for Kota, Rajasthan. Café entries share the existing `cafe` table whether they are unclaimed or owner verified. Public discovery only displays active, admin-approved records. Missing information stays blank in the database and uses a clear fallback in the UI.

New to Brewdar? Follow the [Windows setup guide](SETUP.md) to go from the downloaded source to your first local login.

## Requirements

- Windows 10/11, Python 3.11–3.13 recommended, and MySQL Server 8.0+
- Tesseract OCR for menu image/PDF recognition (manual menus work without it)
- Internet access in browsers for Bootstrap, Font Awesome, and Chart.js CDNs

Python 3.14 can work when wheels are available, but a Python 3.12 virtual environment is the safer choice for native MySQL/OCR dependencies.

## Local setup on Windows

Use PowerShell from the repository root. These commands use Python 3.11 and keep an existing `.env` intact.

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
if (-not (Test-Path -LiteralPath .env)) {
    Copy-Item -LiteralPath .env.example -Destination .env
}
```

1. Start a local MySQL 8 server. Use a separate, empty `utf8mb4` development schema and a private local account with permissions for migrations and application reads and writes on that schema. Keep shared and production data separate.
2. Edit the ignored `.env` file. Set `MYSQL_HOST`, `MYSQL_PORT`, `MYSQL_DATABASE`, `MYSQL_USER`, `MYSQL_PASSWORD` and a private random `SECRET_KEY`. Set `FLASK_ENV=development`, `FLASK_DEBUG=0` and `BREWDAR_ORIGIN=http://localhost:5056`. Check inherited environment variables too. Leave `DATABASE_URL` unset because it overrides the Flask connection and `init_db.py` refuses mixed targets.
3. Ensure the application can write its local upload and `instance/private_claim_evidence/` folders. For optional OCR, put Tesseract on `PATH` or set `TESSERACT_CMD` to its executable. Manual menu entry works without OCR.

## Initialize and run locally

Confirm the target schema before running initialization. To transfer an existing SQLite database, see **Existing SQLite data** first.

```powershell
.\.venv\Scripts\python.exe init_db.py
.\.venv\Scripts\python.exe -m flask --app app create-admin
.\.venv\Scripts\python.exe -m flask --app app run --host 127.0.0.1 --port 5056
```

`init_db.py` can create a missing schema if permitted. It applies all migrations, then imports the 19 checked listings from `static/kota_cafes_verified.csv`. Repeated imports skip matches and preserve existing edits. The seed creates no accounts, menu items or reviews. Use `create-admin` only when you need a local administrator.

Open [Brewdar](http://localhost:5056/) or the [public directory](http://localhost:5056/cafes). For subsequent starts use only the final command. Stop the development server with Ctrl+C. Restart after Python or template edits when debug mode is off, then refresh the browser. Keep the origin and port aligned for password reset links.

For an existing local MySQL database, take a backup before upgrading. To apply migrations without importing any listings, run the first command alone. The second command runs the verified seed independently.

```powershell
.\.venv\Scripts\python.exe -m flask --app app db upgrade
.\.venv\Scripts\python.exe -m flask --app app import-verified-cafes
```

## Role flows

- **Guest** — `/` redirects to `/login`. Explore approved listings at `/cafes` or register at `/register` as a student or owner.
- **Student** — New accounts open `/profile/onboarding/1`. Finish or skip the five optional steps to reach `/`. Resume or edit answers and the profile photo from `/profile`. Manage favourites and table requests from the signed-in navigation.
- **Owner** — Start at `/owner/onboarding` to claim a listing or submit a new one. Admin approval is required before managing that cafe. At `/owner/dashboard`, manage verified listings, menu, photos, promotions and booking requests. Offers and events need moderation.
- **Admin** — Use the CLI for account creation. Sign in for `/admin` to review claims and listings, correct or hide entries, moderate content, review accounts and inspect activity.
- Use **Sign out** to submit `POST /logout`. Use **Forgot password?** on the login page for recovery.

## Sign-in and password recovery

In development, enter a unique password at the hidden terminal prompt. In production, the command queues a single-use setup link to the administrator's own email. Test addresses ending in `.test` are refused for production admins. The only public registration roles at `/register` are student and owner.

All three roles can use `/login`. Students land at `/`, admins at `/admin`, and owners at `/owner/dashboard` if they manage an active, approved and verified café. Other owners go to `/owner/onboarding`. The separate `/admin/login` form is restricted to admins. A permitted local return path can take priority.

The authentication migration preserves existing accounts and requires a fresh sign-in. Logins last up to 12 hours. Signing out revokes that session. Resetting a password revokes every session for the account. Both login forms share limits of five failures per email and 30 per IP in 15 minutes. Recovery permits three requests per email and 15 per IP in 15 minutes.

- Set `BREWDAR_ORIGIN` to the trusted origin with the correct port. Development defaults to `http://localhost:5000` and captures messages in the process-local `app.extensions["mail_outbox"]`. Only the last 100 messages are kept. There is no public inbox or external delivery in development.
- The latest link works once for up to 30 minutes. The browser uses JavaScript to submit the URL fragment to the same site over a CSRF-protected POST. Keep request bodies and mail contents out of logs.
- Production requires `FLASK_ENV=production`, HTTPS, a random `SECRET_KEY` of at least 32 characters, `MAIL_FROM`, and `SMTP_HOST`. SMTP uses implicit TLS on `SMTP_PORT` (default 465). Supply `SMTP_USER` and `SMTP_PASSWORD` through private environment settings when authentication is required. Delivery runs in the application process without durable retries.

## Existing SQLite data

If you have an existing SQLite database at `instance/brewdar.db`, first take a backup. After setting up the empty MySQL schema and applying migrations, copy useful rows using the safe one-time transfer script:

```powershell
.\.venv\Scripts\python.exe scripts\migrate_sqlite_to_mysql.py
```

The script reads SQLite in read-only mode, copies matching tables/columns, refuses to write if any target application table already contains data, and leaves the source untouched. It will not reconcile conflicting MySQL data. It preserves existing source records; do not run after importing CSV data unless the target is still empty. Old café photos are referenced by paths in the database, so copy the referenced local files to the corresponding static upload folders if your source uses local uploads.

## Public verified café CSV

`static/kota_cafes_verified.csv` contains Kota café records with source links and checked dates. Empty cells mean the source did not provide a field. Do not fill unavailable prices, ratings, contact details, or opening hours with estimates. The admin dashboard also provides a blank import template. Imports validate values, skip duplicates, and do not update an existing café. Each café remains a single record when its ownership claim is approved.

## Main functionality

- Customer navigation: Home, Explore Cafés, Offers, Events, Bookings, Favorites, and Compare. `/discover` and `/recommendations` are compatibility redirects into the single Explore directory. Completed café bookings remain in Bookings; there is no separate Visits page.
- Public directory: `/cafes`, `/cafe/<id>`, database-backed search/filter/sort, comparison, favourites, and weighted recommendations from known café attributes.
- Owner onboarding: owner registration opens `/owner/onboarding`, where an owner searches existing unclaimed cafés or submits a new listing for review. Existing café claims require a written verification explanation and admin review; optional proof documents stay private in `instance/private_claim_evidence/` and are downloadable only by admins. Brewdar does not claim to perform OTP or phone verification.
- Owner workspace: Overview, My Cafés, Café Information, Menu Management, Photos & Gallery, Offers, Events, Bookings, Booking Settings, Reviews, Analytics, and Account Settings are separated into role-protected pages. Only approved, claimed, verified cafés can be managed. Multiple cafés can be selected in the workspace.
- Claim review: admins can mark claims under review, request more information, approve, or reject. Owners can submit follow-up information; none of these pending states grants editing access.
- Student accounts: password hashing, favourites, café booking requests, reviews queued for moderation, profile, and notifications.
- Admin account: café CRUD and activate/deactivate, staged claim review, account management, verified CSV import, review/offer/event moderation, contact inbox, and activity log.
- All form mutations use a session-backed CSRF token. Role checks and café ownership checks are enforced on the server. Confirmation prompts for destructive actions use the shared themed dialog.

## Tests

In a fresh development shell, leave `BREWDAR_TEST_MYSQL_DIR` unset. Run the default suite from the repository root. It uses in-memory SQLite for Flask workflows and skips the separately gated MySQL checks. Synthetic claim uploads need a writable evidence folder. Use a disposable checkout for test files.

```powershell
.\.venv\Scripts\python.exe -m unittest discover -v
```

For integration tests use only a disposable, private MySQL instance. Set the process environment variables `MYSQL_HOST=127.0.0.1`, a non-default `MYSQL_PORT`, `MYSQL_USER`, `MYSQL_PASSWORD` and `BREWDAR_TEST_MYSQL_DIR` pointing to the exact server data directory. These tests require privileges to create randomly named test schemas. Run each separately. Test schemas can remain for inspection.

```powershell
.\.venv\Scripts\python.exe -m unittest -v tests.test_mysql_init
.\.venv\Scripts\python.exe -m tests.test_auth_mysql
.\.venv\Scripts\python.exe -m tests.test_profile_mysql
.\.venv\Scripts\python.exe -m tests.test_dashboard_mysql
.\.venv\Scripts\python.exe -m tests.test_booking_mysql
```

The booking suite checks simultaneous requests for the last table, closures racing confirmation, overnight and adjacent visits, capacity, role and cafe boundaries, discovery results, rescheduling, reminders, cancellation, expired promotions and verified reviews. The initialization suite checks fresh installs and upgrades including existing table allocations. The separate catalogue test below also requires the source CSVs and dry-run report.

## Current limitations

- **Request a table** accepts pending requests. Confirmation requires configured tables and a duration for the specific cafe. Discovery checks Brewdar inventory at search time. Walk-ins and reservations made outside Brewdar are unknown. Owners must confirm each visit. See **Request a table** below.
- Development email stays in a process-local outbox and disappears on restart. Public pages use external CDNs for some fonts, icons and scripts.
- Menu OCR accepts JPG, PNG or PDF up to 8 MB and 10 PDF pages. Tesseract must be installed for recognition. Owners review drafts and prices before publication.
- Browser layout checks do not establish physical-device or cross-browser support. Check the collapsed menu with Tab, Enter and Escape, and scroll sign-in at short heights on both sides of 900 CSS px.

## Offline UCI recommender

This is an optional **offline-only, non-Kota** experiment. The live directory uses its own ranking. UCI place and user IDs stay separate from Brewdar and the script writes no MySQL records. Set `$folder` to a directory containing `rating_final.csv`, `chefmozcuisine.csv`, `geoplaces2.csv` and `usercuisine.csv`. Choose a fresh output directory to avoid overwriting an earlier evaluation.

```powershell
.\.venv\Scripts\python.exe -m scripts.uci_recommender --data "$folder" --out ".\uci-results" --seed 2026
```

Review `report.md`, `metrics.json`, `split.csv` and `top10.csv` in the output directory for the held-out comparison with popularity, coverage and limitations.

## Kota Overture CSV rehearsal

Use the two exact Kota attachments. The verified CSV must match the checked-in 19-row seed byte for byte. The audit reads the 103 Overture rows locally. Only the configured OSM way IDs are sent when fetching the geometry. Use new output paths and omit `--fetch-scope` to reuse a previously saved geometry file.

```powershell
.\.venv\Scripts\python.exe -m scripts.import_overture_csv --csv "$folder/Brewdar_Kota_Overture_Cafes.csv" --seed "$folder/kota_cafes_verified.csv" --geometry "$folder/areas.json" --fetch-scope --report "$folder/plan.json"
.\.venv\Scripts\python.exe -m unittest -v tests.test_overture_csv
.\.venv\Scripts\python.exe -m tests.test_overture_mysql --csv "$folder/Brewdar_Kota_Overture_Cafes.csv" --seed "$folder/kota_cafes_verified.csv" --geometry "$folder/areas.json" --report "$folder/plan.json"
```

Set `$folder` to the attachment directory. The first command is read-only with respect to the database. The final command requires the private MySQL test settings described above, rechecks the complete dry run and creates a fresh disposable schema. It rehearses the same five rows twice. No command publishes or writes to the development catalogue.

The configured OSM footprint is an approximate scope for review. Outside pins are skipped. The report keeps duplicate warnings even on skipped rows. In-scope possible matches, ambiguous names, source notes and confidence below 0.70 require review. Distinct branches are never merged automatically. The five highest-confidence eligible records are held inactive and pending. Raw CSV fields, source IDs including aliases, pin links, upstream credits, release, licensing and matched OSM ways stay attached to each staged record. Never pass candidates to the verified-seed importer.

## Request a table

For an existing local checkout, stop Flask, confirm the private MySQL target, back it up and run `.\.venv\Scripts\python.exe -m flask --app app db upgrade` before starting the updated app. Fresh setup includes `0015_dining`. This revision keeps the existing inventory, visits and reviews. It adds optional daily hours, table labels and active flags, closures, pending time changes, reminder references and verified visit references. It creates no capacity or opening times for existing cafes.

### Set up a cafe as its verified owner

1. Open **Booking settings** in the owner dashboard at `/owner/booking-settings` and select your approved cafe. Keep **Request only** until you know its capacity. Owners can decline requests in this mode. Confirmation requires configured inventory.
2. Enter the visit duration in whole minutes and a daily bookable window in Kota time (`Asia/Kolkata`, IST). Enter different start and end times. An earlier closing time means the next day. The duration must fit the window. The database supports 1–1440 minutes. This daily form cannot express 24-hour opening, split shifts or different schedules by weekday.
3. Enter a positive seat count for each table. Choose a distinct label or keep the table number. Save once per additional table. Uncheck **Active** to take a table out of use. **Switch to request only** keeps the owner’s table list and disables confirmations.
4. Use **Closures** to block all tables for a one-off interval. For a full day, use midnight to midnight on consecutive dates. You can remove a closure later. If another tab changed settings, reload and review them first.
5. A conflicting change lists the affected confirmed bookings. Keep the settings, agree a new time with the guest, let the guest cancel, or wait for the visit to end. Resolve older confirmations with unknown durations explicitly. The app never cancels a guest to make a setting fit.

### Discovery and reservations

Open `/cafes` to browse normally or enter a future date, time in IST and party size of 1–20 together. The cafe page carries these into **Request a table**. The cost for two is separate from a per-person budget. Check the cafe page for the menu, location, approved offers and upcoming events. A table request does not reserve event admission.

- **Can request this time** means an active table fits the entire visit at the time of the search. Confirmation rechecks the inventory.
- **No matching table at this time** means the visit conflicts with the hours, closures, occupancy or seating limits.
- **Availability not provided** means inventory or reliable hours are missing, or an older confirmation needs resolution. Brewdar checks a configured booking window and any simple published daily hours it can read. Ask the cafe about exceptions.

A pending request holds no inventory. Each confirmation uses one smallest suitable free table for one party. Visits can touch at their endpoints. Tables cannot be split or joined. The owner can confirm or decline under `/owner/bookings`. Settings and decisions lock the same MySQL cafe row. A unique table-minute key prevents double allocation. Allocation and the status update commit together.

Students can cancel their own future pending or confirmed visits in `/bookings`. For an eligible confirmation, open **Request a different time**. One proposal can be pending at a time. **Upcoming** in the owner workspace shows both times. Approval swaps the reservation in one transaction. A conflict keeps the original reservation and leaves the proposal pending. Declining the proposal keeps the original reservation. Cancelling the visit releases the table and clears any proposal.

Owners can mark visits completed after the end. For an active approved cafe, the student who completed the visit can select **Review this visit** under past bookings once per booking. Admins review the submission at `/admin/moderation`. Only approved booking-linked reviews show the verified visit label. Community and legacy reviews remain separate.

### In-app reminders

Check `/notifications` for booking decisions and time changes. To issue reminders locally, run the following from the repository root with the same development settings as Flask.

```powershell
.\.venv\Scripts\python.exe -m flask --app app booking-reminders
```

Run manually or use Windows Task Scheduler with the repository as the working directory, for example every 15 minutes. Flask does not start a scheduler. The command handles future confirmed visits within 24 hours at active approved cafes. Repeated runs skip existing reminders. Moving, cancelling or completing a visit removes its obsolete reminder. The next run can remind the guest about the approved new time. Delivery stays in the app.

### Try the flow on disposable local data

1. Create synthetic owner and student accounts plus a local CLI admin. Have the owner submit **Copper Bean Pilot Cafe** and the admin approve it. Use separate sessions for the three roles.
2. In the synthetic cafe only, configure one active **Courtyard** table with four seats, 60-minute visits and a 10:00–22:00 window.
3. Search as the student for three guests at 15:00 on a future day. Open the result and submit the prefilled request. Confirm as the owner and check the student's notification.
4. Try a 15:15–16:30 closure for that same day. The app should identify the conflicting visit. Request 15:30 as the student, approve the change as the owner and verify the updated booking. Cancel as the student and check the table is available to request again.
5. For a separate completed visit, submit a review, approve it as the admin and check its label on the public cafe page. The automated booking suite uses a disposable completed visit to avoid waiting for a real visit.

### Operator commands

For a full inventory replacement only, a trusted local operator can use the earlier CLI. Repeat `--seats` once per table. The CLI replaces the table list and clears the owner booking window. Its `--request-only` option removes the tables. Closures remain. Active or unresolved legacy confirmations block replacement. Prefer the owner form for routine edits.

```text
.\.venv\Scripts\python.exe -m flask --app app configure-booking --cafe-id <id> --minutes <duration> --seats <first-table-size> --seats <second-table-size>
.\.venv\Scripts\python.exe -m flask --app app configure-booking --cafe-id <id> --request-only
```

## Project layout

```text
app.py                         Flask routes, access checks, APIs, and CLI commands
auth.py                        Sessions, login throttles, redirects and email recovery
models.py                      SQLAlchemy tables and relationships
database.py                    MySQL connection helpers
init_db.py                     MySQL initialization and verified CSV import
menu_ocr.py                    OCR extraction and conservative menu parsing
scripts/migrate_sqlite_to_mysql.py
scripts/import_overture_csv.py
scripts/uci_recommender.py
booking_inventory.py           Availability, table allocation and reminder commands
booking_settings.py            Owner settings, closure validation and conflict checks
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
