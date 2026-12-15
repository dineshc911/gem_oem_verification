"""Excel export (openpyxl). Untrusted text is neutralised against formula injection; synthetic sources are labelled."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

SHEETS = ["Application Summary", "Company Registration", "Ownership and Directors", "Product Verification", "Evidence Ledger",
          "Weightage Scorecard", "Manual Verification", "AI Recommendation", "Human Decision", "Audit History"]
HEAD = PatternFill("solid", fgColor="1F3864")


def safe(v: Any) -> Any:
    """Prevent spreadsheet formula injection (CWE-1236)."""
    if isinstance(v, (dict, list)):
        v = json.dumps(v, default=str)
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + v
    return v


def _table(ws, headers: list[str], rows: list[list[Any]]) -> None:
    ws.append(headers)
    for c in ws[1]:
        c.font, c.fill = Font(bold=True, color="FFFFFF"), HEAD
    for r in rows:
        ws.append([safe(x) for x in r])
    for i, h in enumerate(headers, 1):
        ws.column_dimensions[ws.cell(1, i).column_letter].width = min(60, max(14, len(h) + 4))
    for row in ws.iter_rows(min_row=2):
        for c in row:
            c.alignment = Alignment(wrap_text=True, vertical="top")


def build(app: dict, run_id: str, rev: int, evidence: list[dict], results: dict, scorecard: dict, rec: dict, ownership: dict,
          tasks: list[dict], decisions: list[dict], audit: list[dict], mode: str) -> Workbook:
    wb = Workbook()
    wb.remove(wb.active)
    ws = {n: wb.create_sheet(n) for n in SHEETS}
    form = app["form"]
    a = form["applicant"]
    synthetic = any(e.get("is_synthetic") for e in evidence)

    _table(ws["Application Summary"], ["Item", "Value"], [
        ["Application ID", app["application_id"]], ["Applicant", a["name"]], ["Seller type", a["role"]], ["Status", app["status"]],
        ["Verification run", run_id], ["Result revision", rev], ["Execution mode", mode],
        ["Evidence source notice", "SYNTHETIC FIXTURE DATA - NOT LIVE VERIFICATION" if synthetic or mode == "REPLAY" else "Live provider evidence"],
        ["Verification date", datetime.now(timezone.utc).isoformat()], ["Weightage version", scorecard["weightage_version"]],
        ["Weightage status", scorecard["weightage_status"]], ["Rule version", scorecard["rules_version"]],
        ["Rules approved by GeM", scorecard["rules_approved"]],
        ["Disclaimer", "AI recommendation only. Final decision is made by an authorised human officer."]])
    _table(ws["Company Registration"], ["Field", "Submitted", "Observed", "Status", "Reason"],
           [[f["field_name"], f["submitted_value"], f["observed_value"], f["status"], f["reason"]]
            for f in results["field_results"] if f["field_name"].startswith(("applicant.", "mca.", "gleif"))])
    _table(ws["Ownership and Directors"], ["Person / entity", "Nationality", "Effective ownership %", "Paths"],
           [[p["name"], p["nationality"], p["effective_pct"], " | ".join(" > ".join(x["path"]) + f" ({x['pct']}%)" for x in p["paths"])]
            for p in ownership["effective_ownership"]]
           + [["Director: " + d["name"], d.get("nationality", ""), "", d.get("kind", "")] for d in a.get("directors", [])])
    _table(ws["Product Verification"], ["Field", "Submitted", "Observed", "Status", "Reason"],
           [[f["field_name"], f["submitted_value"], f["observed_value"], f["status"], f["reason"]]
            for f in results["field_results"] if f["field_name"].startswith(("product", "goods_source"))])

    led = ws["Evidence Ledger"]
    heads = ["evidence_id", "agent", "field", "submitted", "observed", "status", "source", "source URL", "source type", "reliability",
             "excerpt", "published", "retrieved_at", "access status", "provider", "manual review", "synthetic", "reason"]
    _table(led, heads, [[e["evidence_id"], e["agent_name"], e["field_name"], e["submitted_value"], e["observed_value"], e["verification_status"],
                         e["source_name"], e["source_url"], e["source_type"], e["source_reliability"], e["evidence_excerpt"],
                         e["publication_date"], e["retrieved_at"], e["access_status"], e["provider_name"], e["manual_review_required"],
                         "SYNTHETIC FIXTURE" if e.get("is_synthetic") else "no", e["reason"]] for e in evidence])
    for i, e in enumerate(evidence, 2):
        url = e.get("source_url")
        if url and url.startswith(("http://", "https://")):
            led.cell(i, 8).hyperlink = url
            led.cell(i, 8).font = Font(color="0563C1", underline="single")

    _table(ws["Weightage Scorecard"], ["Criterion", "Weight", "Submitted", "Observed", "Status", "Confidence", "Earned", "Missing", "Failed",
                                       "Evidence IDs", "Rule result", "Explanation"],
           [[b["criterion"], b["configured_weight"], b["submitted_value"], b["observed_value"], b["verification_status"], b["confidence"],
             b["earned_weight"], b["missing_weight"], b["failed_weight"], ", ".join(b["supporting_evidence_ids"][:6]), b["rule_result"], b["explanation"]]
            for b in scorecard["breakdown"]]
           + [[], ["Verified match score", scorecard["metrics"]["verified_match_score"]], ["Evidence coverage %", scorecard["metrics"]["evidence_coverage"]],
              ["Mandatory rule status", rec["mandatory_rule_status"]]])

    _table(ws["Manual Verification"], ["task_id", "field", "reason", "required evidence", "official portal", "status", "reviewer", "comments", "observed", "created", "resolved"],
           [[t["task_id"], t["field_name"], t["reason"], t["required_evidence"], t["official_portal_url"], t["task_status"], t["reviewer_id"],
             t["reviewer_comments"], t["observed_value"], t["created_at"], t["resolved_at"]] for t in tasks])
    for i, t in enumerate(tasks, 2):
        if t.get("official_portal_url"):
            ws["Manual Verification"].cell(i, 5).hyperlink = t["official_portal_url"]

    _table(ws["AI Recommendation"], ["Item", "Value"], [["Recommendation", rec["recommendation"]], ["Provisional engine outcome", rec["provisional_recommendation"]],
           ["Final decision status", rec["final_decision_status"]], ["Reasons", " ".join(rec["reasons"])], ["Explanation", rec.get("explanation", "")],
           ["Explanation source", rec.get("explanation_source", "")]])
    _table(ws["Human Decision"], ["Decision", "Reviewer", "Reason", "Run", "Revision", "Weightage", "Rules", "Timestamp"],
           [[d["decision"], d["reviewer_id"], d["reason"], d["verification_run_id"], d.get("revision"), d.get("weightage_version"),
             d.get("rules_version"), d["timestamp"]] for d in decisions] or [["REVIEW_PENDING", "", "No decision recorded", run_id, rev, "", "", ""]])
    _table(ws["Audit History"], ["Timestamp", "Actor", "Action", "Details"],
           [[x["timestamp"], x["actor"], x["action"], x["details"]] for x in audit])
    return wb
