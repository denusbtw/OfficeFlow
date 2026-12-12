# OfficeFlow web app and Telegram Mini App

React 19 + TypeScript + Vite. Design: [ADR-0018](../../docs/adr/0018-web-frontend.md).

```bash
npm ci
npm run dev          # http://localhost:5173 (proxies /api/v1 to :8000 and /api/v1/ai, /api/v1/knowledge to :8100)
npm test             # vitest + Testing Library (jsdom, mocked fetch)
npm run typecheck
npm run build        # dist/index.html (app) and dist/mini.html (Telegram Mini App)
npm run gen:api      # regenerate src/api/*.d.ts from packages/api-contracts
```

Run the platform with `OFFICEFLOW_COOKIE_SECURE=false` when serving over plain
HTTP on localhost, otherwise the browser drops the session cookie.

Upstreams for the dev server: `OFFICEFLOW_API_URL` (default `http://127.0.0.1:8000`)
and `OFFICEFLOW_AI_URL` (default `http://127.0.0.1:8100`).

Live smoke against running backends (signup → organization → department → room →
booking → event through the builder → AI question → integrations → sign out):

```bash
BASE=http://localhost:5173 node scripts/live-smoke.mjs
```

## Layout

```
src/api/        fetch client (cookie session, CSRF, organization header), generated types
src/app/        session/permissions/modules state, time-zone helpers
src/i18n/       en (complete) and uk (partial, falls back to en)
src/ui/         components: buttons, fields, dialog, toasts, tabs, states
src/layout/     app shell and permission-aware navigation
src/pages/      dashboard, events (list, builder, detail), resources, food, finance,
                ai (assistant + knowledge), activity, admin, integrations, account, auth
src/mini/       Telegram Mini App
src/test/       fetch mock, fixtures and tests
```

## Telegram Mini App

Set `OFFICEFLOW_TELEGRAM_MINI_APP_URL=https://<your host>/mini.html` on the platform
and configure the same URL for the bot in BotFather. The page must be served over
HTTPS. The user must have linked Telegram in **Account → Telegram** first.
