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


MAX_SOURCES = 5  # the profile table cites up to five distinct websites per row
LINK = Font(color="0563C1", underline="single")
STATUS_FILL = {"verified": "E2F4E8", "partial": "FFF2CC", "mismatch": "F8D7DA"}  # anything else: grey
SECTION_FILL = PatternFill("solid", fgColor="EEF2F7")
NAVY = PatternFill("solid", fgColor="0B2447")
VERIFY_HEADS = ["#", "FIELD / TEST", "WHAT IS CHECKED", "CITATIONS", "VERIFIED OR NOT", "NOTES", "SCORE"]


def _verdict(it: dict) -> str:
    n = len(it.get("citations") or [])
    sites = f"{n} site{'s' if n != 1 else ''}"
    return {"verified": f"Verified \u00b7 {sites}", "partial": f"Partial \u00b7 {sites}", "mismatch": f"Mismatch \u00b7 {sites}"}.get(
        str(it.get("status")), "Not verified") if n else {"verified": "Verified \u00b7 offline check", "mismatch": "Mismatch"}.get(str(it.get("status")), "Not verified")


def _citation_text(it: dict) -> str:
    """Same cell as the page: the value found, then each cited website with its page link and the value that page shows."""
    lines = [str(it.get("value") or it.get("detail") or "").strip()]
    for i, c in enumerate((it.get("citations") or [])[:MAX_SOURCES], 1):
        lines.append(f"{i}. {c.get('site')}" + (f"  \u2014  {c['url']}" if c.get("url") else ""))
        if c.get("value"):
            lines.append(f"     {c['value']}")
    return "\n".join(x for x in lines if x is not None)


VERIFICATION_HEADS = ["Section", "Field", "What is checked", "Points", "Value", "Citation 1", "Citation 2", "Notes", "Status", "Score"]


def _cite_cell(c: dict | None) -> str | None:
    if not c:
        return None
    return safe(f"{c.get('site')}" + (f" — {c['url']}" if c.get("url") else " (registry record, no page)") + (f"\n{c['value']}" if c.get("value") else ""))


def fill_verification_sheet(wb, profile: dict):
    """One row per check: the deterministic status (Verified (2 sites), Single site, Conflict, ...), the first two cited sites and
    points x status weight. Rows not in the verify set show their older status word."""
    vs = wb.create_sheet("Verification", wb.sheetnames.index("Profile Table") + 1)
    vs.append(VERIFICATION_HEADS)
    for c in vs[1]:
        c.font, c.fill = Font(bold=True, color="FFFFFF"), NAVY
    for sec in profile["sections"]:
        for it in sec["items"]:
            cites = (it.get("citations") or [])[:2]
            vs.append([sec["title"], it.get("label"), it.get("check"), it.get("weight"), safe(it.get("value")),
                       _cite_cell(cites[0] if cites else None), _cite_cell(cites[1] if len(cites) > 1 else None),
                       safe(it.get("notes")), it.get("verify_status") or str(it.get("status") or "").replace("_", " "), it.get("earned")])
            vs.cell(vs.max_row, 9).fill = PatternFill("solid", fgColor=STATUS_FILL.get(str(it.get("status")), "ECEFF1"))
            for col, c in ((6, cites[0] if cites else None), (7, cites[1] if len(cites) > 1 else None)):
                if c and c.get("url"):
                    vs.cell(vs.max_row, col).hyperlink, vs.cell(vs.max_row, col).font = c["url"], LINK
    for m in profile.get("manual_checks") or []:
        vs.append(["Manual checks", m.get("label"), None, None, None, None, None, safe(m.get("route")), "Not found", 0])
    for i, w in enumerate([24, 28, 36, 8, 40, 45, 45, 60, 26, 8], 1):
        vs.column_dimensions[vs.cell(1, i).column_letter].width = w
    return vs


def fill_profile_table(wb, profile: dict) -> None:
    """The table the verification page shows (Government records, ... sections), as an Excel sheet with the same seven columns, plus a
    'Citations' sheet that lists every cited website with a clickable link. Citations are the ones the scorer used: distinct websites,
    real page URLs, at most five per row."""
    ws = wb["Profile Table"]
    ws.append(VERIFY_HEADS)
    for c in ws[1]:
        c.font, c.fill, c.alignment = Font(bold=True, color="FFFFFF"), NAVY, Alignment(horizontal="left", vertical="center")
    cs = wb.create_sheet("Citations", wb.sheetnames.index("Profile Table") + 1)  # right after the table it backs
    cs.append(["Section", "Field / test", "#", "Website", "Page link", "Value shown on that page", "Access"])
    for c in cs[1]:
        c.font, c.fill = Font(bold=True, color="FFFFFF"), NAVY
    for sec in profile["sections"]:
        items = sec["items"]
        counts = {}
        for it in items:
            counts[it.get("status")] = counts.get(it.get("status"), 0) + 1
        tally = " \u00b7 ".join(f"{n} {str(k).replace('_', ' ')}" for k, n in counts.items() if n)
        ws.append([None, f"{sec['title']}  {sec.get('max', '')} pts", sec.get("subtitle"), None, tally, None, f"{sec['score']} / {sec['max']}"])
        for c in ws[ws.max_row]:
            c.font, c.fill = Font(bold=True), SECTION_FILL
        for n, it in enumerate(items, 1):
            ws.append([n, it.get("label"), it.get("check"), safe(_citation_text(it)), _verdict(it), safe(it.get("notes") or ""), f"{it.get('earned')} / {it.get('weight')}"])
            ws.cell(ws.max_row, 5).fill = PatternFill("solid", fgColor=STATUS_FILL.get(str(it.get("status")), "ECEFF1"))
            ws.cell(ws.max_row, 2).font = Font(bold=True)
            for j, c in enumerate((it.get("citations") or [])[:MAX_SOURCES], 1):
                cs.append([sec["title"], it.get("label"), j, c.get("site"), c.get("url"), safe(c.get("value")), c.get("access")])
                if c.get("url"):
                    cs.cell(cs.max_row, 5).hyperlink, cs.cell(cs.max_row, 5).font = c["url"], LINK
    ws.append([])
    ws.append([None, "PROFILE TRUST SCORE", None, None, str(profile.get("band") or "").upper(), None, f"{profile.get('score')} / {sum(sx.get('max') or 0 for sx in profile['sections'])}"])
    for c in ws[ws.max_row]:
        c.font = Font(bold=True)
    for i, w in enumerate([5, 28, 36, 70, 18, 60, 11], 1):
        ws.column_dimensions[ws.cell(1, i).column_letter].width = w
    for i, w in enumerate([24, 28, 5, 26, 70, 60, 18], 1):
        cs.column_dimensions[cs.cell(1, i).column_letter].width = w
    vs = fill_verification_sheet(wb, profile)
    for sheet in (ws, cs, vs):
        sheet.freeze_panes = "A2"
        for row in sheet.iter_rows(min_row=2):
            for c in row:
                c.alignment = Alignment(wrap_text=True, vertical="top")


def build(app: dict, run_id: str, rev: int, evidence: list[dict], results: dict, scorecard: dict, rec: dict, ownership: dict,
          tasks: list[dict], decisions: list[dict], audit: list[dict], mode: str, profile: dict | None = None) -> Workbook:
    wb = Workbook()
    wb.remove(wb.active)
    if profile:
        wb.create_sheet("Profile Table")
    ws = {n: wb.create_sheet(n) for n in SHEETS}
    if profile:
        fill_profile_table(wb, profile)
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
