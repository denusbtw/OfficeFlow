# License and Dependency Review — OfficeFlow 1.0

- **Baseline Commit:** `59350dd51e0ca949ffd8f5f5d10168f9043a3a93`
- **Branch:** `release/officeflow-v1-final-candidate`
- **Date:** 2026-12-22

## 1. Repository License Status (Open Blocker — Owner Decision Required)

The repository root does **not** currently contain a `LICENSE` file. Per project governance (Mission Section 29), engineering agents do not unilaterally assign copyright/licensing terms without explicit rights-holder authorization.

A concise comparison of **Apache-2.0 (Recommended)**, **MIT**, and **AGPL-3.0-only** has been authored in [docs/licensing-decision.md](../../docs/licensing-decision.md). Once the project owner authorizes a license, adding `LICENSE` (and `NOTICE` for Apache-2.0) and SPDX metadata in `pyproject.toml` / `package.json` takes minutes and immediately closes `DC-01`.

## 2. Automated Dependency License Audit

All runtime and development dependencies across all three codebases were audited against OSI-approved licenses:

| Component | Packages Audited | Non-OSI / Incompatible | Audit Command | Result |
|---|---:|---:|---|---|
| `services/platform-api` | 50 | 0 | `importlib.metadata` OSI license allowlist | PASS |
| `services/ai-agent` | 81 | 0 | `importlib.metadata` OSI license allowlist | PASS |
| `apps/web` (`package-lock.json`) | 288 | 0 | Node SPDX lockfile verifier | PASS |
| `apps/web` security audit | 288 | 0 vulnerabilities | `npm audit --audit-level=moderate` | PASS |

## 3. Third-Party Runtime Boundary Notice

- **n8n (`n8nio/n8n:3.5.6`)**: Ships under the **Sustainable Use License (SUL)**, which is **not** an OSI-approved open-source license. OfficeFlow isolates n8n strictly behind the optional `--profile automation` Docker Compose profile and standard outbound webhooks; OfficeFlow Core and all four business modules operate completely without n8n. See [docs/n8n-licensing.md](../../docs/n8n-licensing.md).
- **Ollama / Local LLM Weights**: Optional external inference runtime; model weights (e.g., Qwen3 Apache-2.0, mxbai-embed-large Apache-2.0) are managed independently by the operator outside the OfficeFlow codebase.
- **PostgreSQL + pgvector**: PostgreSQL License (OSI-approved, permissive).
