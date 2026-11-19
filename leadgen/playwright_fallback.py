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

        for channel in ("chrome", "msedge"):
            try:
                return pw.chromium.launch(headless=headless, channel=channel, args=args)
            except Exception:
                continue

        for sys_path in (
            "/usr/bin/google-chrome",
            "/usr/bin/google-chrome-stable",
            "/usr/bin/chromium",
            "/usr/bin/chromium-browser",
            "/snap/bin/chromium",
            "/usr/bin/brave-browser",
        ):
            if Path(sys_path).exists():
                try:
                    return pw.chromium.launch(headless=headless, executable_path=sys_path, args=args)
                except Exception:
                    continue

        raise RuntimeError(
            "No Chrome/Chromium binary found. Run 'playwright install chromium' or install Google Chrome/Chromium. "
            f"({primary_exc})"
        ) from primary_exc


def health(launch: bool = False) -> dict[str, str]:
    if not is_available():
        return {"state": "package_missing", "detail": "Playwright not installed (optional)."}
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            if launch:
                browser = launch_chromium(pw, headless=True)
                browser.close()
        return {"state": "ready", "detail": "Playwright ready."}
    except Exception as exc:
        return {"state": "browser_missing", "detail": str(exc)}


def render_page_sync(url: str, user_agent: str, settings: Settings) -> dict[str, Any] | None:
    if not settings.crawl.playwright_enabled or not is_available():
        return None
    if urlparse(url).scheme not in {"http", "https"}:
        return None
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = launch_chromium(pw, headless=True)
        try:
            ctx = browser.new_context(user_agent=user_agent)
            page = ctx.new_page()
            started = time.perf_counter()
            page.goto(url, wait_until="domcontentloaded", timeout=int(settings.crawl.timeout_seconds * 1000))
            try:
                page.wait_for_load_state("networkidle", timeout=4000)
            except Exception:
                pass
            page.wait_for_timeout(800)
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            html = page.content()[: settings.crawl.max_body_bytes]
            return {
                "url": page.url,
                "html": html,
                "elapsed_ms": elapsed_ms,
                "size_bytes": len(html.encode("utf-8", "ignore")),
            }
        finally:
            browser.close()
