"""Optional Compose launcher: secrets from read-only mounts; never print their values."""

from __future__ import annotations

import os
import sys
from pathlib import Path

SECRETS = Path("/run/secrets")
COMMANDS = {
    "platform": (
        "uvicorn",
        "app.main:app",
        "--host",
        "0.0.0.0",
        "--port",
        "8000",
        "--proxy-headers",
    ),
    "ai": (
        "uvicorn",
        "app.main:app",
        "--host",
        "0.0.0.0",
        "--port",
        "8100",
        "--proxy-headers",
    ),
    "worker": ("python", "-m", "app.telegram_ai_worker"),
}
WORKER_SECRETS = {
    "OFFICEFLOW_DATABASE_URL": "telegram_ai_worker_db_url",
    "OFFICEFLOW_SECRETS_KEYS": "telegram_ai_worker_keyring",
    "OFFICEFLOW_TELEGRAM_BOT_TOKEN": "telegram_ai_worker_bot_token",
    "OFFICEFLOW_TELEGRAM_WEBHOOK_SECRET": "telegram_ai_worker_webhook_secret",
}


def mounted(name: str) -> str:
    value = (SECRETS / name).read_text(encoding="utf-8").rstrip("\r\n")
    if not value or any(ch in value for ch in ("\0", "\r", "\n")):
        raise ValueError("missing or invalid secret")
    return value


def schema_preflight() -> None:
    """Refuse missing, stale or divergent migrations. Never create/modify schema."""
    from alembic.config import Config
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from alembic.script import ScriptDirectory
    from sqlalchemy import create_engine, text

    scripts = ScriptDirectory.from_config(Config("alembic.ini"))

    engine = create_engine(os.environ["OFFICEFLOW_DATABASE_URL"], hide_parameters=True)
    try:
        with engine.connect() as conn:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            context = MigrationContext.configure(conn)
            # Legacy revisions call op.f() on import; give them an Operations
            # context just as Alembic does. READ ONLY still forbids any DDL.
            with Operations.context(context):
                heads = scripts.get_heads()
                if len(heads) != 1 or "0021" not in {
                    rev.revision for rev in scripts.walk_revisions()
                }:
                    raise RuntimeError("image migration chain unavailable")
            current = context.get_current_heads()
            if current != tuple(heads):
                raise RuntimeError("database revision mismatch")
            protected = conn.scalar(
                text("""
                SELECT c.relrowsecurity AND EXISTS (
                    SELECT 1 FROM pg_policy p WHERE p.polrelid = c.oid
                      AND p.polname = 'tenant_isolation'
                )
                FROM pg_class c WHERE c.oid = to_regclass('integration.telegram_ai_jobs')
            """)
            )
            if protected is not True:
                raise RuntimeError("queue isolation missing")
            if (
                os.environ.get("OFFICEFLOW_TELEGRAM_MULTI_PROFILE_ENABLED", "").lower()
                == "true"
            ):
                profile_protected = conn.scalar(
                    text("""
                    SELECT c.relrowsecurity AND EXISTS (
                        SELECT 1 FROM pg_policy p WHERE p.polrelid=c.oid
                          AND p.polname='tenant_isolation'
                    ) FROM pg_class c
                    WHERE c.oid=to_regclass('identity.telegram_profile_selections')
                """)
                )
                if profile_protected is not True:
                    raise RuntimeError("profile selection isolation missing")
            if (
                os.environ.get("OFFICEFLOW_TELEGRAM_BOOKING_CANCEL_ENABLED", "").lower()
                == "true"
            ):
                booking_protected = conn.scalar(
                    text("""
                    SELECT c.relrowsecurity AND EXISTS (
                        SELECT 1 FROM pg_policy p WHERE p.polrelid=c.oid
                          AND p.polname='tenant_isolation'
                    ) FROM pg_class c
                    WHERE c.oid=to_regclass('integration.telegram_ai_booking_cancel_grants')
                """)
                )
                if booking_protected is not True:
                    raise RuntimeError("booking grant isolation missing")
            if os.environ.get("OFFICEFLOW_TELEGRAM_RSVP_ENABLED", "").lower() == "true":
                grant_protected = conn.scalar(
                    text("""
                    SELECT c.relrowsecurity AND EXISTS (
                        SELECT 1 FROM pg_policy p WHERE p.polrelid = c.oid
                          AND p.polname = 'tenant_isolation'
                    ) FROM pg_class c
                    WHERE c.oid = to_regclass('integration.telegram_ai_rsvp_grants')
                """)
                )
                if grant_protected is not True:
                    raise RuntimeError("RSVP grant isolation missing")
    finally:
        engine.dispose()


def configure(role: str) -> None:
    # No fallback to accidental plain environment channel credentials.
    for key in (
        "AI_TELEGRAM_CHANNEL_SECRET",
        "OFFICEFLOW_TELEGRAM_AI_SECRET",
        "AI_TELEGRAM_RSVP_SECRET",
        "OFFICEFLOW_TELEGRAM_RSVP_SECRET",
        "AI_TELEGRAM_BOOKING_CANCEL_SECRET",
        "OFFICEFLOW_TELEGRAM_BOOKING_CANCEL_SECRET",
    ):
        os.environ.pop(key, None)
    if os.environ.get("OFFICEFLOW_TELEGRAM_AI_ENABLED", "").lower() != "true":
        if role == "worker":
            raise ValueError("worker disabled")
        return
    channel = mounted("telegram_ai_channel_key")
    if len(channel.encode()) < 32:
        raise ValueError("invalid dedicated secret")
    if role == "worker":
        for key, mount in WORKER_SECRETS.items():
            os.environ[key] = mounted(mount)
    if role != "ai" and channel in {
        os.environ.get(key, "")
        for key in (
            "OFFICEFLOW_TELEGRAM_BOT_TOKEN",
            "OFFICEFLOW_TELEGRAM_WEBHOOK_SECRET",
            "OFFICEFLOW_SECRETS_KEYS",
        )
    }:
        raise ValueError("distinct channel key required")
    os.environ[
        "AI_TELEGRAM_CHANNEL_SECRET"
        if role == "ai"
        else "OFFICEFLOW_TELEGRAM_AI_SECRET"
    ] = channel
    if os.environ.get("OFFICEFLOW_TELEGRAM_RSVP_ENABLED", "").lower() == "true":
        rsvp = mounted("telegram_ai_rsvp_key")
        if (
            len(rsvp.encode()) < 32
            or rsvp == channel
            or rsvp
            in {
                os.environ.get(key, "")
                for key in (
                    "OFFICEFLOW_TELEGRAM_BOT_TOKEN",
                    "OFFICEFLOW_TELEGRAM_WEBHOOK_SECRET",
                    "OFFICEFLOW_SECRETS_KEYS",
                )
            }
        ):
            raise ValueError("distinct RSVP key required")
        os.environ[
            "AI_TELEGRAM_RSVP_SECRET"
            if role == "ai"
            else "OFFICEFLOW_TELEGRAM_RSVP_SECRET"
        ] = rsvp
    if (
        os.environ.get("OFFICEFLOW_TELEGRAM_BOOKING_CANCEL_ENABLED", "").lower()
        == "true"
    ):
        cancel = mounted("telegram_ai_booking_cancel_key")
        if (
            len(cancel.encode()) < 32
            or cancel == channel
            or cancel
            in {
                os.environ.get(key, "")
                for key in (
                    "AI_TELEGRAM_RSVP_SECRET",
                    "OFFICEFLOW_TELEGRAM_RSVP_SECRET",
                    "OFFICEFLOW_TELEGRAM_BOT_TOKEN",
                    "OFFICEFLOW_TELEGRAM_WEBHOOK_SECRET",
                    "OFFICEFLOW_SECRETS_KEYS",
                )
            }
        ):
            raise ValueError("distinct booking cancellation key required")
        os.environ[
            "AI_TELEGRAM_BOOKING_CANCEL_SECRET"
            if role == "ai"
            else "OFFICEFLOW_TELEGRAM_BOOKING_CANCEL_SECRET"
        ] = cancel
    if role in ("platform", "worker"):
        # In particular, never allow the webhook to enqueue into an unmigrated DB.
        schema_preflight()
        from app.core import telegram_ai_jobs

        if not telegram_ai_jobs.enabled():
            raise ValueError("worker settings incomplete")
    elif role == "ai":
        # Refuse test model providers or an image missing the protected route.
        from app.api import telegram_read
        from app.config import get_settings

        settings = get_settings()
        paths = {r.path for r in telegram_read.router.routes}
        if paths != {"/internal/v1/telegram/read", "/internal/v1/telegram/deliver"}:
            raise ValueError("read-only routes missing or unexpected routes installed")
        if os.environ.get("OFFICEFLOW_TELEGRAM_RSVP_ENABLED", "").lower() == "true":
            from app.api import telegram_rsvp

            rsvp_paths = {r.path for r in telegram_rsvp.router.routes}
            # The single route is restricted to four typed operations in its handler.
            if rsvp_paths != {"/internal/v1/telegram-rsvp/{op}"}:
                raise ValueError("typed RSVP routes missing")
        if (
            os.environ.get("OFFICEFLOW_TELEGRAM_BOOKING_CANCEL_ENABLED", "").lower()
            == "true"
        ):
            from app.api import telegram_booking_cancel

            cancel_paths = {r.path for r in telegram_booking_cancel.router.routes}
            if cancel_paths != {"/internal/v1/telegram-booking-cancel/{op}"}:
                raise ValueError("typed booking cancellation route missing")
        if (settings.llm_provider, settings.embedding_provider) != ("ollama", "ollama"):
            raise ValueError("real Ollama generation and embeddings required")


def main() -> None:
    if len(sys.argv) != 2 or sys.argv[1] not in COMMANDS:
        raise SystemExit("Unknown Telegram AI service role")
    role = sys.argv[1]
    try:
        configure(role)
    except Exception:  # noqa: BLE001 - do not expose secret-containing startup errors
        # Credentials can occur in DB/config exceptions. Do not emit underlying detail.
        raise SystemExit(
            f"Telegram AI {role} startup refused: verify feature flag, mounted secrets, migration and settings"
        ) from None
    args = COMMANDS[role]
    os.execvp(args[0], args)


if __name__ == "__main__":
    main()
