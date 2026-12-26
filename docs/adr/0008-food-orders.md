# ADR-0008: Food orders, shared items and vendor eligibility

Status: accepted, 2026-12-09

## Decisions

- **Money split without floats.** Shared items and delivery fees are split with
  the largest-remainder method on integer minor units
  (`app/modules/food/allocation.py`). Parts always sum to the total; leftover
  units go to the largest remainders, ties broken by sorted user id, so results
  are reproducible. A pizza of 100.00 for three people is 33.34 / 33.33 / 33.33.
  A randomised test checks the invariants on 2000 cases.
- **Delivery fee** of a vendor is split over that vendor's participants in
  proportion to what each ordered from it.
- **Prices are snapshotted** when a line or shared item is added; later menu
  changes affect only new selections.
- **One fulfillment group per vendor.** Multi-vendor sessions never pretend to be
  one delivery; each group is submitted, confirmed and delivered on its own.
- **Vendor threshold is optional and explicit.** Denominator = distinct people
  with at least one item in the session; numerator = those with at least one item
  from the vendor; eligible if `numerator*100 >= threshold*denominator`. A vendor
  below its minimum order value is ineligible too. Ineligible groups are never
  removed automatically: the organizer must drop them (affected people are
  notified) or keep them (audited). If no vendor qualifies, every group waits for
  that decision.
- **Funding:** COMPANY, EMPLOYEE, or MIXED with a per-person company allowance.
  When the company share is positive and the session names a finance category,
  finalizing creates and submits a finance expense request; its final decision
  moves the session to READY_FOR_SUBMISSION (approved) or back to LOCKED
  (rejected), in the same transaction, through an in-process domain event.
- **External ordering:** MANUAL vendors are ordered by a person, who records the
  confirmation; SIMULATED vendors are confirmed by a demo outbox consumer with a
  deterministic reference. No real provider (Glovo, Bolt Food, etc.) is
  integrated, and none is claimed.
- **CSV export** per vendor group for manual ordering; cell values starting with
  `= + - @` are prefixed to prevent spreadsheet formula injection. Dietary and other
  notes of the participants are in the `notes` column, without names.
- **Substitutions** change the shares of those who ordered the replaced item. Nobody
  is charged for a vendor whose group FAILED.
- **Money at the vendor.** A group is submitted only within the amount Finance approved,
  and the linked request cannot be cancelled once the order is SUBMITTED. If Finance could
  not record the final expense, the session says so in `status_reason`.

## Not done

Menu modifiers, dietary filtering in sessions, per-person payment collection,
automatic locking at the deadline (needs a scheduler: closing is manual, but
ordering is refused after the deadline).
