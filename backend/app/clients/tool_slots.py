"""Slots for the paid tools of the sheet's "Tools for agent" list. They are empty on purpose: nothing here calls a provider, nothing fails.

Each slot answers NOT_CONFIGURED until a provider is wired in. A test that needs a slot that is not configured is scored Unresolved (0 marks) and its
note names the missing tool. company_data_api is the existing Probe42 client (configured only when its key and base URL are set).
A real implementation must return findings (Evidence) with provider_name set to the slot's provider key in config/source_classes.json
(e.g. "gst_api" and "foreign_registry" are GOVERNMENT class); never invent data.
"""
from __future__ import annotations

from dataclasses import dataclass, field

NOT_CONFIGURED, CONFIGURED = "NOT_CONFIGURED", "CONFIGURED"
SLOTS = ("company_data_api", "gst_lookup", "foreign_registry_lookup", "trade_data_lookup", "document_reader")


@dataclass
class ToolResult:
    status: str = NOT_CONFIGURED
    findings: list = field(default_factory=list)
    note: str = "Tool not configured: the tests that need it stay Unresolved."


def status(settings) -> dict[str, str]:
    """Slot -> CONFIGURED / NOT_CONFIGURED."""
    out = {name: NOT_CONFIGURED for name in SLOTS}
    if getattr(settings, "probe42_api_key", "") and getattr(settings, "probe42_base_url", ""):
        out["company_data_api"] = CONFIGURED
    return out


async def gst_lookup(settings, pan: str | None = None, cin: str | None = None) -> ToolResult:
    """GSTIN list by PAN, status and filing (a GSP / GST API). Not configured."""
    return ToolResult()


async def foreign_registry_lookup(settings, entity_name: str, country: str | None = None) -> ToolResult:
    """Parents in Hong Kong, Singapore, Mauritius, BVI (OpenCorporates, ICRIS, ACRA). Not configured."""
    return ToolResult()


async def trade_data_lookup(settings, name: str, product: str | None = None) -> ToolResult:
    """Imports of finished goods from China/HK for test 4 (Volza / Panjiva). Not configured."""
    return ToolResult()


async def document_reader(settings, document_path: str, kind: str) -> ToolResult:
    """OCR for uploaded PDFs: DPIIT certificate, Annexure III declaration, MGT-7 / BEN-2 copies. Not configured."""
    return ToolResult()
