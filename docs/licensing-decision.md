# License: open decision

The repository has no `LICENSE` file, so copyright law gives nobody the right to use, change or
redistribute OfficeFlow. The project owner has to choose; nobody else can.

| Question | Apache-2.0 | MIT | AGPL-3.0-only |
|---|---|---|---|
| Type | Permissive | Permissive | Copyleft, also for use over a network |
| Patent grant | Yes | No | Yes |
| A company may keep its own changes private | Yes | Yes | Only while nobody outside the company uses the service |
| Proprietary modules | Allowed | Allowed | Difficult |

The dependencies allow all three; `scripts/check_licenses.py` checks them in CI. n8n is separate
software under its own license ([n8n-licensing.md](n8n-licensing.md)).

**Recommendation:** Apache-2.0. The product is meant to be self-hosted and extended with private
modules, and the patent grant answers a question companies ask.

After the decision: add `LICENSE` (and `NOTICE` for Apache-2.0) with the name of the copyright
holder, set `license` in both `pyproject.toml` files and `apps/web/package.json`, and update the
README.
