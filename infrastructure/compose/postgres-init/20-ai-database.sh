#!/bin/sh
# Separate database and role for the AI service (ADR-0017). It holds documents,
# embeddings, conversations and agent checkpoints, and never gets credentials for
# the OfficeFlow business database. Runs only on a fresh postgres volume; on an
# existing volume run the same statements once by hand.
set -eu
if [ -z "${AI_DB_PASSWORD:-}" ]; then
  echo "AI_DB_PASSWORD not set: skipping AI database" >&2
  exit 0
fi
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres \
  -v pw="$AI_DB_PASSWORD" <<'SQL'
CREATE ROLE officeflow_ai LOGIN PASSWORD :'pw';
CREATE DATABASE officeflow_ai OWNER officeflow_ai;
REVOKE ALL ON DATABASE officeflow FROM PUBLIC;
SQL
# pgvector is not a trusted extension: create it as the superuser.
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname officeflow_ai \
  -c "CREATE EXTENSION IF NOT EXISTS vector"
