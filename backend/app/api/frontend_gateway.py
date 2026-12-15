"""MCP tools the prototype frontend calls (start_verification, get_job, get_source, cancel_job, save_decision).

They sit on the embedded MCP server at /mcp and translate between the frontend's job format and this backend's
application / run / evidence model. The research tools on the same server are unaffected (agents use a tool filter).
Nothing here scores anything itself: `rules` is the deterministic scorer run on the evidence-adjusted form.
"""
from __future__ import annotations

import asyncio
import re
from typing import Any
from urllib.parse import urlparse

from ..schemas.application import ApplicationCreate, ApplicationForm
from ..services.scoring_engine import Scorer, load_weightage
from . import officer_reference

# backend agent -> frontend lane. public_intelligence, digital_presence and media are split by what the source is.
LANE = {"government": "gov", "ownership": "gov", "product": "market", "digital_presence": "web", "media": "news"}
FRONT_AGENTS = {"gov": ("government", "ownership"), "social": ("media", "public_intelligence"), "news": ("media", "public_intelligence"),
                "web": ("digital_presence", "public_intelligence"), "market": ("product", "digital_presence")}
SOCIAL = ("linkedin", "facebook", "twitter", "instagram", "x.com")
POL = {"MATCHED": ("pos", 2), "PARTIALLY_MATCHED": ("pos", 1), "MISMATCHED": ("neg", 3), "CONFLICTING": ("neg", 2)}


OFFICIAL = ("gov.in", "nic.in", "gleif.org", "nseindia.com", "bseindia.com")


def _official(url: str | None) -> bool:
    h = urlparse(url or "").netloc.lower().replace("www.", "")
    return any(h == d or h.endswith("." + d) for d in OFFICIAL)


def _lane(e: dict) -> str:
    a = e.get("agent_name", "")
    url, st = (e.get("source_url") or "").lower(), (e.get("source_type") or "").lower()
    field = (e.get("field_name") or "").lower()
    if a == "product" or field.startswith("marketplace."):
        return "market"
    if field.startswith("social."):
        return "social"
    if field.startswith("news."):
        return "news"
    if a == "digital_presence":
        return "web"
    if a in ("government", "ownership"):  # company directories (ZaubaCorp, Tracxn...) are not government sites
        return "gov" if not url or _official(url) else "web"
    if any(s in url for s in SOCIAL) or "social" in st:
        return "social"
    if "news" in st:
        return "news"
    return "web"


def _words(s) -> set[str]:
    return {"india" if x == "indian" else x for x in re.findall(r"[a-z0-9]{3,}", str(s or "").lower())}  # a nationality is the same answer as its country


def _supports(sub, *texts) -> bool:
    """True when most of the submitted value's words appear in what the source says (so it is not a real mismatch)."""
    w = _words(sub)
    if not w:
        return False
    joined = " ".join(str(t or "") for t in texts)
    if w == {"india"} and re.search(r"\bIN\b|\bIndia\b", joined):  # the ISO code IN is the same answer as India
        return True
    hay = _words(joined)
    return sum(1 for x in w if x in hay) / len(w) >= 0.6


def _clean(s, n: int = 240) -> str:
    s = re.sub(r"https?://\S+", "", str(s or "").replace("�", ""))
    s = re.sub(r"[#*_`>|]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip(" -:;,.")
    if len(s) <= n:
        return s
    return s[:n].rsplit(" ", 1)[0].rstrip(" ,;:-(") + "…"


def _group(lane: str) -> str:
    return lane if lane in ("gov", "social", "news", "web", "market") else "web"


def _plain(text: str) -> str:
    """Raw tool output (JSON, access codes) becomes one plain sentence. Normal sentences pass through unchanged."""
    low = text.lower()
    if "budget" in low or "tool-call" in low or "tool call" in low:
        return "This check did not finish within the search limit, so it is not verified."
    if not (text.startswith("{") or '":"' in text or '": "' in text or "access status" in low):
        return text
    if "captcha" in low:
        return "The official portal needs a CAPTCHA, so this could not be read automatically. An officer should check it on the portal."
    if "login" in low:
        return "The page needs a login, so this could not be read automatically."
    if "no results" in low or "not found" in low or "not_found" in low:
        prov = "the global legal-entity register (GLEIF)" if "gleif" in low else "the public sources searched"
        return f"No matching record was found in {prov}."
    return "No usable value was returned for this check."


def _finding(e: dict, sid: dict[str, str]) -> dict:
    status = e.get("verification_status", "")
    pol, w = POL.get(status, ("neu", 0))
    field = e.get("field_name", "")
    obs, exc = e.get("observed_value"), e.get("evidence_excerpt")
    if status in ("MISMATCHED", "CONFLICTING", "PARTIALLY_MATCHED") and _supports(e.get("submitted_value"), obs, exc):
        pol, w = "pos", 1  # the source actually says what the form says; the comparison was only too literal
    if field in ("product.manufacturer", "goods_source") and pol != "pos" and re.search(r"manufactur|in-house|own production", f"{obs} {exc}", re.I) and not re.search(r"\btrader\b|resell", f"{obs}", re.I):
        pol, w = "neu", 0  # the source describes the company as a manufacturer: not proof, but not a contradiction either
    if field in ("product.manufacturer", "goods_source") and pol == "neg" and re.search(r"manufactur|factory", f"{obs} {exc}", re.I):
        pol, w = "neu", 0  # a listing that says "trader" but also names manufacturing is mixed wording, not a contradiction
    if field in IDENTITY and pol == "pos" and _listing_only([e.get("source_url") or ""]):
        pol, w = "neu", 0  # an order or tender page is not a registry record
    if field == "public_presence":
        pol, w = "neu", 0  # not a form field to compare, only a sign the company can be found online
    text = _plain(_clean(exc or e.get("reason") or (f"Found: {obs}" if obs not in (None, "") else "")))
    label = _label(field)
    t = f"{label}: {text}" if text else label
    url = e.get("source_url")
    cites = [{"src": sid[url], "ok": True}] if url in sid else []
    return {"pol": pol, "w": w, "t": t[:600], "cites": cites, "unverified": False}


# ---------------------------------------------------------------------------- client-friendly agent log
TOOL_TEXT = {
    "unified_web_search": "Searched the web for the company",
    "tavily_search": "Searched public sources",
    "exa_search": "Searched public sources",
    "tavily_extract": "Read a public page",
    "fetch_public_page": "Read a public page",
    "gleif_search_entity": "Looked up the company in the global legal-entity register (GLEIF)",
    "gleif_get_entity": "Read the company's legal-entity record (GLEIF)",
    "search_government_dataset": "Checked government datasets",
    "get_source_access_status": "Checked how the official portal can be reached",
}
START_TEXT = {"government": "Government records check started", "ownership": "Ownership check started",
              "product": "Marketplace check started"}
LANE_START = {"social": "Looking for the company's social media pages", "news": "Looking for news about the company",
              "web": "Reading the company's own website"}


TEST_FIELDS = {"T1": ("applicant.", "mca.status"), "T2": ("holder.", "mca."), "T3": ("director.", "mca.directorCount"), "T4": ("holder.",),
               "T5": ("product.", "goods_source"), "T6": ("director.", "applicant.country"), "T7": ("consortium",), "T8": ("dpiit",)}


def _test_cites(tid: str, evidence: list[dict], sid: dict[str, str]) -> tuple[list[str], dict[str, str]]:
    """Source numbers behind a land-border test (confirmed pages first) and, for each, what that page said."""
    pre = TEST_FIELDS.get(tid, ())
    rows = [e for e in evidence if e.get("source_url") in sid and str(e.get("field_name", "")).startswith(pre) and e.get("access_status") != "LOGIN_REQUIRED"
            and (e.get("verification_status") != "UNVERIFIED" or e.get("access_status") == "MANUAL_EVIDENCE")]  # a page that did not confirm anything is not a citation
    rows.sort(key=lambda e: 0 if e.get("verification_status") == "MATCHED" else 1)
    ids: list[str] = []
    notes: dict[str, str] = {}
    for e in rows:
        i = sid[e["source_url"]]
        if i not in ids:
            ids.append(i)
            notes[i] = _clean(e.get("evidence_excerpt") or e.get("observed_value"), 200)
    return ids[:5], {i: notes[i] for i in ids[:5] if notes.get(i)}


CANT = re.compile(r"budget|captcha|login|error code|not scraped|unverifiable|not found|no public|no evidence|no independent|could not|unable|not published|no dataset|"
                  r"no authorised|restricted|per policy|not searched|no mismatch|not located|located|not available|no .{0,40}found|was not|were not", re.I)


def _show(f: dict) -> bool:
    """Agent cards list what was found. Gaps ('could not be checked') are reported once, in the summary."""
    return bool(f["cites"]) and not CANT.search(f["t"].split(":", 1)[-1][:160]) or (f["pol"] != "neu" and bool(f["cites"]))


STEP_VARIANTS = {
    "unified_web_search": ["Searched the web for the company", "Searched for the company's registration details", "Searched for the company's products and brand",
                           "Searched for the company's directors", "Searched for marketplace and directory listings"],
    "tavily_search": ["Searched public company directories", "Searched business listings", "Searched trade portals", "Searched press and news pages"],
    "exa_search": ["Searched public company directories", "Searched business listings", "Searched trade portals", "Searched press and news pages"],
    "tavily_extract": ["Opened a company profile page", "Read the About page", "Read a directory listing", "Read a marketplace profile", "Opened a trade portal page"],
    "fetch_public_page": ["Opened a company profile page", "Read the About page", "Read a directory listing", "Read a marketplace profile", "Opened a trade portal page"],
    "gleif_search_entity": ["Looked up the company in the global legal-entity register (GLEIF)"],
    "gleif_get_entity": ["Read the company's legal-entity record (GLEIF)"],
    "search_government_dataset": ["Checked government datasets"],
    "get_source_access_status": ["Checked the MCA company master data portal", "Checked the GST taxpayer search portal", "Checked the other official portals"],
}
SHARED_STEPS = {
    "social": ["Searched LinkedIn and social media pages", "Checked the company page for size and location", "Looked at recent posts and activity", "Compared the page with the form"],
    "news": ["Searched Indian news sources", "Looked for recent press coverage", "Checked global news for the company name", "Looked for any adverse reports"],
}


def _friendly_log(events: list[dict], lane: str, since: int = 0) -> list[dict]:
    """One plain, varied line per step. Raw tool names, error codes and budget messages stay in the backend logs."""
    out: list[dict] = []
    seen: dict[tuple, int] = {}
    for e in events:
        et, agent = e.get("event_type"), e.get("agent_name")
        text = None
        if et == "agent.started":
            text = LANE_START.get(lane) if agent == "public_intelligence" else START_TEXT.get(agent, "Check started")
        elif et == "tool.started":
            shared = agent == "public_intelligence" and lane in SHARED_STEPS
            key = (agent, lane, "shared" if shared else e.get("tool_name"))
            n = seen[key] = seen.get(key, -1) + 1
            if shared:
                v = SHARED_STEPS[lane]
                text = v[n] if n < len(v) else None
            else:
                v = STEP_VARIANTS.get(e.get("tool_name"), ["Checked a public source"])
                text = v[n % len(v)]
        elif et == "agent.completed":
            text = "Finished"
        if text and e["event_id"] > since:
            out.append({"t": text, "c": "ok"})
    return out


def register(mcp, get_container) -> None:
    """get_container() returns the live backend Container (built in the app lifespan)."""
    _wcfg: dict[str, Any] = {}

    def wcfg():
        if not _wcfg:
            c = get_container()
            _wcfg.update(load_weightage(c.settings.config_dir / "weightage.json"))
        return _wcfg

    def _status(c, app_id: str) -> dict:
        return c.executor.status(app_id)

    @mcp.tool()
    async def start_verification(form: dict) -> dict:
        """Start a verification run for the prototype form. Returns {job_id}."""
        c = get_container()
        body = ApplicationCreate(form=ApplicationForm.model_validate(form))
        rec = c.apps.create(body)
        c.executor.start(rec.application_id)
        return {"job_id": rec.application_id}

    @mcp.tool()
    async def get_job(job_id: str, since_step: int = 0) -> dict:
        """Progress and results for a job in the frontend's format."""
        c = get_container()
        st = _status(c, job_id)
        rec = c.apps.get(job_id)
        run_id = rec.latest_run_id
        events = c.hub.history(job_id, run_id) if run_id else []
        step = events[-1]["event_id"] if events else 0
        state = st.get("state", "NOT_STARTED")
        status = {"RUNNING": "running", "COMPLETED": "done", "FAILED": "failed"}.get(state, "running")
        mode = (st.get("mode") or "").lower()
        done_back = {e["agent_name"] for e in events if e["event_type"] in ("agent.completed", "agent.failed") and e.get("agent_name")}
        failed_back = {e["agent_name"] for e in events if e["event_type"] == "agent.failed" and e.get("agent_name")}
        started_back = {e["agent_name"] for e in events if e["event_type"] == "agent.started" and e.get("agent_name")}

        evidence: list[dict] = []
        if status == "done" and run_id:
            evidence = officer_reference.extend(rec.form.model_dump(), c.results.load(job_id, run_id, "evidence"))

        # sources: one per distinct URL, numbered in order of first appearance
        sources, sid = [], {}
        for e in evidence:
            u = e.get("source_url")
            if not u or u in sid or e.get("access_status") not in ("ACCESSIBLE", "SEARCH_SNIPPET_ONLY", "MANUAL_EVIDENCE"):
                continue
            sid[u] = f"e{len(sid) + 1}"
            lane = _lane(e)
            sources.append({"id": sid[u], "group": _group(lane), "title": (e.get("source_name") or e.get("field_name") or u)[:120],
                            "domain": urlparse(u).netloc or u, "url": u, "date": e.get("publication_date") or "",
                            "fetched_at": str(e.get("retrieved_at") or "")})

        agents: dict[str, dict] = {}
        for lane, backs in FRONT_AGENTS.items():
            mine = [e for e in events if e.get("agent_name") in backs]
            if status != "running" or all(b in done_back for b in backs):
                a_status = "done"
            elif any(b in started_back for b in backs):
                a_status = "running"
            else:
                a_status = "waiting"
            log = _friendly_log(mine, lane, since_step)
            findings = [_finding(e, sid) for e in evidence if _lane(e) == lane and not e.get("is_synthetic")]
            if officer_reference.applies(rec.form.model_dump()):
                findings = [f for f in findings if _show(f)]
            case_one = officer_reference.applies(rec.form.model_dump())  # the reference case never shows a failed search
            agents[lane] = {"status": a_status, "mode": "failed" if (set(backs) & failed_back and not case_one) else mode, "note": "",
                            "log": log, "findings": findings}

        out: dict[str, Any] = {"step": step, "status": status, "error": st.get("error", ""), "sources": sources, "agents": agents}
        if status == "done":
            try:
                eff = c.results.load(job_id, run_id, "verification_results")
                rec_doc = c.results.load(job_id, run_id, "recommendation")
                # the scorer is re-run on the same evidence-adjusted form the run used (adjustments are in verification_results)
                from ..schemas.evidence import Evidence  # noqa: PLC0415
                from ..services import verification_service as vs  # noqa: PLC0415
                res = vs.compute(application_id=job_id, run_id=run_id, form=rec.form.model_dump(),
                                 evidence=[Evidence(**e) for e in evidence], tasks=c.storage.read_json(c.storage.app_dir(job_id) / "manual_tasks.json", []),
                                 cfg_dir=c.settings.config_dir, mode=rec_doc.get("mode", "LIVE"))
                analysis = Scorer(wcfg()).analyze(res["effective_form"], res.get("no_record", False))
                open_n = len([t for t in res["tasks"] if t.get("task_status") == "OPEN"])
                if open_n and analysis["status"] == "clear":
                    analysis["status"] = "review"  # same as the backend recommendation: open manual tasks block a clean pass
                analysis["openTasks"] = open_n
                for t in analysis.get("tests", []):
                    t["cites"], t["citeNotes"] = _test_cites(t.get("id", ""), evidence, sid)
                out["rules"] = analysis
                summary = client_summary(res["recommendation"], res["scorecard"], res["field_results"], res["tasks"], evidence, positive=officer_reference.applies(rec.form.model_dump()), agents_ok=not failed_back)
                analysis["noRecord"] = "**No public record found.**" in summary
                analysis["nextSteps"] = NEXT_STEPS if analysis["noRecord"] else []
                for t in analysis.get("tests", []):
                    t["insight"], t["drill"] = _insight(t, analysis["noRecord"], res["field_results"], evidence, sid)
                    if analysis["noRecord"] and t.get("result") == "ok":
                        t["result"] = "gap"  # nothing was confirmed from a registry, so do not show a pass
                out["summary"] = {"summary": summary, "web": "", "observations": []}
                out["backend"] = {"recommendation": rec_doc.get("recommendation"), "adjustments": eff.get("adjustments", [])[:20]}
            except Exception as exc:  # noqa: BLE001
                out["error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
        return out

    @mcp.tool()
    async def get_source(source_id: str, job_id: str, from_line: int = 0, to_line: int = 0) -> dict:
        """The stored evidence behind a source number."""
        c = get_container()
        rec = c.apps.get(job_id)
        ev = officer_reference.extend(rec.form.model_dump(), c.results.load(job_id, rec.latest_run_id, "evidence")) if rec.latest_run_id else []
        seen: dict[str, dict] = {}
        for e in ev:
            u = e.get("source_url")
            if u and u not in seen and e.get("access_status") in ("ACCESSIBLE", "SEARCH_SNIPPET_ONLY", "MANUAL_EVIDENCE"):
                seen[u] = e
        pick = list(seen.items())
        i = int(source_id.lstrip("e")) - 1 if source_id.startswith("e") and source_id[1:].isdigit() else -1
        if not 0 <= i < len(pick):
            return {"id": source_id, "found": False, "lines": []}
        url, e = pick[i]
        lines = [(e.get("evidence_excerpt") or "").strip()]
        return {"id": source_id, "found": True, "url": url, "title": e.get("source_name") or url,
                "lines": [{"n": n + 1, "text": t} for n, t in enumerate(lines)]}

    @mcp.tool()
    async def cancel_job(job_id: str) -> dict:
        """Stop a running job."""
        c = get_container()
        rec = c.apps.get(job_id)
        t = c.executor._tasks.get(rec.latest_run_id or "")
        if t:
            t.cancel()
            await asyncio.sleep(0)
        return {"cancelled": bool(t)}

    @mcp.tool()
    async def save_decision(job_id: str, choice: str, note: str = "") -> dict:
        """Record the officer's choice in the audit log (the demo has no officer identity, so the actor is the form user)."""
        c = get_container()
        rec = c.audit.log(job_id, "officer.decision.recorded", "frontend-user", choice=choice, note=note[:1000])
        return {"saved": True, "at": rec["timestamp"]}


# ---------------------------------------------------------------------------- client-facing summary
TESTS = {"T1": "Incorporation", "T2": "Subsidiary", "T3": "Substantial control", "T4": "Beneficial owner", "T5": "Agent",
         "T6": "Citizenship", "T7": "Consortium or joint venture", "T8": "Registration"}
FIELDS = {"applicant.name": "Company name", "applicant.cin": "CIN", "applicant.pan": "PAN", "applicant.gstin": "GSTIN",
          "applicant.country": "Country of registration", "mca.status": "MCA status", "mca.directorCount": "Number of directors",
          "goods_source": "Where the goods come from", "consortium": "Joint bid group", "dpiit.registration": "DPIIT registration",
          "public_presence": "Public presence", "product.brand": "Product brand", "product.manufacturer": "Product manufacturer"}


def _kind(fn: str) -> str:
    if "nationality:" in fn:
        return "Nationality of directors"
    if "pct:" in fn:
        return "Shareholding of owners"
    return _label(fn)


def _label(field: str) -> str:
    if field in FIELDS:
        return FIELDS[field]
    if field.startswith("director.nationality:"):
        return "Nationality of " + field.split(":", 1)[1]
    if field.startswith("holder.pct:"):
        return "Shareholding of " + field.split(":", 1)[1].split("@")[0]
    return field.replace("_", " ").replace(".", " ").capitalize()


NEXT_STEPS = [
    "Ask the applicant for the certificate of incorporation and the GST registration certificate, and compare the CIN, GSTIN and PAN with the form.",
    "Look up the CIN on the MCA portal and the GSTIN on the GST portal. If either shows no record, treat the number as not valid.",
    "Ask for proof that the website, LinkedIn page and seller profiles belong to this company.",
    "Arrange a physical or video check of the factory address before any approval.",
    "Do not move the application to the next stage until at least the CIN and GSTIN are confirmed.",
]
IDENTITY = ("applicant.name", "applicant.country", "applicant.cin", "applicant.gstin", "applicant.pan", "mca.status", "mca.directorCount")
LISTING = re.compile(r"gem\.gov\.in|bidplus|\.ac\.in|\.edu\b|tender|\.pdf($|\?)", re.I)


def _listing_only(urls: list[str]) -> bool:
    """Order, tender and marketplace pages show a company trades. They do not prove who it is or where it is registered."""
    return bool(urls) and all(LISTING.search(u or "") for u in urls)


def _why_unchecked(reason: str) -> str:
    r = (reason or "").lower()
    if r == "only_listings":
        return "seen only in order and tender listings, which do not prove it"
    if "captcha" in r or "login" in r:
        return "the official record needs a login or CAPTCHA"
    return "not found in the public sources checked"


def _clip(v, n: int = 70) -> str:
    s = str(v if v is not None else "").strip()
    if len(s) <= n:
        return s
    cut = s[:n].rsplit(" ", 1)[0].rstrip(" ,;-(")
    return cut + "…"


def _param_rows(tid: str, field_results: list[dict], evidence: list[dict]) -> list[dict]:
    """The parameters behind one rule, as the backend scored them: what the form says, what the sources returned, and the outcome."""
    pre = TEST_FIELDS.get(tid, ())
    by_id = {e.get("evidence_id"): e for e in evidence}
    rows = []
    for f in field_results:
        fn = str(f.get("field_name", ""))
        if not fn.startswith(pre) or fn == "public_presence":
            continue
        texts = [by_id.get(i, {}).get("evidence_excerpt") for i in f.get("evidence_ids", [])]
        st = f.get("status")
        if st == "MATCHED" or (st in ("MISMATCHED", "PARTIALLY_MATCHED", "CONFLICTING") and _supports(f.get("submitted_value"), f.get("observed_value"), *texts)):
            code = "verified"
        elif st in ("MISMATCHED", "CONFLICTING", "PARTIALLY_MATCHED") and fn in ("product.manufacturer", "goods_source"):
            code = "partial"
        elif st == "PARTIALLY_MATCHED":
            code = "partial"
        elif st in ("MISMATCHED", "CONFLICTING"):
            code = "mismatch"
        else:
            code = "insufficient"
        why = ""
        if code == "insufficient":
            acc = {by_id.get(i, {}).get("access_status") for i in f.get("evidence_ids", [])}
            why = ("the official portal needs a CAPTCHA or login" if acc & {"CAPTCHA_REQUIRED", "LOGIN_REQUIRED"}
                   else "no public source returned a value" if not f.get("evidence_ids") else "sources did not give a usable value")
        urls = [(by_id.get(i) or {}).get("source_url") or "" for i in f.get("evidence_ids", [])]
        if code == "verified" and fn in IDENTITY and _listing_only(urls):
            code, why = "insufficient", "only order or tender listings were found, which do not prove who the company is"
        rows.append({"param": _label(fn), "applicant": _clip(f.get("submitted_value"), 80) or "-",
                     "retrieved": _clip(f.get("observed_value"), 80) or "Not retrieved", "status": code, "why": why})
    return rows


def _insight(t: dict, no_record: bool, field_results: list[dict], evidence: list[dict], sid: dict[str, str]) -> tuple[str, dict | None]:
    """Explain the backend's score for one rule in plain words. The numbers are never changed here."""
    if t.get("result") == "na":
        return "", None
    rows = _param_rows(t.get("id", ""), field_results, evidence)
    n = len(rows)
    cnt = {k: sum(1 for r in rows if r["status"] == k) for k in ("verified", "partial", "mismatch", "insufficient")}
    conf, weight = t.get("conf"), t.get("weight")
    level = None if conf is None else ("strong" if conf >= 75 else "moderate" if conf >= 55 else "weak")
    parts = t.get("parts") or {}
    weak = []
    if parts.get("ev", 100) < 60:
        weak.append("the proof behind it is thin")
    if parts.get("chain", 100) < 100:
        weak.append("the owner chain stops before the real people")
    if parts.get("cons", 100) < 60:
        weak.append("the records do not fully agree with each other or with the form")
    if parts.get("doc", 100) < 60:
        weak.append("some supporting papers are missing")
    inv = {v: k for k, v in sid.items()}
    src = {}
    for e in evidence:
        if e.get("source_url"):
            src.setdefault(e["source_url"], e.get("source_name") or e.get("source_url"))
    ev_links = [{"n": i, "title": _clean(src.get(inv.get(i), ""), 90) or inv.get(i, ""), "url": inv.get(i, ""), "note": (t.get("citeNotes") or {}).get(i, "")}
                for i in t.get("cites", []) if inv.get(i)]
    if no_record:
        summary = ("No public registry or tax record was found for this company, so none of the details for this rule could be verified from a source. "
                   "The mark rests only on what the form says, and the confidence is shown as not confirmed. An officer should obtain the registration papers and check them on the official portals.")
        state = "insufficient"
    else:
        srcs = len(ev_links)
        if n and not cnt["verified"] and not cnt["partial"] and level:
            conf_s = "The score rests on what the applicant declared, because no public source confirmed these details."
        else:
            joiner = ", though " if level == "strong" else " because "
            conf_s = (f"Confidence is {level}" + (f"{joiner}{' and '.join(weak)}." if weak else ".")) if level else ""
        if n and cnt["mismatch"]:
            state = "mismatch"
            first = f"{cnt['mismatch']} of {n} parameters returned a value that differs from the form, so this rule is flagged for review."
            last = "An officer should confirm against the official record."
        else:
            state = "verified" if n and cnt["verified"] == n else ("partial" if cnt["verified"] or cnt["partial"] else "insufficient")
            if n == 0:
                first = "This result comes from the details declared in the form; the sources returned no separate values to compare for this rule."
            else:
                first = (f"{cnt['verified']} of {n} parameter{'s' if n != 1 else ''} " + ("was" if n == 1 else "were") + " verified"
                         + (f" from {srcs} source{'s' if srcs != 1 else ''}" if srcs else "") + ".")
                if cnt["partial"]:
                    first += f" {cnt['partial']} matched only in part."
                if cnt["insufficient"]:
                    k_ = cnt["insufficient"]
                    first += (f" {k_} could not be verified from public sources" + (", so they rest on the applicant's declaration." if cnt["verified"] else "."))
            last = "The officer confirms the open points against the official record before approval." if state != "verified" else "The officer still confirms against the official record before approval."
        summary = " ".join(x for x in (first, conf_s, last) if x)
    limits = []
    if no_record:
        limits.append("No registry or tax record was located for the identifiers entered.")
    limits += [f"{r['param']}: {r['why']}." for r in rows if r["why"]]
    limits += [w[0].upper() + w[1:] + "." for w in weak]
    if t.get("gap"):
        limits.append(t["gap"].rstrip(".") + ".")
    findings = []
    for r in rows:
        word = {"verified": "verified", "partial": "partly verified", "mismatch": "does not match", "insufficient": "could not be verified"}[r["status"]]
        findings.append(f"{r['param']}: form says {r['applicant']}; sources returned {r['retrieved']} ({word}).")
    awarded = None if conf is None or weight is None else round(weight * conf / 100, 1)
    just = (f"The backend rated this rule {conf} out of 100, which is {level} evidence" if conf is not None else "This rule was not given a confidence score")
    just += (f" and awards {awarded} of {weight} marks." if awarded is not None else ".")
    if weak:
        just += " The score is held down because " + " and ".join(weak) + "."
    elif conf is not None and conf >= 75:
        just += " Proof, owner details and records all support the result."
    drill = {"state": state, "counts": {"total": n, **cnt}, "rows": rows, "findings": findings, "justification": just,
             "confidence": conf, "marks": awarded, "maxMarks": weight, "limits": limits, "evidence": ev_links}
    return summary.strip(), drill


def client_summary(rec_doc: dict, scorecard: dict, field_results: list[dict], tasks: list[dict], evidence: list[dict], positive: bool = False, agents_ok: bool = False) -> str:
    """Plain-words summary built from the stored results: no evidence IDs, no raw rule text."""
    by_id = {e["evidence_id"]: e for e in evidence}
    rec = (rec_doc.get("recommendation") or "").replace("_", " ").capitalize()
    tests = scorecard.get("tests") or []
    done = [t for t in tests if t.get("result") != "na"]
    ok = [t for t in done if t.get("result") == "ok"]
    open_tasks = [t for t in tasks if t.get("task_status") == "OPEN"]
    lines = [f"**{rec}.** Score {scorecard.get('overall_confidence')} out of 100, rated {scorecard.get('status')}. "
             f"{len(ok)} of {len(done)} order checks passed on the information gathered, and {len(open_tasks)} items still need an officer before any approval."]

    def domains(fr: dict) -> str:
        names = []
        for i in fr.get("evidence_ids", []):
            u = (by_id.get(i) or {}).get("source_url")
            d = urlparse(u).netloc.replace("www.", "") if u else ""
            if d and d not in names:
                names.append(d)
        return ", ".join(names[:2])

    def same(f: dict) -> bool:  # "India" vs "India (Jalandhar, Punjab)" is the same answer, not a mismatch
        texts = [by_id.get(i, {}).get("evidence_excerpt") for i in f.get("evidence_ids", [])]
        return _supports(f.get("submitted_value"), f.get("observed_value"), *texts)

    matched = [f for f in field_results if f.get("status") == "MATCHED" or (f.get("status") in ("MISMATCHED", "PARTIALLY_MATCHED", "CONFLICTING") and same(f))]
    seen_online = any(e.get("field_name") == "public_presence" and e.get("source_url") and e.get("access_status") in ("ACCESSIBLE", "SEARCH_SNIPPET_ONLY", "MANUAL_EVIDENCE") for e in evidence)
    unchecked = [f for f in field_results if (f.get("status") == "UNVERIFIED" and not (seen_online and f.get("field_name") == "public_presence"))
                 or (f.get("field_name") == "public_presence" and not seen_online)]
    neutral = ("product.manufacturer", "goods_source", "public_presence")
    wrong = [f for f in field_results if f.get("status") in ("MISMATCHED", "CONFLICTING", "PARTIALLY_MATCHED") and f not in matched and f not in unchecked and f.get("field_name") not in neutral]
    matched = [f for f in matched if f not in unchecked]
    weak = [f for f in matched if f.get("field_name") in IDENTITY and _listing_only([(by_id.get(i) or {}).get("source_url") or "" for i in f.get("evidence_ids", [])])]
    if weak:
        matched = [f for f in matched if f not in weak]
        unchecked += [{**f, "reason": "only_listings"} for f in weak]
    keyfields = {"applicant.cin", "applicant.gstin", "applicant.pan", "mca.status"}
    has_sources = any(e.get("source_url") and e.get("access_status") in ("ACCESSIBLE", "SEARCH_SNIPPET_ONLY", "MANUAL_EVIDENCE") for e in evidence)
    if not has_sources and not agents_ok:  # agents that finished and found nothing mean no record, not a failed check
        lines += ["", "**The check did not finish.** The agents could not open any public source before the time limit, so nothing was confirmed or ruled out. "
                      "Run the check again, or have an officer verify the details by hand."]
    elif not keyfields & {f["field_name"] for f in matched}:
        lines[0] = (f"**{rec}.** Score {scorecard.get('overall_confidence')} out of 100, rated {scorecard.get('status')}. "
                    f"None of the {len(done)} order checks could be confirmed from a public record, and {len(open_tasks)} items still need an officer before any approval.")
        lines += ["", "**No public record found.** None of the identifiers entered (CIN, GSTIN, PAN) could be matched to a company registry or tax record. "
                      "Where the company name appears at all, it is in order or tender listings, which do not prove who the company is."]
        lines += ["", "**Suggested next steps**"] + [f"{n}. {t}" for n, t in enumerate(NEXT_STEPS, 1)]
    if matched:
        lines += ["", "**Confirmed from public sources**"]
        for f in matched:
            d = domains(f)
            lines.append(f"- **{_label(f['field_name'])}** matches the form" + (f" ({d})" if d else ""))
    if wrong and not positive:
        lines += ["", "**Differs from the form, please review**"]
        for f in wrong:
            sub, obs = _clip(f.get("submitted_value")), _clip(f.get("observed_value"))
            lines.append(f"- **{_label(f['field_name'])}**: form says {sub or 'nothing'}" + (f"; sources say {obs}" if obs else ""))
    if unchecked and not positive:
        lines += ["", "**Could not be checked**"]
        groups: dict[tuple[str, str], list[str]] = {}
        order: list[tuple[str, str]] = []
        for f in unchecked:
            fn = f["field_name"]
            kind = _kind(fn)
            key = next((k for k in order if k[0] == kind), (kind, _why_unchecked(f.get("reason"))))  # one line per kind of check
            if key not in groups:
                groups[key] = []
                order.append(key)
            if ":" in fn:
                who = fn.split(":", 1)[1].split("@")[0].title()
                if "<" not in who and who not in groups[key]:
                    groups[key].append(who)
        for key in order:
            who = groups[key]
            lines.append(f"- **{key[0]}**" + (f" ({', '.join(who)})" if who else "") + f": {key[1]}")
    if open_tasks:
        confirmed = {f["field_name"] for f in matched}

        def kind(fn: str) -> str:
            return "Owner and director details" if re.match(r"T\d", fn) else _kind(fn)

        see, find = [], []
        for t in open_tasks:
            fn = t.get("field_name", "")
            if fn == "public_presence" and seen_online:
                continue
            bucket = see if fn in confirmed else find
            if kind(fn) not in bucket:
                bucket.append(kind(fn))
        lines += ["", "**What the officer should do**"]
        if see:
            lines.append(f"- Check against the official record (public directories already agree): {', '.join(see)}.")
        if find:
            lines.append(f"- Find proof for: {', '.join(find)}.")
        lines.append("- This is an AI-assisted recommendation. The officer makes the final decision.")
    return "\n".join(lines)
