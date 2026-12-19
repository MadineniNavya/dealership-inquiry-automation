"""Identify, rank, open, and describe a vehicle details page (VDP).

Pure scoring/parsing functions are separated from the Playwright wrapper so
they can be unit-tested against static HTML fixtures.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup, Tag

from text_utils import clean
from url_utils import normalize_url, same_site, url_path

log = logging.getLogger(__name__)

VIN_CHARS_RE = re.compile(r"(?<![A-Za-z0-9])([A-HJ-NPR-Za-hj-npr-z0-9]{17})(?![A-Za-z0-9])")
YEAR_RE = re.compile(r"(?<!\d)(19[89]\d|20[0-3]\d)(?!\d)")

_VIN_TRANSLIT = {
    **{str(d): d for d in range(10)},
    "A": 1, "B": 2, "C": 3, "D": 4, "E": 5, "F": 6, "G": 7, "H": 8,
    "J": 1, "K": 2, "L": 3, "M": 4, "N": 5, "P": 7, "R": 9,
    "S": 2, "T": 3, "U": 4, "V": 5, "W": 6, "X": 7, "Y": 8, "Z": 9,
}
_VIN_WEIGHTS = (8, 7, 6, 5, 4, 3, 2, 10, 0, 9, 8, 7, 6, 5, 4, 3, 2)

VDP_PATH_PATTERNS: tuple[tuple[str, int, str], ...] = (
    (r"/vehicle[-_]?details?/", 30, "vehicle-details path"),
    (r"vehicledetails|/vdp/|[?&]vdp|/viewdetails", 30, "VDP path marker"),
    (r"/inventory/(new|used|certified)?-?[a-z0-9-]*\d{4}[a-z0-9-]*", 20, "inventory item slug"),
    (r"/(new|used)/[a-z0-9-]+/\d{4}-[a-z0-9-]+", 25, "platform VDP slug"),
    (r"/auto/[a-z0-9-]+", 20, "auto slug"),
    (r"/detail", 15, "detail path"),
)
LISTING_PATH_PATTERNS = (
    r"/new[-_]?(inventory|vehicles?|cars?)/?(index\.html?)?$",
    r"/used[-_]?(inventory|vehicles?|cars?)/?(index\.html?)?$",
    r"/search(new|used)\.aspx$",
    r"/search/(new|used)/?$",
    r"/inventory/?$",
)
FILTER_QUERY_KEYS = {
    "make", "model", "year", "trim", "body", "bodystyle", "sort", "sortby", "page", "pt", "start",
    "view", "compare", "type", "condition", "search", "limit", "price", "color", "fueltype",
}
NEGATIVE_TEXT = re.compile(
    r"\b(compare|save|share|print|payment|calculator|build|trade|pre-?qual|apply|finance|"
    r"financing|lease special|filter|sort|next|previous|clear|reset|map|directions)\b",
    re.I,
)
DETAIL_TEXT = re.compile(r"\b(view|more|see|vehicle)\s+(details?|vehicle|info)\b|\bdetails\b", re.I)
UNAVAILABLE_TEXT = re.compile(r"\b(sold|sale pending|pending sale|in transit|coming soon|on order|in production)\b", re.I)


@dataclass
class VehicleCandidate:
    url: str
    score: float
    text: str = ""
    reasons: list[str] = field(default_factory=list)
    order: int = 0
    anchor_count: int = 1


# --------------------------------------------------------------------------- VINs
def vin_check_digit_valid(vin: str) -> bool:
    """North American VIN check digit (position 9)."""
    vin = vin.upper()
    if len(vin) != 17:
        return False
    try:
        total = sum(_VIN_TRANSLIT[c] * w for c, w in zip(vin, _VIN_WEIGHTS))
    except KeyError:
        return False
    remainder = total % 11
    expected = "X" if remainder == 10 else str(remainder)
    return vin[8] == expected


def is_plausible_vin(token: str) -> bool:
    if len(token) != 17 or not VIN_CHARS_RE.fullmatch(token):
        return False
    digits = sum(c.isdigit() for c in token)
    letters = sum(c.isalpha() for c in token)
    # Real VINs end in serial digits and mix letters and numbers.
    return digits >= 5 and letters >= 2 and token[-4:].isdigit()


def find_vins(text: str) -> list[str]:
    return [m.group(1).upper() for m in VIN_CHARS_RE.finditer(text or "") if is_plausible_vin(m.group(1))]


# --------------------------------------------------------------------------- scoring
def is_listing_url(url: str) -> bool:
    path = urlsplit(url).path.lower()
    return any(re.search(p, path) for p in LISTING_PATH_PATTERNS)


def score_vehicle_link(url: str, text: str, card_text: str = "", inventory_url: str | None = None) -> tuple[float, list[str]]:
    """Score how likely a link points to a single-vehicle details page."""
    reasons: list[str] = []
    score = 0.0
    if inventory_url and normalize_url(url) == normalize_url(inventory_url):
        return -100, ["same as inventory page"]
    path = url_path(url)
    parts = urlsplit(url)
    text_l = clean(text).lower()

    vins = find_vins(parts.path + " " + parts.query)
    if vins:
        if vin_check_digit_valid(vins[0]):
            score += 60
            reasons.append("valid VIN in URL")
        else:
            score += 35
            reasons.append("VIN-like token in URL")

    for pattern, pts, why in VDP_PATH_PATTERNS:
        if re.search(pattern, path):
            score += pts
            reasons.append(why)
            break

    if YEAR_RE.search(parts.path):
        score += 15
        reasons.append("model year in path")
    if YEAR_RE.search(text_l) and len(text_l) < 120:
        score += 20
        reasons.append("model year in link text")
    if DETAIL_TEXT.search(text_l):
        score += 20
        reasons.append("details link text")

    if is_listing_url(url):
        score -= 40
        reasons.append("listing/category URL")
    query_keys = {k.lower() for k in parse_qs(parts.query)}
    if query_keys & FILTER_QUERY_KEYS and not vins:
        score -= 30
        reasons.append("filter/sort query")
    if NEGATIVE_TEXT.search(text_l):
        score -= 40
        reasons.append("non-vehicle action text")
    if re.search(r"/(used|pre-?owned|certified)[/-]", path):
        score -= 30
        reasons.append("used-vehicle path")
    if card_text:
        if UNAVAILABLE_TEXT.search(card_text):
            score -= 15
            reasons.append("listing marked unavailable/in transit")
        if "$" in card_text:
            score += 5
            reasons.append("price shown on card")
    return score, reasons


def _card_text(anchor: Tag) -> str:
    """Text of the nearest ancestor that looks like a single listing card."""
    node: Tag | None = anchor
    for _ in range(5):
        node = node.parent if node is not None else None
        if node is None or not isinstance(node, Tag):
            break
        txt = clean(node.get_text(" "))
        if 30 <= len(txt) <= 700:
            return txt
        if len(txt) > 700:
            break
    return ""


def extract_vehicle_candidates(html: str, page_url: str, min_score: float = 40) -> list[VehicleCandidate]:
    """Rank same-site links on an inventory page by VDP likelihood."""
    soup = BeautifulSoup(html or "", "lxml")
    by_url: dict[str, VehicleCandidate] = {}
    for order, a in enumerate(soup.find_all("a", href=True)):
        url = normalize_url(a.get("href"), page_url)
        if not url or not same_site(url, page_url):
            continue
        text = clean(" ".join(filter(None, [a.get_text(" "), a.get("aria-label"), a.get("title")])))
        score, reasons = score_vehicle_link(url, text, _card_text(a), page_url)
        existing = by_url.get(url)
        if existing is None:
            by_url[url] = VehicleCandidate(url, score, text[:120], reasons, order)
        else:
            existing.anchor_count += 1
            if score > existing.score:
                existing.score, existing.reasons, existing.text = score, reasons, text[:120] or existing.text
    ranked = []
    for c in by_url.values():
        c.score += min(15, 5 * (c.anchor_count - 1))  # image + title + button all link to a VDP
        if c.score >= min_score:
            ranked.append(c)
    ranked.sort(key=lambda c: (-c.score, c.order))
    return ranked


# --------------------------------------------------------------------------- VDP parsing
def _iter_jsonld(soup: BeautifulSoup):
    for script in soup.find_all("script", type=lambda t: t and "ld+json" in t.lower()):
        try:
            data = json.loads(script.string or "")
        except (json.JSONDecodeError, TypeError):
            continue
        stack = [data]
        while stack:
            item = stack.pop()
            if isinstance(item, list):
                stack.extend(item)
            elif isinstance(item, dict):
                yield item
                if "@graph" in item:
                    stack.append(item["@graph"])
                for key in ("itemOffered", "mainEntity", "offers"):
                    if isinstance(item.get(key), (dict, list)):
                        stack.append(item[key])


def extract_vehicle_info(html: str, url: str) -> dict:
    """Pull VIN, stock number, title, year/make/model from a VDP."""
    soup = BeautifulSoup(html or "", "lxml")
    info: dict = {}
    for item in _iter_jsonld(soup):
        types = item.get("@type")
        types = types if isinstance(types, list) else [types]
        if not any(t in ("Vehicle", "Car", "Product", "MotorizedBicycle") for t in types if isinstance(t, str)):
            continue
        vin = item.get("vehicleIdentificationNumber") or item.get("sku")
        if isinstance(vin, str) and is_plausible_vin(vin.strip()):
            info.setdefault("vin", vin.strip().upper())
        if item.get("name"):
            info.setdefault("title", clean(str(item["name"])))
        year = item.get("vehicleModelDate") or item.get("modelDate") or item.get("productionDate")
        if year and YEAR_RE.search(str(year)):
            info.setdefault("year", YEAR_RE.search(str(year)).group(1))
        brand = item.get("brand") or item.get("manufacturer")
        if isinstance(brand, dict):
            brand = brand.get("name")
        if isinstance(brand, str):
            info.setdefault("make", clean(brand))
        model = item.get("model")
        if isinstance(model, dict):
            model = model.get("name")
        if isinstance(model, str):
            info.setdefault("model", clean(model))
        offers = item.get("offers")
        if isinstance(offers, dict) and offers.get("price"):
            info.setdefault("price", str(offers["price"]))
        info["source"] = "json-ld"

    h1 = soup.find("h1")
    if h1 and clean(h1.get_text(" ")):
        info.setdefault("title", clean(h1.get_text(" "))[:150])
    elif soup.title and soup.title.string:
        info.setdefault("title", clean(soup.title.string)[:150])

    text = clean(soup.get_text(" "))
    if "vin" not in info:
        m = re.search(r"\bVIN\b\s*(?:#|number|no\.?)?\s*[:#]?\s*([A-HJ-NPR-Z0-9]{17})\b", text, re.I)
        if m and is_plausible_vin(m.group(1)):
            info["vin"] = m.group(1).upper()
        else:
            url_vins = find_vins(urlsplit(url).path)
            if url_vins:
                info["vin"] = url_vins[0]
    m = re.search(r"\bStock\s*(?:#|number|no\.?)?\s*[:#]?\s*([A-Z0-9][A-Z0-9-]{2,19})\b", text, re.I)
    if m and m.group(1).lower() not in ("number", "status"):
        info["stock_number"] = m.group(1)
    title = info.get("title", "")
    if "year" not in info:
        ym = YEAR_RE.search(title)
        if ym:
            info["year"] = ym.group(1)
    if "make" not in info and info.get("year") and title:
        after = title.split(info["year"], 1)[-1].split()
        if after:
            info["make"] = after[0]
            if len(after) > 1 and "model" not in info:
                info["model"] = after[1]
    return info


def looks_like_vdp(html: str, url: str) -> tuple[bool, list[str]]:
    """Check a loaded page is plausibly a single-vehicle details page."""
    info = extract_vehicle_info(html, url)
    reasons: list[str] = []
    if info.get("vin"):
        reasons.append(f"VIN {info['vin']}")
    if info.get("stock_number"):
        reasons.append(f"stock {info['stock_number']}")
    if info.get("year") and info.get("title"):
        reasons.append(f"title '{info['title'][:60]}'")
    ok = bool(info.get("vin")) or (bool(info.get("year")) and bool(info.get("stock_number")))
    return ok, reasons


# --------------------------------------------------------------------------- browser workflow
@dataclass
class VehicleSelection:
    url: str | None = None
    info: dict = field(default_factory=dict)
    candidates_tried: list[str] = field(default_factory=list)
    evidence: list[str] = field(default_factory=list)
    error: str | None = None


def wait_for_vehicle_links(session, page, timeout_s: float) -> list[VehicleCandidate]:
    """Poll the rendered DOM until vehicle links appear (JS-rendered inventory)."""
    import time

    deadline = time.monotonic() + timeout_s
    scrolled = False
    candidates: list[VehicleCandidate] = []
    while True:
        candidates = extract_vehicle_candidates(session.safe_content(page), page.url)
        if len(candidates) >= 1 and (scrolled or len(candidates) >= 3):
            return candidates
        if time.monotonic() >= deadline:
            return candidates
        if not scrolled:
            session.scroll_through(page)
            scrolled = True
        page.wait_for_timeout(1000)


def select_vehicle(session, page, inventory_url: str) -> VehicleSelection:
    """Pick the best-ranked vehicle on the inventory page and open its VDP."""
    result = VehicleSelection()
    candidates = wait_for_vehicle_links(session, page, session.settings.render_wait_s)
    if not candidates:
        result.error = "No vehicle detail links found on inventory page"
        return result
    log.info("Found %d vehicle link candidates; top: %s (%.0f)", len(candidates), candidates[0].url, candidates[0].score)
    for cand in candidates[: session.settings.max_vehicle_candidates]:
        result.candidates_tried.append(cand.url)
        nav = session.goto(page, cand.url)
        if not nav.ok:
            log.warning("Could not open vehicle page %s: %s", cand.url, nav.error)
            continue
        html = session.safe_content(page)
        ok, reasons = looks_like_vdp(html, page.url)
        if ok:
            result.url = page.url
            result.info = extract_vehicle_info(html, page.url)
            result.evidence = [f"link score {cand.score:.0f}: {', '.join(cand.reasons)}"] + reasons
            return result
        log.info("Rejected %s as VDP (no VIN/stock evidence)", cand.url)
    result.error = f"None of {len(result.candidates_tried)} candidate links looked like a vehicle details page"
    return result
