"""Browser tests against a running, isolated Twiggy instance.

Set MATRIX=1 for reflow, landscape, high-value and recovery checks.
BROWSERS=chromium,firefox,webkit selects installed engines. AXE_PATH points
to axe-core's axe.min.js. SCREENSHOTS selects an output directory.
"""

import os
import re
import sys
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

STANDARD = [(1366, 768), (390, 844)]
EXTRA = [
    (320, 568),
    (360, 800),
    (430, 932),
    (768, 1024),
    (1024, 768),
    (1440, 900),
    (1920, 1080),
    (844, 390),
    (683, 384),
]
MATRIX = os.getenv("MATRIX") == "1"


def check(browser, url, width, height):
    mobile = width <= 800
    page = browser.new_page(
        viewport={"width": width, "height": height},
        has_touch=mobile,
        reduced_motion="reduce",
    )
    engine = browser.browser_type.name
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on(
        "console", lambda m: errors.append(m.text[:150]) if m.type == "error" else None
    )
    page.on("response", lambda r: errors.append(r.status) if r.status >= 400 else None)
    page.on(
        "requestfailed",
        lambda r: errors.append((r.url,r.failure)) if "/events" not in r.url else None,
    )
    page.set_default_timeout(30000)
    def button(name):
        return page.get_by_role("button", name=name)
    prompt = page.get_by_role("textbox", name="Message Genie")
    send = button("Send message")

    def ask(message):
        prompt.fill(message)
        prompt.press("Enter")
        expect(send).to_be_enabled()

    def capture(state, scan=False):
        page.evaluate("document.fonts.ready")
        assert page.evaluate("""() => {
          const prompt=document.querySelector("#prompt").getBoundingClientRect();
          return document.body.scrollWidth<=innerWidth && prompt.bottom<=innerHeight &&
            document.querySelector("#scroll").scrollWidth <= document.querySelector("#scroll").clientWidth+1;
        }"""), (width, height, state)
        if out := os.getenv("SCREENSHOTS"):
            page.screenshot(caret="initial",
                path=Path(out) / f"{engine}-{width}-{state}.png"
            )
        if scan and (script := os.getenv("AXE_PATH")):
            if not page.evaluate("!!window.axe"):
                page.evaluate(Path(script).read_text(encoding="utf8") + "\n;void 0")
            violations = page.evaluate("""async () => (await axe.run()).violations.map(v=>
              [v.impact,v.id,v.nodes.map(n=>n.target)])""")
            if violations:
                print(engine, width, state, violations)
            assert not [v for v in violations if v[0] in ("serious", "critical")], state

    page.goto(url, timeout=120000)
    expect(page.locator("#empty")).to_have_count(1)
    detailed = (width, height) in STANDARD
    capture("welcome", detailed)
    if detailed:
        button("Sign in").focus()
        page.keyboard.press("Enter")
        expect(page.get_by_role("dialog")).to_be_visible()
        capture("login", True)
        page.keyboard.press("Escape")
        expect(button("Sign in")).to_be_focused()
    button("Spicy under").click()
    expect(page.locator(".preview")).to_have_count(1)
    expect(send).to_be_enabled()
    expect(page.locator(".preview")).to_contain_text("₹")
    if mobile:
        button("Open cart").click()
        expect(button("Hide cart")).to_be_focused()
        capture("drawer", detailed)
        page.keyboard.press("Escape")
        expect(button("Open cart")).to_be_focused()
        button("Open cart").click()
    expect(page.locator("#lines .line")).to_have_count(1)
    button("Increase quantity").click()
    expect(page.locator("#count")).to_have_text("2 items")
    expect(page.locator(".preview").last).to_contain_text("2 ×")
    approve = button(re.compile("^Place order$"))
    expect(approve).to_be_enabled()
    capture("checkout", detailed)
    approve.click()
    expect(page.locator(".status").first).to_contain_text("placed")
    expect(send).to_be_enabled()
    if detailed:
        capture("tracking")
    ask("cancel my order")
    expect(page.locator(".status").last).to_contain_text("cancelled")
    capture("conversation")
    assert not errors, errors
    if detailed and MATRIX:
        button("New chat").click()
        expect(page.locator("#hello")).to_be_visible()
        button("Bengaluru").click()
        page.get_by_label("Default budget").fill("5000")
        capture("profile", True)
        button("Save preferences").click()
        expect(page.get_by_role("dialog")).to_be_hidden()
        ask("Show me three options")
        expect(page.locator(".pick")).to_have_count(3)
        capture("suggestions", True)
        ask("Order 7 D0001")
        expect(page.locator(".preview").last).to_contain_text("₹2401")
        first = button("Approve first step")
        expect(first).to_be_enabled()
        capture("high", True)
        first.dblclick()
        final = button("Approve & place order")
        expect(final).to_be_enabled()
        capture("second")
        button("Orders").click()
        expect(page.get_by_role("dialog").locator("button.link")).to_have_count(1)
        page.keyboard.press("Escape")
        final.click()
        expect(page.locator(".status").last).to_contain_text("placed")
        expect(send).to_be_enabled()
        page.reload()
        expect(page.locator(".status")).to_have_count(1)
        expect(page.locator(".status").last).to_contain_text(
            "delivered", timeout=120000
        )
        capture("delivered")
        assert not errors, errors
        page.route("**/api/chat", lambda route: route.abort())
        ask("Mujhe kuch teekha chahiye")
        expect(prompt).to_have_value("Mujhe kuch teekha chahiye")
        capture("offline")
        page.unroute("**/api/chat")
        ask("Show me three options")
        expect(page.locator(".pick")).to_have_count(3)
    page.close()
    print(f"PASS {engine} {width}x{height}", flush=True)


if __name__ == "__main__":
    url = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
    expect.set_options(timeout=30000)
    with sync_playwright() as p:
        for name in os.getenv("BROWSERS", "chromium").split(","):
            browser = getattr(p, name).launch(
                executable_path=os.getenv("CHROMIUM_PATH")
                if name == "chromium"
                else None
            )
            print(name, browser.version, flush=True)
            for w, h in STANDARD + (EXTRA if MATRIX else []):
                check(browser, url, w, h)
            browser.close()



