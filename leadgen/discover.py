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

    queries = [f"{base_query} {exclusions}"]
    signals = config.effective_target_signals(campaign, presets)
    if signals:
        queries.append(f'{niche_label} "{signals[0]}" {campaign.region} {exclusions}')
    if len(signals) > 1:
        queries.append(f'{niche_label} "{signals[1]}" {campaign.region} {exclusions}')

    region_map = {"US": "us-en", "UK": "uk-en", "AU": "au-en"}
    ddg_region = region_map.get(campaign.country.value, "wt-wt")

    raw_results: list[dict[str, str]] = []
    errors: list[str] = []

    use_ddgs = http_client is None
    if use_ddgs:
        try:
            for idx, q in enumerate(queries):
                if idx > 0:
                    time.sleep(1.5)
                rows = _ddgs_search(q, max_results=max(25, campaign.max_businesses), region=ddg_region)
                raw_results.extend(rows)
        except ImportError:
            use_ddgs = False
            errors.append("ddgs package not installed")
        except Exception as exc:
            errors.append(f"ddgs: {exc}")

    if not raw_results:
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            ),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        }
        own_client = http_client is None
        client = http_client or httpx.Client(timeout=20.0, follow_redirects=True)
        try:
            for idx, q in enumerate(queries):
                if idx > 0:
                    time.sleep(2.0)
                resp = client.get(f"https://html.duckduckgo.com/html/?q={quote_plus(q)}", headers=headers)
                if resp.status_code == 202:
                    errors.append("html.duckduckgo.com returned HTTP 202 (bot check)")
                    break
                if resp.status_code >= 400:
                    errors.append(f"html.duckduckgo.com HTTP {resp.status_code}")
                    continue
                parsed = parse_ddg_html(resp.text)
                if not parsed and "anomaly" in resp.text.lower():
                    errors.append("html.duckduckgo.com served CAPTCHA challenge")
                    break
                raw_results.extend(parsed)
        finally:
            if own_client:
                client.close()

    if not raw_results and errors:
        raise RuntimeError(
            "Web search blocked or failed (" + "; ".join(errors) + "). "
            "Run 'pip install ddgs' or use Google Maps (gmaps) / CSV import."
        )

    out: list[LeadInput] = []
    seen_domains: set[str] = set()
    for item in raw_results:
        website, domain = normalize_website(item.get("url", ""))
        if not domain or domain in seen_domains:
            continue
        parsed_url = urlparse(website)
        root_site = f"{parsed_url.scheme}://{parsed_url.netloc}"
        title_clean = re.split(r"\s+[|\-–—:]\s+", item.get("title", ""))[0].strip() or domain
        lead = LeadInput(
            name=title_clean[:120],
            website=root_site,
            domain=domain,
            source="ddg",
            source_id=f"ddg:{domain}",
        )
        if is_excluded_lead(lead, campaign):
            continue
        seen_domains.add(domain)
        out.append(lead)
        if len(out) >= campaign.max_businesses:
            break
    return out


def discover_gmaps(
    campaign: Campaign,
    settings: Settings,
    presets: dict[str, Preset],
) -> list[LeadInput]:
    """Free live Google Maps discovery via Playwright (supports multi-query ';' and system Chrome fallback)."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise RuntimeError("Playwright not installed. Run: pip install playwright && playwright install chromium") from exc

    from .playwright_fallback import launch_chromium

    preset = presets.get(campaign.niche)
    niche_label = preset.display if preset and preset.display else campaign.niche.replace("_", " ")
    raw_query = campaign.google_query.strip() or f"{niche_label} in {campaign.region}".strip()
    queries = [q.strip() for q in raw_query.split(";") if q.strip()]
    target_count = max(1, int(campaign.max_businesses))

    out: list[LeadInput] = []
    seen_place_urls: list[str] = []
    seen_set: set[str] = set()

    with sync_playwright() as pw:
        browser = launch_chromium(pw, headless=settings.crawl.gmaps_headless)
        try:
            ctx = browser.new_context(locale="en-US", viewport={"width": 1280, "height": 900})
            page = ctx.new_page()

            for q in queries:
                if len(seen_place_urls) >= target_count:
                    break
                search_url = f"https://www.google.com/maps/search/{quote_plus(q)}?hl=en"
                page.goto(search_url, wait_until="domcontentloaded", timeout=30000)

                for btn_name in ("Accept all", "Reject all", "I agree"):
                    btn = page.get_by_role("button", name=btn_name)
                    if btn.count() > 0:
                        try:
                            btn.first.click(timeout=2000)
                            page.wait_for_timeout(1000)
                            break
                        except Exception:
                            pass

                feed = page.locator('div[role="feed"]')
                try:
                    feed.wait_for(state="visible", timeout=12000)
                except Exception:
                    if "/maps/place/" in page.url:
                        clean_href = page.url.split("?")[0]
                        if clean_href not in seen_set:
                            seen_set.add(clean_href)
                            seen_place_urls.append(page.url)
                    continue

                stagnant = 0
                last_count = 0
                while len(seen_place_urls) < target_count and stagnant < 5:
                    links = feed.locator('a[href*="/maps/place/"]')
                    count = links.count()
                    for i in range(count):
                        href = links.nth(i).get_attribute("href") or ""
                        clean_href = href.split("?")[0]
                        if clean_href and clean_href not in seen_set:
                            seen_set.add(clean_href)
                            seen_place_urls.append(href)
                    if len(seen_place_urls) >= target_count:
                        break
                    if len(seen_place_urls) == last_count:
                        stagnant += 1
                    else:
                        stagnant = 0
                        last_count = len(seen_place_urls)
                    feed.evaluate("(el) => { el.scrollTop = el.scrollHeight; }")
                    page.wait_for_timeout(1500)

            for place_url in seen_place_urls[:target_count]:
                try:
                    page.goto(place_url, wait_until="domcontentloaded", timeout=20000)
                    main_pane = page.locator('div[role="main"]').first
                    main_pane.wait_for(state="visible", timeout=8000)
                    page.wait_for_timeout(500)

                    pane_text = (main_pane.inner_text() or "").lower()
                    if "permanently closed" in pane_text:
                        continue

                    name_el = main_pane.locator("h1").first
                    name = normalize_name(name_el.inner_text() if name_el.count() else "")
                    if not name:
                        continue

                    website_raw = ""
                    web_btn = main_pane.locator('a[data-item-id="authority"]').first
                    if web_btn.count():
                        website_raw = web_btn.get_attribute("href") or ""
                    website, domain = normalize_website(website_raw)

                    phone_raw = ""
                    ph_btn = main_pane.locator('button[data-item-id^="phone:tel:"]').first
                    if ph_btn.count():
                        phone_raw = (ph_btn.get_attribute("data-item-id") or "").replace("phone:tel:", "")
                    phone = normalize_phone(phone_raw)

                    address = ""
                    addr_btn = main_pane.locator('button[data-item-id="address"]').first
                    if addr_btn.count():
                        address = (addr_btn.get_attribute("aria-label") or addr_btn.inner_text() or "").replace("Address:", "").strip()

                    if not (website or phone):
                        continue

                    lead = LeadInput(
                        name=name,
                        website=website,
                        domain=domain,
                        phone_e164=phone,
                        address=address,
                        source="gmaps",
                        source_id=place_url.split("?")[0][-120:],
                    )
                    if not is_excluded_lead(lead, campaign):
                        out.append(lead)
                except Exception as exc:
                    log.debug("Skipping gmaps place %s: %s", place_url, exc)
        finally:
            browser.close()
    return out


def normalize_website(website: str) -> tuple[str, str]:
    text = (website or "").strip()
    if not text:
        return "", ""
    if not text.startswith(("http://", "https://")):
        text = "https://" + text
    try:
        parsed = urlparse(text)
    except ValueError:
        return "", ""
    host = (parsed.netloc or "").lower().split(":", 1)[0]
    bare = host[4:] if host.startswith("www.") else host
    if not bare or "." not in bare:
        return "", ""
    clean = parsed._replace(netloc=host, query="", fragment="").geturl().rstrip("/")
    return clean, bare


def normalize_phone(raw: str) -> str:
    text = (raw or "").strip()
    if not text:
        return ""
    has_plus = text.startswith("+")
    digits = re.sub(r"\D", "", text)
    if len(digits) < 7:
        return ""
    return ("+" if has_plus else "") + digits


def normalize_name(name: str) -> str:
    return " ".join((name or "").split())


# ------------------------------------------------------------------ CSV / Directory
def parse_csv_bytes(data: bytes) -> list[dict[str, str]]:
    text = data.decode("utf-8-sig", errors="replace")
    return [{k: str(v or "") for k, v in row.items()} for row in csv.DictReader(io.StringIO(text))]


def infer_csv_mapping(columns: list[str]) -> dict[str, str]:
    aliases = {
        "name": ("name", "business", "business_name", "company", "company_name", "title"),
        "website": ("website", "url", "site", "web", "domain", "website_url"),
        "phone": ("phone", "tel", "telephone", "phone_number", "mobile"),
        "email": ("email", "mail", "contact_email", "e-mail"),
        "address": ("address", "location", "full_address", "street"),
    }
    lowered = {col.strip().lower(): col for col in columns}
    mapping: dict[str, str] = {}
    for field, candidates in aliases.items():
        for cand in candidates:
            if cand in lowered:
                mapping[field] = lowered[cand]
                break
        if field not in mapping:
            for col_low, orig in lowered.items():
                if any(cand in col_low for cand in candidates):
                    mapping[field] = orig
                    break
    return mapping


def discover_csv(
    rows: list[dict[str, Any]],
    *,
    mapping: dict[str, str] | None = None,
    source_name: str = "upload.csv",
) -> list[LeadInput]:
    if not rows:
        return []
    cols = list(rows[0].keys())
    col_map = mapping or infer_csv_mapping(cols)
    out: list[LeadInput] = []
    for idx, row in enumerate(rows, start=1):
        name = normalize_name(str(row.get(col_map.get("name", "name"), "") or ""))
        if not name:
            continue
        raw_site = str(row.get(col_map.get("website", "website"), "") or "").strip()
        website, domain = normalize_website(raw_site)
        phone = normalize_phone(str(row.get(col_map.get("phone", "phone"), "") or ""))
        email = str(row.get(col_map.get("email", "email"), "") or "").strip().lower()
        address = " ".join(str(row.get(col_map.get("address", "address"), "") or "").split())
        # Keep any lead that has at least a website, phone, or email
        if not (website or phone or email):
            continue
        out.append(
            LeadInput(
                name=name,
                website=website,
                domain=domain,
                phone_e164=phone,
                email=email,
                address=address,
                source="csv",
                source_id=f"{source_name}:{idx}",
            )
        )
    return out


# ------------------------------------------------------------------ OSM / Overpass
def _overpass_query(tags_list: list[dict[str, str]], radius_km: float, lat: float, lon: float) -> str:
    radius_m = int(max(1.0, radius_km) * 1000)
    lines = ["[out:json][timeout:90];", "("]
    for tags in tags_list:
        cond = "".join(f'["{k}"="{v}"]' for k, v in tags.items() if k and v)
        if cond:
            lines.append(f"  nwr{cond}(around:{radius_m},{lat},{lon});")
    lines.append(");")
    lines.append("out center tags;")
    return "\n".join(lines)


def _osm_address(tags: dict[str, Any]) -> str:
    parts = [
        " ".join(str(tags.get(k, "")).split())
        for k in ("addr:housenumber", "addr:street", "addr:city", "addr:postcode")
    ]
    return ", ".join(p for p in parts if p)


def discover_osm(
    campaign: Campaign,
    settings: Settings,
    presets: dict[str, Preset],
    *,
    http_client: httpx.Client | None = None,
) -> list[LeadInput]:
    if config.user_agent_is_placeholder(settings.user_agent):
        raise RuntimeError("Network disabled: replace placeholder user_agent in config/settings.yaml")
    preset = presets.get(campaign.niche)
    tags_list = campaign.osm_tags or (preset.osm if preset else [])
    if not tags_list:
        raise ValueError(f"No OSM tags configured for campaign '{campaign.id}' / niche '{campaign.niche}'")
    if not campaign.region.strip():
        raise ValueError("Campaign region is required for OSM discovery")

    own_client = http_client is None
    client = http_client or httpx.Client(timeout=max(30.0, settings.crawl.timeout_seconds))
    try:
        geo_url = f"{OSM_NOMINATIM}?{urlencode({'q': campaign.region, 'format': 'json', 'limit': 1})}"
        geo_resp = client.get(geo_url, headers={"User-Agent": settings.user_agent})
        geo_resp.raise_for_status()
        places = geo_resp.json()
        if not places:
            raise ValueError(f"Nominatim could not geocode region '{campaign.region}'")
        lat, lon = float(places[0]["lat"]), float(places[0]["lon"])
        query = _overpass_query(tags_list, campaign.radius_km, lat, lon)

        errors: list[str] = []
        for mirror in settings.discovery.overpass_mirrors:
            endpoint = mirror.rstrip("/")
            if not endpoint.endswith("/api/interpreter"):
                endpoint += "/api/interpreter"
            try:
                resp = client.post(
                    endpoint,
                    data={"data": query},
                    headers={"User-Agent": settings.user_agent, "Accept": "*/*"},
                    timeout=90.0,
                )
                if resp.status_code >= 400:
                    errors.append(f"{mirror}: HTTP {resp.status_code}")
                    continue
                data = resp.json()
                out: list[LeadInput] = []
                for el in data.get("elements", []):
                    tags = el.get("tags") or {}
                    name = normalize_name(tags.get("name", ""))
                    if not name:
                        continue
                    website, domain = normalize_website(
                        tags.get("website") or tags.get("contact:website") or tags.get("url") or ""
                    )
                    phone = normalize_phone(tags.get("phone") or tags.get("contact:phone") or "")
                    email = str(tags.get("email") or tags.get("contact:email") or "").strip().lower()
                    out.append(
                        LeadInput(
                            name=name,
                            website=website,
                            domain=domain,
                            phone_e164=phone,
                            email=email,
                            address=_osm_address(tags),
                            source="osm",
                            source_id=f"osm:{el.get('type', 'node')}/{el.get('id', '')}",
                        )
                    )
                return out
            except Exception as exc:
                errors.append(f"{mirror}: {exc}")
                log.warning("Overpass mirror failed (%s): %s", mirror, exc)
        raise RuntimeError("All Overpass mirrors failed: " + " | ".join(errors))
    finally:
        if own_client:
            client.close()


# ------------------------------------------------------------------ Google Places (v1)
def discover_google_places(
    campaign: Campaign,
    settings: Settings,
    presets: dict[str, Preset],
    conn: Any,
    *,
    http_client: httpx.Client | None = None,
) -> list[LeadInput]:
    if not settings.discovery.google_enabled:
        raise ValueError("Google Places is disabled in config/settings.yaml (discovery.google_enabled: false)")
    key = config.api_key("GOOGLE_PLACES_API_KEY")
    if not key:
        raise ValueError("GOOGLE_PLACES_API_KEY is not set in .env")

    quota_key = f"google_places:{date.today().isoformat()}"
    used = db.quota_get(conn, quota_key)
    cap = settings.discovery.google_daily_cap
    if used >= cap:
        raise RuntimeError(f"Google Places daily cap reached ({used}/{cap})")

    preset = presets.get(campaign.niche)
    query_text = campaign.google_query.strip() or (
        f"{preset.display if preset and preset.display else campaign.niche} in {campaign.region}"
    )
    payload: dict[str, Any] = {"textQuery": query_text, "pageSize": 20}
    if preset and preset.google:
        payload["includedType"] = preset.google[0]

    own_client = http_client is None
    client = http_client or httpx.Client(timeout=max(20.0, settings.crawl.timeout_seconds))
    out: list[LeadInput] = []
    page_token = ""
    seen_tokens: set[str] = set()
    try:
        while True:
            if used >= cap:
                break
            page_payload = dict(payload)
            if page_token:
                page_payload["pageToken"] = page_token
            resp = client.post(
                GOOGLE_PLACES_ENDPOINT,
                json=page_payload,
                headers={
                    "X-Goog-Api-Key": key,
                    "X-Goog-FieldMask": GOOGLE_FIELDS,
                    "Content-Type": "application/json",
                },
            )
            used = db.quota_bump(conn, quota_key, 1)
            if resp.status_code >= 400:
                raise RuntimeError(f"Google Places HTTP {resp.status_code}: {resp.text[:250]}")
            body = resp.json()
            for place in body.get("places", []):
                name = normalize_name((place.get("displayName") or {}).get("text", ""))
                if not name:
                    continue
                website, domain = normalize_website(place.get("websiteUri", ""))
                phone = normalize_phone(place.get("nationalPhoneNumber", ""))
                out.append(
                    LeadInput(
                        name=name,
                        website=website,
                        domain=domain,
                        phone_e164=phone,
                        address=(place.get("formattedAddress") or "").replace("\n", ", "),
                        source="google",
                        source_id=f"google:{place.get('id', '')}",
                    )
                )
            page_token = str(body.get("nextPageToken") or "")
            if not page_token or page_token in seen_tokens:
                break
            seen_tokens.add(page_token)
        return out
    finally:
        if own_client:
            client.close()


# ------------------------------------------------------------------ DB ingestion + cheap indexed dedupe
def ingest_leads(
    conn: Any,
    campaign: Campaign,
    leads: list[LeadInput],
    *,
    limit: int | None = None,
) -> dict[str, int]:
    db.save_campaign(conn, campaign)
    cap = max(1, int(limit or campaign.max_businesses))
    imported = 0
    deduped = 0
    stamp = db.now_iso()

    with db.transaction(conn):
        for item in leads:
            if imported >= cap:
                break
            if is_excluded_lead(item, campaign):
                continue
            existing = db.find_existing_lead(
                conn,
                campaign.id,
                domain=item.domain,
                phone_e164=item.phone_e164,
                name=item.name,
            )
            if existing:
                deduped += 1
                updates: list[str] = []
                vals: list[Any] = []
                if not existing["website"] and item.website:
                    updates.extend(["website=?", "domain=?"])
                    vals.extend([item.website, item.domain])
                if not existing["phone_e164"] and item.phone_e164:
                    updates.append("phone_e164=?")
                    vals.append(item.phone_e164)
                if not existing["address"] and item.address:
                    updates.append("address=?")
                    vals.append(item.address)
                if updates:
                    updates.append("updated_at=?")
                    vals.extend([stamp, existing["id"]])
                    conn.execute(f"UPDATE leads SET {', '.join(updates)} WHERE id=?", vals)
                seed_contacts: list[ContactItem] = []
                if item.email:
                    seed_contacts.append(ContactItem(kind="email", value=item.email, source_url=item.source))
                if item.phone_e164:
                    seed_contacts.append(ContactItem(kind="phone", value=item.phone_e164, source_url=item.source))
                if seed_contacts:
                    db.upsert_contacts(conn, existing["id"], seed_contacts, commit=False)
                continue

            cur = conn.execute(
                """INSERT INTO leads(
                     campaign_id, name, website, domain, phone_e164, address,
                     source, source_id, stage, crawl_status, ai_status, created_at, updated_at
                   ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    campaign.id,
                    item.name,
                    item.website,
                    item.domain,
                    item.phone_e164,
                    item.address,
                    item.source,
                    item.source_id,
                    "new",
                    "pending",
                    "pending",
                    stamp,
                    stamp,
                ),
            )
            lead_id = int(cur.lastrowid)
            seed_contacts = []
            if item.email:
                own = bool(item.domain and item.email.endswith("@" + item.domain))
                seed_contacts.append(ContactItem(kind="email", value=item.email, source_url=item.source, own_domain=own))
            if item.phone_e164:
                seed_contacts.append(ContactItem(kind="phone", value=item.phone_e164, source_url=item.source))
            if seed_contacts:
                db.upsert_contacts(conn, lead_id, seed_contacts, commit=False)
            imported += 1

    return {"found": len(leads), "imported": imported, "deduped": deduped}
