"""Interactive owner-local token enrollment. Never call this automatically from a worker."""

import argparse
import json
import os
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

from cloud_finance import EXCEL, SHEETS, file_json, private_path, resource_id


def enroll(cfg, *, google_key=None, tenant=None, client_id=None):
    org, target, provider = (
        str(UUID(cfg["organization_id"])),
        resource_id(cfg["workbook_id"]),
        cfg["provider"],
    )
    out = private_path(cfg["access_token_file"], existing=False)
    if provider == SHEETS and google_key and not (tenant or client_id):
        import requests
        from google.auth.transport.requests import Request
        from google.oauth2 import service_account

        info = file_json(google_key)
        if (
            info.get("type") != "service_account"
            or info.get("token_uri") != "https://oauth2.googleapis.com/token"
            or info.get("universe_domain", "googleapis.com") != "googleapis.com"
        ):
            raise ValueError("Use a dedicated standard Google service account")
        creds = service_account.Credentials.from_service_account_info(
            info, scopes=["https://www.googleapis.com/auth/spreadsheets"]
        )

        class FixedTokenSession(requests.Session):
            def request(self, method, url, **kwargs):
                if url != "https://oauth2.googleapis.com/token":
                    raise ValueError("Unexpected token endpoint")
                kwargs["allow_redirects"] = False
                return super().request(method, url, **kwargs)

        with FixedTokenSession() as s:
            s.trust_env = False
            creds.refresh(Request(session=s))
        secret = creds.token
        expiry = creds.expiry.replace(tzinfo=UTC)
    elif provider == EXCEL and tenant and client_id and not google_key:
        import msal

        app = msal.PublicClientApplication(
            str(UUID(client_id)),
            authority="https://login.microsoftonline.com/" + str(UUID(tenant)),
        )
        result = app.acquire_token_interactive(
            scopes=["https://graph.microsoft.com/Files.ReadWrite"],
            prompt="select_account",
        )
        if (
            "access_token" not in result
            or result.get("id_token_claims", {}).get("tid", "").lower()
            != str(UUID(tenant))
            or "files.readwrite"
            not in [
                s.lower().rsplit("/", 1)[-1] for s in result.get("scope", "").split()
            ]
        ):
            raise ValueError(
                "Delegated Files.ReadWrite consent in the exact demo tenant is required"
            )
        secret = result["access_token"]
        expiry = datetime.now(UTC) + timedelta(seconds=int(result["expires_in"]))
    else:
        raise ValueError("Provider/credential choice mismatch")
    if not secret or (expiry - datetime.now(UTC)).total_seconds() < 60:
        raise ValueError("No usable provider token")
    payload = {
        "provider": provider,
        "organization_id": org,
        "workbook_id": target,
        "access_token": secret,
        "expires_at": expiry.isoformat(),
    }
    # All files remain under an already private owner-only directory.
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=out.parent, delete=False
    ) as f:
        temp = Path(f.name)
        try:
            json.dump(payload, f)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            f.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        os.replace(temp, out)
    finally:
        temp.unlink(missing_ok=True)
    print("Owner-local short-lived token stored; expires at", expiry.isoformat())


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--authorize-live", action="store_true")
    p.add_argument("--config", required=True)
    p.add_argument("--google-service-account-file")
    p.add_argument("--microsoft-tenant-id")
    p.add_argument("--microsoft-client-id")
    a = p.parse_args()
    if not a.authorize_live or not sys.stdin.isatty():
        raise SystemExit("Requires an interactive operator and --authorize-live.")
    try:
        enroll(
            file_json(a.config),
            google_key=a.google_service_account_file,
            tenant=a.microsoft_tenant_id,
            client_id=a.microsoft_client_id,
        )
    except Exception as e:  # noqa: BLE001 - redact provider errors, URLs and credential files
        raise SystemExit(
            "Authorization did not complete: " + type(e).__name__
        ) from None


if __name__ == "__main__":
    main()
