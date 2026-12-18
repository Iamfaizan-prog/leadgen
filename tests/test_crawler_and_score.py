from __future__ import annotations

import asyncio

import httpx

from leadgen import crawler, db, discover
from leadgen.models import LeadInput


def test_single_pass_async_crawl_extracts_signals_and_scores_offline(conn, cache_conn, campaign, settings, presets):
    discover.ingest_leads(
        conn,
        campaign,
        [
            LeadInput(name="North Loop CPA", website="https://northloop.test", domain="northloop.test", source="csv"),
            LeadInput(name="Blocked CPA", website="https://blocked.test", domain="blocked.test", source="csv"),
        ],
    )

    home_html = """
    <html><head><title>North Loop CPA | QuickBooks &amp; Tax</title>
    <meta name="viewport" content="width=device-width, initial-scale=1"></head>
    <body>
      <h1>Accounting &amp; Tax Preparation</h1>
      <p>We support QuickBooks and client onboarding. Reach us at partner@northloop.test or +1 312 555 0199.</p>
      <a href="/contact">Contact Us</a>
      <a href="/portal">Client Portal</a>
      <a href="/guide.pdf">Tax Checklist PDF</a>
      <script src="https://cdn.example/wp-content/themes/app.js"></script>
      <script src="https://js.hs-scripts.com/123.js"></script>
    </body></html>
    """
    contact_html = """
    <html><body><h1>Contact</h1>
      <form action="/contact"><input type="email" name="email"><textarea name="message"></textarea></form>
    </body></html>
    """

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/robots.txt"):
            return httpx.Response(200, text="User-agent: *\nAllow: /")
        if "blocked.test" in url:
            return httpx.Response(403, text="Forbidden")
        if url == "https://northloop.test/contact":
            return httpx.Response(200, text=contact_html, headers={"content-type": "text/html"})
        return httpx.Response(200, text=home_html, headers={"content-type": "text/html"})

    report = asyncio.run(
        crawler.crawl_campaign_async(
            conn, cache_conn, campaign, settings, presets, transport=httpx.MockTransport(handler)
        )
    )
    assert report["passed"] == 1
    assert report["excluded"] == 1
    assert report["outcomes"]["ok"] == 1
    assert report["outcomes"]["403"] == 1

    leads, _ = db.query_leads(conn, campaign.id, stage="active")
    assert len(leads) == 1
    lead = leads[0]
    assert lead["base_score"] > 50
    assert lead["total_score"] == lead["base_score"]  # immediately usable with zero AI
    sig_row = db.get_signals(conn, lead["id"])
    assert "WordPress" in sig_row["signals"]["cms"]
    assert "HubSpot" in sig_row["signals"]["tools"]
    assert sig_row["signals"]["has_client_portal"] is True
    assert "quickbooks" in sig_row["signals"]["keyword_hits"]
    # PII scrubbed from distilled text
    assert "partner@northloop.test" not in sig_row["distilled_text"]
