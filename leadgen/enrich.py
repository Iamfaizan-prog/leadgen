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


