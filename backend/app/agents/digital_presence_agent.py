"""digital_presence research agent (output key: digital_presence_findings)."""
from ..config import Settings
from .base import RunTracker, load_prompt, make_agent

AGENT_KEY = "digital_presence"
OUTPUT_KEY = "digital_presence_findings"


def build(s: Settings, model, tracker: RunTracker):
    return make_agent(s, model, AGENT_KEY, OUTPUT_KEY, load_prompt("digital_presence_agent"), tracker)
