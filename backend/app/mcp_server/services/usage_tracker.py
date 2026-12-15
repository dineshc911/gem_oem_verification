"""Provider usage tracking: monthly budgets and per-application search budgets (JSON, locked, atomic)."""
from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from filelock import FileLock


class BudgetExceeded(Exception):
    def __init__(self, scope: str):
        super().__init__(f"{scope} budget exhausted")
        self.scope = scope


class UsageTracker:
    def __init__(self, path: Path, monthly_budgets: dict[str, int | None], per_app_limit: int):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.budgets, self.per_app = monthly_budgets, per_app_limit

    def _month(self) -> str:
        return datetime.now(timezone.utc).strftime("%Y-%m")

    def _load(self) -> dict:
        if self.path.exists():
            try:
                return json.loads(self.path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                return {}
        return {}

    def _save(self, data: dict) -> None:
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, self.path)

    def reserve(self, provider: str, credits: float, application_id: str | None) -> None:
        """Atomically check and record usage. Raises BudgetExceeded before any provider call is made."""
        with FileLock(str(self.path) + ".lock", timeout=10):
            data = self._load()
            m = data.setdefault(self._month(), {"providers": {}, "applications": {}})
            used = m["providers"].get(provider, 0)
            limit = self.budgets.get(provider)
            if limit is not None and used + credits > limit:
                raise BudgetExceeded(f"monthly {provider}")
            if application_id:
                a = m["applications"].setdefault(application_id, 0)
                if a + 1 > self.per_app:
                    raise BudgetExceeded("per-application search")
                m["applications"][application_id] = a + 1
            m["providers"][provider] = used + credits
            self._save(data)

    def refund(self, provider: str, credits: float, application_id: str | None) -> None:
        with FileLock(str(self.path) + ".lock", timeout=10):
            data = self._load()
            m = data.get(self._month())
            if not m:
                return
            m["providers"][provider] = max(0, m["providers"].get(provider, 0) - credits)
            if application_id and application_id in m["applications"]:
                m["applications"][application_id] = max(0, m["applications"][application_id] - 1)
            self._save(data)

    def snapshot(self) -> dict:
        with FileLock(str(self.path) + ".lock", timeout=10):
            m = self._load().get(self._month(), {"providers": {}, "applications": {}})
        return {"month": self._month(), "providers": m["providers"],
                "budgets": self.budgets, "applications": len(m["applications"])}
