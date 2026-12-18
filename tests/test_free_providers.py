from __future__ import annotations

import httpx

from leadgen import db, discover
from leadgen.models import LeadInput


def test_ddg_parses_uddg_links_and_filters_aggregators_and_chains(conn, campaign, settings, presets):
    fake_serp = """
    <html><body>
      <div class="result"><div class="result__body">
        <a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fwww.yelp.com%2Fbiz%2Fsome-cpa">Yelp CPA</a>
        <div class="result__snippet">Directory</div>
      </div></div>
      <div class="result"><div class="result__body">
        <a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fwww.hrblock.com%2Flocal">H&amp;R Block Chicago</a>
        <div class="result__snippet">Chain</div>
      </div></div>
      <div class="result"><div class="result__body">
        <a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fwestloopcpa.com%2Ftax-prep">West Loop CPA | Tax &amp; Bookkeeping</a>
        <div class="result__snippet">QuickBooks specialists</div>
      </div></div>
    </body></html>
    """

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=fake_serp)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    leads = discover.discover_ddg(campaign, settings, presets, http_client=client)
    assert [l.domain for l in leads] == ["westloopcpa.com"]
    assert leads[0].name == "West Loop CPA"
    assert leads[0].website == "https://westloopcpa.com"


def test_enrichment_queue_skips_no_website_and_failed_crawls_by_default(conn, campaign):
    discover.ingest_leads(
        conn,
        campaign,
        [
            LeadInput(name="Good Live CPA", website="https://goodcpa.com", domain="goodcpa.com", email="hi@goodcpa.com", source="ddg"),
            LeadInput(name="Ghost Phone Only", phone_e164="+13125550101", source="osm"),
        ],
    )
    rows = db.list_leads_to_crawl(conn, campaign.id)
    good_id = next(r["id"] for r in rows if r["name"] == "Good Live CPA")
    ghost_id = next(r["id"] for r in rows if r["name"] == "Ghost Phone Only")

    db.save_crawl_result(
        conn, good_id,
        crawl_status="ok", crawl_reason="", stage="crawled", excluded_reason="",
        base_score=75, total_score=75, breakdown={}, signals={}, distilled_text="Real CPA copy", contacts=[], commit=True,
    )
    db.save_crawl_result(
        conn, ghost_id,
        crawl_status="no_website", crawl_reason="No website", stage="crawled", excluded_reason="",
        base_score=25, total_score=25, breakdown={}, signals={}, distilled_text="", contacts=[], commit=True,
    )

    queue_default = db.list_leads_for_enrichment(conn, campaign.id, require_site_text=True)
    assert [q["id"] for q in queue_default] == [good_id]

    queue_all = db.list_leads_for_enrichment(conn, campaign.id, require_site_text=False)
    assert {q["id"] for q in queue_all} == {good_id, ghost_id}


import pytest


def test_ddg_raises_clear_error_on_202_instead_of_silent_zero(campaign, settings, presets):
    client = httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(202, text="")))
    with pytest.raises(RuntimeError, match="202"):
        discover.discover_ddg(campaign, settings, presets, http_client=client)


def test_ddg_uses_ddgs_metasearch_and_filters_chains(campaign, settings, presets, monkeypatch):
    monkeypatch.setattr(
        discover,
        "_ddgs_search",
        lambda q, max_results, region="us-en": [
            {"title": "Yelp Listing", "url": "https://www.yelp.com/biz/cpa", "snippet": ""},
            {"title": "Chicago Boutique CPA | QuickBooks", "url": "https://chicagoboutiquecpa.com/services", "snippet": ""},
        ],
    )
    leads = discover.discover_ddg(campaign, settings, presets)
    assert [l.domain for l in leads] == ["chicagoboutiquecpa.com"]
    assert leads[0].name == "Chicago Boutique CPA"
