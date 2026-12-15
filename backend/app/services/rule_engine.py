"""Safe, configuration-driven rule evaluation (no eval/exec). Rules come from config/business_rules.json.

The T1-T8 test outcomes are produced by the deterministic scoring engine; this module applies the rule
configuration on top: seller-type applicability, mandatory flags, exceptions, missing-evidence behaviour,
operator checks on measured values, and the demo-only / approval flags.
"""
from __future__ import annotations

import json
import operator
from datetime import date
from pathlib import Path
from typing import Any, Callable

from ..schemas.verification import RuleResult, RuleStatus

OPERATORS: dict[str, Callable[[Any, Any], bool]] = {
    "lte": operator.le, "lt": operator.lt, "gte": operator.ge, "gt": operator.gt,
    "equals": operator.eq, "not_equals": operator.ne,
    "in_set": lambda v, s: v in s, "not_in_set": lambda v, s: v not in s,
    "valid_on_date": lambda v, _t: bool(v) and str(v) >= date.today().isoformat(),
}
RESULT_MAP = {"ok": RuleStatus.PASSED, "fail": RuleStatus.FAILED, "gap": RuleStatus.UNRESOLVED, "na": RuleStatus.NOT_APPLICABLE}
REQUIRED_KEYS = {"rule_id", "name", "operator", "mandatory", "seller_types", "missing_evidence_behavior", "failure_severity"}


def load_rules(path: str | Path) -> dict:
    cfg = json.loads(Path(path).read_text(encoding="utf-8"))
    validate_rules(cfg)
    return cfg


def validate_rules(cfg: dict) -> None:
    if "rules" not in cfg or not cfg["rules"]:
        raise ValueError("business rules configuration has no rules")
    ids = set()
    for r in cfg["rules"]:
        missing = REQUIRED_KEYS - r.keys()
        if missing:
            raise ValueError(f"rule {r.get('rule_id')} missing keys: {sorted(missing)}")
        if r["operator"] not in OPERATORS:
            raise ValueError(f"rule {r['rule_id']} uses unsupported operator '{r['operator']}'")
        if r["missing_evidence_behavior"] not in ("UNRESOLVED", "NOT_APPLICABLE", "FAILED"):
            raise ValueError(f"rule {r['rule_id']} has invalid missing_evidence_behavior")
        if r["rule_id"] in ids:
            raise ValueError(f"duplicate rule id {r['rule_id']}")
        ids.add(r["rule_id"])


def _measure(rule_id: str, form: dict, analysis: dict, border: set[str]) -> tuple[Any, str] | None:
    """Measured value for an operator check; returns (value, description) or None if not measurable."""
    if rule_id == "T1":
        return form["applicant"].get("country", ""), "country of registration"
    if rule_id == "T4":
        lb = [p["effective_pct"] for p in analysis["effective_ownership"] if p["nationality"] in border]
        return (max(lb) if lb else 0.0), "highest effective ownership by a border-country person (%)"
    if rule_id == "T5":
        return form["docs"].get("source", ""), "source of goods"
    if rule_id == "T7":
        return form["docs"].get("consortium", "na"), "consortium declaration"
    if rule_id == "T8":
        return (form["docs"].get("dpiit") or {}).get("validTo", ""), "DPIIT registration valid-till date"
    return None


def evaluate(rules_cfg: dict, form: dict, analysis: dict, border: set[str], evidence_ids: dict[str, list[str]],
             mode: str) -> list[RuleResult]:
    role = form["applicant"].get("role", "OEM")
    demo_only = not rules_cfg.get("approved", False)
    tests = {t["id"]: t for t in analysis["tests"]}
    out: list[RuleResult] = []
    for rule in rules_cfg["rules"]:
        t = tests.get(rule["rule_id"])
        if role not in rule["seller_types"] or t is None:
            status, reason = RuleStatus.NOT_APPLICABLE, f"Rule does not apply to seller type {role}."
        else:
            status, reason = RESULT_MAP[t["result"]], t["reason"]
            if t["result"] == "gap" and rule["missing_evidence_behavior"] != "UNRESOLVED":
                status = RuleStatus[rule["missing_evidence_behavior"]]
            m = _measure(rule["rule_id"], form, analysis, border)
            if m and status in (RuleStatus.PASSED, RuleStatus.FAILED):
                thr = rule.get("threshold")
                if thr == "border_countries":
                    thr = border
                ok = OPERATORS[rule["operator"]](m[0], thr)
                reason += f" [operator check: {m[1]} {rule['operator']} {sorted(thr) if isinstance(thr, set) else thr} -> {'pass' if ok else 'fail'}]"
        exc = None
        if status == RuleStatus.FAILED and "DPIIT_REGISTRATION" in rule.get("exceptions", []) and analysis["regValid"]:
            exc = "DPIIT_REGISTRATION"
        out.append(RuleResult(rule_id=rule["rule_id"], name=rule["name"], clause=rule.get("clause", ""), status=status,
                              mandatory=rule["mandatory"], failure_severity=rule["failure_severity"], demo_only=demo_only,
                              reason=reason, evidence_ids=evidence_ids.get(rule["rule_id"], []), exception_applied=exc))
    return out
