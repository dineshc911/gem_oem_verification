"""Aggregate, deduplicate and deterministically re-verify evidence from the research agents.

LLM-asserted statuses are NOT trusted: statuses are recomputed from submitted vs observed values.
A failed/inaccessible source is never a mismatch; reliable disagreement becomes CONFLICTING.
"""
from __future__ import annotations

import json
from pathlib import Path

from ..schemas.evidence import RESTRICTED, AccessStatus, Evidence, VerificationStatus
from .entity_matcher import compare_field, conflicting

VERIFIABLE = {AccessStatus.ACCESSIBLE, AccessStatus.SEARCH_SNIPPET_ONLY, AccessStatus.MANUAL_EVIDENCE}
TRUSTED_MIN = 0.5


def load_reliability(config_dir: Path) -> dict:
    return json.loads((Path(config_dir) / "source_priority.json").read_text(encoding="utf-8"))


def dedupe(evidence: list[Evidence]) -> list[Evidence]:
    seen, out = set(), []
    for e in evidence:
        key = (e.field_name, e.source_url, str(e.observed_value), e.access_status.value, e.agent_name)
        if key not in seen:
            seen.add(key)
            out.append(e)
    return out


def reverify(ev: Evidence, reliability: dict) -> Evidence:
    upd: dict = {}
    if ev.source_reliability is None:
        upd["source_reliability"] = reliability.get(ev.source_type or "", 0.3)
    if ev.access_status in RESTRICTED or ev.access_status not in VERIFIABLE:
        upd.update(verification_status=VerificationStatus.UNVERIFIED, manual_review_required=True,
                   reason=(ev.reason or f"Source not accessible ({ev.access_status.value}); not treated as a mismatch."))
    elif ev.verification_status == VerificationStatus.NOT_APPLICABLE:
        pass
    elif ev.provider_name == "probe42" and ev.submitted_value in (None, "", []):
        pass  # a registry fact with nothing submitted to compare: keep its own explanation (not "value missing on one side")
    else:
        res = compare_field(ev.field_name, ev.submitted_value, ev.observed_value)
        upd.update(verification_status=VerificationStatus(res["status"]), reason=res["reason"])
        if ev.access_status == AccessStatus.SEARCH_SNIPPET_ONLY and res["status"] == "MATCHED":
            upd["manual_review_required"] = ev.manual_review_required
    return ev.model_copy(update=upd)


def aggregate(evidence: list[Evidence], reliability: dict) -> list[Evidence]:
    """Dedupe, re-verify, then flag fields where reliable sources disagree as CONFLICTING."""
    items = [reverify(e, reliability) for e in dedupe(evidence)]
    by_field: dict[str, list[int]] = {}
    for i, e in enumerate(items):
        if e.access_status in VERIFIABLE and (e.source_reliability or 0) >= TRUSTED_MIN and e.observed_value not in (None, ""):
            by_field.setdefault(e.field_name, []).append(i)
    for field, idxs in by_field.items():
        if len(idxs) > 1 and conflicting([items[i].observed_value for i in idxs], field):
            for i in idxs:
                items[i] = items[i].model_copy(update={
                    "verification_status": VerificationStatus.CONFLICTING, "manual_review_required": True,
                    "reason": f"Reliable sources disagree on {field}; manual review required."})
    return items


def field_results(evidence: list[Evidence]) -> list[dict]:
    """One result per field; best status wins: CONFLICTING > MISMATCHED > MATCHED > PARTIAL > UNVERIFIED."""
    order = {"CONFLICTING": 5, "MISMATCHED": 4, "MATCHED": 3, "PARTIALLY_MATCHED": 2, "UNVERIFIED": 1, "NOT_APPLICABLE": 0}
    best: dict[str, Evidence] = {}
    ids: dict[str, list[str]] = {}
    for e in evidence:
        ids.setdefault(e.field_name, []).append(e.evidence_id)
        cur = best.get(e.field_name)
        if cur is None or order[e.verification_status.value] > order[cur.verification_status.value]:
            best[e.field_name] = e
    return [{"field_name": f, "submitted_value": e.submitted_value, "observed_value": e.observed_value,
             "status": e.verification_status.value, "reason": e.reason, "evidence_ids": ids[f]} for f, e in best.items()]
