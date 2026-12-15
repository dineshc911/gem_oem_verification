"""MCP server settings. Independent of the backend package; reads its own environment."""
from __future__ import annotations

from pathlib import Path

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]  # = backend/


class McpSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=str(ROOT / ".env"), extra="ignore")

    mcp_server_host: str = "127.0.0.1"
    mcp_server_port: int = 8001
    tavily_api_key: str = ""
    exa_api_key: str = ""
    tavily_base_url: str = "https://api.tavily.com"
    exa_base_url: str = "https://api.exa.ai"
    gleif_base_url: str = "https://api.gleif.org/api/v1"
    # company registry slot (Probe42). Paths/header are configurable because they are not yet confirmed against a live account.
    probe42_api_key: str = ""
    probe42_base_url: str = ""  # from Probe42 onboarding docs (sandbox and production differ)
    probe42_base_details_path: str = "/{entity}/{id}/base-details"
    probe42_comprehensive_details_path: str = "/{entity}/{id}/comprehensive-details"
    probe42_api_key_header: str = "x-api-key"
    probe42_api_version: str = ""
    rdap_base_url: str = "https://rdap.org"
    gdelt_base_url: str = "https://api.gdeltproject.org/api/v2"
    data_dir: Path = Path("./data")
    search_cache_enabled: bool = True
    search_cache_ttl_seconds: int = 86400
    max_search_calls_per_application: int = 30
    max_search_results: int = 5
    max_provider_concurrency: int = 4
    tavily_monthly_credit_budget: int = 1000
    exa_monthly_budget: int | None = None
    http_timeout_seconds: int = 30
    max_retries: int = 2
    max_page_bytes: int = 2_000_000
    max_excerpt_chars: int = 1200

    @model_validator(mode="before")
    @classmethod
    def _blank(cls, v):
        if isinstance(v, dict) and v.get("exa_monthly_budget") == "":
            v["exa_monthly_budget"] = None
        return v

    @model_validator(mode="after")
    def _paths(self):
        if not self.data_dir.is_absolute():
            self.data_dir = (ROOT / self.data_dir).resolve()
        return self
