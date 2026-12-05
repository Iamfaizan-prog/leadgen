from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import uvicorn

from . import config, db, enrich, outreach, pipeline


def _resolve_campaign(conn, target: str):
    p = Path(target)
    if p.exists():
        return config.load_campaign(p)
    cand = config.CONFIG_DIR / f"campaign_{target}.yaml"
    if cand.exists():
        return config.load_campaign(cand)
    saved = db.get_campaign(conn, target)
    if saved:
        from .models import Campaign
        return Campaign(**saved)
    raise FileNotFoundError(f"Campaign '{target}' not found in config/ or DB")


