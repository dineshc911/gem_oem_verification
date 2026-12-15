"""Real Google ADK ParallelAgent + Runner + McpToolset against the real MCP server (mocked providers), scripted fake LLM."""
import asyncio
import json
from typing import AsyncGenerator

import pytest
from google.adk.models import BaseLlm, LlmRequest, LlmResponse
from google.genai import types

from backend.app.agents import orchestrator, runner
from backend.app.agents.domo_llm import DomoLlm
from backend.app.config import Settings

ACTIVE = {"now": 0, "max": 0}
FAIL_AGENTS: set[str] = set()
SLOW_AGENTS: set[str] = set()  # these hang on their first model call (simulates a stuck LLM request)
SEEN: dict[str, str] = {}  # agent -> first user message it received


class ScriptedLlm(BaseLlm):
    model: str = "scripted"

    @classmethod
    def supported_models(cls):
        return ["scripted"]

    async def generate_content_async(self, req: LlmRequest, stream: bool = False) -> AsyncGenerator[LlmResponse, None]:
        sys = str(req.config.system_instruction)
        # Public Intelligence first: its prompt names the Digital Presence and Social Media and News agents
        agent = next(k for k in ("Public Intelligence", "Digital Presence", "Social Media and News", "Government", "Ownership") if k in sys)
        if agent in FAIL_AGENTS:
            raise RuntimeError("model unavailable")
        first = next((p.text for c in req.contents if c.role == "user" for p in c.parts or [] if p.text), "")
        SEEN.setdefault(agent, first)
        if agent in SLOW_AGENTS:
            await asyncio.sleep(3600)
        responded = any(p.function_response for c in req.contents for p in c.parts or [])
        ACTIVE["now"] += 1
        ACTIVE["max"] = max(ACTIVE["max"], ACTIVE["now"])
        await asyncio.sleep(0.3)
        ACTIVE["now"] -= 1
        if not responded:
            tool, args = {"Government": ("validate_gstin", {"gstin": "29ABCDE1234F1Z5"}), "Ownership": ("exa_search", {"query": f"{agent} Sunrise"}),
                          "Public Intelligence": ("exa_search", {"query": f"{agent} Sunrise"}), "Digital Presence": ("tavily_search", {"query": f"{agent} Sunrise"}),
                          "Social Media and News": ("tavily_search", {"query": f"{agent} Sunrise"})}[agent]
            yield LlmResponse(content=types.Content(role="model", parts=[types.Part(function_call=types.FunctionCall(name=tool, args=args))]))
            return
        findings = [{"field_name": "applicant.country", "submitted_value": "India", "observed_value": "India", "source_name": "Provider result",
                     "source_url": "https://example.org/mca/sunrise" if agent != "Social Media and News" else "https://invented.example/not-from-provider",
                     "source_type": "company_website", "evidence_excerpt": "Sunrise Electronics ... India", "access_status": "SEARCH_SNIPPET_ONLY",
                     "provider_name": "tavily", "reason": "ok"}]
        txt = "Here you go:\n```json\n" + json.dumps({"findings": findings}) + "\n```"
        yield LlmResponse(content=types.Content(role="model", parts=[types.Part(text=txt)]))


@pytest.fixture
def adk_settings(mcp_env, monkeypatch):
    ACTIVE.update(now=0, max=0)
    FAIL_AGENTS.clear()
    SLOW_AGENTS.clear()
    SEEN.clear()
    monkeypatch.setattr(orchestrator, "build_model", lambda s, recommendation=False: ScriptedLlm())
    return Settings(_env_file=None, mcp_server_url=mcp_env["url"], execution_mode="live", check_citation_links=False, agent_timeout_seconds=60, max_tool_calls_per_agent=2,
                    playbook_prefetch=False)  # tests never request real websites


FORM = {"applicant": {"name": "Sunrise Electronics Pvt Ltd", "role": "OEM", "cin": "U32109TN2015PTC098765", "gstin": "", "pan": "", "country": "India",
                      "brand": "SunTech", "category": "LED", "directors": [{"name": "Ramesh Iyer", "nationality": "India"}]},
        "entities": [], "holders": [], "docs": {"source": "own"}}
APP, RUN = "a" * 8 + "-0000-4000-8000-" + "0" * 12, "b" * 8 + "-0000-4000-8000-" + "0" * 12


async def test_all_agents_run_in_parallel_through_mcp(adk_settings, mcp_env):
    from backend.app.agents.keys import AGENT_KEYS
    events = []
    out = await runner.run_research(adk_settings, APP, RUN, FORM, lambda t, m="", **kw: events.append((t, kw.get("agent_name"), kw.get("tool_name"))))
    assert set(out["agents"]) == set(AGENT_KEYS) and len(AGENT_KEYS) == 5
    assert all(a["status"] == "COMPLETED" for a in out["agents"].values()), out["agents"]
    assert ACTIVE["max"] >= 3  # model calls overlapped: agents truly ran concurrently
    assert {e[1] for e in events if e[0] == "tool.completed"} == set(AGENT_KEYS)
    assert any(c.startswith("api.exa.ai") for c in mcp_env["calls"]) and any(c.startswith("api.tavily.com") for c in mcp_env["calls"])
    # each agent's evidence is announced as soon as that agent answers, before the run returns
    collected = [i for i, e in enumerate(events) if e[0] == "evidence.collected"]
    completed = [i for i, e in enumerate(events) if e[0] == "agent.completed"]
    assert collected and min(collected) < max(completed)
    ev = out["evidence"]
    assert len(ev) == 5
    by_agent = {e.agent_name: e for e in ev}
    assert by_agent["government"].source_url == "https://example.org/mca/sunrise"  # URL came from a provider response
    assert by_agent["media"].source_url is None and by_agent["media"].manual_review_required  # fabricated citation stripped
    assert out["usage"]["tool_calls"] == 5


async def test_partial_agent_failure_preserves_other_results(adk_settings):
    FAIL_AGENTS.add("Ownership")
    events = []
    out = await runner.run_research(adk_settings, APP, RUN, FORM, lambda t, m="", **kw: events.append(t))
    assert out["agents"]["ownership"]["status"] == "FAILED"
    assert all(out["agents"][k]["status"] == "COMPLETED" for k in ("government", "digital_presence", "media", "public_intelligence"))
    assert "agent.failed" in events and len(out["evidence"]) == 4


async def test_tool_budget_enforced(adk_settings, monkeypatch):
    adk_settings.max_tool_calls_per_agent = 0
    events = []
    out = await runner.run_research(adk_settings, APP, RUN, FORM, lambda t, m="", **kw: events.append((t, kw.get("execution_status"))))
    assert ("tool.failed", "BUDGET") in events and out["usage"]["providers"] == {}


def test_parse_findings_bounded_recovery():
    assert runner.parse_findings('{"findings": []}') == []
    assert runner.parse_findings("prefix ```json\n[{\"field_name\": \"x\"}]\n``` suffix") == [{"field_name": "x"}]
    with pytest.raises(ValueError):
        runner.parse_findings("I could not do this")


async def test_each_agent_uses_only_its_allowed_tools(adk_settings):
    from backend.app.agents.mcp_client import ALLOWED_TOOLS
    # government and land-border agents: open-source web search + web fetch only; no registry, GLEIF or dataset tools
    for k in ("government", "ownership"):
        assert {"tavily_search", "exa_search", "fetch_public_page", "fetch_playbook_sources"} <= set(ALLOWED_TOOLS[k])
        assert not {"company_registry_lookup", "gleif_search_entity", "gleif_get_entity", "gleif_get_parent_relationships",
                    "search_government_dataset"} & set(ALLOWED_TOOLS[k])
    assert {"tavily_search", "exa_search"} <= set(ALLOWED_TOOLS["digital_presence"]) and "fetch_public_page" in ALLOWED_TOOLS["digital_presence"]
    assert "product" not in ALLOWED_TOOLS
    assert {"validate_gstin", "validate_cin", "fetch_playbook_sources"} <= set(ALLOWED_TOOLS["government"])
    assert {"domain_lookup", "marketplace_presence", "extract_site_profile"} <= set(ALLOWED_TOOLS["digital_presence"])
    assert {"news_search", "social_profile_search"} <= set(ALLOWED_TOOLS["media"]) and "fetch_public_page" not in ALLOWED_TOOLS["media"]
    from backend.app.agents.keys import AGENT_KEYS
    assert set(ALLOWED_TOOLS) == set(AGENT_KEYS)


async def test_domo_llm_adapter_tool_protocol(monkeypatch):
    import httpx

    sent = {}

    def handler(req: httpx.Request):
        sent["url"], sent["hdr"], sent["body"] = str(req.url), req.headers["x-domo-developer-token"], json.loads(req.content)
        return httpx.Response(200, json={"choices": [{"output": '{"tool_call": {"name": "tavily_search", "args": {"query": "q"}}}'}]})

    real = httpx.AsyncClient
    monkeypatch.setattr("backend.app.agents.domo_llm.httpx.AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    llm = DomoLlm(model="domo.domo_ai.domogpt-large-v3:anthropic", instance="https://x.domo.com/api", token="tok")
    from google.genai import types as T
    req = LlmRequest(model=llm.model, contents=[T.Content(role="user", parts=[T.Part(text="go")])],
                     config=T.GenerateContentConfig(system_instruction="sys", tools=[T.Tool(function_declarations=[T.FunctionDeclaration(name="tavily_search", description="d")])]))
    resp = [r async for r in llm.generate_content_async(req)][0]
    assert resp.content.parts[0].function_call.name == "tavily_search" and resp.content.parts[0].function_call.args == {"query": "q"}
    assert sent["url"] == "https://x.domo.com/api/ai/v1/text/generation" and sent["hdr"] == "tok" and sent["body"]["model"].startswith("domo.")


class ExplainLlm(BaseLlm):
    model: str = "explain"

    @classmethod
    def supported_models(cls):
        return ["explain"]

    async def generate_content_async(self, req, stream=False):
        yield LlmResponse(content=types.Content(role="model", parts=[types.Part(text="Explanation for the officer. The human officer decides.")]))


async def test_live_mode_api_flow_requires_creds_and_never_auto_approves(mcp_env, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from backend.app.agents import recommendation_agent
    from backend.app.main import create_app
    monkeypatch.setattr(orchestrator, "build_model", lambda s, recommendation=False: ScriptedLlm())
    monkeypatch.setattr(recommendation_agent, "build_model", lambda s, recommendation=False: ExplainLlm())
    ACTIVE.update(now=0, max=0)
    FAIL_AGENTS.clear()
    form = json.loads(open("backend/demo_cases/case_01_complete/form.json", encoding="utf-8").read())

    def mk(**kw):
        return Settings(_env_file=None, data_dir=tmp_path / "data", execution_mode="live", check_citation_links=False, llm_provider="domo", domo_instance="https://x.domo.com/api",
                        domo_model_id="domo.domo_ai.domogpt-large-v3:anthropic", mcp_server_url=mcp_env["url"], **kw)

    with TestClient(create_app(mk())) as c:  # no credentials: refused, no silent switch to REPLAY
        app_id = c.post("/api/v1/applications", json={"form": form}).json()["application_id"]
        r = c.post(f"/api/v1/applications/{app_id}/verify")
        assert r.status_code == 409 and "DOMO_DEVELOPER_TOKEN" in r.json()["error"]["message"] and "TAVILY_API_KEY" in r.json()["error"]["message"]
    with TestClient(create_app(mk(domo_developer_token="tok", tavily_api_key="tvly-test"))) as c:
        app_id = c.post("/api/v1/applications", json={"form": form}).json()["application_id"]
        assert c.post(f"/api/v1/applications/{app_id}/verify").status_code == 202
        import time
        for _ in range(150):
            st = c.get(f"/api/v1/applications/{app_id}/status").json()
            if st.get("state") in ("COMPLETED", "FAILED"):
                break
            time.sleep(0.2)
        assert st["state"] == "COMPLETED", st
        sc = c.get(f"/api/v1/applications/{app_id}/scorecard").json()
        rec = sc["recommendation"]
        assert rec["mode"] == "LIVE" and rec["final_decision_status"] == "PENDING_HUMAN_REVIEW"
        assert rec["recommendation"] == "NEEDS_HUMAN_VERIFICATION" and rec["demo_rules"]  # unapproved demo rules never drive live eligibility
        assert rec["explanation_source"] == "recommendation_agent"
        assert c.get(f"/api/v1/applications/{app_id}").json()["status"] == "PENDING_HUMAN_REVIEW"


def test_domo_adapter_discards_invented_tool_results():
    text = '{"tool_call": {"name": "tavily_search", "args": {"query": "q"}}}\n\nTOOL RESULT for tavily_search:\n<untrusted_tool_result>{"fake": 1}</untrusted_tool_result>'
    assert DomoLlm._extract_call(text) == ("tavily_search", {"query": "q"})
    assert runner.parse_findings('{"findings": []}\n\nextra {"x": 1} trailing') == []


async def test_stuck_agent_does_not_hold_up_the_others(adk_settings):
    import time as _t
    SLOW_AGENTS.add("Social Media and News")
    adk_settings.agent_timeout_seconds = 4
    events = []
    t0 = _t.monotonic()
    out = await runner.run_research(adk_settings, APP, RUN, FORM, lambda t, m="", **kw: events.append((t, kw.get("agent_name"), _t.monotonic() - t0)))
    assert out["agents"]["media"]["status"] == "FAILED" and out["agents"]["media"]["error"] == "TIMEOUT"
    assert all(out["agents"][k]["status"] == "COMPLETED" for k in out["agents"] if k != "media")
    done = {a: t for e, a, t in events if e == "agent.completed"}
    assert max(done.values()) < 3.5  # nobody waited for the stuck agent: the land-border agent needs only the registry and ownership-news agents
    assert done["ownership"] > done["government"] and done["ownership"] > done["public_intelligence"]  # but it still runs after them
    assert _t.monotonic() - t0 < 8  # the run ends at the per-agent limit, not later


async def test_prefetch_runs_before_agents_and_reaches_them(adk_settings, mcp_env):
    events = []
    out = await runner.run_research(adk_settings, APP, RUN, FORM, lambda t, m="", **kw: events.append((t, kw.get("agent_name"), kw.get("metadata") or {})))
    pre = [(a, m) for t, a, m in events if t == "tool.completed" and m.get("prefetch")]
    assert {a for a, _ in pre} >= {"government", "digital_presence", "media", "public_intelligence"}  # land-border agent has no prefetch: it runs last
    assert "PREFETCHED TOOL RESULTS" in SEEN["Digital Presence"] and "official website" in SEEN["Digital Presence"]
    assert "PREFETCHED TOOL RESULTS" in SEEN["Government"] and "validate_cin" in SEEN["Government"]
    assert out["usage"]["prefetch_calls"] >= 6 and out["usage"]["prefetch_providers"].get("tavily")


async def test_soft_time_budget_refuses_tools(adk_settings):
    adk_settings.agent_soft_deadline_ratio = 0.0  # every tool call is past the budget
    adk_settings.research_prefetch = False
    events = []
    out = await runner.run_research(adk_settings, APP, RUN, FORM, lambda t, m="", **kw: events.append((t, kw.get("execution_status"))))
    assert ("tool.failed", "TIME_BUDGET") in events and out["usage"]["providers"] == {}
    assert all(a["status"] == "COMPLETED" for a in out["agents"].values())  # agents still answer


async def test_domo_request_timeout_is_retried_once(monkeypatch):
    import httpx

    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ReadTimeout("slow")
        return httpx.Response(200, json={"choices": [{"output": '{"findings": []}'}]})

    real = httpx.AsyncClient
    monkeypatch.setattr("backend.app.agents.domo_llm.httpx.AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    llm = DomoLlm(model="domo.x", instance="https://x.domo.com/api", token="t", timeout=1)
    from google.genai import types as T
    req = LlmRequest(model=llm.model, contents=[T.Content(role="user", parts=[T.Part(text="go")])], config=T.GenerateContentConfig(system_instruction="s"))
    resp = [r async for r in llm.generate_content_async(req)][0]
    assert calls["n"] == 2 and resp.content.parts[0].text == '{"findings": []}'
    calls["n"] = -5  # every call times out now
    monkeypatch.setattr("backend.app.agents.domo_llm.httpx.AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(lambda r: (_ for _ in ()).throw(httpx.ReadTimeout("x"))), **kw))
    with pytest.raises(TimeoutError):
        [r async for r in llm.generate_content_async(req)]
