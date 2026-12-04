#!/usr/bin/env bash
set -o errexit  # Exit on error
python -m pip install --upgrade pip
pip install -r requirements.txt

python manage.py collectstatic --no-input
python manage.py migrate
# Table behind the assistant's rate limit and token budget. Idempotent.
python manage.py createcachetable

# Start Gunicorn. gthread workers keep a streaming assistant reply from
# holding a whole worker while other requests wait.
exec gunicorn base.wsgi:application --bind 0.0.0.0:8000 \
  --workers 3 --threads 4 --timeout 120