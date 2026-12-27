"""Optional Chromium regression check. Run against a local server with empty sessions."""

import os
import sys
from playwright.sync_api import sync_playwright


def check(browser, url, width, height):
    page = browser.new_page(viewport={"width": width, "height": height})
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.set_default_timeout(15000)
    page.goto(url, timeout=120000)
    page.wait_for_selector("#empty", state="attached")
    assert page.evaluate("document.body.scrollWidth <= innerWidth")
    page.locator("#starters button").first.click()
    page.wait_for_selector(".actions .dark")
    page.wait_for_selector("#sendBtn:enabled")
    if width < 800:
        page.locator("#basket").click()
    assert page.locator("#lines .line").count() == 1
    page.locator(".step button").last.click()
    page.wait_for_selector("#sendBtn:enabled")
    assert page.locator("#count").text_content() == "2 items"
    page.locator(".actions .dark").click()
    page.wait_for_selector(".status")
    page.wait_for_selector("#sendBtn:enabled")
    assert "placed" in page.locator(".status").first.inner_text()
    page.locator("#prompt").fill("cancel my order")
    page.locator("#sendBtn").click()
    page.get_by_text("cancelled", exact=False).first.wait_for(state="attached")
    assert not errors, errors
    print(
        f"PASS · {width} × {height} · cart edit, confirmation, pushed status and cancellation"
    )
    page.close()


if __name__ == "__main__":
    url = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.getenv("CHROMIUM_PATH"))
        for width, height in [(1366, 820), (390, 844)]:
            check(browser, url, width, height)
        browser.close()
