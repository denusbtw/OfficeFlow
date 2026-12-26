#!/usr/bin/env bash
# OfficeFlow PostgreSQL + configuration manifest backup script.
# Dumps officeflow, officeflow_ai, and (when present) officeflow_n8n in PostgreSQL
# custom format (-Fc), archives non-secret config manifests, and writes a SHA-256
# manifest.json. Never copies .env or plaintext secrets into the backup archive.
#
# Usage:
#   ./scripts/backup.sh [BACKUP_ROOT]
# Environment overrides:
#   PG_CONTAINER   Docker container running PostgreSQL (default: auto-detect compose postgres or officeflow-postgres-1)
#   PG_USER        PostgreSQL superuser (default: officeflow, or POSTGRES_USER from env)
#   PGHOST/PGPORT  When PG_CONTAINER is empty and pg_dump is installed locally, connect directly.
#   BACKUP_KEY_FILE  File with a passphrase. The dumps are then encrypted (gpg, AES-256) before
#                  they reach the disk. Keep a copy of it elsewhere: without it there is no restore.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKUP_ROOT="${1:-${REPO_ROOT}/backups}"
TIMESTAMP="$(date -u +"%Y%m%dT%H%M%SZ")"
OUT_DIR="${BACKUP_ROOT}/officeflow-backup-${TIMESTAMP}"
PG_USER="${PG_USER:-${POSTGRES_USER:-officeflow}}"
PG_CONTAINER="${PG_CONTAINER:-}"
COMPOSE_FILE="${COMPOSE_FILE:-${REPO_ROOT}/infrastructure/compose/docker-compose.yml}"

mkdir -p "${OUT_DIR}"
chmod 700 "${OUT_DIR}" || true

# Auto-detect compose postgres container if PG_CONTAINER not explicitly set and no PGHOST given
if [[ -z "${PG_CONTAINER}" && -z "${PGHOST:-}" ]]; then
  if command -v docker >/dev/null 2>&1; then
    PG_CONTAINER="$(docker compose -f "${COMPOSE_FILE}" ps -q postgres 2>/dev/null || true)"
  fi
fi

run_psql() {
  local db="$1"
  shift
  if [[ -n "${PG_CONTAINER}" ]]; then
    docker exec -i "${PG_CONTAINER}" psql -U "${PG_USER}" -d "${db}" -At "$@"
  else
    psql -U "${PG_USER}" -d "${db}" -At "$@"
  fi
}

run_pg_dump() {
  local db="$1"
  if [[ -n "${PG_CONTAINER}" ]]; then
    docker exec "${PG_CONTAINER}" pg_dump -U "${PG_USER}" -Fc -d "${db}"
  else
    pg_dump -U "${PG_USER}" -Fc -d "${db}"
  fi
}

BACKUP_KEY_FILE="${BACKUP_KEY_FILE:-}"
DUMP_SUFFIX=".dump"
protect() { cat; }
if [[ -n "${BACKUP_KEY_FILE}" ]]; then
  [[ -s "${BACKUP_KEY_FILE}" ]] || { echo "[backup] ERROR: BACKUP_KEY_FILE is missing or empty" >&2; exit 1; }
  command -v gpg >/dev/null 2>&1 || { echo "[backup] ERROR: encryption needs gpg" >&2; exit 1; }
  DUMP_SUFFIX=".dump.gpg"
  protect() {
    gpg --batch --quiet --no-symkey-cache --pinentry-mode loopback \
      --passphrase-file "${BACKUP_KEY_FILE}" --cipher-algo AES256 --compress-algo none --symmetric
  }
else
  echo "[backup] WARNING: BACKUP_KEY_FILE is not set; the dumps are not encrypted." >&2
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

echo "[backup] Target directory: ${OUT_DIR}"
PG_VERSION="$(run_psql postgres -c "SHOW server_version;" | tr -d '\r')"
echo "[backup] PostgreSQL server_version: ${PG_VERSION}"

EXISTING_DBS="$(run_psql postgres -c "SELECT datname FROM pg_database WHERE datistemplate = false;" | tr -d '\r')"
DUMPED_DBS=()
ARTIFACTS=()

for db in officeflow officeflow_ai officeflow_n8n; do
  if grep -qx "${db}" <<< "${EXISTING_DBS}"; then
    echo "[backup] Dumping database '${db}' -> ${db}${DUMP_SUFFIX}"
    run_pg_dump "${db}" | protect > "${OUT_DIR}/${db}${DUMP_SUFFIX}"
    DUMPED_DBS+=("${db}")
    ARTIFACTS+=("${db}${DUMP_SUFFIX}")
  else
    if [[ "${db}" == "officeflow_n8n" ]]; then
      echo "[backup] Optional database '${db}' not present; skipping."
    else
      echo "[backup] WARNING: expected database '${db}' not found on server!" >&2
    fi
  fi
done

if [[ ${#DUMPED_DBS[@]} -eq 0 ]]; then
  echo "[backup] ERROR: no OfficeFlow databases were dumped." >&2
  exit 1
fi

# Archive non-secret configuration manifests (explicit allowlist; never includes .env)
CONFIG_ARCHIVE="config-manifests.tar.gz"
CONFIG_ITEMS=()
for rel in ".env.example" "infrastructure/compose/docker-compose.yml" "automation/n8n/workflows"; do
  if [[ -e "${REPO_ROOT}/${rel}" ]]; then
    CONFIG_ITEMS+=("${rel}")
  fi
done

if [[ ${#CONFIG_ITEMS[@]} -gt 0 ]]; then
  echo "[backup] Archiving config manifests -> ${CONFIG_ARCHIVE}"
  # Written through stdout: GNU tar reads "C:/..." after -f as a remote host.
  tar -czf - -C "${REPO_ROOT}" "${CONFIG_ITEMS[@]}" > "${OUT_DIR}/${CONFIG_ARCHIVE}"
  ARTIFACTS+=("${CONFIG_ARCHIVE}")
fi

# Write manifest.json with SHA-256 checksums and sizes
MANIFEST="${OUT_DIR}/manifest.json"
{
  echo "{"
  echo "  \"format_version\": 1,"
  echo "  \"created_at_utc\": \"${TIMESTAMP}\","
  echo "  \"postgres_version\": \"${PG_VERSION}\","
  printf '  "databases": ['
  for i in "${!DUMPED_DBS[@]}"; do
    [[ $i -gt 0 ]] && printf ', '
    printf '"%s"' "${DUMPED_DBS[$i]}"
  done
  echo "],"
  echo "  \"artifacts\": ["
  for i in "${!ARTIFACTS[@]}"; do
    fname="${ARTIFACTS[$i]}"
    fpath="${OUT_DIR}/${fname}"
    checksum="$(sha256_file "${fpath}")"
    size_bytes="$(wc -c < "${fpath}" | tr -d '[:space:]')"
    comma=","
    [[ $i -eq $((${#ARTIFACTS[@]} - 1)) ]] && comma=""
    echo "    {\"file\": \"${fname}\", \"sha256\": \"${checksum}\", \"size_bytes\": ${size_bytes}}${comma}"
  done
  echo "  ]"
  echo "}"
} > "${MANIFEST}"

echo "[backup] Completed successfully. Manifest: ${MANIFEST}"
