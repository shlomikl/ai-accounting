#!/bin/sh
set -e
alembic upgrade head
exec uvicorn app.main:app \
  --host 0.0.0.0 \
  --port 8443 \
  --workers "${UVICORN_WORKERS:-1}" \
  --ssl-certfile /certs/accounting-api.crt \
  --ssl-keyfile /certs/accounting-api.key
