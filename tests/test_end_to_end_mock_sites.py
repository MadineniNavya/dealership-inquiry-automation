"""End-to-end: run the real CLI workflow in Chromium against local mock dealerships.

These are NOT live dealership results. Each mock site models a structure seen
on real dealer platforms (see tests/fixtures/sites/*/site.json). Skipped
automatically if no Chromium/Chrome can be launched.
"""

import pytest

from config import Settings, Status
from main import run_inquiry
from mock_server import MockSite, all_site_names


def _browser_available() -> bool:
    try:
        from browser import BrowserSession

        with BrowserSession(Settings(timeout_ms=5000, headless=True)):
            return True
    except Exception:
        return False


pytestmark = [pytest.mark.e2e, pytest.mark.skipif(not _browser_available(), reason="no Chromium available")]


@pytest.mark.parametrize("name", all_site_names())
def test_mock_site(name, tmp_path):
    site = MockSite(name).start()
    try:
        settings = Settings(headless=True, output_dir=tmp_path, timeout_ms=15_000, confirmation_wait_s=8, render_wait_s=6)
        report = run_inquiry(site.url, settings)
        expected = site.config["expected_status"]
        assert report.status == expected, report.to_dict()
        # Never more than one lead per run; none when blocked or not submitted.
        assert len(site.lead_posts) == (1 if report.submission_attempted else 0)
        if report.status == Status.CONFIRMED:
            assert report.confirmation_evidence
            post = site.lead_posts[0]
            flat = " ".join(str(v) for v in post.values()).lower()
            assert "test@gmail.com" in flat
            # Marketing opt-ins must never be accepted.
            assert not any(k in post and post[k] not in (False, "", None) for k in ("optin", "promo"))
        if "expected_zip" in site.config:
            assert report.dealer_zip == site.config["expected_zip"]
            assert site.lead_posts[0].get("zip") == site.config["expected_zip"]
    finally:
        site.stop()
