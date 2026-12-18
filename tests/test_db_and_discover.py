from __future__ import annotations

import json

import httpx

from leadgen import db, discover


def test_split_databases_and_migrations(conn, cache_conn, campaign):
    db.save_campaign(conn, campaign)
    assert db.get_campaign(conn, campaign.id)["niche"] == "accounting"
    assert int(conn.execute("PRAGMA user_version").fetchone()[0]) >= 1

    db.http_cache_set(cache_conn, "k1", {"status": 200, "text": "hello"})
    assert db.http_cache_get(cache_conn, "k1", ttl_days=7)["text"] == "hello"
    assert db.cache_stats(cache_conn)["http"] == 1


def test_csv_accepts_phone_only_and_dedupes(conn, campaign):
    rows = [
        {"Business": "Alpha CPA", "URL": "https://alphacpa.com", "Tel": "+1 312-555-0101"},
        {"Business": "Beta Phone Only", "URL": "", "Tel": "+1 312-555-0102"},
        {"Business": "Alpha CPA Duplicate", "URL": "http://www.alphacpa.com/home", "Tel": ""},
    ]
    items = discover.discover_csv(rows)
    assert len(items) == 3

    res = discover.ingest_leads(conn, campaign, items)
    assert res["imported"] == 2
    assert res["deduped"] == 1
    leads, total = db.query_leads(conn, campaign.id, stage="all")
    assert total == 2
    assert any(l["name"] == "Beta Phone Only" for l in leads)


def test_google_places_pagination_and_quota(conn, campaign, settings, presets, monkeypatch):
    monkeypatch.setenv("GOOGLE_PLACES_API_KEY", "test-key")
    g_settings = settings.model_copy(
        update={"discovery": settings.discovery.model_copy(update={"google_enabled": True, "google_daily_cap": 5})}
    )

    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode())
        calls.append(body)
        if "pageToken" not in body:
            return httpx.Response(200, json={"places": [{"id": "1", "displayName": {"text": "Firm One"}, "websiteUri": "https://firm1.com"}], "nextPageToken": "p2"})
        return httpx.Response(200, json={"places": [{"id": "2", "displayName": {"text": "Firm Two"}, "websiteUri": "https://firm2.com"}]})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    found = discover.discover_google_places(campaign, g_settings, presets, conn, http_client=client)
    assert [f.name for f in found] == ["Firm One", "Firm Two"]
    assert calls[1]["pageToken"] == "p2"
    assert db.quota_get(conn, next(iter([r["quota_key"] for r in conn.execute("SELECT quota_key FROM api_quota")]))) == 2
