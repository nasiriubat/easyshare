"""Server clock. All stored timestamps are naive UTC. Tests can replace the clock."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Callable, Optional

_override: Optional[Callable[[], datetime]] = None


def now() -> datetime:
    if _override is not None:
        return _override()
    return datetime.now(timezone.utc).replace(tzinfo=None)


def timestamp() -> float:
    return now().replace(tzinfo=timezone.utc).timestamp()


def set_clock(fn: Optional[Callable[[], datetime]]) -> None:
    global _override
    _override = fn
