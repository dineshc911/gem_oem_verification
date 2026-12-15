"""Level 2: the stored company record is handed to the model for a row-by-row reassessment, and the two analyses are compared.
The model only compares and explains; the numeric score is still computed by the rule engine from the registry evidence."""
from __future__ import annotations

import asyncio
import copy
import json
from typing import Any

from ..config import Settings
from ..utils.logger import get_logger

log = get_logger("gem.level2")
BUDGET_CHARS = 300_000  # about 85k tokens: the longest stored records are over a megabyte, which no single model call can take
STANCES = {"confirms", "contradicts", "adds", "no_data"}


def _shrink(x: Any, cap: int) -> Any:
    if isinstance(x, dict):
        return {k: _shrink(v, cap) for k, v in x.items() if v not in (None, "", [], {})}
    if isinstance(x, list):
        out = [_shrink(v, cap) for v in x[:cap]]
        return out + [{"_omitted": len(x) - cap}] if len(x) > cap else out
    if isinstance(x, str) and len(x) > 600:
        return x[:600] + "..."
    return x


def compact_record(record: dict) -> tuple[str, dict]:
    """Every section of the record, empties dropped; long lists are cut (largest cap that fits the budget). -> (json text, stats)."""
    full = len(json.dumps(record, ensure_ascii=False))
    for cap in (400, 200, 100, 50, 25, 12, 6, 3):
        text = json.dumps(_shrink(record, cap), ensure_ascii=False, separators=(",", ":"))
        if len(text) <= BUDGET_CHARS:
            return text, {"original_chars": full, "sent_chars": len(text), "list_cap": cap, "shortened": len(text) < full * 0.97}
    return text[:BUDGET_CHARS], {"original_chars": full, "sent_chars": BUDGET_CHARS, "list_cap": 3, "shortened": True}


def level1_rows(profile: dict) -> list[dict]:
    return [{"id": it["id"], "label": it.get("label"), "check": it.get("check", ""), "status": it["status"], "value": str(it.get("value") or "")[:200],
             "note": str(it.get("notes") or "")[:200], "earned": it.get("earned"), "weight": it.get("weight")}
            for sec in profile["sections"] for it in sec["items"]]


async def reassess(s: Settings, app_id: str, run_id: str, record_text: str, profile: dict) -> dict:
    from ..agents.runner import _first_json, load_prompt
    from ..claude_research import ClaudeResearch
    user = '{"company":' + record_text + ',"level1_rows":' + json.dumps(level1_rows(profile), default=str) + "}"
    text = await asyncio.wait_for(
        ClaudeResearch(s).complete(system=load_prompt("level2_reassessment_agent", with_contract=False), purpose="level2_reassess", app_id=app_id,
                                   run_id=run_id, user="Reassess these level 1 rows against the company record:\n" + user, max_tokens=8000,
                                   model=s.claude_research_model),
        timeout=min(s.agent_timeout_seconds, 170))
    obj = _first_json(text)
    if not isinstance(obj, dict) or not isinstance(obj.get("rows"), dict):
        raise ValueError("the reassessment returned no JSON")
    return obj


def apply_reassessment(profile: dict, obj: dict) -> int:
    rows, n = obj.get("rows") or {}, 0
    for sec in profile["sections"]:
        for it in sec["items"]:
            r = rows.get(it["id"])
            if isinstance(r, dict) and isinstance(r.get("finding"), str) and r["finding"].strip():
                it["l2"] = {"stance": r.get("stance") if r.get("stance") in STANCES else "no_data", "finding": " ".join(r["finding"].split())[:400]}
                n += 1
    return n


MISSING = ("not_checked", "not_verified")


def merge_gaps(p1: dict, p2: dict) -> tuple[dict, set[str]]:
    """Level 2 only fills what level 1 could not. A row level 1 already verified keeps its level-1 result (and its web citations); a row that was
    missing, or only partly found, takes the company-record result when that earns more. Nothing is ever lowered. -> (merged profile, ids filled)."""
    from .profile_scorecard import rescore
    old = {it["id"]: it for s in p1["sections"] for it in s["items"]}
    merged, filled = copy.deepcopy(p2), set()
    for sec in merged["sections"]:
        for n, it in enumerate(sec["items"]):
            a = old.get(it["id"])
            if a is None:
                continue
            if it.get("earned", 0) > a.get("earned", 0) and a.get("status") not in ("verified", "mismatch"):
                filled.add(it["id"])
            else:
                sec["items"][n] = copy.deepcopy(a)
    keep = [f for f in p1.get("flags", []) if f.get("item") not in filled]
    merged["flags"] = keep + [f for f in p2.get("flags", []) if f.get("item") in filled or f.get("item") == "land_border" and f not in keep]
    rescore(merged)
    return merged, filled


def compare(p1: dict, p2: dict, rev_from: int, rev_to: int, filled: set[str] | None = None) -> dict:
    """What level 2 added: the rows that were missing in level 1 and now have data from our company record, what is still missing, and the
    score change. Rows level 1 already had are not re-compared."""
    def head(p: dict, level: int, rev: int) -> dict:
        return {"level": level, "revision": rev, "score": p["score"], "band": p["band"], "coverage_pct": p.get("coverage_pct"), "score_version": p.get("version")}
    items1 = {it["id"]: it for sec in p1["sections"] for it in sec["items"]}
    added, missing, kept = [], [], 0
    for sec in p2["sections"]:
        for it in sec["items"]:
            a = items1.get(it["id"], {})
            if it["id"] in (filled if filled is not None else {i for i in items1 if (items1[i].get("earned") or 0) != (it.get("earned") or 0) or items1[i].get("status") != it["status"]}):
                added.append({"id": it["id"], "section": sec.get("title"), "label": it.get("label"), "status_before": a.get("status"), "status_after": it["status"],
                              "earned_before": a.get("earned") or 0, "earned_after": it.get("earned") or 0, "weight": it.get("weight"),
                              "value": (it.get("value") or "")[:200] if isinstance(it.get("value"), str) else it.get("value"), "source": it.get("source"),
                              "found": it.get("detail") if it["status"] != "verified" else None})
            elif it["status"] in MISSING:
                missing.append({"id": it["id"], "section": sec.get("title"), "label": it.get("label"), "weight": it.get("weight"), "status": it["status"],
                                "why": (it.get("detail") or it.get("notes") or "")[:220]})
            else:
                kept += 1
    sec1 = {s["id"]: s for s in p1["sections"]}
    sections = [{"id": s["id"], "title": s.get("title") or s["id"], "before": sec1.get(s["id"], {}).get("score", 0), "after": s["score"], "max": s.get("max"),
                 "delta": round(s["score"] - sec1.get(s["id"], {}).get("score", 0), 2)} for s in p2["sections"]]
    return {"level1": head(p1, 1, rev_from), "level2": head(p2, 2, rev_to), "delta": round(p2["score"] - p1["score"], 1), "sections": sections,
            "added": added, "still_missing": missing, "kept": kept}
