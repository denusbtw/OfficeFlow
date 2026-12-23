"""Provision only two opt-in demo integrations using the ordinary local Portal session/API.
Default: inspect permissions/duplicates only. --apply creates short-lived credentials.
No session cookie, password, token, signer, or provider key is logged or returned to shell.
"""

import argparse
import csv
import json
import os
import secrets
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

TENANTS = {"atlas": "atlas-digital-demo", "borealis": "borealis-logistics-demo"}
SPEC = {
    "sheets": (
        "finance.view_reports",
        "finance.request_approved",
        18488,
        "/webhooks/finance",
    ),
    "catering": (
        "food.manage_session",
        "food.group_submitted",
        8762,
        "/webhooks/catering",
    ),
}
API = """async ({origin, org, path, body}) => {
 if (location.origin !== origin) throw new Error("Wrong portal origin");
 const h = {"X-Organization-Id": org, Accept:"application/json"};
 const post = body !== null;
 if (post) {
  const csrf = document.cookie.split("; ").find(x => x.startsWith("of_csrf="));
  if (!csrf) throw new Error("Missing portal CSRF");
  h["X-CSRF-Token"] = decodeURIComponent(csrf.substring(8)); h["Content-Type"] = "application/json";
 }
 const r = await fetch("/api/v1/" + path, {method: post ? "POST":"GET", headers:h,
   credentials:"same-origin", redirect:"error", cache:"no-store", body:post?JSON.stringify(body):undefined});
 return {status:r.status, data:r.ok ? await r.json() : null};
}"""


def private_dir(tenant, org):
    base = (
        Path(os.environ["LOCALAPPDATA"])
        if os.name == "nt"
        else Path.home() / ".local" / "share"
    )
    dest = (
        base / "OfficeFlow" / "MockIntegrationSecrets" / f"{tenant}-{org}"
    ).resolve()
    if Path(__file__).resolve().parents[2] in dest.parents or any(
        (ancestor / ".git").exists() for ancestor in [dest, *dest.parents]
    ):
        raise RuntimeError("Credential directory must not be in any Git checkout")
    dest.mkdir(parents=True, exist_ok=False, mode=0o700)
    if os.name == "nt":
        sid = next(
            csv.reader(
                [
                    subprocess.check_output(
                        ["whoami", "/user", "/fo", "csv", "/nh"],
                        encoding="utf-8",
                        errors="replace",
                    ).strip()
                ]
            )
        )[-1]
        if not sid.startswith("S-1-"):
            raise RuntimeError("Cannot establish Windows user SID")
        subprocess.run(
            ["icacls", str(dest), "/inheritance:r", "/grant:r", f"*{sid}:(OI)(CI)F"],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    else:
        dest.chmod(0o700)
    return dest


def persist(directory, name, payload):
    fd = os.open(directory / name, os.O_WRONLY | os.O_EXCL | os.O_CREAT, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(payload, f)
        f.flush()
        os.fsync(f.fileno())


def provision(page, origin, org, tenant, apply=False):
    """Callable with an operator-authorized isolated browser page; never import browser cookies."""
    org = str(UUID(org))
    u = urlsplit(origin)
    if not (
        u.hostname in ("localhost", "127.0.0.1", "::1")
        and u.scheme in ("http", "https")
        and not any((u.path, u.query, u.fragment, u.username, u.password))
    ):
        raise ValueError("Use an exact loopback Web Portal origin")

    def request(path, body=None):
        r = page.evaluate(
            API, {"origin": origin, "org": org, "path": path, "body": body}
        )
        if r["status"] != (200 if body is None else 201):
            raise RuntimeError(f"OfficeFlow {path} returned HTTP {r['status']}")
        return r["data"]

    member = next(
        (
            m
            for m in request("auth/me")["memberships"]
            if m["organization_id"] == org and m["organization_slug"] == TENANTS[tenant]
        ),
        None,
    )
    if member is None or not any(
        r["role"] == "org_admin" and not r.get("department_id") for r in member["roles"]
    ):
        raise RuntimeError(
            "Expected an organization-wide administrator in precisely this demo tenant"
        )
    scopes, events = request("api-tokens/scopes"), request("webhooks/event-types")
    tokens, subscriptions = request("api-tokens"), request("webhooks")
    prepared = {}
    for service, (scope, event, port, path) in SPEC.items():
        url = f"http://of-{tenant}-{service}:{port}{path}"
        name = f"OfficeFlow MOCK {tenant} {service}"
        if scope not in scopes or event not in events:
            raise RuntimeError("Required scope or event not supported")
        if any(t["name"] == name and not t.get("revoked_at") for t in tokens) or any(
            x["url"] == url or x["description"] == name for x in subscriptions
        ):
            raise RuntimeError(
                f"{service}: existing credential or subscription; no duplicate created. Reuse existing restricted files or review explicitly."
            )
        prepared[service] = (name, url)
    if not apply:
        print(
            "Read-only preflight passed; two tokens and two subscriptions would be created."
        )
        return
    os.umask(0o077)
    dest = private_dir(tenant, org)
    keys = {
        k: secrets.token_urlsafe(48)
        for k in ("workbook", "reconcile", "submit", "operator")
    }
    persist(
        dest,
        "sheet-provider.json",
        {"SHEET_ORG_ID": org, "SHEET_PROVIDER_TOKEN": keys["workbook"]},
    )
    persist(
        dest,
        "catering-provider.json",
        {org: {"submit": keys["submit"], "operator": keys["operator"]}},
    )
    for service, (name, url) in prepared.items():
        scope, event, _, _ = SPEC[service]
        credential = request(
            "api-tokens", {"name": name, "scopes": [scope], "expires_in_days": 7}
        )
        # Durable journal enables rollback after a subsequent failure. No other tenant is touched.
        persist(
            dest, service + "-issued-token.json", {"id": str(UUID(credential["id"]))}
        )
        sub = request(
            "webhooks", {"url": url, "event_types": [event], "description": name}
        )
        persist(
            dest,
            service + "-subscription.json",
            {"id": str(UUID(sub["id"])), "url": url, "event_type": event},
        )
        if service == "sheets":
            data = {
                "SHEET_ORG_ID": org,
                "SHEET_PROVIDER_TOKEN": keys["workbook"],
                "SHEET_OFFICEFLOW_TOKEN": credential["token"],
                "SHEET_WEBHOOK_SECRET": sub["secret"],
                "SHEET_RECONCILE_TOKEN": keys["reconcile"],
            }
            persist(dest, "sheet-bridge.json", data)
        else:
            data = {
                "organization_id": org,
                "officeflow_api": "http://platform-api:8000/api/v1",
                "provider_url": "http://catering-mock:8761",
                "officeflow_token": credential["token"],
                "webhook_secret": sub["secret"],
                "provider_submit_token": keys["submit"],
            }
            persist(dest, "catering-bridge.json", data)
    print(
        "Created two seven-day tokens and two subscriptions. Private configuration directory:",
        dest,
    )


def main():
    from playwright.sync_api import sync_playwright

    a = argparse.ArgumentParser(description=__doc__)
    a.add_argument("--origin", required=True)
    a.add_argument("--org", required=True, type=UUID)
    a.add_argument("--tenant", choices=TENANTS, required=True)
    a.add_argument("--apply", action="store_true")
    args = a.parse_args()
    origin = args.origin.rstrip("/")
    # Validate *before* opening any operator-supplied address.
    url = urlsplit(origin)
    if (
        url.hostname not in ("localhost", "127.0.0.1", "::1")
        or url.scheme not in ("http", "https")
        or any((url.username, url.password, url.path, url.query, url.fragment))
    ):
        raise ValueError("Loopback portal URL required")
    with sync_playwright() as p:
        browser = p.chromium.launch(
            channel="msedge" if os.name == "nt" else None, headless=False
        )
        try:
            page = browser.new_page()
            page.goto(origin)
            input(
                "Sign in to the local demo Portal in the opened browser. Then press Enter. "
            )
            provision(page, origin, args.org, args.tenant, args.apply)
        finally:
            browser.close()


if __name__ == "__main__":
    try:
        main()
    except (ValueError, RuntimeError, FileExistsError) as e:
        print(
            str(e)
            if isinstance(e, RuntimeError)
            else f"Provisioning stopped: {type(e).__name__}",
            file=sys.stderr,
        )
        raise SystemExit(1) from None
    except Exception as e:  # noqa: BLE001 - redact exception paths/bodies at the CLI boundary
        print(
            f"Provisioning stopped: {type(e).__name__}; no credentials printed. Review any newly created entities before retry.",
            file=sys.stderr,
        )
        raise SystemExit(1) from None
