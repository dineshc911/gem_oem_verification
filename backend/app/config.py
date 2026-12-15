"""Backend settings (env / .env). Credentials are only validated for the selected execution mode."""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[1]  # = backend/


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=str(ROOT / ".env"), extra="ignore")

    app_name: str = "gem-oem-verification"
    app_env: str = "development"
    backend_host: str = "127.0.0.1"
    backend_port: int = 8000
    mcp_server_host: str = "127.0.0.1"
    mcp_server_port: int = 8001
    # EMBED_MCP=true mounts the research MCP server inside this backend at /mcp (single deployment).
    # EMBED_MCP=false expects a separately deployed server at MCP_SERVER_URL (python -m backend.app.mcp_server.server).
    embed_mcp: bool = True
    mcp_server_url: str = ""

    llm_provider: str = "gemini"  # gemini | anthropic | ollama | litellm
    llm_model: str = ""
    recommendation_model: str = ""
    domo_instance: str = ""
    domo_developer_token: str = ""
    domo_model_id: str = ""
    google_api_key: str = ""
    anthropic_api_key: str = ""
    tavily_api_key: str = ""
    exa_api_key: str = ""
    gleif_base_url: str = "https://api.gleif.org/api/v1"
    # company registry slot (Probe42): see mcp_server/providers/company_registry_provider.py
    probe42_api_key: str = ""
    probe42_base_url: str = ""
    probe42_base_details_path: str = "/{entity}/{id}/base-details"
    probe42_comprehensive_details_path: str = "/{entity}/{id}/comprehensive-details"
    probe42_api_key_header: str = "x-api-key"
    probe42_api_version: str = ""
    # Verification-pipeline settings. Endpoint paths are from the supplied field listing; the Excel truncates some of them,
    # so every path is overridable. Query-parameter names are NOT in the listing: blank = call refused (never guessed).
    probe42_timeout: int = 30
    probe42_max_retries: int = 3
    # Level 3 source: "off" = not used (open-source web search and fetch only, the default), "database" = stored company files only (no API call), "database_then_api" = files, live API for missing ones, "api" = live only
    level3_source: str = "off"
    company_db_dir: Path = Path("./company_database")
    probe42_request_budget: int = 60  # max Probe42 calls per verification
    probe42_company_path: str = "/probe_pro/companies/{id}/comprehensive-details"
    probe42_datastatus_path: str = "/probe_pro/companies/{id}/datastatus"
    probe42_director_path: str = "/probe_pro/directors/{id}"
    probe42_director_network_path: str = "/probe_pro/director/network"
    probe42_llp_path: str = "/probe_pro/llps/{id}/comprehensive-details"
    probe42_search_path: str = "/probe_pro/entities"
    probe42_documents_path: str = "/probe_reports/companies/{id}/reference-document"
    probe42_document_by_id_path: str = "/probe_reports/companies/{id}/reference-document-by-id"
    probe42_search_filters_param: str = "filters"  # OBSERVED in the sandbox (not from docs): filters=<JSON>
    probe42_network_id_param: str = "din"  # OBSERVED in the sandbox: din=<DIN>; pan= is rejected there
    probe42_document_id_param: str = ""
    probe42_document_type_param: str = ""
    max_ownership_depth: int = 5
    max_ownership_entities: int = 50
    verification_cache_ttl_seconds: int = 86400
    rdap_base_url: str = "https://rdap.org"
    gdelt_base_url: str = "https://api.gdeltproject.org/api/v2"
    ollama_base_url: str = "http://127.0.0.1:11434"

    data_dir: Path = Path("./data")
    config_dir: Path = Path("./config")
    execution_mode: str = "replay"  # live | replay

    search_cache_enabled: bool = True
    search_cache_ttl_seconds: int = 86400
    max_search_calls_per_application: int = 30
    max_tool_calls_per_agent: int = 8
    check_citation_links: bool = True  # drop cited pages whose website does not exist (DNS failure) or that return 404/410
    citation_link_timeout_seconds: float = 6.0
    llm_judge: bool = True  # the notes call also scores how far the cited sites agree on rows worded differently (directors, GSTINs, address, dates)
    llm_notes: bool = True  # one model call after scoring that writes the table's Notes column from the cited sources (template notes if it fails)
    llm_explanation: bool = True  # false: skip the recommendation-agent call (one fewer model round trip); the template text is used
    max_search_results: int = 5
    max_provider_concurrency: int = 4
    tavily_monthly_credit_budget: int = 1000
    exa_monthly_budget: int | None = None
    http_timeout_seconds: int = 30
    agent_timeout_seconds: int = 120  # per agent (agents run independently)
    agent_soft_deadline_ratio: float = 0.6  # share of the timeout after which an agent's tool calls are refused so it answers
    llm_request_timeout_seconds: int = 150  # one model call; retried once on timeout (long JSON answers take more than 45 s)
    playbook_prefetch: bool = True  # tier-1 source-playbook page fetches (real website requests) inside the prefetch
    research_prefetch: bool = True  # run the form-determined first searches of all agents in parallel before any model turn
    prefetch_timeout_seconds: int = 40
    max_retries: int = 2

    enable_excel_export: bool = True
    human_approval_required: bool = True
    allowed_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    # Demo-only officer authorisation: "officer_id:token,officer_id2:token2". NOT production identity management.
    demo_officers: str = "officer1:demo-officer-token"
    log_level: str = "INFO"

    @model_validator(mode="before")
    @classmethod
    def _blank_to_none(cls, values):
        if isinstance(values, dict) and values.get("exa_monthly_budget") == "":
            values["exa_monthly_budget"] = None
        return values

    @model_validator(mode="after")
    def _resolve(self) -> "Settings":
        if self.execution_mode not in ("live", "replay"):
            raise ValueError("EXECUTION_MODE must be 'live' or 'replay'")
        if not self.mcp_server_url:
            self.mcp_server_url = (f"http://{self.backend_host}:{self.backend_port}/mcp" if self.embed_mcp else "http://127.0.0.1:8001/mcp")
        for name in ("data_dir", "config_dir", "company_db_dir"):
            p = getattr(self, name)
            if not p.is_absolute():
                setattr(self, name, (ROOT / p).resolve())
        if os.environ.get("VERCEL") and ROOT in self.data_dir.parents:  # Vercel's deployed files are read-only; only /tmp is writable
            self.data_dir = Path("/tmp/gem-data")
        return self

    def missing_live_credentials(self) -> list[str]:
        """Env vars required for LIVE mode that are unset (always empty in replay)."""
        if self.execution_mode != "live":
            return []
        missing = []
        key = {"gemini": "GOOGLE_API_KEY", "anthropic": "ANTHROPIC_API_KEY", "domo": "DOMO_DEVELOPER_TOKEN"}.get(self.llm_provider)
        if key and not getattr(self, key.lower()):
            missing.append(key)
        if not self.tavily_api_key:
            missing.append("TAVILY_API_KEY")
        return missing

    @property
    def origins(self) -> list[str]:
        return [o.strip() for o in self.allowed_origins.split(",") if o.strip()]

    @property
    def officers(self) -> dict[str, str]:
        out = {}
        for pair in self.demo_officers.split(","):
            if ":" in pair:
                k, v = pair.split(":", 1)
                out[k.strip()] = v.strip()
        return out


@lru_cache
def get_settings() -> Settings:
    return Settings()
