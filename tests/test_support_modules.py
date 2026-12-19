from blockers import detect_challenge_widget, detect_page_blocker
from config import Status
from result_reporter import RunReport, format_summary, save_report
from zip_finder import ZipCandidate, choose_zip, find_contact_page_url, find_zip_candidates


def test_zip_from_jsonld_and_footer(load_fixture):
    zip_code, why = choose_zip(find_zip_candidates(load_fixture("homepage_standard.html")))
    assert zip_code == "01810" and "json-ld" in why


def test_zip_from_footer_text_only(load_fixture):
    zip_code, _ = choose_zip(find_zip_candidates(load_fixture("homepage_dropdown.html")))
    assert zip_code == "03060"


def test_zip_never_invented_and_ties_refused(load_fixture):
    assert choose_zip(find_zip_candidates(load_fixture("homepage_no_inventory.html")))[0] is None
    tie = [ZipCandidate("01810", "footer address", 4), ZipCandidate("03060", "footer address", 4)]
    zip_code, why = choose_zip(tie)
    assert zip_code is None and "ambiguous" in why


def test_phone_numbers_not_mistaken_for_zip():
    assert find_zip_candidates("<footer>Call 978-555-0100 or 1-800-555-1212. Open 9-5.</footer>") == []


def test_contact_page_link(load_fixture):
    assert find_contact_page_url(load_fixture("homepage_standard.html"), "https://samplemotors.com/") == "https://samplemotors.com/contact-us/"


def test_blocker_detection():
    assert detect_page_blocker("<html><title>Just a moment...</title></html>")
    assert detect_page_blocker("<div id='px-captcha'></div>")
    assert detect_page_blocker("<html>Forbidden</html>", status=403)
    # Vendor scripts alone are not a block (live false positive on a dealer homepage)
    assert detect_page_blocker("<html><script src='https://js.datadome.co/tags.js'></script><h1>Shop New</h1></html>") is None
    assert detect_page_blocker("<html><iframe src='https://geo.captcha-delivery.com/captcha/?initialCid=x'></iframe></html>")
    assert detect_page_blocker("<html><h1>Welcome</h1><script src='https://www.google.com/recaptcha/api.js?render=abc'></script></html>") is None
    assert detect_challenge_widget(["https://www.google.com/recaptcha/api2/anchor?k=x&size=normal"])
    assert detect_challenge_widget(["https://www.google.com/recaptcha/api2/anchor?k=x&size=invisible"]) is None
    assert detect_challenge_widget(["https://newassets.hcaptcha.com/captcha/v1/abc"])


def test_report_roundtrip(tmp_path):
    r = RunReport(homepage_url="https://dealer.example.com/", status=Status.CONFIRMED,
                  confirmation_evidence=["acknowledgement text: 'thank you'"])
    path = save_report(r, tmp_path)
    import json
    data = json.loads(path.read_text())
    for key in ("timestamp", "homepage_url", "inventory_url", "vehicle_url", "vehicle", "form_found",
                "required_fields_completed", "submission_attempted", "status", "confirmation_evidence",
                "errors", "blocker", "duration_seconds"):
        assert key in data
    assert path.name.startswith("dealer.example.com_")
    assert "RESULT: CONFIRMED" in format_summary(r)
