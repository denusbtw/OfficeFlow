# OfficeFlow Administrator Guide

This guide covers organization setup, access control, module lifecycle, integrations, monitoring, and disaster recovery for self-hosted OfficeFlow deployments. For current release limitations and external blockers, see [release-readiness.md](release-readiness.md).

## 1. Initial Bootstrap & Organization Structure
1. Start the stack via Docker Compose (`docker compose -f infrastructure/compose/docker-compose.yml up -d --build`). Database migrations run automatically before application services start.
2. Sign up the initial user in the Web Portal and create your organization (name, slug, default timezone, and currency). The creator receives `org_admin`.
3. Configure **Departments** and flexible **Org Units** (`BRANCH`, `OFFICE`, `FLOOR`, `TEAM`) under **Admin → Organization**.
4. Invite employees via **Admin → Members** and assign roles (`employee`, `event_organizer`, `office_manager`, `finance_approver`, `department_manager`, `org_admin`).

## 2. Employee Offboarding & Personal Data Erasure
- **Offboard** (`POST /api/v1/organizations/current/members/{membership_id}/offboard`) atomically revokes browser sessions and Telegram access, cancels future personal bookings (promoting waitlisted users), cancels future event RSVPs, and reassigns ownership of upcoming events, series, and open food sessions to a successor while preserving historical audit and financial records.
- **Personal data erasure**: Operators can erase personal data for a deactivated user using the supported privacy/erasure workflow documented in [security.md](security.md) and [operations.md](operations.md).

## 3. Module Lifecycle Management
Under **Admin → Modules**, administrators can enable, disable, or archive business modules (`events`, `booking`, `food`, `finance`, plus any installed custom modules):
- Disabling a module blocks active API operations with HTTP `403`, hides its sidebar navigation, and stops module-specific background sweeps while preserving historical records.
- Re-enabling restores access without data loss.
- Custom modules installed via `OFFICEFLOW_EXTRA_MODULES` appear automatically in `/api/v1/modules/manifest`, the Web Portal sidebar, and the AI Assistant tool catalog. See [module-development.md](module-development.md).

## 4. Resource Governance, Catering & Finance Controls
- **Booking**: Configure floor plans, interactive map coordinates, `requires_approval` / `min_priority` per resource, maintenance blocks, and per-department quotas.
- **Food**: Manage external vendors and `CORPORATE_CANTEEN` locations, import menus with dry-run CSV preview, and handle vendor confirmation, substitutions, partial delivery, and refunds.
- **Finance**: Configure cost centers, projects, multi-stage approval policies, category/dimension budgets (`enforce_budgets`, optional submission-time reservation), historical exchange rates, and tax rules. Unverified tax rules (`is_verified_legal: false`) are permitted for internal estimation with an explicit warning and blocked (`HTTP 403`) from `official_filing=true`.

## 5. Knowledge Base & AI Configuration
- Upload `.md`, `.txt`, `.pdf`, or `.docx` documents under **Knowledge** with `ORGANIZATION`, `DEPARTMENTS`, or `ROLES` visibility. Ingestion runs asynchronously with durable lease recovery, retry, and archive controls.
- Configure local inference via `LLM_PROVIDER=ollama` (`qwen3:4b-instruct` + `mxbai-embed-large` fits within 4 GB VRAM).

## 6. Integrations & n8n Automation
- Enable `--profile automation` to start n8n and import the six workflows under `automation/n8n/workflows/`.
- Configure `OFFICEFLOW_WEBHOOK_INTERNAL_TARGETS=n8n:5678` for internal webhook delivery and use least-privilege API tokens (`Admin → Integrations`).
- Configure SMTP (`OFFICEFLOW_EMAIL_MODE=smtp`), Telegram (`OFFICEFLOW_TELEGRAM_MODE=live`), Google Calendar OAuth, or opt-in finance spreadsheet adapters via environment variables documented in `.env.example`.

## 7. Observability, Scaling & Disaster Recovery
- `platform-api` supports multi-worker `uvicorn` via `WEB_CONCURRENCY` (default `2` in Docker Compose, sized to `2 × (8 + 12) = 40` max connections so total PostgreSQL connections remain well under `100`) with multiprocess Prometheus aggregation (`PROMETHEUS_MULTIPROC_DIR`). Tune `OFFICEFLOW_DB_POOL_SIZE` and `OFFICEFLOW_DB_MAX_OVERFLOW` whenever raising `PLATFORM_API_WORKERS`.
- Enable `--profile observability` for Prometheus (`:9090`), Alertmanager (`:9093`), and Grafana (`:3000`).
- Run verified (optionally encrypted) backups with `scripts/backup.sh` / `scripts/backup.ps1` and verify restoration with `scripts/restore.sh` / `scripts/dr_verify.py`. See [operations.md](operations.md).
