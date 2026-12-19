"""Discover and verify a dealership's new-vehicle inventory page.

Layered strategy:
  1. Score every same-site link by anchor text, accessible name, and title.
  2. Add URL-path signals and navigation-region context.
  3. Open top candidates and verify the page actually lists vehicles.
  4. Only if nothing verifies, try inventory paths of a website platform whose
     fingerprint is observed in the homepage HTML (Layer 5 fallback).
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

from bs4 import BeautifulSoup, Tag

from text_utils import clean
from url_utils import normalize_url, same_site, url_path
from vehicle_finder import extract_vehicle_candidates, wait_for_vehicle_links

log = logging.getLogger(__name__)

TEXT_SIGNALS: tuple[tuple[str, int], ...] = (
    (r"\bnew\s+inventory\b", 60),
    (r"\bsearch\s+new\b", 55),
    (r"\bshop\s+new\b", 55),
    (r"\bbrowse\s+new\b", 55),
    (r"\bview\s+new\b", 50),
    (r"\ball\s+new\b", 45),
    (r"\bnew\s+vehicles?\b", 55),
    (r"\bnew\s+cars?\b", 50),
    (r"\bnew\s+(trucks?|suvs?|vans?)\b", 40),
    (r"\bnew\s+[a-z-]+\s+(inventory|vehicles|models)\b", 45),  # "New Toyota Inventory"
    (r"\bbrowse\s+inventory\b", 20),
    (r"\binventory\b", 12),
)
URL_SIGNALS: tuple[tuple[str, int], ...] = (
    (r"/new[-_]?inventory", 50),
    (r"searchnew", 50),
    (r"/search/new", 45),
    (r"/inventory/new\b", 45),
    (r"/new[-_]?vehicles?", 45),
    (r"/new[-_]?cars?", 40),
    (r"[?&](condition|type|status|search|listingtype|stocktype|saleclass)=new\b", 40),
    (r"/new/?$", 25),
)
NEGATIVE_SIGNALS: tuple[tuple[str, int], ...] = (
    (r"\bused\b|pre[-\s]?owned|certified|\bcpo\b", -80),
    (r"\b(service|parts|collision|tires?|accessories)\b", -40),
    (r"\b(finance|financing|credit|apply|pre-?qualif|trade|value your|appraisal)\b", -40),
    (r"\b(specials?|incentives|offers|rebates|deals)\b", -25),
    (r"\b(research|compare|showroom|build|reviews?|model info)\b", -30),
    (r"\b(careers|about|contact|directions|hours|privacy|blog|staff)\b", -40),
    (r"\b(commercial|fleet)\b", -15),
)

# Observable platform fingerprints -> that platform's standard new-inventory path.
PLATFORM_FALLBACKS: tuple[tuple[str, str, str], ...] = (
    ("Dealer.com", r"dealer\.com|ddc-|DDC\.", "/new-inventory/index.htm"),
    ("Dealer Inspire", r"dealerinspire", "/new-vehicles/"),
    ("DealerOn", r"dealeron", "/searchnew.aspx"),
    ("Dealer eProcess", r"dealereprocess|dep-cdn", "/search/new/"),
    ("Sincro/CDK", r"cdkglobal|cobalt\.com|sincro", "/VehicleSearchResults?search=new"),
)


@dataclass
class LinkCandidate:
    url: str
    score: float
    text: str = ""
    reasons: list[str] = field(default_factory=list)
    source: str = "link"


@dataclass
class InventoryVerification:
    ok: bool
    vehicle_links: int
    reasons: list[str] = field(default_factory=list)


@dataclass
class InventoryResult:
    url: str | None = None
    candidates_tried: list[str] = field(default_factory=list)
    evidence: list[str] = field(default_factory=list)
    error: str | None = None


def _accessible_text(a: Tag) -> str:
    parts = [a.get_text(" "), a.get("aria-label"), a.get("title")]
    img = a.find("img")
    if img is not None:
        parts.append(img.get("alt"))
    return clean(" ".join(p for p in parts if p))


def _in_navigation(a: Tag) -> bool:
    for parent in a.parents:
        if not isinstance(parent, Tag):
            continue
        if parent.name in ("nav", "header"):
            return True
        if parent.get("role") in ("navigation", "menubar", "menu"):
            return True
        classes = " ".join(parent.get("class") or []) + " " + (parent.get("id") or "")
        if re.search(r"\b(nav|menu|header)", classes, re.I):
            return True
    return False


def score_inventory_link(url: str, text: str, in_nav: bool = False) -> tuple[float, list[str]]:
    """Score a link as a candidate new-vehicle inventory page."""
    score = 0.0
    reasons: list[str] = []
    text_l = text.lower()
    path = url_path(url)
    path_words = re.sub(r"[/_\-.?=&]+", " ", path)

    best_text = max(((pts, pat) for pat, pts in TEXT_SIGNALS if re.search(pat, text_l)), default=None)
    if best_text:
        score += best_text[0]
        reasons.append(f"text matches {best_text[1]!r}")
    best_url = max(((pts, pat) for pat, pts in URL_SIGNALS if re.search(pat, path)), default=None)
    if best_url:
        score += best_url[0]
        reasons.append(f"path matches {best_url[1]!r}")
    for pat, pts in NEGATIVE_SIGNALS:
        if re.search(pat, text_l) or re.search(pat, path_words):
            score += pts
            reasons.append(f"negative {pat!r}")
    if in_nav and score > 0:
        score += 10
        reasons.append("in site navigation")
    return score, reasons


def extract_inventory_candidates(html: str, base_url: str, min_score: float = 30) -> list[LinkCandidate]:
    """Rank same-site links on the homepage as new-inventory candidates."""
    soup = BeautifulSoup(html or "", "lxml")
    best: dict[str, LinkCandidate] = {}
    for a in soup.find_all("a", href=True):
        url = normalize_url(a.get("href"), base_url)
        if not url or not same_site(url, base_url):
            continue
        if normalize_url(base_url) == url:
            continue
        text = _accessible_text(a)
        score, reasons = score_inventory_link(url, text, _in_navigation(a))
        cur = best.get(url)
        if cur is None or score > cur.score:
            best[url] = LinkCandidate(url, score, text[:80], reasons)
    ranked = [c for c in best.values() if c.score >= min_score]
    ranked.sort(key=lambda c: -c.score)
    return ranked


def platform_fallback_candidates(html: str, base_url: str) -> list[LinkCandidate]:
    """Layer 5: platform inventory paths, only when the platform is observed."""
    out: list[LinkCandidate] = []
    for name, fingerprint, path in PLATFORM_FALLBACKS:
        if re.search(fingerprint, html or "", re.I):
            url = normalize_url(path, base_url)
            if url:
                out.append(LinkCandidate(url, 0, name, [f"{name} platform fingerprint observed"], "platform-fallback"))
    return out


def verify_inventory_page(html: str, url: str) -> InventoryVerification:
    """Confirm a page lists multiple vehicles and is about *new* inventory."""
    soup = BeautifulSoup(html or "", "lxml")
    vehicles = extract_vehicle_candidates(html, url)
    heading_text = " ".join(clean(h.get_text(" ")) for h in soup.find_all(["h1", "h2"])[:6])
    title = clean(soup.title.string) if soup.title and soup.title.string else ""
    context = f"{url_path(url)} {title} {heading_text}".lower()
    reasons = [f"{len(vehicles)} vehicle detail links"]
    new_signal = bool(re.search(r"\bnew\b|new[-_]|searchnew|=new", context))
    used_only = bool(re.search(r"\bused\b|pre[-\s]?owned|certified", context)) and not new_signal
    if new_signal:
        reasons.append("'new' in URL/title/heading")
    if used_only:
        reasons.append("page appears to be used/pre-owned inventory")
    ok = (len(vehicles) >= 2 and new_signal) or (len(vehicles) >= 3 and not used_only and not new_signal)
    if ok and not new_signal:
        reasons.append("accepted on listing structure (no explicit 'new' label)")
    return InventoryVerification(ok and not used_only, len(vehicles), reasons)


def find_inventory_page(session, page, homepage_url: str, homepage_html: str) -> InventoryResult:
    """Open ranked candidates until one verifies as new-vehicle inventory."""
    result = InventoryResult()
    candidates = extract_inventory_candidates(homepage_html, homepage_url)
    known = {c.url for c in candidates}
    candidates += [c for c in platform_fallback_candidates(homepage_html, homepage_url) if c.url not in known]
    if not candidates:
        result.error = "No new-inventory links found on homepage"
        return result
    for c in candidates[:5]:
        log.info("Inventory candidate %.0f %s %s", c.score, c.url, c.reasons)

    limit = session.settings.max_inventory_candidates
    for cand in candidates[:limit]:
        result.candidates_tried.append(cand.url)
        nav = session.goto(page, cand.url)
        if not nav.ok:
            log.warning("Inventory candidate failed to load: %s (%s)", cand.url, nav.error)
            continue
        if nav.status and nav.status >= 400:
            log.info("Inventory candidate returned HTTP %s: %s", nav.status, cand.url)
            continue
        wait_for_vehicle_links(session, page, session.settings.render_wait_s)
        check = verify_inventory_page(session.safe_content(page), page.url)
        log.info("Verify %s -> %s (%s)", page.url, check.ok, "; ".join(check.reasons))
        if check.ok:
            result.url = page.url
            result.evidence = [f"{cand.source} score {cand.score:.0f}: {', '.join(cand.reasons)}"] + check.reasons
            return result
    result.error = f"None of {len(result.candidates_tried)} inventory candidates verified as new-vehicle inventory"
    return result
