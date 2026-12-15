"""Parallel prefetch: the obvious first tool calls of every agent run at once, before any model turn.

Without it each agent spends its first model turns asking for searches whose arguments are fully determined by the form
(registry lookup by CIN, "<name> official website", news for <name> ...), one call per slow model round trip. Here they run
concurrently through the same MCP server the agents use, and each agent receives its own results in its first message.
URLs returned by these calls are added to the run's provider URLs, so citation validation treats them exactly like URLs
an agent obtained itself. Agents may still call any allowed tool for what is missing.
"""
from __future__ import annotations

import asyncio
import json
import time

from fastmcp import Client

from ..utils.logger import get_logger

log = get_logger("gem.agents.prefetch")
MAX_RESULTS_PER_CALL = 6
MAX_TEXT = 420
PLAYBOOK_TEXT = 1600  # playbook pages carry the cited field values, so they keep a longer excerpt


def plan(form: dict, app_id: str, playbook: bool = True) -> dict[str, list[tuple[str, dict]]]:
    """Tool calls per agent whose arguments come straight from the submitted form."""
    a = form["applicant"]
    name, cin, gstin = a.get("name", ""), a.get("cin", ""), a.get("gstin", "")
    brand = a.get("brand") or ""
    p: dict[str, list[tuple[str, dict]]] = {k: [] for k in ("government", "ownership", "digital_presence", "media", "public_intelligence")}
    if gstin:
        p["government"].append(("validate_gstin", {"gstin": gstin}))
    if cin:
        p["government"].append(("validate_cin", {"cin": cin}))
    if playbook and cin and name:  # tier 1 of the source playbook: fixed free pages, no open web search (see config/source_playbook.json)
        p["government"].append(("fetch_playbook_sources", {"cin": cin, "legal_name": name, "gstin": gstin if len(gstin) == 15 else "", "tier": 1,
                                                          "fields": ["cin", "legal_name", "pan", "gstin", "nature_of_business", "incorporation_date",
                                                                     "registered_address", "directors_and_din", "filings_capital"], "application_id": app_id}))
    if playbook and cin and name:  # the ownership agent used to call this tool itself with wrong arguments: its first page is fetched for it
        p["ownership"].append(("fetch_playbook_sources", {"cin": cin, "legal_name": name, "gstin": "", "tier": 1, "fields": ["shareholding_pct"],
                                                         "application_id": app_id}))
    p["digital_presence"] += [("unified_web_search", {"query": f"{name} official website", "application_id": app_id}),
                              ("marketplace_presence", {"company_or_brand": brand or name, "application_id": app_id})]
    p["media"] += [("social_profile_search", {"company_name": name, "application_id": app_id}),
                   ("news_search", {"company_name": name, "application_id": app_id})]
    p["public_intelligence"].append(("tavily_search", {"query": f'"{name}" acquisition OR investment OR stake OR "joint venture"',
                                                      "application_id": app_id}))
    return p


def compact(payload) -> dict:
    """Keep what an agent needs to reason about a result; drop bulk."""
    if not isinstance(payload, dict):
        return {"raw": str(payload)[:MAX_TEXT]}
    out = {k: payload.get(k) for k in ("provider", "status", "error_code", "error_message", "access_status", "evidence_gap") if payload.get(k)}
    res = []
    for r in (payload.get("results") or [])[:MAX_RESULTS_PER_CALL]:
        item = {k: r.get(k) for k in ("title", "url", "published_date", "source_type", "access_status") if r.get(k)}
        if r.get("text"):
            item["text"] = str(r["text"])[:PLAYBOOK_TEXT if payload.get("provider") == "source_playbook" else MAX_TEXT]
        if r.get("extra"):
            ex = json.dumps(r["extra"], default=str)
            item["extra"] = r["extra"] if len(ex) <= MAX_TEXT * 2 else {"truncated": ex[:MAX_TEXT * 2]}
        res.append(item)
    out["results"] = res
    if isinstance(payload.get("responses"), list):
        out["responses"] = [compact(x) for x in payload["responses"]][:3]
    return out


def urls_in(obj, out: set[str]) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == "url" and isinstance(v, str):
                out.add(v)
            else:
                urls_in(v, out)
    elif isinstance(obj, list):
        for v in obj:
            urls_in(v, out)


async def run(mcp_url: str, calls: dict[str, list[tuple[str, dict]]], emit, timeout: float) -> tuple[dict[str, list[dict]], set[str], dict]:
    """Run every planned call concurrently. Returns (results per agent, provider URLs, provider counts)."""
    results: dict[str, list[dict]] = {k: [] for k in calls}
    urls: set[str] = set()
    providers: dict[str, int] = {}
    flat = [(agent, tool, args) for agent, lst in calls.items() for tool, args in lst]
    if not flat:
        return results, urls, providers

    from .mcp_client import in_process_server
    async with Client(in_process_server() or mcp_url, timeout=timeout) as c:
        async def one(agent: str, tool: str, args: dict) -> None:
            emit("tool.started", f"{tool} (prefetch)", agent_name=agent, tool_name=tool, metadata={"prefetch": True})
            t0 = time.monotonic()
            try:
                res = await asyncio.wait_for(c.call_tool(tool, args, raise_on_error=False), timeout=timeout)
                payload = res.structured_content or (json.loads(res.content[0].text) if res.content else {})
            except Exception as exc:  # noqa: BLE001 - a failed prefetch just leaves the agent to search itself
                log.warning("prefetch %s failed: %s", tool, type(exc).__name__)
                emit("tool.failed", f"{tool} (prefetch): {type(exc).__name__}", agent_name=agent, tool_name=tool, execution_status="ERROR",
                     metadata={"prefetch": True})
                results[agent].append({"tool": tool, "args": {k: v for k, v in args.items() if k != "application_id"}, "status": "ERROR",
                                       "error": type(exc).__name__})
                return
            urls_in(payload, urls)
            prov = payload.get("provider") if isinstance(payload, dict) else None
            if prov:
                providers[prov] = providers.get(prov, 0) + 1
            emit("tool.completed", f"{tool} (prefetch)", agent_name=agent, tool_name=tool,
                 metadata={"prefetch": True, "status": payload.get("status") if isinstance(payload, dict) else None,
                           "duration_ms": int((time.monotonic() - t0) * 1000)})
            results[agent].append({"tool": tool, "args": {k: v for k, v in args.items() if k != "application_id"}, "result": compact(payload)})

        await asyncio.gather(*(one(a, t, g) for a, t, g in flat))
    return results, urls, providers


def context_block(results: list[dict]) -> str:
    if not results:
        return ""
    return ("\n\nPREFETCHED TOOL RESULTS for your role. These calls were already made in parallel; do NOT repeat them. Use their URLs as "
            "sources, call tools only for what is still missing (for example opening the official website you identified), then answer.\n"
            + json.dumps(results, default=str)[:9000])
