"""Diagnose why wizard clicks fail on a vehicle page. Sends nothing.

    python scripts/diagnose_wizard.py <vehicle-details-page-url> [--select]

--select additionally performs REAL clicks on the chosen wizard *option only*
(step 1 has no contact fields, so nothing can be submitted), trying three click
methods - mouse, DOM element.click(), keyboard Space - and reports which one
actually selects it and enables Continue. Continue itself is never clicked.

Opens the page in a visible browser, clicks the best inquiry CTA, then for every
frame lists the buttons the wizard logic sees and performs Playwright *trial*
clicks (all actionability checks, no actual click) on the chosen option and the
Continue button, printing Playwright's full explanation. A screenshot is saved
to results/diagnose_wizard.png.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from browser import BrowserSession  # noqa: E402
from config import Settings  # noqa: E402
from form_handler import WIZARD_JS, _rank_ctas, plan_wizard_step  # noqa: E402

DETAIL_JS = r"""
(id) => {
  const el = document.querySelector(`[data-dia-wiz="${id}"]`);
  if (!el) return null;
  const r = el.getBoundingClientRect();
  const x = r.left + r.width / 2, y = r.top + r.height / 2;
  const hit = document.elementFromPoint(x, y);
  return {tag: el.tagName, type: el.type || '', disabled: !!el.disabled, ariaDisabled: el.getAttribute('aria-disabled'),
          rect: [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)],
          viewport: [innerWidth, innerHeight],
          topElement: hit ? hit.tagName + '.' + (hit.className || '').toString().slice(0, 60) : null,
          html: el.outerHTML.slice(0, 300)};
}
"""


def trial(frame, wid, label):
    loc = frame.locator(f"[data-dia-wiz='{wid}']").first
    print(f"    detail[{label}]:", frame.evaluate(DETAIL_JS, wid))
    try:
        loc.click(trial=True, timeout=5000)
        print(f"    trial click [{label}]: OK (would be clickable)")
    except Exception as exc:
        print(f"    trial click [{label}]: FAILED\n      " + "\n      ".join(str(exc).splitlines()[:14]))


IFRAME_GEOMETRY_JS = r"""
() => Array.from(document.querySelectorAll('iframe')).filter(f => f.getBoundingClientRect().width > 50).map(f => {
  const r = f.getBoundingClientRect(); const cs = getComputedStyle(f);
  let t = []; for (let n = f; n && n !== document.documentElement; n = n.parentElement) {
    const tr = getComputedStyle(n).transform; if (tr && tr !== 'none') t.push(n.tagName + ':' + tr); }
  return {src: (f.src || '').slice(0, 60), rect: [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)],
          attrSize: [f.width, f.height], cssSize: [cs.width, cs.height], zoom: cs.zoom, transforms: t};
})
"""

STATE_JS = r"""
(text) => {
  const b = Array.from(document.querySelectorAll('button')).find(x => (x.innerText || '').trim() === text);
  const c = Array.from(document.querySelectorAll('button')).find(x => /^continue/i.test((x.innerText || '').trim()));
  return {optionPressed: b ? b.getAttribute('aria-pressed') : null, continueDisabled: c ? c.disabled : null};
}
"""


def real_select(page, frame, option):
    print("\n  --select: iframe geometry seen from the main page:")
    for g in page.main_frame.evaluate(IFRAME_GEOMETRY_JS):
        print("    ", g)
    text = option["text"]
    loc = frame.locator(f"[data-dia-wiz='{option['id']}']").first
    methods = [
        ("mouse click (Playwright default)", lambda: loc.click(timeout=5000)),
        ("DOM element.click()", lambda: loc.evaluate("b => b.click()")),
        ("keyboard focus + Space", lambda: (loc.focus(), loc.press(" "))),
    ]
    print("  state before:", frame.evaluate(STATE_JS, text))
    for name, action in methods:
        try:
            action()
        except Exception as exc:
            print(f"  {name}: raised {str(exc).splitlines()[0]}")
            continue
        page.wait_for_timeout(1200)
        st = frame.evaluate(STATE_JS, text)
        worked = st["optionPressed"] == "true" or st["continueDisabled"] is False
        print(f"  {name}: {st}  -> {'SELECTED' if worked else 'no effect'}")
        if worked:
            print(f"  RESULT: '{name}' selects the option.")
            return
    print("  RESULT: none of the click methods selected the option.")


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    select = "--select" in sys.argv
    if len(args) != 1:
        print(__doc__)
        return 2
    import os
    with BrowserSession(Settings(headless=os.environ.get("DIAG_HEADLESS") == "1")) as s:
        page = s.page
        s.goto(page, args[0])
        ctas = _rank_ctas(page)
        print("Top CTAs:", [(sc, i["text"][:40]) for sc, f, i in ctas[:5]])
        if not ctas:
            return 1
        sc, frame, item = ctas[0]
        print("Clicking CTA:", item["text"][:60])
        frame.locator(f"[data-dia-cta='{item['id']}']").first.click(timeout=8000)
        page.wait_for_timeout(5000)
        for idx, fr in enumerate(page.frames):
            try:
                state = fr.evaluate(WIZARD_JS, f"diag{idx}")
            except Exception as exc:
                print(f"\nFRAME {idx} {fr.url[:100]}: cannot evaluate ({str(exc).splitlines()[0]})")
                continue
            option, nxt, reason = plan_wizard_step(state["hasContact"], state["items"])
            print(f"\nFRAME {idx} {fr.url[:100]}")
            print(f"  hasContact={state['hasContact']}  items={len(state['items'])}  plan: {reason}")
            for it in state["items"][:25]:
                print(f"    - {it['text'][:60]!r} pressed={it['pressed']} disabled={it['disabled']}")
            if option:
                trial(fr, option["id"], "option")
            if nxt:
                trial(fr, nxt["id"], "next")
            if select and option and fr != page.main_frame:
                real_select(page, fr, option)
        out = ROOT / "results" / "diagnose_wizard.png"
        page.screenshot(path=str(out))
        print(f"\nScreenshot: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
