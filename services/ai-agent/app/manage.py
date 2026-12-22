"""Operations: `python -m app.manage migrate | expire | erase <user id>`."""

import sys
import uuid
from datetime import UTC, datetime, timedelta

from alembic import command
from alembic.config import Config
from sqlalchemy import delete, select

from app.config import get_settings
from app.models import Conversation, Document, Run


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


def erase(user_id: str) -> None:
    """Remove a person's conversations with everything recorded about them. Documents the
    person uploaded belong to the organization and stay."""
    from app.checkpoints.saver import get_checkpointer
    from app.db import get_sessionmaker

    person = uuid.UUID(user_id)
    with get_sessionmaker()() as db:
        theirs = select(Conversation.id).where(Conversation.user_id == person)
        runs = db.scalars(select(Run.id).where(Run.conversation_id.in_(theirs))).all()
        gone = db.scalars(
            delete(Conversation).where(Conversation.user_id == person).returning(Conversation.id)
        ).all()  # messages, runs and actions cascade
        for run in runs:
            get_checkpointer().delete_thread(str(run))
        db.commit()
    print(f"erased {len(gone)} conversation(s)")


if __name__ == "__main__":
    if sys.argv[1] == "erase":
        erase(sys.argv[2])
    else:
        {"migrate": migrate, "expire": expire}[sys.argv[1]]()
