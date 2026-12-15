"""Result store: every finding of a run, per CIN and date, with its source URL, source class and retrieval time (an audit trail).

    data/findings/<CIN>/<YYYY-MM-DD>.json

Findings younger than FINDINGS_TTL_DAYS (default 30) are reused, and only the tests that are still unresolved are researched again. Nothing secret is stored.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ..schemas.evidence import Evidence
from . import oem_scoring as oem


def _dir(data_dir: Path, cin: str) -> Path:
    return Path(data_dir) / "findings" / (cin or "unknown").strip().upper()


def save(data_dir: Path, cfg_dir: Path, cin: str, findings: list[Evidence], day: str | None = None) -> Path | None:
    keep = [e for e in findings if e.provider_name != "identifier_check" and e.field_name not in ("cin.format", "gstin.format", "pan.format")]
    if not cin or not keep:
        return None
    rules = oem.load_rules(cfg_dir)
    rows = []
    for e in keep:
        s = oem.make_src(rules, e)
        rows.append({**e.model_dump(mode="json"), "source_class": s.cls, "source_domain": s.domain})
    p = _dir(data_dir, cin) / f"{day or datetime.now(timezone.utc).strftime('%Y-%m-%d')}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"cin": cin, "saved_at": datetime.now(timezone.utc).isoformat(), "findings": rows}, indent=1, default=str), encoding="utf-8")
    return p


def load_recent(data_dir: Path, cin: str, ttl_days: int, now: datetime | None = None) -> list[Evidence]:
    """Findings retrieved within the last `ttl_days` days (newest file first, de-duplicated by field + URL + value)."""
    d = _dir(data_dir, cin)
    if not d.exists() or ttl_days <= 0:
        return []
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=ttl_days)
    out, seen = [], set()
    for f in sorted(d.glob("*.json"), reverse=True):
        try:
            rows = json.loads(f.read_text(encoding="utf-8")).get("findings", [])
        except (OSError, ValueError):
            continue
        for row in rows:
            try:
                e = Evidence.model_validate({k: v for k, v in row.items() if k in Evidence.model_fields})
            except Exception:  # noqa: BLE001 - a stale file in an older shape is skipped, not fatal
                continue
            ts = e.retrieved_at if e.retrieved_at.tzinfo else e.retrieved_at.replace(tzinfo=timezone.utc)
            key = (e.field_name, e.source_url, str(e.observed_value))
            if ts >= cutoff and key not in seen:
                seen.add(key)
                out.append(e)
    return out
