# Records

Only results that cannot be reproduced from this repository are kept here. A result describes the
commit it names, not later code. Current limitations are in
[docs/release-readiness.md](../docs/release-readiness.md).

| File | Content |
|---|---|
| [AI_EVALUATION_RESULTS.json](AI_EVALUATION_RESULTS.json) | 200 cases against Qwen3 4B in Ollama at `a243e12`: 196 passed, exit code 1 |
| [RAG_EVALUATION_RESULTS.json](RAG_EVALUATION_RESULTS.json) | The 88 knowledge answers of that run |
| [security-review.md](security-review.md) | Internal security review, 22 December 2026 |

The AI service has changed since `a243e12`, so the two evaluation files are not evidence about the
current code.

## Removed records

- [Release records at `3854d9e`](https://github.com/denusbtw/OfficeFlow/tree/3854d9effeb66852bfa0a2e30975fdd74a16ac93/audit/final-release):
  quality matrix of 200 criteria (98 pass, 54 partial, 36 not verified, 10 blocked, 2 fail), defect
  and contradiction matrices, test, deployment, recovery and load results. Ids such as `D-027` in
  the ADRs are rows of those matrices.
- [Earlier audit at `a243e12`](https://github.com/denusbtw/OfficeFlow/tree/a243e1214cdcb902f3b104ded892cc6e35879989/audit)
  and the [implementation diary](https://github.com/denusbtw/OfficeFlow/blob/a243e1214cdcb902f3b104ded892cc6e35879989/docs/implementation-status.md).

## Attribution

OfficeFlow development and verification used AI-assisted tools including Gemini, Claude Code and
OpenAI Codex. The commit history and the removed records preserve provenance. Automated review does
not confer external certification or replace institutional disclosure requirements.
