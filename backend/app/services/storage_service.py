"""JSON/JSONL file storage: atomic writes, file locks, safe paths, corruption handling."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from filelock import FileLock

from ..utils.exceptions import NotFound, StorageError
from ..utils.identifiers import safe_id


class Storage:
    def __init__(self, data_dir: Path):
        self.root = Path(data_dir).resolve()
        (self.root / "applications").mkdir(parents=True, exist_ok=True)

    # ---- paths
    def app_dir(self, application_id: str, create: bool = False) -> Path:
        p = (self.root / "applications" / safe_id(application_id)).resolve()
        if self.root not in p.parents:
            raise StorageError("Path escapes data directory")
        if create:
            for sub in ("documents", "runs", "exports"):
                (p / sub).mkdir(parents=True, exist_ok=True)
        return p

    def run_dir(self, application_id: str, run_id: str, create: bool = False) -> Path:
        p = self.app_dir(application_id) / "runs" / safe_id(run_id)
        if create:
            p.mkdir(parents=True, exist_ok=True)
        return p

    @staticmethod
    def _lock(path: Path) -> FileLock:
        return FileLock(str(path) + ".lock", timeout=10)

    # ---- JSON
    def write_json(self, path: Path, data: Any) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(data, indent=2, ensure_ascii=False, default=str)
        with self._lock(path):
            fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(payload)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp, path)
            finally:
                if os.path.exists(tmp):
                    os.unlink(tmp)

    def read_json(self, path: Path, default: Any = ...) -> Any:
        if not path.exists():
            if default is ...:
                raise NotFound(f"{path.name} not found")
            return default
        try:
            with self._lock(path):
                return json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            bad = path.with_suffix(path.suffix + ".corrupt")
            os.replace(path, bad)
            if default is ...:
                raise StorageError(f"{path.name} was corrupt and was quarantined as {bad.name}") from exc
            return default

    # ---- JSONL (append-only)
    def append_jsonl(self, path: Path, record: dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(record, ensure_ascii=False, default=str) + "\n"
        with self._lock(path):
            with open(path, "a", encoding="utf-8") as f:
                f.write(line)
                f.flush()
                os.fsync(f.fileno())

    def read_jsonl(self, path: Path) -> list[dict]:
        if not path.exists():
            return []
        out = []
        with self._lock(path):
            for line in path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    out.append({"corrupt_line": line[:200]})
        return out

    def list_application_ids(self) -> list[str]:
        base = self.root / "applications"
        return sorted(p.name for p in base.iterdir() if p.is_dir())
