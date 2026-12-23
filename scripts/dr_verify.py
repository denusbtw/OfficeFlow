"""Automated Disaster Recovery drill that exercises the shipped scripts.

Starts its own throwaway PostgreSQL+pgvector container (with the same init
scripts as the Compose stack, so the service roles exist), runs both services'
migrations, inserts records, then runs scripts/backup.sh and scripts/restore.sh
exactly as an operator would. Checks that a tampered backup is rejected without
changing anything, and that the service roles can read and write the restored
data. Nothing outside the throwaway container is touched.

Usage (needs Docker, bash and uv):
    uv run --project services/platform-api python scripts/dr_verify.py
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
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


def _collect(container: str, user: str) -> dict[str, Any]:
    return {
        "platform_head": _get_alembic_head(container, user, "officeflow"),
        "ai_head": _get_alembic_head(container, user, "officeflow_ai"),
        "platform_rows": _collect_table_counts(container, user, "officeflow", PLATFORM_TABLES),
        "ai_rows": _collect_table_counts(container, user, "officeflow_ai", AI_TABLES),
    }


def _find_bash() -> str:
    # On Windows a bare "bash" may be WSL, which cannot reach Docker the same way.
    git_bash = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git/bin/bash.exe"
    if os.name == "nt" and git_bash.exists():
        return str(git_bash)
    found = shutil.which("bash")
    if not found:
        raise RuntimeError("bash is required to run the backup and restore scripts")
    return found


def _script(container: str, user: str, *args: str, check: bool = True) -> tuple[int, str]:
    env = dict(os.environ, PG_CONTAINER=container, PG_USER=user)
    env.pop("DB_SUFFIX", None)
    proc = subprocess.run(  # noqa: S603 - explicit argv, shell=False
        [_find_bash(), *args],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    out = proc.stdout + proc.stderr
    if check and proc.returncode != 0:
        raise RuntimeError(f"{args[0]} failed (exit {proc.returncode}):\n{out[-2000:]}")
    return proc.returncode, out


def _start_postgres(name: str) -> tuple[str, int]:
    password = uuid.uuid4().hex
    init = (REPO_ROOT / "infrastructure/compose/postgres-init").resolve().as_posix()
    _run(
        [
            "docker", "run", "-d", "--name", name,
            "-e", "POSTGRES_USER=officeflow",
            "-e", f"POSTGRES_PASSWORD={password}",
            "-e", "POSTGRES_DB=officeflow",
            "-e", f"AI_DB_PASSWORD={uuid.uuid4().hex}",
            "-e", f"N8N_DB_PASSWORD={uuid.uuid4().hex}",
            "-v", f"{init}:/docker-entrypoint-initdb.d:ro",
            "-p", "127.0.0.1::5432",
            "pgvector/pgvector:pg16",
        ]
    )  # fmt: skip
    for _ in range(60):
        # -h 127.0.0.1: the temporary server used during initdb listens on the socket only.
        ready = subprocess.run(  # noqa: S603
            ["docker", "exec", name, "pg_isready", "-h", "127.0.0.1", "-U", "officeflow"],  # noqa: S607
            capture_output=True,
            check=False,
        )
        if ready.returncode == 0:
            break
        time.sleep(1)
    else:
        raise RuntimeError("PostgreSQL did not become ready")
    mapping = _run(["docker", "port", name, "5432/tcp"]).stdout.strip().splitlines()[0]
    return password, int(mapping.rsplit(":", 1)[1])


def run_dr_verification(keep: bool = False, previous_root: Path | None = None) -> dict[str, Any]:
    started = time.perf_counter()
    user = "officeflow"
    name = f"officeflow-dr-{uuid.uuid4().hex[:8]}"
    target = f"{name}-target"
    report: dict[str, Any] = {
        "status": "FAIL",
        "timestamp_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "checks": {},
    }
    try:
        password, port = _start_postgres(name)
        url = f"postgresql+psycopg://{user}:{password}@127.0.0.1:{port}"
        initial = previous_root.resolve() if previous_root else REPO_ROOT
        if previous_root:
            report["previous_source"] = _run(
                ["git", "rev-parse", "HEAD"], cwd=initial
            ).stdout.strip()

        def migrate(root: Path, base_url: str, ai_port: int) -> None:
            _run(
                ["uv", "run", "--frozen", "alembic", "upgrade", "head"],
                cwd=root / "services/platform-api",
                env=dict(os.environ, OFFICEFLOW_DATABASE_URL=f"{base_url}/officeflow"),
            )
            ai_url = (
                f"postgresql+psycopg://officeflow_ai:dr-drill@127.0.0.1:{ai_port}/officeflow_ai"
            )
            _run(
                ["uv", "run", "--frozen", "python", "-m", "app.manage", "migrate"],
                cwd=root / "services/ai-agent",
                env=dict(os.environ, AI_DATABASE_URL=ai_url),
            )

        _psql(name, user, "postgres", "ALTER ROLE officeflow_ai PASSWORD 'dr-drill';\n")
        migrate(initial, url, port)
        plat = _seed_platform_data(name, user, "officeflow")
        ai = _seed_ai_data(name, user, "officeflow_ai", plat["org_id"], plat["user_id"])
        probe_env = dict(
            os.environ,
            OFFICEFLOW_DATABASE_URL=f"{url}/officeflow",
            DR_PROBE_PASSWORD=f"{uuid.uuid4().hex}Z9!",
        )
        probe_cmd = [sys.executable, str(REPO_ROOT / "scripts" / "dr_api_probe.py")]
        _run(
            [
                "uv",
                "run",
                "--frozen",
                "python",
                str(initial / "scripts/dr_api_probe.py"),
                "before",
            ],
            cwd=initial / "services/platform-api",
            env=probe_env,
        )
        before = _collect(name, user)
        checks: dict[str, bool] = {}

        with tempfile.TemporaryDirectory(prefix="officeflow-dr-") as tmp:
            root = Path(tmp).as_posix()
            key = Path(tmp) / "backup.key"
            key.write_text(uuid.uuid4().hex, encoding="ascii")
            os.environ["BACKUP_KEY_FILE"] = key.as_posix()
            backup_started = time.perf_counter()
            _script(name, user, "scripts/backup.sh", root)
            report["backup_seconds"] = round(time.perf_counter() - backup_started, 2)
            backup = next(Path(tmp).glob("officeflow-backup-*"))
            manifest = json.loads((backup / "manifest.json").read_text(encoding="utf-8"))
            report["artifacts"] = manifest["artifacts"]

            if previous_root:
                upgrade_started = time.perf_counter()
                migrate(REPO_ROOT, url, port)
                upgraded = _collect(name, user)
                report["upgraded"] = upgraded
                checks["upgrade_preserved_counts"] = all(
                    before[key] == upgraded[key] for key in ("platform_rows", "ai_rows")
                )
                _run([*probe_cmd, "after"], cwd=PLATFORM_DIR, env=probe_env)
                checks["upgrade_login_read_write"] = True
                report["upgrade_seconds"] = round(time.perf_counter() - upgrade_started, 2)

            # Lose data after the backup; the restore must bring it back.
            _psql(name, user, "officeflow", "DELETE FROM booking.bookings;\n")
            dump = backup / "officeflow_ai.dump.gpg"
            original = dump.read_bytes()
            checks["dumps_are_encrypted"] = not any(
                p.read_bytes().startswith(b"PGDMP") for p in backup.glob("*.dump*")
            )
            dump.write_bytes(original + b"tampered")
            code, out = _script(
                name,
                user,
                "scripts/restore.sh",
                backup.as_posix(),
                "--clean",
                check=False,
            )
            checks["tampered_backup_rejected"] = code != 0 and "checksum mismatch" in out
            checks["rejected_restore_changed_nothing"] = (
                _psql(name, user, "officeflow", "SELECT count(*) FROM booking.bookings;") == "0"
            )
            dump.write_bytes(original)

            key.rename(f"{key}.lost")
            code, out = _script(
                name, user, "scripts/restore.sh", backup.as_posix(), "--clean", check=False
            )
            checks["restore_needs_the_key"] = code != 0 and "BACKUP_KEY_FILE" in out
            Path(f"{key}.lost").rename(key)

            code, out = _script(name, user, "scripts/restore.sh", backup.as_posix(), check=False)
            checks["non_empty_target_needs_clean"] = code != 0 and "--clean" in out

            restore_started = time.perf_counter()
            _script(name, user, "scripts/restore.sh", backup.as_posix(), "--clean")
            report["restore_seconds"] = round(time.perf_counter() - restore_started, 2)

            target_password, target_port = _start_postgres(target)
            target_started = time.perf_counter()
            _script(target, user, "scripts/restore.sh", backup.as_posix())
            report["separate_restore_seconds"] = round(time.perf_counter() - target_started, 2)
            report["separate_target"] = _collect(target, user)
            checks["separate_target_counts_and_heads_match"] = report["separate_target"] == before
            target_url = f"postgresql+psycopg://{user}:{target_password}@127.0.0.1:{target_port}"
            if previous_root:
                _psql(
                    target,
                    user,
                    "postgres",
                    "ALTER ROLE officeflow_ai PASSWORD 'dr-drill';\n",
                )
                migrate(REPO_ROOT, target_url, target_port)
                checks["recovered_upgrade_matches"] = _collect(target, user) == upgraded
            target_probe_env = dict(probe_env, OFFICEFLOW_DATABASE_URL=f"{target_url}/officeflow")
            _run([*probe_cmd, "after"], cwd=PLATFORM_DIR, env=target_probe_env)
            checks["separate_target_login_read_write"] = True

        after = _collect(name, user)
        report["before"], report["after"] = before, after
        checks["alembic_heads_match"] = (
            before["platform_head"],
            before["ai_head"],
        ) == (
            after["platform_head"],
            after["ai_head"],
        )
        checks["row_counts_match"] = (
            before["platform_rows"] == after["platform_rows"]
            and before["ai_rows"] == after["ai_rows"]
            and all(v >= 1 for v in after["platform_rows"].values())
        )
        vec_sql = (
            "SELECT vector_dims(embedding), round((embedding <=> embedding)::numeric, 4) "  # noqa: S608
            f"FROM knowledge.chunks WHERE id = '{ai['chunk_id']}';"
        )
        checks["pgvector_ok"] = _psql(name, user, "officeflow_ai", vec_sql) == "1024|0.0000"
        checks["separate_target_pgvector_ok"] = (
            _psql(target, user, "officeflow_ai", vec_sql) == "1024|0.0000"
        )
        # The service role can write its own data, and still cannot enter the business database.
        _psql(
            name,
            user,
            "officeflow_ai",
            "SET ROLE officeflow_ai; UPDATE ai.conversations SET title = title;",
        )
        checks["ai_role_can_write"] = True
        _psql(
            target,
            user,
            "officeflow_ai",
            "SET ROLE officeflow_ai; UPDATE ai.conversations SET title = title;",
        )
        checks["separate_target_ai_role_can_write"] = True
        acl = (
            "SELECT has_database_privilege('officeflow_ai', 'officeflow', 'CONNECT'), "
            "has_database_privilege('n8n', 'officeflow', 'CONNECT');"
        )
        checks["service_roles_kept_out_of_business_db"] = (
            _psql(name, user, "postgres", acl) == "f|f"
        )
        checks["separate_target_acl_preserved"] = _psql(target, user, "postgres", acl) == "f|f"
        # The same-target restore returns the previous schema, just like the separate target.
        # Preserve and compare the restored backup first, then migrate for the current API probe.
        if previous_root:
            migrate(REPO_ROOT, url, port)
            checks["restored_upgrade_matches"] = _collect(name, user) == upgraded
        _run([*probe_cmd, "after"], cwd=PLATFORM_DIR, env=probe_env)
        checks["restored_account_login_and_resource_read_write"] = True
        report["checks"] = checks
        report["status"] = "PASS" if all(checks.values()) else "FAIL"
    finally:
        subprocess.run(["docker", "rm", "-f", "-v", target], capture_output=True, check=False)  # noqa: S603, S607
        if not keep:
            subprocess.run(["docker", "rm", "-f", "-v", name], capture_output=True, check=False)  # noqa: S603, S607
        else:
            report["container"] = name
        report["elapsed_seconds"] = round(time.perf_counter() - started, 2)
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="OfficeFlow backup/restore drill.")
    parser.add_argument("--keep", action="store_true", help="Keep the throwaway container")
    parser.add_argument("--previous-root", type=Path, help="Trusted prior OfficeFlow checkout")
    args = parser.parse_args()
    result = run_dr_verification(keep=args.keep, previous_root=args.previous_root)
    print(json.dumps(result, indent=2))
    return 0 if result["status"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
