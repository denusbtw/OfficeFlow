"""Operations: `python -m app.manage migrate | expire`."""

import sys
from datetime import UTC, datetime, timedelta

from alembic import command
from alembic.config import Config
from sqlalchemy import delete

from app.config import get_settings
from app.models import Document


def migrate() -> None:
    command.upgrade(Config("alembic.ini"), "head")
    from app.checkpoints.saver import get_pool, setup

    try:
        setup()
    finally:
        get_pool().close()


def purge_deleted_documents(db) -> int:
    """Remove soft-deleted documents whose retention period is over."""
    cutoff = datetime.now(UTC) - timedelta(days=get_settings().knowledge_retention_days)
    ids = db.scalars(delete(Document).where(Document.deleted_at <= cutoff).returning(Document.id))
    count = len(ids.all())  # versions cascade
    db.commit()
    return count


def expire() -> None:
    from app.agents.service import expire_due
    from app.db import get_sessionmaker

    with get_sessionmaker()() as db:
        print(f"expired {expire_due(db)} proposal(s)")
        print(f"purged {purge_deleted_documents(db)} deleted document(s)")


if __name__ == "__main__":
    {"migrate": migrate, "expire": expire}[sys.argv[1]]()
