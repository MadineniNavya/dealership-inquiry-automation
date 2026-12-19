import pytest

from config import Status
from confirmation import (
    NetworkEvent,
    SubmissionObservation,
    classify_outcome,
    evaluate_response_body,
    find_error_lines,
    find_success_lines,
    new_lines,
    request_carries_lead,
)

BEFORE = "New 2025 Toyota Camry\nFirst Name\nLast Name\nEmail\nSubmit\nThank you for visiting Sample Motors!"


@pytest.mark.parametrize("text", [
    "Thank you for your inquiry!",
    "Thanks, Test! We've received your request.",
    "Your request has been submitted successfully.",
    "Your message was sent.",
    "A sales associate will contact you shortly.",
    "We will be in touch soon.",
    "Thank you",
])
def test_success_phrases(text):
    assert find_success_lines(new_lines("", text))


@pytest.mark.parametrize("text", [
    "Sorry, there was an error submitting your request. Please try again.",
    "Email is required",
    "Please enter a valid phone number",
    "Unable to submit the form",
])
def test_error_phrases(text):
    lines = new_lines("", text)
    assert find_error_lines(lines) and not find_success_lines(lines)


def test_static_thank_you_text_is_not_evidence():
    obs = SubmissionObservation(before_text=BEFORE, after_text=BEFORE)
    assert classify_outcome(obs).status == Status.UNCONFIRMED


def test_new_thank_you_confirms():
    obs = SubmissionObservation(before_text=BEFORE, after_text=BEFORE + "\nThank you! Your inquiry has been received.")
    res = classify_outcome(obs)
    assert res.status == Status.CONFIRMED
    assert "inquiry has been received" in res.evidence[0]


def test_form_disappearing_or_navigation_alone_is_unconfirmed():
    obs = SubmissionObservation(before_text=BEFORE, after_text="New 2025 Toyota Camry", url_before="https://d.com/a",
                                url_after="https://d.com/b", form_still_visible=False)
    res = classify_outcome(obs)
    assert res.status == Status.UNCONFIRMED
    assert any("navigated" in n for n in res.notes) and any("no longer visible" in n for n in res.notes)


def test_http_200_without_success_flag_is_unconfirmed():
    obs = SubmissionObservation(before_text=BEFORE, after_text=BEFORE,
                                network=[NetworkEvent("https://d.com/api/lead", "POST", 200, "{}", True)])
    assert classify_outcome(obs).status == Status.UNCONFIRMED


def test_associated_success_response_confirms():
    obs = SubmissionObservation(before_text=BEFORE, after_text=BEFORE,
                                network=[NetworkEvent("https://d.com/api/lead", "POST", 200, '{"success": true, "leadId": "L1"}', True)])
    res = classify_outcome(obs)
    assert res.status == Status.CONFIRMED and "success" in res.evidence[0]


def test_unassociated_success_response_ignored():
    obs = SubmissionObservation(before_text=BEFORE, after_text=BEFORE,
                                network=[NetworkEvent("https://d.com/api/x", "POST", 200, '{"success": true}', False)])
    assert classify_outcome(obs).status == Status.UNCONFIRMED


def test_server_rejection_fails():
    obs = SubmissionObservation(before_text=BEFORE, after_text=BEFORE + "\nSorry, there was an error submitting your request.",
                                network=[NetworkEvent("https://d.com/api/lead", "POST", 500, '{"success": false}', True)])
    assert classify_outcome(obs).status == Status.FAILED


def test_validation_and_blocker():
    assert classify_outcome(SubmissionObservation(invalid_fields=["email: Please fill out this field."])).status == Status.FAILED
    assert classify_outcome(SubmissionObservation(blocker="reCAPTCHA image challenge")).status == Status.BLOCKED


def test_conflicting_signals_are_unconfirmed():
    obs = SubmissionObservation(before_text="", after_text="Thank you for your inquiry\nThere was an error processing your request")
    assert classify_outcome(obs).status == Status.UNCONFIRMED


def test_alert_dialog_success():
    obs = SubmissionObservation(dialogs=["Thank you for your request! We will contact you shortly."])
    assert classify_outcome(obs).status == Status.CONFIRMED


def test_request_association():
    assert request_carries_lead("https://d.com/api/lead", "email=test%40gmail.com&phone=8476543210")
    assert request_carries_lead("https://d.com/api/lead", '{"phone":"(847) 654-3210"}')
    assert not request_carries_lead("https://www.google-analytics.com/collect", "email=test%40gmail.com")
    assert not request_carries_lead("https://d.com/api/search", "q=camry")


@pytest.mark.parametrize("status,body,verdict", [
    (200, '{"success":true}', "success"),
    (200, '{"status":"ok"}', "success"),
    (201, '{"leadId":"abc"}', "success"),
    (200, '{"success":false,"error":"bad"}', "error"),
    (200, "", "neutral"),
    (200, "<html><body>OK</body></html>", "neutral"),
    (200, "<p>Thank you for your inquiry</p>", "success"),
    (422, '{"errors":["email"]}', "error"),
    (500, "", "error"),
])
def test_evaluate_response_body(status, body, verdict):
    assert evaluate_response_body(status, body)[0] == verdict


# ---- live regressions from the first real run ----
from confirmation import lead_id_from_url  # noqa: E402

RODMAN_AFTER = ("https://www.rodmanford.com/thank-you-for-your-inquiry/"
                "?di_lead_id=847&di_lead_guid=0485CA4B-97C4-49F2-83DC-496A8DFCF307")


def test_lead_id_redirect_confirms_despite_intermediate_404():
    # Exact evidence recorded for Rodman Ford in live_run_1.log
    obs = SubmissionObservation(
        before_text="Message Us\nFirst Name*", after_text="You are here: Home » Thank You For Your Inquiry\nThank You For Your Inquiry",
        url_before="https://www.rodmanford.com/inventory/new-2026-ford-bronco-sport-big-bend-4x4-3fmcr9bn5trf31310/",
        url_after=RODMAN_AFTER,
        network=[NetworkEvent("https://www.rodmanford.com/inventory/new-2026-ford-bronco-sport-big-bend-4x4-3fmcr9bn5trf31310/",
                              "POST", 404, "", True)])
    res = classify_outcome(obs)
    assert res.status == Status.CONFIRMED
    assert "di_lead_id=847" in res.evidence[0]


@pytest.mark.parametrize("url,found", [
    (RODMAN_AFTER, True),
    ("https://www.lexingtontoyota.com/thank-you-check-availability-vdp/?leadid=10696&vin=5YFP", True),
    ("https://d.com/thank-you/", False),                 # thank-you URL alone is not evidence
    ("https://d.com/thank-you/?leadid=", False),
    ("https://d.com/inventory/?lead_id=0", False),
])
def test_lead_id_from_url(url, found):
    assert (lead_id_from_url(url) is not None) is found


def test_thank_you_url_without_id_and_without_text_stays_unconfirmed():
    obs = SubmissionObservation(url_before="https://d.com/vdp", url_after="https://d.com/thank-you/")
    assert classify_outcome(obs).status == Status.UNCONFIRMED
