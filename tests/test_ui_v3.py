from __future__ import annotations

from fastapi.testclient import TestClient

from leadgen import config, db, discover, web
from leadgen.models import LeadInput


def test_rescore_signals_and_followup_due(conn, campaign, presets):
    discover.ingest_leads(
        conn,
        campaign,
        [LeadInput(name="Xero CPA", website="https://xerocpa.com", domain="xerocpa.com", email="hi@xerocpa.com", source="ddg")],
    )
    lead = db.list_leads_to_crawl(conn, campaign.id)[0]
    db.save_crawl_result(
        conn, lead["id"],
        crawl_status="ok", crawl_reason="", stage="crawled", excluded_reason="",
        base_score=50, total_score=50, breakdown={"reachability": 85},
        signals={"cms": [], "tools": [], "keyword_hits": []},
        distilled_text="We specialize in Xero and payroll automation.", contacts=[], commit=True,
    )

    updated_campaign = campaign.model_copy(update={"target_signals": ["Xero", "payroll"]})
    n = db.rescore_campaign_signals(conn, updated_campaign, presets)
    assert n == 1
    refreshed = db.get_lead(conn, lead["id"])
    assert refreshed["base_score"] >= 50
    sig_row = db.get_signals(conn, lead["id"])
    assert set(sig_row["signals"]["keyword_hits"]) == {"xero", "payroll"}

    db.update_lead_stage(conn, lead["id"], "contacted")
    conn.execute("UPDATE leads SET contacted_at='2020-01-01T00:00:00+00:00' WHERE id=?", (lead["id"],))
    conn.commit()
    due_rows, total = db.query_leads(conn, campaign.id, stage="all", followup_due=True)
    assert total == 1
    assert due_rows[0]["id"] == lead["id"]


def test_settings_new_campaign_and_quick_peek_api(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "LEADS_DB_PATH", tmp_path / "leads.db")
    monkeypatch.setattr(config, "CACHE_DB_PATH", tmp_path / "cache.db")
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path / "config")
    (tmp_path / "config").mkdir()

    client = TestClient(web.app)
    assert client.get("/settings").status_code == 200
    r = client.post(
        "/campaign/new",
        data={"campaign_id": "tx_hvac_01", "niche": "home_services", "region": "Austin, TX", "country": "US", "offer": "Dispatch automation"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert "tx_hvac_01" in r.headers["location"]

    client.post(
        "/leads/quick-add",
        data={"campaign_id": "tx_hvac_01", "urls_or_names": "coolair.com"},
        follow_redirects=False,
    )
    conn = db.connect(tmp_path / "leads.db")
    rows, _ = db.query_leads(conn, "tx_hvac_01", stage="all")
    lid = rows[0]["id"]
    peek = client.get(f"/api/lead/{lid}")
    assert peek.status_code == 200
    assert peek.json()["lead"]["domain"] == "coolair.com"
