# Ten-minute demonstration (spec 36)

Two ways to show each demo: **live** in the browser with the seeded companies, or **recorded**
by running the matching Playwright scenario (`npx playwright test specs/<file> --headed`, or open
its trace with `npx playwright show-report` after a run). The scenarios create their own data,
so they also work on an empty database.

## Preparation (before the audience arrives)

```bash
make up            # or the local processes from the README; the AI service with LLM_PROVIDER=fake
make seed          # Atlas Digital (DEMO) and Borealis Logistics (DEMO)
```

Password for every demo login: `Demo-Password-2026!` (`data/README.md`). Open four browser
profiles (or separate private windows) so several people can be signed in at once:

| Window | Login | Role |
|---|---|---|
| 1 | `oksana.bondar@atlas-digital.example.com` | HR organizer and HR department manager |
| 2 | `iryna.melnyk@atlas-digital.example.com` | administrator (approves events) |
| 3 | `andrii.savchuk@atlas-digital.example.com` | finance approver |
| 4 | `sofiia.tkachenko@atlas-digital.example.com` | Engineering employee |

For Demo 5 also keep `agnieszka.nowak@borealis-logistics.example.com` (the other company) ready,
and, for the LLM part, the second AI instance from `tests/e2e/README.md`.

Say once, at the start: the companies are synthetic; the AI runs a labelled deterministic test
model ("Test mode" in the UI), because no GPU is available here; with Ollama the same flow uses a
real model.

## Script

| Time | Demo | Show | Automated twin |
|---|---|---|---|
| 0:00 to 0:45 | Intro | Dashboard as Oksana: one platform, modules per company, roles decide navigation | |
| 0:45 to 3:15 | 1. Corporate event | Events, New event, template "Corporate party": capacity 20, Conference Hall (availability shown), budget in "Team events", invite departments. Save and submit: Oksana gets no Approve button on her own event. Window 2: Iryna approves the event; window 3: Andrii approves the expense (the policy decides how many steps; Finance shows whose turn it is). Oksana publishes. Window 4: Sofiia answers "Going". Back in window 1: participants and RSVP counts; open a food session for the event; Start, Complete | `a-corporate-event.spec.ts` |
| 3:15 to 4:00 | 2. Department meeting | New event, "Department meeting": the builder has no Food or Budget steps; online link, publish. Another department cannot open it | `b-department-meeting.spec.ts` |
| 4:00 to 5:30 | 3. Group lunch | Food, New food order without an event: two vendors (Pizza Napoli, Smachno Bistro), mixed funding with allowance, deadline. Employee orders two items and shares a drink with a colleague. Close ordering: late change refused. Summary: totals per vendor, company and employee shares | `c-independent-food.spec.ts` |
| 5:30 to 7:45 | 4. AI agent | Assistant as Oksana, paste: "Organize a team-building event for 15 colleagues next Friday, find a suitable room, check company policies, and prepare an estimated budget." The agent asks for the start time and the budget instead of guessing. Answer "at 15:00, budget 12000 UAH". The proposal names the room that fits 15, cites the policy document, shows the budget; nothing exists yet (show Events). Confirm: the event and the expense request now exist and wait for human approval, Oksana's confirmation did not approve them | `f-ai-assisted-event.spec.ts` |
| 7:45 to 9:30 | 5. Security and failures | (a) Employee opens Admin: not in navigation; the URL shows no access. (b) Paste a Borealis event URL into an Atlas window: "not found", nothing leaks; Borealis policies never appear in Atlas answers. (c) Two windows book the same room and time: the second gets the conflict message. (d) Calendar outage: booking shows pending, then confirms after recovery. (e) AI instance without a model: the assistant says the model is unreachable while events and bookings keep working | `h-cross-tenant`, `d-resource-conflict`, `i-provider-failure`, `j-llm-offline` |
| 9:30 to 10:00 | Close | Activity log shows who did what; tests: 11 browser scenarios, about 300 unit and integration tests, all green | `docs/testing.md` |

Fallbacks: if a live step fails, run the matching spec headed (each takes 2 to 20 seconds) or
show the HTML report from the last run. Parts (d) and (e) of Demo 5 need setup that is easier to
show from the specs than live: (d) uses the mock calendar's outage switch, (e) a second AI
instance.

## What not to claim

- No real company uses it; no measured savings.
- The AI quality with a real local model has not been evaluated yet.
- Google Calendar, Telegram and e-mail were shown against local mocks, not the real services.
- Kubernetes was validated by templates and schema checks, not by a cluster install.
