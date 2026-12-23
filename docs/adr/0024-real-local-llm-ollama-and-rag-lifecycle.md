# ADR-0024: Real Local LLM (Ollama) and RAG Lifecycle

**Status:** Proposed / Active  
**Date:** 2026-12-21  
**Extends:** ADR-0017  
**Related Defects:** D-045 to D-054

---

## Context

In the baseline repository, all 40 `ai-agent` unit tests and all 19 evaluation cases execute exclusively with `LLM_PROVIDER=fake` (`DeterministicTestChatModel`) and `EMBEDDING_PROVIDER=fake` (`HashingTestEmbeddings`). Attempting to run against the real local Ollama host (`http://127.0.0.1:11434` serving `qwen3:4b-instruct` and `mxbai-embed-large:latest`) exposed four blocking defects:

1. **Model & Dimension Mismatch (`app/config.py:31,40-41`):** Defaults point to `qwen2.5:3b-instruct` and `nomic-embed-text` (dim `768`), whereas the target local runtime runs `qwen3:4b-instruct` and `mxbai-embed-large:latest` (dim `1024`).
2. **Qwen3 Thinking Mode vs. JSON Mode (`app/providers/llm.py:48-55`):** `ChatOllama` is created with `format="json"` without disabling Qwen3 reasoning/thinking mode (`reasoning=False` / `think=False`). On Qwen3 models, thinking blocks (`<think>...</think>`) collide with structured JSON output, producing empty content or `LLMMalformedOutput`.
3. **Unclosed `psycopg_pool.ConnectionPool` (`app/checkpoints/saver.py:20-32`):** Singleton pool is never closed on FastAPI shutdown or CLI exit, producing background thread warnings on every `eval-ai` run and risking connection leaks.
4. **Hard Cascade Delete of Knowledge Documents (`app/api/knowledge.py:248`):** Deleting a document destroys versions and chunks permanently, breaking citation provenance for past AI conversations and bypassing retention controls.

## Decision

1. **Real Ollama Runtime Hardening (`app/providers/llm.py`, `embeddings.py`, `config.py`):**
   - Align local Ollama profile defaults to `LLM_MODEL=qwen3:4b-instruct`, `EMBEDDING_MODEL=mxbai-embed-large:latest`, `EMBEDDING_DIMENSION=1024` (while keeping provider/model fully configurable via environment variables).
   - Disable Qwen3 reasoning output for structured JSON calls (`reasoning=False` when supported by `langchain-ollama` / Ollama options) AND add a defensive `<think>...</think>` stripper + JSON extraction fallback + 1 bounded repair retry before raising `LLMMalformedOutput`.
   - Maintain process-wide `BoundedSemaphore` (`llm_max_concurrent_requests=1`) to protect 4–8 GB VRAM hosts from OOM/thrashing.
2. **Real-Model Evaluation & Threshold Calibration:**
   - Run the evaluation suite (`app/evaluations/run.py`) against live local Ollama (`qwen3:4b-instruct` + `mxbai-embed-large:latest`).
   - Calibrate `min_vector_similarity` on real `mxbai-embed-large` cosine similarities across English and Ukrainian policy queries, ensuring unauthorized/out-of-scope queries abstain reliably while grounded queries pass citation verification.
   - Add prompt-injection defense (XML delimiter fencing `<document_chunk>` around retrieved text + explicit injection eval cases).
3. **Clean Connection Pool Lifespan (`app/checkpoints/saver.py`, `app/main.py`):**
   - Expose `close_pool()` invoked from FastAPI `lifespan` teardown and CLI `evaluations/run.py` `finally` block so zero `psycopg_pool` warnings occur.
4. **Knowledge Document Soft-Archive Lifecycle (`app/api/knowledge.py`, `app/models.py`):**
   - Change `DELETE /ai/v1/knowledge/documents/{id}` default behavior to soft-archive (`status='ARCHIVED'`, immediately excluded from `retrieval/search.py` which filters `Document.status == 'ACTIVE'`) while retaining metadata for historical citation resolution.
   - Provide an explicit `?purge=true` (requires `knowledge.manage_acl`) for compliance erasure, audited with actor and timestamp.

## Consequences

Retrieval uses exact cosine ranking after authorization filters. Migration 0004
dropped the HNSW index introduced by 0003. Reconsider approximate search only
when representative corpus sizes cause unacceptable measured latency and a
filtered comparison preserves recall, authorization and citation quality.

Migration 0005 stores a lease and attempt count. Every 30 seconds each running
AI instance scans up to 16 jobs. Claiming a document serializes activation.
An interrupted claim becomes eligible after five minutes. Three interrupted
attempts exhaust the automatic budget. Provider and extraction failures are
recorded as FAILED for explicit retry. A failed replacement leaves the previous
active version available. See ADR-0017 for the retrieval measurements.
