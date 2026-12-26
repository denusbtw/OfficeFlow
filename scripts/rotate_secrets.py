"""Safe keyring rotation helper for OFFICEFLOW_SECRETS_KEYS (ADR-0012).

OFFICEFLOW_SECRETS_KEYS format:
    "<kid>:<base64 32-byte AES-256-GCM key>[,<older kid>:<older key>...]"

The first key encrypts new/re-encrypted values; every listed key decrypts.
Rotation workflow:
  1. Generate a new key and prepend it to the existing keyring:
       python scripts/rotate_secrets.py generate --current "$OFFICEFLOW_SECRETS_KEYS"
  2. Deploy the updated OFFICEFLOW_SECRETS_KEYS to platform-api and outbox-worker.
  3. Let the scheduled `secrets.reencrypt` job (every 10 min) re-encrypt existing rows.
  4. Verify zero rows remain on older keys or plaintext:
       python scripts/rotate_secrets.py verify --keyring "$OFFICEFLOW_SECRETS_KEYS" \\
           --database-url "$OFFICEFLOW_DATABASE_URL"
  5. Remove the retired key from OFFICEFLOW_SECRETS_KEYS and redeploy.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import secrets
import sys
from datetime import UTC, datetime
from typing import Any

PREFIX = "enc:v1:"

ENCRYPTED_QUERIES: tuple[tuple[str, str], ...] = (
    (
        "integration.webhook_subscriptions.secret",
        "SELECT secret FROM integration.webhook_subscriptions WHERE secret IS NOT NULL",
    ),
    (
        "integration.webhook_subscriptions.previous_secret",
        "SELECT previous_secret FROM integration.webhook_subscriptions "
        "WHERE previous_secret IS NOT NULL",
    ),
    (
        "integration.email_messages.body",
        "SELECT body FROM integration.email_messages WHERE body LIKE 'enc:v1:%'",
    ),
    (
        "booking.calendar_connections.credentials",
        "SELECT credentials FROM booking.calendar_connections WHERE credentials IS NOT NULL",
    ),
)


def parse_keyring(raw: str) -> list[tuple[str, bytes]]:
    """Validate OFFICEFLOW_SECRETS_KEYS using the exact rules in app.core.crypto."""
    keys: list[tuple[str, bytes]] = []
    for part in filter(None, (p.strip() for p in raw.split(","))):
        kid, sep, b64 = part.partition(":")
        if not sep or not kid.isalnum() or len(kid) > 16:
            raise ValueError(
                f"invalid entry {kid!r}: expected '<alphanumeric kid (<=16 chars)>:<base64 key>'"
            )
        try:
            key = base64.b64decode(b64, validate=True)
        except ValueError:
            raise ValueError(f"key {kid!r} is not valid base64") from None
        if len(key) != 32:
            raise ValueError(f"key {kid!r} must decode to 32 bytes (AES-256), got {len(key)}")
        if kid in {k for k, _ in keys}:
            raise ValueError(f"duplicate key id {kid!r}")
        keys.append((kid, key))
    return keys


def generate_kid(existing_kids: set[str], requested: str | None = None) -> str:
    if requested:
        if not requested.isalnum() or len(requested) > 16:
            raise ValueError("kid must be alphanumeric and at most 16 characters")
        if requested in existing_kids:
            raise ValueError(f"kid {requested!r} already exists in current keyring")
        return requested
    stamp = datetime.now(UTC).strftime("%Y%m%d")
    for _ in range(16):
        candidate = f"k{stamp}{secrets.token_hex(2)}"
        if candidate not in existing_kids:
            return candidate
    raise RuntimeError("failed to generate unique kid")


def cmd_generate(args: argparse.Namespace) -> int:
    current_raw = (
        args.current if args.current is not None else os.environ.get("OFFICEFLOW_SECRETS_KEYS", "")
    )
    existing = parse_keyring(current_raw) if current_raw.strip() else []
    existing_kids = {k for k, _ in existing}

    kid = generate_kid(existing_kids, args.kid)
    key_b64 = base64.b64encode(secrets.token_bytes(32)).decode("ascii")
    new_entry = f"{kid}:{key_b64}"
    updated = f"{new_entry},{current_raw.strip()}" if existing else new_entry

    parsed = parse_keyring(updated)

    if args.json:
        print(
            json.dumps(
                {
                    "active_kid": kid,
                    "key_count": len(parsed),
                    "keyring_ids": [k for k, _ in parsed],
                    "OFFICEFLOW_SECRETS_KEYS": updated,
                },
                indent=2,
            )
        )
    else:
        print("# Prepend this value to your secret store (never commit to git):")
        print(f"OFFICEFLOW_SECRETS_KEYS={updated}")
        print(f"# Active key id: {kid} ({len(parsed)} key(s) in ring)")
        print(
            "# Next steps: deploy updated secret -> wait for secrets.reencrypt job -> "
            "verify -> remove retired key."
        )
    return 0


def _classify_value(val: str, active_kid: str, valid_kids: set[str]) -> str:
    if not val.startswith(PREFIX):
        return "plaintext"
    kid, _, _ = val[len(PREFIX) :].partition(":")
    if kid == active_kid:
        return "active"
    if kid in valid_kids:
        return "older_key"
    return "unknown_key"


def cmd_verify(args: argparse.Namespace) -> int:
    raw = (
        args.keyring if args.keyring is not None else os.environ.get("OFFICEFLOW_SECRETS_KEYS", "")
    )
    if not raw.strip():
        print(json.dumps({"status": "FAIL", "error": "OFFICEFLOW_SECRETS_KEYS is empty"}, indent=2))
        return 1

    try:
        ring = parse_keyring(raw)
    except ValueError as exc:
        print(json.dumps({"status": "FAIL", "error": str(exc)}, indent=2))
        return 1

    active = ring[0][0]
    valid_kids = {k for k, _ in ring}
    report: dict[str, Any] = {
        "status": "OK",
        "active_kid": active,
        "keyring_ids": [k for k, _ in ring],
        "key_count": len(ring),
        "reencryption_ready": True,
    }

    db_url = args.database_url or os.environ.get("OFFICEFLOW_DATABASE_URL")
    if db_url:
        try:
            import psycopg  # type: ignore[import-not-found]
        except ImportError:
            report["database_check"] = (
                "SKIPPED (psycopg not installed in current Python environment)"
            )
            print(json.dumps(report, indent=2))
            return 0

        conninfo = db_url.replace("postgresql+psycopg://", "postgresql://", 1)
        table_stats: dict[str, dict[str, int]] = {}
        pending_total = 0
        unknown_total = 0

        with psycopg.connect(conninfo) as conn, conn.cursor() as cur:
            for label, query in ENCRYPTED_QUERIES:
                cur.execute(query)
                counts = {"active": 0, "older_key": 0, "plaintext": 0, "unknown_key": 0}
                for (val,) in cur.fetchall():
                    if isinstance(val, str):
                        bucket = _classify_value(val, active, valid_kids)
                        counts[bucket] += 1
                table_stats[label] = counts
                pending_total += counts["older_key"] + counts["plaintext"]
                unknown_total += counts["unknown_key"]

        report["tables"] = table_stats
        report["rows_needing_reencrypt"] = pending_total
        report["rows_with_unknown_key"] = unknown_total
        report["safe_to_retire_old_keys"] = pending_total == 0 and unknown_total == 0
        if unknown_total > 0:
            report["status"] = "FAIL"
            report["reencryption_ready"] = False

    print(json.dumps(report, indent=2))
    return 0 if report["status"] == "OK" else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="OfficeFlow AES-256-GCM keyring rotation helper.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_gen = sub.add_parser("generate", help="Generate a new 32-byte key and prepend to keyring.")
    p_gen.add_argument("--kid", default=None, help="Optional alphanumeric key id (<=16 chars).")
    p_gen.add_argument(
        "--current",
        default=None,
        help="Existing OFFICEFLOW_SECRETS_KEYS value (defaults to env var if set).",
    )
    p_gen.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_gen.set_defaults(func=cmd_generate)

    p_ver = sub.add_parser(
        "verify",
        help="Validate keyring format and optionally audit DB rows for re-encryption readiness.",
    )
    p_ver.add_argument(
        "--keyring",
        default=None,
        help="OFFICEFLOW_SECRETS_KEYS value to validate (defaults to env var).",
    )
    p_ver.add_argument(
        "--database-url",
        default=None,
        help="Optional PostgreSQL URL to scan encrypted rows (defaults to env var).",
    )
    p_ver.set_defaults(func=cmd_verify)

    args = parser.parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
