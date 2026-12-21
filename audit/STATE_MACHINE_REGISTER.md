# OfficeFlow State Machine Register

**Baseline Commit:** `cb59e7813165b5b5b93f422aae2f6a71c83a42c8`

Formal specification of all 11 lifecycle state machines across `platform-api` and `ai-agent`, including legal transitions, guards, forbidden transitions, and transactional/outbox side effects.

---

## 1. Event (`events.events.status`)

**Source:** `services/platform-api/app/modules/events/state.py:7-41`

```mermaid
stateDiagram-v2
    [*] --> DRAFT
    DRAFT --> PENDING_APPROVAL: submit (approval required)
    DRAFT --> SCHEDULED: publish (no approval required)
    DRAFT --> CANCELLED: cancel
    PENDING_APPROVAL --> APPROVED: approve
    PENDING_APPROVAL --> REJECTED: reject
    PENDING_APPROVAL --> CANCELLED: cancel
    REJECTED --> DRAFT: revise
    APPROVED --> SCHEDULED: publish
    APPROVED --> CANCELLED: cancel
    SCHEDULED --> ACTIVE: start
    SCHEDULED --> CANCELLED: cancel
    ACTIVE --> COMPLETED: complete
    ACTIVE --> CANCELLED: cancel
    COMPLETED --> [*]
    CANCELLED --> [*]
```

| From | Action | To | Guard | Side Effects |
|---|---|---|---|---|
| `DRAFT` | `submit` | `PENDING_APPROVAL` | Approval required by org/template | Audit `event.submitted`; outbox notify approvers |
| `DRAFT` | `publish` | `SCHEDULED` | Approval NOT required; hybrid has URL | Audit `event.published`; outbox `events.event_published` (webhooks/Telegram/email) |
| `PENDING_APPROVAL` | `approve` | `APPROVED` | Caller has `events.approve` | Audit `event.approved`; notify organizer |
| `PENDING_APPROVAL` | `reject` | `REJECTED` | Caller has `events.approve`; reason recorded | Audit `event.rejected`; notify organizer |
| `REJECTED` | `revise` | `DRAFT` | Organizer or `events.update` | Audit `event.revised` |
| `APPROVED` | `publish` | `SCHEDULED` | Organizer or `events.publish` | Audit `event.published`; outbox `events.event_published` |
| `SCHEDULED` | `start` | `ACTIVE` | Scheduled start reached or organizer | Audit `event.started` |
| `ACTIVE` | `complete` | `COMPLETED` | Organizer or scheduler | Audit `event.completed` (terminal) |
| `DRAFT`, `PENDING_APPROVAL`, `APPROVED`, `SCHEDULED`, `ACTIVE` | `cancel` | `CANCELLED` | Organizer or `events.cancel` | Audit `event.cancelled`; outbox `events.event_cancelled` -> cascades cancel to linked bookings, food sessions, and cancellable finance requests |

**Forbidden transitions:** Any transition out of `COMPLETED` or `CANCELLED`; `REJECTED -> SCHEDULED` (must `revise` to `DRAFT` first); `DRAFT -> ACTIVE`/`COMPLETED` skipping `SCHEDULED`.

---

## 2. Booking (`booking.bookings.status`)

**Source:** `services/platform-api/app/modules/booking/models.py:71-110`, `booking/service.py`, `booking/sync.py`

```mermaid
stateDiagram-v2
    [*] --> CONFIRMED: create (INTERNAL / MIRROR)
    [*] --> PENDING_EXTERNAL: create (EXTERNAL mode)
    PENDING_EXTERNAL --> CONFIRMED: external sync accepted
    PENDING_EXTERNAL --> REJECTED: external calendar conflict
    PENDING_EXTERNAL --> SYNC_ERROR: external API exhausted/failed
    PENDING_EXTERNAL --> CANCELLED: cancel
    CONFIRMED --> SYNC_ERROR: mirror push failed
    CONFIRMED --> CANCELLED: cancel
    SYNC_ERROR --> CONFIRMED: retry sync succeeded
    SYNC_ERROR --> CANCELLED: cancel / resolve
    REJECTED --> [*]
    CANCELLED --> [*]
```

| From | Trigger | To | Guard / Lock | Side Effects |
|---|---|---|---|---|
| `[*]` | create (`INTERNAL`/`MIRROR`) | `CONFIRMED` | GiST `ex_bookings_no_overlap` passes | Audit `booking.created`; if `MIRROR`, enqueue calendar push |
| `[*]` | create (`EXTERNAL`) | `PENDING_EXTERNAL` | GiST exclusion holds slot immediately | Enqueue external provider booking creation |
| `PENDING_EXTERNAL` | sync ok | `CONFIRMED` | Provider confirms event ID | Sets `external_event_id`, `external_sync='SYNCED'` |
| `PENDING_EXTERNAL` | sync conflict | `REJECTED` | Provider reports busy slot | Releases GiST exclusion lock; creates `CalendarSyncIssue(OPEN)` |
| `PENDING_EXTERNAL` / `CONFIRMED` | sync failure | `SYNC_ERROR` | Provider unavailable/auth error | **Keeps GiST exclusion lock** to prevent double-booking; creates `CalendarSyncIssue(OPEN)` |
| `SYNC_ERROR` | sync retry ok | `CONFIRMED` | Provider confirms match | Resolves `CalendarSyncIssue`; `external_sync='SYNCED'` |
| `CONFIRMED`, `PENDING_EXTERNAL`, `SYNC_ERROR` | cancel | `CANCELLED` | Owner, resource admin, or event cancel cascade | Releases GiST exclusion lock; enqueues external calendar delete if `external_event_id` set |

**Forbidden transitions:** Re-opening `CANCELLED` or `REJECTED`; releasing GiST exclusion while in `SYNC_ERROR` or `PENDING_EXTERNAL`.

---

## 3. FoodSession (`food.sessions.status`)

**Source:** `services/platform-api/app/modules/food/models.py:21-29`, `food/service.py`

```mermaid
stateDiagram-v2
    [*] --> OPEN
    OPEN --> LOCKED: lock (manual or deadline job)
    OPEN --> CANCELLED: cancel
    LOCKED --> PENDING_APPROVAL: submit_for_approval (company funding > 0 & finance enabled)
    LOCKED --> READY_FOR_SUBMISSION: finalize (no finance approval needed)
    LOCKED --> CANCELLED: cancel
    PENDING_APPROVAL --> READY_FOR_SUBMISSION: linked finance request APPROVED
    PENDING_APPROVAL --> CANCELLED: cancel or finance REJECTED
    READY_FOR_SUBMISSION --> SUBMITTED: submit_to_vendors
    READY_FOR_SUBMISSION --> CANCELLED: cancel
    SUBMITTED --> COMPLETED: all active fulfillment groups DELIVERED
    SUBMITTED --> CANCELLED: cancel (before delivery)
    COMPLETED --> [*]
    CANCELLED --> [*]
```

| From | Action | To | Guard | Side Effects |
|---|---|---|---|---|
| `OPEN` | `lock` | `LOCKED` | Organizer, `food.manage_session`, or deadline scheduler | Evaluates vendor eligibility (`FulfillmentGroup`), snapshots delivery fees (target fix D-032); rejects further order mutations (`409`) |
| `LOCKED` | `request_approval` | `PENDING_APPROVAL` | Company-funded amount > 0 & finance category linked | Creates linked `ExpenseRequest` via Finance service facade |
| `LOCKED` / `PENDING_APPROVAL` | approve / bypass | `READY_FOR_SUBMISSION` | Finance request `APPROVED` or employee-only funding | Emits `food.session_ready_for_submission` |
| `READY_FOR_SUBMISSION` | `submit` | `SUBMITTED` | At least one eligible non-dropped vendor group | Transitions eligible groups to `SUBMITTED`; emits `food.session_submitted` (triggers n8n procurement workflow) |
| `SUBMITTED` | `complete` | `COMPLETED` | All non-dropped fulfillment groups delivered | Audit `food.session_completed` |
| Any non-terminal | `cancel` | `CANCELLED` | Organizer or `food.manage_session` | Cancels linked cancellable `ExpenseRequest` via Finance facade; emits `food.session_cancelled` |

**Forbidden transitions:** Mutating `OrderLine`/`SharedItem` after `OPEN`; transitioning out of `COMPLETED` or `CANCELLED`; submitting when all vendor groups are `INELIGIBLE`/`DROPPED`.

---

## 4. FulfillmentGroup (`food.fulfillment_groups.status`)

**Source:** `services/platform-api/app/modules/food/models.py:30-38`, `food/service.py`

```mermaid
stateDiagram-v2
    [*] --> PENDING: created on session lock (eligible)
    [*] --> INELIGIBLE: created on session lock (below min_order)
    INELIGIBLE --> DROPPED: organizer drops vendor
    INELIGIBLE --> PENDING: organizer overrides eligibility
    PENDING --> DROPPED: organizer drops vendor
    PENDING --> SUBMITTED: session submitted to vendor
    SUBMITTED --> CONFIRMED: vendor confirms order
    SUBMITTED --> FAILED: vendor submission fails
    CONFIRMED --> DELIVERED: marked delivered
    CONFIRMED --> FAILED: delivery failed
    DROPPED --> [*]
    DELIVERED --> [*]
    FAILED --> [*]
```

**Forbidden transitions:** `INELIGIBLE -> SUBMITTED` without explicit override or dropping; reviving `DROPPED` or `DELIVERED` groups; modifying quantities after `SUBMITTED`.

---

## 5. ExpenseRequest (`finance.expense_requests.status`)

**Source:** `services/platform-api/app/modules/finance/models.py:26-34`, `finance/service.py:7-11`

```mermaid
stateDiagram-v2
    [*] --> DRAFT
    DRAFT --> PENDING_APPROVAL: submit (policy matched)
    DRAFT --> CANCELLED: cancel
    PENDING_APPROVAL --> PARTIALLY_APPROVED: step N approved (more steps remain)
    PENDING_APPROVAL --> APPROVED: final step approved
    PENDING_APPROVAL --> REJECTED: step rejected
    PENDING_APPROVAL --> CANCELLED: cancel
    PARTIALLY_APPROVED --> PARTIALLY_APPROVED: intermediate step approved
    PARTIALLY_APPROVED --> APPROVED: final step approved
    PARTIALLY_APPROVED --> REJECTED: step rejected
    PARTIALLY_APPROVED --> CANCELLED: cancel
    REJECTED --> DRAFT: revise (new approval round)
    APPROVED --> COMPLETED: complete (>=1 ExpenseRecord)
    APPROVED --> CANCELLED: cancel (0 ExpenseRecords only)
    COMPLETED --> [*]
    CANCELLED --> [*]
```

| From | Action | To | Guard | Side Effects |
|---|---|---|---|---|
| `DRAFT` | `submit` | `PENDING_APPROVAL` | Matching `ApprovalPolicy` exists | Materializes `ApprovalStep` rows (first `PENDING`, rest `WAITING`); notifies step-1 approvers |
| `PENDING_APPROVAL` / `PARTIALLY_APPROVED` | `approve` | `PARTIALLY_APPROVED` or `APPROVED` | Caller eligible (direct role/scope or valid `Delegation`), NOT requester, step is `PENDING` | Advances next step to `PENDING`; if last step, emits `finance.request_approved` (unblocks linked FoodSession) |
| `PENDING_APPROVAL` / `PARTIALLY_APPROVED` | `reject` | `REJECTED` | Eligible approver, reason provided | Marks remaining `WAITING` steps `SKIPPED`; emits `finance.request_rejected` |
| `REJECTED` | `revise` | `DRAFT` | Requester only | Increments `round` on next submit |
| `APPROVED` | `complete` | `COMPLETED` | `>= 1` `ExpenseRecord` recorded within overspend tolerance | Locks normal expense recording; post-completion corrections use append-only `ExpenseAdjustment` (ADR-0023) |
| `DRAFT`..`APPROVED` | `cancel` | `CANCELLED` | Requester, `finance.manage_policies`, or cascade; **forbidden if `APPROVED` already has `ExpenseRecord`** | Marks `PENDING`/`WAITING` steps `SKIPPED`; audit `finance.request_cancelled` |

**Forbidden transitions:** Self-approval; out-of-order step approval; cancelling `APPROVED` request once any `ExpenseRecord` exists; cancelling `COMPLETED`.

---

## 6. ModuleLifecycle (`core.module_configurations.lifecycle_state` — Target ADR-0021)

**Source:** Baseline boolean `enabled` (`core/models.py:224-239`) -> Target explicit lifecycle (`ADR-0021`).

```mermaid
stateDiagram-v2
    [*] --> INSTALLED: module registered in platform
    INSTALLED --> ENABLED: enable (dependencies ENABLED)
    ENABLED --> DISABLED: disable (no ENABLED dependents)
    DISABLED --> ENABLED: re-enable (dependencies ENABLED; data preserved)
    DISABLED --> ARCHIVED: archive/uninstall (retention policy)
    ARCHIVED --> [*]
```

**Forbidden transitions:** `ENABLED -> ARCHIVED` directly (must disable first); enabling when any `depends_on` module is not `ENABLED`; disabling when any dependent module is `ENABLED`.

---

## 7. Invitation (`core.invitations.status`)

**Source:** `services/platform-api/app/core/models.py:189-215`

```mermaid
stateDiagram-v2
    [*] --> PENDING: admin creates invitation (expires_at set)
    PENDING --> ACCEPTED: invitee accepts before expires_at
    PENDING --> REVOKED: admin revokes invitation
    PENDING --> EXPIRED: now > expires_at (target sweep / logical guard)
    ACCEPTED --> [*]
    REVOKED --> [*]
    EXPIRED --> [*]
```

**Guards & Side Effects:** Partial unique index prevents duplicate `PENDING` invitations for `(organization_id, lower(email))`. Accepting creates `Membership(ACTIVE)` + initial `RoleAssignment`s atomically and audits `invitation.accepted`.

**Forbidden transitions:** Accepting an expired, already `ACCEPTED`, or `REVOKED` invitation; revoking an `ACCEPTED` invitation.

---

## 8. AiRun (`ai.runs.status`)

**Source:** `services/ai-agent/app/models.py:45-57`, `agents/service.py`

```mermaid
stateDiagram-v2
    [*] --> RUNNING: user submits turn
    RUNNING --> ANSWERED: ASSISTANT RAG/direct answer
    RUNNING --> NEEDS_INPUT: AGENT asks clarifying question
    RUNNING --> AWAITING_CONFIRMATION: AGENT creates PENDING Action proposal
    RUNNING --> FAILED: LLM timeout / busy / malformed / tool error
    NEEDS_INPUT --> RUNNING: user replies (resume LangGraph thread)
    NEEDS_INPUT --> CANCELLED: user cancels run
    AWAITING_CONFIRMATION --> EXECUTING: user confirms with matching proposal_hash
    AWAITING_CONFIRMATION --> REJECTED: user rejects proposal
    AWAITING_CONFIRMATION --> CANCELLED: user cancels run
    AWAITING_CONFIRMATION --> EXPIRED: proposal expires_at elapsed
    EXECUTING --> DONE: all confirmed tool steps completed
    EXECUTING --> FAILED: unrecoverable step execution error
    ANSWERED --> [*]
    DONE --> [*]
    FAILED --> [*]
    REJECTED --> [*]
    CANCELLED --> [*]
    EXPIRED --> [*]
```

**Forbidden transitions:** `RUNNING -> EXECUTING` without `AWAITING_CONFIRMATION`; executing an `EXPIRED`, `REJECTED`, or `CANCELLED` run.

---

## 9. AiAction (`ai.actions.status`)

**Source:** `services/ai-agent/app/models.py:58, 216-239`

```mermaid
stateDiagram-v2
    [*] --> PENDING: proposal generated (expires_at = now + 30m)
    PENDING --> CONFIRMED: caller confirms with exact proposal_hash before expires_at
    PENDING --> REJECTED: caller rejects
    PENDING --> CANCELLED: caller cancels
    PENDING --> EXPIRED: expires_at passed
    CONFIRMED --> EXECUTED: all tool calls succeeded
    CONFIRMED --> FAILED: one or more tool calls failed
    EXECUTED --> [*]
    FAILED --> [*]
    REJECTED --> [*]
    CANCELLED --> [*]
    EXPIRED --> [*]
```

**Forbidden transitions:** Confirming by a different user than `action.user_id`; confirming with mismatched `proposal_hash`; double-executing `EXECUTED` action (enforced via `FOR UPDATE` row lock + idempotency keys).

---

## 10. KnowledgeDocument & DocumentVersion (`knowledge.documents`, `knowledge.document_versions`)

**Source:** `services/ai-agent/app/models.py:40-43, 64-122`, `ingestion/pipeline.py`

```mermaid
stateDiagram-v2
    state "Document (knowledge.documents.status)" as DOC {
        [*] --> ACTIVE: created with first READY version
        ACTIVE --> INACTIVE: deactivate (excluded from RAG)
        INACTIVE --> ACTIVE: reactivate
        ACTIVE --> ARCHIVED: soft-archive (target D-049)
        INACTIVE --> ARCHIVED: soft-archive (target D-049)
    }
    state "DocumentVersion (knowledge.document_versions.status)" as VER {
        [*] --> PROCESSING: upload / reindex started
        PROCESSING --> READY: extract + chunk + embed ok (becomes active_version_id)
        PROCESSING --> FAILED: extraction or embedding error (previous active_version_id preserved!)
    }
```

**Key Invariant:** A `FAILED` new version **never** overwrites `Document.active_version_id`; previous `READY` chunks stay searchable until a new version reaches `READY`.

---

## 11. OutboxDelivery (`integration.outbox_deliveries.status`)

**Source:** `services/platform-api/app/core/outbox.py:5-11, 65-86, 170-206`

```mermaid
stateDiagram-v2
    [*] --> PENDING: inserted atomically with domain mutation
    PENDING --> PENDING: transient error & attempts < MAX (next_attempt_at += backoff)
    PENDING --> DELIVERED: consumer succeeded
    PENDING --> DEAD: attempts >= MAX_ATTEMPTS
    DEAD --> PENDING: admin replay via POST /api/v1/outbox/deliveries/{id}/replay
    DELIVERED --> [*]
```

**Forbidden transitions:** Replaying a `DELIVERED` delivery; silent deletion of `DEAD` deliveries before retention/operator acknowledgement.
