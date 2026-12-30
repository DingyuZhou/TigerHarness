"""What a tester does with Playwright, for ``test_live_for_real.py``.

``with_playwright.py ADDRESS SITE [ROUNDS]`` connects to the Chrome at ADDRESS
and works on the sample site at SITE. It prints what it saw, as JSON: the same
through the bridge as without it. With ROUNDS it also takes the time of so many
small commands, and of ten pictures.
"""
from __future__ import annotations

import json
import sys
import time

from playwright.sync_api import sync_playwright


def works(page, site: str) -> dict:
    """The steps, and what came of each."""
    seen: dict = {"console": [], "network": []}
    page.on("console", lambda x: seen["console"].append([x.type, x.text]))
    page.on("response", lambda x: seen["network"].append(
        [x.request.method, x.url.removeprefix(site), x.status,
         x.request.resource_type]))
    page.goto(site)
    seen["title"], seen["text"] = page.title(), page.inner_text("body")
    page.get_by_role("button", name="Edit Bodo Marrowick").click()
    seen["clicked"] = page.inner_text("#form-title")
    page.get_by_label("City").fill("")
    page.get_by_label("City").press_sequentially("Lanner \u4e16")
    seen["typed"] = page.get_by_label("City").input_value()
    with page.expect_response("**/customers/rows"):
        page.get_by_role("button", name="Save").click()
    page.get_by_text("Lanner \u4e16").wait_for()
    seen["saved"] = page.inner_text("#message")
    page.evaluate("console.log('hello', 7); console.error('oh', {a: 1})")
    page.on("dialog", lambda x: x.accept())
    seen["dialog"] = page.evaluate("confirm('Sure?')")
    picture = page.screenshot(full_page=True)
    seen["picture"] = [int.from_bytes(picture[n:n + 4]) for n in (16, 20)]
    with page.context.expect_page() as opened:
        page.evaluate("window.open('/customers')")
    opened.value.wait_for_load_state()
    seen["tab"] = [opened.value.url.removeprefix(site), opened.value.title()]
    seen["big"] = len(page.evaluate("'x'.repeat(12000000)"))
    return seen


def takes(page, rounds: int) -> dict:
    """The time of small commands and of pictures, in milliseconds."""
    line = page.context.new_cdp_session(page)

    def each(count: int, does) -> list[float]:
        found = []
        for _ in range(count):
            start = time.perf_counter()
            does()
            found.append((time.perf_counter() - start) * 1000)
        return sorted(found)

    def one() -> None:
        line.send("Runtime.evaluate", {"expression": "1"})
    each(50, one)  # to warm up
    # A full Chrome without a window gives none of a tab behind its popup.
    page.bring_to_front()
    small, large = each(rounds, one), each(10, page.screenshot)
    return {"median": small[rounds // 2], "worst": small[-1],
            "picture": large[5]}


if __name__ == "__main__":
    address, site, *rounds = sys.argv[1:]
    with sync_playwright() as playwright:
        browser = playwright.chromium.connect_over_cdp(address)
        given = {"pages": len(browser.contexts[0].pages)}
        for name, context in (("own", browser.contexts[0]),
                              ("new", browser.new_context())):
            page = context.new_page()
            page.set_viewport_size({"width": 1000, "height": 700})
            given[name] = works(page, site)
            if rounds and name == "own":
                given["times"] = takes(page, int(rounds[0]))
            page.close()
        browser.close()
    print(json.dumps(given))
