from __future__ import annotations

from pydantic import BaseModel, Field, field_validator

from ..utils.validators import clean_id, is_cin


class CompanyVerificationRequest(BaseModel):
    company_name: str = Field(min_length=2, max_length=300)
    cin: str

    @field_validator("cin")
    @classmethod
    def _cin(cls, v: str) -> str:
        v = clean_id(v)
        if not is_cin(v):
            raise ValueError("CIN format invalid (expected 21 characters, e.g. U12345KA2015PTC123456)")
        return v

    @field_validator("company_name")
    @classmethod
    def _name(cls, v: str) -> str:
        return " ".join(v.split())
