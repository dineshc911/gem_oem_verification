"""Configurable model factory. Nothing is hardcoded to a paid model: provider and IDs come from the environment."""
from __future__ import annotations

from ..config import Settings


def build_model(s: Settings, recommendation: bool = False):
    """Return an ADK-compatible model (string id for native Gemini, or a BaseLlm instance)."""
    p = s.llm_provider.lower()
    name = (s.recommendation_model if recommendation and s.recommendation_model else s.llm_model)
    if p == "domo":
        from .domo_llm import DomoLlm
        if not (s.domo_instance and s.domo_model_id):
            raise ValueError("LLM_PROVIDER=domo requires DOMO_INSTANCE and DOMO_MODEL_ID")
        return DomoLlm(model=name or s.domo_model_id, instance=s.domo_instance, token=s.domo_developer_token,
                       timeout=float(s.llm_request_timeout_seconds))
    if not name:
        raise ValueError(f"LLM_MODEL is required for provider '{p}'")
    if p == "gemini":
        return name  # ADK's native Gemini integration reads GOOGLE_API_KEY from the environment
    from google.adk.models.lite_llm import LiteLlm
    if p == "anthropic":
        return LiteLlm(model=name if "/" in name else f"anthropic/{name}", api_key=s.anthropic_api_key or None)
    if p == "ollama":
        return LiteLlm(model=name if "/" in name else f"ollama_chat/{name}", api_base=s.ollama_base_url)
    if p == "litellm":
        return LiteLlm(model=name)
    raise ValueError(f"Unsupported LLM_PROVIDER '{p}'")
