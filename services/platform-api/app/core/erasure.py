"""Erases the personal data of one person: `python -m app.core.erasure <e-mail>`.

For an operator of the installation, after the person was deactivated in every
organization. The account row stays without a name, an address or a way to sign in,
because bookings, approvals and money records refer to it. The audit log is append-only:
it keeps the account id, and the address in records of the person's invitation.
The AI service keeps its own data; the command prints how to erase it.
"""

import argparse
import sys
import uuid

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.orm import Session

from app.core import audit, domain_events
from app.core.mailer import EmailMessageRow
from app.core.models import (
    IdempotencyRecord,
    Invitation,
    Membership,
    OrgUnitMember,
    PasswordResetToken,
    User,
    UserSession,
)
from app.core.notifications import Notification
from app.core.telegram import TelegramAccount, TelegramLinkCode, TelegramMessage

ERASED_NAME = "—"


class CannotErase(Exception):
    pass


def erase(db: Session, email: str) -> uuid.UUID:
    """Runs in the caller's transaction."""
    user = db.scalar(select(User).where(User.email == email).with_for_update())
    if user is None:
        raise CannotErase("No account has this e-mail address")
    active = db.scalar(
        select(func.count()).where(Membership.user_id == user.id, Membership.status == "ACTIVE")
    )
    if active or user.is_platform_operator:
        raise CannotErase("Deactivate the person in every organization and as operator first")
    from app.core import telegram_profile_grants as profiles

    # Erase this user's proof and binding, not other users' independently
    # verified grants belonging to the same transport.
    profiles.remove_grant(db, user.id)
    db.execute(delete(profiles.Proof).where(profiles.Proof.user_id == user.id))
    for personal in (
        UserSession,
        PasswordResetToken,
        TelegramAccount,
        TelegramLinkCode,
        TelegramMessage,
        Notification,
        IdempotencyRecord,
        OrgUnitMember,
    ):
        db.execute(delete(personal).where(personal.user_id == user.id))
    db.execute(
        delete(EmailMessageRow).where(
            or_(EmailMessageRow.user_id == user.id, EmailMessageRow.to_address == user.email)
        )
    )
    address = f"erased-{user.id}@example.invalid"
    db.execute(update(Invitation).where(Invitation.email == user.email).values(email=address))
    domain_events.publish(db, domain_events.PERSON_ERASED, {"user_id": user.id})
    user.email, user.full_name = address, ERASED_NAME
    user.password_hash, user.locale, user.status = None, None, "DISABLED"
    db.flush()
    audit.record(
        db,
        action="person.erased",
        entity_type="user",
        entity_id=user.id,
        organization_id=None,
        actor_user_id=None,
        correlation_id=None,
        data={},
    )
    return user.id


def main(argv: list[str] | None = None) -> int:
    from app.core.db import session_factory
    from app.main import app  # noqa: F401 - loads the modules, which erase their own data

    parser = argparse.ArgumentParser(prog="python -m app.core.erasure", description=__doc__)
    parser.add_argument("email")
    args = parser.parse_args(argv)
    with session_factory()() as db:
        try:
            user_id = erase(db, args.email)
        except CannotErase as exc:
            print(exc, file=sys.stderr)
            return 1
        db.commit()
    print(f"Erased. In the AI service run: python -m app.manage erase {user_id}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
