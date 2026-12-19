from inventory_finder import (
    extract_inventory_candidates,
    platform_fallback_candidates,
    score_inventory_link,
    verify_inventory_page,
)


def test_new_inventory_ranked_first(load_fixture):
    cands = extract_inventory_candidates(load_fixture("homepage_standard.html"), "https://samplemotors.com/")
    assert cands[0].url == "https://samplemotors.com/new-inventory/index.htm"
    urls = [c.url for c in cands]
    assert not any("used" in u or "certified" in u or "service" in u or "finance" in u for u in urls)
    # tracking-param duplicate collapsed into one candidate
    assert urls.count("https://samplemotors.com/new-inventory/index.htm") == 1


def test_dropdown_shop_new_found(load_fixture):
    cands = extract_inventory_candidates(load_fixture("homepage_dropdown.html"), "https://bravohonda.com/")
    assert cands[0].url == "https://bravohonda.com/new-vehicles/"
    assert all("used" not in c.url for c in cands)


def test_no_candidates_when_absent(load_fixture):
    assert extract_inventory_candidates(load_fixture("homepage_no_inventory.html"), "https://x.com/") == []


def test_scoring_order():
    new_inv, _ = score_inventory_link("https://d.com/new-inventory/", "New Inventory", in_nav=True)
    specials, _ = score_inventory_link("https://d.com/new-specials/", "New Vehicle Specials")
    used, _ = score_inventory_link("https://d.com/used-inventory/", "Used Inventory")
    cpo, _ = score_inventory_link("https://d.com/cpo/", "Certified Pre-Owned")
    assert new_inv > specials > 0 > used
    assert cpo < 0


def test_url_only_signal():
    score, reasons = score_inventory_link("https://d.com/searchnew.aspx", "")
    assert score >= 30 and any("searchnew" in r for r in reasons)


def test_verify_inventory_page(load_fixture):
    ok = verify_inventory_page(load_fixture("inventory_new.html"), "https://samplemotors.com/new-inventory/index.htm")
    assert ok.ok and ok.vehicle_links == 3
    used = verify_inventory_page(load_fixture("inventory_used.html"), "https://samplemotors.com/used-inventory/index.htm")
    assert not used.ok
    home = verify_inventory_page(load_fixture("homepage_standard.html"), "https://samplemotors.com/")
    assert not home.ok


def test_platform_fallback_requires_fingerprint():
    assert platform_fallback_candidates("<html>plain</html>", "https://d.com/") == []
    fb = platform_fallback_candidates('<script src="https://cdn.dealerinspire.com/x.js"></script>', "https://d.com/")
    assert fb and fb[0].url == "https://d.com/new-vehicles/"
