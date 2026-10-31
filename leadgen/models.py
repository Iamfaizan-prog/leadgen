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


