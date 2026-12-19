import pytest

from url_utils import InvalidURLError, normalize_url, same_site, validate_homepage_url


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("https://www.Example-Motors.com", "https://www.example-motors.com/"),
        ("example-motors.com", "https://example-motors.com/"),
        ("http://example.com:80/path//to/", "http://example.com/path/to/"),
        ("https://example.com/?utm_source=x&a=1#top", "https://example.com/?a=1"),
        ("http://localhost:8000", "http://localhost:8000/"),
    ],
)
def test_validate_and_normalize(raw, expected):
    assert validate_homepage_url(raw) == expected


@pytest.mark.parametrize("raw", ["", "   ", "ftp://example.com", "https://", "notadomain", "https://exa mple.com", "https://bad..com"])
def test_invalid_urls_rejected(raw):
    with pytest.raises(InvalidURLError):
        validate_homepage_url(raw)


def test_normalize_relative_and_non_navigable():
    base = "https://dealer.com/new-inventory/index.htm"
    assert normalize_url("../used/", base) == "https://dealer.com/used/"
    assert normalize_url("/new/Toyota/x.htm?gclid=1", base) == "https://dealer.com/new/Toyota/x.htm"
    for bad in ("#", "javascript:void(0)", "mailto:a@b.com", "tel:5551234", None, ""):
        assert normalize_url(bad, base) is None


def test_duplicate_links_normalize_identically():
    a = normalize_url("https://Dealer.com/new-inventory/index.htm#results")
    b = normalize_url("/new-inventory/index.htm?utm_campaign=x", "https://dealer.com/")
    assert a == b


def test_same_site():
    assert same_site("https://www.dealer.com/a", "https://dealer.com/")
    assert same_site("https://inventory.dealer.com/a", "https://www.dealer.com/")
    assert not same_site("https://facebook.com/dealer", "https://dealer.com/")
    assert not same_site("https://notdealer.com/", "https://dealer.com/")
