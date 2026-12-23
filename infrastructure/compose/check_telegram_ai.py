"""Run with platform-api venv; optional disposable DB check from platform-api cwd.

Never reads deployed credentials. DB check requires a fresh explicit local
test URL with username officeflow_test and database of_telegram_ai_preflight.
"""

import argparse
import json
import os
import subprocess
import tempfile
import uuid
from pathlib import Path
from unittest.mock import patch

import telegram_ai_entrypoint as entry

HERE = Path(__file__).resolve().parent


def check_compose():
    with tempfile.TemporaryDirectory() as tmp:
        # Do not load actual .env files, even when the developer has them.
        variables = Path(tmp) / "test.env"
        probe = Path(tmp) / "placeholder"
        probe.write_text("synthetic")
        variables.write_text(
            "POSTGRES_PASSWORD=synthetic\nAI_DB_PASSWORD=synthetic\n"
            + "".join(
                f'OFFICEFLOW_TELEGRAM_AI_{k}_FILE="{probe.as_posix()}"\n'
                for k in (
                    "CHANNEL_KEY",
                    "RSVP_KEY",
                    "BOOKING_CANCEL_KEY",
                    "DB_URL",
                    "KEYRING",
                    "BOT_TOKEN",
                    "WEBHOOK_SECRET",
                )
            )
        )
        clean = {
            k: v
            for k, v in os.environ.items()
            if k
            in {
                "SYSTEMROOT",
                "SystemRoot",
                "TEMP",
                "TMP",
                "USERPROFILE",
                "HOME",
                "PROGRAMFILES",
                "PROGRAMFILES(X86)",
                "PROGRAMW6432",
                "PROGRAMDATA",
                "DOCKER_CONFIG",
                "PATH",
                "Path",
                "PATHEXT",
                "LOCALAPPDATA",
                "APPDATA",
                "DOCKER_HOST",
                "DOCKER_CONTEXT",
            }
        }
        command = [
            "docker",
            "compose",
            "--env-file",
            str(variables),
            "-f",
            str(HERE / "docker-compose.yml"),
            "-f",
            str(HERE / "telegram-ai.yml"),
        ]

        def run(options):
            return subprocess.check_output(command + options, env=clean, text=True)

        assert "telegram-ai-worker" not in run(["config", "--services"]).splitlines()
        result = json.loads(
            run(
                [
                    "--profile",
                    "ai",
                    "--profile",
                    "telegram-ai",
                    "config",
                    "--format",
                    "json",
                ]
            )
        )
        services = result["services"]
        worker = services["telegram-ai-worker"]
        assert not worker.get("ports") and not worker.get("expose")
        assert worker.get("read_only") and worker["user"] == "10001"
        assert worker["networks"] == {"default": None} or set(worker["networks"]) == {
            "default"
        }
        assert "ALL" in worker["cap_drop"] and not worker.get("privileged", False)
        assert not worker.get("healthcheck")
        for name in ("platform-api", "ai-agent", "telegram-ai-worker"):
            service = services[name]
            assert service["environment"]["OFFICEFLOW_TELEGRAM_AI_ENABLED"] == "false"
            assert not {
                "OFFICEFLOW_TELEGRAM_AI_SECRET",
                "AI_TELEGRAM_CHANNEL_SECRET",
                "AI_TELEGRAM_RSVP_SECRET",
                "OFFICEFLOW_TELEGRAM_RSVP_SECRET",
                "AI_TELEGRAM_BOOKING_CANCEL_SECRET",
                "OFFICEFLOW_TELEGRAM_BOOKING_CANCEL_SECRET",
            } & set(service["environment"])
            assert service["volumes"][-1]["read_only"]
            assert any(
                s["source"] == "telegram_ai_channel_key" for s in service["secrets"]
            )
        assert all(p["host_ip"] == "127.0.0.1" for p in services["ai-agent"]["ports"])
        assert len(services["ai-agent"]["ports"]) == 1
        assert all(key not in worker["environment"] for key in entry.WORKER_SECRETS)
        assert {item["source"] for item in worker["secrets"]} == {
            "telegram_ai_channel_key",
            "telegram_ai_rsvp_key",
            "telegram_ai_booking_cancel_key",
            *entry.WORKER_SECRETS.values(),
        }
        assert (
            worker["depends_on"]["migrate"]["condition"]
            == "service_completed_successfully"
        )
        assert worker["depends_on"]["ai-agent"]["condition"] == "service_healthy"
        print(
            "PASS Compose: opt-in, loopback AI, unpublished worker, secret scope and conditions"
        )


def refused(fn, exception):
    try:
        fn()
    except exception:
        return
    raise AssertionError("Expected refusal")


def check_launcher():
    with patch.dict(
        os.environ, {"AI_TELEGRAM_CHANNEL_SECRET": "unexpected"}, clear=True
    ):
        entry.configure("ai")
        assert "AI_TELEGRAM_CHANNEL_SECRET" not in os.environ
        entry.configure("platform")
        refused(lambda: entry.configure("worker"), ValueError)
    with (
        tempfile.TemporaryDirectory() as tmp,
        patch.object(entry, "SECRETS", Path(tmp)),
        patch.dict(os.environ, {"OFFICEFLOW_TELEGRAM_AI_ENABLED": "true"}, clear=True),
    ):
        refused(lambda: entry.configure("platform"), FileNotFoundError)
        key = Path(tmp) / "telegram_ai_channel_key"
        key.write_text("short")
        refused(lambda: entry.configure("platform"), ValueError)
        key.write_text("x" * 40)
        os.environ["OFFICEFLOW_TELEGRAM_WEBHOOK_SECRET"] = "x" * 40
        refused(lambda: entry.configure("platform"), ValueError)
    print("PASS launcher: off/missing/short/reused channel key fails closed")


def check_db():
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine, text
    from sqlalchemy.engine import make_url

    url = os.environ["OFFICEFLOW_TELEGRAM_AI_PREFLIGHT_TEST_URL"]
    target = make_url(url)
    if (
        target.host != "127.0.0.1"
        or target.port != 56685
        or target.username != "officeflow_test"
        or target.database != "of_telegram_ai_preflight"
    ):
        raise ValueError(
            "Refusing any database except the dedicated loopback verification sandbox"
        )
    engine = create_engine(url, hide_parameters=True)
    with engine.connect() as conn:
        assert (
            conn.scalar(
                text(
                    "SELECT count(*) FROM pg_tables WHERE schemaname NOT IN ('pg_catalog','information_schema')"
                )
            )
            == 0
        )
    cfg = Config("alembic.ini")
    cfg.attributes["database_url"] = url
    marker = str(uuid.uuid4())
    with patch.dict(os.environ, {"OFFICEFLOW_DATABASE_URL": url}):
        command.upgrade(cfg, "0020")
        refused(entry.schema_preflight, RuntimeError)
        with engine.begin() as conn:
            conn.execute(
                text("CREATE TABLE public.probe_preserved(value text not null)")
            )
            conn.execute(
                text("INSERT INTO public.probe_preserved VALUES (:value)"),
                {"value": marker},
            )
        command.upgrade(cfg, "head")
        entry.schema_preflight()
        with engine.begin() as conn:
            count = conn.scalar(
                text("SELECT count(*) FROM integration.telegram_ai_jobs")
            )
            assert count == 0
            assert (
                conn.scalar(text("SELECT value FROM public.probe_preserved")) == marker
            )
        with engine.begin() as conn:
            conn.execute(
                text(
                    "ALTER TABLE integration.telegram_ai_jobs DISABLE ROW LEVEL SECURITY"
                )
            )
        refused(entry.schema_preflight, RuntimeError)
        with engine.begin() as conn:
            conn.execute(
                text(
                    "ALTER TABLE integration.telegram_ai_jobs ENABLE ROW LEVEL SECURITY"
                )
            )
        entry.schema_preflight()
        # Exercise the actual worker settings + first poll without producing any Telegram traffic.
        import base64
        import secrets

        from app.core import telegram_ai_jobs
        from app.core.config import get_settings
        from app.core.db import reset_engine, session_factory

        values = {
            "telegram_ai_channel_key": secrets.token_hex(32),
            "telegram_ai_worker_db_url": url,
            "telegram_ai_worker_keyring": "test:"
            + base64.b64encode(secrets.token_bytes(32)).decode(),
            "telegram_ai_worker_bot_token": "synthetic-not-live",
            "telegram_ai_worker_webhook_secret": secrets.token_hex(32),
        }
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(entry, "SECRETS", Path(tmp)),
            patch.dict(
                os.environ,
                {
                    "OFFICEFLOW_TELEGRAM_AI_ENABLED": "true",
                    "OFFICEFLOW_ENVIRONMENT": "test",
                    "OFFICEFLOW_TELEGRAM_AI_BASE_URL": "http://ai-agent:8100",
                    "OFFICEFLOW_TELEGRAM_MODE": "mock",
                    "OFFICEFLOW_TELEGRAM_BOT_USERNAME": "demo_test_bot",
                },
            ),
        ):
            for name, val in values.items():
                (Path(tmp) / name).write_text(val)
            get_settings.cache_clear()
            try:
                entry.configure("worker")
                entry.configure("platform")
                assert telegram_ai_jobs.process_one(session_factory()) == "idle"
            finally:
                reset_engine()
                get_settings.cache_clear()
        print(
            "PASS configured platform + worker; actual first database poll idle; no Telegram traffic"
        )
        command.downgrade(cfg, "0020")
        refused(entry.schema_preflight, RuntimeError)
        with engine.connect() as conn:
            assert (
                conn.scalar(text("SELECT value FROM public.probe_preserved")) == marker
            )
            assert (
                conn.scalar(text("SELECT to_regclass('integration.telegram_ai_jobs')"))
                is None
            )
        command.upgrade(cfg, "head")
        entry.schema_preflight()
    engine.dispose()
    print(
        "PASS fresh DB: stale refusal, 0020->head, empty isolated queue, RLS refusal, rollback, repeat upgrade, marker preserved"
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--db", action="store_true")
    args = p.parse_args()
    check_compose()
    check_launcher()
    if args.db:
        check_db()
