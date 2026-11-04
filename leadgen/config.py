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


def load_settings(path: Path | str | None = None) -> Settings:
    target = Path(path) if path else CONFIG_DIR / "settings.yaml"
    if not target.exists():
        return Settings()
    return Settings(**_read_yaml(target))


def save_settings(settings: Settings, path: Path | str | None = None) -> None:
    target = Path(path) if path else CONFIG_DIR / "settings.yaml"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        yaml.safe_dump(settings.model_dump(mode="json"), sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )


def load_presets(path: Path | str | None = None) -> dict[str, Preset]:
    target = Path(path) if path else CONFIG_DIR / "presets.yaml"
    if not target.exists():
        return {}
    data = _read_yaml(target)
    return {k: Preset(**(v or {})) for k, v in data.items()}


def load_campaign(path: Path | str) -> Campaign:
    return Campaign(**_read_yaml(Path(path)))


def save_campaign(campaign: Campaign, path: Path | str | None = None) -> Path:
    target = Path(path) if path else CONFIG_DIR / f"campaign_{campaign.id}.yaml"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        yaml.safe_dump(campaign.model_dump(mode="json"), sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    return target


def campaign_files(config_dir: Path | None = None) -> list[Path]:
    folder = config_dir or CONFIG_DIR
    if not folder.exists():
        return []
    files = sorted(folder.glob("campaign*.yaml"))
    return sorted(files, key=lambda p: (p.name != "campaign_example.yaml", p.name))


def api_key(name: str) -> str:
    return os.getenv(name, "").strip()


def user_agent_is_placeholder(user_agent: str) -> bool:
    lowered = (user_agent or "").lower()
    return any(marker.lower() in lowered for marker in PLACEHOLDER_UA_MARKERS)


def effective_target_signals(campaign: Campaign, presets: dict[str, Preset]) -> list[str]:
    if campaign.target_signals:
        return campaign.target_signals
    preset = presets.get(campaign.niche)
    return list(preset.default_signals) if preset else []


def setup_logging(level: int = logging.INFO) -> None:
    ensure_dirs()
    root = logging.getLogger("leadgen")
    if getattr(root, "_configured", False):
        return
    root.setLevel(level)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    fh = logging.FileHandler(LOG_PATH, encoding="utf-8")
    fh.setFormatter(fmt)
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    root.addHandler(fh)
    root.addHandler(sh)
    root._configured = True  # type: ignore[attr-defined]
