from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

from .models import Campaign, Preset, Settings

BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_DIR = BASE_DIR / "config"
DATA_DIR = BASE_DIR / "data"
EXPORT_DIR = BASE_DIR / "exports"
LEADS_DB_PATH = DATA_DIR / "leads.db"
CACHE_DB_PATH = DATA_DIR / "cache.db"
LOG_PATH = DATA_DIR / "leadgen.log"

PLACEHOLDER_UA_MARKERS = ("SET-YOUR-CONTACT-EMAIL", "set-your-contact-email", "your-email@example.com")

load_dotenv(BASE_DIR / ".env")


def ensure_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    EXPORT_DIR.mkdir(parents=True, exist_ok=True)


def _read_yaml(path: Path) -> dict[str, Any]:
    with Path(path).open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{path} must contain a YAML mapping")
    return data


