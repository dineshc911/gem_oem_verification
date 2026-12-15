"""Shared wiring for providers/services (one instance per MCP server process)."""
from __future__ import annotations

from .config import McpSettings
from .providers.company_registry_provider import CompanyRegistryProvider
from .providers.exa_provider import ExaProvider
from .providers.gleif_provider import GleifProvider
from .providers.open_data_providers import GdeltProvider, RdapProvider
from .providers.tavily_provider import TavilyProvider
from .services.cache_manager import CacheManager
from .services.usage_tracker import UsageTracker


class Ctx:
    def __init__(self, settings: McpSettings | None = None, client=None):
        self.s = settings or McpSettings()
        self.cache = CacheManager(self.s.data_dir / "cache" / "search", self.s.search_cache_ttl_seconds, self.s.search_cache_enabled)
        self.usage = UsageTracker(self.s.data_dir / "cache" / "usage.json",
                                  {"tavily": self.s.tavily_monthly_credit_budget, "exa": self.s.exa_monthly_budget, "gleif": None,
                                   "probe42": None, "rdap": None, "gdelt": None},
                                  self.s.max_search_calls_per_application)
        self.tavily = TavilyProvider(self.s, self.cache, self.usage, client)
        self.exa = ExaProvider(self.s, self.cache, self.usage, client)
        self.gleif = GleifProvider(self.s, self.cache, self.usage, client)
        self.registry = CompanyRegistryProvider(self.s, self.cache, self.usage, client)
        self.rdap = RdapProvider(self.s, self.cache, self.usage, client)
        self.gdelt = GdeltProvider(self.s, self.cache, self.usage, client)
        self.datasets_dir = self.s.data_dir / "government_datasets"
        self.datasets_dir.mkdir(parents=True, exist_ok=True)

    async def aclose(self) -> None:
        for p in (self.tavily, self.exa, self.gleif, self.registry, self.rdap, self.gdelt):
            await p.aclose()
