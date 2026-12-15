"""media research agent (output key: media_findings)."""
from ..config import Settings
from .base import RunTracker, load_prompt, make_agent

AGENT_KEY = "media"
OUTPUT_KEY = "media_findings"


def build(s: Settings, model, tracker: RunTracker):
    return make_agent(s, model, AGENT_KEY, OUTPUT_KEY, load_prompt("media_agent"), tracker)
