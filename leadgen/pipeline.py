from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from . import crawler, db, discover, enrich
from .models import Campaign, Preset, Settings


def run_discover(
    conn: Any,
    campaign: Campaign,
    settings: Settings,
    presets: dict[str, Preset],
    *,
    provider: str = "osm",
    csv_path: Path | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    run_id = db.start_run(conn, campaign.id, f"discover:{provider}")
    try:
        if provider == "csv":
            if not csv_path:
                raise ValueError("csv_path is required for csv discovery")
            rows = discover.parse_csv_bytes(Path(csv_path).read_bytes())
            items = discover.discover_csv(rows, source_name=Path(csv_path).name)
        elif provider == "gmaps":
            items = discover.discover_gmaps(campaign, settings, presets)
        elif provider == "ddg":
            items = discover.discover_ddg(campaign, settings, presets)
        elif provider == "google":
            items = discover.discover_google_places(campaign, settings, presets, conn)
        elif provider == "osm":
            items = discover.discover_osm(campaign, settings, presets)
        else:
            raise ValueError(f"Unknown provider '{provider}'")

        stats = discover.ingest_leads(conn, campaign, items, limit=limit)
        db.finish_run(conn, run_id, status="completed", stats=stats)
        return stats
    except Exception as exc:
        db.finish_run(conn, run_id, status="failed", error=str(exc))
        raise


def run_crawl(
    conn: Any,
    cache_conn: Any,
    campaign: Campaign,
    settings: Settings,
    presets: dict[str, Preset],
    *,
    retry_failed: bool = False,
) -> dict[str, Any]:
    run_id = db.start_run(conn, campaign.id, "crawl")
    try:
        stats = asyncio.run(
            crawler.crawl_campaign_async(conn, cache_conn, campaign, settings, presets, retry_failed=retry_failed)
        )
        db.finish_run(conn, run_id, status="completed", stats=stats)
        return stats
    except Exception as exc:
        db.finish_run(conn, run_id, status="failed", error=str(exc))
        raise


def run_enrich(
    conn: Any,
    cache_conn: Any,
    campaign: Campaign,
    settings: Settings,
    presets: dict[str, Preset],
    *,
    limit: int = 100,
    max_calls: int | None = None,
    offline: bool = False,
) -> dict[str, Any]:
    run_id = db.start_run(conn, campaign.id, "enrich" + (":offline" if offline else ""))
    try:
        stats = asyncio.run(
            enrich.enrich_campaign_async(
                conn, cache_conn, campaign, settings, presets,
                limit=limit, max_calls=max_calls, offline=offline,
            )
        )
        db.finish_run(conn, run_id, status="completed", stats=stats)
        return stats
    except Exception as exc:
        db.finish_run(conn, run_id, status="failed", error=str(exc))
        raise
