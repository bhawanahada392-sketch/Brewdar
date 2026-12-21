# Brewdar on Windows

[Restart Brewdar](#3-already-set-up-start-here) · [Set up for the first time](#4-first-time-setup) · [Admin and partner](#5-admin-and-partner) · [Troubleshooting](#6-troubleshooting)

## 1. What Brewdar does

Brewdar helps people discover cafes in Kota and lets students request tables. Approved partners manage availability and bookings, and admins review claims and moderate listings. Flask runs the website, and MySQL stores the data. This guide uses a separate local test instance.

## 2. Project layout

```text
C:\BREWDAR\
├── app.py
├── database.py
├── requirements.txt
├── .env.example
├── migrations\
│   └── alembic\
│       └── versions\
│           └── 0015_dining.py
├── templates\
├── static\
│   └── kota_cafes_verified.csv
├── tests\
├── README.md
└── SETUP.md
```

- `app.py` runs the site and its Flask commands. `database.py` handles direct MySQL connections.
- `requirements.txt` lists Python dependencies. `.env.example` shows sample configuration.
- `migrations` updates the database schema. `templates` and `static` contain pages, styles and assets. The CSV provides the first 19 listings.
- `tests` holds automated checks. `README.md` covers developer workflows. `SETUP.md` is this guide.

**Local only.** `.venv` is generated on your PC. Keep any private `.env` file out of shared copies. After extracting, open the folder that directly contains `app.py` and `requirements.txt`. These blocks use `C:\BREWDAR`.

## 3. Already set up? Start here

Use these **two blocks** after completing setup once. Open two PowerShell windows and paste each block as a whole. Leave the existing MySQL service, its database, and any Brewdar server on 5056 alone.

| Window | Local address | What runs there |
| --- | --- | --- |
| Terminal A | `127.0.0.1:3307` | Isolated Brewdar MySQL |
| Terminal B | `http://127.0.0.1:5057` | Flask |

[Terminal A · Start MySQL](#start-mysql) · [Terminal B · Start Flask](#start-flask)

### Start MySQL

Skip this block if you know your test instance is already running from `%LOCALAPPDATA%\Brewdar-MySQL-3307\data` on 3307. A listener alone is insufficient to identify it.

**Terminal A · PowerShell**

```powershell
. {
    if (Get-NetTCPConnection -State Listen -ErrorAction Stop | Where-Object { $_.LocalPort -eq 3307 }) {
        throw 'Port 3307 already has a listener. Identify it before starting another process.'
    }
    $Info = Get-CimInstance Win32_Service -Filter "Name='MySQL80'" -ErrorAction Stop
    if (-not $Info -or $Info.PathName -notmatch '^\s*"?([^"]*?\\mysqld\.exe)(?:"|\s|$)') {
        throw 'Could not find mysqld.exe for the MySQL80 service.'
    }
    $MySqlD = $Matches[1]
    $MySqlBase = Split-Path -Parent (Split-Path -Parent $MySqlD)
    if (-not (Test-Path -LiteralPath $MySqlD -PathType Leaf)) { throw 'MySQL server executable is missing.' }
    $TestData = Join-Path $env:LOCALAPPDATA 'Brewdar-MySQL-3307\data'
    if (-not (Test-Path -LiteralPath (Join-Path $TestData 'mysql') -PathType Container)) {
        throw 'Initialized test data is missing. Stop here.'
    }
    & $MySqlD --no-defaults --console "--basedir=$MySqlBase" "--datadir=$TestData" --bind-address=127.0.0.1 --port=3307 --mysqlx=OFF
}
```

**Success** — MySQL displays `ready for connections` on 3307. Leave Terminal A open. If the directory is missing, use first-time setup. If a listener is unexpected, stop.

### Start Flask

Use the **Brewdar app database password** for `brewdar_local`. PowerShell hides what you type.

**Terminal B · PowerShell**

```powershell
. {
    Set-Location -LiteralPath C:\BREWDAR -ErrorAction Stop
    $Py = (Resolve-Path -LiteralPath .\.venv\Scripts\python.exe -ErrorAction Stop).Path
    if (Get-NetTCPConnection -State Listen -ErrorAction Stop | Where-Object { $_.LocalPort -eq 5057 }) {
        throw 'Port 5057 already has a listener. Identify it before starting another process.'
    }
    $Password = Read-Host 'Brewdar app database password' -AsSecureString
    if ($Password.Length -eq 0) { throw 'Enter the app database password.' }
    try {
        $Encoded = [Uri]::EscapeDataString([System.Net.NetworkCredential]::new('', $Password).Password)
        $env:DATABASE_URL = (
            'mysql+mysqlconnector://brewdar_local:{0}@127.0.0.1:3307/brewdar_local_5057' -f $Encoded
        )
    } finally {
        Remove-Variable Password, Encoded -ErrorAction SilentlyContinue
    }
    $env:FLASK_ENV = 'development'
    $env:FLASK_DEBUG = '0'
    $env:BREWDAR_ORIGIN = 'http://127.0.0.1:5057'
    $env:BREWDAR_COOKIE_NAME = 'brewdar_test_5057'
    $env:SECRET_KEY = & $Py -c "import secrets; print(secrets.token_urlsafe(48))"
    if ($LASTEXITCODE -ne 0 -or -not $env:SECRET_KEY) { throw 'Could not create the local session key.' }
    function Confirm-BrewdarTarget {
        & $Py -B -c @'
from os import environ
from pathlib import Path
from sqlalchemy import text
from app import app, db

data = Path(environ['LOCALAPPDATA']) / 'Brewdar-MySQL-3307' / 'data'
with app.app_context(), db.engine.connect() as conn:
    schema, port, user, folder = conn.execute(
        text('SELECT DATABASE(), @@port, CURRENT_USER(), @@datadir')).one()
    if (schema, port, user) != ('brewdar_local_5057', 3307, 'brewdar_local@127.0.0.1'):
        raise SystemExit('Wrong Brewdar database or user.')
    if Path(folder).resolve() != data.resolve():
        raise SystemExit('Wrong MySQL data directory.')
'@
        if ($LASTEXITCODE -ne 0) { throw 'Database check failed. Stop here.' }
    }
    Confirm-BrewdarTarget
    & $Py -m flask --app app run --host 127.0.0.1 --port 5057 --no-reload
}
```

**Success** — After the database check, Flask reports `Running on http://127.0.0.1:5057`. Open [the cafe directory](http://127.0.0.1:5057/cafes). A freshly seeded directory shows **19 cafes**. Sign in again if your session expired.

## 4. First-time setup

Use this path once for a fresh test directory. Never initialize the same data directory twice. Use unique test passwords and keep them out of screenshots, terminal transcripts, and shared files.

### 1. Check prerequisites

Install [Python 3.11 for Windows](https://www.python.org/downloads/windows/) and [MySQL Community Server 8.x](https://dev.mysql.com/downloads/mysql/) with the command-line tools. This checkout uses the installed `MySQL80` service to find the tools. Keep that service in its current state.

**Terminal B · PowerShell**

```powershell
Set-Location -LiteralPath C:\BREWDAR -ErrorAction Stop
Test-Path -LiteralPath @('.\app.py', '.\requirements.txt', '.\.env.example')
py -3.11 --version
Get-NetTCPConnection -State Listen -ErrorAction Stop |
    Where-Object { $_.LocalPort -in 3307, 5057 } |
    Select-Object LocalAddress, LocalPort, OwningProcess
```

**Success** — Three `True` results, Python `3.11.x` and no listeners listed on 3307 or 5057. If a port is already in use, identify its process before continuing.

### 2. Install Python dependencies

**Terminal B · PowerShell**

```powershell
. {
    if (-not (Test-Path -LiteralPath .\.venv -PathType Container)) {
        py -3.11 -m venv .venv
        if ($LASTEXITCODE -ne 0) { throw 'Virtual environment creation failed.' }
    }
    $Py = (Resolve-Path -LiteralPath .\.venv\Scripts\python.exe -ErrorAction Stop).Path
    & $Py -m pip install -r requirements.txt
    if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed.' }
    & $Py -m pip check
    if ($LASTEXITCODE -ne 0) { throw 'Dependency check failed.' }
}
```

**Success** — `No broken requirements found.` Stop if a command fails.

### 3. Find MySQL

**Terminal A · PowerShell**

```powershell
. {
    Get-Service -Name MySQL80 -ErrorAction Stop | Select-Object Name, Status
    $Info = Get-CimInstance Win32_Service -Filter "Name='MySQL80'" -ErrorAction Stop
    if (-not $Info -or $Info.PathName -notmatch '^\s*"?([^"]*?\\mysqld\.exe)(?:"|\s|$)') {
        throw 'Could not find mysqld.exe for the MySQL80 service.'
    }
    $MySqlD = $Matches[1]
    $MySqlBase = Split-Path -Parent (Split-Path -Parent $MySqlD)
    if (-not (Test-Path -LiteralPath $MySqlD -PathType Leaf)) { throw 'MySQL server executable is missing.' }
    & $MySqlD --no-defaults --version
}
```

**Success** — The service is named `MySQL80` and the executable reports MySQL 8.x. If PowerShell denies the service-path lookup, see troubleshooting before proceeding.

### 4. Initialize separate test data

**Terminal A · PowerShell**

```powershell
. {
    $TestHome = Join-Path $env:LOCALAPPDATA 'Brewdar-MySQL-3307'
    $TestData = Join-Path $TestHome 'data'
    if (Test-Path -LiteralPath $TestData) { throw 'Data already exists. Preserve it and stop.' }
    New-Item -ItemType Directory -Path $TestHome -Force -ErrorAction Stop | Out-Null
    & $MySqlD --no-defaults --initialize --console "--basedir=$MySqlBase" "--datadir=$TestData"
    if ($LASTEXITCODE -ne 0) { throw 'Initialization failed. Preserve the directory and inspect the error.' }
}
```

**Success** — The console reports a temporary password for `root@localhost` and returns to PowerShell. Save that password privately. [MySQL data directory initialization](https://dev.mysql.com/doc/refman/8.4/en/data-directory-initialization.html).

### 5. Start the test MySQL server

**Terminal A · PowerShell**

```powershell
. {
    if (Get-NetTCPConnection -State Listen -ErrorAction Stop | Where-Object { $_.LocalPort -eq 3307 }) {
        throw 'Port 3307 already has a listener. Identify it before starting another process.'
    }
    if (-not (Test-Path -LiteralPath (Join-Path $TestData 'mysql') -PathType Container)) {
        throw 'Initialized test data is missing. Stop here.'
    }
    & $MySqlD --no-defaults --console "--basedir=$MySqlBase" "--datadir=$TestData" --bind-address=127.0.0.1 --port=3307 --mysqlx=OFF
}
```

**Success** — `ready for connections` on 3307. Leave Terminal A open.

### 6. Change the temporary root password

**Terminal B · PowerShell**

```powershell
. {
    if (-not (Test-NetConnection 127.0.0.1 -Port 3307 -InformationLevel Quiet)) {
        throw 'MySQL did not accept a TCP connection on 3307.'
    }
    $Info = Get-CimInstance Win32_Service -Filter "Name='MySQL80'" -ErrorAction Stop
    if (-not $Info -or $Info.PathName -notmatch '^\s*"?([^"]*?\\mysqld\.exe)(?:"|\s|$)') {
        throw 'Could not find the MySQL80 executable.'
    }
    $MySql = Join-Path (Split-Path -Parent $Matches[1]) 'mysql.exe'
    if (-not (Test-Path -LiteralPath $MySql -PathType Leaf)) { throw 'MySQL client executable is missing.' }
    & $MySql --no-defaults --protocol=TCP --host=127.0.0.1 --port=3307 --user=root --password --connect-expired-password '--histignore=*'
}
```

**Success** — At `Enter password:`, use the temporary password from Terminal A. You should reach `mysql>`. Stop if sign-in fails.

Replace the placeholder privately. For the SQL passwords in this guide, choose long, unique values without single quotes or backslashes.

**Terminal B · mysql>**

```sql
ALTER USER 'root'@'localhost' IDENTIFIED BY 'REPLACE_WITH_NEW_TEST_ROOT_PASSWORD';
SELECT @@port, @@datadir, @@partial_revokes;
```

**Success** — `Query OK`, port `3307`, the `Brewdar-MySQL-3307\data` directory under `LOCALAPPDATA`, and `0` for `partial_revokes`. Stop if any value differs.

### 7. Create the test schema and app user

Replace the placeholder with a password different from the test root password. Execute one statement at a time and stop on any SQL error.

**Terminal B · mysql>**

```sql
CREATE DATABASE brewdar_local_5057
    CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE USER 'brewdar_local'@'127.0.0.1'
    IDENTIFIED BY 'REPLACE_WITH_TEST_APP_PASSWORD';
GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, DROP, INDEX, REFERENCES
    ON `brewdar\_local\_5057`.* TO 'brewdar_local'@'127.0.0.1';
SHOW GRANTS FOR 'brewdar_local'@'127.0.0.1';
EXIT;
```

**Success** — `Query OK` for database creation, user creation and the grant. The grants apply only to the new schema. `EXIT;` returns you to PowerShell.

### 8. Configure the Flask session

**Terminal B · PowerShell**

```powershell
. {
    $Password = Read-Host 'Brewdar app database password' -AsSecureString
    if ($Password.Length -eq 0) { throw 'Enter the app database password.' }
    try {
        $Encoded = [Uri]::EscapeDataString([System.Net.NetworkCredential]::new('', $Password).Password)
        $env:DATABASE_URL = (
            'mysql+mysqlconnector://brewdar_local:{0}@127.0.0.1:3307/brewdar_local_5057' -f $Encoded
        )
    } finally {
        Remove-Variable Password, Encoded -ErrorAction SilentlyContinue
    }
    $env:FLASK_ENV = 'development'
    $env:FLASK_DEBUG = '0'
    $env:BREWDAR_ORIGIN = 'http://127.0.0.1:5057'
    $env:BREWDAR_COOKIE_NAME = 'brewdar_test_5057'
    $env:SECRET_KEY = & $Py -c "import secrets; print(secrets.token_urlsafe(48))"
    if ($LASTEXITCODE -ne 0 -or -not $env:SECRET_KEY) { throw 'Could not create the local session key.' }
}
```

**Success** — You return to PowerShell without seeing the password, URL or session key. These settings belong to Terminal B and its child processes.

### 9. Check the target, then migrate

This block checks the **actual Flask connection settings and live MySQL database** before calling Alembic. Do not run the migration separately if this check fails.

**Terminal B · PowerShell**

```powershell
. {
    function Confirm-BrewdarTarget {
        if (-not $env:DATABASE_URL) { throw 'Set the session database URL first.' }
        & $Py -B -c @'
from os import environ
from pathlib import Path
from sqlalchemy import text
from app import app, db

with app.app_context():
    u = db.engine.url
    expected = ('mysql+mysqlconnector', '127.0.0.1', 3307, 'brewdar_local_5057', 'brewdar_local')
    if (u.drivername, u.host, u.port, u.database, u.username) != expected:
        raise SystemExit('Wrong Flask database configuration.')
    with db.engine.connect() as conn:
        schema, port, user, folder = conn.execute(
            text('SELECT DATABASE(), @@port, CURRENT_USER(), @@datadir')
        ).one()
    data = Path(environ['LOCALAPPDATA']) / 'Brewdar-MySQL-3307' / 'data'
    if (schema, port, user) != ('brewdar_local_5057', 3307, 'brewdar_local@127.0.0.1'):
        raise SystemExit('Wrong live database or account.')
    if Path(folder).resolve() != data.resolve():
        raise SystemExit('Wrong MySQL data directory.')
    print('Verified isolated Brewdar database on 3307.')
'@
        if ($LASTEXITCODE -ne 0) { throw 'Database check failed. Stop here.' }
    }
    Confirm-BrewdarTarget
    & $Py -m flask --app app db upgrade
    if ($LASTEXITCODE -ne 0) { throw 'Migration failed. Stop before seeding.' }
    $Revision = & $Py -m flask --app app db current
    $RevisionExit = $LASTEXITCODE
    $Revision
    if ($RevisionExit -ne 0 -or ($Revision -join ' ') -notmatch '0015_dining \(head\)') {
        throw 'Expected 0015_dining (head). Stop before seeding.'
    }
}
```

**Success** — First `Verified isolated Brewdar database on 3307.` and then `0015_dining (head)`. Stop on any error.

### 10. Seed the cafe directory

**Terminal B · PowerShell**

```powershell
& $Py -m flask --app app import-verified-cafes
if ($LASTEXITCODE -ne 0) { throw 'Cafe seed failed.' }
```

**Success** — On the fresh database, expect `Imported 19 café(s); skipped 0 row(s).` Stop and inspect an unexpected result before continuing.

### 11. Start Flask

**Terminal B · PowerShell**

```powershell
. {
    if (Get-NetTCPConnection -State Listen -ErrorAction Stop | Where-Object { $_.LocalPort -eq 5057 }) {
        throw 'Port 5057 already has a listener. Identify it before starting another process.'
    }
    & $Py -m flask --app app run --host 127.0.0.1 --port 5057 --no-reload
}
```

**Success** — Flask reports port 5057 and the [cafe directory](http://127.0.0.1:5057/cafes) shows 19 cafes. For future sessions use the two restart blocks at the top.

## 5. Admin and partner

Optional. Use separate browser profiles for the admin and partner, or sign out before switching roles.

1. Stop your Flask process in Terminal B with **Ctrl+C**, leaving MySQL running. Use the same terminal to create an admin. Choose a synthetic address such as `admin@brewdar.test` and a private password of at least 12 characters.

   **Terminal B · PowerShell**

   ```powershell
   . {
       Confirm-BrewdarTarget
       & $Py -m flask --app app create-admin
   }
   ```

   **Success** — `Administrator account created.` Start Flask again using the Terminal B restart block, then open [admin sign-in](http://127.0.0.1:5057/admin/login).

2. In the partner profile, use [Partner signup](http://127.0.0.1:5057/register?role=owner), then submit a claim on a test cafe or a fictional listing from [owner onboarding](http://127.0.0.1:5057/owner/onboarding). Use synthetic evidence. The request initially shows as pending.
3. In the admin profile, review and approve it under [Claims](http://127.0.0.1:5057/admin/claims). The partner can then open [Booking settings](http://127.0.0.1:5057/owner/booking-settings) and set daily hours, tables and closures.

## 6. Troubleshooting

| What you see | What to check |
| --- | --- |
| `mysql` is unrecognized | The steps use the executable next to `mysqld.exe`. Confirm the exact service name is `MySQL80` here. If the service lookup is denied, reopen that window as Administrator for the lookup. |
| Connection fails or port is busy | Check Terminal A and the listener list. `Test-NetConnection` returning `False` means the TCP connection failed. It does not establish that the port is free. |
| `Access denied ... (using password: NO)` | Use the MySQL command with `--password` and enter the credential for the new instance. Password input is hidden. |
| `.venv` is missing or you are in `C:\Users\ASUS` | Return to `C:\BREWDAR` and check the path to `.venv\Scripts\python.exe`. The guide calls this executable directly, so activation is optional. |
| Wrong database or revision | Stop before migration or seed. Run the target check and verify port 3307, database name, app user and data directory. A fresh setup must reach `0015_dining (head)` before seeding. |

### Stop safely

Press **Ctrl+C in Terminal B** to stop only your Flask process. You can leave MySQL running. To stop your test MySQL as well, open its MySQL client using the **new test root password** and verify the target first.

**Terminal B · PowerShell**

```powershell
. {
    $Info = Get-CimInstance Win32_Service -Filter "Name='MySQL80'" -ErrorAction Stop
    if (-not $Info -or $Info.PathName -notmatch '^\s*"?([^"]*?\\mysqld\.exe)(?:"|\s|$)') {
        throw 'Could not find the MySQL80 executable.'
    }
    $MySql = Join-Path (Split-Path -Parent $Matches[1]) 'mysql.exe'
    if (-not (Test-Path -LiteralPath $MySql -PathType Leaf)) { throw 'MySQL client executable is missing.' }
    & $MySql --no-defaults --protocol=TCP --host=127.0.0.1 --port=3307 --user=root --password
}
```

**Success** — The prompt is `mysql>`. If you are unsure which instance you connected to, stop.

**Terminal B · mysql>**

```sql
SELECT @@port, @@datadir;
```

**Success** — Port `3307` and the `Brewdar-MySQL-3307\data` directory under your `LOCALAPPDATA`. Proceed only if both match.

**Terminal B · mysql>**

```sql
SHUTDOWN;
EXIT;
```

**Success** — Terminal A reports shutdown and returns to PowerShell.

### Other setups and sharing

- On another PC, check the service's exact **Name** if it differs from `MySQL80`. If the older Python launcher cannot find Python but `python --version` reports 3.11, use `python -m venv .venv` when creating the environment.
- The terminal's `DATABASE_URL` overrides the Flask `MYSQL_*` settings, including those from an existing `.env`. This guide leaves `.env` intact. Keep using the Flask CLI here. `init_db.py` refuses to run with a nonempty `DATABASE_URL`.
- The schema-scoped grant above supports migrations. Ordinary app use needs `SELECT`, `INSERT`, `UPDATE` and `DELETE`. Preserve existing database directories and keep real passwords, connection URLs, `.env`, and database files private.

### Verification

**Observed for this rewrite** — Checked the checkout tree, the local Python and MySQL versions, the `MySQL80` executable path, CLI help and migration head, and the document preview. **Previously rehearsed on disposable MySQL** — Migration through 0015, 19-cafe seed, local admin creation, and an existing-cafe partner claim and approval. **Source-checked here** — Restart and initialization on 3307 and 5057, plus the fictional new-listing path. No setup command was run against either live database.
