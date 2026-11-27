from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from typing import Any

import httpx
from pydantic import ValidationError

from . import config, db, outreach, score
from .models import Campaign, EnrichmentItem, FitVerdict, Preset, Settings, SiteSignals

log = logging.getLogger(__name__)

OPENAI_COMPAT_ENDPOINTS = {
    "groq": ("https://api.groq.com/openai/v1/chat/completions", "GROQ_API_KEY"),
    "openrouter": ("https://openrouter.ai/api/v1/chat/completions", "OPENROUTER_API_KEY"),
    "deepseek": ("https://api.deepseek.com/chat/completions", "DEEPSEEK_API_KEY"),
}


class AIProviderError(RuntimeError):
    def __init__(self, kind: str, message: str, *, retry_after: float = 0.0) -> None:
        super().__init__(message)
        self.kind = kind  # auth_error | rate_limited | provider_down | unavailable
        self.retry_after = retry_after


def provider_available(name: str, settings: Settings) -> tuple[bool, str]:
    if name in OPENAI_COMPAT_ENDPOINTS:
        _, env_name = OPENAI_COMPAT_ENDPOINTS[name]
        return (True, "ok") if config.api_key(env_name) else (False, f"{env_name} not set")
    if name == "gemini":
        return (True, "ok") if config.api_key("GEMINI_API_KEY") else (False, "GEMINI_API_KEY not set")
    if name == "ollama":
        try:
            r = httpx.get(settings.ai.ollama_url.rstrip("/") + "/api/tags", timeout=2.0)
            if r.status_code < 400:
                return True, "ok"
        except Exception:
            pass
        return False, "Ollama not reachable"
    return False, f"Unknown provider '{name}'"


def build_single_lead_prompt(
    lead: dict[str, Any],
    campaign: Campaign,
    presets: dict[str, Preset],
    contact_summary: dict[str, Any],
) -> str:
    signals = SiteSignals(**(lead.get("signals") or {}))
    targets = config.effective_target_signals(campaign, presets)
    payload = {
        "lead_id": lead["id"],
        "business_name": lead["name"],
        "domain": lead.get("domain", ""),
        "address": lead.get("address", ""),
        "contacts_present": {
            "email": bool(contact_summary.get("has_email")),
            "phone": bool(contact_summary.get("has_phone")),
            "form": bool(contact_summary.get("has_form")),
        },
        "site_signals": {
            "cms": signals.cms,
            "tools": signals.tools,
            "has_client_portal": signals.has_client_portal,
            "has_careers_page": signals.has_careers_page,
            "pdf_count": signals.pdf_count,
            "keyword_hits": signals.keyword_hits,
        },
        "site_text": lead.get("distilled_text", "")[:1800],
    }
    return (
        "You are a concise B2B research analyst. Base your answer ONLY on the evidence below; never invent facts or metrics.\n\n"
        f"OFFER BEING PITCHED: {campaign.offer or campaign.niche}\n"
        f"TARGET SIGNALS: {', '.join(targets) or 'General fit'}\n\n"
        f"LEAD EVIDENCE:\n{json.dumps(payload, ensure_ascii=False, indent=2)}\n\n"
        "Return ONLY one JSON object (no markdown commentary) with these exact keys:\n"
        '{"lead_id": ' + str(lead["id"]) + ', "fit_verdict": "strong|moderate|weak", '
        '"summary": "1-2 sentences on what this business does", '
        '"pain_angles": ["specific concrete observation 1", "observation 2"], '
        '"email_hook": "1 personalized opening sentence grounded in the site evidence", '
        '"call_opener": "15-second cold-call opening line", '
        '"outreach_draft": "Short 3-4 sentence plain-text email body without any signature or fabricated numbers"}'
    )


# ------------------------------------------------------------------ Chatbot Bridge (Copy-Out / Paste-Back)
def build_prompt_bundles(
    conn: Any,
    campaign: Campaign,
    presets: dict[str, Preset],
    *,
    limit: int = 30,
    batch_size: int = 10,
    max_chars: int = 11000,
    require_site_text: bool = True,
    lead_ids: list[int] | None = None,
) -> list[dict[str, Any]]:
    """Create copy-pasteable batch prompts sized to fit any web chatbot comfortably."""
    if lead_ids:
        leads, _ = db.query_leads(conn, campaign.id, stage="all", ids=lead_ids, limit=len(lead_ids))
    else:
        leads = db.list_leads_for_enrichment(
            conn, campaign.id, limit=limit, include_already_enriched=False, require_site_text=require_site_text
        )
    if not leads:
        return []
    targets = config.effective_target_signals(campaign, presets)

