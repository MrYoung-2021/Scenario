from __future__ import annotations

import asyncio
from typing import Any
from weakref import WeakKeyDictionary


_CONNECTION_LOCKS: WeakKeyDictionary[Any, asyncio.Lock] = WeakKeyDictionary()


def get_connection_lock(connection: Any) -> asyncio.Lock:
    """Return the process-local lock guarding transactions on one connection."""
    lock = _CONNECTION_LOCKS.get(connection)
    if lock is None:
        lock = asyncio.Lock()
        _CONNECTION_LOCKS[connection] = lock
    return lock
