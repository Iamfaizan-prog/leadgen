from __future__ import annotations

import importlib.util
import logging
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .models import Settings

log = logging.getLogger(__name__)


def is_available() -> bool:
    return importlib.util.find_spec("playwright") is not None


def launch_chromium(pw: Any, *, headless: bool = True) -> Any:
    """Launch Playwright Chromium, falling back to cached ms-playwright builds or system Chrome/Chromium."""
    args = ["--disable-blink-features=AutomationControlled"]
    try:
        return pw.chromium.launch(headless=headless, args=args)
    except Exception as primary_exc:
        cache_root = Path.home() / ".cache" / "ms-playwright"
        if cache_root.exists():
            patterns = (
                "chromium_headless_shell-*/chrome-headless-shell-*/chrome-headless-shell",
                "chromium-*/chrome-linux*/chrome",
                "chromium-*/chrome-win/chrome.exe",
            )
            for pat in patterns:
                for candidate in sorted(cache_root.glob(pat), reverse=True):
                    if candidate.is_file():
                        try:
                            return pw.chromium.launch(headless=headless, executable_path=str(candidate), args=args)
                        except Exception:
                            continue

