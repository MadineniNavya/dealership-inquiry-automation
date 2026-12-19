import pytest

from config import DEFAULT_LEAD
from form_handler import (
    FieldDescriptor as F,
    FieldKind as K,
    FormDescriptor,
    classify_field,
    form_zip_requirement,
    plan_form_fill,
    score_cta,
    score_form,
)


@pytest.mark.parametrize(
    "field,kind",
    [
        (F("a", label="First Name *"), K.FIRST_NAME),
        (F("a", name="contact[firstName]"), K.FIRST_NAME),
        (F("a", autocomplete="given-name"), K.FIRST_NAME),
        (F("a", placeholder="Last Name"), K.LAST_NAME),
        (F("a", name="lname"), K.LAST_NAME),
        (F("a", label="Your Name"), K.FULL_NAME),
        (F("a", label="Company Name"), K.UNKNOWN),
        (F("a", type="email", name="x1"), K.EMAIL),
        (F("a", placeholder="Email Address"), K.EMAIL),
        (F("a", type="tel"), K.PHONE),
        (F("a", aria_label="Mobile number"), K.PHONE),
        (F("a", label="ZIP Code"), K.ZIP),
        (F("a", name="postalCode"), K.ZIP),
        (F("a", tag="textarea", label="Questions or comments"), K.COMMENTS),
        (F("a", label="Street Address"), K.UNKNOWN),
        (F("a", type="password", label="Password"), K.PASSWORD),
        (F("a", label="Social Security Number"), K.SENSITIVE),
        (F("a", type="checkbox", label="I agree to the Terms and Privacy Policy"), K.CONSENT),
        (F("a", type="checkbox", label="Sign me up for promotional emails and special offers"), K.MARKETING_OPT_IN),
        (F("a", tag="select", label="Preferred contact method"), K.CONTACT_METHOD),
        (F("a", type="radio", name="contactPreference", label="Email"), K.CONTACT_METHOD),
        (F("a", label="Desired trade-in mileage"), K.UNKNOWN),
    ],
)
def test_classify_field(field, kind):
    assert classify_field(field) == kind


def lead_form(**extra):
    fields = [
        F("f1", label="First Name", required=True),
        F("f2", label="Last Name", required=True),
        F("f3", type="email", label="Email", required=True),
        F("f4", type="tel", label="Phone"),
        F("f5", tag="textarea", label="Comments"),
    ] + extra.pop("more", [])
    return FormDescriptor("g1", context=extra.pop("context", "Check Availability"), fields=fields,
                          submit_buttons=[{"bid": "b1", "text": "Send Inquiry", "type": "submit"}], **extra)


def test_inquiry_form_scores_valid():
    s = score_form(lead_form())
    assert s.valid and s.score >= 90


def test_newsletter_login_and_credit_forms_rejected():
    newsletter = FormDescriptor("n", context="Subscribe to our newsletter", fields=[F("e", type="email")],
                                submit_buttons=[{"bid": "b", "text": "Subscribe"}])
    login = FormDescriptor("l", fields=[F("e", type="email"), F("p", type="password")], submit_buttons=[{"bid": "b", "text": "Sign in"}])
    credit = lead_form(more=[F("s", label="SSN", required=True)])
    assert not score_form(newsletter).valid
    assert not score_form(login).valid
    assert not score_form(credit).valid


def test_trade_in_form_scores_below_inquiry():
    trade = lead_form(context="Value Your Trade-in appraisal")
    assert score_form(trade).score < score_form(lead_form()).score


def test_fill_plan_basic():
    plan = plan_form_fill(lead_form(), DEFAULT_LEAD)
    values = {a.fid: a.value for a in plan.actions}
    assert values == {"f1": "Test", "f2": "Lead", "f3": "test@gmail.com", "f4": "847-654-3210"}
    assert plan.complete


def test_full_name_only_form():
    form = FormDescriptor("g", fields=[F("n", label="Name", required=True), F("e", type="email", required=True)],
                          submit_buttons=[{"bid": "b", "text": "Submit"}])
    plan = plan_form_fill(form)
    assert [a.value for a in plan.actions] == ["Test Lead", "test@gmail.com"]


def test_required_zip_without_dealer_zip_is_unresolved():
    form = lead_form(more=[F("z", label="ZIP Code *", required=True)])
    assert form_zip_requirement(form) == (True, True)
    plan = plan_form_fill(form, zip_code=None)
    assert not plan.complete and "ZIP" in plan.unresolved_required[0]
    plan2 = plan_form_fill(form, zip_code="01810")
    assert plan2.complete and any(a.value == "01810" for a in plan2.actions)


def test_unclear_required_field_blocks_submission():
    plan = plan_form_fill(lead_form(more=[F("x", label="Purchase timeframe", tag="select", required=True,
                                            options=[{"value": "", "text": "Select"}, {"value": "1", "text": "Now"}])]))
    assert not plan.complete


def test_consent_and_marketing_checkboxes():
    form = lead_form(more=[
        F("c1", type="checkbox", label="I agree to be contacted regarding this inquiry and accept the Privacy Policy", required=True),
        F("c2", type="checkbox", label="Send me promotional emails and special offers"),
    ])
    plan = plan_form_fill(form)
    checked = {a.fid for a in plan.actions if a.action == "check"}
    assert checked == {"c1"}


def test_required_comments_get_neutral_message():
    form = lead_form()
    form.fields[4].required = True
    plan = plan_form_fill(form)
    assert any(a.fid == "f5" and a.value == DEFAULT_LEAD.message for a in plan.actions)


def test_contact_method_select_picks_email():
    sel = F("cm", tag="select", label="Preferred Contact Method", required=True,
            options=[{"value": "", "text": "Choose"}, {"value": "P", "text": "Phone"}, {"value": "E", "text": "Email"}])
    plan = plan_form_fill(lead_form(more=[sel]))
    assert any(a.fid == "cm" and a.action == "select" and a.value == "E" for a in plan.actions)


def test_split_phone_fields():
    form = FormDescriptor("g", fields=[
        F("n", label="Name"), F("e", type="email"),
        F("p1", type="tel", label="Phone", maxlength=3), F("p2", type="tel", label="Phone", maxlength=3),
        F("p3", type="tel", label="Phone", maxlength=4)], submit_buttons=[{"bid": "b", "text": "Submit"}])
    plan = plan_form_fill(form)
    assert [a.value for a in plan.actions if a.kind == K.PHONE] == ["847", "654", "3210"]


@pytest.mark.parametrize("text,positive", [
    ("Check Availability", True), ("Get ePrice", True), ("Request More Info", True), ("Contact Us", True),
    ("Value Your Trade", False), ("Apply for Financing", False), ("Chat with us", False), ("Compare", False),
])
def test_cta_scoring(text, positive):
    assert (score_cta(text) > 0) is positive


# ---- multi-step wizard (regression for the real Dealer.com "Ask a Question" widget) ----
from form_handler import plan_wizard_step, score_wizard_option  # noqa: E402

WIZ = [
    {"id": "w0", "text": "Is this car still available?", "pressed": False, "disabled": False},
    {"id": "w1", "text": "Can I schedule a test drive?", "pressed": False, "disabled": False},
    {"id": "w2", "text": "What is my trade-in worth?", "pressed": False, "disabled": False},
    {"id": "w3", "text": "Continue", "pressed": False, "disabled": True},
]


def test_wizard_picks_availability_and_continue():
    option, nxt, _ = plan_wizard_step(False, WIZ)
    assert option["id"] == "w0" and nxt["id"] == "w3"


def test_wizard_never_advances_when_contact_fields_visible():
    assert plan_wizard_step(True, WIZ) == (None, None, "contact fields present; this is the form itself")


def test_wizard_skips_when_only_unsuitable_options():
    items = [i for i in WIZ if i["id"] != "w0"]
    option, nxt, reason = plan_wizard_step(False, items)
    assert option is None and nxt is None and "no availability" in reason


def test_wizard_already_selected():
    items = [dict(WIZ[0], pressed=True)] + WIZ[1:]
    option, nxt, _ = plan_wizard_step(False, items)
    assert option is None and nxt["id"] == "w3"


@pytest.mark.parametrize("text,ok", [
    ("Is this car still available?", True), ("Request more information", True),
    ("What would my monthly payment be?", False), ("Can I schedule a test drive?", False),
    ("Let me know if the price drops on this vehicle", False),
])
def test_wizard_option_scoring(text, ok):
    assert (score_wizard_option(text) > 0) is ok


def test_request_a_quote_counts_as_inquiry_context():
    form = lead_form(context="Request a Quote")
    assert "inquiry wording near form" in score_form(form).reasons


def test_carousel_next_buttons_are_not_wizard_steps():
    # Live regression: Dealer.com VDPs have "Next Photo"/"Next Offer" carousel buttons.
    items = [{"id": "a", "text": "More Info", "pressed": False, "disabled": False},
             {"id": "b", "text": "Next Photo", "pressed": False, "disabled": False},
             {"id": "c", "text": "Next Offer", "pressed": False, "disabled": False}]
    assert plan_wizard_step(False, items) == (None, None, "no Continue/Next button")
    items.append({"id": "d", "text": "Continue →", "pressed": False, "disabled": True})
    option, nxt, _ = plan_wizard_step(False, items)
    assert nxt["id"] == "d"


def test_required_consent_with_marketing_wording_is_accepted_and_recorded():
    # Live: Herb Connolly / Lexington require a TCPA-style box mentioning promotions.
    form = lead_form(more=[F("tc", type="checkbox", required=True,
                             label="By providing your phone number, you consent to receive occasional promotional texts")])
    plan = plan_form_fill(form)
    assert plan.complete
    assert any(a.fid == "tc" and a.action == "check" for a in plan.actions)
    assert plan.accepted_required


def test_optional_marketing_still_never_checked():
    form = lead_form(more=[F("mk", type="checkbox", label="Send me promotional emails and special offers")])
    plan = plan_form_fill(form)
    assert not any(a.fid == "mk" for a in plan.actions)
