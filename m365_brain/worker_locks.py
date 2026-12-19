"""PostgreSQL advisory locks that keep one (user, extractor) job from running twice."""

from __future__ import annotations

import hashlib
import struct

from sqlalchemy import Engine, text
from sqlmodel import Session


def lock_key(user_id: str, extractor_name: str) -> int:
    """Derive a stable int64 key for PostgreSQL advisory locks."""
    digest = hashlib.sha256(f"{user_id}:{extractor_name}".encode()).digest()
    return struct.unpack(">q", digest[:8])[0]


def try_advisory_lock(engine: Engine, user_id: str, extractor_name: str) -> bool:
    """Try to acquire a PostgreSQL advisory lock. Returns True if acquired."""
    key = lock_key(user_id, extractor_name)
    with Session(engine) as session:
        result = session.exec(text("SELECT pg_try_advisory_lock(:key)").bindparams(key=key))
        return result.one()[0]


def release_advisory_lock(engine: Engine, user_id: str, extractor_name: str) -> None:
    """Release a PostgreSQL advisory lock."""
    key = lock_key(user_id, extractor_name)
    with Session(engine) as session:
        session.exec(text("SELECT pg_advisory_unlock(:key)").bindparams(key=key))
