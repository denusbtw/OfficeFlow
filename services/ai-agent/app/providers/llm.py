"""Generation model access: provider selection, a process-wide concurrency limit
(the reference host is one 4 GB GPU), timeouts, and strict JSON output parsing."""

import json
import threading
import time
from functools import lru_cache

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, ValidationError

from app.config import get_settings


class LLMError(Exception):
    code = "llm_error"


class LLMTimeout(LLMError):
    code = "llm_timeout"


class LLMBusy(LLMError):
    code = "llm_busy"


class LLMMalformedOutput(LLMError):
    code = "llm_malformed_output"


@lru_cache
def _semaphore() -> threading.BoundedSemaphore:
    return threading.BoundedSemaphore(get_settings().llm_max_concurrent_requests)


@lru_cache
def get_chat_model() -> BaseChatModel:
    s = get_settings()
    if s.llm_provider == "fake":
        from app.providers.fake import DeterministicTestChatModel

        return DeterministicTestChatModel()
    if s.llm_provider == "ollama":
        from langchain_ollama import ChatOllama

        return ChatOllama(base_url=s.llm_base_url, model=s.llm_model,
                          temperature=s.llm_temperature, format="json", num_predict=800,
                          client_kwargs={"timeout": s.llm_timeout})
    from langchain_openai import ChatOpenAI

    return ChatOpenAI(base_url=s.llm_base_url, api_key=s.llm_api_key or "unused",
                      model=s.llm_model, temperature=s.llm_temperature,
                      timeout=s.llm_timeout, max_retries=0,
                      model_kwargs={"response_format": {"type": "json_object"}})


def model_info() -> dict:
    s = get_settings()
    return {"provider": s.llm_provider, "model": "deterministic-test" if s.llm_provider == "fake"
            else s.llm_model, "test_implementation": s.llm_provider == "fake"}


# Test hook: replaces the model for one call site without touching settings.
OVERRIDE: BaseChatModel | None = None


def _invoke(system: str, user: str) -> str:
    s = get_settings()
    model = OVERRIDE or get_chat_model()
    sem = _semaphore()
    if not sem.acquire(timeout=s.llm_timeout):
        raise LLMBusy("The language model is busy; try again shortly")
    started = time.monotonic()
    try:
        result = model.invoke([SystemMessage(system), HumanMessage(user)])
    except TimeoutError as exc:
        raise LLMTimeout("The language model did not answer in time") from exc
    except Exception as exc:  # provider SDKs raise their own timeout/HTTP types
        name = type(exc).__name__.lower()
        if "timeout" in name:
            raise LLMTimeout("The language model did not answer in time") from exc
        raise LLMError(f"Language model call failed: {type(exc).__name__}") from exc
    finally:
        sem.release()
    if time.monotonic() - started > s.llm_timeout:
        raise LLMTimeout("The language model did not answer in time")
    return str(result.content)


def complete_json[T: BaseModel](system: str, payload: dict, schema: type[T], *,
                                retries: int = 1) -> T:
    """Ask for one JSON object and validate it. The model's text is never trusted
    as anything but data: it must parse and pass the schema, or the call fails."""
    user = json.dumps(payload, ensure_ascii=False)
    last_error = ""
    for attempt in range(retries + 1):
        prompt = system if attempt == 0 else (
            system + f"\n\nYour previous reply was invalid ({last_error}). "
                     "Reply with one JSON object that matches the schema exactly.")
        raw = _invoke(prompt, user)
        try:
            return schema.model_validate_json(_strip_fences(raw))
        except (ValidationError, ValueError) as exc:
            last_error = str(exc).splitlines()[0][:200]
    raise LLMMalformedOutput(f"The language model returned malformed output: {last_error}")


def _strip_fences(raw: str) -> str:
    raw = raw.strip()
    if raw.startswith("```"):
        raw = raw.strip("`")
        raw = raw.split("\n", 1)[1] if "\n" in raw else raw
    return raw
