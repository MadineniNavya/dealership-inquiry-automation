"""Detect CAPTCHA, bot-protection interstitials, and access restrictions.

Detection only: the application stops and reports BLOCKED. It never attempts
to solve, hide from, or work around these controls.
"""

from __future__ import annotations

import re

# Full-page interstitials served instead of the site.
INTERSTITIAL_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"challenges\.cloudflare\.com|cf-challenge|cf_chl_opt|cf-turnstile-wrapper", "Cloudflare challenge"),
    (r"<title>\s*just a moment\.\.\.\s*</title>", "Cloudflare 'Just a moment' interstitial"),
    (r"attention required!\s*\|\s*cloudflare", "Cloudflare block page"),
    # Vendor scripts (js.datadome.co, PerimeterX client JS) load on normal pages too;
    # only their challenge pages/iframes mean we are actually blocked.
    (r"id=[\"']px-captcha|_pxCaptcha|px-captcha-wrapper", "PerimeterX/HUMAN bot challenge"),
    (r"captcha-delivery\.com", "DataDome CAPTCHA challenge"),
    (r"request unsuccessful\.\s*incapsula|_incapsula_resource", "Imperva/Incapsula block"),
    (r"access denied.{0,400}reference\s*#\s*[0-9a-f.]+", "Akamai 'Access Denied'"),
    (r"you have been blocked|your access to this site has been limited|unusual traffic from your", "Site-level bot block"),
    (r"verify (that )?you are (a )?human|are you a robot\??", "Human-verification prompt"),
)

# Interactive challenge widgets (visible checkbox/puzzle), as opposed to
# invisible reCAPTCHA v3 scripts that many lead forms load silently.
WIDGET_FRAME_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"recaptcha/(api2|enterprise)/bframe", "reCAPTCHA image challenge"),
    (r"recaptcha/(api2|enterprise)/anchor(?!.*size=invisible)", "reCAPTCHA checkbox"),
    (r"hcaptcha\.com/captcha|newassets\.hcaptcha\.com", "hCaptcha challenge"),
    (r"challenges\.cloudflare\.com/cdn-cgi/challenge-platform", "Cloudflare Turnstile"),
    (r"arkoselabs|funcaptcha", "Arkose/FunCaptcha"),
    (r"geo\.captcha-delivery\.com", "DataDome CAPTCHA"),
)


def detect_page_blocker(html: str, status: int | None = None) -> str | None:
    """Return a description if the whole page is a bot wall or access denial."""
    sample = (html or "")[:200_000]
    for pattern, label in INTERSTITIAL_PATTERNS:
        if re.search(pattern, sample, re.I | re.S):
            return label
    if status in (401, 403, 429):
        text_len = len(re.sub(r"<[^>]+>", " ", sample).split())
        if text_len < 400:
            return f"HTTP {status} access restriction"
    return None


def detect_challenge_widget(visible_frame_urls: list[str]) -> str | None:
    """Return a description if a *visible* CAPTCHA widget is present."""
    for url in visible_frame_urls:
        for pattern, label in WIDGET_FRAME_PATTERNS:
            if re.search(pattern, url or "", re.I):
                return label
    return None


VISIBLE_FRAMES_JS = """
() => Array.from(document.querySelectorAll('iframe')).filter(f => {
  const r = f.getBoundingClientRect();
  const s = getComputedStyle(f);
  return r.width > 30 && r.height > 30 && s.visibility !== 'hidden' && s.display !== 'none' && parseFloat(s.opacity || '1') > 0.1;
}).map(f => f.src || '')
"""


def visible_frame_urls(page) -> list[str]:
    """Collect src URLs of visible iframes across the page and its frames."""
    urls: list[str] = []
    for frame in page.frames:
        try:
            urls += frame.evaluate(VISIBLE_FRAMES_JS)
        except Exception:
            continue
    return urls


def check_page(session, page, status: int | None = None) -> str | None:
    """Combined page-level and widget-level check for a live page."""
    blocker = detect_page_blocker(session.safe_content(page), status)
    if blocker:
        return blocker
    return detect_challenge_widget(visible_frame_urls(page))
