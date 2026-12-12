"""Original-file storage. PostgreSQL under a strict size limit for the initial
self-hosted deployment (spec 16.3); the protocol leaves room for object storage."""

from typing import Protocol

from app.models import DocumentVersion


class ContentStore(Protocol):
    def put(self, version: DocumentVersion, data: bytes) -> None: ...

    def get(self, version: DocumentVersion) -> bytes | None: ...


class PostgresContentStore:
    def put(self, version: DocumentVersion, data: bytes) -> None:
        version.content = data

    def get(self, version: DocumentVersion) -> bytes | None:
        return version.content


STORE: ContentStore = PostgresContentStore()
