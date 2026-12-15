"""Notes agent: writes the table's Notes column from the citations the researchers used. No tools; runs after scoring."""
from google.adk.agents import LlmAgent

from ..config import Settings
from .base import load_prompt
from .model_factory import build_model


def build(s: Settings) -> LlmAgent:
    prompt = load_prompt("notes_agent", with_contract=False)
    return LlmAgent(name="notes_agent", model=build_model(s, recommendation=True), instruction=lambda _c: prompt,
                    description="Writes the per-row notes from the cited sources", output_key="table_notes")
