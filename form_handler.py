"""Discover, classify, plan, fill, and submit a vehicle inquiry form.

The browser-facing part (``scan_frame``) serializes every visible control into
plain descriptors. Classification, form ranking, and the fill plan are pure
functions over those descriptors, so they are unit-testable without a browser.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from enum import Enum

from playwright.sync_api import Error as PlaywrightError, Frame, Page

from config import DEFAULT_LEAD, LeadData
from text_utils import clean, tokenize_attr

log = logging.getLogger(__name__)


class FieldKind(str, Enum):
    FIRST_NAME = "first_name"
    LAST_NAME = "last_name"
    FULL_NAME = "full_name"
    EMAIL = "email"
    PHONE = "phone"
    ZIP = "zip"
    COMMENTS = "comments"
    CONTACT_METHOD = "contact_method"
    CONSENT = "consent"
    MARKETING_OPT_IN = "marketing_opt_in"
    SENSITIVE = "sensitive"
    PASSWORD = "password"
    SEARCH = "search"
    UNKNOWN = "unknown"


@dataclass
class FieldDescriptor:
    fid: str
    tag: str = "input"
    type: str = "text"
    name: str = ""
    id: str = ""
    placeholder: str = ""
    label: str = ""
    aria_label: str = ""
    autocomplete: str = ""
    required: bool = False
    value: str = ""
    checked: bool = False
    options: list[dict] = field(default_factory=list)
    maxlength: int | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "FieldDescriptor":
        known = {k: d[k] for k in cls.__dataclass_fields__ if k in d}
        ml = known.get("maxlength")
        known["maxlength"] = int(ml) if isinstance(ml, (int, float)) and ml > 0 else None
        return cls(**known)

    @property
    def display_name(self) -> str:
        return clean(self.label or self.aria_label or self.placeholder or self.name or self.id or self.fid)[:60]


@dataclass
class FormDescriptor:
    key: str
    is_native: bool = True
    action: str = ""
    context: str = ""
    fields: list[FieldDescriptor] = field(default_factory=list)
    submit_buttons: list[dict] = field(default_factory=list)
    captcha_frames: list[str] = field(default_factory=list)
    captcha_widgets: list[str] = field(default_factory=list)
    ancestry: str = ""
    nearby_buttons: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, d: dict) -> "FormDescriptor":
        return cls(
            key=d["key"],
            is_native=bool(d.get("isNative")),
            action=d.get("action") or "",
            context=clean(d.get("context")),
            fields=[FieldDescriptor.from_dict(f) for f in d.get("fields", [])],
            submit_buttons=d.get("submitButtons", []),
            captcha_frames=d.get("captchaFrames", []),
            captcha_widgets=d.get("captchaWidgets", []),
            ancestry=d.get("ancestry", ""),
            nearby_buttons=d.get("nearby", []),
        )


# --------------------------------------------------------------------------- classification
_SENSITIVE = re.compile(r"\b(ssn|social security|date of birth|dob|birth ?date|income|salary|employer|driver'?s? licen[cs]e|bank|routing|credit card|card number|cvv)\b")
_ADDRESSY = re.compile(r"\b(address|street|city|state|county|apt|suite)\b")
_NOT_PERSON_NAME = re.compile(r"\b(company|business|user|dealer|dealership|vehicle|card|middle|nick|account|trade|make|model)\b")
_CONSENT = re.compile(r"\b(i agree|agree to|consent|accept|acknowledge|terms|privacy|tcpa|authori[sz]e|permission)\b")
_MARKETING = re.compile(r"\b(newsletter|promotion|promotional|special offers|marketing|subscribe|sign me up|deals|news and offers|email offers)\b")


def field_haystack(f: FieldDescriptor) -> str:
    parts = [f.label, f.aria_label, f.placeholder, tokenize_attr(f.name), tokenize_attr(f.id), tokenize_attr(f.autocomplete)]
    return clean(" ".join(p for p in parts if p)).lower()


def classify_field(f: FieldDescriptor) -> FieldKind:
    """Map one control to a semantic kind using labels, attributes, and type."""
    hay = field_haystack(f)
    ftype = (f.type or "").lower()
    ac = (f.autocomplete or "").lower()

    if ftype == "password":
        return FieldKind.PASSWORD
    if ftype == "search" or re.search(r"\bsearch\b", hay) and f.tag == "input" and ftype in ("text", "search"):
        return FieldKind.SEARCH
    if _SENSITIVE.search(hay):
        return FieldKind.SENSITIVE

    if ftype == "checkbox":
        if _MARKETING.search(hay):
            return FieldKind.MARKETING_OPT_IN
        if _CONSENT.search(hay):
            return FieldKind.CONSENT
        return FieldKind.UNKNOWN

    if ftype == "radio" or f.tag == "select":
        if re.search(r"\b(contact|reach)\b.*\b(method|preference|prefer|way|by)\b|\bprefer(red)?\b.*\bcontact\b|\bhow\b.*\b(contact|reach)\b|\bbest way\b", hay):
            return FieldKind.CONTACT_METHOD
        if f.tag == "select" and re.search(r"\bstate\b", hay):
            return FieldKind.UNKNOWN
        return FieldKind.UNKNOWN

    if ftype == "email" or "email" in ac or re.search(r"\be ?-?mail\b", hay):
        return FieldKind.EMAIL
    if ftype == "tel" or ac.startswith("tel") or re.search(r"\b(phone|mobile|cell|telephone|tel)\b", hay):
        return FieldKind.PHONE
    if ac == "postal-code" or re.search(r"\b(zip|postal|post ?code|zipcode)\b", hay):
        return FieldKind.ZIP
    if f.tag == "textarea" or re.search(r"\b(comments?|message|questions?|notes|additional info|inquiry|enquiry)\b", hay):
        return FieldKind.COMMENTS if not _ADDRESSY.search(hay) else FieldKind.UNKNOWN
    if _ADDRESSY.search(hay):
        return FieldKind.UNKNOWN
    if ac == "given-name" or re.search(r"\b(first ?name|fname|first|given ?name|forename)\b", hay):
        return FieldKind.FIRST_NAME
    if ac == "family-name" or re.search(r"\b(last ?name|lname|last|surname|family ?name)\b", hay):
        return FieldKind.LAST_NAME
    if ac == "name" or (re.search(r"\b(full ?name|your name|name)\b", hay) and not _NOT_PERSON_NAME.search(hay)):
        return FieldKind.FULL_NAME
    return FieldKind.UNKNOWN


# --------------------------------------------------------------------------- form ranking
LEAD_CONTEXT = re.compile(
    r"check availability|confirm availability|request (more )?info|get (an? )?(e-?price|quote|price)|e-?price|"
    r"inquir|enquir|contact (us|dealer|seller)|ask (a )?question|i'?m interested|send (us )?(a )?message|"
    r"availability|more information|interested in this|vehicle (info|inquiry)|request (a )?quote|submit inquiry|"
    r"how can we (contact|reach) you",
    re.I,
)
NON_LEAD_CONTEXT = re.compile(
    r"\bnewsletter\b|subscribe|sign up for (our )?(emails|newsletter)|\blog ?in\b|\bsign ?in\b|create (an )?account|"
    r"value (your|my) trade|trade-?in (value|appraisal)|credit app|finance app|pre-?qual|employment|careers|"
    r"service appointment|schedule service|search inventory|keyword search",
    re.I,
)


@dataclass
class FormScore:
    score: float
    valid: bool
    reasons: list[str] = field(default_factory=list)
    kinds: dict[str, FieldKind] = field(default_factory=dict)


def score_form(form: FormDescriptor) -> FormScore:
    """Rank a form as a vehicle inquiry form; mark invalid if it is not one."""
    kinds = {f.fid: classify_field(f) for f in form.fields}
    present = set(kinds.values())
    reasons: list[str] = []
    score = 0.0

    if FieldKind.PASSWORD in present:
        return FormScore(-1000, False, ["has password field (login form)"], kinds)
    if FieldKind.SENSITIVE in present:
        return FormScore(-1000, False, ["asks for sensitive financial/identity data (credit application)"], kinds)
    if FieldKind.EMAIL not in present:
        return FormScore(0, False, ["no email field"], kinds)
    has_name = bool(present & {FieldKind.FIRST_NAME, FieldKind.LAST_NAME, FieldKind.FULL_NAME})
    if not has_name and FieldKind.PHONE not in present:
        return FormScore(0, False, ["email only (newsletter-style form)"], kinds)

    score += 30
    reasons.append("email field")
    if FieldKind.PHONE in present:
        score += 20
        reasons.append("phone field")
    if has_name:
        score += 20
        reasons.append("name field(s)")
    if FieldKind.COMMENTS in present:
        score += 5
        reasons.append("comments field")
    blob = f"{form.context} {form.action} {' '.join(b.get('text', '') for b in form.submit_buttons)}"
    if LEAD_CONTEXT.search(blob):
        score += 20
        reasons.append("inquiry wording near form")
    if NON_LEAD_CONTEXT.search(blob):
        score -= 40
        reasons.append("non-inquiry wording (newsletter/login/trade/finance/service)")
    if not form.submit_buttons:
        score -= 30
        reasons.append("no submit button found")
    unknown_required = [f for f in form.fields if f.required and kinds[f.fid] == FieldKind.UNKNOWN and not _already_satisfied(f)]
    if unknown_required:
        score -= 15 * len(unknown_required)
        reasons.append(f"{len(unknown_required)} required field(s) of unclear meaning")
    if FieldKind.SEARCH in present and len(form.fields) <= 3:
        score -= 30
        reasons.append("looks like a search box")
    return FormScore(score, score >= 40, reasons, kinds)


def _already_satisfied(f: FieldDescriptor) -> bool:
    if f.type in ("checkbox", "radio"):
        return f.checked
    if f.tag == "select":
        return bool(f.value) and not re.search(r"^(select|choose|--|please)", _option_text(f, f.value).lower())
    return bool(f.value)


def _option_text(f: FieldDescriptor, value: str) -> str:
    for o in f.options:
        if o.get("value") == value:
            return o.get("text", "")
    return ""


# --------------------------------------------------------------------------- fill planning
@dataclass
class FillAction:
    fid: str
    kind: FieldKind
    action: str  # fill | select | check
    value: str = ""
    label: str = ""


@dataclass
class FillPlan:
    actions: list[FillAction] = field(default_factory=list)
    unresolved_required: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    accepted_required: list[str] = field(default_factory=list)

    @property
    def complete(self) -> bool:
        return not self.unresolved_required


def _pick_email_option(f: FieldDescriptor) -> str | None:
    for o in f.options:
        if re.search(r"\be-?mail\b", (o.get("text", "") + " " + o.get("value", "")).lower()):
            return o.get("value")
    return None


def plan_form_fill(form: FormDescriptor, lead: LeadData = DEFAULT_LEAD, zip_code: str | None = None,
                   kinds: dict[str, FieldKind] | None = None) -> FillPlan:
    """Decide what to put in each field. Never guesses unclear required fields."""
    kinds = kinds or {f.fid: classify_field(f) for f in form.fields}
    plan = FillPlan()
    present = set(kinds.values())
    has_split_name = FieldKind.FIRST_NAME in present or FieldKind.LAST_NAME in present

    phone_fields = [f for f in form.fields if kinds[f.fid] == FieldKind.PHONE]
    split_phone: dict[str, str] = {}
    if len(phone_fields) >= 3 and [f.maxlength for f in phone_fields[:3]] == [3, 3, 4]:
        d = lead.phone_digits
        split_phone = {phone_fields[0].fid: d[:3], phone_fields[1].fid: d[3:6], phone_fields[2].fid: d[6:]}

    radio_groups_done: set[str] = set()
    for f in form.fields:
        kind = kinds[f.fid]
        name = f.display_name
        if kind == FieldKind.FIRST_NAME:
            plan.actions.append(FillAction(f.fid, kind, "fill", lead.first_name, name))
        elif kind == FieldKind.LAST_NAME:
            plan.actions.append(FillAction(f.fid, kind, "fill", lead.last_name, name))
        elif kind == FieldKind.FULL_NAME:
            if has_split_name:
                if f.required:
                    plan.unresolved_required.append(f"{name} (full name alongside first/last fields)")
                else:
                    plan.skipped.append(f"{name}: full-name field redundant with first/last")
            else:
                plan.actions.append(FillAction(f.fid, kind, "fill", lead.full_name, name))
        elif kind == FieldKind.EMAIL:
            plan.actions.append(FillAction(f.fid, kind, "fill", lead.email, name))
        elif kind == FieldKind.PHONE:
            plan.actions.append(FillAction(f.fid, kind, "fill", split_phone.get(f.fid, lead.phone), name))
        elif kind == FieldKind.ZIP:
            if zip_code:
                plan.actions.append(FillAction(f.fid, kind, "fill", zip_code, name))
            elif f.required:
                plan.unresolved_required.append(f"{name} (dealership ZIP could not be determined)")
            else:
                plan.skipped.append(f"{name}: optional ZIP left blank")
        elif kind == FieldKind.COMMENTS:
            if f.required and not f.value:
                plan.actions.append(FillAction(f.fid, kind, "fill", lead.message, name))
            else:
                plan.skipped.append(f"{name}: optional comments left as-is")
        elif kind == FieldKind.CONTACT_METHOD:
            if f.tag == "select":
                val = _pick_email_option(f)
                if val is not None:
                    plan.actions.append(FillAction(f.fid, kind, "select", val, name))
                elif f.required and not _already_satisfied(f):
                    plan.unresolved_required.append(f"{name} (no email option)")
            elif f.type == "radio" and f.name not in radio_groups_done:
                group = [g for g in form.fields if g.type == "radio" and g.name == f.name]
                email_opt = next((g for g in group if re.search(r"\be-?mail\b", field_haystack(g) + " " + g.value.lower())), None)
                if email_opt:
                    plan.actions.append(FillAction(email_opt.fid, kind, "check", "", email_opt.display_name))
                    radio_groups_done.add(f.name)
                elif any(g.required for g in group) and not any(g.checked for g in group):
                    plan.unresolved_required.append(f"{name} (contact preference without email option)")
                    radio_groups_done.add(f.name)
        elif kind in (FieldKind.CONSENT, FieldKind.MARKETING_OPT_IN):
            if f.required and not f.checked:
                # Only checked because the form cannot be submitted without it;
                # recorded in the report. Optional opt-ins are never checked.
                plan.actions.append(FillAction(f.fid, kind, "check", "", name))
                plan.accepted_required.append(name)
            else:
                plan.skipped.append(f"{name}: optional {'agreement' if kind == FieldKind.CONSENT else 'marketing opt-in'} left unchecked")
        elif kind in (FieldKind.SENSITIVE, FieldKind.PASSWORD):
            plan.unresolved_required.append(f"{name} ({kind.value} field; will not fill)")
        else:  # UNKNOWN / SEARCH
            if f.type == "radio":
                if f.name in radio_groups_done:
                    continue
                radio_groups_done.add(f.name)
                group = [g for g in form.fields if g.type == "radio" and g.name == f.name]
                if any(g.required for g in group) and not any(g.checked for g in group):
                    plan.unresolved_required.append(f"{name} (required choice of unclear meaning)")
            elif f.required and not _already_satisfied(f):
                plan.unresolved_required.append(f"{name} (required field of unclear meaning)")
            else:
                plan.skipped.append(f"{name}: not needed, left as-is")
    return plan


def form_zip_requirement(form: FormDescriptor, kinds: dict[str, FieldKind] | None = None) -> tuple[bool, bool]:
    """Return (has_zip_field, zip_is_required)."""
    kinds = kinds or {f.fid: classify_field(f) for f in form.fields}
    zips = [f for f in form.fields if kinds[f.fid] == FieldKind.ZIP]
    return bool(zips), any(f.required for f in zips)


# --------------------------------------------------------------------------- browser: scanning
SCAN_JS = r"""
(prefix) => {
  const txt = s => (s || '').replace(/\s+/g, ' ').trim();
  const vis = el => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) return false;
    const s = getComputedStyle(el);
    return s.visibility !== 'hidden' && s.display !== 'none' && parseFloat(s.opacity || '1') > 0.05;
  };
  const SKIP = ['hidden','submit','button','image','reset','file'];
  const controls = Array.from(document.querySelectorAll('input, select, textarea')).filter(el => {
    const t = (el.type || '').toLowerCase();
    if (SKIP.includes(t) || el.disabled || el.readOnly && t !== 'checkbox') return false;
    if (t === 'checkbox' || t === 'radio') return vis(el) || (el.labels && Array.from(el.labels).some(vis));
    return vis(el);
  });
  const shortText = node => {
    const c = node.cloneNode(true);
    c.querySelectorAll('select, option, textarea, script, style, input').forEach(x => x.remove());
    return txt(c.textContent);
  };
  const labelOf = el => {
    const parts = [];
    if (el.labels) for (const l of el.labels) parts.push(shortText(l));
    const lb = el.getAttribute('aria-labelledby');
    if (lb) for (const id of lb.split(/\s+/)) { const e = document.getElementById(id); if (e) parts.push(shortText(e)); }
    if (!parts.join('').trim()) {
      let p = el.parentElement;
      for (let i = 0; i < 3 && p; i++, p = p.parentElement) {
        if (p.querySelectorAll('input:not([type=hidden]), select, textarea').length > 1) break;
        const t = shortText(p);
        if (t && t.length < 120) { parts.push(t); break; }
      }
    }
    if (!parts.join('').trim()) {
      const prev = el.previousElementSibling;
      if (prev && !prev.matches('input, select, textarea')) { const t = shortText(prev); if (t && t.length < 80) parts.push(t); }
    }
    return txt(parts.join(' '));
  };
  const btnText = b => txt((b.innerText || b.value || '') + ' ' + (b.getAttribute('aria-label') || ''));
  const SUBMIT_RE = /submit|send|request|get |get$|check|confirm|contact|inquir|enquir|continue|unlock|reserve|go$|apply|ask a question|^ask$/i;
  const isSubmitLike = b => (b.type || '').toLowerCase() === 'submit' || SUBMIT_RE.test(btnText(b));
  const buttonsIn = root => Array.from(root.querySelectorAll(
      'button, input[type=submit], input[type=button], [role=button], a[class*=btn], a[class*=button]')).filter(vis);
  const containerOf = el => {
    if (el.form) return el.form;
    let p = el.parentElement;
    for (let i = 0; i < 10 && p && p !== document.body; i++, p = p.parentElement) {
      const n = p.querySelectorAll('input:not([type=hidden]), select, textarea').length;
      if (n >= 2 && buttonsIn(p).some(isSubmitLike)) return p;
    }
    return null;
  };
  const groups = new Map();
  for (const el of controls) {
    const c = containerOf(el);
    if (!c) continue;
    if (!groups.has(c)) groups.set(c, []);
    groups.get(c).push(el);
  }
  const out = [];
  let fi = 0, bi = 0, gi = 0;
  for (const [c, els] of groups) {
    const key = `${prefix}g${gi++}`;
    c.setAttribute('data-dia-form', key);
    const fields = els.map(el => {
      const fid = `${prefix}f${fi++}`;
      el.setAttribute('data-dia-fid', fid);
      const label = labelOf(el);
      const ph = el.getAttribute('placeholder') || '';
      const req = !!el.required || el.getAttribute('aria-required') === 'true' ||
                  /\*\s*$|\(required\)|^\*/.test(label) || /\*\s*$|\(required\)/i.test(ph);
      return {
        fid, tag: el.tagName.toLowerCase(), type: (el.type || 'text').toLowerCase(),
        name: el.getAttribute('name') || '', id: el.id || '', placeholder: ph, label,
        aria_label: el.getAttribute('aria-label') || '', autocomplete: el.getAttribute('autocomplete') || '',
        required: req, value: el.type === 'checkbox' || el.type === 'radio' ? (el.value || '') : (el.value || ''),
        checked: !!el.checked, maxlength: el.maxLength > 0 ? el.maxLength : null,
        options: el.tagName === 'SELECT' ? Array.from(el.options).slice(0, 60).map(o => ({value: o.value, text: txt(o.text)})) : [],
      };
    });
    let submitCandidates = buttonsIn(c).filter(isSubmitLike);
    if (!submitCandidates.length) {
      // Live finding (Dealer Inspire): the submit button sits in the modal footer,
      // outside the <form>. Look for buttons tied to the form, then in its dialog.
      if (c.id) submitCandidates = Array.from(document.querySelectorAll(`[form="${CSS.escape(c.id)}"]`)).filter(vis);
      if (!submitCandidates.length) {
        const dlg = c.closest('[role=dialog], dialog, .modal, [class*=modal]');
        if (dlg) submitCandidates = buttonsIn(dlg).filter(b => !c.contains(b) && isSubmitLike(b) && !/close|cancel/i.test(btnText(b)));
      }
    }
    const submitButtons = submitCandidates.map(b => {
      const bid = `${prefix}b${bi++}`;
      b.setAttribute('data-dia-bid', bid);
      return {bid, text: btnText(b).slice(0, 80), type: (b.type || '').toLowerCase()};
    });
    const region = c.closest('[role=dialog], dialog, .modal, section, aside, article') || c;
    const heading = region.querySelector('h1, h2, h3, h4, legend');
    const captchaFrames = Array.from(c.querySelectorAll('iframe')).filter(vis).map(f => f.src || '');
    const captchaWidgets = Array.from(c.querySelectorAll('.g-recaptcha, .h-captcha, .cf-turnstile'))
      .filter(w => vis(w) && w.getAttribute('data-size') !== 'invisible').map(w => w.className);
    const describe = n => n.tagName.toLowerCase() + (n.id ? '#' + n.id : '') +
      (n.getAttribute('role') ? '[role=' + n.getAttribute('role') + ']' : '') +
      (typeof n.className === 'string' && n.className.trim() ? '.' + n.className.trim().split(/\s+/).slice(0, 2).join('.') : '');
    let ancestry = [];
    for (let n = c, i = 0; n && n !== document.body && i < 6; n = n.parentElement, i++) ancestry.push(describe(n));
    const nearby = submitButtons.length ? [] : Array.from(document.querySelectorAll('button, input[type=submit], [role=button], a'))
      .filter(vis).map(b => btnText(b)).filter(t => /submit|send|ask|request|question|get|contact/i.test(t)).slice(0, 8);
    out.push({
      ancestry: ancestry.join(' < '), nearby,
      key, isNative: c.tagName === 'FORM', action: c.getAttribute('action') || '',
      context: txt((heading ? heading.innerText + ' | ' : '') + (c.innerText || '').slice(0, 400)),
      fields, submitButtons, captchaFrames, captchaWidgets,
    });
  }
  return out;
}
"""


@dataclass
class FormLocation:
    frame: Frame
    form: FormDescriptor
    score: FormScore
    where: str
    dom_click: bool = False  # mouse coordinates unreliable in this frame (see mouse_unreliable)


def mouse_unreliable(frame: Frame) -> bool:
    """True if real mouse clicks would land in the wrong place inside this frame.

    Live finding: a dealer widget iframe was 2400px wide inside a parent scaled
    with CSS ``zoom: 0.5``. On screen it was 1200px, but its document reported a
    2400px viewport, and Playwright's mouse clicks missed their targets. When the
    frame's own viewport differs from its on-screen box, we click through the DOM.
    """
    if frame.parent_frame is None:
        return False
    try:
        box = frame.frame_element().bounding_box()
        inner = frame.evaluate("() => innerWidth")
    except PlaywrightError:
        return False
    if not box or not box.get("width"):
        return False
    return abs(inner / box["width"] - 1) > 0.05


def scan_frame(frame: Frame, prefix: str) -> list[FormDescriptor]:
    try:
        raw = frame.evaluate(SCAN_JS, prefix)
    except PlaywrightError as exc:
        log.debug("Scan failed in frame %s: %s", frame.url, str(exc).splitlines()[0])
        return []
    return [FormDescriptor.from_dict(d) for d in raw]


_scan_counter = 0


def scan_page_forms(page: Page) -> list[FormLocation]:
    """Scan every frame (including cross-origin iframes) and rank forms."""
    global _scan_counter
    _scan_counter += 1
    found: list[FormLocation] = []
    for idx, frame in enumerate(page.frames):
        forms = scan_frame(frame, f"s{_scan_counter}x{idx}")
        if not forms:
            continue
        dom_click = mouse_unreliable(frame)
        for form in forms:
            sc = score_form(form)
            where = "main page" if frame == page.main_frame else f"iframe {frame.url[:100]}"
            if dom_click:
                where += " (scaled frame: DOM clicks)"
            found.append(FormLocation(frame, form, sc, where, dom_click))
    found.sort(key=lambda loc: -loc.score.score)
    return found


def best_form(page: Page) -> FormLocation | None:
    forms = scan_page_forms(page)
    for loc in forms:
        log.debug("Form %s in %s score=%.0f valid=%s %s", loc.form.key, loc.where, loc.score.score, loc.score.valid, loc.score.reasons)
    valid = [f for f in forms if f.score.valid]
    return valid[0] if valid else None


# --------------------------------------------------------------------------- browser: CTA buttons
CTA_PATTERNS: tuple[tuple[str, int], ...] = (
    (r"check availability|confirm availability|is (it|this) (still )?available", 50),
    (r"request (more )?info(rmation)?|get (more )?info", 45),
    (r"get (an? |my |your |our |the |today'?s |best |internet )*(e-?price|price|quote)|e-?price|request (a )?quote", 45),
    (r"ask (a )?question|i'?m interested|inquire|enquire|send (a )?message|message (dealer|seller|us)", 40),
    (r"contact (us|dealer|seller|dealership)", 35),
    (r"(lock|unlock) (in )?(this |my |the )?price|unlock", 15),
    (r"schedule (a )?test ?drive", 10),
)
CTA_NEGATIVE = re.compile(
    r"trade|value|financ|apply|pre-?qual|payment|calculat|chat|text us|call|directions|sign ?in|log ?in|"
    r"share|print|save|compare|window sticker|carfax|autocheck|reserve online|buy online|checkout",
    re.I,
)
CTA_JS = r"""
(prefix) => {
  const txt = s => (s || '').replace(/\s+/g, ' ').trim();
  const vis = el => { const r = el.getBoundingClientRect(); const s = getComputedStyle(el);
    return r.width > 4 && r.height > 4 && s.visibility !== 'hidden' && s.display !== 'none'; };
  const onTop = el => {
    const r = el.getBoundingClientRect();
    const x = r.left + r.width / 2, y = r.top + r.height / 2;
    if (x < 0 || y < 0 || x > innerWidth || y > innerHeight) return true;
    const hit = document.elementFromPoint(x, y);
    return !!hit && (hit === el || el.contains(hit) || hit.contains(el));
  };
  const els = Array.from(document.querySelectorAll('button, a, [role=button], input[type=button]')).filter(el => vis(el) && onTop(el));
  return els.map((el, i) => {
    const id = `${prefix}c${i}`;
    el.setAttribute('data-dia-cta', id);
    return {id, text: txt((el.innerText || el.value || '') + ' ' + (el.getAttribute('aria-label') || '') + ' ' + (el.getAttribute('title') || '')).slice(0, 100),
            href: el.tagName === 'A' ? (el.getAttribute('href') || '') : ''};
  });
}
"""


def score_cta(text: str) -> float:
    t = clean(text).lower()
    if not t or len(t) > 80 or CTA_NEGATIVE.search(t):
        return 0
    return max((pts for pat, pts in CTA_PATTERNS if re.search(pat, t)), default=0)


def _rank_ctas(page: Page) -> list[tuple[float, Frame, dict]]:
    ranked: list[tuple[float, Frame, dict]] = []
    for idx, frame in enumerate(page.frames):
        try:
            items = frame.evaluate(CTA_JS, f"cta{idx}")
        except PlaywrightError:
            continue
        for item in items:
            s = score_cta(item["text"])
            if s > 0:
                ranked.append((s, frame, item))
    ranked.sort(key=lambda r: -r[0])
    seen_text: set[str] = set()
    unique = []
    for s, frame, item in ranked:
        key = clean(item["text"]).lower()
        if key not in seen_text:
            seen_text.add(key)
            unique.append((s, frame, item))
    return unique


def pw_reason(exc: Exception, max_lines: int = 4) -> str:
    """First line of a Playwright error plus the last call-log lines (the actual reason)."""
    lines = [ln.strip() for ln in str(exc).splitlines() if ln.strip()]
    if not lines:
        return type(exc).__name__
    detail = [ln for ln in lines[1:] if ln.startswith("-")][-max_lines:]
    return lines[0] + (" | " + " ".join(detail) if detail else "")


# --------------------------------------------------------------------------- browser: multi-step wizards
# Some inquiry widgets ask "what can we help with?" first and only render the
# contact fields on a later step. We advance such a step ONLY when the frame
# shows no contact inputs, so advancing can never transmit lead data.
WIZARD_OPTION_PATTERNS: tuple[tuple[str, int], ...] = (
    (r"(still|is (it|this)( car| vehicle)?) available|availability", 50),
    (r"more info|request info|general (question|inquiry)|information about this", 40),
    (r"something else|other question", 10),
)
WIZARD_OPTION_NEGATIVE = re.compile(
    r"trade|payment|financ|credit|lease|test ?drive|appointment|negotiab|price drop|similar|video|photos|located|directions",
    re.I,
)
WIZARD_NEXT_RE = r"^(continue|next|next step|proceed)[\s\W]*$"

WIZARD_JS = r"""
(prefix) => {
  const txt = s => (s || '').replace(/\s+/g, ' ').trim();
  const vis = el => { const r = el.getBoundingClientRect(); const s = getComputedStyle(el);
    return r.width > 2 && r.height > 2 && s.visibility !== 'hidden' && s.display !== 'none'; };
  const contactRe = /e-?mail|phone|mobile|first|last|name|zip|postal/i;
  const hasContact = Array.from(document.querySelectorAll('input, textarea')).some(el => {
    const t = (el.type || '').toLowerCase();
    if (['hidden','checkbox','radio','submit','button','search'].includes(t) || !vis(el)) return false;
    const lab = el.labels && el.labels.length ? el.labels[0].innerText : '';
    return t === 'email' || t === 'tel' || contactRe.test([el.name, el.id, el.placeholder, el.getAttribute('aria-label'), lab].join(' '));
  });
  // An element on screen but underneath something else (e.g. the page behind a
  // modal) cannot really be clicked, so it is not part of the visible wizard.
  const onTop = el => {
    const r = el.getBoundingClientRect();
    const x = r.left + r.width / 2, y = r.top + r.height / 2;
    if (x < 0 || y < 0 || x > innerWidth || y > innerHeight) return true;  // off-screen: cannot tell
    const hit = document.elementFromPoint(x, y);
    return !!hit && (hit === el || el.contains(hit) || hit.contains(el));
  };
  const clickables = Array.from(document.querySelectorAll('button, [role=button], [role=checkbox], [role=radio], label, input[type=button], input[type=submit]')).filter(el => vis(el) && onTop(el));
  const items = clickables.map((el, i) => {
    const id = `${prefix}w${i}`;
    el.setAttribute('data-dia-wiz', id);
    const ctl = el.tagName === 'LABEL' ? el.control : null;
    return {id, text: txt(el.innerText || el.value || el.getAttribute('aria-label') || '').slice(0, 120),
            pressed: el.getAttribute('aria-pressed') === 'true' || el.getAttribute('aria-checked') === 'true' || !!(ctl && ctl.checked),
            disabled: !!el.disabled || el.getAttribute('aria-disabled') === 'true'};
  });
  return {hasContact, items};
}
"""


def score_wizard_option(text: str) -> int:
    t = clean(text).lower()
    if not t or len(t) > 100 or WIZARD_OPTION_NEGATIVE.search(t):
        return 0
    return max((pts for pat, pts in WIZARD_OPTION_PATTERNS if re.search(pat, t)), default=0)


def plan_wizard_step(has_contact: bool, items: list[dict]) -> tuple[dict | None, dict | None, str]:
    """Pure decision for one wizard step: (option to select, next button, reason).

    Returns (None, None, reason) when the step must not be advanced.
    """
    if has_contact:
        return None, None, "contact fields present; this is the form itself"
    nexts = [i for i in items if re.search(WIZARD_NEXT_RE, i["text"].lower())]
    if not nexts:
        return None, None, "no Continue/Next button"
    if any(i["pressed"] and score_wizard_option(i["text"]) > 0 for i in items):
        return None, nexts[0], "suitable option already selected"
    options = sorted(((score_wizard_option(i["text"]), i) for i in items if i not in nexts), key=lambda x: -x[0])
    if not options or options[0][0] <= 0:
        return None, None, "no availability/information option to choose"
    return options[0][1], nexts[0], f"selecting {options[0][1]['text']!r}"


def _wizard_state(frame: Frame, prefix: str, option_text: str | None) -> tuple[bool, dict | None]:
    """(option is selected?, an enabled Continue item or None), freshly scanned."""
    state = frame.evaluate(WIZARD_JS, prefix)
    pressed = any(i["pressed"] for i in state["items"] if option_text and i["text"] == option_text)
    ready = [i for i in state["items"] if re.search(WIZARD_NEXT_RE, i["text"].lower()) and not i["disabled"]]
    return pressed, (ready[0] if ready else None)


def advance_wizard(page: Page, round_no: int) -> str | None:
    """Advance one pre-contact wizard step in any frame. Returns a description or None.

    Two live lessons are built in:
    * The Continue button is looked up again after selecting an option, because
      React-style widgets replace the disabled button with a new element.
    * A click is checked by its *effect*. If the option didn't become selected
      (e.g. the widget is CSS-scaled so a mouse click lands in the wrong place),
      a DOM click and then keyboard Space are tried. This is safe: wizard steps
      are only advanced while no contact fields exist, so nothing can be sent.
    """
    for idx, frame in enumerate(page.frames):
        try:
            state = frame.evaluate(WIZARD_JS, f"wz{round_no}x{idx}")
        except PlaywrightError:
            continue
        option, nxt, reason = plan_wizard_step(state["hasContact"], state["items"])
        if nxt is None:
            continue
        scaled = mouse_unreliable(frame)
        try:
            method = "already selected"
            if option is not None:
                attempts = [
                    ("mouse click", lambda loc: loc.click(timeout=5000)),
                    ("DOM click", lambda loc: loc.evaluate("b => b.click()")),
                    ("keyboard Space", lambda loc: (loc.focus(), loc.press(" "))),
                ]
                if scaled:
                    attempts = attempts[1:]
                selected = False
                for n, (name, act) in enumerate(attempts):
                    # Re-find the option by its text each time: the DOM may have re-rendered.
                    fresh = frame.evaluate(WIZARD_JS, f"wz{round_no}x{idx}o{n}")
                    match = [i for i in fresh["items"] if i["text"] == option["text"]]
                    if not match:
                        break
                    if match[0]["pressed"]:
                        selected, method = True, "already selected"
                        break
                    act(frame.locator(f"[data-dia-wiz='{match[0]['id']}']").first)
                    page.wait_for_timeout(700)
                    pressed, ready_btn = _wizard_state(frame, f"wz{round_no}x{idx}c{n}", option["text"])
                    if pressed or ready_btn:
                        selected, method = True, name
                        break
                    log.info("Wizard option %r: %s had no visible effect", option["text"], name)
                if not selected:
                    log.info("Wizard in frame %s: option could not be selected by any click method", frame.url[:80])
                    continue
            deadline = time.monotonic() + 6
            attempt = 0
            while time.monotonic() < deadline:
                attempt += 1
                _, ready_btn = _wizard_state(frame, f"wz{round_no}x{idx}r{attempt}", None)
                if ready_btn:
                    loc = frame.locator(f"[data-dia-wiz='{ready_btn['id']}']").first
                    if scaled:
                        loc.evaluate("b => b.click()")
                    else:
                        loc.click(timeout=5000)
                    page.wait_for_timeout(800)
                    still = frame.evaluate(WIZARD_JS, f"wz{round_no}x{idx}k{attempt}")
                    if any(i["id"] for i in still["items"] if i["text"] == ready_btn["text"] and not i["disabled"]) \
                            and not still["hasContact"]:
                        # Mouse click on Continue had no effect either; use a DOM click.
                        again = [i for i in still["items"] if i["text"] == ready_btn["text"] and not i["disabled"]]
                        frame.locator(f"[data-dia-wiz='{again[0]['id']}']").first.evaluate("b => b.click()")
                    return f"wizard step: {reason} ({method}), then {ready_btn['text']!r}"
                page.wait_for_timeout(400)
            log.info("Wizard in frame %s: Continue never became enabled after selecting an option", frame.url[:80])
        except PlaywrightError as exc:
            log.info("Wizard step in frame %s failed: %s", frame.url[:80], pw_reason(exc)[:400])
            continue
    return None


def _wait_for_form(page: Page, timeout_s: float, steps: list[str] | None = None) -> FormLocation | None:
    deadline = time.monotonic() + timeout_s
    wizard_rounds = 0
    while True:
        loc = best_form(page)
        if loc and not loc.form.submit_buttons:
            # Live finding (Woburn Toyota): modal fields render before the footer
            # that holds the submit button. Give the footer a few seconds.
            # Every scan re-tags the DOM, so only the *latest* scan's locators are
            # valid. Returning an earlier scan made every fill time out (live bug).
            latest = loc
            settle_until = time.monotonic() + 5
            while time.monotonic() < settle_until:
                page.wait_for_timeout(700)
                again = best_form(page)
                if again is not None:
                    latest = again
                    if again.form.submit_buttons:
                        return again
            if latest is not loc:
                return latest
            return best_form(page) or loc
        if loc or time.monotonic() >= deadline:
            return loc
        if wizard_rounds < 3:
            desc = advance_wizard(page, wizard_rounds)
            if desc:
                wizard_rounds += 1
                if steps is not None:
                    steps.append(desc)
                deadline = max(deadline, time.monotonic() + 4)
        page.wait_for_timeout(800)


def locate_lead_form(session, page: Page, vehicle_url: str) -> tuple[FormLocation | None, Page, list[str]]:
    """Find the inquiry form on the VDP, opening it via a CTA button if needed.

    Returns (form location or None, the page holding it, log of steps taken).
    """
    steps: list[str] = []
    loc = _wait_for_form(page, 3)
    if loc:
        steps.append(f"inline form found in {loc.where} (score {loc.score.score:.0f})")
        return loc, page, steps

    tried: set[str] = set()
    for attempt in range(session.settings.max_cta_clicks):
        ranked = [r for r in _rank_ctas(page) if clean(r[2]["text"]).lower() not in tried]
        if not ranked:
            break
        score, frame, item = ranked[0]
        tried.add(clean(item["text"]).lower())
        steps.append(f"clicking CTA {item['text']!r} (score {score:.0f})")
        pages_before = set(session.context.pages)
        try:
            frame.locator(f"[data-dia-cta='{item['id']}']").first.click(timeout=8000)
        except PlaywrightError as exc:
            steps.append(f"CTA click failed: {pw_reason(exc)[:300]}")
            continue
        page.wait_for_timeout(1200)
        new_pages = [p for p in session.context.pages if p not in pages_before]
        target = new_pages[-1] if new_pages else page
        if new_pages:
            try:
                target.wait_for_load_state("domcontentloaded", timeout=session.settings.timeout_ms)
            except PlaywrightError:
                pass
            steps.append(f"CTA opened new tab {target.url}")
        loc = _wait_for_form(target, session.settings.render_wait_s, steps)
        if loc:
            steps.append(f"form appeared in {loc.where} on {target.url} (score {loc.score.score:.0f})")
            return loc, target, steps
        steps.append("no inquiry form appeared after CTA")
        if new_pages:
            target.close()
        # Live finding (Rodman Ford): a CTA can open a third-party pop-up (AutoFi)
        # that has no usable close button and blocks every other button.
        # Reloading the vehicle page is the reliable reset before the next CTA.
        session.goto(page, vehicle_url)
        session.dismiss_overlays(page)
        steps.append("reloaded the vehicle page before trying the next CTA")
    return None, page, steps


# --------------------------------------------------------------------------- browser: filling
@dataclass
class FillResult:
    filled: list[str] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)


def _digits(s: str) -> str:
    return re.sub(r"\D", "", s or "")


def execute_fill(location: FormLocation, plan: FillPlan) -> FillResult:
    """Type values into the page and read them back to verify."""
    res = FillResult()
    frame = location.frame
    for act in plan.actions:
        loc = frame.locator(f"[data-dia-fid='{act.fid}']").first
        try:
            try:
                loc.scroll_into_view_if_needed(timeout=3000)
            except PlaywrightError:
                pass  # visually-hidden custom inputs cannot be scrolled to; not fatal
            if act.action == "fill":
                loc.fill(act.value, timeout=8000)
                got = loc.input_value()
                ok = got == act.value if act.kind != FieldKind.PHONE else _digits(got) == _digits(act.value)
                if not ok:
                    # Input masks sometimes discard programmatic fills; type keys instead.
                    loc.fill("")
                    typed = _digits(act.value) if act.kind == FieldKind.PHONE else act.value
                    loc.press_sequentially(typed, delay=40)
                    got = loc.input_value()
                    ok = got == act.value if act.kind != FieldKind.PHONE else _digits(got) == _digits(act.value)
                loc.evaluate("e => e.dispatchEvent(new Event('blur', {bubbles: true}))")
                if not ok:
                    res.failures.append(f"{act.label}: value did not stick (got {got!r})")
                    continue
            elif act.action == "select":
                loc.select_option(value=act.value, timeout=8000)
            elif act.action == "check":
                if not location.dom_click:
                    try:
                        loc.check(timeout=3000)
                    except PlaywrightError:
                        pass
                if not loc.is_checked():
                    # Live finding (Lexington Toyota): the real <input> is visually hidden
                    # behind a styled label. Click the label (or the input) through the DOM.
                    loc.evaluate("e => { const t = (e.labels && e.labels.length) ? e.labels[0] : e; t.click(); }")
                    frame.wait_for_timeout(200)
                if not loc.is_checked():
                    loc.evaluate("e => e.click()")
                if not loc.is_checked():
                    res.failures.append(f"{act.label}: could not be checked")
                    continue
            res.filled.append(act.kind.value)
        except PlaywrightError as exc:
            res.failures.append(f"{act.label}: {str(exc).splitlines()[0][:120]}")
    return res


INVALID_JS = r"""
(key) => {
  const c = document.querySelector(`[data-dia-form="${key}"]`);
  if (!c) return null;
  return Array.from(c.querySelectorAll(':invalid'))
    .filter(e => e.matches('input, select, textarea'))
    .map(e => (e.getAttribute('name') || e.id || e.type) + ': ' + (e.validationMessage || 'invalid'));
}
"""


def invalid_fields(location: FormLocation) -> list[str] | None:
    try:
        return location.frame.evaluate(INVALID_JS, location.form.key)
    except PlaywrightError:
        return None


# --------------------------------------------------------------------------- browser: submit
_PRE_DISPATCH_FAILURES = ("intercepts pointer events", "not visible", "outside of the viewport", "not stable",
                          "element is not enabled", "scrolling into view", "waiting for element to be visible")


def pick_submit_button(form: FormDescriptor) -> dict | None:
    if not form.submit_buttons:
        return None

    def rank(b: dict) -> int:
        t = b.get("text", "").lower()
        r = 0
        if b.get("type") == "submit":
            r += 10
        if re.search(r"submit|send|request|check availability|get .*price|contact|inquir|ask a question", t):
            r += 5
        if re.search(r"close|cancel|back|reset|clear", t):
            r -= 50
        return r

    return sorted(form.submit_buttons, key=rank, reverse=True)[0]


def click_submit_once(location: FormLocation) -> tuple[bool, str]:
    """Click submit exactly once. Returns (clicked, description).

    A JS click fallback is used only when Playwright reports a pre-dispatch
    actionability failure (meaning the first click never reached the page).
    """
    button = pick_submit_button(location.form)
    if not button:
        if location.form.is_native:
            try:
                ok = location.frame.evaluate(
                    "(k) => { const f = document.querySelector(`[data-dia-form=\"${k}\"]`);"
                    " if (!f || !f.requestSubmit) return false; f.requestSubmit(); return true; }",
                    location.form.key)
                if ok:
                    return True, "no submit button found; submitted the form via form.requestSubmit() (one action)"
            except PlaywrightError as exc:
                return False, f"requestSubmit failed: {pw_reason(exc)[:150]}"
        return False, "no submit button"
    loc = location.frame.locator(f"[data-dia-bid='{button['bid']}']").first
    if location.dom_click:
        # Decided before clicking (not as a retry), so this is still exactly one click.
        try:
            loc.evaluate("b => b.click()")
            return True, f"clicked {button['text']!r} via DOM click (scaled frame; mouse coordinates unreliable)"
        except PlaywrightError as exc:
            return False, f"submit click failed: {pw_reason(exc)[:150]}"
    try:
        # Live bug (Acton Toyota): a scroll timeout here was treated as "click may have
        # been sent", so the inquiry was never submitted. Scrolling is a separate,
        # side-effect-free step: its failure is not fatal and is not a click.
        loc.scroll_into_view_if_needed(timeout=3000)
    except PlaywrightError:
        pass
    try:
        loc.click(timeout=10_000)
        return True, f"clicked {button['text']!r}"
    except PlaywrightError as exc:
        msg = str(exc)
        if any(marker in msg for marker in _PRE_DISPATCH_FAILURES):
            try:
                loc.evaluate("b => b.click()")
                return True, f"clicked {button['text']!r} via DOM click (overlay blocked pointer click)"
            except PlaywrightError as exc2:
                return False, f"submit click failed: {str(exc2).splitlines()[0][:150]}"
        # Unknown failure after dispatch may have happened: do NOT click again.
        return True, f"submit click raised after dispatch, not retried: {pw_reason(exc, 6)[:500]}"
