# ADR-0018: Web frontend and Telegram Mini App

Status: accepted (slice 14)

## Context

OfficeFlow needs a browser UI for every role (employee, HR/event organizer, office
manager, finance approver, administrator) and a Telegram Mini App for the most
frequent employee actions. The platform already authenticates browsers with an
HttpOnly session cookie plus a CSRF token (ADR-0003), scopes every request with
`X-Organization-Id` (ADR-0002) and enforces RBAC on the server (ADR-0004). The AI
service (ADR-0017) reads the same session cookie.

## Decision

- **Stack:** React 19, TypeScript 5.9 (strict), Vite 8, React Router 8,
  TanStack Query 5, no UI kit. Plain CSS with design tokens. Exact dependency
  versions are pinned; `npm audit` is clean at the time of writing.
  TypeScript 7 is not used yet: `openapi-typescript` 7.13 does not run on it.
- **Contract-first types:** `src/api/platform.d.ts` and `src/api/ai.d.ts` are
  generated from `packages/api-contracts/*.json` (`npm run gen:api`). The run
  view of the AI service is free-form JSON in its OpenAPI, so `AiRun`/`Proposal`
  are hand-written and mirror `services/ai-agent/app/agents/service.py`.
- **One origin.** The browser talks only to its own origin: `/api/v1/ai` and
  `/api/v1/knowledge` go to the AI service, the rest of `/api/v1` to the
  platform. Vite's dev proxy does this locally; nginx does it in the image. No
  CORS, no token in JavaScript: the session cookie stays HttpOnly, the CSRF value
  is read from the `of_csrf` cookie and echoed in `X-CSRF-Token` on unsafe methods.
- **Authorization in the UI is a convenience, not a control.** Navigation, tabs
  and buttons are derived from `GET /organizations/current/my-access` and
  `GET /modules`; the server still decides every call, and a 403 renders a
  "no access" state instead of a broken page. Disabled modules disappear from
  navigation and their routes explain why.
- **Server state only in TanStack Query**; no global client store. 4xx answers
  are not retried. A 401 on any call switches the app to the "session expired"
  sign-in screen.
- **Writes that create things** (event builder, booking, food session, expense
  request) send an `Idempotency-Key` that is fixed for the lifetime of the form,
  so a double click or a retry after a timeout does not create duplicates.
  Event edits send `If-Match: "<version>"`; a 412 reloads the event.
- **Time zones and money:** all times are shown and entered in the
  organization's time zone through `Intl`; money is kept in minor units and
  formatted with the organization currency.
- **Event builder** shows only the steps the chosen template's capabilities and
  the enabled modules support, creates the event first, then runs booking, food
  session, expense request, invitations and submit/publish as separate steps and
  reports each step's outcome. A failed step does not roll back the earlier ones;
  the result page says what exists and links to it.
- **AI assistant:** answers show citations and abstentions; a plan is shown as a
  proposal with every planned step, warnings and policy references, and nothing
  is created until the user confirms. Confirmation sends the proposal hash, so a
  changed proposal is refused (409). The deterministic test model is labelled in
  the UI.
- **Mini App** is a second Vite entry (`mini.html`). It sends Telegram's signed
  `initData` to `POST /auth/telegram/mini-app` (verified by the platform, with
  replay protection), then uses the same cookie session and components: upcoming
  events with RSVP, food orders, my bookings and the assistant. Opened outside
  Telegram, or by an unlinked Telegram account, it explains what to do.
- **Accessibility:** native `<dialog>` for modals, labelled controls, a skip
  link, `aria-live` for toasts and chat, visible focus, tables for tabular data.
- **Image:** multi-stage build (Node → nginx, unprivileged, port 8080) with
  CSP (`script-src 'self' https://telegram.org`, `frame-ancestors 'none'`, or
  `https://web.telegram.org` for the Mini App page), `nosniff`, a strict referrer
  policy and immutable caching for hashed assets.

## Consequences

- A new API field appears in the UI only after `npm run gen:api` and a code
  change; type errors point to the places that must change.
- Static RBAC mirrored in the UI can drift from the server; the cost of drift is
  a hidden or a useless button, not an access breach.
- The builder is not transactional across modules. That is deliberate (each
  module owns its data) and visible to the user.
- Not done in this slice: offline support, push notifications in the browser,
  a full Ukrainian translation (English fallback for missing keys), a design
  system review with real users.
