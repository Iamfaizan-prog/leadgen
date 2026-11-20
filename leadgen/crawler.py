from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import socket
import ssl
import time
from collections import Counter
from dataclasses import dataclass
from typing import Any
from urllib.parse import unquote, urljoin, urlparse
from urllib.robotparser import RobotFileParser

import httpx
from bs4 import BeautifulSoup

from . import config, db, playwright_fallback, score
from .models import Campaign, ContactItem, Preset, Settings, SiteSignals

log = logging.getLogger(__name__)

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
PHONE_RE = re.compile(
    r"(?<!\d)(?:\+\d{1,3}[ \t.\-]?)?(?:\(\d{3}\)|\d{3})[ \t.\-]\d{3}[ \t.\-]\d{4}(?!\d)"
)
FIXED_WIDTH_RE = re.compile(r"(?:min-)?width\s*:\s*(?:[89]\d\d|1\d{3})\s*px", re.IGNORECASE)
BOOKING_TEXT_RE = re.compile(
    r"\b(book\s+(now|online|an?\s+appointment)|online\s+booking|schedule\s+(online|an?\s+appointment))\b",
    re.IGNORECASE,
)

JUNK_DOMAINS = {
    "sentry.io", "sentry-next.wixpress.com", "wixpress.com", "wix.com", "example.com",
    "example.org", "example.net", "domain.com", "email.com", "yourdomain.com",
    "schema.org", "w3.org", "google.com", "gstatic.com", "sentry-cdn.com",
    "cloudflare.com", "wordpress.org", "jquery.com",
    "countingworks.com", "godaddy.com", "squarespace.com", "webflow.com",
    "hubspot.com", "mailchimp.com", "constantcontact.com", "calendly.com",
    "acuityscheduling.com", "automattic.com", "homestead.com",
}
JUNK_LOCALPARTS = {
    "your", "you", "name", "email", "user", "someone", "test", "noreply",
    "no-reply", "donotreply", "legal", "privacy", "abuse", "dmca", "webmaster", "postmaster",
}
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".ico", ".woff", ".woff2")
SOCIAL_HOSTS = {
    "facebook.com", "linkedin.com", "instagram.com", "twitter.com",
    "x.com", "youtube.com", "tiktok.com",
}
SOCIAL_IGNORE_MARKERS = (
    "sharer.php", "share.php", "/intent/tweet", "/sharearticle", "/authwall",
    "wix.com", "/wix", "squarespace.com", "wordpress.org", "wordpress.com",
)
FORM_EMBED_HOSTS = (
    "typeform.com", "jotform.com", "docs.google.com/forms",
    "forms.hubspot.com", "tally.so", "formstack.com",
