"""A6: per-source failure counts in <data_dir>/source_health.json (rolling). A source that fails 5 times in a row is skipped for 24 hours and the next
source of the plan is used. Never raises."""
from __future__ import annotations

import json
import time
from pathlib import Path

from ..utils.logger import get_logger

log = get_logger("gem.source_health")
MAX_FAILS, SKIP_SECONDS, KEEP = 5, 24 * 3600, 20


def _path(data_dir: Path) -> Path:
    return Path(data_dir) / "source_health.json"


def _load(data_dir: Path) -> dict:
    try:
        return json.loads(_path(data_dir).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def _save(data_dir: Path, d: dict) -> None:
    try:
        p = _path(data_dir)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(d, indent=1), encoding="utf-8")
    except Exception as exc:  # noqa: BLE001
        log.warning("source health not written: %s", type(exc).__name__)


def skipped(data_dir: Path, source: str, now: float | None = None) -> bool:
    return (_load(data_dir).get(source) or {}).get("skip_until", 0) > (now or time.time())


def record(data_dir: Path, source: str, ok: bool, reason: str = "", now: float | None = None) -> bool:
    """Record one try (reason: 403 | login_wall | timeout | empty | ...). Returns True when this failure puts the source on the 24-hour skip list."""
    now = now or time.time()
    d = _load(data_dir)
    s = d.setdefault(source, {"consecutive_failures": 0, "recent": [], "skip_until": 0})
    s["recent"] = (s.get("recent", []) + [{"t": int(now), "ok": ok, "reason": "" if ok else reason}])[-KEEP:]
    tripped = False
    if ok:
        s["consecutive_failures"], s["skip_until"] = 0, 0
    else:
        s["consecutive_failures"] = s.get("consecutive_failures", 0) + 1
        if s["consecutive_failures"] >= MAX_FAILS:
            s["skip_until"], tripped = now + SKIP_SECONDS, True
            s["consecutive_failures"] = 0
    _save(data_dir, d)
    return tripped
