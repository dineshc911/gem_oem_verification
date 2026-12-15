"""Lenient Probe42 response models. Field names come from the supplied Excel listing; the real JSON structure has NOT been validated
against a live response, so every field is optional and unknown fields are kept (extra=allow). Tighten after live validation."""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict


class _P(BaseModel):
    model_config = ConfigDict(extra="allow")


class Address(_P):
    full_address: str | None = None
    address_line1: str | None = None
    address_line2: str | None = None
    city: str | None = None
    state: str | None = None
    pincode: str | int | None = None


class CompanyCore(_P):
    legal_name: Any = None
    cin: Any = None
    pan: Any = None
    efiling_status: Any = None
    active_compliance: Any = None
    classification: Any = None
    status: Any = None
    incorporation_date: Any = None
    email: Any = None
    website: Any = None
    last_filing_date: Any = None
    registered_address: Address | None = None
    business_address: Address | None = None


class CompanyComprehensive(_P):
    company: CompanyCore | None = None
    gst_details: list[dict[str, Any]] | None = None
    authorized_signatories: list[dict[str, Any]] | None = None
    shareholdings_summary: Any = None
    shareholdings: Any = None
    director_shareholdings: Any = None
    shareholdings_more_than_five_percent: Any = None
    holding_entities: Any = None
    subsidiary_entities: Any = None
    associate_entities: Any = None
    joint_ventures: Any = None
    director_network: Any = None


EXPECTED_SECTIONS = ["company", "gst_details", "authorized_signatories", "shareholdings_summary", "shareholdings", "director_shareholdings",
                     "shareholdings_more_than_five_percent", "holding_entities", "subsidiary_entities", "associate_entities", "joint_ventures"]
