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
)
CMS_SIGNATURES = {
    "WordPress": ("wp-content/", "wp-includes/", "wp-json"),
    "Webflow": ("website-files.com", "webflow.js", "data-wf-site"),
    "Shopify": ("cdn.shopify.com", "shopify.com"),
    "Wix": ("wixstatic.com", "parastorage.com"),
    "Squarespace": ("squarespace.com", "sqspcdn.com"),
    "Next.js": ("_next/static/", "__next_data__"),
}
TOOL_SIGNATURES = {
    "HubSpot": ("js.hs-scripts.com", "hsforms.net", "hubspot"),
    "Calendly": ("calendly.com",),
    "Acuity": ("acuityscheduling.com",),
    "Setmore": ("setmore.com",),
    "Fresha": ("fresha.com",),
    "JaneApp": ("jane.app",),
    "Vagaro": ("vagaro.com",),
    "Tawk.to": ("tawk.to",),
    "Crisp": ("crisp.chat",),
    "Tidio": ("tidio",),
    "Intercom": ("intercom",),
    "Drift": ("drift.com", "js.driftt.com"),
    "Stripe": ("js.stripe.com", "checkout.stripe.com"),
    "GoogleAnalytics": ("googletagmanager.com", "google-analytics.com", "gtag("),
}
PORTAL_WORDS = ("client portal", "customer portal", "patient portal", "client login", "tax portal", "login", "sign in", "portal")
CAREER_WORDS = ("career", "careers", "jobs", "join our team", "we're hiring", "hiring")
PRICING_WORDS = ("pricing", "plans", "packages", "rates", "fees", "get a quote", "request a quote")
TWO_LEVEL_SUFFIXES = {
    "co.uk", "org.uk", "ac.uk", "gov.uk", "com.au", "net.au", "org.au", "co.nz", "co.za", "com.br",
}
CHALLENGE_PATTERNS = ("just a moment", "checking your browser", "attention required", "cf-chl", "unusual traffic")
CAPTCHA_TEXT_PATTERNS = ("captcha", "enable javascript", "enable js", "are you a robot")


@dataclass
class FetchResult:
    url: str
    status: int
    text: str = ""
    content_type: str = ""
    elapsed_ms: int = 0
    size_bytes: int = 0
    ssl_valid: bool = True
    offsite: bool = False
    error_code: str = ""


def _registered_domain(host: str) -> str:
    host = (host or "").lower().split(":", 1)[0].removeprefix("www.")
    parts = [p for p in host.split(".") if p]
    if len(parts) <= 2:
        return host
    if ".".join(parts[-2:]) in TWO_LEVEL_SUFFIXES:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def _same_site(u1: str, u2: str) -> bool:
    d1 = _registered_domain(urlparse(u1).netloc)
    d2 = _registered_domain(urlparse(u2).netloc)
    return bool(d1) and d1 == d2


def business_user_agent(settings: Settings) -> str:
    match = EMAIL_RE.search(settings.user_agent or "")
    email = match.group(0) if match else "contact@localhost"
    return f"Mozilla/5.0 (compatible; leadgen-local/0.2; +mailto:{email})"


def _deobfuscate(text: str) -> str:
    text = re.sub(r"\s*(?:\[at\]|\(at\))\s*", "@", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*(?:\[dot\]|\(dot\))\s*", ".", text, flags=re.IGNORECASE)
    text = re.sub(r"(?<=[A-Za-z0-9._%+\-])\s+at\s+(?=[A-Za-z0-9\-]+(?:\s+dot\s+|\s*\.))", "@", text, flags=re.IGNORECASE)
    text = re.sub(r"(?<=[A-Za-z0-9\-])\s+dot\s+(?=[A-Za-z]{2,})", ".", text, flags=re.IGNORECASE)
    return text


def _is_junk_email(email: str, own_domain: bool = False) -> bool:
    email = email.strip().strip(".,;:()<>\"'").lower()
    if email.count("@") != 1 or ".." in email or "[" in email or "]" in email:
        return True
    local, domain = email.split("@", 1)
    if not local or not domain or "." not in domain:
        return True
    if "protected" in domain or "sentry" in domain or "wixpress" in domain:
        return True
    if domain in JUNK_DOMAINS or any(domain.endswith("." + j) for j in JUNK_DOMAINS):
        return True
    if domain.endswith(IMAGE_SUFFIXES) or local.endswith(IMAGE_SUFFIXES):
        return True
    if not own_domain and local in JUNK_LOCALPARTS:
        return True
    return False


def _clean_phone(raw: str) -> str:
    raw = unquote(raw or "").strip()
    has_plus = raw.startswith("+")
    digits = re.sub(r"\D", "", raw)
    if len(digits) < 7 or len(digits) > 15:
        return ""
    if not has_plus and len(digits) > 11:
        return ""
    if len(set(digits)) <= 2:
        return ""
    if len(digits) == 8 and digits[:2] in {"19", "20"}:
        return ""
    if len(digits) == 10 and digits[:1] in {"2", "3", "4", "5", "6", "7", "8", "9"}:
        return "+1" + digits
    if len(digits) == 11 and digits.startswith("1"):
        return "+" + digits
    return ("+" if has_plus else "") + digits


