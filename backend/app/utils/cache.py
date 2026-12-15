"""Small in-process TTL cache (keyed by CIN / DIN etc.). Stores a value or an error marker so failures are not retried in a loop."""
from __future__ import annotations

import time
from typing import Any


class TTLCache:
    def __init__(self, ttl_seconds: int = 86400, max_items: int = 2000):
        self.ttl, self.max = ttl_seconds, max_items
        self._d: dict[str, tuple[float, Any]] = {}
        self.hits = self.misses = 0

    def get(self, key: str, default=None):
        item = self._d.get(key)
        if item and time.monotonic() - item[0] < self.ttl:
            self.hits += 1
            return item[1]
        self._d.pop(key, None)
        self.misses += 1
        return default

    def set(self, key: str, value: Any) -> None:
        if len(self._d) >= self.max:
            self._d.pop(next(iter(self._d)))
        self._d[key] = (time.monotonic(), value)
