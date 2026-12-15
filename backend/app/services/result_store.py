"""Result store: every finding of a run, per CIN and date, with its source URL, source class and retrieval time (an audit trail).

    data/findings/<CIN>/<YYYY-MM-DD>.json

The findings/ files are for inspection only. The fact_cache/ files (A5) ARE reused inside their window (shareholding and rating 90 days, GLEIF, registry
and website 30, news 7) unless the run is a Refresh. Nothing secret is stored.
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


# ---------------------------------------------------------------- A5: per-CIN fact cache (a re-run inside the window makes no paid call for those facts)
TTL_DAYS = {"shareholding": 90, "rating": 90, "gleif": 30, "registry": 30, "website": 30, "news": 7}


def _cache_file(data_dir: Path, cin: str, group: str) -> Path:
    return Path(data_dir) / "fact_cache" / (cin or "unknown").strip().upper() / f"{group}.json"


def cache_put(data_dir: Path, cin: str, group: str, findings: list[Evidence]) -> None:
    """Keep the validated findings of one fact group (only non-empty, usable ones: an empty or failed result is never cached)."""
    keep = [e for e in findings if e.access_status.value in ("ACCESSIBLE", "SEARCH_SNIPPET_ONLY") and e.observed_value not in (None, "", [])]
    if not cin or group not in TTL_DAYS or not keep:
        return
    p = _cache_file(data_dir, cin, group)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"saved_at": datetime.now(timezone.utc).isoformat(), "findings": [e.model_dump(mode="json") for e in keep]}, default=str), encoding="utf-8")


def cache_get(data_dir: Path, cin: str, group: str, now: datetime | None = None) -> list[Evidence]:
    p = _cache_file(data_dir, cin, group)
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        saved = datetime.fromisoformat(d["saved_at"])
        if (now or datetime.now(timezone.utc)) - saved > timedelta(days=TTL_DAYS.get(group, 0)):
            return []
        return [Evidence.model_validate(r) for r in d["findings"]]
    except Exception:  # noqa: BLE001 - a missing or stale cache file is a miss
        return []
