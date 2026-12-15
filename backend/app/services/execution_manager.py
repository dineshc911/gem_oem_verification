"""In-process verification execution manager (single-instance prototype).

Limitations (documented in README): runs live in this process only; a restart loses in-flight runs (they are marked
FAILED on next start-up inspection) and nothing is distributed across instances.
"""
from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timezone
from pathlib import Path

from ..agents.keys import AGENT_KEYS as AGENTS
from ..config import ROOT, Settings
from ..repositories.application_repository import ApplicationRepository
from ..repositories.result_repository import ResultRepository
from ..schemas.evidence import Evidence
from ..schemas.verification import Mode
from ..utils.exceptions import Conflict, NotFound
from ..utils.identifiers import new_id
from ..utils.logger import get_logger
from . import probe42_evidence, profile_scorecard, recommendation_service, verification_service
from .audit_service import Audit
from .storage_service import Storage
from .streaming_service import EventHub, evidence_meta

log = get_logger("gem.exec")


def utc() -> str:
    return datetime.now(timezone.utc).isoformat()


class ExecutionManager:
    def __init__(self, settings: Settings, storage: Storage, apps: ApplicationRepository, results: ResultRepository,
                 hub: EventHub, audit: Audit):
        self.cfg, self.s, self.apps, self.results, self.hub, self.audit = settings, storage, apps, results, hub, audit
        self._tasks: dict[str, asyncio.Task] = {}
        self.fresh: set[str] = set()  # application ids whose next run bypasses the Claude local cache
        self._active: dict[str, str] = {}  # application_id -> run_id (idempotency)
        self._keys: dict[str, str] = {}  # (app, idempotency key) -> run_id
        self.llm_runner = None  # set lazily in live mode

    # ------------------------------------------------------------------ helpers
    def mode_for(self, rec=None) -> str:
        """Demo cases always run in REPLAY (synthetic fixtures); never silently switched on provider failure."""
        if rec is not None and rec.demo_case_id:
            return Mode.REPLAY.value
        if self.cfg.execution_mode == "replay_fixture":
            return Mode.REPLAY_FIXTURE.value
        return Mode.LIVE.value if self.cfg.execution_mode == "live" else Mode.REPLAY.value

    def status_path(self, app_id: str, run_id: str) -> Path:
        return self.s.run_dir(app_id, run_id, create=True) / "run_status.json"

    def _set_status(self, app_id: str, run_id: str, /, **kw) -> dict:
        cur = self.s.read_json(self.status_path(app_id, run_id), {})
        cur.update(kw, updated_at=utc())
        self.s.write_json(self.status_path(app_id, run_id), cur)
        return cur

    def status(self, app_id: str) -> dict:
        rec = self.apps.get(app_id)
        if not rec.latest_run_id:
            return {"application_id": app_id, "state": "NOT_STARTED", "application_status": rec.status}
        st = self.s.read_json(self.status_path(app_id, rec.latest_run_id), {})
        if st.get("state") == "RUNNING" and rec.latest_run_id not in self._tasks:
            st = self._set_status(app_id, rec.latest_run_id, state="FAILED", error="Run was interrupted by a server restart")
        return {"application_id": app_id, "application_status": rec.status, **st}

    # ------------------------------------------------------------------ start
    def start(self, app_id: str, idempotency_key: str | None = None) -> tuple[dict, bool]:
        """Returns (status, created). Duplicate requests return the existing run instead of starting another."""
        rec = self.apps.get(app_id)
        if rec.status in ("APPROVED", "REJECTED"):
            raise Conflict("A final decision has already been recorded for this application")
        if app_id in self._active:
            return self.status(app_id), False
        if idempotency_key and (app_id, idempotency_key) in self._keys:
            rid = self._keys[(app_id, idempotency_key)]
            return {"application_id": app_id, **self.s.read_json(self.status_path(app_id, rid), {})}, False
        missing = self.cfg.missing_live_credentials() if self.mode_for(rec) == "LIVE" else []
        if missing:
            raise Conflict(f"LIVE mode requires configuration: {', '.join(missing)}. Nothing was started and no fallback to REPLAY was made.")
        run_id = new_id()
        self._active[app_id] = run_id
        if idempotency_key:
            self._keys[(app_id, idempotency_key)] = run_id
        rec.latest_run_id, rec.status = run_id, "VERIFYING"
        self.apps.save(rec)
        self._set_status(app_id, run_id, run_id=run_id, state="RUNNING", mode=self.mode_for(rec), started_at=utc(), stage="queued")
        self.audit.log(app_id, "verification.started", "system", run_id=run_id, mode=self.mode_for(rec))
        self._tasks[run_id] = asyncio.create_task(self._run(app_id, run_id))
        return self.status(app_id), True

    async def wait(self, app_id: str) -> None:
        rid = self._active.get(app_id) or self.apps.get(app_id).latest_run_id
        t = self._tasks.get(rid)
        if t:
            await asyncio.shield(t)

    # ------------------------------------------------------------------ run
    async def _run(self, app_id: str, run_id: str) -> None:
        t0 = time.monotonic()
        emit = lambda et, msg="", **kw: self.hub.emit(app_id, run_id, et, msg, **kw)  # noqa: E731
        try:
            rec = self.apps.get(app_id)
            form = rec.form.model_dump()
            mode = self.mode_for(rec)
            emit("verification.started", f"Verification started in {mode} mode", metadata={"mode": mode,
                 "llm_research_layer": "executed" if mode == "LIVE" else "bypassed (replay)"})
            emit("document.extraction.started", f"{len(rec.documents)} supporting document(s)")
            emit("document.extraction.completed", "Document text extracted locally; only normalised fields are used for research",
                 metadata={"documents": len(rec.documents)})
            checks = profile_scorecard.format_check_evidence(form, app_id, run_id)  # offline GSTIN/PAN/CIN checks, every mode
            for e in checks:
                emit("evidence.collected", e.field_name, agent_name="registry", tool_name="identifier_check", metadata=evidence_meta(e))
            emit("checks.completed", f"{len(checks)} offline identifier check(s)", metadata={"count": len(checks)})
            registry: list[Evidence] = []
            if mode == "LIVE":
                from ..agents.runner import run_research
                # Levels 1 and 2: free public sources (search + fetch, citations) and deeper validation, done by the research agents.
                run_cfg = self.cfg.model_copy(update={"claude_local_cache": False, "refresh_cache": True}) if app_id in self.fresh else self.cfg
                research = await run_research(run_cfg, app_id, run_id, form, emit)
                u = research.get("usage", {})
                emit("cache.report", f"Claude local cache: {u.get('local_cache_hits', 0)} hit(s) of {u.get('claude_calls', 0) + u.get('local_cache_hits', 0)} call(s); "
                     f"fresh run: {'yes' if app_id in self.fresh else 'no'}", metadata={"local_cache_hits": u.get("local_cache_hits", 0), "fresh": app_id in self.fresh})
                l3_client = self._level3_client()
                if l3_client is not None:
                    # Level 3: the paid registry is used only for what levels 1-2 could not verify (always includes land-border data).
                    gaps = self._level3_gaps(app_id, run_id, form, checks + research["evidence"])
                    if gaps:
                        emit("escalation.decided", f"Level 3 (Probe42) needed for: {', '.join(gaps)}", metadata={"level": 3, "items": gaps})
                        emit("tool.started", f"{l3_client.source_label} (level 3)", agent_name="registry", tool_name="probe42")
                        reg = await probe42_evidence.collect(self.cfg, form, app_id, run_id, l3_client)  # deterministic, MCA-derived, cited to Probe42
                        registry, form = reg["evidence"], reg["form"]
                        if reg["gstin_confirmed"]:  # the registry lists this GSTIN: the offline pattern check is superseded
                            checks = [c for c in checks if c.field_name != "gstin.format"]
                        for e in registry:
                            emit("evidence.collected", e.field_name, agent_name=e.agent_name, tool_name="probe42", metadata=evidence_meta(e))
                        emit("tool.completed", f"{len(registry)} record(s) from {l3_client.source_label}", agent_name="registry", tool_name="probe42")
                        emit("registry.completed", f"{len(registry)} Probe42 registry record(s)", metadata={"count": len(registry), "provider": "probe42"})
                    else:
                        emit("escalation.decided", "Levels 1-2 verified every field Probe42 could supply; Level 3 not used", metadata={"level": 3, "items": []})
            elif mode == Mode.REPLAY_FIXTURE.value:  # a recorded live run: parsing, verify and scoring only, no API and no network
                from ..agents import fixture_replay
                research = fixture_replay.replay_research(fixture_replay.load(self.cfg, form["applicant"].get("cin") or ""), app_id, run_id, emit)
            else:
                research = self._replay_research(rec, app_id, run_id, emit)
            evidence: list[Evidence] = checks + registry + research["evidence"]  # free-source citations are kept next to Probe42's
            self.s.write_json(self.s.run_dir(app_id, run_id) / "research_findings.json",
                              {"mode": mode, "agents": research["agents"], "usage": research.get("usage", {})})
            out = verification_service.compute(application_id=app_id, run_id=run_id, form=form, evidence=evidence, tasks=[],
                                               cfg_dir=self.cfg.config_dir, mode=mode)
            u = research.get("usage", {}) or {}
            out["profile"]["usage"] = {k: u.get(k) for k in ("prompt_tokens", "output_tokens", "cache_write_tokens", "cache_read_tokens", "web_searches", "web_fetches",
                                                              "estimated_cost_usd", "cost_by_agent_usd", "claude_calls", "local_cache_hits")}  # the run's cost, for the UI footer
            from ..utils.identifiers import decode_cin, entity_type_conflict
            if conflict := entity_type_conflict(form["applicant"].get("name") or "", decode_cin(form["applicant"].get("cin") or "")):
                out["profile"]["flags"].append({"item": "entity_type", "severity": "review", "message": conflict})  # recorded, the input is unchanged
                emit("manual_review.required", conflict, agent_name="registry", execution_status="ENTITY_TYPE_CONFLICT")
            emit("evidence.aggregated", f"{len(out['evidence'])} evidence records aggregated", metadata={"count": len(out["evidence"])})
            emit("verification.completed", "Cross-verification complete")
            emit("ownership.calculated", "Ownership graph computed", metadata={"incomplete": out["ownership"]["incomplete_totals"]})
            emit("scoring.completed", f"Score {out['scorecard']['overall_confidence']}", metadata=out["scorecard"]["metrics"])
            emit("profile.scored", f"Profile trust score {out['profile']['score']}",
                 metadata={"score": out["profile"]["score"], "band": out["profile"]["band"], "flags": len(out["profile"]["flags"]),
                           "sections": {x["id"]: x["score"] for x in out["profile"]["sections"]}})
            await self._explain(app_id, run_id, out, mode)
            await self._write_notes(run_id, out, mode, emit)
            emit("recommendation.generated", out["recommendation"]["recommendation"],
                 metadata={"recommendation": out["recommendation"]["recommendation"]})
            open_tasks = [t for t in out["tasks"] if t["task_status"] == "OPEN"]
            if open_tasks:
                emit("manual_review.required", f"{len(open_tasks)} manual verification task(s)", metadata={"tasks": len(open_tasks)})
            self._persist(app_id, run_id, 1, out, mode)
            rec = self.apps.get(app_id)
            rec.status = "PENDING_HUMAN_REVIEW"
            self.apps.save(rec)
            dur = round(time.monotonic() - t0, 2)
            self._set_status(app_id, run_id, state="COMPLETED", stage="finished", duration_s=dur, finished_at=utc(),
                             recommendation=out["recommendation"]["recommendation"], revision=1)
            self.audit.log(app_id, "verification.completed", "system", run_id=run_id, recommendation=out["recommendation"]["recommendation"],
                           weightage_version=out["scorecard"]["weightage_version"], rules_version=out["scorecard"]["rules_version"])
            self.audit.usage(app_id, {"run_id": run_id, "mode": mode, "duration_s": dur, "manual_tasks": len(open_tasks),
                                      **research.get("usage", {})})
            emit("verification.finished", "Pending human review", metadata={"final_decision_status": "PENDING_HUMAN_REVIEW"})
        except Exception as exc:  # noqa: BLE001 - surface any failure on the stream and in status
            log.exception("verification failed")
            self._set_status(app_id, run_id, state="FAILED", error=f"{type(exc).__name__}: {str(exc)[:300]}")
            rec = self.apps.get(app_id)
            rec.status = "SUBMITTED"
            self.apps.save(rec)
            self.audit.log(app_id, "verification.failed", "system", run_id=run_id, error=type(exc).__name__)
            emit("verification.failed", f"{type(exc).__name__}: {str(exc)[:200]}", execution_status="FAILED")
        finally:
            self._active.pop(app_id, None)
            self._tasks.pop(run_id, None)

    # Profile items Probe42 can supply. When levels 1-2 leave any of them unverified, level 3 is used.
    LEVEL3_ITEMS = ("t02", "t03", "t08", "t09", "t14", "t15", "t16", "t17", "t18", "t19", "t20", "t21", "t22")  # tests the company registry (Probe42) can supply

    def _level3_client(self):
        """Level-3 data source: the stored company database by default (no API call); the live API only when configured to."""
        from ..clients.company_database import CompanyDatabaseClient
        from ..clients.probe42_client import Probe42Client
        api = Probe42Client(self.cfg)
        src = self.cfg.level3_source
        if src not in ("api", "database", "database_then_api"):
            return None  # "off": open-source research only
        if src == "api":
            return api if api.configured() else None
        db = CompanyDatabaseClient(self.cfg.company_db_dir, fallback=api if src == "database_then_api" else None)
        return db if db.configured() else None

    def _level3_gaps(self, app_id: str, run_id: str, form: dict, evidence: list[Evidence]) -> list[str]:
        """Deterministic: score the evidence gathered so far and list the Probe42-suppliable items that are not verified."""
        try:
            out = verification_service.compute(application_id=app_id, run_id=run_id, form=form, evidence=list(evidence), tasks=[],
                                               cfg_dir=self.cfg.config_dir, mode="LIVE")
            items = {i["id"]: i["status"] for sec in out["profile"]["sections"] for i in sec["items"]}
        except Exception as exc:  # noqa: BLE001 - if the interim score cannot be made, use the paid source rather than skip it
            log.warning("level-3 gap check failed (%s); escalating", type(exc).__name__)
            return list(self.LEVEL3_ITEMS)
        return [i for i in self.LEVEL3_ITEMS if items.get(i, "unverified") != "verified"]

    # ------------------------------------------------------------------ replay research
    def _replay_research(self, rec, app_id: str, run_id: str, emit) -> dict:
        fixtures: list[dict] = []
        if rec.demo_case_id:
            p = ROOT / "demo_cases" / rec.demo_case_id / "evidence_fixtures.json"
            if p.exists():
                fixtures = json.loads(p.read_text(encoding="utf-8"))
        evidence, agents = [], {}
        alias = {"government": "registry", "digital_presence": "digital"}  # demo fixtures were written with the earlier agent names
        for name in AGENTS:
            emit("agent.started", f"{name} agent (replayed from labelled synthetic fixtures)", agent_name=name,
                 metadata={"replay": True, "llm": "bypassed"})
            mine = [f for f in fixtures if alias.get(f["agent_name"], f["agent_name"]) == name]
            emit("tool.started", "replay_fixture", agent_name=name, tool_name="replay_fixture")
            for f in mine:
                e = Evidence(application_id=app_id, verification_run_id=run_id, **{**f, "agent_name": name})
                evidence.append(e)
                if e.access_status.value in ("ACCESSIBLE", "SEARCH_SNIPPET_ONLY", "MANUAL_EVIDENCE"):
                    emit("evidence.collected", e.field_name, agent_name=name, metadata=evidence_meta(e))
                else:
                    emit("evidence.unavailable", f"{e.field_name}: {e.access_status.value}", agent_name=name,
                         execution_status=e.access_status.value, metadata=evidence_meta(e))
            emit("tool.completed", f"{len(mine)} fixture record(s)", agent_name=name, tool_name="replay_fixture")
            emit("agent.completed", f"{name}: {len(mine)} record(s)", agent_name=name)
            agents[name] = {"status": "REPLAYED", "evidence_count": len(mine), "synthetic": True, "tool_calls": 0}
        if not fixtures:
            emit("evidence.unavailable", "No fixtures for this application in REPLAY mode; all fields remain unverified",
                 execution_status="NO_FIXTURES")
        return {"evidence": evidence, "agents": agents, "usage": {"external_calls": 0}}

    # ------------------------------------------------------------------ table notes
    async def _write_notes(self, run_id: str, out: dict, mode: str, emit) -> None:
        profile = out["profile"]
        profile["notes_source"] = "template"
        if mode != "LIVE" or not self.cfg.llm_notes:
            return
        try:
            from ..agents.runner import write_notes
            obj = await write_notes(self.cfg, run_id, profile_scorecard.notes_payload(profile))
            judged = profile_scorecard.apply_ai_scores(profile, obj) if self.cfg.llm_judge else 0
            n = profile_scorecard.apply_ai_notes(profile, obj)
            if n:
                profile["notes_source"] = "ai"
            emit("notes.generated", f"{n} table note(s) written from the cited sources; {judged} row(s) judged for agreement", metadata={"count": n, "judged": judged})
        except Exception as exc:  # noqa: BLE001 - notes are explanatory only: the template notes stay
            log.warning("notes agent failed: %s", type(exc).__name__)
            emit("notes.generated", f"Notes agent failed ({type(exc).__name__}); template notes kept", metadata={"count": 0})

    # ------------------------------------------------------------------ explain
    async def _explain(self, app_id: str, run_id: str, out: dict, mode: str) -> None:
        rec, tasks = out["recommendation"], out["tasks"]
        text = recommendation_service.template_summary(rec, {}, out["rules"], [t for t in tasks if t["task_status"] == "OPEN"], mode)
        source = "deterministic_template"
        if mode == "LIVE" and self.cfg.llm_explanation:
            try:
                from ..agents.runner import explain
                text = await explain(self.cfg, app_id, run_id, out)
                source = "recommendation_agent"
            except Exception as exc:  # noqa: BLE001 - explanation failure must not lose the verification
                log.warning("recommendation agent failed: %s", type(exc).__name__)
                source = f"deterministic_template (agent failed: {type(exc).__name__})"
        rec["explanation"], rec["explanation_source"] = text, source

    # ------------------------------------------------------------------ persistence / recalculation
    def _persist(self, app_id: str, run_id: str, rev: int, out: dict, mode: str) -> None:
        research = self.s.read_json(self.s.run_dir(app_id, run_id) / "research_findings.json", {})
        self.results.save(app_id, run_id, rev, {
            "research_findings": research,
            "evidence": [e.model_dump(mode="json") for e in out["evidence"]],
            "verification_results": {"field_results": out["field_results"], "rules": [r.model_dump(mode="json") for r in out["rules"]],
                                     "adjustments": out["adjustments"], "mode": mode, "revision": rev},
            "ownership": out["ownership"], "scorecard": {**out["scorecard"], "revision": rev}, "profile": {**out["profile"], "revision": rev},
            "recommendation": {**out["recommendation"], "revision": rev, "mode": mode}})
        self.s.write_json(self.s.app_dir(app_id) / "manual_tasks.json", out["tasks"])

    def recalculate(self, app_id: str, officer: str) -> dict:
        rec = self.apps.get(app_id)
        if not rec.latest_run_id:
            raise NotFound("No verification run to recalculate")
        if app_id in self._active:
            raise Conflict("Verification is still running")
        run_id = rec.latest_run_id
        rev = self.results.latest_revision(app_id, run_id)
        pending_path = self.s.app_dir(app_id) / "pending_manual_evidence.json"
        pending = self.s.read_json(pending_path, [])
        evidence = [Evidence(**e) for e in self.results.load(app_id, run_id, "evidence", rev) + pending]
        tasks = self.s.read_json(self.s.app_dir(app_id) / "manual_tasks.json", [])
        mode = self.results.load(app_id, run_id, "recommendation", rev).get("mode", self.mode_for(rec))
        out = verification_service.compute(application_id=app_id, run_id=run_id, form=rec.form.model_dump(), evidence=evidence, tasks=tasks,
                                           cfg_dir=self.cfg.config_dir, mode=mode)
        open_tasks = [t for t in out["tasks"] if t["task_status"] == "OPEN"]
        r = out["recommendation"]
        r["explanation"] = recommendation_service.template_summary(r, {}, out["rules"], open_tasks, mode)
        r["explanation_source"] = "deterministic_template (recalculation)"
        self._persist(app_id, run_id, rev + 1, out, mode)
        self.s.write_json(pending_path, [])
        self.audit.log(app_id, "results.recalculated", officer, run_id=run_id, revision=rev + 1, recommendation=r["recommendation"],
                       score=out["scorecard"]["overall_confidence"])
        self.hub.emit(app_id, run_id, "scoring.completed", f"Recalculated (revision {rev + 1})", metadata=out["scorecard"]["metrics"])
        return {"revision": rev + 1, "recommendation": r, "scorecard": out["scorecard"], "open_tasks": len(open_tasks)}

    LEVEL2_MIN_SCORE = 80.0  # at or above this the level-1 result is accepted and no level-2 step is offered

    async def level2(self, app_id: str, officer: str = "ui", emit=None) -> dict:
        """Level 2: the stored company record for this CIN goes to the model for a row-by-row reassessment, the score is recomputed from the
        registry evidence, and level 1 is compared with level 2. No record -> nothing is changed."""
        from ..clients.company_database import CompanyDatabaseClient
        from . import level2_reassess as l2
        say = emit or (lambda *a, **k: None)
        rec = self.apps.get(app_id)
        if not rec.latest_run_id:
            raise NotFound("No verification run for this application")
        if app_id in self._active:
            raise Conflict("Verification is still running")
        run_id = rec.latest_run_id
        rev = self.results.latest_revision(app_id, run_id)
        profile = self.results.load(app_id, run_id, "profile", rev)
        if profile.get("level2_done"):
            raise Conflict("Level 2 analysis has already been run for this company")
        if profile.get("score", 0) >= self.LEVEL2_MIN_SCORE:
            raise Conflict(f"The trust score is already {self.LEVEL2_MIN_SCORE:g} or higher; level 2 is not needed")
        form = rec.form.model_dump()
        cin = (form["applicant"].get("cin") or "").strip().upper()
        no_data = {"available": False, "cin": cin, "message": "We don't have sufficient data for this company with us."}
        say("level2.lookup", f"Looking for {cin or 'the CIN'} in the company database")
        db = CompanyDatabaseClient(self.cfg.company_db_dir)
        if not cin or not db.configured() or db._find(cin) is None:
            self.audit.log(app_id, "level2.no_data", officer, run_id=run_id, cin=cin)
            say("level2.no_data", no_data["message"])
            return no_data
        record = await db.company_comprehensive(cin)
        text, stats = l2.compact_record(record)
        co = (record.get("data") if isinstance(record.get("data"), dict) else record).get("company") or {}
        say("level2.record_found", f"Record found: {co.get('legal_name') or cin}", metadata={"name": co.get("legal_name"), "last_updated": (record.get("metadata") or {}).get("last_updated"),
                                                                                                "sections": len(record.get("data", record)) if isinstance(record.get("data", record), dict) else 0})
        say("level2.prepared", f"Company record prepared for the model: {stats['sent_chars'] // 1024} KB of {stats['original_chars'] // 1024} KB"
                               + (" (long lists shortened)" if stats["shortened"] else " (complete)"), metadata=stats)
        mode = self.results.load(app_id, run_id, "recommendation", rev).get("mode", self.mode_for(rec))
        reg = await probe42_evidence.collect(self.cfg, form, app_id, run_id, db)
        if not reg["evidence"]:
            say("level2.no_data", no_data["message"])
            return no_data
        old = [Evidence(**e) for e in self.results.load(app_id, run_id, "evidence", rev)]
        old = [e for e in old if e.provider_name != "probe42"]  # a repeat never doubles the registry records
        if reg["gstin_confirmed"]:
            old = [e for e in old if e.field_name != "gstin.format"]
        say("level2.scoring", f"Filling the missing checks from the company record ({len(reg['evidence'])} record fields)")
        tasks = self.s.read_json(self.s.app_dir(app_id) / "manual_tasks.json", [])
        out = verification_service.compute(application_id=app_id, run_id=run_id, form=reg["form"], evidence=old + reg["evidence"], tasks=tasks,
                                           cfg_dir=self.cfg.config_dir, mode=mode)
        out["profile"], filled = l2.merge_gaps(profile, out["profile"])  # level 2 only fills what level 1 was missing
        reassessed, summary, err = 0, "", ""
        if mode == "LIVE":
            say("level2.reassessing", "The model is reading the full company record to explain what it adds to the missing checks")
            try:
                obj = await l2.reassess(self.cfg, app_id, run_id, text, profile)
                reassessed = l2.apply_reassessment(out["profile"], obj)
                summary = str(obj.get("summary") or "")[:700]
                say("level2.reassessed", f"{reassessed} check(s) reassessed", metadata={"count": reassessed})
            except Exception as exc:  # noqa: BLE001 - the recomputed score stands; only the model's comments are missing
                err = f"{type(exc).__name__}"
                log.warning("level 2 reassessment failed: %s", err)
                say("level2.reassess_failed", f"The model reassessment failed ({err}); the score was still recomputed from the record", execution_status="FAILED")
        else:
            say("level2.reassessing", "Replay mode: the model step is skipped")
        await self._explain(app_id, run_id, out, mode)
        comparison = l2.compare(profile, out["profile"], rev, rev + 1, filled)
        out["profile"].update(level2_done=True, level2={**comparison, "summary": summary, "reassessed": reassessed, "reassess_error": err, "record": stats,
                                                          "model": self.cfg.claude_research_model if mode == "LIVE" else None})
        self._persist(app_id, run_id, rev + 1, out, mode)
        self.audit.log(app_id, "level2.completed", officer, run_id=run_id, revision=rev + 1, cin=cin, score_before=profile.get("score"), score_after=out["profile"]["score"])
        say("level2.compared", f"Score {profile.get('score')} → {out['profile']['score']}", metadata={"before": profile.get("score"), "after": out["profile"]["score"]})
        return {"available": True, "cin": cin, "revision": rev + 1, "score_before": profile.get("score"), "score_after": out["profile"]["score"]}

    def add_manual_evidence(self, app_id: str, evidence: Evidence) -> None:
        """Stage manual evidence; recalculate() folds it into a NEW revision (earlier revisions stay untouched)."""
        pending = self.s.app_dir(app_id) / "pending_manual_evidence.json"
        cur = self.s.read_json(pending, [])
        cur.append(evidence.model_dump(mode="json"))
        self.s.write_json(pending, cur)
