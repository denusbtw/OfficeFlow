# ADR-0023: Finance Tax Adapters and Post-Completion Adjustments

**Status:** Proposed / Active  
**Date:** 2026-12-21  
**Extends:** ADR-0007  
**Related Defects:** D-038, D-039, D-040, D-043, D-044

---

## Context

Baseline Finance (`services/platform-api/app/modules/finance/`) models multi-stage approvals, delegations, budgets, and positive-only `ExpenseRecord`s while an `ExpenseRequest` is `APPROVED`. For real-world office operations (Ukrainian, EU, or US entities), three critical accounting gaps block production adoption:

1. **No Tax / VAT Breakdown:** Requests and expense records store a single gross `amount_minor` with no distinction between net cost, tax/VAT rate, tax amount, or tax jurisdiction. Accounting teams cannot export VAT-reclaimable totals or apply country-specific tax rules.
2. **No Post-`COMPLETED` Corrections / Refunds:** `ExpenseRecord` enforces `CheckConstraint("amount_minor > 0")` (`finance/models.py:285`) and rejects writes once `ExpenseRequest.status == 'COMPLETED'` (`finance/service.py:911`). Vendor partial refunds, credit notes, or receipt-correction errors cannot be recorded without mutating closed history or bypassing the system.
3. **Incomplete Visibility:** No estimated-vs-actual variance report (`docs/release-readiness.md:62,136`) and no Admin UI for managing finance policies, categories, or delegations (`docs/release-readiness.md:135`).

## Decision

1. **Pluggable Jurisdiction Tax Adapters (`app/modules/finance/tax.py`):**
   - Introduce a stateless, deterministic `TaxAdapter` protocol keyed by `tax_jurisdiction` (`NONE`, `UA_VAT_20`, `EU_VAT`, `US_SALES_TAX`, extensible via registry).
   - Store explicit integer columns on `ExpenseRequest` (optional estimate) and `ExpenseRecord` (authoritative):
     - `tax_jurisdiction` (`String(32)`, default `"NONE"`)
     - `tax_rate_bps` (`Integer`, basis points e.g. `2000` = 20.00%, `>= 0`)
     - `net_amount_minor` (`Integer`, `>= 0`)
     - `tax_amount_minor` (`Integer`, `>= 0`)
     - Invariant: `amount_minor == net_amount_minor + tax_amount_minor` enforced by DB `CheckConstraint`.
   - Support both tax-inclusive (extract VAT from gross receipt using integer half-up rounding) and tax-exclusive calculation modes; never use floating-point currency math.
   - Continue forbidding implicit cross-currency conversion (`INV-DAT-06`).
2. **Append-Only Post-Completion Adjustments (`finance.expense_adjustments`):**
   - Preserve immutability of `ExpenseRecord` rows and `COMPLETED` requests.
   - Add `POST /api/v1/finance/requests/{id}/adjustments` restricted to `Perm.FINANCE_MANAGE_POLICIES` or `Perm.FINANCE_APPROVE` (excluding the requester for separation of duties).
   - Supported `adjustment_type`: `REFUND` (negative delta), `CORRECTION` (positive or negative delta within policy bounds), `TAX_ADJUSTMENT` (reclassifies net/tax split).
   - Every adjustment records `delta_gross_minor`, `delta_net_minor`, `delta_tax_minor`, `reason`, `reference_no`, `created_by_user_id`, and writes an immutable `audit_events` row (`finance.adjustment_recorded`).
   - Budget utilization and variance reports compute `effective_actual_minor = sum(records) + sum(adjustments)`.
3. **Variance Reporting & Admin UI:**
   - Add `GET /api/v1/finance/reports/variance` returning per-category / per-department `estimated_minor`, `actual_minor`, `adjustments_minor`, `effective_actual_minor`, `net_minor`, `tax_minor`, `variance_minor`, and `variance_percent`.
   - Expose Finance Admin UI screens for Categories, Approval Policies, Delegations, Tax settings, and Variance Reports.

## Consequences

- **Positive:** Real accounting compatibility (UA/EU/US VAT/sales tax), auditable credit notes/refunds without mutating closed ledgers, and complete financial reporting.
- **Negative:** Requires an Alembic migration adding nullable/defaulted tax columns and the `finance.expense_adjustments` table.
- **Backwards Compatibility:** Existing rows default to `tax_jurisdiction='NONE'`, `tax_rate_bps=0`, `net_amount_minor=amount_minor`, `tax_amount_minor=0`, preserving 100% compatibility with existing API clients.
