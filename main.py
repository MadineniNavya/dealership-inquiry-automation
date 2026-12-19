"""Dealership new-vehicle inquiry automation (deterministic, no runtime LLM).

Usage:
    python main.py https://dealership-homepage.com [--headless] [--timeout 30000] [--output results/]
"""

from __future__ import annotations

import argparse
import logging
import sys
import time
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError

import blockers
from browser import BrowserSession
from config import DEFAULT_LEAD, EXIT_CODES, EXIT_INVALID_INPUT, LeadData, Settings, Status
from confirmation import ConfirmationWatcher
from form_handler import click_submit_once, execute_fill, form_zip_requirement, locate_lead_form, plan_form_fill
from inventory_finder import find_inventory_page
from result_reporter import RunReport, format_summary, previous_submission, record_submission, save_report
from url_utils import InvalidURLError, validate_homepage_url
from vehicle_finder import select_vehicle
from zip_finder import discover_dealer_zip

log = logging.getLogger("dealer")


class StopRun(Exception):
    """Ends the workflow early with a final status already set on the report."""


def _stop(report: RunReport, status: str, message: str, blocker: str | None = None) -> None:
    report.status = status
    if blocker:
        report.blocker = blocker
    if message:
        report.errors.append(message)
    raise StopRun(message)


def _check_blocker(session: BrowserSession, page, report: RunReport, where: str, status: int | None = None) -> None:
    found = blockers.check_page(session, page, status)
    if found:
        report.debug_artifacts += session.snapshot(page, f"blocked_{where}")
        _stop(report, Status.BLOCKED, f"Stopped at {where}: {found}", blocker=f"{found} on {page.url}")


def run_inquiry(homepage_url: str, settings: Settings, lead: LeadData = DEFAULT_LEAD) -> RunReport:
    """Run the full discovery -> inquiry -> verification workflow for one site."""
    started = time.monotonic()
    report = RunReport(homepage_url=homepage_url, dry_run=settings.dry_run)
    try:
        with BrowserSession(settings) as session:
            page = session.page
            _workflow(session, page, report, lead)
    except StopRun:
        pass
    except PlaywrightError as exc:
        report.status = Status.FAILED
        report.errors.append(f"Browser error at stage '{report.stage_reached}': {str(exc).splitlines()[0]}")
    except RuntimeError as exc:
        report.status = Status.FAILED
        report.errors.append(str(exc))
    except KeyboardInterrupt:
        report.status = Status.FAILED
        report.errors.append("Interrupted by user")
    report.duration_seconds = round(time.monotonic() - started, 2)
    return report


def _workflow(session: BrowserSession, page, report: RunReport, lead: LeadData) -> None:
    settings = session.settings

    # 1. Homepage -------------------------------------------------------------
    report.stage_reached = "homepage"
    nav = session.goto(page, report.homepage_url)
    if not nav.ok:
        _stop(report, Status.FAILED, f"Homepage failed to load: {nav.error}")
    _check_blocker(session, page, report, "homepage", nav.status)
    if nav.status and nav.status >= 400:
        _stop(report, Status.FAILED, f"Homepage returned HTTP {nav.status}")
    homepage_url = page.url
    homepage_html = session.safe_content(page)
    report.debug_artifacts += session.snapshot(page, "homepage")

    # 2. Inventory --------------------------------------------------------------
    report.stage_reached = "inventory"
    inv = find_inventory_page(session, page, homepage_url, homepage_html)
    if not inv.url:
        _check_blocker(session, page, report, "inventory")
        _stop(report, Status.FAILED, inv.error or "Inventory page not found")
    report.inventory_url = inv.url
    report.notes.append("inventory evidence: " + "; ".join(inv.evidence))
    report.debug_artifacts += session.snapshot(page, "inventory")

    # 3. Vehicle ---------------------------------------------------------------
    report.stage_reached = "vehicle"
    veh = select_vehicle(session, page, inv.url)
    if not veh.url:
        _check_blocker(session, page, report, "vehicle selection")
        _stop(report, Status.FAILED, veh.error or "No vehicle details page found")
    report.vehicle_url = veh.url
    report.vehicle = veh.info
    report.notes.append("vehicle evidence: " + "; ".join(veh.evidence))
    _check_blocker(session, page, report, "vehicle page")
    vdp_html = session.safe_content(page)
    report.debug_artifacts += session.snapshot(page, "vehicle")

    # 4. Inquiry form -----------------------------------------------------------
    report.stage_reached = "form discovery"
    session.dismiss_overlays(page)
    location, form_page, steps = locate_lead_form(session, page, veh.url)
    report.notes += [f"form search: {s}" for s in steps]
    if location is None:
        _check_blocker(session, form_page, report, "form discovery")
        report.debug_artifacts += session.snapshot(form_page, "form_not_found")
        _stop(report, Status.FAILED, "No vehicle inquiry form could be confidently identified")
    report.form_found = True
    report.form_location = location.where
    report.notes.append(f"form score {location.score.score:.0f}: {', '.join(location.score.reasons)}")
    if not location.form.submit_buttons:
        report.notes.append(f"diagnostic: no submit button tied to form; form ancestry: {location.form.ancestry}")
        report.notes.append(f"diagnostic: visible submit-like buttons on page: {location.form.nearby_buttons}")

    widget = blockers.detect_challenge_widget(location.form.captcha_frames) or (
        f"visible CAPTCHA widget ({location.form.captcha_widgets[0]})" if location.form.captcha_widgets else None
    )
    if widget:
        report.debug_artifacts += session.snapshot(form_page, "captcha_on_form")
        _stop(report, Status.BLOCKED, "Form requires solving a CAPTCHA; not attempted", blocker=f"{widget} on inquiry form")

    # 5. ZIP (only if the form has a ZIP field) ----------------------------------
    has_zip, zip_required = form_zip_requirement(location.form, location.score.kinds)
    zip_code = None
    if has_zip:
        report.stage_reached = "zip discovery"
        zip_code, why = discover_dealer_zip(session, [("vehicle page", vdp_html), ("homepage", homepage_html)], homepage_url)
        report.dealer_zip = zip_code
        report.notes.append(f"ZIP {'required' if zip_required else 'optional'}: {why}")

    # 6. Fill ----------------------------------------------------------------------
    report.stage_reached = "form fill"
    plan = plan_form_fill(location.form, lead, zip_code, location.score.kinds)
    report.notes += [f"skipped: {s}" for s in plan.skipped]
    report.notes += [f"accepted REQUIRED consent (form cannot be submitted without it): {a}" for a in plan.accepted_required]
    if not plan.complete:
        report.unresolved_required_fields = plan.unresolved_required
        _stop(report, Status.FAILED, "Form has required fields that cannot be completed confidently; not submitted")
    fill = execute_fill(location, plan)
    report.fields_filled = fill.filled
    if fill.failures:
        report.errors += [f"fill: {f}" for f in fill.failures]
        _stop(report, Status.FAILED, "Some required inputs could not be filled; not submitted")
    report.required_fields_completed = True
    report.debug_artifacts += session.snapshot(form_page, "form_filled")

    if settings.dry_run:
        report.status = Status.UNCONFIRMED
        report.notes.append("dry run: form filled but submission intentionally skipped")
        return

    # 7. Submit once and verify ------------------------------------------------------
    report.stage_reached = "submission"
    watcher = ConfirmationWatcher(session, form_page, location, lead)
    watcher.arm()
    clicked, how = click_submit_once(location)
    report.notes.append(f"submit: {how}")
    if not clicked:
        watcher.disarm()
        _stop(report, Status.FAILED, f"Could not click submit: {how}")
    report.submission_attempted = True

    report.stage_reached = "confirmation"
    outcome = watcher.observe(settings.confirmation_wait_s)
    watcher.disarm()
    report.status = outcome.status
    report.confirmation_evidence = outcome.evidence
    report.notes += outcome.notes
    if outcome.status == Status.BLOCKED:
        report.blocker = outcome.evidence[0] if outcome.evidence else "challenge after submit"
    report.debug_artifacts += session.snapshot(form_page, f"after_submit_{outcome.status.lower()}")
    report.stage_reached = "done"


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Discover a dealership's new inventory, pick a vehicle, and submit a test inquiry.")
    p.add_argument("url", help="Dealership homepage URL")
    p.add_argument("--headless", action="store_true",
                   help="Run without a visible window (many dealer sites block headless Chrome)")
    p.add_argument("--headed", action="store_true", help="Show the browser window (the default; kept for compatibility)")
    p.add_argument("--timeout", type=int, default=30_000, help="Navigation/action timeout in ms (default 30000)")
    p.add_argument("--output", default="results", help="Directory for JSON reports (default results/)")
    p.add_argument("--browser-path", default=None, help="Path to a Chromium/Chrome executable (optional)")
    p.add_argument("--confirm-wait", type=float, default=20.0, help="Seconds to watch for confirmation after submit")
    p.add_argument("--dry-run", action="store_true", help="Fill the form but do not submit")
    p.add_argument("--debug", action="store_true", help="Save screenshots/HTML snapshots under <output>/debug/")
    p.add_argument("--allow-repeat", action="store_true",
                   help="Submit even if this dealership already received a test lead from a previous run")
    p.add_argument("-v", "--verbose", action="store_true", help="Debug-level logging")
    return p


def configure_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)-18s %(message)s",
        datefmt="%H:%M:%S",
    )
    logging.getLogger("asyncio").setLevel(logging.WARNING)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    configure_logging(args.verbose)
    try:
        url = validate_homepage_url(args.url)
    except InvalidURLError as exc:
        print(f"Invalid URL: {exc}", file=sys.stderr)
        return EXIT_INVALID_INPUT
    if args.timeout < 1000:
        print("--timeout must be at least 1000 ms", file=sys.stderr)
        return EXIT_INVALID_INPUT

    settings = Settings(
        headless=args.headless,
        timeout_ms=args.timeout,
        output_dir=Path(args.output),
        debug_artifacts=args.debug,
        dry_run=args.dry_run,
        confirmation_wait_s=args.confirm_wait,
    )
    if args.browser_path:
        settings.browser_path = args.browser_path

    prior = previous_submission(settings.output_dir, url)
    if prior and not settings.dry_run and not args.allow_repeat:
        print(
            f"A test lead was already submitted to this dealership on {prior['timestamp']} "
            f"(status {prior['status']}). Refusing to send a duplicate. Use --dry-run, or --allow-repeat "
            "if a repeat submission is genuinely intended.",
            file=sys.stderr,
        )
        return EXIT_INVALID_INPUT

    report = run_inquiry(url, settings)
    record_submission(settings.output_dir, report)
    path = save_report(report, settings.output_dir)
    print(format_summary(report))
    print(f"Report: {path}")
    return EXIT_CODES.get(report.status, EXIT_CODES[Status.FAILED])


if __name__ == "__main__":
    sys.exit(main())
