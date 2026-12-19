"""Run the real workflow against every local mock dealership site and print a table.

    python scripts/run_mock_sites.py [site ...]
"""
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from config import Settings  # noqa: E402
from main import configure_logging, run_inquiry  # noqa: E402
from mock_server import MockSite, all_site_names  # noqa: E402
from result_reporter import format_summary  # noqa: E402


def main() -> int:
    configure_logging("-v" in sys.argv)
    names = [a for a in sys.argv[1:] if not a.startswith("-")] or all_site_names()
    rows = []
    for name in names:
        site = MockSite(name).start()
        try:
            settings = Settings(headless=True, output_dir=ROOT / "results" / "mock", timeout_ms=15_000, confirmation_wait_s=8,
                                render_wait_s=6, debug_artifacts="--debug" in sys.argv)
            report = run_inquiry(site.url, settings)
            print(format_summary(report))
            expected = site.config.get("expected_status")
            rows.append((name, expected, report.status, len(site.lead_posts), report.duration_seconds))
            if site.lead_posts:
                logging.info("POST bodies received by %s: %s", name, site.lead_posts)
        finally:
            site.stop()
    print(f"\n{'site':10s} {'expected':12s} {'actual':12s} {'POSTs':5s} {'secs':>6s}")
    for name, exp, act, posts, secs in rows:
        flag = "" if exp == act else "  <-- MISMATCH"
        print(f"{name:10s} {exp or '-':12s} {act:12s} {posts:<5d} {secs:6.1f}{flag}")
    return 0 if all(r[1] == r[2] for r in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
