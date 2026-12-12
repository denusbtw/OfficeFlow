# Synthetic demo data

Everything here is **invented**. Company names carry a `(DEMO)` suffix, every e-mail is on an
`*.example.com` domain (RFC 2606, never deliverable), and every knowledge document starts with
"SYNTHETIC DEMO DOCUMENT". Do not load this into a production organization.

| File | What |
|---|---|
| `synthetic/atlas-digital.json` | Main demo company: Kyiv, UAH, 4 departments, 30 people, 6 rooms/resources, 3 food vendors with menus, 5 expense categories, 3 approval policies (thresholds 5 000 / 20 000 UAH), quarterly budgets |
| `synthetic/borealis-logistics.json` | Second organization (Warsaw, PLN, 6 people, every event needs approval) - used to show tenant isolation |
| `synthetic/knowledge/<org>/*.md` | Policies and FAQ uploaded to the AI knowledge base |
| `seed/seed_demo.py` | Loads the above **through the public HTTP API** (no direct SQL), so every row passes the same validation, RBAC and audit as real use |

## Running it

```bash
make migrate && make run            # platform API on :8000 (and the AI service on :8100 for knowledge)
make seed                           # PLATFORM_URL / AI_URL override the defaults
make seed ARGS="--only borealis"
```

The script is idempotent: a second run prints `created this run: nothing (already seeded)`.
It refuses a non-localhost `PLATFORM_URL` unless `--allow-remote` is passed. If the AI service is
not reachable the knowledge step is skipped and the rest still runs.

Because it goes through the API, the seed is bound by the business rules. One consequence that is
deliberate, not a seed bug: a department manager cannot approve their own expense
(`no_eligible_approver`), so the team-building budget is filed by an HR organizer and approved by
the HR manager.

## Logins

Password for every demo account: `Demo-Password-2026!` (override with `DEMO_PASSWORD` before
seeding). It is a documented local-only value; change or remove the accounts before any shared use.

| Org | Person | Login | Department | Roles |
|---|---|---|---|---|
| Atlas Digital | Iryna Melnyk | `iryna.melnyk@atlas-digital.example.com` | Operations | org_admin |
| Atlas Digital | Oksana Bondar | `oksana.bondar@atlas-digital.example.com` | HR | event_organizer, department_manager (own dept) |
| Atlas Digital | Taras Hnatyuk | `taras.hnatyuk@atlas-digital.example.com` | HR | event_organizer |
| Atlas Digital | Marta Kostiuk | `marta.kostiuk@atlas-digital.example.com` | Operations | office_manager, department_manager (own dept) |
| Atlas Digital | Andrii Savchuk | `andrii.savchuk@atlas-digital.example.com` | Finance | finance_approver, department_manager (own dept) |
| Atlas Digital | Halyna Rudenko | `halyna.rudenko@atlas-digital.example.com` | Finance | finance_approver |
| Atlas Digital | Dmytro Lysenko | `dmytro.lysenko@atlas-digital.example.com` | Engineering | department_manager (own dept) |
| Borealis Logistics | Agnieszka Nowak | `agnieszka.nowak@borealis-logistics.example.com` | Administration | org_admin, event_organizer |
| Borealis Logistics | Piotr Zielinski | `piotr.zielinski@borealis-logistics.example.com` | Administration | finance_approver |
| Borealis Logistics | Marek Wojcik | `marek.wojcik@borealis-logistics.example.com` | Logistics | department_manager (own dept), office_manager |

All other people in the JSON files are plain employees (same password).

## What the seed creates besides master data

- Atlas: monthly all-hands and weekly engineering sync (recurring series), a published training
  with RSVPs, a team building waiting for approval with its room booking and a 45 000 UAH budget
  request, a published team lunch with an open group food order, a draft corporate party, several
  room bookings, and expense requests in every state (pending, approved, partially approved,
  rejected, draft).
- Borealis: a safety briefing submitted for approval and one expense request.
