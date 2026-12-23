"""Application-level encryption of stored secrets (ADR-0012).

AES-256-GCM with a keyring from `OFFICEFLOW_SECRETS_KEYS`:
    "<kid>:<base64 32-byte key>[,<kid>:<key>...]"
The first key encrypts; every listed key decrypts, so keys rotate by
prepending a new one, letting the `secrets.reencrypt` job move rows to it, then
removing the old one.

Stored form: "enc:v1:<kid>:<base64(nonce12 || ciphertext+tag)>". The associated
data (e.g. the row id and field name) binds a ciphertext to its row: a value
copied into another tenant's row does not decrypt.

Values without the "enc:" prefix are legacy plaintext: readable, and re-encrypted
by the job. Without a keyring (development only; refused in production) values
are stored as plaintext.
"""

import base64
import logging
import os
from functools import cache, lru_cache

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.core.config import get_settings

log = logging.getLogger("officeflow.crypto")
PREFIX = "enc:v1:"


class KeyringError(ValueError):
    pass


def parse_keyring(raw: str) -> list[tuple[str, bytes]]:
    keys: list[tuple[str, bytes]] = []
    for part in filter(None, (p.strip() for p in raw.split(","))):
        kid, sep, b64 = part.partition(":")
        if not sep or not kid.isalnum() or len(kid) > 16:
            raise KeyringError("each key must be '<alphanumeric kid>:<base64 key>'")
        try:
            key = base64.b64decode(b64, validate=True)
        except ValueError:
            raise KeyringError(f"key {kid!r} is not valid base64") from None
        if len(key) != 32:
            raise KeyringError(f"key {kid!r} must be 32 bytes (AES-256)")
        if kid in {k for k, _ in keys}:
            raise KeyringError(f"duplicate key id {kid!r}")
        keys.append((kid, key))
    return keys


@lru_cache
def _keyring(raw: str) -> tuple[tuple[str, bytes], ...]:
    return tuple(parse_keyring(raw))


def keyring() -> tuple[tuple[str, bytes], ...]:
    return _keyring(get_settings().secrets_keys or "")


def active_kid() -> str | None:
    ring = keyring()
    return ring[0][0] if ring else None


def generate_key() -> str:
    return base64.b64encode(os.urandom(32)).decode()


@cache
def _warn_plaintext() -> None:  # once per process
    log.warning("OFFICEFLOW_SECRETS_KEYS is not set: secrets are stored unencrypted")


def encrypt(plain: str, aad: str) -> str:
    ring = keyring()
    if not ring:
        _warn_plaintext()
        return plain
    kid, key = ring[0]
    nonce = os.urandom(12)
    ct = AESGCM(key).encrypt(nonce, plain.encode(), aad.encode())
    return f"{PREFIX}{kid}:{base64.b64encode(nonce + ct).decode()}"


def decrypt(value: str, aad: str) -> str:
    if not value.startswith(PREFIX):
        return value  # legacy plaintext
    kid, _, b64 = value[len(PREFIX) :].partition(":")
    key = dict(keyring()).get(kid)
    if key is None:
        raise KeyringError(f"no key {kid!r} in OFFICEFLOW_SECRETS_KEYS")
    blob = base64.b64decode(b64)
    return AESGCM(key).decrypt(blob[:12], blob[12:], aad.encode()).decode()


def needs_reencrypt(value: str | None) -> bool:
    kid = active_kid()
    if value is None or kid is None:
        return False
    return not value.startswith(f"{PREFIX}{kid}:")
