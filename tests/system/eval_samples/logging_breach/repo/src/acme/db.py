"""Database session for one request."""

from collections.abc import Iterator

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from acme import settings

_engine = create_engine(settings.DATABASE_URL)


def session() -> Iterator[Session]:
    with Session(_engine) as db:
        yield db
