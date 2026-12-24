# Browser end-to-end tests

Playwright drives the real web app against the real platform API, worker and AI service. Nothing
is mocked inside the browser except one thing in scenario J (the AI calls are routed to a second
AI instance whose LLM is unreachable). Each spec creates its own organization and people through
the public API, so specs are independent, can run in parallel and never touch the demo data.

| Spec | Scenario | What it proves |
|---|---|---|
| `a-corporate-event` | A, Demo 1 | Builder with the Corporate party template, room, budget, invitations; owner and finance approve; organizer sees no Approve button; publish, RSVP, start, complete |
| `b-department-meeting` | B, Demo 2 | Department-only online meeting with no Food or Budget step; no food session or expense request is created; other departments get 404 |
| `c-independent-food` | C, Demo 3 | Food session without an event: two vendors, mixed funding with allowance, shared item, deadline (409 after lock), per-vendor summary, company/employee split adds up |
| `d-resource-conflict` | D | Two browsers book the same room: the second sees the conflict message; 6 concurrent API attempts give exactly one 201 |
| `e-finance-rejection` | E | Two-step approval; requester, peer and out-of-turn approver are refused; rejection needs a comment; nothing proceeds after rejection (no approve, no expense, budget untouched); revise and resubmit |
| `f-ai-assisted-event` | F, Demo 4 | The Demo 4 sentence: the agent asks for missing time and budget, cites the policy, picks the room that fits 15 people, nothing exists before confirmation, then the platform creates the event, booking and expense request awaiting approval |
| `g-module-disabled` | G | Admin turns Food off: navigation, page, builder step and API (403 `module_disabled`) all close; data survives re-enabling |
| `h-cross-tenant` | H, Demo 5 | Organization B ids under A return 404 on every module; lists never leak; the AI never retrieves B's documents |
| `i-provider-failure` | I, Demo 5 | Calendar outage: booking stays `PENDING_EXTERNAL`, conflicts still enforced, other work continues; after the outage the worker syncs it to `CONFIRMED` |
| `j-llm-offline` | J, Demo 5 | LLM down: `/llmz` 503 but `/readyz` 200; a chat turn is recorded as a FAILED run with `llm_error` and no invented answer; the UI says the model is unreachable; knowledge listing, events and bookings keep working |
| `k-mobile-employee` | K, phone | At 390 x 844 with touch: menu navigation, RSVP and a lunch order work, and no page scrolls horizontally |
| `l-account-and-files` | L, self-service | The language picked in the browser is used for notifications; a changed password ends the other session; a menu CSV is checked, refused by line, then imported; a finished event is archived and found again |
| `l-reschedule` | L, reschedule | An organizer moves a published event from its page |
| `m-visual-a11y-v1` | M | Screenshots and axe checks of the main pages; no serious or critical violation |
| `n-invoice` | N | An invoice can be reconciled only after it was approved and paid |
| `o-office-map` | O | A desk is picked on the office map with the keyboard and booked; the map then shows it as busy |

## Running

Start the stack (local processes, see the root README; or `COMPOSE_PROFILES=ai make up`), then:

```bash
cd tests/e2e
npm ci
CHROME=/usr/bin/google-chrome npx playwright test        # or omit CHROME after `npx playwright install chromium`
npx playwright show-report                               # HTML report; traces are kept for failures
```

| Variable | Default | Meaning |
|---|---|---|
| `E2E_BASE_URL` | `http://localhost:5173` | Web app; its `/api/v1` must reach the platform and AI service (the Vite dev proxy or the nginx image do) |
| `E2E_AI_OFFLINE_URL` | `http://localhost:8101` | AI instance for scenario J; J is skipped if it is not running |
| `E2E_WORKERS` | `2` | Parallel workers |
| `CHROME` | bundled Chromium | Browser executable |

Requirements on the stack: the AI service uses the labelled deterministic test model
(`LLM_PROVIDER=fake`, so answers are reproducible), the platform worker is running (scenario I
needs it to retry calendar sync), and for local HTTP `OFFICEFLOW_COOKIE_SECURE=false`.

Scenario J's instance:

```bash
cd services/ai-agent
AI_DATABASE_URL=... LLM_PROVIDER=ollama LLM_BASE_URL=http://127.0.0.1:9 LLM_TIMEOUT=3 \
  EMBEDDING_PROVIDER=fake EMBEDDING_DIMENSION=256 uv run uvicorn app.main:app --port 8101
```

It shares the database with the main AI instance; only the model endpoint is unreachable.

## In CI

`.github/workflows/e2e.yml` builds the Compose stack, starts the offline-model instance for
scenario J and runs the suite weekly, manually, on pull requests from `release/*` and `reengineering/*` branches and on any
pull request labelled `run-e2e`.
