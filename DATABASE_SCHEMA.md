# Brewdar database schema

Production uses MySQL 8.0 through SQLAlchemy and MySQL Connector/Python. Flask-Migrate/Alembic revisions live in `migrations/alembic/`. `cafe` is the canonical directory table; claiming a café assigns its nullable `owner_id` and updates its claim/verification state. No parallel public-directory table is used.

## Accounts and directory

- `user`: username, unique email, password hash, role (`student`, `owner`, `admin`), creation time.
- `cafe`: nullable owner FK; name, address, locality, description, vibe, budget, average cost for two, facilities, legacy and current hours fields, contact, cuisine, price range, map/site/Instagram URLs, optional rating and attribution, information/verification sources, menu note, claim and approval states, active state, and timestamps. Indexes cover public filters, owner, status, and name.
- `cafe_photo`: café FK, local or external image URL, source attribution, and main-image flag.
- `menu_category`: café FK and category name.
- `menu_item`: category FK, item name, price, optional description/image.
- `cafe_claims`: café and claimant FKs, verification details, optional evidence link and private evidence file reference, pending/under-review/info-required/approved/rejected state, unique nullable active café key, admin note, submission/review timestamps. Private documents are stored under ignored `instance/private_claim_evidence/` and streamed only through an admin-authorized route.
- `favourite`: user and café FKs with a unique pair.
- `review`: user/café FKs, 1–5 rating, text, moderation state, optional owner response and response timestamp. Only approved reviews are public. Only the verified café owner can respond. Directory ratings sourced from third parties are not overwritten by reviews.

## Engagement and moderation

- `booking`: student/café FKs, date/time, party size, note, pending/confirmed/rejected/cancelled/completed status, timestamps.
- `notification`: user FK, type/title/body, optional internal link, read and creation timestamps.
- `cafe_view`: café FK, nullable viewer FK, visit timestamp; backs owner view analytics.
- `offer`, `event`: café FK and content/date fields with approval status. Owner submissions are pending until admin moderation.
- `contact_message`: optional user FK, sender name/email/message, open/resolved status and timestamps; submissions are visible to admins only.
- `activity_log`: nullable actor FK, action, entity identifier/type, optional JSON detail and timestamp.
- `menu_import`: café/owner FKs, uploaded filename, review/published/failed status, extracted OCR text and timestamps. The original uploaded file is not retained.
- `menu_import_item`: import FK, OCR source line, editable candidate name/category/price, confidence and manual-review flag. Rows only enter the active menu after owner confirmation and publish.

## Migration notes

`0001_brewdar_schema` establishes missing metadata tables and runs the compatibility migration for older directory schemas. `0002_contact_inbox` adds the database-backed contact inbox. `0003_owner_review_responses` adds owner replies to reviews. `0004_claim_review_statuses` adds staged claim review states. `0005_private_claim_evidence` adds the private evidence file reference. Upgrades are additive/idempotent where possible. The baseline downgrade intentionally refuses destructive rollback; back up MySQL before applying changes and use a reviewed forward migration for future schema edits.

For migration from an existing SQLite file, use `scripts/migrate_sqlite_to_mysql.py` against an empty target schema. It preserves existing tables/columns and refuses any non-empty target. The source remains unchanged. CSV imports are separate, idempotent for matching café identities, and never overwrite an existing café record.
