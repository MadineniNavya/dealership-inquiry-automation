# Dealership New-Vehicle Inquiry Automation

A deterministic, rule-based Python CLI that takes a car dealership's homepage URL, finds that dealership's **new-vehicle inventory**, picks an available vehicle, opens its details page, finds the vehicle inquiry form, fills it with the assessment's test contact data, submits it **once**, and reports whether the dealership **actually confirmed receipt**.

There are **no LLM calls at runtime**. Every decision comes from scoring rules over URLs, link text, accessible names, labels, structured data, and network responses.

```
python main.py https://www.some-dealer.com
```

---

## 1. Assessment requirements addressed

| Requirement | Where |
|---|---|
| Homepage URL as a CLI argument, validated | `main.py`, `url_utils.validate_homepage_url` |
| Discover the new-vehicle inventory page dynamically | `inventory_finder.py` (scored links, then page verification) |
| Identify and select an available vehicle | `vehicle_finder.py` (VDP link ranking, in-transit/sold de-prioritized) |
| Open its vehicle details page (VDP) | `vehicle_finder.select_vehicle` (VIN/stock evidence required) |
| Locate the inquiry form (inline, modal, iframe, multi-step wizard) | `form_handler.locate_lead_form` |
| Fill Test / Lead / 847-654-3210 / test@gmail.com | `config.LeadData`, `form_handler.plan_form_fill` |
| ZIP discovered from the dealership, never invented | `zip_finder.py` |
| Submit once | `form_handler.click_submit_once` (never retried) |
| Verify the dealer acknowledged receipt | `confirmation.py` |
| Report CONFIRMED / UNCONFIRMED / BLOCKED / FAILED with evidence | `confirmation.classify_outcome`, `result_reporter.py` |
| Stop on CAPTCHA / bot protection, never bypass | `blockers.py` |
| No hard-coded dealership, inventory, vehicle URLs or IDs | Nothing site-specific exists in the source |

## 2. Architecture

```
dealership-inquiry-automation/
├── main.py               CLI, URL validation, workflow orchestration, exit codes, duplicate-lead guard
├── config.py             Test lead data, Settings, status values, exit codes
├── url_utils.py          URL validation/normalization, tracking-param removal, same-site checks
├── text_utils.py         Whitespace/camelCase/attribute tokenizing helpers
├── browser.py            Playwright lifecycle, Chromium launch fallback, retrying navigation, snapshots
├── inventory_finder.py   Score homepage links -> open -> verify the page lists NEW vehicles
├── vehicle_finder.py     Rank VDP links, VIN check-digit validation, VDP parsing (JSON-LD, dt/dd, text)
├── form_handler.py       DOM scan -> field classification -> form ranking -> fill plan -> fill -> submit once
├── zip_finder.py         Dealer ZIP from JSON-LD / microdata / <address> / footer text; refuses ties
├── blockers.py           Bot-wall interstitials, visible CAPTCHA widgets, 401/403/429 detection
├── confirmation.py       Evidence rules + live watcher (DOM text diff, associated network responses, dialogs)
├── result_reporter.py    JSON report, terminal summary, submitted-dealer ledger
├── requirements.txt
├── pytest.ini
├── scripts/
│   ├── run_batch.py      Run a list of dealerships, one lead each, write a Markdown results table
│   ├── run_mock_sites.py Run the real workflow against all local mock dealerships
│   └── diagnose_wizard.py Trial-click diagnostics for inquiry pop-ups (sends nothing)
├── tests/
│   ├── test_url_discovery.py, test_inventory_finder.py, test_vehicle_finder.py,
│   │   test_form_detection.py, test_confirmation.py, test_support_modules.py   (unit, HTML fixtures)
│   ├── test_end_to_end_mock_sites.py   (Chromium against local mock dealerships)
│   ├── mock_server.py                  (local HTTP server that records every lead POST)
│   └── fixtures/html/, fixtures/sites/<alpha…golf>/
└── results/              JSON reports (git-ignored except .gitkeep)
```

I added `url_utils.py`, `text_utils.py`, and `blockers.py` to the suggested layout so that URL handling, text normalization, and bot-detection each have one owner and can be tested on their own. Every module keeps its **pure decision logic** (scoring, classification, planning, outcome rules) separate from the **Playwright code**, which is why most behaviour is unit-tested without a browser.

### Discovery layers

1. **Navigation links and visible text.** Every same-site `<a>` is scored. Text like *New Inventory*, *Shop New*, *New Vehicles*, *New Cars*, *Search New*, or *New Toyota Inventory* earns points. *Used*, *Pre-Owned*, *Certified*, *Service*, *Finance*, *Specials*, and *Showroom* lose points. Links inside nav/header/menu regions get a bonus.
2. **Accessible names, headings, URL patterns.** `aria-label`, `title`, and image `alt` text are folded into the link text. Paths like `/new-inventory`, `searchnew`, `/new-vehicles`, and `?condition=new` add points. URLs are normalized (tracking parameters and fragments removed), so duplicate links collapse into one candidate.
3. **Listing structure.** A candidate inventory page passes only if it actually contains vehicle-detail links (≥2 when it is labelled "new", ≥3 otherwise) and isn't used-only. VDP links are ranked by VIN in the URL (with check-digit validation), platform slug patterns, model year, "details" text, and price on the card, with in-transit or sold listings ranked lower.
4. **Forms.** Every visible control in every frame, cross-origin iframes included, is serialized with its label, placeholder, name/id, autocomplete, type, required flag, and options. Controls are grouped into forms (native `<form>`, or the nearest container holding several controls and a submit-like button), classified, and ranked. Login, newsletter, credit-application, and search forms are rejected. If no inline form exists, inquiry CTAs (*Check Availability*, *Get ePrice*, *Ask a Question*…) are clicked one at a time. **Multi-step wizards** are advanced only while no contact fields are visible (see §10).
5. **Platform fallback.** This runs only when no link verifies **and** a platform fingerprint (Dealer.com, Dealer Inspire, DealerOn, Dealer eProcess, Sincro) appears in the homepage HTML. The platform's standard new-inventory path is tried and still has to pass verification.

### Form filling rules

- First/last name go into separate fields. "Test Lead" is used only when the form has nothing but a full-name field.
- Phone fields with input masks are re-typed key by key when a programmatic fill doesn't stick. Values are read back and compared digit by digit. A 3/3/4 split phone field is supported.
- ZIP is filled only with a ZIP found on the dealership's own pages. If a required ZIP can't be determined, the form is **not submitted**.
- Optional comments are left alone. A required comments box gets a neutral line: "Test inquiry regarding this vehicle."
- A checkbox is checked **only when the form marks it required**, so the inquiry cannot be sent without it (e.g. "By providing your phone number, you consent to…"). Every such box is listed in the report as `accepted REQUIRED consent`. **Optional marketing opt-ins are never checked.**
- *Preferred contact method* is set to Email. Any **required field whose meaning is unclear** (purchase timeframe, address, trade-in, …) stops the run with FAILED, and the field is named in the report. It is never guessed.
- Hidden fields (including honeypots) are never touched.

### Confirmation rules (strict)

| Status | Meaning |
|---|---|
| **CONFIRMED** | After the single submit click, *new* acknowledgement text appeared (e.g. "Your inquiry has been received", "Thanks, Test! We've received your request", or a thank-you page), **or** a request that carried our test email/phone got a 2xx response whose body explicitly says success (`success:true`, `status:"success"`, a lead ID). |
| **UNCONFIRMED** | Submit was clicked, but there was no explicit acknowledgement. A disappearing form, a page navigation, or a bare HTTP 200 is recorded in `notes` and **never counted as evidence**. Conflicting success and error signals also land here. |
| **BLOCKED** | A CAPTCHA widget, bot-protection interstitial, or 401/403/429 access restriction appeared. The tool stops without attempting it. |
| **FAILED** | Visible error/validation text, a rejected associated request (4xx/5xx or `success:false`), client-side validation blocking submit, or the workflow couldn't reach a submittable form (reason recorded). |

Text evidence is a **diff**: only lines visible after the click that weren't visible before count, so static "Thank you for visiting!" banners can't produce a false CONFIRMED. Network evidence counts only for requests whose body or URL contains the test email or phone, and analytics hosts are excluded.

### Safety and duplicate prevention

- **One click, never retried.** If the click fails *before* it reaches the page (Playwright reports an overlay intercepting pointer events, or the element not visible or stable), a single DOM `click()` is used instead. Any other click error is treated as "may have been sent" and the button is **not** clicked again.
- Waiting longer for confirmation never re-submits.
- Navigation (GET) retries are bounded (`nav_retries=2`) and only for transient network errors.
- `results/submitted_dealers.json` records every dealership that received a lead. Running again against the same site exits with code 2 unless you pass `--allow-repeat`. `--dry-run` fills the form without submitting.
- No stealth or user-agent spoofing, no CAPTCHA solving, no interaction with bot challenges. Promo popups are closed only with their own close or "No thanks" buttons, and cookie banners are only ever *declined*.

## 3. Technology stack

Python 3.12+ (developed and tested on 3.13), Playwright for Python (Chromium), BeautifulSoup4 + lxml, standard `logging`, JSON, pytest. No `requests`. All page access goes through the browser.

## 4. Installation

```bash
python3 --version                 # 3.12 or newer
python3 -m venv .venv
source .venv/bin/activate         # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python -m playwright install chromium
```

If Playwright's Chromium download isn't available, the tool falls back to an installed Google Chrome or Chromium, or you can pass `--browser-path /path/to/chrome` (or set `DEALER_BROWSER_PATH`).

## 5. Usage

```bash
python main.py https://dealership-homepage.com                 # opens a visible Chrome window (default)
python main.py https://dealership-homepage.com --headless      # no window; many dealer sites block this
python main.py https://dealership-homepage.com --timeout 30000
python main.py https://dealership-homepage.com --output results/
python main.py https://dealership-homepage.com --dry-run --debug     # fill only; save screenshots/HTML
python scripts/run_batch.py dealers.txt                             # many sites, one lead each
```

Other flags: `--confirm-wait SECONDS` (default 20), `--browser-path`, `--allow-repeat`, `-v`.

**Why a visible browser by default:** in live testing, bot protection (Akamai, Cloudflare) rejected headless Chrome on most dealer homepages before any page loaded, while the same sites loaded normally in an ordinary visible Chrome window (see §10). The tool doesn't spoof its user agent or hide automation. It simply runs the browser normally. On a machine with no display, use `--headless` and expect more BLOCKED results.

**Each dealership gets at most one test lead per `results/` folder.** A second run against the same site is refused (exit code 2) unless you pass `--allow-repeat`. This stops accidental duplicate leads.

**Exit codes:** `0` CONFIRMED · `1` UNCONFIRMED · `3` BLOCKED · `4` FAILED · `2` invalid input or duplicate refused.

### Example terminal output

The output below is real. It comes from a run against local mock site *alpha* (see §7), not a live dealership.

```
======================================================================
 RESULT: CONFIRMED
======================================================================
 Homepage        : http://127.0.0.1:46409/
 Inventory page  : http://127.0.0.1:46409/new-inventory/index.htm
 Vehicle page    : http://127.0.0.1:46409/new/Toyota/2025-Toyota-Camry-SE-4T1G11AK8SU123456.htm
 Vehicle         : 2025 Toyota Camry  VIN 4T1G11AK8SU123456
 Form found      : yes (main page)
 Fields filled   : first_name, last_name, email, phone
 Required done   : yes
 Submitted       : yes
 Duration        : 3.8s
 Evidence        :
   - acknowledgement text: 'thank you!'
   - acknowledgement text: 'your inquiry has been received. a sales associate will contact you shortly.'
   - server acknowledgement: POST http://127.0.0.1:46409/api/lead -> HTTP 200 JSON success=True
 Notes           :
   - form score 95: email field, phone field, name field(s), comments field, inquiry wording near form
   - skipped: Send me special offers and promotions: marketing opt-in left unchecked
   - submit: clicked 'Send Inquiry'
   - form no longer visible (not counted as evidence by itself)
======================================================================
Report: results/127.0.0.1_20261217-203534.json
```

Running the same command a second time:

```
A test lead was already submitted to this dealership on 2026-12-18T01:35:30+00:00 (status CONFIRMED).
Refusing to send a duplicate. Use --dry-run, or --allow-repeat if a repeat submission is genuinely intended.
```

## 6. JSON report format

One file per run: `results/<host>_<YYYYmmdd-HHMMSS>.json`.

```json
{
  "homepage_url": "http://127.0.0.1:46409/",
  "timestamp": "2026-12-18T01:35:30+00:00",
  "inventory_url": "http://127.0.0.1:46409/new-inventory/index.htm",
  "vehicle_url": "http://127.0.0.1:46409/new/Toyota/2025-Toyota-Camry-SE-4T1G11AK8SU123456.htm",
  "vehicle": {"vin": "4T1G11AK8SU123456", "title": "New 2025 Toyota Camry SE", "year": "2025",
              "make": "Toyota", "model": "Camry", "source": "json-ld", "stock_number": "T1001"},
  "form_found": true,
  "form_location": "main page",
  "fields_filled": ["first_name", "last_name", "email", "phone"],
  "required_fields_completed": true,
  "unresolved_required_fields": [],
  "dealer_zip": null,
  "submission_attempted": true,
  "status": "CONFIRMED",
  "confirmation_evidence": [
    "acknowledgement text: 'your inquiry has been received. a sales associate will contact you shortly.'",
    "server acknowledgement: POST http://127.0.0.1:46409/api/lead -> HTTP 200 JSON success=True"
  ],
  "errors": [],
  "blocker": null,
  "notes": ["inventory evidence: ...", "vehicle evidence: ...", "form search: ..."],
  "stage_reached": "done",
  "duration_seconds": 3.75,
  "dry_run": false,
  "debug_artifacts": []
}
```

## 7. Testing

```bash
python -m pytest              # everything (unit + end-to-end on mock sites; ~75 s)
python -m pytest -m "not e2e" # unit + live-regression tests (~15 s)
python scripts/run_mock_sites.py          # same mock sites, with full readable summaries
```

### 7a. Unit and browser-regression tests: **133 passed**

Live-regression tests in `tests/test_live_regressions.py` load small pages that reproduce structures and bugs found on real dealer sites (submit button outside the form, late-rendered button, hidden consent checkbox, stale scan, scroll failure before submit). The unit tests cover URL validation, normalization, and dedupe; inventory link scoring and page verification; platform fallback gating; VIN check digits and VDP link ranking; VDP parsing (JSON-LD and text-only); 22 field-classification cases; form ranking (inquiry vs newsletter, login, credit application, trade-in); fill plans (split/full name, required ZIP, consent vs marketing, contact-method select, split phone, unclear required fields); wizard-step decisions; CTA scoring; success/error phrase detection; the static-text-is-not-evidence rule; navigation, form-vanished, and bare-HTTP-200 cases yielding UNCONFIRMED; network association and response bodies; blockers; ZIP extraction and refusal on ties; the report schema.

### 7b. End-to-end on local mock dealerships (Chromium, real workflow): **7 of 7 matched expected status**

These are **simulated sites served on 127.0.0.1, not real dealerships.** Each one models a structure found on real dealer platforms, and the server records every lead POST, so the tests also prove that exactly one submission happens (zero when blocked).

| Mock site | Structure it models | Expected | Actual | Lead POSTs |
|---|---|---|---|---|
| alpha | Dealer.com-style paths, labeled native form, fetch JSON, inline thank-you, newsletter decoy | CONFIRMED | CONFIRMED | 1 |
| bravo | Dropdown "Shop New", JS-rendered inventory (1.5 s delay), CTA → modal → **iframe** form, placeholder-only fields, phone mask, **required ZIP** (found in footer: 03060), required custom-styled consent, marketing opt-in | CONFIRMED | CONFIRMED | 1 |
| charlie | Visible CAPTCHA checkbox on the form | BLOCKED | BLOCKED | 0 |
| delta | Plain POST, server answers 200 with empty body, browser lands on a blank page | UNCONFIRMED | UNCONFIRMED | 1 |
| echo | Server returns 500 `success:false`, page shows an error | FAILED | FAILED | 1 |
| foxtrot | DealerOn-style `searchnew.aspx`, "Model Showroom" decoy, single Full Name field, required contact-method select, POST → 303 → thank-you page | CONFIRMED | CONFIRMED | 1 |
| golf | **Replica of the real blocker in §10**: hex-ID VDP URLs, `href="#"` CTA → iframe → 2-step wizard | CONFIRMED | CONFIRMED | 1 |

## 8. Live dealership sites tested

**Live run 1: Saturday 2026-12-19, 08:37–08:45 ET**, `python scripts/run_batch.py dealers.txt` with a visible browser on macOS. Each dealership received **at most one** test inquiry (Test / Lead / 847-654-3210 / test@gmail.com). These are real submissions, not dry runs. Every site had already been through several dry runs (`--dry-run`), which send nothing.

**Result as reported by the tool during the run: 5 CONFIRMED of 10.**

| # | Dealership (platform) | Inventory page found | Vehicle selected | Form | Submitted | Result | Evidence / blocker (from the report) |
|---|---|---|---|---|---|---|---|
| 1 | herbchambershondainboston.com (Dealer.com) | /new-inventory/index.htm | 2026 Honda Accord LX, VIN 1HGCY1F22TA057756 | iframe wizard (scaled frame) | yes | **CONFIRMED** | text: "Your inquiry has been submitted." |
| 2 | herbconnollychevrolet.com (Dealer.com) | /new-inventory/index.htm | 2026 Chevrolet Silverado 1500, VIN 1GCPKBEK5TZ397848 | VDP form | yes | **CONFIRMED** | text: "We have received your information and a representative will contact you shortly…"; `/form/confirm.htm` body: "Thank you for contacting Herb Connolly Chevrolet!" |
| 3 | bernarditoyota.com (Dealer.com) | /new-inventory/index.htm | 2027 Toyota Corolla LE, VIN 5YFB4MDE3VP540868 | Contact page form (VDP "Check Availability" opened nothing, even in a normal browser) | yes | **CONFIRMED** | `/form/confirm.htm` body: "Thank you for your interest \| Bernardi Toyota" |
| 4 | rodmanford.com (Dealer Inspire) | /new-vehicles/ | 2026 Ford Bronco Sport, VIN 3FMCR9BN5TRF31310 | VDP modal (via `requestSubmit`) | yes | UNCONFIRMED | "Thank You For Your Inquiry" **and** form POST → HTTP 404 ("conflicting signals"); redirected to `…/thank-you-for-your-inquiry/?di_lead_id=847&di_lead_guid=…` |
| 5 | woburntoyota.com (Dealer Inspire) | /new-vehicles/ | 2026 Toyota Sequoia Capstone, VIN 7SVAAABA9TX093342 | VDP modal (via `requestSubmit`) | yes | UNCONFIRMED | same pattern; redirected to `…/thank-you-for-your-inquiry/?type=new&di_lead_id=36926&di_lead_guid=…` |
| 6 | actontoyota.com (DealerOn) | /searchnew.aspx | 2026 Toyota C-HR SE, VIN JTMAAAAD5TJ024561 | VDP form | **no** (bug, see below) | UNCONFIRMED | "submit click raised after dispatch, not retried: scroll_into_view_if_needed: Timeout"; "no network request carrying the test lead was observed" |
| 7 | lexingtontoyota.com (Dealer Alchemist) | /new-vehicles/ | 2027 Toyota Corolla SE, VIN 5YFP4MCE4VP309758 | VDP form (required consent accepted) | yes | **CONFIRMED** | text: "Thank you"; redirected to `…/thank-you-check-availability-vdp/?leadid=10696…` |
| 8 | jaffarian-toyota.com (Dealer Alchemist) | /new-vehicles/ | 2026 Toyota Camry XSE, VIN 4T1DBADK6TU074898 | inline VDP form | yes | **CONFIRMED** | text: "Thank you for your request! A member of our team will be in contact"; `admin-ajax.php` → JSON `success=true` |
| 9 | wallsford.com | /specials/vehicle-specials | 2026 Ford Bronco Sport, VIN 3FMCR9BN1TRF23365 | — | no | BLOCKED | Akamai "Access Denied" on the vehicle page (also in a visible browser) |
| 10 | kellyford.com | — | — | — | no | BLOCKED | DataDome CAPTCHA challenge on the homepage (not attempted) |

### What the live run taught, and what changed afterwards

**Rodman and Woburn were received but reported UNCONFIRMED.** Both redirected to the dealer's thank-you page with a **server-issued lead id** (`di_lead_id=847`, `di_lead_id=36926`). The "error" signal was an HTTP 404 on the intermediate Gravity Forms POST, which posts back to a virtual VDP URL. A lead id issued by the dealer's server is explicit acknowledgement that a lead was created, the same principle as the existing `leadId`-in-JSON rule. *Change:* a post-submit redirect to a URL carrying a non-empty `lead_id` / `leadid` / `di_lead_id` / `lead_guid` / `submission_id` / `confirmation_id` now counts as CONFIRMED evidence. A thank-you URL **without** an id still does not count. A regression test feeds in the exact Rodman evidence from the log. *Re-applying the updated rule to the evidence already recorded for this run* (no re-submission) would classify Rodman and Woburn as CONFIRMED (7 of 10). I report the table above exactly as the tool produced it at the time.

**Acton was never actually submitted.** The error came from `scroll_into_view_if_needed`, which runs **before** the click, but the code treated any unexpected error as "the click may have been sent" and, correctly for a real click, refused to retry. *Change:* scrolling is now a separate, non-fatal step, and scroll or "waiting for element to be visible" failures count as not clicked, so the single click (with the DOM-click fallback) still happens. A regression test simulates the scroll timeout and checks the form actually submits. Because the report shows no request carrying the test data was sent, a single retry of Acton does not create a duplicate lead. Its result is recorded below once run.

**Live run 2: Acton only, after the scroll fix (2026-12-19 08:56 ET, `--allow-repeat`, justified above):** **UNCONFIRMED.** The form was found and filled, and this time the click was performed. It then raised `Locator.click: Timeout 10000ms exceeded`, and no response to a request carrying the test data arrived within the 20 s confirmation window. Because the click may have reached the page, **Acton was not retried again**: a third attempt could create a duplicate lead. *What changed:* the watcher previously recorded only *responses*, so it could not tell "nothing was sent" from "sent but never answered". Requests carrying the test lead are now recorded when they are sent, and the submit note includes Playwright's full call log.

**Final live tally (tool output, no re-classification): 5 CONFIRMED, 3 UNCONFIRMED, 2 BLOCKED, 0 FAILED out of 10.**

## 9. Known limitations

- Validated live on 10 Massachusetts dealerships (§8): 5 confirmed, with 2 more clearly received but classified UNCONFIRMED at the time. New sites will still surface structures not seen yet; the `--dry-run --debug` + `scripts/diagnose_wizard.py` loop is how each one here was diagnosed.
- With `--headless`, Chromium announces itself honestly (`HeadlessChrome` user agent), and sites behind Akamai or Cloudflare bot protection report BLOCKED. That's why the default is a visible window. Sites that block automated browsers even in visible mode are reported as BLOCKED, never worked around.
- Forms rendered inside **closed shadow DOM** or canvas aren't visible to the scanner. Open shadow roots aren't traversed yet either.
- The wizard advance handles "choose a topic → Continue" steps. Wizards that ask for a date or time slot, or for trade-in details, before contact info are reported as FAILED rather than guessed.
- Dealer groups whose pages show several store addresses with equal evidence yield no ZIP (by design). If a form requires one, the run reports the ZIP as unavailable.
- Some dealers confirm only by email or text, with no on-page acknowledgement and an opaque API response. Those runs are correctly UNCONFIRMED.
- CTAs that open third-party chat or SMS widgets are excluded by design and aren't treated as inquiry forms.

## 10. Real blockers encountered and how they were resolved

### Live blocker A: headless Chrome blocked by bot protection

**What was attempted.** A dry run (`scripts/run_batch.py dealers.txt --dry-run`) over 10 live Massachusetts dealer sites, using the original default of headless Chromium.

**What failed.** 7 of 10 sites returned BLOCKED on the homepage before any navigation. The tool recorded "Akamai 'Access Denied'" on 4 sites and Cloudflare block pages on 2. Only the DealerOn and Dealer Alchemist sites loaded. *(One site was flagged as DataDome; that detection is being re-checked, because the vendor's script can appear on pages that aren't blocked.)*

**Why.** In headless mode, Chromium sends a `HeadlessChrome` user agent and other headless fingerprints, which Akamai and Cloudflare reject outright. The *same* site, run with a visible browser (`--headed --dry-run --debug`), loaded normally. The tool found `/new-inventory/index.htm` (11 vehicle links), opened a 2026 Honda Accord VDP, and read its VIN. That isolates headless mode as the cause.

**What was changed.** The default is now a normal visible browser, with `--headless` kept as an option. No spoofing, stealth plugins, or CAPTCHA handling were added: the browser is unmodified Chrome running the way a person would run it.

**How it was checked.** The headed rerun of a previously BLOCKED site got past the homepage to the VDP (above). *Full 10-site results are in §8.*

### Live blocker B: wizard clicks hit the page behind the pop-up

**What failed.** On that same live Dealer.com VDP, the "Ask a Question" pop-up opened, but the log showed `wizard step failed: Locator.click: Timeout 5000ms exceeded` three times, and then even the next CTA click timed out.

**Why.** The wizard logic accepted any button whose text *started* with "Next", and it searched the main page first. Dealer.com VDPs have carousel buttons ("Next Photo", "Next Offer"), and a "More Info"-style element matched a wizard option. So the tool tried to click elements on the page **behind** the modal. The modal intercepted every click until it timed out, and the tool never reached the iframe that held the real wizard.

**Reproduction.** I added carousel "Next Photo"/"Next Offer" buttons and a "More Info" button behind the modal to mock site *golf*. The unchanged code then failed with the identical log lines (three 5000 ms timeouts, 0 POSTs).

**What was changed.** (1) A step button must read *only* Continue/Next/Proceed. (2) Wizard options and CTAs must be the topmost element at their own centre point (`document.elementFromPoint`), so anything covered by a modal is ignored. (3) A failed wizard click in one frame moves on to the next frame instead of aborting.

**How it was checked.** *golf* went back to CONFIRMED with exactly 1 POST, a new regression test covers carousel "Next" buttons, and the full suite passes (125 tests).

**Second layer: why the click still did nothing.** On the live site the tool now reached the right iframe (`forms.abgcx.com/questions/…`), but the click there still timed out. Rather than guess, I wrote `scripts/diagnose_wizard.py`. It opens the page, clicks the CTA, lists every button the wizard logic sees, and runs Playwright **trial clicks** (actionability checks only, nothing sent). The question button passed every check and was topmost; Continue was disabled, as expected before a selection.

*First hypothesis (partly wrong):* a React re-render replaces the disabled Continue button, so the handle captured before the selection goes stale. I reproduced that in the replica and added handling for it (re-scan for Continue after selecting). Live, the log then changed to *"Continue never became enabled after selecting an option"*. So the stale button wasn't the real live cause: the selection itself wasn't happening.

*Second experiment (decisive):* `diagnose_wizard.py --select` performs a real click on the **question only** (step 1 has no contact fields, so nothing can be sent), trying three methods and checking the effect of each. Live result:

```
iframe geometry seen from the main page: rect [166, 0, 1200, 900], cssSize 1200px x 900px, transforms []
  (inside the iframe: viewport 2400 x 1800)
mouse click (Playwright default): optionPressed false, continueDisabled True  -> no effect
DOM element.click():              optionPressed true,  continueDisabled False -> SELECTED
```

**Cause.** The widget iframe is laid out at 2400×1800 and shrunk to 1200×900 by CSS `zoom: 0.5` on an ancestor. Playwright computed mouse coordinates for the unzoomed layout, so its real mouse click landed in the wrong place. It passed every actionability check and silently did nothing. I reproduced this exactly: with a `zoom:0.5` parent and a 2400px iframe, the replica reports the same 1200 vs 2400 sizes, and mouse clicks miss.

**Why it mattered beyond the wizard.** The final **Submit** click in that same frame would also have missed silently, giving a misleading UNCONFIRMED. Retrying a submit after "no effect" isn't acceptable, because it risks a duplicate lead.

**Fix.** Each iframe is measured once (`mouse_unreliable`). If its own viewport differs from its on-screen box by more than 5%, every click in that frame goes through the DOM (`element.click()`): wizard options, Continue, checkboxes, and the single Submit. The method is chosen **before** the submit click, so there's still exactly one submission. Wizard-option clicks are also checked by effect, with DOM click and keyboard fallbacks; that's safe because no contact data exists at that step.

**Verification.** *golf* now uses the live geometry. The old code gave FAILED with 0 POSTs; the new code gives CONFIRMED with 1 POST (`submit: clicked 'Submit Inquiry »' via DOM click (scaled frame; mouse coordinates unreliable)`). The full suite passes (125 tests). *Live re-verification: see §8.*

### Live dry-run round 2: four more structures (10 sites)

With blockers A and B fixed, a 10-site dry run (`run_batch.py --dry-run`, visible browser) found and filled the form on 5 sites. I investigated each remaining failure, read-only, and fixed what generalizes:

| Finding (site) | Evidence | Change |
|---|---|---|
| Submit button outside the `<form>` (Woburn Toyota, Dealer Inspire) | Form scored with "no submit button found". Live markup: `<form>` inside a dialog; "Ask a Question" button in the dialog footer | If a form has no submit button inside, use one tied by `form="id"`, else the submit-like button in the same dialog; "ask a question" added to submit wording |
| Required consent wording that mentions promotions (Herb Connolly, Lexington Toyota) | Unresolved: "By providing your phone number, you consent to receive occas… (required marketing opt-in)" | A box the form *requires* is checked and listed in the report; optional opt-ins are still never checked |
| CTA opened a non-lead pop-up that then blocked every other button (Rodman Ford) | `autofi-modal-container … intercepts pointer events` on later CTAs | After a CTA that yields no lead form, close overlays (own close buttons, Escape) before the next CTA |
| Possible false BLOCKED (Kelly Ford) | DataDome flagged in 3.5 s; my rule matched the vendor's *script* | BLOCKED now requires the challenge itself (`captcha-delivery.com`, `px-captcha`), not the vendor tag |

**Round 3 (re-run after those fixes):** 6 of 10 sites filled the form. The consent fix was confirmed live (Herb Connolly). The stricter bot check confirmed Kelly Ford is a *real* DataDome challenge, so BLOCKED is the honest result. Three things still failed:

| Finding (site) | Evidence | Change |
|---|---|---|
| Submit button rendered *after* the fields (Woburn Toyota) | Still "no submit button found", although the button exists in the live DOM. The scan accepted the form the moment its fields appeared | If a valid form has no submit button, keep rescanning for up to 5 s. As a last resort, a native form with no button is submitted once via `form.requestSubmit()` |
| Required checkbox visually hidden behind its label (Lexington Toyota) | `scroll_into_view_if_needed: Timeout` on the consent box | Scrolling is optional; tick via the label/DOM, then verify `is_checked()` |
| Third-party pop-up with no usable close button (Rodman Ford, AutoFi) | Later CTAs: `autofi-modal-container … intercepts pointer events`; the close-button logic was not enough | After any CTA that yields no lead form, reload the vehicle page and re-rank the remaining CTAs. The *golf* replica now includes such a pop-up and still CONFIRMS with 1 POST |

**Round 4: a bug I introduced, caught by the dry run.** After round 3, Rodman and Woburn found their forms but failed with `First Name*: Locator.fill: Timeout 8000ms exceeded.` *Cause:* every form scan re-tags the DOM (`data-dia-fid`). While waiting for a late submit button, the code rescanned and then returned the **first** scan, whose tags had been overwritten, so every locator pointed at nothing. *Fix:* always return the latest scan. *Check:* a regression test (`test_form_returned_after_waiting_is_still_fillable`) fails against the buggy code with the identical live error and passes with the fix (132 tests). Because Woburn's submit button was *still* not detected, the report now records the form's ancestry and the visible submit-like buttons whenever none is found, so the next live run shows the actual structure instead of me guessing again.

Each has a regression test (`tests/test_live_regressions.py`, `test_form_detection.py`, `test_support_modules.py`). One site (Walls Ford) was blocked by Akamai on the vehicle page even with a visible browser. It is reported as BLOCKED and left alone.

### Development blocker: step-gated inquiry wizard

#### What was initially attempted
The first implementation assumed that clicking an inquiry CTA reveals the contact form. `locate_lead_form` clicked the highest-scoring CTA, then polled every frame for a container with an email field plus name or phone fields and a submit-like button. All six original mock sites passed on the first run.

#### What failed and why
During the read-only inspection of a real Dealer.com VDP, three things turned up:
1. The VDP had **no inline form**. Its inquiry entry points were `<a href="#">` links: *60 Second Quote*, *Build Your Deal*, *Ask a Question*.
2. *Ask a Question* opened a **cross-origin iframe containing a two-step wizard**. Step 1 had only twelve toggle `<button aria-pressed>` questions ("Is this car still available?", "What is my trade-in worth?", …) and a **disabled** *Continue* button.
3. The contact fields (*First Name\**, *Last Name\**, *Email\**, *Phone\**) and *Submit Inquiry »* **didn't exist in the DOM until step 2.** They sat in a `<div role="group">`, not a `<form>`.

I also noted, and confirmed my scorer already handled, that this platform's VDP URLs carry a 32-character hex item ID instead of the VIN (`/new/Honda/2026-Honda-Accord--54ec…2834.htm`), and that the VIN appears only in a `<dt>VIN</dt><dd>…</dd>` pair.

**Reproduction.** I built mock site *golf* as a faithful replica of that structure and ran the unchanged code against it. Result: **FAILED** — "No vehicle inquiry form could be confidently identified", 0 lead POSTs. A diagnostic script that clicked the CTA and dumped the iframe showed `inputs in widget: 0` and `buttons in widget: [7 questions…, 'Continue [disabled]']`. The underlying cause: the form model assumed contact fields exist as soon as the CTA has been clicked, and step-gated widgets break that assumption.

#### What was changed
I added a bounded wizard-advance step (`form_handler.advance_wizard` / `plan_wizard_step`) inside the form-wait loop:
- It acts only in a frame where **no contact inputs are visible**. That is the safety property: advancing can never transmit lead data, so it can't create a duplicate or partial lead.
- It selects an option matching availability or information wording ("still available", "more information"). Options about trade-in, payment, finance, test drives, negotiation, price-drop alerts, or photos are **never** chosen. If no suitable option exists, it doesn't advance.
- It clicks only buttons whose text starts with *Continue*, *Next*, or *Proceed*, for at most 3 steps, then rescans for the real form.
- Separately, the form scorer now credits "Request a Quote", "Submit Inquiry", and "How can we contact you" as inquiry wording. The foxtrot mock site had exposed that gap (its form scored 70 instead of 90).

#### How the correction was verified
- `golf` rerun: **CONFIRMED**. The log shows `wizard step: selecting 'Is this car still available?', then 'Continue'`, the form found in the iframe (score 90), the fields filled, and one POST carrying `questions: ["Is this car still available?"]`. Evidence: new text "Your inquiry has been sent…" plus `HTTP 200 JSON status='success'`.
- 10 new unit tests cover the wizard decision logic, including *never advance when contact fields are visible*.
- The full suite was rerun to check for regressions: **124 passed** at that point, all 7 mock sites matching.
- **Not yet verified:** a live submission on the real site. That requires running from a network that can reach dealer sites (see §8).

## 11. Why no LLM is used at runtime

The task is a bounded classification problem: which link, which listing, which field, did the site say thank you? Explicit rules solve it, and they can be **tested, explained, and reproduced**. Rules also make the critical decisions auditable. The report states exactly why a page was chosen and exactly which text or response proved receipt, so a CONFIRMED can't be hallucinated. A rule-based tool costs nothing per run, has no API keys or latency, and behaves the same every time on the same page, which matters when you can't afford to submit duplicate leads. (Coding assistants were used during development, as the assessment allows. The shipped application makes zero model calls.)

## 12. Publishing to GitHub

`.gitignore` excludes virtual environments, caches, `results/*` (reports, debug screenshots and HTML dumps, the submission ledger), browser profiles, and `.env` files. Nothing secret is committed. The only personal-style data in the repo is the assessment-supplied test lead.

```bash
cd dealership-inquiry-automation
git init                                  # skip if already a repo
git add .
git commit -m "Dealership new-vehicle inquiry automation"
git branch -M main
# create an empty repo on GitHub first (no README/license), then:
git remote add origin https://github.com/<your-username>/dealership-inquiry-automation.git
git push -u origin main
```
