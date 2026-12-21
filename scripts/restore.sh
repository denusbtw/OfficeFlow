#!/usr/bin/env bash
# OfficeFlow PostgreSQL restore & verification script.
# Validates SHA-256 checksums from manifest.json, ensures pgvector is enabled on
# officeflow_ai, restores databases via pg_restore, and verifies Alembic revisions
# and key table row counts.
#
# Usage:
#   ./scripts/restore.sh <BACKUP_DIR> [--clean]
# Environment overrides:
#   PG_CONTAINER   Docker container running PostgreSQL (default: auto-detect compose postgres)
#   PG_USER        PostgreSQL superuser (default: officeflow, or POSTGRES_USER from env)
#   DB_SUFFIX      Optional suffix appended to target DB names (e.g. _restored) for safe drills

set -euo pipefail

if [[ $# -lt 1 ]]; then
  echo "Usage: $0 <BACKUP_DIR> [--clean]" >&2
  exit 2
fi

BACKUP_DIR="$1"
shift
CLEAN_RESTORE=false
for arg in "$@"; do
  case "${arg}" in
    --clean) CLEAN_RESTORE=true ;;
    *) echo "Unknown option: ${arg}" >&2; exit 2 ;;
  esac
done

MANIFEST="${BACKUP_DIR}/manifest.json"
if [[ ! -f "${MANIFEST}" ]]; then
  echo "[restore] ERROR: manifest.json not found in ${BACKUP_DIR}" >&2
  exit 1
fi

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PG_USER="${PG_USER:-${POSTGRES_USER:-officeflow}}"
PG_CONTAINER="${PG_CONTAINER:-}"
DB_SUFFIX="${DB_SUFFIX:-}"
COMPOSE_FILE="${COMPOSE_FILE:-${REPO_ROOT}/infrastructure/compose/docker-compose.yml}"

if [[ -z "${PG_CONTAINER}" && -z "${PGHOST:-}" ]]; then
  if command -v docker >/dev/null 2>&1; then
    PG_CONTAINER="$(docker compose -f "${COMPOSE_FILE}" ps -q postgres 2>/dev/null || true)"
  fi
fi

sha256_file() {
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$1" | awk '{print $1}'
  elif command -v shasum >/dev/null 2>&1; then
    shasum -a 256 "$1" | awk '{print $1}'
  else
    openssl dgst -sha256 "$1" | awk '{print $NF}'
  fi
}

run_psql() {
  local db="$1"
  shift
  if [[ -n "${PG_CONTAINER}" ]]; then
    docker exec -i "${PG_CONTAINER}" psql -v ON_ERROR_STOP=1 -U "${PG_USER}" -d "${db}" -At "$@"
  else
    psql -v ON_ERROR_STOP=1 -U "${PG_USER}" -d "${db}" -At "$@"
  fi
}

run_pg_restore() {
  local db="$1"
  local dump_file="$2"
  if [[ -n "${PG_CONTAINER}" ]]; then
    docker exec -i "${PG_CONTAINER}" pg_restore -U "${PG_USER}" -d "${db}" --no-owner --no-acl --exit-on-error < "${dump_file}"
  else
    pg_restore -U "${PG_USER}" -d "${db}" --no-owner --no-acl --exit-on-error "${dump_file}"
  fi
}

echo "[restore] Validating SHA-256 checksums from ${MANIFEST}..."
while IFS=$'\t' read -r fname expected; do
  [[ -z "${fname}" ]] && continue
  fpath="${BACKUP_DIR}/${fname}"
  if [[ ! -f "${fpath}" ]]; then
    echo "[restore] ERROR: missing artifact '${fname}'" >&2
    exit 1
  fi
  actual="$(sha256_file "${fpath}")"
  if [[ "${actual}" != "${expected}" ]]; then
    echo "[restore] ERROR: checksum mismatch for '${fname}' (expected ${expected}, got ${actual})" >&2
    exit 1
  fi
  echo "[restore] OK checksum: ${fname} (${actual:0:12}...)"
done < <(
  python3 -c '
import json, sys
data = json.load(open(sys.argv[1], encoding="utf-8"))
for a in data.get("artifacts", []):
    print(f"{a[\"file\"]}\t{a[\"sha256\"]}")
' "${MANIFEST}"
)

DATABASES="$(
  python3 -c '
import json, sys
data = json.load(open(sys.argv[1], encoding="utf-8"))
for db in data.get("databases", []):
    print(db)
' "${MANIFEST}"
)"

for src_db in ${DATABASES}; do
  target_db="${src_db}${DB_SUFFIX}"
  dump_file="${BACKUP_DIR}/${src_db}.dump"
  echo "[restore] Preparing database '${target_db}' (from ${src_db}.dump)..."

  exists="$(run_psql postgres -c "SELECT 1 FROM pg_database WHERE datname = '${target_db}';" || true)"
  if [[ "${CLEAN_RESTORE}" == "true" && "${exists}" == "1" ]]; then
    echo "[restore] Dropping existing database '${target_db}' (--clean)..."
    run_psql postgres -c "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '${target_db}' AND pid <> pg_backend_pid();" >/dev/null
    run_psql postgres -c "DROP DATABASE \"${target_db}\";" >/dev/null
    exists=""
  fi
  if [[ "${exists}" != "1" ]]; then
    run_psql postgres -c "CREATE DATABASE \"${target_db}\";" >/dev/null
  fi

  if [[ "${src_db}" == "officeflow_ai" ]]; then
    echo "[restore] Ensuring pgvector extension on '${target_db}'..."
    run_psql "${target_db}" -c "CREATE EXTENSION IF NOT EXISTS vector;" >/dev/null
  fi

  echo "[restore] Restoring '${target_db}'..."
  run_pg_restore "${target_db}" "${dump_file}"
done

echo "[restore] Running post-restore verification..."
for src_db in ${DATABASES}; do
  target_db="${src_db}${DB_SUFFIX}"
  if [[ "${src_db}" == "officeflow" ]]; then
    rev="$(run_psql "${target_db}" -c "SELECT version_num FROM alembic_version;" 2>/dev/null || echo "N/A")"
    echo "[verify] ${target_db} alembic_version: ${rev}"
    for tbl in core.organizations identity.users events.events booking.bookings finance.expense_requests; do
      cnt="$(run_psql "${target_db}" -c "SELECT count(*) FROM ${tbl};" 2>/dev/null || echo "ERR")"
      echo "[verify] ${target_db} ${tbl}: ${cnt} row(s)"
    done
  elif [[ "${src_db}" == "officeflow_ai" ]]; then
    rev="$(run_psql "${target_db}" -c "SELECT version_num FROM alembic_version;" 2>/dev/null || echo "N/A")"
    ext="$(run_psql "${target_db}" -c "SELECT extversion FROM pg_extension WHERE extname = 'vector';" 2>/dev/null || echo "MISSING")"
    echo "[verify] ${target_db} alembic_version: ${rev} (pgvector: ${ext})"
    for tbl in knowledge.documents knowledge.document_versions knowledge.chunks ai.conversations; do
      cnt="$(run_psql "${target_db}" -c "SELECT count(*) FROM ${tbl};" 2>/dev/null || echo "ERR")"
      echo "[verify] ${target_db} ${tbl}: ${cnt} row(s)"
    done
  elif [[ "${src_db}" == "officeflow_n8n" ]]; then
    cnt="$(run_psql "${target_db}" -c "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public';" 2>/dev/null || echo "ERR")"
    echo "[verify] ${target_db} public tables: ${cnt}"
  fi
done

echo "[restore] Restore and post-restore verification completed successfully."
