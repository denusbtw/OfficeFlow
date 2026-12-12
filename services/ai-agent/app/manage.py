"""Operations: `python -m app.manage migrate | expire`."""

import sys

from alembic import command
from alembic.config import Config


def migrate() -> None:
    command.upgrade(Config("alembic.ini"), "head")
    from app.checkpoints.saver import get_pool, setup

    try:
        setup()
    finally:
        get_pool().close()


def expire() -> None:
    from app.agents.service import expire_due
    from app.db import get_sessionmaker

    with get_sessionmaker()() as db:
        print(f"expired {expire_due(db)} proposal(s)")


if __name__ == "__main__":
    {"migrate": migrate, "expire": expire}[sys.argv[1]]()
