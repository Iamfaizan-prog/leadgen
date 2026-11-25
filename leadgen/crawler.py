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


def scrub_pii(text: str, forbidden: list[str]) -> str:
    cleaned = EMAIL_RE.sub("[email]", text or "")
    for val in forbidden:
        v = (val or "").strip()
        if len(v) >= 5:
            cleaned = re.sub(re.escape(v), "[contact]", cleaned, flags=re.IGNORECASE)
    return cleaned


def _page_problem(resp: FetchResult) -> str:
    if resp.error_code:
        return resp.error_code
    if resp.offsite:
        return "redirected_offsite"
    if resp.status in {401, 403, 429, 503}:
        return str(resp.status)
    if resp.status >= 400:
        return "http_error"
    ct = (resp.content_type or "").lower()
    if ct and "html" not in ct and "xhtml" not in ct:
        return "non_html_content_type"
    if not (resp.text or "").strip():
        return "empty_body"
    soup = BeautifulSoup(resp.text, "html.parser")
    scripts = len(soup.find_all("script"))
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    visible = " ".join(soup.get_text(" ").split()).lower()
    if resp.status in {403, 503} and any(p in visible for p in CHALLENGE_PATTERNS):
        return "blocked_or_empty"
    if len(visible) < 300 and any(p in visible for p in CAPTCHA_TEXT_PATTERNS):
        return "blocked_or_empty"
    if len(visible) < 160 and scripts >= 2:
        return "js_shell"
    if len(resp.text.encode("utf-8", "ignore")) < 400:
        return "empty_body"
    return ""


def parse_single_page(
    html: str,
    page_url: str,
    business_domain: str,
    *,
    is_homepage: bool = False,
) -> dict[str, Any]:
    soup = BeautifulSoup(html or "", "html.parser")
    raw_lower = (html or "").lower()

    cms = [name for name, markers in CMS_SIGNATURES.items() if any(m in raw_lower for m in markers)]
    tools = [name for name, markers in TOOL_SIGNATURES.items() if any(m in raw_lower for m in markers)]

    title = (soup.title.get_text(" ", strip=True) if soup.title else "")[:180]
    meta_tag = soup.find("meta", attrs={"name": re.compile("^description$", re.I)})
    meta_desc = (str(meta_tag.get("content", "")).strip() if meta_tag else "")[:260]
    viewport = bool(soup.find("meta", attrs={"name": re.compile("^viewport$", re.I)}))
    fixed_width = bool(FIXED_WIDTH_RE.search(html or "")) or bool(
        soup.find("table", attrs={"width": re.compile(r"^(9\d\d|1\d{3})$")})
    )

    contacts: list[ContactItem] = []
    seen_socials: set[str] = set()
    candidate_contact: list[str] = []
    candidate_about: list[str] = []
    has_form = False
    has_booking = False
    has_portal = False
    has_careers = False
    has_pricing = False
    click_to_call = False
    pdf_count = 0

    for form in soup.find_all("form"):
        inputs = form.find_all(["input", "textarea", "select"])
        sig = " ".join(
            " ".join(str(el.get(a, "")) for a in ("type", "name", "id", "placeholder"))
            for el in inputs
        ).lower()
        desc = " ".join(str(form.get(a, "")) for a in ("action", "id", "class", "name")).lower()
        if bool(form.find("textarea")) or "message" in sig or any(w in desc for w in ("contact", "enquir", "inquir", "quote")):
            has_form = True
            contacts.append(ContactItem(kind="form", value=page_url, source_url=page_url, own_domain=True))
            break

    for frame in soup.find_all(["iframe", "script"], src=True):
        src = str(frame.get("src", ""))
        src_low = src.lower()
        if any(h in src_low for h in FORM_EMBED_HOSTS):
            has_form = True
            contacts.append(ContactItem(kind="form", value=src[:250], source_url=page_url, own_domain=False))
        if any(m in src_low for m in ("calendly.com", "acuityscheduling.com", "setmore.com", "fresha.com", "jane.app")):
            has_booking = True

    for anchor in soup.find_all("a", href=True):
        href = str(anchor["href"]).strip()
        href_low = href.lower()
        anchor_text = anchor.get_text(" ", strip=True).lower()
        combined = f"{anchor_text} {href_low}"

        if href_low.startswith("mailto:"):
            for email in EMAIL_RE.findall(_deobfuscate(href)):
                em = email.lower()
                own = bool(business_domain and (em.endswith("@" + business_domain) or em.endswith("." + business_domain)))
                if not _is_junk_email(em, own_domain=own):
                    contacts.append(ContactItem(kind="email", value=em, source_url=page_url, own_domain=own))
            continue

        if href_low.startswith("tel:"):
            click_to_call = True
            ph = _clean_phone(href[4:])
            if ph:
                contacts.append(ContactItem(kind="phone", value=ph, source_url=page_url))
            continue

        if href_low.startswith(("#", "javascript:")):
            continue

        full_url = urljoin(page_url, href).split("#")[0]
        parsed_link = urlparse(full_url)
        host = parsed_link.netloc.lower().removeprefix("www.")

        if ".pdf" in parsed_link.path.lower():
            pdf_count += 1
        if any(host == s or host.endswith("." + s) for s in SOCIAL_HOSTS):
            if not any(m in full_url.lower() for m in SOCIAL_IGNORE_MARKERS) and full_url not in seen_socials:
                seen_socials.add(full_url)
                contacts.append(ContactItem(kind="social", value=full_url, source_url=page_url))
        if any(w in combined for w in ("calendly.com", "acuity", "setmore", "fresha", "/book", "/booking", "/appointments")):
            has_booking = True
        if any(w in combined for w in PORTAL_WORDS):
            has_portal = True
        if any(w in combined for w in CAREER_WORDS):
            has_careers = True
        if any(w in combined for w in PRICING_WORDS):
            has_pricing = True

        if is_homepage and business_domain and (host == business_domain or host.endswith("." + business_domain)):
            clean_link = full_url.rstrip("/")
            if clean_link and clean_link != page_url.rstrip("/"):
                if any(w in combined for w in ("contact", "enquir", "inquir", "get-in-touch", "get in touch")):
                    candidate_contact.append(clean_link)
                elif any(w in combined for w in ("about", "service", "solutions", "team")):
                    candidate_about.append(clean_link)

    headings = [
        h.get_text(" ", strip=True)[:120]
        for h in soup.find_all(["h1", "h2"])[:8]
        if h.get_text(strip=True)
    ]

    for tag in soup(["script", "style", "noscript", "svg"]):
        tag.decompose()
    raw_visible = " ".join(soup.get_text(" ").split())

    for email in EMAIL_RE.findall(_deobfuscate(raw_visible)):
        em = email.strip(".,;:()<>\"'").lower()
        own = bool(business_domain and (em.endswith("@" + business_domain) or em.endswith("." + business_domain)))
        if not _is_junk_email(em, own_domain=own):
            contacts.append(ContactItem(kind="email", value=em, source_url=page_url, own_domain=own))

    for match in PHONE_RE.findall(raw_visible):
        ph = _clean_phone(match)
        if ph:
            contacts.append(ContactItem(kind="phone", value=ph, source_url=page_url))

    if BOOKING_TEXT_RE.search(raw_visible):
        has_booking = True
    if any(w in raw_visible.lower() for w in CAREER_WORDS):
        has_careers = True

    for tag in soup(["nav", "footer"]):
        tag.decompose()
    clean_body = " ".join(soup.get_text(" ").split())
    body_for_copy = clean_body if len(clean_body) >= 200 else raw_visible

    next_links: list[str] = []
    seen_next: set[str] = set()
    parsed_page = urlparse(page_url)
    if is_homepage and parsed_page.path not in {"", "/"}:
        root_home = f"{parsed_page.scheme}://{parsed_page.netloc}"
        seen_next.add(root_home)
        next_links.append(root_home)
    for link in candidate_contact[:1] + candidate_about[:2]:
        if link not in seen_next:
            seen_next.add(link)
            next_links.append(link)

    return {
        "contacts": contacts,
        "cms": cms,
        "tools": tools,
        "has_form": has_form,
        "has_booking": has_booking,
        "has_chat": any(t in {"Tawk.to", "Crisp", "Tidio", "Intercom", "Drift"} for t in tools),
        "has_portal": has_portal,
        "has_careers": has_careers,
        "has_pricing": has_pricing,
        "pdf_count": pdf_count,
        "mobile_friendly": viewport and not fixed_width,
        "click_to_call": click_to_call,
        "title": title,
        "meta_desc": meta_desc,
        "headings": headings,
        "full_text": raw_visible,
        "excerpt": body_for_copy[:1500],
        "next_links": next_links,
    }


def _dedupe_contacts(items: list[ContactItem]) -> list[ContactItem]:
    seen: set[tuple[str, str]] = set()
    out: list[ContactItem] = []
    for c in sorted(items, key=lambda x: (not x.own_domain, x.kind, -len(x.value), x.value)):
        if c.kind == "email":
            norm = c.value.lower()
        elif c.kind == "phone":
            norm = re.sub(r"\D", "", c.value)[-10:]
        else:
            norm = c.value
        key = (c.kind, norm)
        if key in seen:
            continue
        seen.add(key)
        out.append(c)
    return out


class AsyncCrawler:
    def __init__(
        self,
        settings: Settings,
        cache_conn: Any,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.settings = settings
        self.cache_conn = cache_conn
        self.transport = transport
        self._host_locks: dict[str, asyncio.Lock] = {}
        self._last_hit: dict[str, float] = {}
        self._robots: dict[str, RobotFileParser | None] = {}

    def _host_lock(self, host: str) -> asyncio.Lock:
        if host not in self._host_locks:
            self._host_locks[host] = asyncio.Lock()
        return self._host_locks[host]

    async def _pace_unlocked(self, host: str) -> None:
        delay = max(0.0, float(self.settings.crawl.min_delay_per_host))
        last = self._last_hit.get(host)
        now = time.monotonic()
        if last is not None and (now - last) < delay:
            await asyncio.sleep(delay - (now - last))
        self._last_hit[host] = time.monotonic()

    async def _pace(self, host: str) -> None:
        async with self._host_lock(host):
            await self._pace_unlocked(host)

    async def _can_fetch(self, client: httpx.AsyncClient, url: str) -> tuple[bool, str]:
        parsed = urlparse(url)
        host = parsed.netloc.lower()
        async with self._host_lock(host):
            if host not in self._robots:
                robots_url = f"{parsed.scheme}://{host}/robots.txt"
                cache_key = "robots:" + hashlib.sha256(robots_url.encode()).hexdigest()
                cached = db.http_cache_get(
                    self.cache_conn, cache_key, max(1, self.settings.crawl.robots_ttl_hours) / 24.0
                )
                if cached is None:
                    try:
                        await self._pace_unlocked(host)
                        r = await client.get(
                            robots_url,
                            headers={"User-Agent": business_user_agent(self.settings)},
                            timeout=self.settings.crawl.robots_timeout_seconds,
                            follow_redirects=True,
                        )
                        cached = {"status": r.status_code, "text": r.text[:100_000]}
                        if r.status_code in {200, 404, 410}:
                            db.http_cache_set(self.cache_conn, cache_key, cached)
                    except Exception:
                        self._robots[host] = None
                        cached = None

                if cached is None:
                    self._robots[host] = None
                else:
                    status = int(cached["status"])
                    if 200 <= status < 300:
                        rp = RobotFileParser()
                        rp.parse((cached["text"] or "").splitlines())
                        self._robots[host] = rp
                    else:
                        self._robots[host] = None

            parser = self._robots[host]
            if parser is None:
                return True, ""
            allowed = parser.can_fetch(business_user_agent(self.settings), url)
            return (True, "") if allowed else (False, "robots_disallowed")

    async def fetch(self, client: httpx.AsyncClient, url: str) -> FetchResult:
        if config.user_agent_is_placeholder(self.settings.user_agent):
            return FetchResult(url=url, status=0, error_code="network_disabled")

        allowed, robot_err = await self._can_fetch(client, url)
        if not allowed:
            return FetchResult(url=url, status=0, error_code=robot_err)

        cache_key = "get:" + hashlib.sha256(url.encode()).hexdigest()
        cached = db.http_cache_get(self.cache_conn, cache_key, self.settings.crawl.cache_ttl_days)
        if cached:
            return FetchResult(**cached)

        host = urlparse(url).netloc.lower()
        headers = {
            "User-Agent": business_user_agent(self.settings),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        }
        ssl_valid = True
        started = time.monotonic()
        try:
            await self._pace(host)
            resp = await client.get(url, headers=headers, timeout=self.settings.crawl.timeout_seconds, follow_redirects=True)
        except httpx.TooManyRedirects:
            return FetchResult(url=url, status=0, error_code="redirect_loop")
        except httpx.TimeoutException:
            return FetchResult(url=url, status=0, error_code="timeout")
        except (httpx.ConnectError, httpx.RequestError) as exc:
            msg = str(exc).lower()
            if isinstance(getattr(exc, "__cause__", None), socket.gaierror) or "name or service not known" in msg or "getaddrinfo" in msg:
                return FetchResult(url=url, status=0, error_code="dns_error")
            if isinstance(getattr(exc, "__cause__", None), ssl.SSLError) or "ssl" in msg or "certificate" in msg:
                if url.startswith("https://"):
                    try:
                        http_url = "http://" + url[len("https://"):]
                        resp = await client.get(http_url, headers=headers, timeout=self.settings.crawl.timeout_seconds, follow_redirects=True)
                        ssl_valid = False
                    except Exception:
                        return FetchResult(url=url, status=0, error_code="ssl_error")
                else:
                    return FetchResult(url=url, status=0, error_code="ssl_error")
            else:
                return FetchResult(url=url, status=0, error_code="timeout")

        elapsed_ms = int((time.monotonic() - started) * 1000)
        final_url = str(resp.url)
        offsite = not _same_site(url, final_url)
        text = (resp.text or "")[: self.settings.crawl.max_body_bytes]
        size_bytes = len(resp.content or text.encode("utf-8", "ignore"))
        result = FetchResult(
            url=final_url,
            status=resp.status_code,
            text=text,
            content_type=resp.headers.get("content-type", ""),
            elapsed_ms=elapsed_ms,
            size_bytes=size_bytes,
            ssl_valid=ssl_valid,
            offsite=offsite,
        )
        if not offsite and 200 <= resp.status_code < 300 and text:
            db.http_cache_set(
                self.cache_conn,
                cache_key,
                {
                    "url": result.url,
                    "status": result.status,
                    "text": result.text,
                    "content_type": result.content_type,
                    "elapsed_ms": result.elapsed_ms,
                    "size_bytes": result.size_bytes,
                    "ssl_valid": result.ssl_valid,
                    "offsite": False,
                    "error_code": "",
                },
            )
        return result


async def crawl_campaign_async(
    conn: Any,
    cache_conn: Any,
    campaign: Campaign,
    settings: Settings,
    presets: dict[str, Preset],
    *,
    retry_failed: bool = False,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    leads = db.list_leads_to_crawl(conn, campaign.id, retry_failed=retry_failed)
    if not leads:
        return {"processed": 0, "passed": 0, "excluded": 0, "outcomes": {}}

    existing_by_lead = {
        lead["id"]: [
            ContactItem(kind=c["kind"], value=c["value"], source_url=c["source_url"], own_domain=bool(c["own_domain"]))
            for c in db.get_contacts(conn, lead["id"])
        ]
        for lead in leads
    }

    crawler = AsyncCrawler(settings, cache_conn, transport=transport)
    sem = asyncio.Semaphore(max(1, settings.crawl.concurrency))
    target_kws = [k.lower() for k in config.effective_target_signals(campaign, presets)]
    outcomes: Counter[str] = Counter()

    async def process_one(client: httpx.AsyncClient, lead: dict[str, Any]) -> dict[str, Any]:
        async with sem:
            existing_contacts = existing_by_lead.get(lead["id"], [])
            website = lead.get("website") or ""
            domain = lead.get("domain") or (_registered_domain(urlparse(website).netloc) if website else "")
            if not website:
                outcomes["no_website"] += 1
                return {
                    "lead": lead,
                    "crawl_status": "no_website",
                    "crawl_reason": "No website",
                    "signals": SiteSignals(),
                    "distilled_text": "",
                    "contacts": existing_contacts,
                }

            home = await crawler.fetch(client, website)
            problem = _page_problem(home)
            rendered = False
            pages_html: list[tuple[str, str]] = []

            if problem == "js_shell" and settings.crawl.playwright_enabled:
                try:
                    rendered_data = await asyncio.to_thread(
                        playwright_fallback.render_page_sync, website, business_user_agent(settings), settings
                    )
                    if rendered_data and rendered_data.get("html"):
                        home = FetchResult(
                            url=rendered_data["url"],
                            status=200,
                            text=rendered_data["html"],
                            content_type="text/html",
                            elapsed_ms=rendered_data["elapsed_ms"],
                            size_bytes=rendered_data["size_bytes"],
                            ssl_valid=home.ssl_valid,
                        )
                        problem = _page_problem(home)
                        rendered = True
                except Exception as exc:
                    log.debug("Playwright fallback failed for %s: %s", website, exc)

            if problem:
                outcomes[problem] += 1
                return {
                    "lead": lead,
                    "crawl_status": problem,
                    "crawl_reason": problem,
                    "signals": SiteSignals(ssl_valid=home.ssl_valid, load_ms=home.elapsed_ms),
                    "distilled_text": "",
                    "contacts": existing_contacts,
                }

            outcomes["ok"] += 1
            pages_html.append((home.url, home.text))
            parsed_home = parse_single_page(home.text, home.url, domain, is_homepage=True)
            parsed_pages = [parsed_home]

            for link in parsed_home["next_links"][: max(0, settings.crawl.max_pages_per_site - 1)]:
                sub = await crawler.fetch(client, link)
                if not _page_problem(sub):
                    pages_html.append((sub.url, sub.text))
                    parsed_pages.append(parse_single_page(sub.text, sub.url, domain, is_homepage=False))

            all_contacts = existing_contacts + [c for p in parsed_pages for c in p["contacts"]]
            deduped_contacts = _dedupe_contacts(all_contacts)

            cms = sorted({c for p in parsed_pages for c in p["cms"]})
            tools = sorted({t for p in parsed_pages for t in p["tools"]})
            headings = []
            for p in parsed_pages:
                headings.extend(p["headings"])
            headings = list(dict.fromkeys(headings))[:10]

            all_page_text = " ".join(p["full_text"] for p in parsed_pages).lower()
            kw_hits = [kw for kw in target_kws if kw in all_page_text]

            combined_text = "\n".join(
                [
                    f"Title: {parsed_home['title']}" if parsed_home["title"] else "",
                    f"Meta: {parsed_home['meta_desc']}" if parsed_home["meta_desc"] else "",
                    ("Headings: " + " | ".join(headings)) if headings else "",
                    "Copy: " + " ".join(p["excerpt"] for p in parsed_pages)[:1600],
                ]
            ).strip()
            forbidden = [c.value for c in deduped_contacts if c.kind in {"email", "phone"}]
            distilled = scrub_pii(combined_text, forbidden)[:2200]

            page_kb = max(1, int(home.size_bytes / 1024)) if home.size_bytes else 1
            signals = SiteSignals(
                pages_checked=[u for u, _ in pages_html],
                cms=cms,
                tools=tools,
                has_contact_form=any(p["has_form"] for p in parsed_pages),
                has_booking=any(p["has_booking"] for p in parsed_pages),
                has_chat=any(p["has_chat"] for p in parsed_pages),
                has_client_portal=any(p["has_portal"] for p in parsed_pages),
                has_careers_page=any(p["has_careers"] for p in parsed_pages),
                has_pricing_page=any(p["has_pricing"] for p in parsed_pages),
                pdf_count=sum(p["pdf_count"] for p in parsed_pages),
                mobile_friendly=parsed_home["mobile_friendly"],
                click_to_call=any(p["click_to_call"] for p in parsed_pages),
                ssl_valid=home.ssl_valid,
                load_ms=home.elapsed_ms,
                page_kb=page_kb,
                slow_load=(home.elapsed_ms > settings.crawl.slow_load_ms or page_kb > 1500),
                rendered=rendered,
                keyword_hits=kw_hits,
            )
            return {
                "lead": lead,
                "crawl_status": "ok",
                "crawl_reason": "",
                "signals": signals,
                "distilled_text": distilled,
                "contacts": deduped_contacts,
            }

    client_kwargs: dict[str, Any] = {
        "max_redirects": settings.crawl.max_redirects,
        "limits": httpx.Limits(max_connections=max(10, settings.crawl.concurrency * 2)),
    }
    if transport is not None:
        client_kwargs["transport"] = transport

    async with httpx.AsyncClient(**client_kwargs) as client:
        results_buffer = await asyncio.gather(*(process_one(client, lead) for lead in leads))

    passed = 0
    excluded = 0
    with db.transaction(conn):
        for res in results_buffer:
            lead = res["lead"]
            contacts: list[ContactItem] = res["contacts"]
            signals: SiteSignals = res["signals"]
            emails = [c for c in contacts if c.kind == "email"]
            phones = [c for c in contacts if c.kind == "phone"]
            forms = [c for c in contacts if c.kind == "form"]
            gate = bool(emails or phones or forms)

            if not gate:
                excluded += 1
                stage = "excluded"
                excluded_reason = "no_contact" if res["crawl_status"] in {"ok", "no_website"} else f"crawl:{res['crawl_status']}"
                base_score, breakdown = 0, {"reachability": 0, "signals": 0, "intent": 0, "completeness": 0}
            else:
                passed += 1
                stage = "crawled" if lead["stage"] == "new" else lead["stage"]
                excluded_reason = ""
                contact_info = {
                    "has_email": bool(emails),
                    "has_phone": bool(phones),
                    "has_form": bool(forms),
                    "own_domain_email": any(c.own_domain for c in emails),
                }
                base_score, breakdown = score.compute_base_score(lead, contact_info, signals)

            db.save_crawl_result(
                conn,
                lead["id"],
                crawl_status=res["crawl_status"],
                crawl_reason=res["crawl_reason"],
                stage=stage,
                excluded_reason=excluded_reason,
                base_score=base_score,
                total_score=base_score,
                breakdown=breakdown,
                signals=signals.model_dump(mode="json"),
                distilled_text=res["distilled_text"],
                contacts=contacts,
                commit=False,
            )

    return {
        "processed": len(leads),
        "passed": passed,
        "excluded": excluded,
        "outcomes": dict(outcomes),
    }
