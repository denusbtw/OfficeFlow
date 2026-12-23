# Open-Source Licensing Decision Note — OfficeFlow 1.0

> **Status:** Awaiting project owner authorization.
> Per engineering governance, no root `LICENSE` file has been unilaterally committed without explicit rights-holder approval.

## Why This Is a Release Blocker

Without a root `LICENSE` file (and SPDX headers / `NOTICE` where applicable), default copyright law applies: third-party adopters and contributors receive **no legal right** to self-host, modify, redistribute, or build custom modules on top of OfficeFlow. Resolving this decision is a mandatory gate (`DC-01`) before publishing OfficeFlow 1.0 as open source.

## Candidate Licenses Compared

| Criterion | **Apache-2.0 (Recommended)** | **MIT** | **AGPL-3.0-only** |
|---|---|---|---|
| Permissive vs. Copyleft | Permissive | Permissive | Strong network copyleft |
| Explicit Patent Grant & Retaliation | **Yes** (protects corporate self-hosters & contributors) | No | Yes |
| Private internal customization by ~100-employee companies | Allowed without publishing internal forks | Allowed | Allowed internally; network-exposed modifications to third parties must be open-sourced |
| Commercial / third-party module ecosystem | Encourages both open and proprietary company modules | Encourages both | Friction for companies with proprietary HR/finance integrations |
| Compatibility with existing dependencies | 100% compatible with all verified Python & npm dependencies (MIT, Apache-2.0, BSD, ISC, MPL-2.0, LGPL) | 100% compatible | Compatible with permissive deps; requires care with LGPL/MPL notices |
| Attribution & NOTICE file | Structured `NOTICE` support for trademark & attribution clarity | Simple single-file notice | Requires source-offer mechanism in UI/API |

## Recommendation

**Adopt Apache-2.0** for the OfficeFlow codebase:
1. Matches the canonical product vision: an open-source, self-hosted, developer-extensible modular workplace automation platform where organizations own their infrastructure and can customize source code or build private internal modules without legal friction.
2. Provides an explicit patent license and contributor clarity that enterprise legal reviewers expect (unlike MIT).
3. Clearly separates the Apache-2.0 OfficeFlow codebase from optional third-party runtimes such as `n8nio/n8n` (which ships under its own Sustainable Use License — see [docs/n8n-licensing.md](n8n-licensing.md)).

## Required Owner Action

1. Confirm the chosen license (`Apache-2.0`, `MIT`, or `AGPL-3.0-only`) and copyright holder string (e.g. `Copyright (c) 2026 OfficeFlow Contributors` or specific legal entity/author name).
2. Once authorized, run:
   - Add root `LICENSE` (and `NOTICE` for Apache-2.0).
   - Add `license = "Apache-2.0"` (or chosen SPDX ID) to `services/platform-api/pyproject.toml`, `services/ai-agent/pyproject.toml`, and `apps/web/package.json`.
   - Update `README.md` license badge and section.
