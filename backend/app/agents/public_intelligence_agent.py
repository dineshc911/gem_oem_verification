"""public_intelligence research agent (output key: public_intelligence_findings)."""
from ..config import Settings
from .base import RunTracker, load_prompt, make_agent

AGENT_KEY = "public_intelligence"
OUTPUT_KEY = "public_intelligence_findings"


def build(s: Settings, model, tracker: RunTracker):
    return make_agent(s, model, AGENT_KEY, OUTPUT_KEY, load_prompt("public_intelligence_agent"), tracker)
