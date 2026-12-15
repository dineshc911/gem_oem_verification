"""Deterministic recommendation. The Recommendation Agent only explains this output; it never changes it."""
from __future__ import annotations

from ..schemas.verification import Recommendation, RuleResult, RuleStatus

SEVERITY = {"CRITICAL": 3, "HIGH": 2, "MEDIUM": 1, "LOW": 0}


def coverage_metrics(analysis: dict) -> dict:
    """The three separate metrics: verified match score, evidence coverage, mandatory rule status."""
    tests = [t for t in analysis["tests"] if t["result"] != "na"]
    total = sum(t["weight"] for t in tests)
    evaluated = sum(t["weight"] for t in tests if t["result"] in ("ok", "fail"))
    return {
        "verified_match_score": analysis["overall"] if evaluated else None,
        "verified_match_score_note": None if evaluated else "Unavailable: no applicable test could be evaluated.",
        "raw_score_before_cap": analysis["raw"],
        "weakest_link_cap_applied": analysis["capped"],
        "evidence_coverage": round(evaluated / total * 100, 1) if total else None,
        "evaluated_weight": evaluated,
        "applicable_weight": total,
        "score_components": analysis["comp"],
    }


def mandatory_status(rules: list[RuleResult]) -> str:
    m = [r for r in rules if r.mandatory and r.status != RuleStatus.NOT_APPLICABLE]
    if any(r.status == RuleStatus.FAILED and not r.exception_applied for r in m):
        return "FAILED"
    if any(r.status == RuleStatus.UNRESOLVED or (r.status == RuleStatus.FAILED and r.exception_applied) for r in m):
        return "UNRESOLVED"
    return "PASSED"


def recommend(analysis: dict, rules: list[RuleResult], rules_approved: bool, mode: str, thresholds: dict,
              open_manual_tasks: int) -> dict:
    ms = mandatory_status(rules)
    cov = coverage_metrics(analysis)
    reasons: list[str] = []
    if ms == "FAILED":
        rec = Recommendation.RECOMMEND_REJECTION
        failed = [r.rule_id for r in rules if r.status == RuleStatus.FAILED and not r.exception_applied]
        reasons.append(f"Credible evidence indicates mandatory rule(s) {', '.join(failed)} failed and no exception resolves them.")
    elif (ms == "PASSED" and cov["evidence_coverage"] is not None and cov["evidence_coverage"] >= 100
          and analysis["overall"] >= thresholds["clear_min"] and not open_manual_tasks):
        rec = Recommendation.RECOMMEND_APPROVAL
        reasons.append("All applicable mandatory rules passed, required evidence is available and score thresholds are met.")
    else:
        rec = Recommendation.NEEDS_HUMAN_VERIFICATION
        if ms == "UNRESOLVED":
            reasons.append("One or more required fields are unverified, conflicting, inaccessible or insufficiently supported, or a failed rule is covered by a claimed exception that must be verified.")
        if analysis["overall"] < thresholds["clear_min"]:
            reasons.append(f"Verified match score {analysis['overall']} is below the approval threshold {thresholds['clear_min']}.")
        if open_manual_tasks:
            reasons.append(f"{open_manual_tasks} manual verification task(s) remain open.")
    provisional = rec
    if mode == "LIVE" and not rules_approved and rec != Recommendation.NEEDS_HUMAN_VERIFICATION:
        rec = Recommendation.NEEDS_HUMAN_VERIFICATION
        reasons.append("Rule configuration is not approved by GeM (demo-only); live eligibility recommendations cannot rely on it. "
                       f"Provisional engine outcome would have been {provisional.value}.")
    return {
        "recommendation": rec.value,
        "provisional_recommendation": provisional.value,
        "rules_approved": rules_approved,
        "demo_rules": not rules_approved,
        "mandatory_rule_status": ms,
        "metrics": cov,
        "reasons": reasons,
        "scorecard_status": analysis["status"],
        "final_decision_status": "PENDING_HUMAN_REVIEW",
        "disclaimer": "This is an AI-assisted recommendation only. An authorised human officer makes the final decision.",
    }


def template_summary(rec: dict, analysis: dict, rules: list[RuleResult], tasks: list[dict], mode: str) -> str:
    """Offline officer summary from deterministic templates (used in REPLAY when no LLM is configured)."""
    lines = [f"Recommendation: {rec['recommendation']} (final decision remains PENDING_HUMAN_REVIEW).",
             f"Verified match score: {rec['metrics']['verified_match_score']}; evidence coverage: {rec['metrics']['evidence_coverage']}%; "
             f"mandatory rule status: {rec['mandatory_rule_status']}."]
    for r in rules:
        if r.status != RuleStatus.NOT_APPLICABLE:
            lines.append(f"- {r.rule_id} {r.name}: {r.status.value}. {r.reason.split(' [')[0]}")
    if tasks:
        lines.append(f"Manual verification required for {len(tasks)} item(s): " + "; ".join(t['field_name'] for t in tasks) + ".")
    lines.append("Generated from deterministic templates (LLM explanation layer bypassed)." if mode == "REPLAY" else "")
    return "\n".join(ln for ln in lines if ln)
