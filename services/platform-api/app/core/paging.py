"""Offset pagination: one page of an ordered statement plus the total count."""

from typing import Annotated, Any

from fastapi import Depends
from sqlalchemy import Result, Select, func, select
from sqlalchemy.orm import Session

from app.core.schemas import Page, PageParams, page_params

Paging = Annotated[PageParams, Depends(page_params)]


def fetch_page(
    db: Session, ordered: Select[*tuple[Any, ...]], limit: int, offset: int
) -> tuple[Result[*tuple[Any, ...]], int]:
    """Rows of one page and the number of rows on all pages.

    `ordered` must end with a unique column, or rows can repeat or vanish between pages.
    """
    total = db.scalar(select(func.count()).select_from(ordered.order_by(None).subquery())) or 0
    return db.execute(ordered.limit(limit).offset(offset)), total


def paginate(db: Session, ordered: Select[Any], paging: PageParams) -> Page[Any]:
    """The usual list endpoint: one entity per row."""
    rows, total = fetch_page(db, ordered, paging.limit, paging.offset)
    return Page(items=list(rows.scalars()), total=total, limit=paging.limit, offset=paging.offset)
