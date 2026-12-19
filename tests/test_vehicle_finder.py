from vehicle_finder import (
    extract_vehicle_candidates,
    extract_vehicle_info,
    is_plausible_vin,
    looks_like_vdp,
    score_vehicle_link,
    vin_check_digit_valid,
)

INV = "https://samplemotors.com/new-inventory/index.htm"


def test_vin_checks():
    assert vin_check_digit_valid("4T1G11AK8SU123456")
    assert not vin_check_digit_valid("4T1G11AK0SU123456")
    assert is_plausible_vin("4T1G11AK0SU123456")
    assert not is_plausible_vin("toyota-camry-hybr")
    assert not is_plausible_vin("ABCDEFGHJKLMNPRST")


def test_candidates_rank_vdps_and_skip_filters(load_fixture):
    cands = extract_vehicle_candidates(load_fixture("inventory_new.html"), INV)
    urls = [c.url for c in cands]
    assert len(cands) == 3
    assert all("/new/Toyota/2025-" in u for u in urls)
    assert not any("make=" in u or "sort=" in u or "page=" in u or "payment" in u for u in urls)
    # In-transit vehicle ranks below the in-stock ones
    assert "4T1G11AKXSU654321" in urls[-1]


def test_listing_and_filter_links_score_low():
    s_listing, _ = score_vehicle_link(INV + "?make=Toyota", "Toyota (40)", inventory_url=INV)
    s_vdp, _ = score_vehicle_link("https://samplemotors.com/vehicle-details/2025-toyota-rav4-xle", "2025 Toyota RAV4 XLE")
    assert s_listing < 40 <= s_vdp


def test_extract_info_jsonld(load_fixture):
    info = extract_vehicle_info(load_fixture("vdp_jsonld.html"), "https://x.com/new/a.htm")
    assert info["vin"] == "4T1G11AK8SU123456"
    assert info["year"] == "2025" and info["make"] == "Toyota" and info["model"] == "Camry"
    assert info["stock_number"] == "T12345"


def test_extract_info_text_only(load_fixture):
    html = load_fixture("vdp_text_only.html")
    info = extract_vehicle_info(html, "https://x.com/inventory/123")
    assert info["vin"] == "7FARS4H52SE012345"
    assert info["stock_number"] == "H9981"
    assert info["year"] == "2025" and info["make"] == "Honda"
    ok, _ = looks_like_vdp(html, "https://x.com/inventory/123")
    assert ok


def test_homepage_is_not_vdp(load_fixture):
    ok, _ = looks_like_vdp(load_fixture("homepage_standard.html"), "https://samplemotors.com/")
    assert not ok
