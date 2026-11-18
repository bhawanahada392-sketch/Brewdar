# Brewdar MySQL schema

`brewdar_db` is initialized from the shared SQLAlchemy models in `models.py` using the MySQL Connector/Python driver. Café discovery reuses the project's existing `cafe` table instead of creating a second café directory table. Table names below are the actual model table names.

## Café discovery data

### `cafe` — canonical shared café record

| Column | Purpose |
| --- | --- |
| `id` | Primary key |
| `owner_id` | Optional owner account; references `user.id` |
| `name` | Café name |
| `locality` | City, neighborhood, or locality |
| `address` | Street address |
| `description` | Public description |
| `vibe` | Vibe or visit style |
| `budget_range` | Legacy-compatible budget label |
| `avg_cost` | Average cost for two, in INR |
| `facilities` | Comma-separated features such as Wi-Fi or outdoor seating |
| `approval_status` | Admin approval state |
| `open_hours` | Legacy opening-hours field |
| `rating` | Optional rating |
| `contact` | Optional phone or contact detail |
| `opening_hours` | Public opening-hours detail |
| `cuisine` | Cuisine summary |
| `price_range` | Display price range |
| `maps_url` | Optional map link |
| `website_url` | Optional website link |
| `instagram_url` | Optional social link |
| `rating_source` | Rating attribution |
| `info_source` | Data provenance; seeded fiction uses `demo_seed_fictional` |
| `verification_source_url` | Optional source record |
| `verified_date` | Date information was checked |
| `menu_info` | Optional free-text menu note |
| `claim_status` | Claim workflow state |
| `verification_status` | Owner verification state |
| `is_active` | Whether the listing is visible |
| `created_at` | Record creation time |
| `updated_at` | Last record update time |

Indexes support common name, locality, vibe, budget, feature, cuisine, price-range, active-state, owner, and claim lookups.

The form field “city” maps to the existing `locality` column, “category” maps to `cuisine`, “features” maps to `facilities`, and the Google Maps URL maps to `maps_url`. This keeps the existing café record reusable by the other Brewdar modules.

### `cafe_photo` — café images

`id` (primary key), `cafe_id` (foreign key to `cafe.id`), `image_url`, optional `source_url`, and `is_main`. Multiple photos per café are supported; the row with `is_main=1` is the cover. Uploaded files are stored under `static/uploads/cafes/<cafe_id>/`, while MySQL stores paths relative to Flask's static directory. External image URLs from existing imports remain supported.

### `menu_category` — menu grouping

`id` (primary key), `cafe_id` (foreign key to `cafe.id`), and `category_name`. A composite index supports category lookup by café.

### `menu_item` — menu entries

`id` (primary key), `category_id` (foreign key to `menu_category.id`), `item_name`, `price` (INR), optional `description`, and optional `image_url`. Café ownership follows `menu_item → menu_category → cafe`.

## Other shared application tables

| Table | Columns |
| --- | --- |
| `user` | `id` (PK), `username`, `email` (unique), `password_hash`, `role`, `created_at` |
| `cafe_claims` | `id` (PK), `cafe_id` (FK), `claimant_id` (FK to `user.id`), `verification_details`, `evidence_url`, `status`, `active_cafe_id` (unique nullable key for one active claim per café), `admin_note`, `created_at`, `reviewed_at` |
| `favourite` | `id` (PK), `user_id` (FK), `cafe_id` (FK); unique pair on user and café |
| `offer` | `id` (PK), `cafe_id` (FK), `title`, `description`, `discount_details`, `valid_until` |
| `event` | `id` (PK), `cafe_id` (FK), `title`, `description`, `event_date` |
| `review` | `id` (PK), `cafe_id` (FK), `user_id` (FK), `rating`, `body`, `created_at` |

The model constraints and relationships are defined in `models.py`. `init_db.py` creates the full shared schema and applies idempotent MySQL upgrades before seeding demo records.
