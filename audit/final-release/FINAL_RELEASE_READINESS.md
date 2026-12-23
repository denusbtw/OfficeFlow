# OfficeFlow 1.0 candidate

**CONDITIONAL** for application revision ca78e806287b8438dcfb4c26e2d54e4d8bb3009d. Suitable for a supervised academic demonstration with seeded data and controlled integrations. Production release remains blocked.

## Implementation

Compose supports core workflows without AI. Finance exposes reserved pending, net outstanding and actual spending. Reservation on submission requires both budget enforcement and the reservation setting. The default approval policy remains compatible. AI migration 0005 persists ingestion leases and recovery attempts. See [architecture decisions](ARCHITECTURE_DECISIONS.md) and [system invariants](SYSTEM_INVARIANTS.md).

## Verification

- [Five CI workflows](TEST_EXECUTION_RESULTS.json) passed. Platform 631, AI 249, automation 41, web 263, browser 16. The five core-only browser cases repeat a subset. Deterministic evaluation passed 200/200.
- [Acceptance](E2E_RESULTS.json) passed 40/40 within the documented scope. [Compose](DEPLOYMENT_RESULTS.json) started ten long-running services. [Recovery](RECOVERY_RESULTS.json) passed populated upgrade and isolated restore with authenticated reads and writes.
- [Ollama](AI_EVALUATION_RESULTS.json) scored 196/200 (84/88 knowledge, 112/112 agent) on a243e1214cdcb902f3b104ded892cc6e35879989. The AI application tree matches the candidate. [RAG results](RAG_EVALUATION_RESULTS.json) include failed responses.
- [Load testing](CONCURRENCY_RESULTS.json) passed seven correctness checks. Resource and booking p95 reached 5.405 s and 7.181 s at 100 clients against a 4 s limit.
- [Quality matrix](QUALITY_MATRIX_200.csv) covers 200 criteria. 98 PASS, 54 PARTIAL, 2 FAIL, 36 NOT VERIFIED, 10 BLOCKED EXTERNAL. A pass applies to the stated scope. Historical results remain separate. [Disposition counts](EXECUTION_STATE.json) summarize defect and contradiction reviews.

See [blockers](REMAINING_BLOCKERS.md) before using live data or providers.
