"""Structured JSON reports and a readable terminal summary."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from config import Status

log = logging.getLogger(__name__)


@dataclass
class RunReport:
    homepage_url: str
    timestamp: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds"))
    inventory_url: str | None = None
    vehicle_url: str | None = None
    vehicle: dict = field(default_factory=dict)
    form_found: bool = False
    form_location: str | None = None
    fields_filled: list[str] = field(default_factory=list)
    required_fields_completed: bool = False
    unresolved_required_fields: list[str] = field(default_factory=list)
    dealer_zip: str | None = None
    submission_attempted: bool = False
    status: str = Status.FAILED
    confirmation_evidence: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    blocker: str | None = None
    notes: list[str] = field(default_factory=list)
    stage_reached: str = "start"
    duration_seconds: float = 0.0
    dry_run: bool = False
    debug_artifacts: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def report_filename(report: RunReport) -> str:
    host = urlsplit(report.homepage_url).hostname or "unknown"
    host = re.sub(r"[^a-z0-9.-]+", "_", host.lower())
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return f"{host}_{stamp}.json"


def save_report(report: RunReport, output_dir: Path) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    path = output_dir / report_filename(report)
    path.write_text(json.dumps(report.to_dict(), indent=2), encoding="utf-8")
    log.info("Report saved to %s", path)
    return path


def format_summary(report: RunReport) -> str:
    """Human-readable block for the terminal."""
    v = report.vehicle or {}
    vehicle_desc = " ".join(str(x) for x in (v.get("year"), v.get("make"), v.get("model")) if x) or v.get("title") or "-"
    lines = [
        "=" * 70,
        f" RESULT: {report.status}",
        "=" * 70,
        f" Homepage        : {report.homepage_url}",
        f" Inventory page  : {report.inventory_url or '-'}",
        f" Vehicle page    : {report.vehicle_url or '-'}",
        f" Vehicle         : {vehicle_desc}" + (f"  VIN {v['vin']}" if v.get("vin") else ""),
        f" Form found      : {'yes' if report.form_found else 'no'}" + (f" ({report.form_location})" if report.form_location else ""),
        f" Fields filled   : {', '.join(report.fields_filled) or '-'}",
        f" Required done   : {'yes' if report.required_fields_completed else 'no'}",
        f" Submitted       : {'yes' if report.submission_attempted else 'no'}" + ("  (dry run)" if report.dry_run else ""),
        f" Duration        : {report.duration_seconds:.1f}s",
    ]
    if report.confirmation_evidence:
        lines.append(" Evidence        :")
        lines += [f"   - {e}" for e in report.confirmation_evidence]
    if report.blocker:
        lines.append(f" Blocker         : {report.blocker}")
    if report.unresolved_required_fields:
        lines.append(f" Unresolved      : {', '.join(report.unresolved_required_fields)}")
    if report.errors:
        lines.append(" Errors          :")
        lines += [f"   - {e}" for e in report.errors]
    if report.notes:
        lines.append(" Notes           :")
        lines += [f"   - {n}" for n in report.notes]
    lines.append("=" * 70)
    return "\n".join(lines)


# --------------------------------------------------------------------------- duplicate-lead ledger
LEDGER_NAME = "submitted_dealers.json"


def _ledger_path(output_dir: Path) -> Path:
    return output_dir / LEDGER_NAME


def _site_key(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def previous_submission(output_dir: Path, homepage_url: str) -> dict | None:
    """Return the ledger entry if a test lead was already submitted to this dealership."""
    path = _ledger_path(output_dir)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data.get(_site_key(homepage_url))


def record_submission(output_dir: Path, report: RunReport) -> None:
    """Remember that a lead was sent, so later runs do not send a duplicate."""
    if not report.submission_attempted:
        return
    path = _ledger_path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (OSError, json.JSONDecodeError):
        data = {}
    data[_site_key(report.homepage_url)] = {
        "timestamp": report.timestamp,
        "status": report.status,
        "vehicle_url": report.vehicle_url,
    }
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
