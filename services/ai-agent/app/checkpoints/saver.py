"""Durable LangGraph checkpoints in PostgreSQL (the AI service's own database).

A run waiting for confirmation is just a checkpoint: it survives restarts and is
resumed by thread id (= run id). Checkpoints hold only plain JSON state: no
cookies, CSRF tokens or platform clients (those travel in the runtime context,
which is never persisted). Pickle fallback stays disabled.
"""

from functools import lru_cache
from typing import Any, cast

from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from psycopg import Connection
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from app.config import get_settings


@lru_cache
def get_pool() -> ConnectionPool[Connection[dict[str, Any]]]:
    return cast(
        ConnectionPool[Connection[dict[str, Any]]],
        ConnectionPool(
            get_settings().psycopg_conninfo,
            min_size=1,
            max_size=5,
            open=True,
            kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
        ),
    )


@lru_cache
def get_checkpointer() -> PostgresSaver:
    return PostgresSaver(get_pool(), serde=JsonPlusSerializer(pickle_fallback=False))


def setup() -> None:
    """Creates/migrates the checkpoint tables (idempotent). Run with migrations."""
    get_checkpointer().setup()


def close_pool() -> None:
    """Close the psycopg connection pool cleanly (avoids exit-time thread warnings)."""
    if get_pool.cache_info().currsize > 0:
        get_pool().close()
        get_pool.cache_clear()
        get_checkpointer.cache_clear()
        from app.graphs import planner

        planner.compiled.cache_clear()
