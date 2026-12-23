# ADR-0007: Finance requests and approval policies

Status: accepted, 2026-12-09

## Money

- Amounts are `BIGINT` minor units plus an explicit ISO 4217 code. The API takes
  and returns `*_amount_minor` integers; fractional values are rejected.
- Reports group by currency; amounts in different currencies are never summed.
  There is no conversion; an expense in another currency than its request is
  refused.
- Distinguished amounts: estimated (requester), approved (fixed at final
  approval), committed (approved and not completed), actual (sum of expense
  records). Approval is not payment; OfficeFlow records spending, it does not
  move money.

## Policies

- A policy matches by currency, amount band `[min, max)`, optional category and
  department. The active match with the highest priority wins; priorities are
  unique per organization.
- Steps are `(role, scope)`. `ORGANIZATION` requires an org-wide holder of the
  role; `REQUEST_DEPARTMENT` also accepts a holder scoped to the request's
  department. Only roles carrying `finance.approve` can be steps.
- No match → built-in fallback: one `org_admin` step. Documented rather than
  hidden; organizations should configure policies.
- Submission snapshots the steps into `approval_steps` with a round number.
  Policy edits or deactivation never change a request in flight; revisions after
  rejection start a new round and keep the old one as history.
- Thresholds and steps of a policy are immutable; to change them, create a new
  policy and deactivate the old one.

## Safety rules

- No self-approval by default (`allow_self_approval=false`), including through a
  delegation of the requester's own authority.
- Distinct approvers per round by default: one person (or the person they act
  for) cannot approve two steps.
- Submit fails with `no_eligible_approver` when nobody could approve the first
  step, so requests cannot get stuck silently.
- Delegation: an approver grants their authority to a member for a time window;
  decisions record both `decided_by` and `on_behalf_of`. Revocable.
- By default, pending amounts describe the approval pipeline. To reserve on submission,
  PATCH /api/v1/modules/finance with settings.enforce_budgets and settings.reserve_pending
  both true. Preserve other organization settings when updating the module.
  Pending and partially approved requests then count once at their estimate. Approval
  replaces that amount with the approved commitment. Rejection and cancellation release it.
  Used funds equal reserved estimates plus the larger of approved and net actual per open
  commitment plus completed net actuals. Remaining equals allocation minus used. The
  actual column overlaps open commitments and must not be added again. Amounts are
  integer minor units and each budget matches its own currency and period.
- Budgets are checked at final approval with the matching budget rows locked
  (`FOR UPDATE`), so concurrent approvals cannot overshoot. Tested with four
  parallel approvals against one budget.
- Expense records: overspend above the approved amount (plus configurable
  tolerance) is refused; `external_ref` (invoice number) is unique per tenant and
  `Idempotency-Key` is supported, so a retried integration call cannot record an
  expense twice.
- Invoices of a purchase request: an approved invoice reserves its amount, a paid one
  records the expense (`external_ref = invoice:<id>`), so the payment is entered once.
  A request with an open invoice can be neither cancelled nor completed.
- A payout stores the amount it covered (`paid_out_minor`). `owed_minor` is what was
  spent since; a payout can be reconciled only when nothing is owed.
- Nobody approves, pays, adjusts or reconciles the money of their own request.
- The tax snapshot follows the amount until the final decision; afterwards only finance
  can replace it. It records the rule and version it was calculated with.
- An AI agent will never hold approval authority: approval requires an
  authenticated human session with a matching role or delegation.

## State machine

See the docstrings of `app/modules/finance/service.py` (requests) and `invoices.py`. `SUBMITTED` from the spec
is not modelled because submission and step creation are one transaction.
