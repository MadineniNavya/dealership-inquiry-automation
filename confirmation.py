"""Decide whether the dealership acknowledged the inquiry.

Evidence rules (deliberately strict):
  CONFIRMED   - new acknowledgement text appeared after the submit click, OR a
                request that carried our test email/phone got a 2xx response
                whose body explicitly reports success.
  FAILED      - visible validation/error text, a rejected associated request,
                or client-side validation stopped the submission.
  BLOCKED     - a CAPTCHA/bot challenge appeared.
  UNCONFIRMED - anything else, including: button clicked, form vanished,
                page navigated, HTTP 200 without an explicit success signal.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from urllib.parse import unquote_plus, urlsplit

from config import ANALYTICS_HOST_FRAGMENTS, DEFAULT_LEAD, LeadData, Status
from text_utils import normalize_lines

SUCCESS_PATTERNS: tuple[str, ...] = (
    r"thank(s| you)\b.{0,60}\b(inquir|enquir|request|submi|message|contact|interest|reaching out|lead)",
    r"\b(we('ve| have)|has been|was|been)\s+(successfully\s+)?(received|submitted|sent)\b",
    r"\b(your|the)\s+(inquiry|enquiry|request|message|information|info|form|submission|lead)\s+(has been|was|is)\s+(successfully\s+)?(sent|received|submitted|delivered)",
    r"\b(successfully|success(fully)?\s+)(submitted|sent|received)\b",
    r"\bsubmission (was )?successful\b|\bform submitted\b|\brequest sent\b|\bmessage sent\b",
    r"\b(we|someone|a (sales )?(representative|associate|consultant|specialist|team member))('ll| will)\s+(be\s+)?(in touch|contact|reach out|get back|respond|follow up)",
    r"\bwe('ll| will) (be in touch|get back to you|contact you|reach out)\b",
    r"^thank you[.!]?$|^thanks[.!]?$|^thank you,? test[.!]?",
)
ERROR_PATTERNS: tuple[str, ...] = (
    r"\b(error|problem|issue) (occurred|submitting|sending|processing)\b",
    r"\b(there was|we encountered|something went) (an? )?(error|problem|wrong)\b",
    r"\b(please|kindly) try again\b",
    r"\b(submission|request|form) (failed|could not be|was not)\b",
    r"\b(unable|failed) to (submit|send|process)\b",
    r"\b(is|are) (required|invalid)\b|\bplease (enter|provide|fill)\b.{0,40}\bvalid\b|\binvalid (email|phone|zip)\b",
    r"\bthis field is required\b|\brequired field\b",
)
JSON_SUCCESS_KEYS = ("success", "ok", "succeeded", "submitted", "received")
JSON_ID_KEYS = ("leadid", "lead_id", "submissionid", "submission_id", "inquiryid", "confirmationnumber", "confirmation_id")


def match_any(patterns: tuple[str, ...], line: str) -> bool:
    return any(re.search(p, line, re.I) for p in patterns)


def new_lines(before_text: str, after_text: str) -> list[str]:
    """Lines visible after submission that were not visible before."""
    before = set(normalize_lines(before_text))
    seen: set[str] = set()
    out = []
    for line in normalize_lines(after_text):
        if line not in before and line not in seen and len(line) <= 400:
            seen.add(line)
            out.append(line)
    return out


def find_success_lines(lines: list[str]) -> list[str]:
    return [line for line in lines if match_any(SUCCESS_PATTERNS, line) and not match_any(ERROR_PATTERNS, line)]


def find_error_lines(lines: list[str]) -> list[str]:
    return [line for line in lines if match_any(ERROR_PATTERNS, line)]


LEAD_ID_PARAM_RE = re.compile(
    r"(?:^|[?&])(?:di_)?(?:lead_?id|lead_?guid|leadguid|submission_?id|confirmation_?(?:id|number))=([^&#]+)", re.I)


def lead_id_from_url(url: str) -> str | None:
    """Server-issued lead/submission identifier in a URL's query string, if any."""
    query = urlsplit(url or "").query
    m = LEAD_ID_PARAM_RE.search(query)
    return m.group(0).lstrip("?&") if m and m.group(1).strip() not in ("", "0", "null", "undefined") else None


def is_analytics_url(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return any(frag in host for frag in ANALYTICS_HOST_FRAGMENTS)


def request_carries_lead(url: str, post_data: str | None, lead: LeadData = DEFAULT_LEAD) -> bool:
    """True if a request body/URL contains our test email or phone number."""
    if is_analytics_url(url):
        return False
    blob = unquote_plus(f"{url} {post_data or ''}").lower()
    digits_blob = re.sub(r"\D", "", blob)
    return lead.email.lower() in blob or lead.phone_digits in digits_blob


def evaluate_response_body(status: int, body: str | None) -> tuple[str, str]:
    """Classify an associated response as success/error/neutral with a reason."""
    if status >= 400:
        return "error", f"HTTP {status}"
    if not (200 <= status < 400):
        return "neutral", f"HTTP {status}"
    body = (body or "").strip()
    if not body:
        return "neutral", f"HTTP {status} with empty body"
    try:
        data = json.loads(body)
    except (json.JSONDecodeError, ValueError):
        data = None
    if isinstance(data, dict):
        flat = {str(k).lower(): v for k, v in data.items()}
        for key in JSON_SUCCESS_KEYS:
            if key in flat:
                if flat[key] is True or str(flat[key]).lower() in ("true", "1", "success", "ok"):
                    return "success", f"HTTP {status} JSON {key}={flat[key]!r}"
                if flat[key] is False or str(flat[key]).lower() in ("false", "0", "error", "fail", "failed"):
                    return "error", f"HTTP {status} JSON {key}={flat[key]!r}"
        status_val = str(flat.get("status", "")).lower()
        if status_val in ("success", "ok", "submitted", "received"):
            return "success", f"HTTP {status} JSON status={status_val!r}"
        if status_val in ("error", "fail", "failed"):
            return "error", f"HTTP {status} JSON status={status_val!r}"
        if flat.get("error") or flat.get("errors"):
            return "error", f"HTTP {status} JSON error field present"
        for key in JSON_ID_KEYS:
            if flat.get(key):
                return "success", f"HTTP {status} JSON {key}={flat[key]!r}"
        return "neutral", f"HTTP {status} JSON without explicit success flag"
    text = re.sub(r"<[^>]+>", " ", body)
    lines = normalize_lines(text)
    if find_success_lines(lines):
        return "success", f"HTTP {status} body says: {find_success_lines(lines)[0][:120]!r}"
    if find_error_lines(lines):
        return "error", f"HTTP {status} body says: {find_error_lines(lines)[0][:120]!r}"
    return "neutral", f"HTTP {status} without explicit success text"


@dataclass
class NetworkEvent:
    url: str
    method: str
    status: int | None = None
    body: str | None = None
    carries_lead: bool = False


@dataclass
class SubmissionObservation:
    """Everything observed after the single submit click."""

    before_text: str = ""
    after_text: str = ""
    dialogs: list[str] = field(default_factory=list)
    network: list[NetworkEvent] = field(default_factory=list)
    invalid_fields: list[str] = field(default_factory=list)
    blocker: str | None = None
    url_before: str = ""
    url_after: str = ""
    form_still_visible: bool | None = None


@dataclass
class Classification:
    status: str
    evidence: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def classify_outcome(obs: SubmissionObservation) -> Classification:
    """Apply the evidence rules to one observed submission."""
    added = new_lines(obs.before_text, obs.after_text)
    added += [f"dialog: {d.lower()}" for d in obs.dialogs]
    success_lines = find_success_lines(added) + [d for d in added if d.startswith("dialog:") and match_any(SUCCESS_PATTERNS, d)]
    success_lines = list(dict.fromkeys(success_lines))
    error_lines = find_error_lines(added)

    net_success, net_error, net_neutral = [], [], []
    for ev in obs.network:
        if not ev.carries_lead or ev.status is None:
            continue
        verdict, reason = evaluate_response_body(ev.status, ev.body)
        entry = f"{ev.method} {ev.url} -> {reason}"
        {"success": net_success, "error": net_error, "neutral": net_neutral}[verdict].append(entry)

    notes: list[str] = []
    if obs.url_after and obs.url_after != obs.url_before:
        notes.append(f"page navigated to {obs.url_after} (not counted as evidence by itself)")
    if obs.form_still_visible is False:
        notes.append("form no longer visible (not counted as evidence by itself)")
    notes += [f"associated request without explicit success: {n}" for n in net_neutral]

    # Live finding (Rodman Ford, Woburn Toyota): the site redirected to its thank-you page
    # with a server-issued lead id (di_lead_id=...), while an intermediate form POST
    # returned 404. The lead id is the dealer's own acknowledgement of a created lead.
    lead_id = None
    if obs.url_after and obs.url_after != obs.url_before:
        lead_id = lead_id_from_url(obs.url_after)

    if obs.blocker:
        return Classification(Status.BLOCKED, [f"challenge appeared after submit: {obs.blocker}"], notes)
    if lead_id:
        evidence = [f"redirected to {obs.url_after} carrying server-issued lead id ({lead_id})"]
        evidence += [f"acknowledgement text: {line!r}" for line in success_lines[:2]]
        if error_lines or net_error:
            notes.append("other signals ignored because the server issued a lead id: "
                         + "; ".join(error_lines[:1] + net_error[:1]))
        return Classification(Status.CONFIRMED, evidence, notes)
    if obs.invalid_fields and not success_lines and not net_success:
        return Classification(Status.FAILED, [f"client-side validation blocked submit: {f}" for f in obs.invalid_fields], notes)

    has_success = bool(success_lines or net_success)
    has_error = bool(error_lines or net_error)
    if has_success and not has_error:
        evidence = [f"acknowledgement text: {line!r}" for line in success_lines[:3]]
        evidence += [f"server acknowledgement: {e}" for e in net_success[:2]]
        return Classification(Status.CONFIRMED, evidence, notes)
    if has_error and not has_success:
        evidence = [f"error text: {line!r}" for line in error_lines[:3]] + [f"rejected request: {e}" for e in net_error[:2]]
        return Classification(Status.FAILED, evidence, notes)
    if has_success and has_error:
        notes.append("conflicting signals: both success and error indicators appeared")
        evidence = [f"success? {line!r}" for line in success_lines[:2]] + [f"error? {line!r}" for line in error_lines[:2]]
        evidence += net_success[:1] + net_error[:1]
        return Classification(Status.UNCONFIRMED, evidence, notes)
    if not any(ev.carries_lead for ev in obs.network):
        notes.append("no response to a request carrying the test lead was observed")
    return Classification(Status.UNCONFIRMED, [], notes)


# --------------------------------------------------------------------------- live observation
class ConfirmationWatcher:
    """Collects post-submit evidence from the browser without re-submitting.

    Usage: ``arm()`` before the single submit click, then ``observe()``.
    """

    def __init__(self, session, page, form_location=None, lead: LeadData = DEFAULT_LEAD) -> None:
        self.session = session
        self.page = page
        self.form_location = form_location
        self.lead = lead
        self.obs = SubmissionObservation()
        self._responses: list = []  # (NetworkEvent, Response)
        self._failed: list[NetworkEvent] = []
        self._sent: list[NetworkEvent] = []  # requests carrying the lead, recorded when sent
        self._armed_at = 0.0

    # Event handlers must not call back into Playwright synchronously.
    def _on_request(self, request) -> None:
        # Live finding (Acton Toyota): a submit whose request never got a response left
        # "no network request carrying the test lead was observed". Record at send time.
        try:
            post = request.post_data if request.method.upper() != "GET" else None
            if request_carries_lead(request.url, post, self.lead):
                self._sent.append(NetworkEvent(url=request.url, method=request.method.upper(), carries_lead=True))
        except Exception:
            return

    def _on_response(self, response) -> None:
        try:
            req = response.request
            if req.method.upper() not in ("POST", "PUT", "PATCH", "GET"):
                return
            post = req.post_data if req.method.upper() != "GET" else None
            if not request_carries_lead(req.url, post, self.lead):
                return
            ev = NetworkEvent(url=req.url, method=req.method.upper(), status=response.status, carries_lead=True)
            self._responses.append((ev, response))
        except Exception:
            return

    def _on_request_failed(self, request) -> None:
        try:
            post = request.post_data if request.method.upper() != "GET" else None
            if request_carries_lead(request.url, post, self.lead):
                self._failed.append(NetworkEvent(url=request.url, method=request.method.upper(), carries_lead=True))
        except Exception:
            return

    def _on_dialog(self, dialog) -> None:
        self.obs.dialogs.append(dialog.message)
        try:
            if dialog.type == "alert":
                dialog.accept()  # closing an informational alert
            else:
                dialog.dismiss()  # never agree to confirm()/prompt() boxes
        except Exception:
            pass

    def _on_page(self, new_page) -> None:
        new_page.on("dialog", self._on_dialog)

    def arm(self) -> None:
        ctx = self.session.context
        self.obs.before_text = self.session.all_visible_text()
        self.obs.url_before = self.page.url
        ctx.on("request", self._on_request)
        ctx.on("response", self._on_response)
        ctx.on("requestfailed", self._on_request_failed)
        ctx.on("page", self._on_page)
        for p in ctx.pages:
            p.on("dialog", self._on_dialog)
        import time

        self._armed_at = time.monotonic()

    def disarm(self) -> None:
        ctx = self.session.context
        for event, handler in (("request", self._on_request), ("response", self._on_response), ("requestfailed", self._on_request_failed), ("page", self._on_page)):
            try:
                ctx.remove_listener(event, handler)
            except Exception:
                pass
        for p in ctx.pages:
            try:
                p.remove_listener("dialog", self._on_dialog)
            except Exception:
                pass

    def _refresh(self) -> None:
        from blockers import detect_challenge_widget, detect_page_blocker, visible_frame_urls

        self.obs.after_text = self.session.all_visible_text()
        self.obs.url_after = self.page.url if not self.page.is_closed() else self.obs.url_before
        for ev, resp in self._responses:
            if ev.body is None:
                try:
                    ev.body = resp.text()[:20_000]
                except Exception:
                    ev.body = ""
        self.obs.network = [ev for ev, _ in self._responses]
        blocker = None
        for p in self.session.context.pages:
            blocker = detect_challenge_widget(visible_frame_urls(p)) or detect_page_blocker(self.session.safe_content(p))
            if blocker:
                break
        self.obs.blocker = blocker
        if self.form_location is not None:
            try:
                sel = f"[data-dia-form='{self.form_location.form.key}']"
                self.obs.form_still_visible = self.form_location.frame.locator(sel).first.is_visible()
            except Exception:
                self.obs.form_still_visible = None

    def observe(self, wait_s: float) -> Classification:
        """Poll for evidence until a decisive signal or the time limit.

        Waiting longer never triggers another submission.
        """
        import time

        from form_handler import invalid_fields

        deadline = time.monotonic() + wait_s
        checked_validation = False
        result = Classification(Status.UNCONFIRMED)
        while True:
            try:
                self.page.wait_for_timeout(1000)
            except Exception:
                time.sleep(1)
            self._refresh()
            elapsed = time.monotonic() - self._armed_at
            if not checked_validation and elapsed >= 2 and self.form_location is not None and not self._responses:
                checked_validation = True
                bad = invalid_fields(self.form_location)
                if bad:
                    self.obs.invalid_fields = bad
            result = classify_outcome(self.obs)
            if result.status in (Status.CONFIRMED, Status.BLOCKED):
                break
            if result.status == Status.FAILED and elapsed >= 4:
                break
            if time.monotonic() >= deadline:
                break
        for ev in self._failed:
            result.notes.append(f"request carrying the lead failed at network level: {ev.method} {ev.url}")
        answered = {(ev.method, ev.url) for ev, _ in self._responses}
        for ev in self._sent:
            if (ev.method, ev.url) not in answered:
                result.notes.append(f"request carrying the lead was SENT but no response arrived in time: {ev.method} {ev.url[:150]}")
        if self._sent:
            result.notes.append(f"{len(self._sent)} request(s) carrying the test lead were sent")
        return result
