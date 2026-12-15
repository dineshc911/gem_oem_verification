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

    # LLM + research now run on the Claude SDK (claude_research/): ANTHROPIC_API_KEY is the only LLM/search credential needed.
    anthropic_api_key: str = ""
    claude_research_model: str = "claude-sonnet-5-5"  # agents with web search + web fetch (dynamic filtering needs Claude 4.6+)
    claude_aux_model: str = "claude-haiku-5-5"  # text-only calls: table notes, explanation, Probe42 summary (cheapest tier)
    claude_research_effort: str = "medium"  # low | medium | high | xhigh | max: the main output-token lever
    claude_aux_effort: str = "low"
    claude_max_searches_per_agent: int = 8  # web_search max_uses per agent run
    claude_max_fetches_per_agent: int = 6  # web_fetch max_uses per agent run
    claude_fetch_max_content_tokens: int = 10000  # cap on page tokens a single web_fetch can put in context
    claude_max_tokens: int = 16000  # includes thinking + dynamic-filter code: 4000 truncated Haiku answers in the first live run
    claude_aux_max_tokens: int = 8000
    claude_max_continuations: int = 4  # pause_turn resumptions per agent run
    registry_gate: bool = True  # verify CIN <-> name from public registry pages (no model) before any paid search
    sec_user_agent: str = ""  # SEC EDGAR requires '<app name> <contact email>'; blank = the sec_edgar source is skipped
    companies_house_api_key: str = ""  # blank = the companies_house source is skipped
    refresh_cache: bool = False  # set per run by the Refresh flag: the per-CIN fact cache (result_store) is not read
    claude_local_cache: bool = True  # identical research request within search_cache_ttl_seconds -> no API call
    claude_record_raw: bool = False  # keep each agent's raw web_search / web_fetch results on the result (only scripts/record_fixture.py sets it)
    claude_web_search_usd_per_1k: float = 10.0  # for the cost estimate only: confirm against current Anthropic pricing
    token_log_enabled: bool = True
    token_log_path: str = ""  # default: <data_dir>/logs/token_usage.xlsx

    # Company registry (Probe42), level 3 only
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

    data_dir: Path = Path("./data")
    config_dir: Path = Path("./config")
    execution_mode: str = "replay"  # live | replay | replay_fixture (a recorded live run from REPLAY_FIXTURE_DIR, zero API calls)
    replay_fixture_dir: Path = Path("./tests/fixtures")  # <CIN>.json files written by scripts/record_fixture.py

    search_cache_enabled: bool = True
    search_cache_ttl_seconds: int = 86400
    check_citation_links: bool = True  # drop cited pages whose website does not exist (DNS failure) or that return 404/410
    citation_link_timeout_seconds: float = 6.0
    llm_judge: bool = False  # retired: the model never scores. Scores come from evidence levels (services/oem_scoring.py)
    llm_notes: bool = True  # one model call after scoring that writes the table's Notes column from the cited sources (template notes if it fails)
    llm_explanation: bool = True  # false: skip the recommendation-agent call (one fewer model round trip); the template text is used
    agent_timeout_seconds: int = 180  # per agent (agents run independently)
    llm_request_timeout_seconds: int = 150  # one model call; retried once on timeout (long JSON answers take more than 45 s)
    max_retries: int = 2

    enable_excel_export: bool = True
    human_approval_required: bool = True
    allowed_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    # API access: every endpoint except /api/v1/health and the /ui page needs the X-API-Key header when APP_API_KEY is set.
    # Blank = open API (local development only; the backend logs a warning at start-up).
    app_api_key: str = ""
    app_runs_per_hour: int = 20  # per API key: runs / level-2 analyses that spend API credit, in any rolling hour
    claude_max_usd_per_run: float = 2.0  # estimated Claude spend after which a run starts no further agents (0 = no ceiling)
    # Demo-only officer authorisation: "officer_id:token,officer_id2:token2". NOT production identity management.
    demo_officers: str = "officer1:demo-officer-token"
    log_level: str = "INFO"

    @model_validator(mode="after")
    def _resolve(self) -> "Settings":
        if self.execution_mode not in ("live", "replay", "replay_fixture"):
            raise ValueError("EXECUTION_MODE must be 'live', 'replay' or 'replay_fixture'")
        for name in ("data_dir", "config_dir", "company_db_dir", "replay_fixture_dir"):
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
        return [] if self.anthropic_api_key else ["ANTHROPIC_API_KEY"]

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
