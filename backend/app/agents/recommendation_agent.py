"""Recommendation/Explanation agent: no tools, runs only after the deterministic engine has finished."""
from google.adk.agents import LlmAgent

from ..config import Settings
from .base import load_prompt
from .model_factory import build_model


def build(s: Settings) -> LlmAgent:
    prompt = load_prompt("recommendation_agent", with_contract=False)
    return LlmAgent(name="recommendation_agent", model=build_model(s, recommendation=True), instruction=lambda _c: prompt,
                    description="Explains the deterministic recommendation", output_key="recommendation_explanation")
