"""Central configuration: test lead data, runtime settings, and shared constants.

Nothing in this module identifies a specific dealership. All site knowledge
is discovered at runtime.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class LeadData:
    """Test contact details supplied by the assessment.

    (Deliberately not named ``Test*`` so pytest does not try to collect it.)
    """

    first_name: str = "Test"
    last_name: str = "Lead"
    phone: str = "847-654-3210"
    email: str = "test@gmail.com"
    # Used only when a comments/message field is *required* by the form.
    message: str = "Test inquiry regarding this vehicle."

    @property
    def full_name(self) -> str:
        return f"{self.first_name} {self.last_name}"

    @property
    def phone_digits(self) -> str:
        return re.sub(r"\D", "", self.phone)


DEFAULT_LEAD = LeadData()


class Status:
    """Final outcome values written to every report."""

    CONFIRMED = "CONFIRMED"
    UNCONFIRMED = "UNCONFIRMED"
    BLOCKED = "BLOCKED"
    FAILED = "FAILED"

    ALL = (CONFIRMED, UNCONFIRMED, BLOCKED, FAILED)


# Process exit codes returned by main.py (2 is reserved for argparse usage errors).
EXIT_CODES: dict[str, int] = {
    Status.CONFIRMED: 0,
    Status.UNCONFIRMED: 1,
    Status.BLOCKED: 3,
    Status.FAILED: 4,
}
EXIT_INVALID_INPUT = 2


@dataclass
class Settings:
    """Runtime behaviour, populated from the command line."""

    # Visible browser by default: during live testing, bot protection (Akamai,
    # Cloudflare) blocked headless Chrome on most dealer homepages. See README.
    headless: bool = False
    timeout_ms: int = 30_000
    output_dir: Path = field(default_factory=lambda: Path("results"))
    browser_path: str | None = field(default_factory=lambda: os.environ.get("DEALER_BROWSER_PATH"))
    debug_artifacts: bool = False
    dry_run: bool = False

    # Navigation retries apply to page loads only, never to form submissions.
    nav_retries: int = 2
    # Seconds to watch for evidence after the single submit click.
    confirmation_wait_s: float = 20.0
    # Seconds to wait for JS-rendered inventory / forms to appear.
    render_wait_s: float = 12.0

    max_inventory_candidates: int = 6
    max_vehicle_candidates: int = 5
    max_cta_clicks: int = 4

    viewport_width: int = 1366
    viewport_height: int = 900

    @property
    def debug_dir(self) -> Path:
        return self.output_dir / "debug"


# Hosts whose requests are never treated as the dealership's lead endpoint.
ANALYTICS_HOST_FRAGMENTS: tuple[str, ...] = (
    "google-analytics.com",
    "googletagmanager.com",
    "analytics.google.com",
    "doubleclick.net",
    "facebook.com",
    "facebook.net",
    "bing.com",
    "hotjar",
    "clarity.ms",
    "segment.io",
    "newrelic",
    "nr-data.net",
    "sentry.io",
    "adobedtm",
    "omtrdc.net",
    "demdex.net",
    "tiktok",
    "pinterest",
    "linkedin",
    "criteo",
    "quantserve",
)
