"""Find the dealership's own ZIP code from structured data or its address text.

Never invents a ZIP. If evidence is missing or conflicting, returns None with
a reason so the caller can report the required field as unavailable.
"""

from __future__ import annotations

import json
import logging
import re
from collections import Counter
from dataclasses import dataclass

from bs4 import BeautifulSoup

from text_utils import clean
from url_utils import normalize_url, same_site

log = logging.getLogger(__name__)

US_STATES = (
    "AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY "
    "NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY PR"
).split()
_STATE_ALT = "|".join(US_STATES)
ADDRESS_ZIP_RE = re.compile(rf"[A-Za-z][A-Za-z .'-]{{1,40}},?\s+(?:{_STATE_ALT})\.?,?\s+(\d{{5}})(?:-\d{{4}})?\b")
ZIP_ONLY_RE = re.compile(r"^\s*(\d{5})(?:-\d{4})?\s*$")

DEALER_TYPES = {"AutoDealer", "AutomotiveBusiness", "LocalBusiness", "Organization", "AutoRepair", "Store"}

# Evidence weights: structured data beats free text.
W_JSONLD = 10
W_MICRODATA = 8
W_ADDRESS_TAG = 6
W_FOOTER_TEXT = 4
W_BODY_TEXT = 2


@dataclass
class ZipCandidate:
    zip: str
    source: str
    weight: int


def _jsonld_zips(soup: BeautifulSoup) -> list[ZipCandidate]:
    out: list[ZipCandidate] = []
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
                continue
            if not isinstance(item, dict):
                continue
            types = item.get("@type")
            types = set(types if isinstance(types, list) else [types])
            addr = item.get("address")
            if types & DEALER_TYPES and addr:
                for a in addr if isinstance(addr, list) else [addr]:
                    if isinstance(a, dict):
                        m = ZIP_ONLY_RE.match(str(a.get("postalCode", "")))
                        if m:
                            out.append(ZipCandidate(m.group(1), "json-ld address", W_JSONLD))
            for v in item.values():
                if isinstance(v, (dict, list)):
                    stack.append(v)
    return out


def find_zip_candidates(html: str) -> list[ZipCandidate]:
    soup = BeautifulSoup(html or "", "lxml")
    out = _jsonld_zips(soup)
    for el in soup.select("[itemprop=postalCode]"):
        m = ZIP_ONLY_RE.match(el.get("content") or el.get_text())
        if m:
            out.append(ZipCandidate(m.group(1), "microdata postalCode", W_MICRODATA))
    for el in soup.find_all("address"):
        for m in ADDRESS_ZIP_RE.finditer(clean(el.get_text(" "))):
            out.append(ZipCandidate(m.group(1), "<address> element", W_ADDRESS_TAG))
    footers = soup.find_all("footer") + soup.select("[class*=footer i], [id*=footer i]")
    footer_text = " ".join(clean(f.get_text(" ")) for f in footers)
    for m in ADDRESS_ZIP_RE.finditer(footer_text):
        out.append(ZipCandidate(m.group(1), "footer address", W_FOOTER_TEXT))
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    for m in ADDRESS_ZIP_RE.finditer(clean(soup.get_text(" "))):
        out.append(ZipCandidate(m.group(1), "page address text", W_BODY_TEXT))
    return out


def choose_zip(candidates: list[ZipCandidate]) -> tuple[str | None, str]:
    """Pick the ZIP with the strongest evidence; refuse ties between different ZIPs."""
    if not candidates:
        return None, "no dealership address/ZIP found"
    totals: Counter[str] = Counter()
    sources: dict[str, set[str]] = {}
    for c in candidates:
        totals[c.zip] += c.weight
        sources.setdefault(c.zip, set()).add(c.source)
    ranked = totals.most_common()
    if len(ranked) > 1 and ranked[0][1] == ranked[1][1]:
        return None, f"ambiguous: ZIPs {ranked[0][0]} and {ranked[1][0]} have equal evidence"
    best = ranked[0][0]
    return best, f"{best} from {', '.join(sorted(sources[best]))}"


def find_contact_page_url(html: str, base_url: str) -> str | None:
    soup = BeautifulSoup(html or "", "lxml")
    best: tuple[int, str] | None = None
    for a in soup.find_all("a", href=True):
        url = normalize_url(a["href"], base_url)
        if not url or not same_site(url, base_url):
            continue
        text = clean(a.get_text(" ")).lower()
        score = 0
        if re.search(r"\bcontact( us)?\b", text):
            score += 2
        if re.search(r"\b(hours|directions|location)\b", text):
            score += 1
        if re.search(r"contact|directions|hours", url.lower()):
            score += 1
        if score and (best is None or score > best[0]):
            best = (score, url)
    return best[1] if best else None


def discover_dealer_zip(session, html_sources: list[tuple[str, str]], homepage_url: str) -> tuple[str | None, str]:
    """Search already-loaded pages first (VDP, homepage), then the contact page.

    ``html_sources`` is a list of (label, html). The contact page is opened in
    a separate tab so the inquiry form on the current page is not disturbed.
    """
    all_candidates: list[ZipCandidate] = []
    for label, html in html_sources:
        found = find_zip_candidates(html)
        log.debug("ZIP candidates from %s: %s", label, found)
        all_candidates += found
    zip_code, reason = choose_zip(all_candidates)
    if zip_code:
        return zip_code, reason

    homepage_html = next((h for label, h in html_sources if label == "homepage"), "")
    contact_url = find_contact_page_url(homepage_html, homepage_url)
    if contact_url and session.context is not None:
        tab = session.context.new_page()
        try:
            nav = session.goto(tab, contact_url)
            if nav.ok:
                all_candidates += find_zip_candidates(session.safe_content(tab))
                zip_code, reason = choose_zip(all_candidates)
                if zip_code:
                    return zip_code, reason + " (contact page)"
        finally:
            tab.close()
    return None, reason
