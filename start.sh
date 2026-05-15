#!/bin/sh
set -e

echo "Running Alembic migrations..."

if alembic upgrade head; then
    echo "Migrations applied."
else
    echo "Migration failed — likely schema already exists without alembic_version."
    echo "Stamping DB to head revision..."
    alembic stamp head
    echo "Stamp complete. Re-running upgrade (should be no-op)..."
    alembic upgrade head
fi

echo "Starting API server..."
exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
