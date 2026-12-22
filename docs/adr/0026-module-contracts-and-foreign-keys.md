# ADR-0026: Module contracts in core, foreign keys between module schemas kept

**Status:** Accepted, implements decision 3 of ADR-0021

## Context

Booking, Finance and Food imported each other's services inside functions (12 places), and Booking
read the tables of Events. The rule against private names did not stop that. The audit also objects
to foreign keys between module schemas (D-027, D-033, AR-16).

## Decision

1. `app/core/contracts.py` declares what modules may ask of each other, in plain values. The owner of
   the data registers an implementation (`facade.py`) in `on_register`. The rule for attaching
   something to an event existed in three copies and is now one function there.
2. `tests/test_module_boundaries.py` refuses any import of another module, any mention of another
   module's table outside the declared foreign keys, and a provider whose signature differs from the
   contract.
3. The five foreign keys stay: booking, finance and food to `events.events`; food to
   `finance.categories` and `finance.expense_requests`.

## Why the foreign keys stay

All modules share one database and one transaction. Four of the five keys are composite with
`organization_id`, so the database itself refuses a reference into another tenant. Dropping them
would remove that protection and allow dangling references, and would gain independence only if a
module moved to its own database, which nobody plans. The test keeps the list from growing unnoticed.

## Consequences

- A module cannot be uninstalled together with its tables while others point at them; archiving works.
- Moving a module to its own service starts with replacing its contract by an HTTP client and dropping
  the keys listed above.
- Audit row AR-16 asks for no foreign keys between schemas, so by its letter it is met only in part.
