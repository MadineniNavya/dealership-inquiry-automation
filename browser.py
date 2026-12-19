"""Playwright lifecycle, resilient navigation, and debug snapshots."""

from __future__ import annotations

import logging
import re
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType

from playwright.sync_api import (
    Browser,
    BrowserContext,
    Error as PlaywrightError,
    Frame,
    Page,
    Playwright,
    TimeoutError as PlaywrightTimeoutError,
    sync_playwright,
)

from config import Settings

log = logging.getLogger(__name__)

# Network errors worth one more try. DNS failures and refusals are permanent.
TRANSIENT_ERROR_MARKERS = (
    "ERR_CONNECTION_RESET",
    "ERR_CONNECTION_CLOSED",
    "ERR_TIMED_OUT",
    "ERR_NETWORK_CHANGED",
    "ERR_EMPTY_RESPONSE",
    "ERR_HTTP2_PROTOCOL_ERROR",
    "ERR_SOCKET_NOT_CONNECTED",
    "Timeout",
)

# Close buttons on promo/chat popups. We never click "accept" on consent banners.
_DISMISS_SELECTORS = (
    "button[aria-label*='close' i]",
    "[role='dialog'] button[aria-label*='dismiss' i]",
    "button:has-text('No thanks')",
    "button:has-text('No, thanks')",
    "button:has-text('Reject all')",
    "button:has-text('Decline')",
    "button:has-text('Deny')",
    "[class*=modal] button[aria-label*='close' i]",
    "[class*=modal] [class*=close]",
)


@dataclass
class NavResult:
    ok: bool
    url: str
    status: int | None = None
    error: str | None = None
    attempts: int = 1


def _is_transient(message: str) -> bool:
    return any(marker in message for marker in TRANSIENT_ERROR_MARKERS)


class BrowserSession:
    """Owns the Playwright, Browser, Context, and primary Page objects.

    Use as a context manager so cleanup happens even on errors::

        with BrowserSession(settings) as session:
            session.goto(session.page, url)
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._pw: Playwright | None = None
        self.browser: Browser | None = None
        self.context: BrowserContext | None = None
        self.page: Page | None = None
        self._snap_counter = 0
        self.run_id = time.strftime("%Y%m%d-%H%M%S")

    # ------------------------------------------------------------------ lifecycle
    def __enter__(self) -> "BrowserSession":
        self.start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def start(self) -> None:
        self._pw = sync_playwright().start()
        self.browser = self._launch()
        self.context = self.browser.new_context(
            viewport={"width": self.settings.viewport_width, "height": self.settings.viewport_height},
            locale="en-US",
        )
        self.context.set_default_timeout(self.settings.timeout_ms)
        self.context.set_default_navigation_timeout(self.settings.timeout_ms)
        self.page = self.context.new_page()

    def _launch(self) -> Browser:
        """Launch Chromium. Falls back to an installed Chrome if Playwright's
        bundled browser has not been downloaded (``playwright install chromium``)."""
        assert self._pw is not None
        headless = self.settings.headless
        attempts: list[tuple[str, dict]] = []
        if self.settings.browser_path:
            attempts.append(("explicit path", {"executable_path": self.settings.browser_path}))
        attempts.append(("bundled chromium", {}))
        attempts.append(("chrome channel", {"channel": "chrome"}))
        for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"):
            found = shutil.which(name)
            if found:
                attempts.append((found, {"executable_path": found}))
        last_error: Exception | None = None
        for label, kwargs in attempts:
            try:
                browser = self._pw.chromium.launch(headless=headless, **kwargs)
                log.info("Launched browser via %s (headless=%s)", label, headless)
                return browser
            except PlaywrightError as exc:
                last_error = exc
                log.debug("Browser launch via %s failed: %s", label, str(exc).splitlines()[0])
        raise RuntimeError(
            "Could not launch Chromium. Run `python -m playwright install chromium` "
            "or pass --browser-path."
        ) from last_error

    def close(self) -> None:
        for closer in (
            lambda: self.context and self.context.close(),
            lambda: self.browser and self.browser.close(),
            lambda: self._pw and self._pw.stop(),
        ):
            try:
                closer()
            except Exception as exc:  # cleanup must never raise
                log.debug("Cleanup error ignored: %s", exc)
        self.context = self.browser = self.page = None
        self._pw = None

    # ------------------------------------------------------------------ navigation
    def goto(self, page: Page, url: str, settle: bool = True) -> NavResult:
        """Navigate with bounded retries for transient network failures.

        This is only used for GET page loads. Form submissions never go through
        this method and are never retried.
        """
        attempts = self.settings.nav_retries + 1
        last_error = ""
        for attempt in range(1, attempts + 1):
            try:
                response = page.goto(url, wait_until="domcontentloaded", timeout=self.settings.timeout_ms)
                if settle:
                    self.settle(page)
                status = response.status if response else None
                return NavResult(ok=True, url=page.url, status=status, attempts=attempt)
            except (PlaywrightTimeoutError, PlaywrightError) as exc:
                last_error = str(exc).splitlines()[0]
                if attempt < attempts and _is_transient(last_error):
                    log.warning("Transient navigation error (attempt %d/%d) for %s: %s", attempt, attempts, url, last_error)
                    time.sleep(1.5 * attempt)
                    continue
                break
        log.error("Navigation failed for %s: %s", url, last_error)
        return NavResult(ok=False, url=url, error=last_error, attempts=attempt)

    def settle(self, page: Page, max_ms: int = 8000) -> None:
        """Best-effort wait for late network activity to quiet down."""
        try:
            page.wait_for_load_state("networkidle", timeout=max_ms)
        except PlaywrightError:
            pass

    @staticmethod
    def scroll_through(page: Page, steps: int = 4) -> None:
        """Scroll to trigger lazy-loaded inventory cards, then return to top."""
        try:
            for i in range(1, steps + 1):
                page.evaluate("(f) => window.scrollTo(0, document.body.scrollHeight * f)", i / steps)
                page.wait_for_timeout(350)
            page.evaluate("() => window.scrollTo(0, 0)")
        except PlaywrightError:
            pass

    def dismiss_overlays(self, page: Page) -> int:
        """Close promotional popups using their own close controls. Returns clicks made."""
        clicked = 0
        try:
            page.keyboard.press("Escape")
        except PlaywrightError:
            pass
        for selector in _DISMISS_SELECTORS:
            try:
                loc = page.locator(selector)
                for i in range(min(loc.count(), 3)):
                    item = loc.nth(i)
                    if item.is_visible():
                        item.click(timeout=2000)
                        clicked += 1
            except PlaywrightError:
                continue
        return clicked

    # ------------------------------------------------------------------ page content
    @staticmethod
    def safe_content(page: Page | Frame) -> str:
        try:
            return page.content()
        except PlaywrightError:
            return ""

    @staticmethod
    def visible_text(target: Page | Frame) -> str:
        try:
            return target.evaluate("() => document.body ? document.body.innerText : ''") or ""
        except PlaywrightError:
            return ""

    def all_visible_text(self) -> str:
        """Visible text across every page and frame in the context."""
        chunks: list[str] = []
        if not self.context:
            return ""
        for pg in self.context.pages:
            for frame in pg.frames:
                chunks.append(self.visible_text(frame))
        return "\n".join(chunks)

    # ------------------------------------------------------------------ debugging
    def snapshot(self, page: Page, label: str) -> list[str]:
        """Save a screenshot and HTML dump when --debug is enabled."""
        if not self.settings.debug_artifacts:
            return []
        self._snap_counter += 1
        out_dir: Path = self.settings.debug_dir / self.run_id
        out_dir.mkdir(parents=True, exist_ok=True)
        stem = f"{self._snap_counter:02d}_{re.sub(r'[^a-z0-9]+', '_', label.lower()).strip('_')}"
        saved: list[str] = []
        try:
            png = out_dir / f"{stem}.png"
            page.screenshot(path=str(png), full_page=True, timeout=15_000)
            saved.append(str(png))
        except PlaywrightError as exc:
            log.debug("Screenshot failed: %s", exc)
        try:
            html = out_dir / f"{stem}.html"
            html.write_text(self.safe_content(page), encoding="utf-8")
            saved.append(str(html))
        except OSError as exc:
            log.debug("HTML dump failed: %s", exc)
        return saved
