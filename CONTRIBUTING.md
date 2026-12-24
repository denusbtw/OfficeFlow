# Contributing

1. Read `docs/architecture.md` and the ADRs in `docs/adr/`.
2. Set up: `make setup`. Tests need PostgreSQL (`make test`) and pgvector (`make test-ai`).
3. Before opening a pull request: `make lint`, `make test`, `make test-automation`, `make test-ai`,
   `make test-web`. For behaviour changes also run the browser scenarios (`tests/e2e/README.md`).
4. Every fix needs a test that fails without it. Never weaken or delete a test to get green.
5. After an API change run `make contracts` and commit the result.
6. A module never imports another module's ORM models; see `docs/adr/0021-extensible-module-sdk-and-lifecycle.md`.

The project has no license file yet, so the terms for contributions are not settled.
