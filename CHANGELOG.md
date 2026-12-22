# Changelog

## Unreleased (1.0 candidate, not released)

See `audit/final/FINAL_RELEASE_READINESS.md` for what is and is not verified.

- Password change and reset by e-mail; archive and turnout report for events; CSV import of menus and
  finance requests; notifications, e-mails and Telegram replies in English or Ukrainian (migration 0015).
- Module SDK with lifecycle management, employee offboarding, database migrations 0013 and 0014.
- Web portal and Telegram Mini App screens for all four modules, English and Ukrainian.
- Fixed: double booking after a sharing-mode change, finance refunds and substitutions corrupting
  totals, AI agent not planning on the real platform, n8n workflows failing under the shipped
  settings, restore accepting tampered backups and breaking database ownership, request timeouts
  at 100 concurrent clients.
