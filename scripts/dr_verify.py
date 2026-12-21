"""Automated end-to-end Disaster Recovery (DR) verification for OfficeFlow.

Creates isolated source databases (`officeflow_dr_src`, `officeflow_ai_dr_src`) inside
a running PostgreSQL+pgvector Docker container, runs real Alembic migrations for both
platform-api and ai-agent, inserts realistic records across all core modules + pgvector
chunks, dumps with `pg_dump -Fc` + SHA-256 manifest, restores into fresh isolated target
databases (`officeflow_dr_dst`, `officeflow_ai_dr_dst`), verifies exact Alembic heads,
row counts, and data/vector integrity, and outputs structured JSON results.

Usage:
    uv run --project services/platform-api python scripts/dr_verify.py
    DR_PG_CONTAINER=officeflow-test-pg DR_PG_PORT=55433 \\
        uv run --project services/platform-api python scripts/dr_verify.py
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
PLATFORM_DIR = REPO_ROOT / "services" / "platform-api"
AI_DIR = REPO_ROOT / "services" / "ai-agent"

_SAFE_IDENT_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")

PLATFORM_TABLES = (
    "core.organizations",
    "identity.users",
    "core.departments",
    "core.memberships",
    "events.events",
    "booking.resources",
    "booking.bookings",
    "finance.categories",
    "finance.expense_requests",
)

AI_TABLES = (
    "knowledge.documents",
    "knowledge.document_versions",
    "knowledge.chunks",
    "ai.conversations",
)


def _check_ident(name: str) -> str:
    if not _SAFE_IDENT_RE.match(name):
        raise ValueError(f"Unsafe SQL identifier: {name!r}")
    return name


def _run(
    cmd: list[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    stdin_bytes: bytes | None = None,
    capture_binary: bool = False,
) -> subprocess.CompletedProcess[Any]:
    proc = subprocess.run(  # noqa: S603 - explicit argv list, shell=False
        cmd,
        cwd=str(cwd) if cwd else None,
        env=env,
        input=stdin_bytes,
        capture_output=True,
        text=not capture_binary,
        check=False,
    )
    if proc.returncode != 0:
        err = (
            proc.stderr.decode("utf-8", errors="replace")
            if isinstance(proc.stderr, bytes)
            else proc.stderr
        )
        out = (
            proc.stdout.decode("utf-8", errors="replace")
            if isinstance(proc.stdout, bytes)
            else proc.stdout
        )
        raise RuntimeError(
            f"Command failed (exit {proc.returncode}): {' '.join(cmd)}\n"
            f"stdout: {out[-500:]}\nstderr: {err[-1000:]}"
        )
    return proc


def _psql(container: str, user: str, database: str, sql: str) -> str:
    proc = _run(
        [
            "docker",
            "exec",
            "-i",
            container,
            "psql",
            "-v",
            "ON_ERROR_STOP=1",
            "-U",
            user,
            "-d",
            database,
            "-At",
        ],
        stdin_bytes=sql.encode("utf-8"),
        capture_binary=True,
    )
    return proc.stdout.decode("utf-8").strip()


def _drop_and_create_db(container: str, user: str, dbname: str, *, pgvector: bool = False) -> None:
    safe_db = _check_ident(dbname)
    sql = (
        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "  # noqa: S608
        f"WHERE datname = '{safe_db}' AND pid <> pg_backend_pid();\n"
        f'DROP DATABASE IF EXISTS "{safe_db}";\n'
        f'CREATE DATABASE "{safe_db}";\n'
    )
    _psql(container, user, "postgres", sql)
    if pgvector:
        _psql(container, user, safe_db, "CREATE EXTENSION IF NOT EXISTS vector;\n")


def _drop_db(container: str, user: str, dbname: str) -> None:
    safe_db = _check_ident(dbname)
    sql = (
        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "  # noqa: S608
        f"WHERE datname = '{safe_db}' AND pid <> pg_backend_pid();\n"
        f'DROP DATABASE IF EXISTS "{safe_db}";\n'
    )
    _psql(container, user, "postgres", sql)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _seed_platform_data(container: str, user: str, dbname: str) -> dict[str, str]:
    ids = {
        "org_id": str(uuid.uuid4()),
        "user_id": str(uuid.uuid4()),
        "dept_id": str(uuid.uuid4()),
        "membership_id": str(uuid.uuid4()),
        "event_id": str(uuid.uuid4()),
        "resource_id": str(uuid.uuid4()),
        "booking_id": str(uuid.uuid4()),
        "category_id": str(uuid.uuid4()),
        "expense_id": str(uuid.uuid4()),
    }
    sql = (
        "BEGIN;\n"
        "INSERT INTO core.organizations (id, name, slug, timezone, locale, currency, status)\n"
        f"VALUES ('{ids['org_id']}', 'DR Verify Corp', 'dr-verify-corp', "
        "'Europe/Kyiv', 'en', 'UAH', 'ACTIVE');\n"
        "INSERT INTO identity.users (id, email, full_name, status, is_platform_operator, "
        "failed_login_count, email_notifications)\n"
        f"VALUES ('{ids['user_id']}', 'dr.admin@officeflow.local', 'DR Admin', "
        "'ACTIVE', false, 0, true);\n"
        "INSERT INTO core.departments (id, organization_id, name)\n"
        f"VALUES ('{ids['dept_id']}', '{ids['org_id']}', 'Operations');\n"
        "INSERT INTO core.memberships (id, organization_id, user_id, department_id, status, kind)\n"
        f"VALUES ('{ids['membership_id']}', '{ids['org_id']}', '{ids['user_id']}', "
        f"'{ids['dept_id']}', 'ACTIVE', 'MEMBER');\n"
        "INSERT INTO events.events ("
        "id, organization_id, organizer_user_id, organizer_membership_id, department_id, "
        "category, capabilities, requires_approval, title, description, visibility, "
        "location_mode, location_text, starts_at, ends_at, timezone, status, is_exception, version"
        ")\n"
        f"VALUES ('{ids['event_id']}', '{ids['org_id']}', '{ids['user_id']}', "
        f"'{ids['membership_id']}', '{ids['dept_id']}', 'MEETING', '[\"rsvp\"]'::jsonb, false, "
        "'DR Quarterly Townhall', 'Disaster recovery verification event', 'ORGANIZATION', "
        "'ONSITE', 'Room Atlas', '2026-12-25T10:00:00+00:00', '2026-12-25T11:30:00+00:00', "
        "'Europe/Kyiv', 'SCHEDULED', false, 1);\n"
        "INSERT INTO booking.resources ("
        "id, organization_id, resource_type, name, description, location, capacity, "
        "max_booking_minutes, status, calendar_mode"
        ")\n"
        f"VALUES ('{ids['resource_id']}', '{ids['org_id']}', 'ROOM', 'Room Atlas', "
        "'Main boardroom', 'Floor 3', 20, 480, 'ACTIVE', 'INTERNAL');\n"
        "INSERT INTO booking.bookings ("
        "id, organization_id, resource_id, user_id, event_id, kind, purpose, attendee_count, "
        "starts_at, ends_at, timezone, status, version"
        ")\n"
        f"VALUES ('{ids['booking_id']}', '{ids['org_id']}', '{ids['resource_id']}', "
        f"'{ids['user_id']}', '{ids['event_id']}', 'RESERVATION', "
        "'DR Quarterly Townhall Room Hold', 15, '2026-12-25T10:00:00+00:00', "
        "'2026-12-25T11:30:00+00:00', 'Europe/Kyiv', 'CONFIRMED', 1);\n"
        "INSERT INTO finance.categories (id, organization_id, name, archived)\n"
        f"VALUES ('{ids['category_id']}', '{ids['org_id']}', 'Catering', false);\n"
        "INSERT INTO finance.expense_requests ("
        "id, organization_id, requester_user_id, department_id, category_id, event_id, "
        "kind, title, description, currency, estimated_amount_minor, expected_on, "
        "status, approval_round, version"
        ")\n"
        f"VALUES ('{ids['expense_id']}', '{ids['org_id']}', '{ids['user_id']}', "
        f"'{ids['dept_id']}', '{ids['category_id']}', '{ids['event_id']}', 'PURCHASE', "
        "'Townhall Coffee & Snacks', 'DR verification finance record', 'UAH', 150000, "
        "'2026-12-25', 'DRAFT', 0, 1);\n"
        "COMMIT;\n"
    )
    _psql(container, user, dbname, sql)
    return ids


def _seed_ai_data(
    container: str, user: str, dbname: str, org_id: str, user_id: str
) -> dict[str, str]:
    doc_id = str(uuid.uuid4())
    ver_id = str(uuid.uuid4())
    chunk_id = str(uuid.uuid4())
    conv_id = str(uuid.uuid4())
    vec_values = ",".join("0.03125" for _ in range(1024))
    doc_text = "OfficeFlow disaster recovery policy: daily backups with SHA-256 verification."
    doc_sha = hashlib.sha256(doc_text.encode("utf-8")).hexdigest()
    doc_size = len(doc_text.encode("utf-8"))

    sql = (
        "BEGIN;\n"
        "INSERT INTO knowledge.documents ("
        "id, organization_id, title, kind, approved, status, visibility, "
        "allowed_roles, department_ids, active_version_id, created_by, created_at, updated_at"
        ")\n"
        f"VALUES ('{doc_id}', '{org_id}', 'DR Backup Policy', 'POLICY', true, 'ACTIVE', "
        "'ORGANIZATION', ARRAY[]::varchar[], ARRAY[]::uuid[], "
        f"'{ver_id}', '{user_id}', NOW(), NOW());\n"
        "INSERT INTO knowledge.document_versions ("
        "id, document_id, organization_id, version_no, filename, content_type, "
        "size_bytes, sha256, extracted_text, status, embedding_model, embedding_dimension, "
        "chunking_version, chunk_count, indexed_at, created_by, created_at"
        ")\n"
        f"VALUES ('{ver_id}', '{doc_id}', '{org_id}', 1, 'dr-policy.md', 'text/markdown', "
        f"{doc_size}, '{doc_sha}', '{doc_text}', 'READY', 'mxbai-embed-large', 1024, "
        f"'md-paragraph-v1', 1, NOW(), '{user_id}', NOW());\n"
        "INSERT INTO knowledge.chunks ("
        "id, organization_id, document_id, version_id, ordinal, section, text, "
        "embedding, embedding_model, embedding_dimension"
        ")\n"
        f"VALUES ('{chunk_id}', '{org_id}', '{doc_id}', '{ver_id}', 0, 'Backup Policy', "
        f"'{doc_text}', '[{vec_values}]'::vector, 'mxbai-embed-large', 1024);\n"
        "INSERT INTO ai.conversations (id, organization_id, user_id, title, created_at, updated_at)"
        f"\nVALUES ('{conv_id}', '{org_id}', '{user_id}', 'DR Verification Chat', NOW(), NOW());\n"
        "COMMIT;\n"
    )
    _psql(container, user, dbname, sql)
    return {
        "document_id": doc_id,
        "version_id": ver_id,
        "chunk_id": chunk_id,
        "conversation_id": conv_id,
    }


def _collect_table_counts(
    container: str, user: str, dbname: str, tables: tuple[str, ...]
) -> dict[str, int]:
    counts: dict[str, int] = {}
    for tbl in tables:
        raw = _psql(container, user, dbname, f"SELECT count(*) FROM {tbl};")  # noqa: S608
        counts[tbl] = int(raw)
    return counts


def _get_alembic_head(container: str, user: str, dbname: str) -> str:
    return _psql(container, user, dbname, "SELECT version_num FROM alembic_version;")


def _dump_db(container: str, user: str, dbname: str, out_file: Path) -> dict[str, Any]:
    proc = _run(
        ["docker", "exec", container, "pg_dump", "-U", user, "-Fc", "-d", dbname],
        capture_binary=True,
    )
    out_file.write_bytes(proc.stdout)
    return {
        "file": out_file.name,
        "sha256": _sha256_file(out_file),
        "size_bytes": out_file.stat().st_size,
    }


def _restore_db(container: str, user: str, dbname: str, dump_file: Path) -> None:
    _run(
        [
            "docker",
            "exec",
            "-i",
            container,
            "pg_restore",
            "-U",
            user,
            "-d",
            dbname,
            "--no-owner",
            "--no-acl",
            "--exit-on-error",
        ],
        stdin_bytes=dump_file.read_bytes(),
        capture_binary=True,
    )


def run_dr_verification(
    container: str,
    host: str,
    port: int,
    user: str,
    password: str,
    keep_dbs: bool,
) -> dict[str, Any]:
    started = time.perf_counter()
    plat_src = "officeflow_dr_src"
    plat_dst = "officeflow_dr_dst"
    ai_src = "officeflow_ai_dr_src"
    ai_dst = "officeflow_ai_dr_dst"

    report: dict[str, Any] = {
        "status": "FAIL",
        "timestamp_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "container": container,
        "host": host,
        "port": port,
        "checks": {},
    }

    try:
        # 1. Create clean source databases
        _drop_and_create_db(container, user, plat_src, pgvector=False)
        _drop_and_create_db(container, user, ai_src, pgvector=True)

        # 2. Run Alembic migrations for both services
        plat_env = dict(os.environ)
        plat_env["OFFICEFLOW_DATABASE_URL"] = (
            f"postgresql+psycopg://{user}:{password}@{host}:{port}/{plat_src}"
        )
        _run(["uv", "run", "alembic", "upgrade", "head"], cwd=PLATFORM_DIR, env=plat_env)

        ai_env = dict(os.environ)
        ai_env["AI_DATABASE_URL"] = f"postgresql+psycopg://{user}:{password}@{host}:{port}/{ai_src}"
        _run(["uv", "run", "python", "-m", "app.manage", "migrate"], cwd=AI_DIR, env=ai_env)

        # 3. Seed realistic test records
        plat_ids = _seed_platform_data(container, user, plat_src)
        ai_ids = _seed_ai_data(container, user, ai_src, plat_ids["org_id"], plat_ids["user_id"])

        plat_src_head = _get_alembic_head(container, user, plat_src)
        ai_src_head = _get_alembic_head(container, user, ai_src)
        plat_src_counts = _collect_table_counts(container, user, plat_src, PLATFORM_TABLES)
        ai_src_counts = _collect_table_counts(container, user, ai_src, AI_TABLES)

        # 4. Dump + checksum manifest + checksum verification
        with tempfile.TemporaryDirectory(prefix="officeflow-dr-") as tmp:
            tmp_dir = Path(tmp)
            plat_dump = tmp_dir / "officeflow.dump"
            ai_dump = tmp_dir / "officeflow_ai.dump"
            manifest = {
                "format_version": 1,
                "created_at_utc": report["timestamp_utc"],
                "artifacts": [
                    _dump_db(container, user, plat_src, plat_dump),
                    _dump_db(container, user, ai_src, ai_dump),
                ],
            }
            manifest_path = tmp_dir / "manifest.json"
            manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

            loaded = json.loads(manifest_path.read_text(encoding="utf-8"))
            for art in loaded["artifacts"]:
                actual = _sha256_file(tmp_dir / art["file"])
                if actual != art["sha256"]:
                    raise RuntimeError(f"Checksum mismatch for {art['file']}")
            report["artifacts"] = loaded["artifacts"]

            # 5. Create fresh isolated destination databases & restore
            _drop_and_create_db(container, user, plat_dst, pgvector=False)
            _drop_and_create_db(container, user, ai_dst, pgvector=True)

            _restore_db(container, user, plat_dst, plat_dump)
            _restore_db(container, user, ai_dst, ai_dump)

        # 6. Compare Alembic heads and row counts
        plat_dst_head = _get_alembic_head(container, user, plat_dst)
        ai_dst_head = _get_alembic_head(container, user, ai_dst)
        plat_dst_counts = _collect_table_counts(container, user, plat_dst, PLATFORM_TABLES)
        ai_dst_counts = _collect_table_counts(container, user, ai_dst, AI_TABLES)

        # 7. Data & pgvector similarity integrity checks
        org_slug = _psql(
            container,
            user,
            plat_dst,
            f"SELECT slug FROM core.organizations WHERE id = '{plat_ids['org_id']}';",  # noqa: S608
        )
        expense_sql = (
            "SELECT estimated_amount_minor || ':' || currency "  # noqa: S608
            f"FROM finance.expense_requests WHERE id = '{plat_ids['expense_id']}';"
        )
        expense_amt = _psql(container, user, plat_dst, expense_sql)
        booking_purpose = _psql(
            container,
            user,
            plat_dst,
            f"SELECT purpose FROM booking.bookings WHERE id = '{plat_ids['booking_id']}';",  # noqa: S608
        )
        vec_sql = (
            "SELECT vector_dims(embedding), round((embedding <=> embedding)::numeric, 4) "  # noqa: S608
            f"FROM knowledge.chunks WHERE id = '{ai_ids['chunk_id']}';"
        )
        vec_check = _psql(container, user, ai_dst, vec_sql)
        fts_sql = (
            "SELECT count(*) FROM knowledge.chunks "  # noqa: S608
            f"WHERE id = '{ai_ids['chunk_id']}' "
            "AND tsv @@ plainto_tsquery('simple', 'backups');"
        )
        fts_check = _psql(container, user, ai_dst, fts_sql)

        checks = {
            "platform_alembic_match": plat_src_head == plat_dst_head and bool(plat_dst_head),
            "ai_alembic_match": ai_src_head == ai_dst_head and bool(ai_dst_head),
            "platform_row_counts_match": plat_src_counts == plat_dst_counts
            and all(v >= 1 for v in plat_dst_counts.values()),
            "ai_row_counts_match": ai_src_counts == ai_dst_counts
            and all(v >= 1 for v in ai_dst_counts.values()),
            "org_slug_intact": org_slug == "dr-verify-corp",
            "expense_amount_intact": expense_amt == "150000:UAH",
            "booking_purpose_intact": booking_purpose == "DR Quarterly Townhall Room Hold",
            "pgvector_dims_and_cosine_ok": vec_check == "1024|0.0000",
            "fts_tsvector_intact": fts_check == "1",
        }
        report["alembic_heads"] = {
            "platform_src": plat_src_head,
            "platform_dst": plat_dst_head,
            "ai_src": ai_src_head,
            "ai_dst": ai_dst_head,
        }
        report["row_counts"] = {
            "platform_src": plat_src_counts,
            "platform_dst": plat_dst_counts,
            "ai_src": ai_src_counts,
            "ai_dst": ai_dst_counts,
        }
        report["checks"] = checks
        report["status"] = "PASS" if all(checks.values()) else "FAIL"
    finally:
        if not keep_dbs:
            for db in (plat_src, plat_dst, ai_src, ai_dst):
                try:
                    _drop_db(container, user, db)
                except Exception:  # noqa: BLE001, S110 - best-effort cleanup
                    pass
        report["elapsed_seconds"] = round(time.perf_counter() - started, 2)

    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="OfficeFlow automated DR backup/restore verifier.")
    parser.add_argument(
        "--container",
        default=os.environ.get("DR_PG_CONTAINER", "officeflow-test-pg"),
        help="Running PostgreSQL+pgvector Docker container name (default: officeflow-test-pg)",
    )
    parser.add_argument(
        "--host",
        default=os.environ.get("DR_PG_HOST", "127.0.0.1"),
        help="Host reachable from local uv/alembic (default: 127.0.0.1)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("DR_PG_PORT", "55433")),
        help="PostgreSQL host port (default: 55433)",
    )
    parser.add_argument(
        "--user",
        default=os.environ.get("DR_PG_USER", "postgres"),
        help="PostgreSQL superuser (default: postgres)",
    )
    parser.add_argument(
        "--password",
        default=os.environ.get("DR_PG_PASSWORD", "postgres"),
        help="PostgreSQL superuser password (default: postgres)",
    )
    parser.add_argument(
        "--keep-dbs",
        action="store_true",
        help="Do not drop temporary DR databases after verification",
    )
    args = parser.parse_args()

    result = run_dr_verification(
        container=args.container,
        host=args.host,
        port=args.port,
        user=args.user,
        password=args.password,
        keep_dbs=args.keep_dbs,
    )
    print(json.dumps(result, indent=2))
    return 0 if result["status"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
