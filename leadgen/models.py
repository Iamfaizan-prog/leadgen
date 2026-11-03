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

    concurrency: int = 25
    min_delay_per_host: float = 1.5
    timeout_seconds: float = 15.0
    robots_timeout_seconds: float = 6.0
    max_pages_per_site: int = 3
    max_redirects: int = 5
    max_body_bytes: int = 2_000_000
    cache_ttl_days: int = 7
    robots_ttl_hours: int = 24
    playwright_enabled: bool = False
    gmaps_headless: bool = True
    slow_load_ms: int = 3000


class DiscoverySettings(BaseModel):
    model_config = ConfigDict(extra="ignore")

    google_enabled: bool = False
    google_daily_cap: int = 50
    overpass_mirrors: list[str] = Field(
        default_factory=lambda: [
            "https://overpass-api.de/api/interpreter",
            "https://overpass.openstreetmap.fr/api/interpreter",
            "https://overpass.kumi.systems/api/interpreter",
        ]
    )


class AISettings(BaseModel):
    model_config = ConfigDict(extra="ignore")

    provider_order: list[str] = Field(
        default_factory=lambda: ["groq", "openrouter", "deepseek", "gemini", "ollama"]
    )
    models: dict[str, str] = Field(
        default_factory=lambda: {
            "groq": "llama-3.3-70b-versatile",
            "openrouter": "meta-llama/llama-3.3-70b-instruct:free",
            "deepseek": "deepseek-chat",
            "gemini": "gemini-2.0-flash",
            "ollama": "llama3.1:8b",
        }
    )
    ollama_url: str = "http://localhost:11434"
    concurrency: int = 4
    min_seconds_between_calls: float = 0.5
    max_tokens: int = 900


class OutreachSettings(BaseModel):
    model_config = ConfigDict(extra="ignore")

    daily_send_cap: int = 25
    banned_phrases: list[str] = Field(default_factory=list)


class Settings(BaseModel):
    model_config = ConfigDict(extra="ignore")

    user_agent: str = "leadgen-local/0.2 (SET-YOUR-CONTACT-EMAIL)"
    crawl: CrawlSettings = Field(default_factory=CrawlSettings)
    discovery: DiscoverySettings = Field(default_factory=DiscoverySettings)
    ai: AISettings = Field(default_factory=AISettings)
    outreach: OutreachSettings = Field(default_factory=OutreachSettings)


class ContactItem(BaseModel):
    kind: Literal["email", "phone", "form", "social"]
    value: str
    source_url: str = ""
    own_domain: bool = False


class LeadInput(BaseModel):
    name: str
    website: str = ""
    domain: str = ""
    phone_e164: str = ""
    email: str = ""
    address: str = ""
    source: str = ""
    source_id: str = ""


class SiteSignals(BaseModel):
    model_config = ConfigDict(extra="ignore")

    pages_checked: list[str] = Field(default_factory=list)
    cms: list[str] = Field(default_factory=list)
    tools: list[str] = Field(default_factory=list)
    has_contact_form: bool = False
    has_booking: bool = False
    has_chat: bool = False
    has_client_portal: bool = False
    has_careers_page: bool = False
    has_pricing_page: bool = False
    pdf_count: int = 0
    mobile_friendly: bool = False
    click_to_call: bool = False
    ssl_valid: bool = True
    load_ms: int = 0
    page_kb: int = 0
    slow_load: bool = False
    rendered: bool = False
    keyword_hits: list[str] = Field(default_factory=list)


class EnrichmentItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    lead_id: int | None = None
    fit_verdict: FitVerdict = FitVerdict.UNKNOWN
    summary: str = ""
    pain_angles: list[str] = Field(default_factory=list)
    email_hook: str = ""
    call_opener: str = ""
    outreach_draft: str = ""

    @field_validator("fit_verdict", mode="before")
    @classmethod
    def _fit(cls, value: Any) -> FitVerdict:
        text = str(value or "").strip().lower()
        mapping = {
            "strong": FitVerdict.STRONG,
            "high": FitVerdict.STRONG,
            "good": FitVerdict.STRONG,
            "yes": FitVerdict.STRONG,
            "moderate": FitVerdict.MODERATE,
            "medium": FitVerdict.MODERATE,
            "med": FitVerdict.MODERATE,
            "maybe": FitVerdict.MODERATE,
            "weak": FitVerdict.WEAK,
            "low": FitVerdict.WEAK,
            "poor": FitVerdict.WEAK,
            "no": FitVerdict.WEAK,
        }
        return mapping.get(text, FitVerdict.UNKNOWN)

    @field_validator("pain_angles", mode="before")
    @classmethod
    def _angles(cls, value: Any) -> list[str]:
        if isinstance(value, str):
            value = [value]
        return [str(v).strip() for v in (value or []) if str(v).strip()][:6]
