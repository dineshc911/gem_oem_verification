"""government research agent (output key: government_findings)."""
from ..config import Settings
from .base import RunTracker, load_prompt, make_agent

AGENT_KEY = "government"
OUTPUT_KEY = "government_findings"


def build(s: Settings, model, tracker: RunTracker):
    return make_agent(s, model, AGENT_KEY, OUTPUT_KEY, load_prompt("government_agent"), tracker)
