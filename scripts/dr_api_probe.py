"""Authenticated checks for the disposable PostgreSQL instance in dr_verify.py."""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services" / "platform-api"))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import create_app  # noqa: E402


def main() -> None:
    phase = sys.argv[1]
    if (
        phase not in {"before", "after"}
        or "@127.0.0.1:" not in os.environ["OFFICEFLOW_DATABASE_URL"]
    ):
        raise ValueError("A local disposable drill database is required")
    credentials = {"email": "restore@example.com", "password": os.environ["DR_PROBE_PASSWORD"]}
    with TestClient(create_app(), base_url="https://testserver/api/v1/") as client:
        if phase == "before":
            client.post(
                "auth/signup", json={**credentials, "full_name": "Restore Probe"}
            ).raise_for_status()
        login = client.post("auth/login", json=credentials).raise_for_status().json()
        client.headers["X-CSRF-Token"] = login["csrf_token"]
        if phase == "before":
            client.post(
                "organizations",
                json={
                    "name": "Recovery Test",
                    "slug": "recovery-test",
                    "timezone": "UTC",
                    "currency": "UAH",
                },
            ).raise_for_status()
        memberships = client.get("auth/me").raise_for_status().json()["memberships"]
        org = next(m for m in memberships if m["organization_slug"] == "recovery-test")
        client.headers["X-Organization-Id"] = org["organization_id"]
        if phase == "after":
            resources = client.get("resources").raise_for_status().json()
            if [r["name"] for r in resources] != ["before"]:
                raise RuntimeError("Pre-backup resource not visible to the restored account")
        resource = (
            client.post("resources", json={"resource_type": "ROOM", "name": phase, "capacity": 2})
            .raise_for_status()
            .json()
        )
        if not any(
            r["id"] == resource["id"] for r in client.get("resources").raise_for_status().json()
        ):
            raise RuntimeError("Read after write failed")


if __name__ == "__main__":
    main()
