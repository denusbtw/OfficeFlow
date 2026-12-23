"""Opt-in real-model acceptance on the disposable synthetic test DB; no live Telegram."""

import os

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.db import get_sessionmaker
from app.models import Chunk
from app.providers import embeddings, llm
from tests.test_telegram_read import POLICY, body, receipt_payload, req
from tests.test_telegram_read import internal as internal


@pytest.mark.skipif(
    os.getenv("OFFICEFLOW_RUN_NATIVE_OLLAMA_TEST") != "1",
    reason="requires installed local qwen3:4b-instruct + mxbai-embed-large",
)
def test_native_read_with_real_ollama(internal, organizer, employee, platform, monkeypatch):
    settings = get_settings()
    for name, value in {
        "llm_provider": "ollama",
        "llm_model": "qwen3:4b-instruct",
        "llm_base_url": "http://127.0.0.1:11434",
        "embedding_provider": "ollama",
        "embedding_model": "mxbai-embed-large",
        "embedding_base_url": "http://127.0.0.1:11434",
        "embedding_dimension": 1024,
        "llm_timeout": 120.0,
    }.items():
        monkeypatch.setattr(settings, name, value)
    cache = (embeddings.get_embeddings, llm.get_chat_model, llm.get_streaming_chat_model)
    for fn in cache:
        fn.cache_clear()
    try:
        assert (
            organizer.upload("Synthetic meal allowance", POLICY, kind="POLICY").status_code == 201
        )
        with get_sessionmaker()() as db:
            chunk = db.scalar(select(Chunk))
            assert chunk is not None and len(chunk.embedding) == 1024
        payload = body(employee, platform)
        response = req(internal, payload)
        assert response.status_code == 200
        result = response.json()
        assert result["status"] == "answered" and "text" not in result
        answer = req(internal, receipt_payload(payload, result["receipt"]))
        assert answer.status_code == 200
        text = answer.json()["text"]
        assert (
            "300" in text
            and "UAH" in text
            and "[S1]" in text
            and "Synthetic meal allowance (v1)" in text
        )
    finally:
        for fn in cache:
            fn.cache_clear()
