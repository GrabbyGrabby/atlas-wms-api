# Atlas WMS — Backend API (Django REST Framework)

Django REST Framework backend for the 5×5 automated shuttle Warehouse Management System.

## Supported Runtime

- **Python**: `3.12` (verified with `3.12.10`)
- **Framework**: Django `5.1` + Django REST Framework `3.17` + SimpleJWT `5.5`

## Local Setup & Execution

```bash
python -m venv .venv
# Linux / macOS:
source .venv/bin/activate
# Windows PowerShell:
.\.venv\Scripts\Activate.ps1

pip install -r requirements.txt
python manage.py migrate --noinput
```

### Seeding Demo Accounts & Sample History

Set the six evaluation credential environment variables before running `seed_demo`:

```bash
export EVAL_ADMIN_USERNAME="demo_admin"
export EVAL_ADMIN_PASSWORD="<disposable-admin-password>"
export EVAL_AUDITOR_USERNAME="demo_auditor"
export EVAL_AUDITOR_PASSWORD="<disposable-auditor-password>"
export EVAL_TECHNICIAN_USERNAME="demo_technician"
export EVAL_TECHNICIAN_PASSWORD="<disposable-technician-password>"

python manage.py seed_demo
```

Running `seed_demo` repeatedly is idempotent: it updates the demo accounts cleanly without duplicating rows or overwriting existing non-demo users and live pallet state. A destructive reset requires explicit confirmation via `ALLOW_DEMO_RESET=1 python manage.py seed_demo --reset-demo`.

### Starting the API Server

```bash
python manage.py runserver 127.0.0.1:8000 --noreload
```

Health check (unauthenticated): `GET http://127.0.0.1:8000/health/`

## Environment Variables

| Variable | Purpose | Default / Local Behavior |
| --- | --- | --- |
| `SQLITE_PATH` | SQLite file path for local evaluation | Defaults to `./db.sqlite3` if unset |
| `DATABASE_URL` | Hosted PostgreSQL connection URL | Used when `SQLITE_PATH` is unset |
| `DJANGO_SECRET_KEY` | Django signing & JWT key | Required when `DJANGO_DEBUG=False` |
| `DJANGO_DEBUG` | Debug mode (`True`/`False`) | `True` |
| `DJANGO_ALLOWED_HOSTS` | Comma-separated hostnames | `127.0.0.1,localhost` |
| `CORS_ALLOWED_ORIGINS` | Allowed frontend origins | `http://127.0.0.1:5173,http://localhost:5173` |
| `CSRF_TRUSTED_ORIGINS` | Trusted origins for CSRF | Mirrors `CORS_ALLOWED_ORIGINS` |
| `EVAL_*_USERNAME` / `EVAL_*_PASSWORD` | Demo user credentials read by `seed_demo` | Required by `seed_demo` |

## Local vs. Hosted Operation Differences

- **Database**: Local evaluation uses SQLite via `SQLITE_PATH` (with `WAL` journal mode and a 20s busy timeout enabled on connection creation, plus atomic conditional `UPDATE ... WHERE status='FREE'` locking). Hosted deployment uses PostgreSQL via `DATABASE_URL` with true row-level `SELECT ... FOR UPDATE` locks.
- **Static & WSGI**: Local runs `runserver --noreload`; hosted runs `gunicorn` behind HTTPS with `WhiteNoise`.

## Verification

```bash
python manage.py test warehouse --verbosity=2
```
