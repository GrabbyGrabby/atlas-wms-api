#!/usr/bin/env bash
set -o errexit

pip install -r requirements.txt
python manage.py collectstatic --no-input
python manage.py migrate --no-input
if [[ -n "${EVAL_ADMIN_PASSWORD:-}" && -n "${EVAL_AUDITOR_PASSWORD:-}" && -n "${EVAL_TECHNICIAN_PASSWORD:-}" ]]; then
  python manage.py seed_demo
fi
