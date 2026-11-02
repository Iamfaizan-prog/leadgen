from __future__ import annotations

from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class Country(str, Enum):
    US = "US"
    UK = "UK"
    AU = "AU"
    OTHER = "other"


class FitVerdict(str, Enum):
    STRONG = "strong"
    MODERATE = "moderate"
    WEAK = "weak"
    UNKNOWN = "unknown"


class LeadStage(str, Enum):
    NEW = "new"
    CRAWLED = "crawled"
    EXCLUDED = "excluded"
    ENRICHED = "enriched"
    APPROVED = "approved"
    EXPORTED = "exported"
    CONTACTED = "contacted"
    REPLIED = "replied"
    WON = "won"
    LOST = "lost"


class Sender(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str = ""
    business: str = ""
    email: str = ""
    postal_address: str = ""
    opt_out_line: str = "If you'd rather not hear from me, reply 'no thanks' and I won't email again."


class Campaign(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str = Field(min_length=1)
    niche: str = Field(min_length=1)
    region: str = ""
    radius_km: float = 15.0
    country: Country = Country.US
    offer: str = ""
    target_signals: list[str] = Field(default_factory=list)
    google_query: str = ""
    osm_tags: list[dict[str, str]] = Field(default_factory=list)
    exclude_domains: list[str] = Field(default_factory=list)
    exclude_name_keywords: list[str] = Field(default_factory=list)
    max_businesses: int = 150
    max_ai_calls: int = 100
    sender: Sender = Field(default_factory=Sender)

    @field_validator("country", mode="before")
    @classmethod
    def _country(cls, value: Any) -> Country:
        text = str(value or "").strip().upper()
        if text in {"US", "USA", "UNITED STATES"}:
            return Country.US
        if text in {"UK", "GB", "UNITED KINGDOM"}:
            return Country.UK
        if text in {"AU", "AUS", "AUSTRALIA"}:
            return Country.AU
        return Country.OTHER


class Preset(BaseModel):
    model_config = ConfigDict(extra="ignore")

    display: str = ""
    osm: list[dict[str, str]] = Field(default_factory=list)
    google: list[str] = Field(default_factory=list)
    default_signals: list[str] = Field(default_factory=list)


class CrawlSettings(BaseModel):
    model_config = ConfigDict(extra="ignore")

