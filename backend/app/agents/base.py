"""Shared ADK agent construction: prompt loading, tool-call budget, and event/URL-capturing tool callbacks."""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from google.adk.agents import LlmAgent
from google.adk.models import LlmResponse
from google.genai import types

from ..config import Settings
from ..utils.logger import get_logger
from .mcp_client import make_toolset

log = get_logger("gem.agents.tools")

PROMPTS = Path(__file__).resolve().parents[1] / "prompts"


def load_prompt(name: str, with_contract: bool = True) -> str:
    text = (PROMPTS / f"{name}.md").read_text(encoding="utf-8")
    if with_contract:
        text += "\n\n" + (PROMPTS / "evidence_contract.md").read_text(encoding="utf-8")
    return text


@dataclass
class RunTracker:
    """Per-run bookkeeping shared by all agents' callbacks (counts, provider URLs, events)."""
    emit: Callable
    max_calls: int
    calls: dict[str, int] = field(default_factory=dict)
    failures: dict[str, int] = field(default_factory=dict)
    model_errors: dict[str, str] = field(default_factory=dict)
    provider_urls: set[str] = field(default_factory=set)
    providers: dict[str, int] = field(default_factory=dict)
    started: dict[str, float] = field(default_factory=dict)  # agent -> monotonic start time
    soft_deadline_s: float | None = None  # after this, tools are refused so the agent answers with what it has


def _urls(obj, out: set[str]) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == "url" and isinstance(v, str):
                out.add(v)
            else:
                _urls(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _urls(v, out)


def make_agent(s: Settings, model, agent_key: str, output_key: str, prompt: str, tracker: RunTracker) -> LlmAgent:
    name = f"{agent_key}_agent"

    def before_tool(tool, args, tool_context):
        n = tracker.calls.get(agent_key, 0) + 1
        tracker.calls[agent_key] = n
        if n > tracker.max_calls:  # bounded tool use: refuse further calls, let the agent finish with what it has
            tracker.emit("tool.failed", f"tool budget ({tracker.max_calls}) exhausted", agent_name=agent_key, tool_name=tool.name, execution_status="BUDGET")
            return {"status": "ERROR", "error_code": "TOOL_BUDGET_EXHAUSTED", "results": [],
                    "error_message": "Tool-call budget exhausted; report remaining fields as unavailable."}
        t0 = tracker.started.get(agent_key)
        if tracker.soft_deadline_s is not None and t0 is not None and time.monotonic() - t0 > tracker.soft_deadline_s:
            tracker.emit("tool.failed", f"time budget ({int(tracker.soft_deadline_s)} s) reached", agent_name=agent_key, tool_name=tool.name,
                         execution_status="TIME_BUDGET")
            return {"status": "ERROR", "error_code": "TIME_BUDGET_EXHAUSTED", "results": [],
                    "error_message": "Time budget reached; stop calling tools and give your final answer now with what you have."}
        tracker.emit("tool.started", tool.name, agent_name=agent_key, tool_name=tool.name)
        return None

    def after_tool(tool, args, tool_context, tool_response):
        resp = tool_response if isinstance(tool_response, dict) else {}
        payload = resp.get("structuredContent") or resp
        _urls(payload, tracker.provider_urls)
        prov = payload.get("provider") if isinstance(payload, dict) else None
        if prov:
            tracker.providers[prov] = tracker.providers.get(prov, 0) + 1
        status = payload.get("status", "OK") if isinstance(payload, dict) else "OK"
        if status in ("ERROR",):
            tracker.failures[agent_key] = tracker.failures.get(agent_key, 0) + 1
            target = args.get("url") or args.get("urls") or args.get("query") if isinstance(args, dict) else None
            reason = str(payload.get("error_message") or "")[:200] if isinstance(payload, dict) else ""
            # the page only shows a plain line; the URL and the reason go to the event metadata and the log
            log.warning("tool failed: agent=%s tool=%s code=%s target=%s reason=%s", agent_key, tool.name, payload.get("error_code"), target, reason)
            tracker.emit("tool.failed", f"{tool.name}: {payload.get('error_code')}", agent_name=agent_key, tool_name=tool.name, execution_status=status,
                         metadata={"target": str(target)[:300], "reason": reason})
        else:
            tracker.emit("tool.completed", tool.name, agent_name=agent_key, tool_name=tool.name,
                         metadata={"status": status, "cache_hit": payload.get("cache_hit") if isinstance(payload, dict) else None})
        return None

    def on_tool_error(tool, args, tool_context, error):
        tracker.failures[agent_key] = tracker.failures.get(agent_key, 0) + 1
        tracker.emit("tool.failed", f"{tool.name}: {type(error).__name__}", agent_name=agent_key, tool_name=tool.name, execution_status="ERROR")
        return {"status": "ERROR", "error_code": "TOOL_EXCEPTION", "results": [], "error_message": type(error).__name__}

    def on_model_error(callback_context, llm_request, error):
        # isolate model failures to this agent so the other parallel agents keep their results
        tracker.model_errors[agent_key] = type(error).__name__
        return LlmResponse(content=types.Content(role="model", parts=[types.Part(text='{"findings": []}')]))

    return LlmAgent(name=name, model=model, description=f"{agent_key} research agent",
                    instruction=lambda _ctx: prompt,  # provider callable: braces in the prompt are not treated as state templates
                    tools=[make_toolset(s, agent_key)], output_key=output_key,
                    before_tool_callback=before_tool, after_tool_callback=after_tool, on_tool_error_callback=on_tool_error, on_model_error_callback=on_model_error)
