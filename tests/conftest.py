from __future__ import annotations

import pytest

from leadgen import config, db
from leadgen.models import Campaign, Country, Sender


@pytest.fixture()
def settings():
    base = config.load_settings()
    return base.model_copy(
        update={
            "user_agent": "leadgen-test/0.2 (test@example.com)",
            "crawl": base.crawl.model_copy(update={"min_delay_per_host": 0.0}),
            "ai": base.ai.model_copy(update={"min_seconds_between_calls": 0.0}),
        }
    )


@pytest.fixture()
def presets():
    return config.load_presets()


@pytest.fixture()
def campaign():
    return Campaign(
        id="test_accounting_01",
        niche="accounting",
        region="Chicago, Illinois, United States",
        country=Country.US,
        offer="Automated invoice extraction and reconciliation pipelines",
        target_signals=["QuickBooks", "client portal", "PDF"],
        sender=Sender(
            name="Faizan",
            business="DevOps Solutions",
            email="faizan@example.com",
            postal_address="123 Main St, Chicago, IL 60601",
        ),
    )


@pytest.fixture()
def conn(tmp_path):
    c = db.connect(tmp_path / "leads.db")
    yield c
    c.close()


@pytest.fixture()
def cache_conn(tmp_path):
    c = db.connect_cache(tmp_path / "cache.db")
    yield c
    c.close()
