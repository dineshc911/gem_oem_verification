"""ADK orchestration. The research agents (list in keys.AGENT_KEYS) run concurrently, each in its own Runner and
session (see runner.run_research), so a slow agent cannot delay or cancel the others. build_research_team keeps the
single ParallelAgent form for callers that want one ADK agent tree."""
from __future__ import annotations

from google.adk.agents import ParallelAgent

from ..config import Settings
from . import digital_presence_agent, government_agent, media_agent, ownership_agent, public_intelligence_agent
from .base import RunTracker
from .keys import AGENT_KEYS
from .model_factory import build_model

MODULES = [government_agent, ownership_agent, digital_presence_agent, media_agent, public_intelligence_agent]
assert [m.AGENT_KEY for m in MODULES] == AGENT_KEYS, "keys.AGENT_KEYS and the orchestrator modules must match"
OUTPUT_KEYS = {m.AGENT_KEY: m.OUTPUT_KEY for m in MODULES}


def build_agents(s: Settings, tracker: RunTracker) -> dict:
    model = build_model(s)
    return {m.AGENT_KEY: m.build(s, model, tracker) for m in MODULES}


def build_research_team(s: Settings, tracker: RunTracker) -> ParallelAgent:
    model = build_model(s)
    return ParallelAgent(name="research_team", description="Runs the research agents in parallel",
                         sub_agents=[m.build(s, model, tracker) for m in MODULES])
