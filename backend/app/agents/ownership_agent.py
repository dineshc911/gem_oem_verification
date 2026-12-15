"""ownership research agent (output key: ownership_findings)."""
from ..config import Settings
from .base import RunTracker, load_prompt, make_agent

AGENT_KEY = "ownership"
OUTPUT_KEY = "ownership_findings"


def build(s: Settings, model, tracker: RunTracker):
    return make_agent(s, model, AGENT_KEY, OUTPUT_KEY, load_prompt("ownership_agent"), tracker)
