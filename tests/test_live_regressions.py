"""Browser-level regressions for structures found on live dealer sites."""

import pytest

from config import Settings


def _browser():
    try:
        from browser import BrowserSession
        return BrowserSession(Settings(headless=True, timeout_ms=8000))
    except Exception:  # pragma: no cover
        return None


@pytest.fixture
def page():
    from browser import BrowserSession
    try:
        s = BrowserSession(Settings(headless=True, timeout_ms=8000))
        s.start()
    except Exception:
        pytest.skip("no Chromium available")
    yield s
    s.close()


WOBURN_STYLE = """
<div role="dialog" class="modal"><h2>Ask a Question</h2>
  <form id="gform_1" aria-label="Ask a Question"><ul>
    <li><label for="a">First Name*</label><input id="a"></li>
    <li><label for="b">Last Name*</label><input id="b"></li>
    <li><label for="c">Email*</label><input id="c"></li>
    <li><label for="d">Phone</label><input id="d"></li>
    <li><label for="e">Message</label><textarea id="e"></textarea></li></ul></form>
  <div class="footer"><button type="button" id="go">Ask a Question</button><button aria-label="close">x</button></div>
</div>"""


def test_submit_button_outside_form_is_found(page):
    from form_handler import best_form, pick_submit_button
    page.page.set_content(WOBURN_STYLE)
    loc = best_form(page.page)
    assert loc is not None, "form should be recognised"
    assert "no submit button found" not in loc.score.reasons
    assert pick_submit_button(loc.form)["text"].startswith("Ask a Question")


def test_dismiss_overlays_closes_modal(page):
    page.page.set_content("""<div class="autofi-modal-container" id="m" style="position:fixed;inset:0;background:#fff">
      <button aria-label="Close" onclick="document.getElementById('m').remove()">x</button></div><a id="cta" href="#">Contact Us</a>""")
    assert page.dismiss_overlays(page.page) >= 1
    assert page.page.locator("#m").count() == 0


LATE_FOOTER = """
<div role="dialog" class="modal" id="dlg"><form id="f2"><ul>
  <li><label for="a">First Name*</label><input id="a"></li><li><label for="b">Last Name*</label><input id="b"></li>
  <li><label for="c">Email*</label><input id="c"></li><li><label for="d">Phone</label><input id="d"></li></ul></form></div>
<script>setTimeout(() => { const f = document.createElement('div');
  f.innerHTML = '<button type="button">Ask a Question</button>'; document.getElementById('dlg').appendChild(f); }, 2000);</script>"""


def test_submit_button_rendered_after_fields_is_waited_for(page):
    # Live: Woburn Toyota modal fields render before its footer button.
    from form_handler import _wait_for_form
    page.page.set_content(LATE_FOOTER)
    loc = _wait_for_form(page.page, 3)
    assert loc is not None and loc.form.submit_buttons, "should wait for the late submit button"


HIDDEN_CHECKBOX = """
<form><label for="n">Name*</label><input id="n" required><label for="e">Email*</label><input id="e" type="email" required>
<div><input type="checkbox" id="tc" required style="position:absolute;width:1px;height:1px;clip:rect(0 0 0 0);overflow:hidden">
<label for="tc">By providing your phone number, you consent to receive occasional texts</label></div>
<button type="submit">Send</button></form>"""


def test_visually_hidden_required_checkbox_gets_ticked(page):
    # Live: Lexington Toyota's required consent input is visually hidden behind its label.
    from form_handler import best_form, execute_fill, plan_form_fill
    page.page.set_content(HIDDEN_CHECKBOX)
    loc = best_form(page.page)
    plan = plan_form_fill(loc.form, kinds=loc.score.kinds)
    result = execute_fill(loc, plan)
    assert not result.failures, result.failures
    assert page.page.locator("#tc").is_checked()


NO_BUTTON_EVER = """
<div role="dialog"><form id="f3"><ul>
  <li><label for="a">First Name*</label><input id="a"></li><li><label for="b">Last Name*</label><input id="b"></li>
  <li><label for="c">Email*</label><input id="c"></li><li><label for="d">Phone</label><input id="d"></li></ul></form></div>"""


def test_form_returned_after_waiting_is_still_fillable(page):
    # Live regression (update8): after waiting for a submit button that never came,
    # a stale scan was returned and every fill timed out on Rodman/Woburn.
    from form_handler import _wait_for_form, execute_fill, plan_form_fill
    page.page.set_content(NO_BUTTON_EVER)
    loc = _wait_for_form(page.page, 2)
    assert loc is not None
    plan = plan_form_fill(loc.form, kinds=loc.score.kinds)
    result = execute_fill(loc, plan)
    assert not result.failures, result.failures
    assert page.page.locator("#a").input_value() == "Test"
    assert loc.form.ancestry.startswith("form#f3")


def test_submit_click_happens_even_if_scroll_fails(page):
    # Live bug (Acton Toyota): a scroll timeout was reported as "click may have been
    # sent" and the inquiry was never submitted. Scroll failure must not block the click.
    from form_handler import best_form, click_submit_once
    page.page.set_content("""<form onsubmit="event.preventDefault(); document.body.dataset.sent='1'">
      <label for=n>Name</label><input id=n><label for=e>Email</label><input id=e type=email>
      <button type=submit>Send</button></form>""")
    loc = best_form(page.page)
    btn = page.page.locator("button")
    # Simulate a scroll that always times out
    original = btn.__class__.scroll_into_view_if_needed
    def boom(self, *a, **k):
        from playwright.sync_api import Error
        raise Error("Locator.scroll_into_view_if_needed: Timeout 3000ms exceeded.")
    btn.__class__.scroll_into_view_if_needed = boom
    try:
        clicked, how = click_submit_once(loc)
    finally:
        btn.__class__.scroll_into_view_if_needed = original
    assert clicked and "raised after dispatch" not in how
    assert page.page.evaluate("document.body.dataset.sent") == "1"
