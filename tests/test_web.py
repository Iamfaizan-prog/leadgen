from __future__ import annotations

from fastapi.testclient import TestClient

from leadgen import config, db, web


def test_web_routes_smoke(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "LEADS_DB_PATH", tmp_path / "leads.db")
    monkeypatch.setattr(config, "CACHE_DB_PATH", tmp_path / "cache.db")
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path / "config")
    (tmp_path / "config").mkdir()

    client = TestClient(web.app)
    assert client.get("/").status_code == 200
    assert client.get("/leads").status_code == 200
    assert client.get("/chatbot").status_code == 200
    assert client.get("/review").status_code == 200

    csv_bytes = b"name,website,email\nTest Firm,https://testfirm.com,hi@testfirm.com\n"
    resp = client.post(
        "/import-csv",
        data={"campaign_id": "default_01"},
        files={"file": ("leads.csv", csv_bytes, "text/csv")},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    conn = db.connect(tmp_path / "leads.db")
    _, total = db.query_leads(conn, "default_01", stage="all")
    assert total == 1
