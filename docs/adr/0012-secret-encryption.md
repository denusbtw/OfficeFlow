# ADR-0012: Encryption of stored integration secrets

Status: accepted (slice 8)

## Context

Webhook signing secrets must be readable by the application (HMAC needs the
plaintext), so hashing is not possible. Stored in plaintext, a database dump or
read-only SQL access leaks every tenant's signing keys.

## Decision

- AES-256-GCM (`cryptography`), application-level, per value. Format
  `enc:v1:<kid>:<base64(nonce12 || ciphertext+tag)>`.
- Keyring in `OFFICEFLOW_SECRETS_KEYS` = `kid:base64key[,kid:key...]`; the first
  key encrypts, all decrypt. Malformed keyrings fail at startup. Outside
  `development`/`test` the keyring is mandatory, and the webhook `allow_*`
  development switches are refused.
- Associated data = `<table>:<row id>:<field>`: a ciphertext moved to another row
  or tenant fails authentication instead of decrypting.
- Legacy plaintext (rows from before 0008) stays readable; the `secrets.reencrypt`
  job (every 10 min) re-encrypts plaintext and values under a non-active kid.
  Key rotation: prepend a new key, wait for the job, remove the old key.
  Encrypted idempotency answers are not rewritten; they expire after 24 hours, so keep
  the old key at least that long.
- Migration 0008 only widens the columns; it never needs the key, so migrations
  can run without secrets.

## Consequences

- The key lives in the process environment, not in a KMS/HSM. A host compromise
  still leaks secrets; a database-only compromise does not. KMS envelope
  encryption (data key wrapped by KMS) can replace the keyring source later
  without changing the stored format's semantics (new `v2`).
- Losing every key makes stored secrets unrecoverable: subscriptions must then be
  rotated by their owners. Back up the keyring separately from the database.
- API token hashes are not encrypted (SHA-256 of 256-bit random values is
  already non-reversible).
