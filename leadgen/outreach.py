from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from typing import Any, Iterable

from .models import Campaign, Settings, SiteSignals

CLAIM_RE = re.compile(
    r"(\d+\s*%|\b\d+\b\s*(clients|customers|leads|hours|days|weeks|years|businesses)|"
    r"we helped|our clients|guarantee|award[- ]winning|trusted by|case study|testimonial|"
    r"\bsave[sd]?\b|\bincrease[sd]?\b|\bdouble|\btriple|revenue|\broi\b|\bproven\b|results)",
    re.IGNORECASE,
)


def footer(campaign: Campaign) -> str:
    s = campaign.sender
    lines = ["", "--", s.name, s.business, s.postal_address, s.email, s.opt_out_line]
    return "\n".join(line for line in lines if line).strip("\n")


def with_footer(text: str, campaign: Campaign) -> str:
    body = (text or "").strip()
    block = footer(campaign)
    if not block:
        return body
    if block.strip() in body:
        return body
    return (body + "\n\n" + block).strip()


def banned_phrases_warnings(text: str, settings: Settings) -> list[str]:
    low = (text or "").lower()
    return [
        f"Banned phrase: '{p}'"
        for p in settings.outreach.banned_phrases
        if str(p).strip() and str(p).strip().lower() in low
    ]


def extract_claims(text: str) -> list[str]:
    sentences = [p.strip() for p in re.split(r"(?<=[.!?])\s+", text or "") if p.strip()]
    claims: list[str] = []
    for s in sentences:
        if len(s) >= 8 and CLAIM_RE.search(s) and s not in claims:
            claims.append(s)
    return claims

