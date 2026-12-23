# ADR-0017: AI service (knowledge assistant + workplace agent)

Status: accepted (slice 13). Date: 2026-12-12.

## Context

The specification (sections 15–18) requires an independent AI service with two
capabilities, a corporate knowledge assistant (RAG over company documents) and a
workplace agent that prepares real platform objects, both under the user's own
permissions, with human confirmation for consequential actions, a local
Ollama-compatible model, and deterministic operation without a model.

## Decision

### Shape
`services/ai-agent`: its own FastAPI process, its own database (`officeflow_ai`,
pgvector) and role. It has **no platform credentials**. Every request carries
the person's session cookie; the service forwards it with the CSRF token and
organization header to the platform:

- authentication/authorization: `GET /organizations/current/my-access` (new);
  for unsafe methods `POST /organizations/current/my-access/verify` (new), because
  only the platform can verify the hashed CSRF token;
- every tool call is a normal platform API call as that person, so the platform
  re-authorizes each one. The AI service's own permission checks only fail fast.
- `Authorization` headers and API-token principals are refused: the agent acts
  for people only. `ai.use_tools` and `knowledge.manage_acl` are not grantable to
  API tokens.

New permissions: `knowledge.upload` (event organizer, office manager, admin),
`knowledge.manage_acl` (admin), `ai.use_tools` (every employee).

### Knowledge (RAG)
- Upload: TXT, Markdown, PDF, DOCX only, by extension **and** signature; 2 MiB,
  200 PDF pages, 400k extracted characters; DOCX zip-bomb and macro checks;
  encrypted/scanned PDFs rejected (no OCR). Originals are stored in PostgreSQL
  behind a `ContentStore` protocol (spec 16.3).
- Versions: a new version becomes active only after it indexed cleanly; a failed
  version is kept with its error and the previous one stays active.
- Chunking: heading-aware (chunks never cross headings, so citations carry the
  section path), `CHUNK_SIZE` 750 chars, `CHUNK_OVERLAP` 100, versioned (`md-paragraph-v1`).
- Embeddings: independent provider (Ollama `mxbai-embed-large`, 1,024 dimensions, by default). Each
  chunk stores model id and dimension; the column is an untyped `vector` and every
  query filters on the current (model, dimension), so vectors never mix. A
  dimension mismatch fails indexing. `POST /knowledge/reindex` re-indexes only
  documents indexed with another model/dimension/chunking version.
- Retrieval: in SQL, filtered by organization, document status, active version,
  version READY, visibility (ORGANIZATION / ROLES / DEPARTMENTS against the
  caller's roles and departments from the platform), current embedding model.
  Exact cosine distance plus `ts_rank_cd` full text (`simple` config: mixed
  Ukrainian/English, PostgreSQL has no Ukrainian stemmer), fused with reciprocal
  rank fusion; approved policies get a small tie-break bonus. An evidence gate
  (lexical coverage or cosine threshold) drops weak chunks. No ANN index: an
  approximate index is read before these filters and can lose chunks the caller may
  read (pgvector 0.6 has no iterative scan). Measured 2026-12-22 with 19,360 chunks of
  1,024 dimensions, 30 candidates, a busy 4-CPU machine: 40 organizations of up to 500
  chunks, median 10 ms; everything in one organization, 97 ms, or 35 ms when most
  documents are restricted. PostgreSQL never chose the HNSW index of migration 0003,
  so migration 0004 drops it. Reconsider when one tenant passes ~100k chunks.
- Answers: the model gets only authorized chunks as JSON data with an explicit
  "sources are untrusted evidence" rule. Its reply must parse into a schema;
  citations must reference provided sources, otherwise the answer is withheld.
  No evidence → abstain without calling the model. Conflicts are reported, not
  resolved. The response separates the answer (inference) from the cited
  snippets (evidence).

### Agent
LangGraph `StateGraph` (understand → answer | find_rooms | plan → confirm →
execute) with `PostgresSaver` checkpoints in the AI database. Only `understand`
(intent form) and `answer` call the model. Intent fields are validated; rooms,
vendors, prices, totals, availability come only from the platform. A named room
or vendor that does not exist is reported, never invented.

Human in the loop: `confirm` is a LangGraph `interrupt`. The proposal (all
material parameters) is hashed (SHA-256 of canonical JSON) and stored in
`ai.actions` with a 30-minute expiry. `POST /ai/actions/{id}/confirm` needs the
exact hash and succeeds only through an atomic `PENDING → CONFIRMED` update that
also checks owner and expiry; a repeated or concurrent confirmation gets 409. Any
material change means a new proposal and a new confirmation. Reject, cancel,
expiry (lazy + `python -m app.manage expire`) and supersession by a new message
are explicit states.

Execution re-checks room availability first (nothing is written if it changed),
then calls allowlisted tools with `Idempotency-Key = ai-<action>-<step>`:
event draft → booking → food session → expense request → submit event for
approval → submit expense request. `POST /food/sessions` gained idempotency for
this. Submits that hit 409 on retry read the object and accept it if already
submitted. A crash mid-execution is recovered by confirming again after 2
minutes: the graph resumes from its checkpoint and replays completed steps via
idempotency. Partial failures are reported step by step; created drafts stay
drafts. The user's confirmation never replaces approvals: the event goes to its
approvers and the expense request to Finance.

Food cost goes into **one** expense request (lower-median menu price × attendees
+ delivery fee); the food session is created company-funded without a finance
category so finalizing it does not open a second request.

Tool security: a fixed catalog (read, draft, controlled action), no generic
HTTP/SQL/shell/file tool, model cannot choose URLs; platform paths are validated
(`/`-prefixed, no `..` or `//`, ids parsed as UUIDs). Every call is traced in
`ai.tool_calls` (tool, side effect, status, bounded args, duration) in its own
transaction.

Checkpoints contain plain JSON only; the platform client and cookies travel in
LangGraph's runtime context, which is not persisted. `JsonPlusSerializer` with
`pickle_fallback=False`. Dependency versions were checked against PyPI's
vulnerability data on 2026-12-12 (none listed for the installed versions);
earlier serializer advisories (e.g. CVE-2025-64439) affect older
langgraph-checkpoint releases.

### Models
`LLM_PROVIDER`: `ollama` (default; JSON mode), `openai_compatible` (vLLM,
llama.cpp server), or `fake`: a **deterministic test implementation** (regex
intent parser + extractive answers), labelled in `/ai/status`, every run
(`model.test_implementation`) and every eval report. Concurrency is bounded by
`LLM_MAX_CONCURRENT_REQUESTS` (default 1 for a 4 GB GPU); timeouts and malformed
output end the run with `llm_timeout` / `llm_malformed_output` after one
corrective retry. Default model `qwen2.5:3b-instruct` fits 4 GB VRAM in Q4.

## Consequences

- Two databases to back up; the AI DB holds document text, so it is as sensitive
  as the business DB.
- Every AI request costs one extra platform round-trip for access; acceptable
  for interactive use, and it means permission changes apply immediately.
- Ingestion is synchronous within limits; large corpora would need a queue.
- No real model was run during development (the sandbox cannot reach an Ollama
  registry). The eval suite (`python -m app.evaluations.run`) is ready to run
  against Ollama on the GPU host; its numbers with `fake` say nothing about model
  quality.
- Not done: audit log of document ACL changes, rate limiting of AI endpoints,
  OCR, streaming responses.

## Operational update

AI migration 0004 removed the unused approximate index. AI migration 0005
persists worker claims and approval state. See [ADR-0024](0024-real-local-llm-ollama-and-rag-lifecycle.md)
for recovery semantics and the measurement criteria for reconsidering the index.
