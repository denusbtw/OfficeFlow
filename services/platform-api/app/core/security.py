import hashlib
import hmac
import secrets
from threading import BoundedSemaphore

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

_hasher = PasswordHasher()  # argon2id with library defaults (RFC 9106 recommended profile)
# One operation needs 64 MiB. Without a bound, 40 parallel logins would exhaust the
# container; the others wait some milliseconds instead.
_hashing = BoundedSemaphore(2)
# Used to equalise timing when the account does not exist.
_DUMMY_HASH = _hasher.hash("officeflow-dummy-password")


def hash_password(password: str) -> str:
    with _hashing:
        return _hasher.hash(password)


def verify_password(password_hash: str | None, password: str) -> bool:
    try:
        with _hashing:
            _hasher.verify(password_hash or _DUMMY_HASH, password)
        return password_hash is not None
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def needs_rehash(password_hash: str) -> bool:
    return _hasher.check_needs_rehash(password_hash)


def new_token() -> str:
    return secrets.token_urlsafe(32)


def token_digest(token: str) -> str:
    """Tokens are high-entropy, so a plain SHA-256 is sufficient for at-rest storage."""
    return hashlib.sha256(token.encode()).hexdigest()


def digest_equals(token: str, digest: str) -> bool:
    return hmac.compare_digest(token_digest(token), digest)
