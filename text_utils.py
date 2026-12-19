"""Small text helpers shared by the discovery and confirmation modules."""

from __future__ import annotations

import re

_CAMEL_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")


def clean(text: str | None) -> str:
    """Collapse whitespace and trim."""
    return re.sub(r"\s+", " ", text or "").strip()


def tokenize_attr(value: str | None) -> str:
    """Turn ``contact_firstName-input`` into ``contact first name input``."""
    if not value:
        return ""
    value = _CAMEL_RE.sub(" ", value)
    value = re.sub(r"[_\-\[\].:/]+", " ", value)
    return clean(value).lower()


def normalize_lines(text: str | None) -> list[str]:
    """Split visible page text into normalized, non-empty lines."""
    lines = []
    for raw in (text or "").splitlines():
        line = clean(raw).lower()
        if line:
            lines.append(line)
    return lines
