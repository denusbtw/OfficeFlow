#!/usr/bin/env bash
# OfficeFlow PostgreSQL restore & verification script.
#
# 1. Verifies every artifact listed in manifest.json (SHA-256) before touching anything.
# 2. Restores each database into a temporary one, keeping object owners and grants.
# 3. Verifies the temporary databases, including access as the service role.
# 4. Only then swaps them in. A failure before step 4 changes nothing.
#
# Stop the application services first (they reconnect after a restart):
#   docker compose stop platform-api outbox-worker ai-agent n8n
#
# Usage:
#   ./scripts/restore.sh <BACKUP_DIR> [--clean]
#   --clean is required to replace a database that already contains tables.
# The roles officeflow_ai / n8n must exist (created by infrastructure/compose/postgres-init
# on a fresh volume).
# Environment overrides:
#   PG_CONTAINER   Docker container running PostgreSQL (default: auto-detect compose postgres)
#   PG_USER        PostgreSQL superuser (default: officeflow, or POSTGRES_USER from env)
#   BACKUP_KEY_FILE  File with the passphrase of an encrypted backup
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

die() { echo "[restore] ERROR: $*" >&2; exit 1; }

MANIFEST="${BACKUP_DIR}/manifest.json"
[[ -f "${MANIFEST}" ]] || die "manifest.json not found in ${BACKUP_DIR}"

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PG_USER="${PG_USER:-${POSTGRES_USER:-officeflow}}"
PG_CONTAINER="${PG_CONTAINER:-}"
DB_SUFFIX="${DB_SUFFIX:-}"
COMPOSE_FILE="${COMPOSE_FILE:-${REPO_ROOT}/infrastructure/compose/docker-compose.yml}"
[[ "${DB_SUFFIX}" =~ ^[A-Za-z0-9_]*$ ]] || die "DB_SUFFIX may only contain letters, digits and _"
[[ "${PG_USER}" =~ ^[A-Za-z0-9_]+$ ]] || die "unsupported PG_USER"

if [[ -z "${PG_CONTAINER}" && -z "${PGHOST:-}" ]]; then
  if command -v docker >/dev/null 2>&1; then
    PG_CONTAINER="$(docker compose -f "${COMPOSE_FILE}" ps -q postgres 2>/dev/null || true)"
  fi
fi

sha256_file() {
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum < "$1" | awk '{print $1}'
  elif command -v shasum >/dev/null 2>&1; then
    shasum -a 256 < "$1" | awk '{print $1}'
  else
    openssl dgst -sha256 < "$1" | awk '{print $NF}'
  fi
}

run_psql() {
  local db="$1"
  shift
  if [[ -n "${PG_CONTAINER}" ]]; then
    docker exec -e PGOPTIONS="-c client_min_messages=warning" "${PG_CONTAINER}" psql -v ON_ERROR_STOP=1 -q -U "${PG_USER}" -d "${db}" -At "$@" | tr -d '\r'
  else
    psql -v ON_ERROR_STOP=1 -q -U "${PG_USER}" -d "${db}" -At "$@" | tr -d '\r'
  fi
}

run_pg_restore() {
  local db="$1" dump_file="$2"
  if [[ -n "${PG_CONTAINER}" ]]; then
    read_dump "${dump_file}" | docker exec -i "${PG_CONTAINER}" pg_restore -U "${PG_USER}" -d "${db}" --exit-on-error --single-transaction
  else
    read_dump "${dump_file}" | pg_restore -U "${PG_USER}" -d "${db}" --exit-on-error --single-transaction
  fi
}

BACKUP_KEY_FILE="${BACKUP_KEY_FILE:-}"
read_dump() {
  case "$1" in
    *.gpg) gpg --batch --quiet --no-symkey-cache --pinentry-mode loopback --passphrase-file "${BACKUP_KEY_FILE}" --decrypt "$1" ;;
    *) cat "$1" ;;
  esac
}

# ------------------------------------------------------------ 1. verify artifacts
# The manifest is read without Python so the script runs on a bare database host.
flat="$(tr -d '\r\n' < "${MANIFEST}")"
DATABASES="$(printf '%s' "${flat}" | sed -n 's/.*"databases"[[:space:]]*:[[:space:]]*\[\([^]]*\)\].*/\1/p' | grep -o '"[^"]*"' | tr -d '"' || true)"
[[ -n "${DATABASES}" ]] || die "no databases listed in manifest.json"

echo "[restore] Validating SHA-256 checksums from ${MANIFEST}..."
verified=" "
while IFS= read -r entry; do
  fname="$(printf '%s' "${entry}" | sed -n 's/.*"file"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p')"
  expected="$(printf '%s' "${entry}" | sed -n 's/.*"sha256"[[:space:]]*:[[:space:]]*"\([0-9a-fA-F]*\)".*/\1/p' | tr 'A-F' 'a-f')"
  [[ "${fname}" =~ ^[A-Za-z0-9_][A-Za-z0-9._-]*$ ]] || die "unsafe artifact name in manifest: '${fname}'"
  [[ ${#expected} -eq 64 ]] || die "no SHA-256 for '${fname}' in manifest"
  [[ -f "${BACKUP_DIR}/${fname}" ]] || die "missing artifact '${fname}'"
  actual="$(sha256_file "${BACKUP_DIR}/${fname}")"
  [[ "${actual}" == "${expected}" ]] || die "checksum mismatch for '${fname}' (expected ${expected}, got ${actual})"
  echo "[restore] OK checksum: ${fname} (${actual:0:12}...)"
  verified+="${fname} "
done < <(printf '%s\n' "${flat}" | grep -o '{[^{}]*"file"[^{}]*}')

owner_of() {
  case "$1" in
    officeflow) echo "${PG_USER}" ;;
    officeflow_ai) echo "officeflow_ai" ;;
    officeflow_n8n) echo "n8n" ;;
    *) return 1 ;;
  esac
}

dump_of() {
  local name
  for name in "$1.dump" "$1.dump.gpg"; do
    if [[ "${verified}" == *" ${name} "* ]]; then echo "${name}"; return; fi
  done
  return 1
}

# Everything that can be refused is refused before the first change.
for db in ${DATABASES}; do
  owner="$(owner_of "${db}")" || die "unknown database in manifest: '${db}'"
  dump="$(dump_of "${db}")" || die "the dump of ${db} has no verified checksum"
  if [[ "${dump}" == *.gpg ]]; then
    [[ -s "${BACKUP_KEY_FILE}" ]] || die "the backup is encrypted; set BACKUP_KEY_FILE"
    command -v gpg >/dev/null 2>&1 || die "an encrypted backup needs gpg"
    read_dump "${BACKUP_DIR}/${dump}" >/dev/null 2>&1 || die "BACKUP_KEY_FILE does not open ${dump}"
  fi
  role="$(run_psql postgres -c "SELECT 1 FROM pg_roles WHERE rolname = '${owner}';")"
  [[ "${role}" == "1" ]] || die "role '${owner}' does not exist; create it first (infrastructure/compose/postgres-init)"
  target="${db}${DB_SUFFIX}"
  if [[ "$(run_psql postgres -c "SELECT 1 FROM pg_database WHERE datname = '${target}';")" == "1" ]]; then
    tables="$(run_psql "${target}" -c "SELECT count(*) FROM pg_tables WHERE schemaname NOT IN ('pg_catalog','information_schema');")"
    if [[ "${tables}" != "0" && "${CLEAN_RESTORE}" != "true" ]]; then
      die "database '${target}' is not empty; pass --clean to replace it"
    fi
  fi
done

# ------------------------------------------------------------ 2. restore aside
cleanup() {
  for db in ${DATABASES}; do
    run_psql postgres -c "DROP DATABASE IF EXISTS \"${db}${DB_SUFFIX}__restoring\" WITH (FORCE);" >/dev/null 2>&1 || true
  done
}
trap cleanup EXIT

for db in ${DATABASES}; do
  owner="$(owner_of "${db}")"
  tmp="${db}${DB_SUFFIX}__restoring"
  dump="$(dump_of "${db}")"
  echo "[restore] Restoring ${dump} into '${tmp}' (owner ${owner})..."
  run_psql postgres -c "DROP DATABASE IF EXISTS \"${tmp}\" WITH (FORCE);" >/dev/null
  run_psql postgres -c "CREATE DATABASE \"${tmp}\" OWNER \"${owner}\";" >/dev/null
  if [[ "${db}" == "officeflow_ai" ]]; then
    # Not a trusted extension: only the superuser can create it.
    run_psql "${tmp}" -c "CREATE EXTENSION IF NOT EXISTS vector;" >/dev/null
  fi
  if [[ "${db}" == "officeflow" ]]; then
    # Roles belong to the cluster and are not in the dump, but its row-level security
    # policies name this one (migration 0017). A new server does not have it yet.
    run_psql postgres -c "DO \$\$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'officeflow_tenant') THEN CREATE ROLE officeflow_tenant NOLOGIN; END IF; END \$\$; GRANT officeflow_tenant TO \"${owner}\";" >/dev/null
  fi
  run_pg_restore "${tmp}" "${BACKUP_DIR}/${dump}"
done

# ------------------------------------------------------------ 3. verify
echo "[restore] Verifying restored databases..."
for db in ${DATABASES}; do
  owner="$(owner_of "${db}")"
  tmp="${db}${DB_SUFFIX}__restoring"
  case "${db}" in
    officeflow) tables="core.organizations identity.users events.events booking.bookings finance.expense_requests" ;;
    officeflow_ai) tables="knowledge.documents knowledge.document_versions knowledge.chunks ai.conversations" ;;
    *) tables="" ;;
  esac
  if [[ -n "${tables}" ]]; then
    echo "[verify] ${db} alembic_version: $(run_psql "${tmp}" -c "SELECT version_num FROM alembic_version;")"
  fi
  # Read as the service role, not as the superuser: ownership must have survived.
  for tbl in ${tables}; do
    cnt="$(run_psql "${tmp}" -c "SET ROLE \"${owner}\"; SELECT count(*) FROM ${tbl};")"
    echo "[verify] ${db} ${tbl}: ${cnt} row(s) (read as ${owner})"
  done
  foreign="$(run_psql "${tmp}" -c "SELECT count(*) FROM pg_tables WHERE schemaname NOT IN ('pg_catalog','information_schema') AND tableowner <> '${owner}';")"
  [[ "${foreign}" == "0" ]] || die "${db}: ${foreign} table(s) are not owned by ${owner}"
done

# ------------------------------------------------------------ 4. swap in
for db in ${DATABASES}; do
  target="${db}${DB_SUFFIX}"
  run_psql postgres -c "DROP DATABASE IF EXISTS \"${target}\" WITH (FORCE);" >/dev/null
  run_psql postgres -c "ALTER DATABASE \"${target}__restoring\" RENAME TO \"${target}\";" >/dev/null
  if [[ "${db}" == "officeflow" ]]; then
    # Database-level grants are not part of a dump. Other services must not connect here.
    run_psql postgres -c "REVOKE ALL ON DATABASE \"${target}\" FROM PUBLIC;" >/dev/null
  fi
  echo "[restore] '${target}' is in place."
done

echo "[restore] Restore and post-restore verification completed successfully."
