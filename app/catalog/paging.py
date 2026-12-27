"""Stateless pagination of a freshly authorized, deterministically ranked result."""

from dataclasses import dataclass
from hashlib import sha256
from uuid import UUID

from pydantic import BaseModel

from app.transport.contracts import SearchQuery


class StaleCursor(Exception):
    """A page no longer belongs to this account, request or ordered result."""


@dataclass(frozen=True)
class Pages:
    owner: UUID
    revision: int
    query: SearchQuery

    def require_first(self) -> None:
        if self.query.cursor:
            raise StaleCursor

    def take[T: BaseModel](
        self, items: list[T], *, branches: bool = False
    ) -> tuple[list[T], str | None]:
        size = min(5, self.query.page_size) if branches else self.query.page_size
        if len(items) <= size:
            self.require_first()
            return items, None

        # This is a change detector, never an authorization credential.
        # No profile values, raw filters or stored result sets travel in a token.
        digest = sha256(self.owner.bytes)
        digest.update(str(self.revision).encode())
        digest.update(self.query.model_dump_json(exclude={"cursor"}).encode())
        digest.update(b"branches" if branches else b"dishes")
        for item in items:
            digest.update(item.model_dump_json().encode())

        def token(offset: int) -> str:
            return (
                f"{offset}."
                + sha256(digest.digest() + str(offset).encode()).hexdigest()
            )

        start = 0
        if self.query.cursor:
            start = int(self.query.cursor.partition(".")[0])
            if start >= len(items) or start % size or self.query.cursor != token(start):
                raise StaleCursor
        end = start + size
        return items[start:end], token(end) if end < len(items) else None
