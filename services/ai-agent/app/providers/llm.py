"""Generation model access: provider selection, a process-wide concurrency limit
(the reference host is one 4 GB GPU), timeouts, and strict JSON output parsing."""

import json
import re
import threading
import time
from functools import lru_cache

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, ValidationError

from app.config import get_settings
from app.observability import LLM_CALLS, LLM_LATENCY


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
        api_key=s.llm_api_key or "unused",
        model=s.llm_model,
        temperature=s.llm_temperature,
        timeout=s.llm_timeout,
        max_retries=0,
        model_kwargs={"response_format": {"type": "json_object"}},
    )


def model_info() -> dict:
    s = get_settings()
    return {
        "provider": s.llm_provider,
        "model": "deterministic-test" if s.llm_provider == "fake" else s.llm_model,
        "test_implementation": s.llm_provider == "fake",
    }


# Test hook: replaces the model for one call site without touching settings.
OVERRIDE: BaseChatModel | None = None


def _invoke(system: str, user: str) -> str:
    s = get_settings()
    model = OVERRIDE or get_chat_model()
    sem = gpu_semaphore()
    if not sem.acquire(timeout=s.llm_timeout):
        LLM_CALLS.labels(
            provider=s.llm_provider if OVERRIDE is None else "override", result="busy"
        ).inc()
        raise LLMBusy("The language model is busy; try again shortly")
    started = time.monotonic()
    provider = s.llm_provider if OVERRIDE is None else "override"
    outcome = "error"
    try:
        result = model.invoke([SystemMessage(system), HumanMessage(user)])
        if time.monotonic() - started > s.llm_timeout:
            outcome = "timeout"
            raise LLMTimeout("The language model did not answer in time")
        outcome = "ok"
    except LLMTimeout:
        outcome = "timeout"
        raise
    except TimeoutError as exc:
        outcome = "timeout"
        raise LLMTimeout("The language model did not answer in time") from exc
    except Exception as exc:  # provider SDKs raise their own timeout/HTTP types
        name = type(exc).__name__.lower()
        if "timeout" in name:
            outcome = "timeout"
            raise LLMTimeout("The language model did not answer in time") from exc
        raise LLMError(f"Language model call failed: {type(exc).__name__}") from exc
    finally:
        sem.release()
        LLM_CALLS.labels(provider=provider, result=outcome).inc()
        LLM_LATENCY.labels(provider=provider).observe(time.monotonic() - started)
    return str(result.content)


def complete_json[T: BaseModel](
    system: str, payload: dict, schema: type[T], *, retries: int = 1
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
        raw = _invoke(prompt, user)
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
