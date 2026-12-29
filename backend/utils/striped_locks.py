"""Locks for "make this once" work, one per key, without keeping a lock for every key ever seen.

Several request threads often miss the same cache entry at the same time (a page opened by many
people, a feed watched by many screens). Holding the lock of the entry while making it, and
looking in the cache again once the lock is held, makes the entry once for all of them.
"""

import threading
from collections.abc import Hashable


class StripedLocks:
    """A fixed set of locks shared by all the keys: two keys may share one, which only makes one wait."""

    def __init__(self, count: int = 64):
        self._locks = tuple(threading.Lock() for _ in range(count))

    def __call__(self, key: Hashable) -> threading.Lock:
        return self._locks[hash(key) % len(self._locks)]
