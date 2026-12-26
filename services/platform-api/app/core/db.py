import uuid
from collections.abc import Iterator
from datetime import datetime

from sqlalchemy import DateTime, MetaData, create_engine, func
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from app.core.config import get_settings

NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_N_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


def uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(primary_key=True, default=uuid.uuid4)


def created_at_col() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


_engine = None
_SessionLocal: sessionmaker[Session] | None = None


def get_engine():
    global _engine, _SessionLocal
    if _engine is None:
        settings = get_settings()
        _engine = create_engine(
            settings.database_url,
            connect_args={"options": "-c timezone=UTC"},
            pool_pre_ping=True,
            hide_parameters=True,  # errors are logged and stored; values may be personal data
            pool_size=settings.db_pool_size,
            max_overflow=settings.db_max_overflow,
        )
        _SessionLocal = sessionmaker(bind=_engine, expire_on_commit=False)
    return _engine


def session_factory() -> sessionmaker[Session]:
    """The process-wide session factory (initialises the engine on first use)."""
    get_engine()
    if _SessionLocal is None:  # pragma: no cover
        raise RuntimeError("Database engine not initialised")
    return _SessionLocal


def reset_engine() -> None:
    """Used by tests after changing the database URL."""
    global _engine, _SessionLocal
    if _engine is not None:
        _engine.dispose()
    _engine = None
    _SessionLocal = None


def get_db() -> Iterator[Session]:
    get_engine()
    if _SessionLocal is None:  # pragma: no cover
        raise RuntimeError("Database engine not initialised")
    db = _SessionLocal()
    try:
        yield db
    finally:
        # Anything not committed explicitly by a service is discarded.
        db.rollback()
        db.close()
