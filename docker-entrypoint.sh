#!/bin/sh
set -e

# Run Alembic migrations once before launching multi-worker Uvicorn so worker
# processes never race on schema changes.
python -m app.db.migrate
export SKIP_STARTUP_MIGRATIONS=true

exec "$@"
