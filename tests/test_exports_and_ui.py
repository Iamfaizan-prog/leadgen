from __future__ import annotations

import json

from fastapi.testclient import TestClient

from leadgen import config, db, discover, outreach, web
from leadgen.models import LeadInput


def test_universal_json_and_markdown_exports(conn, campaign):
    discover.ingest_leads(
        conn,
        campaign,
        [LeadInput(name="North CPA", website="https://northcpa.com", domain="northcpa.com", email="hi@northcpa.com", source="ddg")],
    )
    lead = db.list_leads_to_crawl(conn, campaign.id)[0]
    db.save_crawl_result(
        conn, lead["id"],
        crawl_status="ok", crawl_reason="", stage="crawled", excluded_reason="",
        base_score=74, total_score=74, breakdown={"reachability": 95},
        signals={"cms": ["WordPress"], "has_client_portal": True, "pdf_count": 2, "keyword_hits": ["quickbooks"]},
        distilled_text="Full accounting and QuickBooks workflows.", contacts=[], commit=True,
    )
    db.toggle_flag(conn, lead["id"])
    db.save_lead_notes(conn, lead["id"], "Call controller directly", ["Hot lead", "Has portal"])

    rows, total = db.query_leads(conn, campaign.id, flagged_only=True)
    assert total == 1

    raw_json = json.loads(outreach.export_leads_json(rows, campaign))
    assert raw_json["lead_count"] == 1
    item = raw_json["leads"][0]
    assert item["site_copy"] == "Full accounting and QuickBooks workflows."
    assert item["flagged"] is True
    assert item["tags"] == ["Hot lead", "Has portal"]
    assert item["notes"] == "Call controller directly"

    md = outreach.export_leads_markdown(rows, campaign)
    assert "## 1. North CPA" in md
    assert "Full accounting and QuickBooks workflows." in md
    assert "Call controller directly" in md


def test_web_quick_add_bulk_and_exports(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "LEADS_DB_PATH", tmp_path / "leads.db")
    monkeypatch.setattr(config, "CACHE_DB_PATH", tmp_path / "cache.db")
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path / "config")
    (tmp_path / "config").mkdir()

    client = TestClient(web.app)
    resp = client.post(
        "/leads/quick-add",
        data={"campaign_id": "default_01", "urls_or_names": "firmone.com\nFirm Two, firmtwo.com, +13125550100, hi@firmtwo.com"},
        follow_redirects=False,
    )
    assert resp.status_code == 303

    assert client.get("/export?campaign_id=default_01&format=json").status_code == 200
    assert client.get("/export?campaign_id=default_01&format=md").status_code == 200
    assert client.get("/export?campaign_id=default_01&format=csv&channel=all").status_code == 200
    assert client.get("/print?campaign_id=default_01").status_code == 200
