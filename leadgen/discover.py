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

