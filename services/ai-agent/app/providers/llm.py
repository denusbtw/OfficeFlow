"""Generation model access: provider selection, a process-wide concurrency limit
with bounded queue depth (the reference host is one 4 GB GPU), timeouts, strict
JSON output parsing, and genuine token streaming for RAG synthesis."""

import json
import re
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from functools import lru_cache
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, SecretStr, ValidationError

from app.config import get_settings
from app.observability import AI_GPU_QUEUE_DEPTH, LLM_CALLS, LLM_LATENCY


class LLMError(Exception):
    code = "llm_error"


class LLMTimeout(LLMError):
    code = "llm_timeout"


class LLMBusy(LLMError):
    code = "llm_busy"


class LLMMalformedOutput(LLMError):
    code = "llm_malformed_output"


@lru_cache
def gpu_semaphore() -> threading.BoundedSemaphore:
    """Process-wide GPU concurrency limiter shared by LLM and embedding calls."""
    return threading.BoundedSemaphore(get_settings().llm_max_concurrent_requests)


_semaphore = gpu_semaphore
_queue_lock = threading.Lock()
_gpu_waiters = 0


def current_gpu_queue_depth() -> int:
    with _queue_lock:
        return _gpu_waiters


@contextmanager
def gpu_slot(provider: str) -> Iterator[None]:
    """Acquire the GPU semaphore with bounded queue depth and Prometheus visibility.

    Fails fast with LLMBusy when waiting callers exceed `llm_max_queue_depth`.
    """
    global _gpu_waiters
    s = get_settings()
    sem = gpu_semaphore()
    acquired = sem.acquire(blocking=False)
    if not acquired:
        with _queue_lock:
            if _gpu_waiters >= s.llm_max_queue_depth:
                LLM_CALLS.labels(provider=provider, result="busy").inc()
                raise LLMBusy("The language model queue is full; try again shortly")
            _gpu_waiters += 1
            AI_GPU_QUEUE_DEPTH.set(_gpu_waiters)
        try:
            acquired = sem.acquire(timeout=s.llm_timeout)
        finally:
            with _queue_lock:
                _gpu_waiters = max(0, _gpu_waiters - 1)
                AI_GPU_QUEUE_DEPTH.set(_gpu_waiters)
        if not acquired:
            LLM_CALLS.labels(provider=provider, result="busy").inc()
            raise LLMBusy("The language model is busy; try again shortly")
    try:
        yield
    finally:
        sem.release()


@lru_cache
def get_chat_model() -> BaseChatModel:
    s = get_settings()
    if s.llm_provider == "fake":
        from app.providers.fake import DeterministicTestChatModel

        return DeterministicTestChatModel()
    if s.llm_provider == "ollama":
        from langchain_ollama import ChatOllama

        return ChatOllama(
            base_url=s.llm_base_url,
            model=s.llm_model,
            temperature=s.llm_temperature,
            format="json",
            reasoning=False,
            num_ctx=s.llm_num_ctx,
            num_predict=s.llm_num_predict,
            client_kwargs={"timeout": s.llm_timeout},
        )
    from langchain_openai import ChatOpenAI

    return ChatOpenAI(
        base_url=s.llm_base_url,
        api_key=SecretStr(s.llm_api_key or "unused"),
        model=s.llm_model,
        temperature=s.llm_temperature,
        timeout=s.llm_timeout,
        max_retries=0,
        model_kwargs={"response_format": {"type": "json_object"}},
    )


@lru_cache
def get_streaming_chat_model() -> BaseChatModel:
    """Non-JSON streaming chat model for grounded RAG prose synthesis."""
    s = get_settings()
    if s.llm_provider == "fake":
        from app.providers.fake import DeterministicTestChatModel

        return DeterministicTestChatModel()
    if s.llm_provider == "ollama":
        from langchain_ollama import ChatOllama

        return ChatOllama(
            base_url=s.llm_base_url,
            model=s.llm_model,
            temperature=s.llm_temperature,
            reasoning=False,
            num_ctx=s.llm_num_ctx,
            num_predict=s.llm_num_predict,
            client_kwargs={"timeout": s.llm_timeout},
        )
    from langchain_openai import ChatOpenAI

    return ChatOpenAI(
        base_url=s.llm_base_url,
        api_key=SecretStr(s.llm_api_key or "unused"),
        model=s.llm_model,
        temperature=s.llm_temperature,
        timeout=s.llm_timeout,
        max_retries=0,
        streaming=True,
    )


def supports_streaming() -> bool:
    """True only when the active model genuinely streams tokens."""
    if OVERRIDE is not None:
        return bool(getattr(OVERRIDE, "supports_token_streaming", False))
    return get_settings().llm_provider in ("ollama", "openai_compatible")


def model_info() -> dict[str, Any]:
    s = get_settings()
    return {
        "provider": s.llm_provider,
        "model": "deterministic-test" if s.llm_provider == "fake" else s.llm_model,
        "test_implementation": s.llm_provider == "fake",
    }


# Test hook: replaces the model for one call site without touching settings.
OVERRIDE: BaseChatModel | None = None


_GRAMMAR_NOISE = frozenset({"title", "default", "description", "maxLength", "maxItems"})


def _reply_format(schema: type[BaseModel]) -> dict[str, Any]:
    """JSON Schema for constrained decoding. Length limits stay with Pydantic: as grammar
    rules they expand into thousands of states."""

    def clean(node: Any) -> Any:
        if isinstance(node, list):
            return [clean(n) for n in node]
        if not isinstance(node, dict):
            return node
        out = {k: clean(v) for k, v in node.items() if k not in _GRAMMAR_NOISE}
        if "properties" in node:  # names of fields, not keywords
            out["properties"] = {k: clean(v) for k, v in node["properties"].items()}
            out["required"] = list(node["properties"])
        return out

    return clean(schema.model_json_schema())


@contextmanager
def _measured_call(provider: str) -> Iterator[Callable[[], None]]:
    """One call to the model: a place on the GPU, the metrics and one kind of error for
    everything a provider SDK raises. Yields a check of the time limit."""
    limit = get_settings().llm_timeout
    with gpu_slot(provider):
        started = time.monotonic()
        outcome = "error"

        def check_time() -> None:
            if time.monotonic() - started > limit:
                raise LLMTimeout("The language model did not answer in time")

        try:
            yield check_time
            outcome = "ok"
        except LLMTimeout:
            outcome = "timeout"
            raise
        except Exception as exc:  # provider SDKs raise their own timeout/HTTP types
            if isinstance(exc, TimeoutError) or "timeout" in type(exc).__name__.lower():
                outcome = "timeout"
                raise LLMTimeout("The language model did not answer in time") from exc
            raise LLMError(f"Language model call failed: {type(exc).__name__}") from exc
        finally:
            LLM_CALLS.labels(provider=provider, result=outcome).inc()
            LLM_LATENCY.labels(provider=provider).observe(time.monotonic() - started)


def _provider() -> str:
    return get_settings().llm_provider if OVERRIDE is None else "override"


def _invoke(system: str, user: str, schema: type[BaseModel] | None = None) -> str:
    model = OVERRIDE or get_chat_model()
    provider = _provider()
    # Ollama decodes only tokens that fit the schema, so types cannot come out wrong.
    options: dict[str, Any] = (
        {"format": _reply_format(schema)} if schema and provider == "ollama" else {}
    )
    with _measured_call(provider) as check_time:
        result = model.invoke([SystemMessage(system), HumanMessage(user)], **options)
        check_time()
    return str(result.content)


def _without_thinking(pieces: Iterable[str]) -> Iterator[str]:
    """Drop <think>...</think> blocks of a reasoning model. A tag may be split over pieces,
    so an ending that could be the start of one is held back."""
    pending, thinking = "", False
    for piece in pieces:
        pending += piece
        while pending:
            tag = "</think>" if thinking else "<think>"
            at = pending.lower().find(tag)
            if at == -1:
                break
            if not thinking and at:
                yield pending[:at]
            pending, thinking = pending[at + len(tag) :], not thinking
        if thinking:
            pending = pending[-(len("</think>") - 1) :]
            continue
        cut = pending.rfind("<")
        if cut == -1 or cut < len(pending) - len("<think"):
            cut = len(pending)
        if cut:
            yield pending[:cut]
        pending = pending[cut:]
    if pending and not thinking:
        yield pending


def stream_text(system: str, user: str) -> Iterator[str]:
    """Stream text tokens from the configured streaming-capable provider."""
    model = OVERRIDE or get_streaming_chat_model()
    with _measured_call(_provider()) as check_time:

        def pieces() -> Iterator[str]:
            for chunk in model.stream([SystemMessage(system), HumanMessage(user)]):
                check_time()
                yield str(getattr(chunk, "content", "") or "")

        yield from _without_thinking(pieces())


def complete_json[T: BaseModel](
    system: str, payload: Mapping[str, Any], schema: type[T], *, retries: int = 1
) -> T:
    """Ask for one JSON object and validate it. The model's text is never trusted
    as anything but data: it must parse and pass the schema, or the call fails."""
    user = json.dumps(payload, ensure_ascii=False)
    last_error = ""
    for attempt in range(retries + 1):
        prompt = (
            system
            if attempt == 0
            else (
                system + f"\n\nYour previous reply was invalid ({last_error}). "
                "Reply with one JSON object that matches the schema exactly."
            )
        )
        raw = _invoke(prompt, user, schema)
        try:
            return schema.model_validate_json(_strip_fences(raw))
        except (ValidationError, ValueError) as exc:
            last_error = str(exc).splitlines()[0][:200]
    raise LLMMalformedOutput(f"The language model returned malformed output: {last_error}")


_THINK_TAG = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_THINK_UNCLOSED = re.compile(r"<think>.*$", re.DOTALL | re.IGNORECASE)


def _strip_fences(raw: str) -> str:
    raw = _THINK_TAG.sub("", raw)
    raw = _THINK_UNCLOSED.sub("", raw)
    raw = raw.strip()
    if raw.startswith("```"):
        raw = raw.strip("`")
        raw = raw.split("\n", 1)[1] if "\n" in raw else raw
        raw = raw.strip()
    if raw and not raw.startswith("{"):
        start = raw.find("{")
        end = raw.rfind("}")
        if start != -1 and end > start:
            raw = raw[start : end + 1]
    return raw
