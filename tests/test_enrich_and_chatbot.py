from __future__ import annotations

import asyncio
import json

import httpx

from leadgen import db, discover, enrich
from leadgen.models import LeadInput


def _seed_crawled_lead(conn, campaign):
    discover.ingest_leads(
        conn,
        campaign,
        [LeadInput(name="Lakefront Accounting", website="https://lakefront.test", domain="lakefront.test", email="info@lakefront.test", source="csv")],
    )
    lead = db.list_leads_to_crawl(conn, campaign.id)[0]
    db.save_crawl_result(
        conn,
        lead["id"],
        crawl_status="ok",
        crawl_reason="",
        stage="crawled",
        excluded_reason="",
        base_score=62,
        total_score=62,
        breakdown={"reachability": 85, "signals": 45, "intent": 44, "completeness": 70},
        signals={"cms": ["WordPress"], "has_client_portal": True, "pdf_count": 3, "keyword_hits": ["quickbooks"]},
        distilled_text="Title: Lakefront Accounting\nCopy: QuickBooks bookkeeping and 3 PDF intake forms.",
        contacts=[],
        commit=True,
    )
    return lead["id"]


def test_chatbot_bridge_roundtrip(conn, campaign, presets):
    lid = _seed_crawled_lead(conn, campaign)
    bundles = enrich.build_prompt_bundles(conn, campaign, presets, limit=10, batch_size=5)
    assert len(bundles) == 1
    assert f"lead_id: {lid}" in bundles[0]["text"]
    assert "QuickBooks bookkeeping" in bundles[0]["text"]

    pasted_reply = f"""
    Sure! Here is the structured analysis based on your evidence:
    ```json
    [
      {{
        "lead_id": {lid},
        "fit_verdict": "strong",
        "summary": "Bookkeeping practice using QuickBooks and manual PDF forms.",
        "pain_angles": ["3 downloadable PDF intake forms"],
        "email_hook": "Noticed your 3 PDF client intake forms on Lakefront Accounting.",
        "call_opener": "Hi, saw you rely on PDF forms for QuickBooks onboarding.",
        "outreach_draft": "Hi Lakefront team, I noticed the PDF intake forms on your site."
      }}
    ]
    ```
    Hope that helps!
    """
    res = enrich.apply_manual_chatbot_import(conn, campaign, pasted_reply)
    assert res["applied"] == 1
    assert res["errors"] == []

    updated = db.get_lead(conn, lid)
    assert updated["stage"] == "enriched"
    assert updated["total_score"] > 62
    assert db.get_draft(conn, lid)["draft_text"].startswith("Hi Lakefront team")


def test_groq_async_enrichment_and_offline_fallback(conn, cache_conn, campaign, settings, presets, monkeypatch):
    lid = _seed_crawled_lead(conn, campaign)
    monkeypatch.setenv("GROQ_API_KEY", "test-groq-key")
    groq_only = settings.model_copy(update={"ai": settings.ai.model_copy(update={"provider_order": ["groq"]})})

    def handler(request: httpx.Request) -> httpx.Response:
        assert "api.groq.com" in str(request.url)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "lead_id": lid,
                                    "fit_verdict": "strong",
                                    "summary": "CPA firm using WordPress and QuickBooks.",
                                    "pain_angles": ["PDF intake"],
                                    "email_hook": "Saw your QuickBooks bookkeeping workflow.",
                                    "call_opener": "Quick question about client document intake.",
                                    "outreach_draft": "Hi team, noticed your QuickBooks checklist PDFs.",
                                }
                            )
                        }
                    }
                ]
            },
        )

    res = asyncio.run(
        enrich.enrich_campaign_async(
            conn, cache_conn, campaign, groq_only, presets, transport=httpx.MockTransport(handler)
        )
    )
    assert res["enriched"] == 1
    assert db.get_enrichment(conn, lid)["provider"] == "groq"
