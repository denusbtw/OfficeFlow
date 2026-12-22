"""The module in docs/module-development.md is installed and used exactly as written."""

import json
import os
import re
import subprocess
import sys
import uuid
from pathlib import Path

import psycopg
import pytest

from tests.conftest import ADMIN_URL

SERVICE = Path(__file__).parents[1]
GUIDE = SERVICE.parents[1] / "docs/module-development.md"
_BLOCK = re.compile(r"^```python file=(\S+)\n(.*?)^```$", re.M | re.S)


def _write_package(target: Path) -> list[str]:
    files = dict(_BLOCK.findall(GUIDE.read_text("utf-8")))
    for name, code in files.items():
        path = target / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(code, "utf-8")
    return sorted(files)


@pytest.fixture
def empty_database():
    name = f"officeflow_guide_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
        conn.execute(f"CREATE DATABASE {name}")
    yield ADMIN_URL.rsplit("/", 1)[0].replace("postgresql://", "postgresql+psycopg://") + f"/{name}"
    with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
        conn.execute(f"DROP DATABASE {name} WITH (FORCE)")


def _run(args: list[str], cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    r = subprocess.run(  # noqa: S603 - fixed commands
        args, cwd=cwd, env=env, capture_output=True, text=True, timeout=180
    )
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-6000:]
    return r


def test_the_guide_builds_a_working_module(tmp_path, empty_database):
    """A new process, an empty database and only the guide's files: nothing in Core knows
    the module."""
    assert _write_package(tmp_path) == [
        "lost_found/__init__.py",
        "lost_found/models.py",
        "lost_found/router.py",
    ]
    env = {
        "PATH": os.environ["PATH"],
        "PYTHONPATH": f"{tmp_path}{os.pathsep}{SERVICE}",
        "OFFICEFLOW_DATABASE_URL": empty_database,
        "OFFICEFLOW_EXTRA_MODULES": "lost_found",
        "OFFICEFLOW_COOKIE_SECURE": "false",
        "OFFICEFLOW_AUTH_RATE_LIMIT_PER_MINUTE": "0",
        "SCENARIO_OUT": str(tmp_path / "facts.json"),
    }
    _run([sys.executable, "-m", "alembic", "upgrade", "head"], SERVICE, env)
    _run([sys.executable, str(SERVICE / "tests/module_guide_scenario.py")], tmp_path, env)
    facts = json.loads((tmp_path / "facts.json").read_text("utf-8"))
    assert facts == {
        "admin_sees_actions": ["Return"],
        "employee_sees_actions": [],
        "health_metrics": {"waiting": 1},
        "ai_tools": ["list_found_items", "report_found_item"],
        "place_from_settings": "Front desk",
        "employee_return_status": 403,
        "events": ["lost_found.item_registered", "lost_found.item_returned"],
        "audit": ["lost_found.item_registered", "lost_found.item_returned"],
        "disabled_api": 403,
        "tools_when_disabled": [],
        "uninstall_without_confirm": 422,
        "states": ["DISABLED", "ENABLED", "ARCHIVED", "UNINSTALLED", "ENABLED"],
        "rows_after_reinstall": 1,
        "foreign_rows": 0,
        "row_security": True,
        "bad_setting": 422,
    }


def test_a_module_from_the_future_stops_startup_with_a_clear_message(tmp_path, empty_database):
    _write_package(tmp_path)
    spec = tmp_path / "lost_found/__init__.py"
    spec.write_text(spec.read_text("utf-8").replace(">=1.1.0,<2.0.0", ">=2.0.0"), "utf-8")
    r = subprocess.run(  # noqa: S603
        [sys.executable, "-c", "import app.main"],
        cwd=tmp_path,
        env={
            "PATH": os.environ["PATH"],
            "PYTHONPATH": f"{tmp_path}{os.pathsep}{SERVICE}",
            "OFFICEFLOW_DATABASE_URL": empty_database,
            "OFFICEFLOW_EXTRA_MODULES": "lost_found",
        },
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert r.returncode != 0
    assert "Module 'lost_found' requires core API '>=2.0.0', but core API is '1.1.0'" in r.stderr
