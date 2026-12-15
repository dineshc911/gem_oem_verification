"""File cache with TTL, atomic writes and file locks. Keys never include credentials."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import time
from pathlib import Path

from filelock import FileLock


class CacheManager:
    def __init__(self, directory: Path, ttl_seconds: int, enabled: bool = True):
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.ttl, self.enabled = ttl_seconds, enabled
        self.hits = self.misses = 0

    @staticmethod
    def key(provider: str, tool: str, params: dict) -> str:
        norm = {k: (v.strip().lower() if isinstance(v, str) else v) for k, v in sorted(params.items())
                if k not in ("application_id", "api_key")}
        raw = json.dumps([provider.strip().lower(), tool, norm], sort_keys=True, default=str)
        return hashlib.sha256(raw.encode()).hexdigest()

    def _path(self, key: str) -> Path:
        return self.dir / f"{key}.json"

    def get(self, key: str) -> dict | None:
        if not self.enabled:
            return None
        p = self._path(key)
        if p.exists():
            try:
                with FileLock(str(p) + ".lock", timeout=5):
                    obj = json.loads(p.read_text(encoding="utf-8"))
                if time.time() - obj["stored_at"] <= self.ttl:
                    self.hits += 1
                    return obj["value"]
            except (json.JSONDecodeError, KeyError, OSError):
                p.unlink(missing_ok=True)
        self.misses += 1
        return None

    def set(self, key: str, value: dict) -> None:
        if not self.enabled:
            return
        p = self._path(key)
        with FileLock(str(p) + ".lock", timeout=5):
            fd, tmp = tempfile.mkstemp(dir=self.dir, suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"stored_at": time.time(), "value": value}, f)
            os.replace(tmp, p)
