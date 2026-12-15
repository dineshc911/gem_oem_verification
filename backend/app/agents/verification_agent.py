"""Probe42 company-verification agent: runs the 9-step workflow. Deterministic Python decides every fact, number and status; the LLM
(ClaudeClient) only writes the plain-language summary from a minimal extracted-facts JSON."""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone

from ..clients.claude_client import ClaudeClient
from ..clients.probe42_client import Probe42Client, Probe42Error, unwrap
from ..config import Settings
from ..schemas.probe42_models import EXPECTED_SECTIONS, CompanyComprehensive
from ..services import company_verification as cv
from ..services import director_network_service as dn
from ..services import document_verification as dv
from ..services import gst_verification as gv
from ..services import land_border_verification as lb
from ..services import ownership_analysis as oa
from ..services import shareholder_verification as sv
from ..services.director_verification import NationalityResolver, parse_directors
from ..services.evidence_service import EvidenceCollector
from ..utils.logger import get_logger
from ..utils.validators import mask_pan

log = get_logger("gem.verification")


class VerificationAgent:
    def __init__(self, settings: Settings, client: Probe42Client, claude: ClaudeClient, policy: lb.Policy | None = None):
        self.s, self.client, self.claude = settings, client, claude
        self.policy = policy or lb.Policy()

    async def run(self, vid: str, company_name: str, cin: str) -> dict:
        t0 = time.monotonic()
        ev = EvidenceCollector()
        res: dict = {"verification_id": vid, "state": "COMPLETED", "submitted": {"company_name": company_name, "cin": cin}, "human_review_required": True,
                     "verified_at": datetime.now(timezone.utc).isoformat(), "missing_information": [], "verification_checks": []}
        checks, missing = res["verification_checks"], res["missing_information"]
        # Step 2: primary call (API 1)
        try:
            body, meta = unwrap(await self.client.company_comprehensive(cin))
        except Probe42Error as e:
            return self._fail(res, ev, e, name_search=await self._suggest(company_name))
        ev.data_last_updated = meta.get("last_updated")
        try:
            parsed = CompanyComprehensive.model_validate(body)
        except Exception:  # noqa: BLE001 - shape is unvalidated; never abort on a typing surprise
            parsed = CompanyComprehensive.model_construct(**{k: body.get(k) for k in EXPECTED_SECTIONS})
            missing.append("Probe42 response did not fit the expected model; fields read defensively")
        for sec in EXPECTED_SECTIONS:
            if getattr(parsed, sec, None) in (None, [], {}):
                missing.append(f"Probe42 comprehensive response has no '{sec}' data")
        co = cv.extract_company(body, meta, ev)
        # API 3: datastatus
        ds, ds_err = None, None
        try:
            ds_body = await self.client.company_datastatus(cin)
            ds = (ds_body.get("data", ds_body) if isinstance(ds_body, dict) else {})
            ds = ds.get("data_status", ds)
        except Probe42Error as e:
            ds_err = e.kind
        ident = cv.check_identity(company_name, cin, co, ev, ds)
        checks.append(ident)
        res["company"] = {k: (mask_pan(v) if k == "pan" else v) for k, v in co.items() if not k.startswith("_")}
        res["data_last_updated"] = co.get("data_last_updated")
        if ident["status"] == "MISMATCH":
            cands = await self._suggest(company_name)
            if cands:
                ident["name_search_candidates"] = cands
                missing.append("Candidate entities for the submitted name (NOT auto-selected; officer must confirm): " + json.dumps(cands))
            res.update(verification_status="MISMATCH", evidence=ev.items, usage=self._usage(t0))
            missing.append("Identity mismatch: ownership verification stopped")
            res["land_border_verification"] = {"compliance_status": "NEEDS_REVIEW", "reason": "Not assessed: company identity mismatch",
                                               "registration_verification_status": "UNKNOWN", "identified_countries": []}
            res["summary"] = "Company identity did not match Probe42 records; ownership verification was not performed."
            return res
        # Steps 3-5
        inc = cv.verify_incorporation(co, ev)
        res["incorporation"] = inc
        checks.append({"check": "country_of_incorporation", "status": inc["country_of_incorporation_status"], "detail": inc["country_of_incorporation_basis"],
                       "evidence_refs": inc["evidence_refs"]})
        checks += cv.verify_status(co, ds, ds_err, int(self.policy.d.get("stale_data_days", 180)), ev)
        checks.append(cv.pan_check(co))
        gst = gv.verify_gst(body, co.get("pan"), co.get("legal_name"), ev)
        res["gst_details"] = gst
        for g in gst:
            checks.append({"check": f"gst:{g['gstin']}", "status": g["verification_status"], "detail": f"failed={g['failed_checks']} unverifiable={g['unverifiable_checks']}",
                           "evidence_refs": g["evidence_refs"]})
        if not gst:
            checks.append({"check": "gst_registration", "status": "UNKNOWN", "detail": "no gst_details returned", "evidence_refs": []})
        # Step 6-7
        directors = parse_directors(body, ev)
        res["directors"] = directors
        pattern = sv.analyse_pattern(body)
        res["shareholding_pattern"] = pattern
        majors = sv.major_holders(body)
        dsh = sv.director_holdings(body)
        res["director_shareholdings"] = dsh
        res["related_companies"] = sv.related_entities(body)
        resolver = NationalityResolver(self.client, directors, ev)
        holders = []
        for i, h in enumerate(majors):
            row = {**h, "evidence_refs": [ev.add("comprehensive-details", f"shareholdings_more_than_five_percent[{i}]", f"{h['name']} {h['pct']}%",
                                                 financial_year=pattern["financial_year"])]}
            if h["type"] == "INDIVIDUAL":
                n = await resolver.resolve(h["name"], h["id"])
                row.update(nationality=n["nationality"], nationality_status=n["status"], nationality_source=n["source"])
                row["evidence_refs"] += n.get("evidence_refs", [])
            else:
                row.update(nationality=None, nationality_status="NOT_APPLICABLE")
            holders.append(row)
        res["shareholders"] = holders
        prim = pattern.get("primary")
        bp = (prim or {}).get("bucket_percentages") or {}
        cov = (prim or {}).get("coverage_percentage")
        # incomplete list -> supplementary MGT-7 evidence
        listed = sum(h["pct"] or 0 for h in majors)
        if (cov is None or cov < 99.99 or listed < 99.99) and (prim or majors):
            missing.append("Only holders above 5% are individually identified; the full shareholder list is not available from Probe42 comprehensive details")
            res["document_findings"] = await dv.fetch_mgt7(self.client, self.claude, cin, body, ev)
        # API 7: other directorships (shareholders first, then current directors); comprehensive section reused where present
        wanted = [(h["name"], h["id"]) for h in majors if h["type"] == "INDIVIDUAL"] + [(d["name"], d["din"]) for d in directors if d["is_current"]]
        assoc, anotes = await dn.associations(self.client, body, wanted, ev)
        res["director_associations"] = assoc
        missing += anotes
        # Step 8
        own = await oa.investigate(self.client, co["cin"] or cin, co["legal_name"] or company_name, body, resolver, self.policy, ev,
                                   self.s.max_ownership_depth, self.s.max_ownership_entities)
        ind_rows = own["beneficial_owner_candidates"]
        known_ind = [x for x in ind_rows if x["nationality"] != "UNKNOWN"]
        any_non_indian = any(self.policy.normalize_country(x["nationality"]) != "India" for x in known_ind)
        res["ownership_analysis"] = {
            "financial_year": pattern["financial_year"],
            "share_class_basis": pattern["primary_class"] or "UNSPECIFIED",
            "indian_ownership_percentage": bp.get("INDIAN_INDIVIDUAL_HUF"), "nri_ownership_percentage": bp.get("NRI"),
            "foreign_ownership_percentage": bp.get("FOREIGN_NATIONAL"),
            "direct_corporate_ownership_percentage": bp.get("CORPORATE_ENTITY"),
            "institutional_government_percentage": bp.get("INSTITUTIONAL_OR_GOVERNMENT"),
            "unverified_shareholding_percentage": bp.get("OTHERS_UNCLASSIFIED") if prim else None,
            "unclassified_percentage": (prim or {}).get("unclassified_percentage"),
            "unverified_ultimate_ownership_percentage": own["unverified_ultimate_ownership_pct"] if majors or prim else None,
            "ownership_coverage_percentage": cov,
            "all_shareholders_indian": False if (any_non_indian or (bp.get("FOREIGN_NATIONAL") or 0) > 0) else None,
            "all_shareholders_indian_note": "True is never asserted: only holders above 5% are individually identified and the full list is unavailable.",
            "ownership_hierarchy": own["nodes"], "beneficial_owner_candidates": ind_rows, "unresolved_branches": own["unresolved_branches"],
            "circular_ownership": own["circular_ownership"], "duplicate_entities": own["duplicates"], "limits_reached": own["limits_reached"],
            "entities_investigated": own["entities_investigated"], "calculation_note": own["note"],
        }
        checks.append({"check": "shareholding_reconciliation", "status": "VERIFIED" if cov is not None and 99.99 <= cov <= 100.01 and not (prim or {}).get("over_100") else
                       "NEEDS_REVIEW" if prim else "UNKNOWN", "detail": f"identified categories cover {cov}% of {pattern['primary_class'] or 'share'} capital; FY {pattern['financial_year']}",
                       "evidence_refs": []})
        checks.append({"check": "shareholder_nationality", "status": "NEEDS_REVIEW" if (not known_ind or len(known_ind) < len(ind_rows) or own["unresolved_branches"]) else "RETRIEVED",
                       "detail": f"{len(known_ind)} of {len(ind_rows)} identified individual owners have nationality evidence", "evidence_refs": []})
        # Step 9
        lbv = lb.screen(self.policy, indian_incorporation=True if inc["country_of_incorporation"] == "India" else None,
                        individuals=ind_rows, corporates=own["corporate_holders"],
                        directors=[{"name": d["name"], "nationality": d["nationality"], "basis": "management_control"} for d in directors if d["is_current"]],
                        unresolved_branches=own["unresolved_branches"], coverage_pct=listed or None,
                        foreign_pct=bp.get("FOREIGN_NATIONAL"), nri_pct=bp.get("NRI"))
        res["land_border_verification"] = lbv
        checks.append({"check": "land_border_screening", "status": lbv["compliance_status"], "detail": lbv["reason"], "evidence_refs": []})
        res["three_way_results"] = {
            "indian_incorporation": inc["country_of_incorporation_status"],
            "hundred_percent_indian_ownership": "MISMATCH" if res["ownership_analysis"]["all_shareholders_indian"] is False else "NEEDS_REVIEW",
            "land_border_procurement_compliance": lbv["compliance_status"]}
        bad = [c for c in checks if c["status"] in ("NEEDS_REVIEW", "UNKNOWN", "ERROR", "MISMATCH")]
        res["verification_status"] = "NEEDS_REVIEW" if bad else "VERIFIED"
        res["evidence"] = ev.items
        res["summary"] = await self._summary(res)
        res["usage"] = self._usage(t0)
        return res

    async def _suggest(self, name: str) -> list | None:
        try:
            r = await self.client.search_entities(name)
            body = r.get("data", r) if isinstance(r, dict) else {}
            ents = (body.get("entities") or {}).get("companies") or []
            return [{"legal_name": e.get("legal_name"), "cin": e.get("cin"), "status": e.get("status")} for e in ents[:10]]
        except Probe42Error:
            return None

    def _fail(self, res: dict, ev: EvidenceCollector, e: Probe42Error, name_search) -> dict:
        res.update(state="COMPLETED", verification_status="ERROR" if e.kind != "NOT_FOUND" else "UNKNOWN", evidence=ev.items,
                   error=f"{e.kind}: {e}", usage={"probe42_calls": self.client.calls})
        res["verification_checks"].append({"check": "company_lookup", "status": res["verification_status"], "detail": f"{e.kind}: {e}", "evidence_refs": []})
        if name_search:
            res["missing_information"].append("Candidate entities found by name (NOT auto-selected; officer must confirm): " + json.dumps(name_search))
        res["summary"] = f"Company could not be retrieved ({e.kind}). No ownership verification was performed."
        return res

    def _usage(self, t0: float) -> dict:
        return {"probe42_calls": self.client.calls, "probe42_calls_by_endpoint": dict(self.client.usage), "cache_hits": self.client.cache.hits,
                "llm_tokens": dict(self.claude.tokens), "elapsed_seconds": round(time.monotonic() - t0, 2),
                "estimated_cost": None, "estimated_cost_note": "no pricing configured"}

    async def _summary(self, res: dict) -> str:
        facts = {"company": {k: res["company"].get(k) for k in ("legal_name", "cin", "company_status", "active_compliance")},
                 "incorporation_country": (res["incorporation"] or {}).get("country_of_incorporation"),
                 "checks": [{"check": c["check"], "status": c["status"]} for c in res["verification_checks"]],
                 "ownership": {k: res["ownership_analysis"].get(k) for k in ("financial_year", "ownership_coverage_percentage", "unverified_ultimate_ownership_percentage")},
                 "land_border": {k: res["land_border_verification"].get(k) for k in ("compliance_status", "identified_countries", "reason")},
                 "missing_information": res["missing_information"][:10]}
        fallback = (f"{facts['company']['legal_name']} ({facts['company']['cin']}): overall {res['verification_status']}. "
                    f"Land-border screening: {facts['land_border']['compliance_status']} - {facts['land_border']['reason']} "
                    f"{len(res['missing_information'])} item(s) of missing information. Officer decision required.")
        text = await self.claude.complete("Summarise this verification in under 150 words for a procurement officer.\n<untrusted_data>" +
                                          json.dumps(facts, default=str) + "</untrusted_data>")
        return text.strip() if text else fallback
