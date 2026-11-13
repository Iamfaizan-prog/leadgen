from __future__ import annotations

import csv
import io
import json
import logging
import re
import time
from datetime import date
from typing import Any
from urllib.parse import parse_qs, quote_plus, urlencode, urlparse

import httpx
from bs4 import BeautifulSoup

from . import config, db
from .models import Campaign, ContactItem, LeadInput, Preset, Settings

log = logging.getLogger(__name__)

OSM_NOMINATIM = "https://nominatim.openstreetmap.org/search"
GOOGLE_PLACES_ENDPOINT = "https://places.googleapis.com/v1/places:searchText"
GOOGLE_FIELDS = (
    "places.id,places.displayName,places.formattedAddress,places.nationalPhoneNumber,"
    "places.websiteUri,places.location"
)

DEFAULT_EXCLUDED_DOMAINS = {
    # Directories & aggregators
    "yelp.com", "yellowpages.com", "bbb.org", "mapquest.com", "linkedin.com",
    "facebook.com", "instagram.com", "twitter.com", "x.com", "youtube.com",
    "tiktok.com", "thumbtack.com", "angi.com", "expertise.com", "clutch.co",
    "upcity.com", "bark.com", "alignable.com", "chamberofcommerce.com",
    "manta.com", "opencorporates.com", "dnb.com", "zoominfo.com",
    "wikipedia.org", "reddit.com", "indeed.com", "glassdoor.com",
    "irs.gov", "illinois.gov", "usa.gov",
    # Booking/platform subdomains that aren't standalone B2B sites
    "vagaro.com", "linktr.ee",
    # National retail tax/service chains & Big-10 enterprise firms
    "hrblock.com", "libertytax.com", "jacksonhewitt.com", "turbotax.intuit.com",
    "intuit.com", "taxslayer.com",
    "bakertilly.com", "grantthornton.com", "deloitte.com", "pwc.com",
    "ey.com", "kpmg.com", "rsmus.com", "bdo.com", "crowe.com", "claconnect.com",
}

DEFAULT_EXCLUDED_NAME_KEYWORDS = (
    "h&r block", "hr block", "liberty tax", "jackson hewitt", "walmart",
    "baker tilly", "grant thornton", "deloitte", "pricewaterhouse", "kpmg", "ernst & young",
)


def is_excluded_lead(item: LeadInput, campaign: Campaign) -> bool:
    name_low = item.name.lower()
    keywords = tuple(DEFAULT_EXCLUDED_NAME_KEYWORDS) + tuple(
        k.strip().lower() for k in campaign.exclude_name_keywords if k.strip()
    )
    if any(kw in name_low for kw in keywords):
        return True

    domain = (item.domain or "").lower()
    if not domain:
        return False
    blocked = DEFAULT_EXCLUDED_DOMAINS | {
        d.strip().lower().removeprefix("www.") for d in campaign.exclude_domains if d.strip()
    }
    return any(domain == b or domain.endswith("." + b) for b in blocked)


# ------------------------------------------------------------------ DuckDuckGo HTML (Free, no API key)
def _decode_ddg_href(href: str) -> str:
    if not href:
        return ""
    if href.startswith("//"):
        href = "https:" + href
    parsed = urlparse(href)
    if "duckduckgo.com" in parsed.netloc and parsed.path.startswith("/l/"):
        uddg = parse_qs(parsed.query).get("uddg")
        if uddg:
            return uddg[0]
    return href


def parse_ddg_html(html: str) -> list[dict[str, str]]:
    soup = BeautifulSoup(html or "", "html.parser")
    results: list[dict[str, str]] = []
    for card in soup.select(".result__body, .result"):
        link = card.select_one("a.result__a") or card.select_one("a[href]")
        if not link:
            continue
        raw_href = str(link.get("href", "")).strip()
        target_url = _decode_ddg_href(raw_href)
        if not target_url.startswith(("http://", "https://")):
            continue
        title = normalize_name(link.get_text(" ", strip=True))
        snippet_el = card.select_one(".result__snippet")
        snippet = snippet_el.get_text(" ", strip=True) if snippet_el else ""
        results.append({"title": title, "url": target_url, "snippet": snippet})
    return results


def _ddgs_search(query: str, max_results: int, region: str = "us-en") -> list[dict[str, str]]:
    from ddgs import DDGS

    raw = DDGS().text(query, region=region, max_results=max_results)
    return [
        {
            "title": str(r.get("title") or ""),
            "url": str(r.get("href") or r.get("url") or ""),
            "snippet": str(r.get("body") or r.get("snippet") or ""),
        }
        for r in (raw or [])
    ]


def discover_ddg(
    campaign: Campaign,
    settings: Settings,
    presets: dict[str, Preset],
    *,
    http_client: httpx.Client | None = None,
) -> list[LeadInput]:
    """Free multi-backend web search discovery (ddgs -> Bing/Brave/DDG, with explicit block reporting)."""
    preset = presets.get(campaign.niche)
    niche_label = preset.display if preset and preset.display else campaign.niche.replace("_", " ")
    base_query = campaign.google_query.strip() or f"{niche_label} {campaign.region}".strip()
    exclusions = "-site:yelp.com -site:linkedin.com -site:facebook.com -site:yellowpages.com -site:bbb.org"

