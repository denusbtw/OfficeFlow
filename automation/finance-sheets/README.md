# Optional finance workbook integration (MOCK only)

The EMULATED workbook is a private SQLite-backed HTTP service, not an Excel Online or Google Sheets account. Use synthetic data only. No cloud credentials, external recipients, or edits to OfficeFlow accounting records are required.

## Flow and trust boundary

* An organization administrator subscribes to `finance.request_approved` using OfficeFlow's ordinary Webhooks UI/API. A private exact bridge host:port must be operator-allowlisted; do not switch on unrestricted private-network webhooks or expose either service through ngrok.
* One dedicated bridge process/worker runs per organization. It checks the signed original body and timestamp, expected organization/event/payload version, and re-reads the record using a narrowly scoped organization API token with `finance.view_reports`. OfficeFlow still enforces tenant visibility. The bridge never trusts an amount in the webhook and never authorizes a payment.
* A provider-side atomic upsert is keyed by (organization, worksheet, OfficeFlow record UUID). Successful delivery IDs survive restarts. History records actual APPLIED, DUPLICATE and FAILED attempts, with timestamps rather than invented sync health. A transient provider error returns 503, leaving retry/backoff to the existing outbox sender.
* Budgets, expense records and invoices do not share a comprehensive change event. A full authorized reconciliation therefore reads their existing REST APIs, consumes all pages and replaces the mock workbook in one transaction. The approved-request sheet includes APPROVED and COMPLETED requests. Monetary columns are integer minor units with an explicit currency: approved amount, expense amount, budget limit or invoice amount according to the worksheet. No names, descriptions, notes, receipt URLs or personally identifying fields are exported.
* The full snapshot is capped at 5,000 rows. Concurrent source changes spanning pages do not constitute a transactionally consistent point-in-time export; inconsistent page counts cause a retry instead of knowingly applying a partial snapshot. This is a one-worker demonstration adapter, not a high-throughput data pipeline.

## Private setup

Use the existing platform Python environment (FastAPI, uvicorn, httpx, Pydantic). Run from this directory, keeping settings in operator-owned local environment variables or a secret store outside Git. Generate distinct unpredictable bearer values, at least 32 characters each. Do not paste them in chat or the command line.

| Process | Settings |
| --- | --- |
| Local workbook | `SHEET_ORG_ID` (OfficeFlow organization UUID), `SHEET_PROVIDER_TOKEN`, `SHEET_MOCK_DB` (private local SQLite path), optional `SHEET_MOCK_FAIL_FIRST` count for a disposable test only |
| Bridge | Same `SHEET_ORG_ID` and provider token, `SHEET_PROVIDER_URL` (loopback / private sheet-mock service), `SHEET_OFFICEFLOW_API` (loopback / private platform-api base ending in /api/v1), organization-specific `SHEET_OFFICEFLOW_TOKEN`, `SHEET_WEBHOOK_SECRET` from that subscription, independent `SHEET_RECONCILE_TOKEN` |
| Optional n8n | Operator-selected private bridge URL `OFFICEFLOW_FINANCE_SHEETS_URL`; Header Auth credential named **OfficeFlow Finance mock reconciliation** with Authorization: Bearer plus its reconciliation token |

Launch the two factories with `python -m uvicorn workbook:factory --factory --host 127.0.0.1 --port 18487` and `python -m uvicorn bridge:factory --factory --host 127.0.0.1 --port 18488`. For isolated containers bind inside their private network without publishing ports. Subscribe to the bridge's `/webhooks/finance`, then provision the issued signing secret and restart only the bridge. Explicitly import and activate the optional `reconcile.n8n.json` only after configuring the matching tenant-bound credential. Alternatively call authenticated `POST /reconcile`. Reconciliation is snapshot-based; repeated runs do not add duplicate rows.

Use `GET /workbooks/{org-id}` for authenticated JSON rows and attempt history; `GET /workbooks/{org-id}/preview` renders the same state as a read-only table using the same provider bearer authorization, with no credential in a URL. Store the database outside Git. Neither endpoint should be exposed publicly. The current adapter intentionally rejects nonprivate upstream URLs and any provider receipt not explicitly marked MOCK.

## Verification and limitations

Run `pytest tests/test_finance_sheet_sync.py` from `services/platform-api`, **only with its documented isolated test PostgreSQL server**. It starts ephemeral loopback HTTP servers, submits and approves an ordinary synthetic request, exercises the real outbox sender's failure and retry, and verifies persisted workbook records, duplicate suppression, source totals and tenant isolation. No live organization's rows are changed.

Real Google Sheets requires a separately authorized, restricted Google identity with edit access to a dedicated private spreadsheet (not the signed-in Dot connector). Real Excel Online requires an authorized Microsoft identity, a dedicated workbook in a supported OneDrive/SharePoint drive and permission for the chosen Microsoft Graph workbook API. Do not share either credential with this mock. Actual cloud clients, operator consent, real-provider verification and integration into the main OfficeFlow status page are separate work. Neither a mock receipt nor a browser screenshot of this provider proves a live Google/Microsoft write.
