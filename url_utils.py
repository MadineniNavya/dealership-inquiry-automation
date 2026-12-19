"""URL validation, normalization, and same-site checks."""

from __future__ import annotations

import ipaddress
import re
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

TRACKING_PARAMS = frozenset(
    {
        "utm_source",
        "utm_medium",
        "utm_campaign",
        "utm_term",
        "utm_content",
        "gclid",
        "fbclid",
        "msclkid",
        "dclid",
        "_ga",
        "_gl",
        "mc_cid",
        "mc_eid",
    }
)

_HOST_RE = re.compile(r"^[a-z0-9.-]+$", re.I)


class InvalidURLError(ValueError):
    """Raised when a user-supplied homepage URL is unusable."""


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def validate_homepage_url(raw: str) -> str:
    """Validate a homepage URL from the command line and return it normalized.

    A missing scheme defaults to https. Only http/https are accepted.
    """
    if raw is None or not raw.strip():
        raise InvalidURLError("URL is empty")
    candidate = raw.strip()
    if "://" not in candidate:
        candidate = "https://" + candidate
    parts = urlsplit(candidate)
    if parts.scheme.lower() not in ("http", "https"):
        raise InvalidURLError(f"Unsupported scheme {parts.scheme!r}; use http or https")
    host = parts.hostname or ""
    if not host or not _HOST_RE.match(host):
        raise InvalidURLError(f"Invalid host in URL {raw!r}")
    if host != "localhost" and not _is_ip(host) and "." not in host:
        raise InvalidURLError(f"Host {host!r} is not a fully qualified domain")
    if host.startswith(".") or host.endswith(".") or ".." in host:
        raise InvalidURLError(f"Malformed host {host!r}")
    normalized = normalize_url(candidate)
    if normalized is None:
        raise InvalidURLError(f"Could not normalize URL {raw!r}")
    return normalized


def normalize_url(url: str | None, base: str | None = None) -> str | None:
    """Return a canonical absolute http(s) URL, or None for non-navigable links.

    - Resolves relative links against ``base``.
    - Lower-cases scheme and host, drops default ports, credentials and fragments.
    - Removes tracking query parameters; keeps the rest in original order.
    - Collapses duplicate slashes in the path.
    """
    if url is None:
        return None
    url = url.strip()
    if not url or url.startswith("#"):
        return None
    lowered = url.lower()
    if lowered.startswith(("javascript:", "mailto:", "tel:", "sms:", "data:", "about:")):
        return None
    if base:
        url = urljoin(base, url)
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        return None
    host = (parts.hostname or "").lower()
    if not host:
        return None
    try:
        port = parts.port
    except ValueError:
        return None
    netloc = host
    if port and not ((scheme == "http" and port == 80) or (scheme == "https" and port == 443)):
        netloc = f"{host}:{port}"
    path = re.sub(r"/{2,}", "/", parts.path or "/")
    query_pairs = [
        (k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k.lower() not in TRACKING_PARAMS
    ]
    query = urlencode(query_pairs, doseq=True)
    return urlunsplit((scheme, netloc, path, query, ""))


def site_root(host: str) -> str:
    """Strip a leading ``www.`` so www/non-www count as the same site."""
    host = host.lower()
    return host[4:] if host.startswith("www.") else host


def same_site(url: str, reference: str) -> bool:
    """True if ``url`` is on the reference host or one of its subdomains."""
    a = urlsplit(url).hostname or ""
    b = urlsplit(reference).hostname or ""
    if not a or not b:
        return False
    ra, rb = site_root(a), site_root(b)
    return ra == rb or ra.endswith("." + rb) or rb.endswith("." + ra)


def url_path(url: str) -> str:
    """Lower-cased path plus query, used for pattern matching."""
    parts = urlsplit(url)
    return (parts.path + ("?" + parts.query if parts.query else "")).lower()


def dedupe_preserve_order(urls: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for u in urls:
        if u not in seen:
            seen.add(u)
            out.append(u)
    return out
