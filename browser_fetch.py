"""Optional headless-browser fetch, used only to pick up content (like the
customer-story pull quote) that's rendered client-side after page load and
is therefore invisible to a plain HTTP request.

This is intentionally isolated from page_model.py: it's a heavier, slower,
more failure-prone path (launches a real browser), so callers should treat
any failure here as non-fatal and fall back to the plain HTTP fetch.
"""

from __future__ import annotations

import subprocess
import sys
import threading

_install_lock = threading.Lock()
_installed = False


class BrowserFetchError(Exception):
    """Raised when the headless browser can't be used, for any reason."""


def _ensure_chromium_installed() -> None:
    global _installed
    if _installed:
        return
    with _install_lock:
        if _installed:
            return
        result = subprocess.run(
            [sys.executable, "-m", "playwright", "install", "chromium"],
            capture_output=True,
            text=True,
            timeout=300,
        )
        if result.returncode != 0:
            raise BrowserFetchError(f"playwright install chromium failed: {result.stderr[-500:]}")
        _installed = True


def fetch_rendered_html(
    url: str,
    wait_selector: str = "[data-cy='ParagraphQuote']",
    timeout_ms: int = 20000,
) -> str:
    """Render `url` in headless Chromium and return the fully hydrated HTML.

    Raises BrowserFetchError on any failure (missing dependency, install
    failure, navigation timeout, ...) so callers can fall back to a plain
    HTTP fetch instead of breaking the whole comparison.
    """
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise BrowserFetchError(f"Playwright isn't installed: {exc}") from exc

    _ensure_chromium_installed()

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                page = browser.new_page()
                page.goto(url, wait_until="networkidle", timeout=timeout_ms)
                try:
                    page.wait_for_function(
                        "sel => { const el = document.querySelector(sel); "
                        "return el && el.innerText.trim().length > 0; }",
                        arg=wait_selector,
                        timeout=timeout_ms,
                    )
                except Exception:
                    pass  # the quote may genuinely not be on this page; use whatever rendered
                html = page.content()
            finally:
                browser.close()
        return html
    except BrowserFetchError:
        raise
    except Exception as exc:
        raise BrowserFetchError(f"Headless browser fetch failed: {exc}") from exc
