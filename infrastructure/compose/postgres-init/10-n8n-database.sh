#!/bin/sh
# Separate logical database and role for n8n (spec: n8n never gets credentials
# for the OfficeFlow business database). Runs only on a fresh postgres volume.
set -eu
if [ -z "${N8N_DB_PASSWORD:-}" ]; then
  echo "N8N_DB_PASSWORD not set: skipping n8n database" >&2
  exit 0
fi
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres \
  -v pw="$N8N_DB_PASSWORD" <<'SQL'
CREATE ROLE n8n LOGIN PASSWORD :'pw';
CREATE DATABASE officeflow_n8n OWNER n8n;
REVOKE ALL ON DATABASE officeflow FROM PUBLIC;
SQL
