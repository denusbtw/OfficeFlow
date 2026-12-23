# Changelog

## Unreleased (1.0 candidate, not released)

See [release evidence](audit/final-release/FINAL_RELEASE_READINESS.md).
The 1.0 designation describes the product candidate. Package build versions and
the /api/v1 compatibility boundary evolve independently.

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
