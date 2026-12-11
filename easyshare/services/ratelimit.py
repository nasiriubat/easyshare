"""Fixed-window counters stored in SQLite so limits hold across worker processes.

Bucket keys are HMACed with the credential pepper, so addresses and emails are not
stored in readable form.
"""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.sqlite import insert

from .. import clock
from ..db import db
from ..models import RateLimit
from ..security import keyed_digest


def _bucket(pepper: bytes, key: str, window_s: int) -> tuple[str, int]:
    start = int(clock.timestamp()) // window_s * window_s
    return keyed_digest(pepper, "ratelimit", key), start


def blocked(pepper: bytes, key: str, limit: int, window_s: int) -> bool:
    bucket, start = _bucket(pepper, key, window_s)
    count = db.scalar(
        select(RateLimit.count).where(RateLimit.bucket_key == bucket, RateLimit.window_start == start)
    )
    return (count or 0) >= limit


def recent(pepper: bytes, key: str, window_s: int) -> int:
    """Hits in this window and the one before it: a limit checked against this holds for at
    least one full window after it is reached, however late in a window that happens."""
    bucket, start = _bucket(pepper, key, window_s)
    return db.scalar(
        select(func.coalesce(func.sum(RateLimit.count), 0))
        .where(RateLimit.bucket_key == bucket, RateLimit.window_start.in_((start, start - window_s)))
    ) or 0


def hit(pepper: bytes, key: str, window_s: int) -> None:
    bucket, start = _bucket(pepper, key, window_s)
    stmt = insert(RateLimit).values(
        bucket_key=bucket,
        window_start=start,
        count=1,
        expires_at=clock.now() + timedelta(seconds=window_s * 2),
    )
    db.execute(
        stmt.on_conflict_do_update(
            index_elements=[RateLimit.bucket_key, RateLimit.window_start],
            set_={"count": RateLimit.count + 1},
        )
    )


def cleanup() -> int:
    result = db.execute(delete(RateLimit).where(RateLimit.expires_at < clock.now()))
    return result.rowcount or 0
