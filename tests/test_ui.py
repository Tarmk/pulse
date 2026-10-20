"""Browser smoke test of the static demo: every page renders, no console errors, no sideways scroll.
Skipped when Playwright isn't installed (CI installs it in its own job)."""

import functools
import http.server
import threading

import pytest

playwright = pytest.importorskip("playwright.sync_api")

from pulse import demo  # noqa: E402
from pulse.app import WEB  # noqa: E402


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    root = tmp_path_factory.mktemp("site")
    demo.export_static(root / "s", WEB, 1_790_006_400, days=2, log=lambda *_: None)

    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass

    handler = functools.partial(Quiet, directory=str(root / "s"))
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_port}/"
    httpd.shutdown()


@pytest.fixture(scope="module")
def browser():
    with playwright.sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


@pytest.mark.parametrize("width", [1280, 390])
def test_pages_render_cleanly(site, browser, width):
    page = browser.new_page(viewport={"width": width, "height": 900})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)

    page.goto(site + "#/")
    page.wait_for_selector(".host-card")
    assert page.locator(".host-card").count() == 6
    assert "need attention" in page.locator(".verdict-title").inner_text()
    assert page.evaluate("document.documentElement.scrollWidth") <= width

    page.click(".host-card[href='#/host/db-1']")
    page.wait_for_selector("#c-disk svg")
    page.click("[data-range='7d']")
    page.wait_for_selector("[data-range='7d'][aria-pressed='true']")
    page.click("[data-table-for='c-cpu']")
    assert page.locator("#c-cpu table").count() == 1

    page.goto(site + "#/events")
    page.wait_for_selector(".event")
    page.click("[data-filter='resolved']")
    page.wait_for_selector("[data-filter='resolved'][aria-pressed='true']")
    titles = page.locator(".ev-title").all_inner_texts()
    assert titles and all(t.startswith("Resolved") for t in titles)
    assert page.evaluate("document.documentElement.scrollWidth") <= width
    assert errors == []
    page.close()
