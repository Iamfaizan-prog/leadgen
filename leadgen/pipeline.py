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
