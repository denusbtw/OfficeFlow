# Changelog

## Unreleased (1.0 candidate, not released)

Open limitations: [release status](docs/release-readiness.md).

- Fixed: deactivating a person in one organization signed them out of all others; a Telegram Mini App
  sign-in failed when a second profile was selected; saving an event after a conflict overwrote the
  other person's change; editing an order before it had loaded dropped its lines; cancelling an
  assistant run could mark an executed plan as cancelled.
- Budgets that differ only in cost center or project can coexist (migration 0025, which also adds
  indexes). Closing a food order after the organization changed its currency answers 409
  `currency_mismatch`.
- Two changes that block each other answer 409 `concurrent_update` instead of 500, and moving
  departments at the same time can no longer create a loop.
- `food.group_submitted` also carries `currency`.
- Buttons of old Telegram messages answer that they expired and send a new menu.
- The first page of the web app loads about a third less JavaScript.

- Core Compose startup no longer requires AI. Optional profiles cover AI, automation, monitoring and mail.
- Finance can reserve budget when submitting a request. Existing organizations retain final-approval checks.
- AI migration 0005 stores ingestion attempts and recovery state. Migration 0004 removed the unused vector index.
- The upgrade drill tests a populated prior revision and an isolated restore.

- Password change and reset by e-mail; archive and turnout report for events; CSV import of menus and
  finance requests; notifications, e-mails and Telegram replies in English or Ukrainian (migration 0015).
- Module SDK with lifecycle management, employee offboarding, database migrations 0013 and 0014.
- Web portal and Telegram Mini App screens for all four modules, English and Ukrainian.
- Fixed: double booking after a sharing-mode change, finance refunds and substitutions corrupting
  totals, AI agent not planning on the real platform, n8n workflows failing under the shipped
  settings, restore accepting tampered backups and breaking database ownership, request timeouts
  at 100 concurrent clients.
