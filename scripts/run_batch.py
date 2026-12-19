"""Run main.py's workflow over a list of dealership homepages, one submission each.

    python scripts/run_batch.py dealers.txt [--headless] [--dry-run] [--output results/]

dealers.txt: one homepage URL per line; blank lines and lines starting with # are ignored.
Writes every per-site JSON report plus results/batch_summary_<timestamp>.md, a table
you can paste into the README's live-results section. Dealerships already in the
submission ledger are skipped (no duplicate leads).
"""
import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from config import Settings  # noqa: E402
from main import configure_logging, run_inquiry  # noqa: E402
from result_reporter import format_summary, previous_submission, record_submission, save_report  # noqa: E402
from url_utils import InvalidURLError, validate_homepage_url  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("url_file")
    ap.add_argument("--headless", action="store_true", help="no visible window (often blocked)")
    ap.add_argument("--headed", action="store_true", help="default; kept for compatibility")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--output", default="results")
    ap.add_argument("--timeout", type=int, default=30_000)
    args = ap.parse_args()
    configure_logging(False)

    out = Path(args.output)
    urls = [ln.strip() for ln in Path(args.url_file).read_text().splitlines() if ln.strip() and not ln.startswith("#")]
    rows = []
    for raw in urls:
        try:
            url = validate_homepage_url(raw)
        except InvalidURLError as exc:
            rows.append((raw, "-", "-", "-", "-", "-", "INVALID URL", str(exc)))
            continue
        prior = previous_submission(out, url)
        if prior and not args.dry_run:
            rows.append((url, "-", prior.get("vehicle_url") or "-", "-", "yes (earlier run)", prior["status"], "SKIPPED", "already submitted; no duplicate sent"))
            continue
        settings = Settings(headless=args.headless, output_dir=out, dry_run=args.dry_run, timeout_ms=args.timeout)
        report = run_inquiry(url, settings)
        record_submission(out, report)
        save_report(report, out)
        print(format_summary(report))
        detail = report.blocker or "; ".join(report.errors[:1]) or "; ".join(report.confirmation_evidence[:1]) or "-"
        rows.append((url, report.inventory_url or "-", report.vehicle_url or "-", "yes" if report.form_found else "no",
                     "yes" if report.submission_attempted else "no", report.status, "", detail.replace("|", "/")[:160]))
        time.sleep(2)

    stamp = time.strftime("%Y%m%d-%H%M%S")
    lines = [f"# Batch run {stamp}{' (dry run)' if args.dry_run else ''}", "",
             "| Homepage | Inventory URL found | Vehicle URL selected | Form found | Submitted | Result | Note | Evidence / blocker |",
             "|---|---|---|---|---|---|---|---|"]
    lines += ["| " + " | ".join(r) + " |" for r in rows]
    confirmed = sum(1 for r in rows if r[5] == "CONFIRMED" and r[6] == "")
    lines += ["", f"Confirmed this batch: {confirmed} of {len(rows)}"]
    summary = out / f"batch_summary_{stamp}.md"
    summary.write_text("\n".join(lines) + "\n")
    print("\n".join(lines))
    print(f"\nSummary written to {summary}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
