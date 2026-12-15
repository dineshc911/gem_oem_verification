"""Application schema, compatible with the prototype's form (frontend src/legacy/formData.js, sampleCases.js)."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Proof = Literal["verified", "passport", "declaration", "none"]


class Person(BaseModel):
    name: str
    nationality: str = ""
    kind: Literal["Executive", "Non-independent", "Independent"] = "Executive"
    proof: Proof = "none"


class Applicant(BaseModel):
    model_config = ConfigDict(extra="allow")
    role: Literal["OEM", "Reseller"]
    name: str = Field(min_length=2)
    type: str = "Company"
    cin: str = ""
    pan: str = ""
    gstin: str = ""
    country: str = ""
    countryProof: Proof = "none"
    brand: str = ""
    category: str = ""
    directors: list[Person] = Field(default_factory=list)


class Entity(BaseModel):
    name: str
    country: str = ""
    proof: Proof = "none"
    directors: list[Person] = Field(default_factory=list)


class Holder(BaseModel):
    heldIn: str
    name: str
    kind: Literal["person", "company"]
    country: str = ""
    pct: float = Field(ge=0, le=100)
    proof: Proof = "none"


class Dpiit(BaseModel):
    has: bool = False
    number: str = ""
    validTo: str = ""


class Docs(BaseModel):
    model_config = ConfigDict(extra="allow")
    ann1: bool = False
    ann2: bool = False
    annV: bool = False
    maf: bool = False
    signatory: str = "director"
    agreements: Literal["none", "yes", "not_declared"] = "none"
    source: str = "own"
    sourceDoc: bool = False
    consortium: Literal["na", "yes", "no", "unknown"] = "na"
    dpiit: Dpiit = Field(default_factory=Dpiit)


class Profile(BaseModel):
    name: str = ""
    pan: str = ""
    gstin: str = ""


class McaRecord(BaseModel):
    legalName: str = ""
    status: str = ""
    country: str = ""
    directorCount: int | None = None


class ApplicationForm(BaseModel):
    """The prototype form. `mca` and `profile` are what the portal already holds about the seller."""
    applicant: Applicant
    entities: list[Entity] = Field(default_factory=list)
    holders: list[Holder] = Field(default_factory=list)
    docs: Docs = Field(default_factory=Docs)
    profile: Profile = Field(default_factory=Profile)
    mca: McaRecord = Field(default_factory=McaRecord)

    @field_validator("holders")
    @classmethod
    def _no_dupes(cls, v):
        seen = set()
        for h in v:
            k = (h.heldIn.lower(), h.name.lower())
            if k in seen:
                raise ValueError(f"duplicate shareholding relationship: {h.name} in {h.heldIn}")
            seen.add(k)
        return v


class ApplicationCreate(BaseModel):
    form: ApplicationForm
    demo_case_id: str | None = None


class ApplicationRecord(BaseModel):
    application_id: str
    created_at: str
    status: str = "SUBMITTED"  # SUBMITTED | VERIFYING | PENDING_HUMAN_REVIEW | APPROVED | REJECTED | ADDITIONAL_DOCUMENTS_REQUIRED
    form: ApplicationForm
    demo_case_id: str | None = None
    latest_run_id: str | None = None
    documents: list[dict] = Field(default_factory=list)
