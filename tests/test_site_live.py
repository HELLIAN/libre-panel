"""The website's live panel in a real browser (docs/WEBSITE.md): the site as it is published,
Libre Panel's renderer as WebAssembly drawing the app's themes in it, and the clip in its
place where a browser cannot run it. Skipped without Playwright or Chromium."""

import contextlib
import functools
import http.server
import io
import re
import threading
from pathlib import Path

import pytest

playwright = pytest.importorskip("playwright.sync_api")

from PIL import Image  # noqa: E402
from playwright.sync_api import expect  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
NO_PANEL = "delete window.DecompressionStream;"  # (a browser that cannot unpack the program)


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):  # (the test's output is the test's)
        pass


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    """The website put together as the workflow does, served from this machine."""
    with pytest.MonkeyPatch.context() as patch:
        patch.syspath_prepend(str(ROOT / "tools"))
        import check_pages
    folder = tmp_path_factory.mktemp("site") / "site"
    try:
        check_pages.build(ROOT, folder)
    except FileNotFoundError as missing:  # (docs/media is made for a release)
        pytest.skip(str(missing))
    assert check_pages.check_site(folder) == []
    handler = functools.partial(Quiet, directory=str(folder))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/"
    server.shutdown()


@contextlib.contextmanager
def opened(url, before="", window=(1440, 900), **context):
    with playwright.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Exception as exc:  # browser not installed
            pytest.skip(f"chromium not available: {exc}")
        page = browser.new_context(
            viewport={"width": window[0], "height": window[1]}, **context
        ).new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        # the one thing the page asks of another site: the latest release's files, for its
        # download buttons. Not from a test.
        page.route("https://api.github.com/**", lambda route: route.fulfill(status=404, body="{}"))
        if before:
            page.add_init_script(before)
        page.goto(url)
        yield page
        assert errors == []
        browser.close()


def test_the_page_runs_the_apps_renderer_and_its_controls_steer_it(site):
    with opened(site) as page:
        stage = page.locator("#live")
        expect(stage).to_have_class(re.compile(r"\bis-live\b"), timeout=60_000)
        expect(stage.locator(".live-text")).to_have_text('Lumen v2 · 9.2" bar · 1920 × 480')
        # frames are drawn, and the page says how long each took
        expect(stage.locator(".live-stat")).to_have_text(
            re.compile(r"^[\d.]+ ms a frame · \d+ fps$"), timeout=20_000
        )
        picture = Image.open(io.BytesIO(stage.locator(".screen").screenshot())).convert("L")
        low, high = picture.getextrema()
        assert high - low > 100  # a picture, not a blank screen
        # the knob follows the demo until the visitor takes it
        expect(stage.locator("output")).to_have_text(re.compile(r"^Demo \d+ %$"), timeout=10_000)

        # another theme, with the transition the console names
        stage.get_by_role("radio", name="Arena v2", exact=True).click()
        expect(stage.locator(".live-text")).to_have_text('Arena v2 · 9.2" bar · 1920 × 480')
        expect(stage.get_by_role("radio", name="Arena v2", exact=True)).to_be_checked()
        # another panel: the theme laid out for it, the frame in its shape
        stage.get_by_role("radio", name='2.1" round', exact=True).click()
        expect(stage.locator(".live-text")).to_have_text('Arena v2 · 2.1" round · 480 × 480')
        expect(stage.locator(".device")).to_have_attribute("data-shape", "round")
        stage.get_by_role("radio", name="Bar on end", exact=True).click()
        expect(stage.locator(".live-text")).to_have_text("Arena v2 · Bar on end · 480 × 1920")
        # a theme the new panel does not offer gives way to one it does
        stage.get_by_role("radio", name='0.96"', exact=True).click()
        stage.get_by_role("radio", name="Pico", exact=True).click()
        stage.get_by_role("radio", name='9.2" bar', exact=True).click()
        expect(stage.locator(".live-text")).to_have_text('Lumen v2 · 9.2" bar · 1920 × 480')

        # the load is the visitor's, and the demo's again
        knob = stage.locator("#live-load")
        knob.fill("100")
        expect(stage.locator("output")).to_have_text("100 %")
        stage.locator('[data-act="demo"]').click()
        expect(stage.locator("output")).to_have_text(re.compile(r"^Demo"))

        # paused, nothing is drawn; out of sight it comes along, docked
        stage.locator('[data-act="pause"]').click()
        expect(stage).to_have_class(re.compile(r"\bis-paused\b"))
        expect(stage.locator(".live-stat")).to_have_text("")
        stage.locator('[data-act="pause"]').click()
        page.locator("#themes").scroll_into_view_if_needed()
        dock = page.locator("#dock")
        expect(dock).to_have_class(re.compile(r"\bis-up\b"))
        expect(dock.locator("canvas")).to_have_count(1)
        page.locator('.theme-live[data-theme="nimbus"]').click()
        expect(dock.locator("b")).to_have_text("Nimbus")
        dock.locator(".dock-close").click()
        expect(dock).not_to_have_class(re.compile(r"\bis-up\b"))


def test_the_german_page_draws_the_panel_in_german(site):
    with opened(site + "de/") as page:
        stage = page.locator("#live")
        expect(stage).to_have_class(re.compile(r"\bis-live\b"), timeout=60_000)
        expect(stage.locator(".live-text")).to_have_text('Lumen v2 · 9,2"-Leiste · 1920 × 480')
        expect(stage.get_by_role("radio", name="Hoher Kontrast", exact=True)).to_be_visible()


def test_the_finder_finds_a_panel_by_its_name_size_shape_port_and_usb_id(site):
    with opened(site + "de/") as page:
        finder = page.locator("#finder")
        expect(finder.locator(".finder-list li").first).to_be_visible(timeout=20_000)
        expect(page.locator("#makers")).not_to_have_attribute("open", "")  # (its lists fold away)
        # (as the page has it, not as its capitals show it)
        counted = finder.locator(".finder-count").text_content()
        every = int(re.match(r"(\d+) Modelle", counted)[1])
        names = finder.locator(".finder-list li b")

        def found(asked: str) -> list[str]:
            finder.locator("input").fill(asked)
            expect(finder.locator(".finder-count")).to_have_text(
                re.compile(rf"^\d+ von {every} Modellen$")
            )
            return names.all_text_contents()

        # the catalog's names are English: a round panel is found by the page's word for it
        round_ones = found("rund")
        assert round_ones and all("rund" in name for name in round_ones)
        assert found("9,2") == ['Turing 9.2"', 'Lian Li Universal Screen 9.2"']
        assert found("1cbe:0092") == ['Turing 9.2"']
        assert 'Turing 3.5"' in found("com-port")
        assert found("gibt es nicht") == []
        expect(finder.locator(".finder-none")).to_be_visible()
        # the verified ones alone
        finder.locator("input").fill("")
        finder.get_by_role("radio", name="Verifiziert", exact=True).click()
        expect(finder.locator(".finder-list .state.wait")).to_have_count(0)
        assert 0 < names.count() < every


def test_on_a_narrow_window_the_sections_are_a_row_under_the_bar(site):
    with opened(site + "de/", window=(390, 760)) as page:
        row = page.locator("nav.tabs")
        expect(row).to_be_visible()
        # it is wider than the window, to be swept, and does not widen the page
        assert row.evaluate("row => row.scrollWidth > row.clientWidth")
        assert page.evaluate("document.documentElement.scrollWidth") == 390
        # further down, the section being read is marked and has come into sight
        page.evaluate("document.getElementById('faq').scrollIntoView()")
        current = row.locator('[aria-current="true"]')
        expect(current).to_have_text("FAQ")
        expect(current).to_be_in_viewport(ratio=1)
        # and a tab of the row leads to its section
        row.get_by_role("link", name="Themes").click()
        expect(current).to_have_text("Themes")
        expect(page.locator("#themes h2")).to_be_in_viewport()


# The hero's parts in the order they are seen (from the top) and in the page's own.
ORDER = """() => {
    const parts = {title: '.hero h1', panel: '#live', lead: '.hero .lead',
                   downloads: '.hero .actions', numbers: '.hero .numbers'};
    const found = Object.entries(parts).map(([name, part]) => [name, document.querySelector(part)]);
    const top = (one) => one[1].getBoundingClientRect().top;
    const seen = [...found].sort((a, b) => top(a) - top(b));
    const after = (a, b) => a[1].compareDocumentPosition(b[1]) & Node.DOCUMENT_POSITION_FOLLOWING;
    const page = [...found].sort((a, b) => (after(a, b) ? -1 : 1));
    return seen.map((one) => one[0]).join(' ') + ' | ' + page.map((one) => one[0]).join(' ');
}"""


def test_on_a_phone_the_panel_stands_under_the_headline_and_the_page_follows(site):
    with opened(site, window=(390, 760)) as page:
        # nobody installs from a phone: the panel first, then what it is and the downloads; and
        # the page's own order is the one seen, for focus and a screen reader
        phone = "title panel lead downloads numbers"
        page.wait_for_function(f"({ORDER})() === '{phone} | {phone}'")
        stage = page.locator("#live")
        expect(stage.locator(".device")).to_be_in_viewport(ratio=1)
        expect(stage).to_have_class(re.compile(r"\bis-live\b"), timeout=60_000)
        # a bar would be a strip here: the panel started as the 5", which fills the width
        expect(stage.locator(".live-text")).to_have_text('Lumen v2 · 5" · 800 × 480')
        expect(stage.get_by_role("radio", name='5"', exact=True)).to_be_checked()
        # on a wide window the downloads lead again, and the panel went on drawing
        page.set_viewport_size({"width": 1280, "height": 800})
        wide = "title lead downloads panel numbers"
        page.wait_for_function(f"({ORDER})() === '{wide} | {wide}'")
        expect(stage).to_have_class(re.compile(r"\bis-live\b"))
        expect(stage.locator(".live-stat")).to_have_text(re.compile(r"\d+ fps$"), timeout=20_000)


def test_focus_shows_what_has_not_risen_into_view_yet(site):
    with opened(site) as page:
        # what is further down rises into place when it comes into view; focus that gets there
        # first (by keys, without the page having scrolled that far) must not land on nothing
        risen = page.evaluate(
            """() => {
                const waiting = '.reveals .reveal:not(.in) :is(a[href], button, summary)';
                const control = [...document.querySelectorAll(waiting)]
                    .filter((one) => one.getClientRects().length).pop();
                const part = control.closest('.reveal');
                control.focus({ preventScroll: true });
                return document.activeElement === control && part.classList.contains('in');
            }"""
        )
        assert risen


def test_where_the_panel_cannot_run_the_page_shows_its_clip_and_says_so(site):
    with opened(site, before=NO_PANEL) as page:
        expect(page.locator("html")).to_have_class(re.compile(r"\bno-live\b"))
        expect(page.locator("#live > .media video")).to_be_visible()
        expect(page.locator("#live .console")).to_be_hidden()
        # the page claims a live panel only where there is one
        expect(page.locator(".news.live-only")).to_be_hidden()
        expect(page.locator(".news.recorded-only")).to_be_visible()
        expect(page.locator("#how")).to_be_hidden()
        expect(page.locator(".theme-live").first).to_be_hidden()


def test_on_a_phone_the_waiting_panel_shows_the_picture_of_the_one_it_starts_as(site):
    with opened(site, window=(390, 760), reduced_motion="reduce") as page:
        stage = page.locator("#live")
        expect(stage.locator(".live-text")).to_contain_text("waits for you")
        still = stage.locator(".still")
        expect(still).to_be_visible()
        # the 5"'s own picture, whole, in a frame of the 5"'s shape, and the 5" is the choice
        page.wait_for_function("document.querySelector('#live .still').naturalWidth > 0")
        shown = still.evaluate(
            "still => [still.currentSrc, still.naturalWidth, still.naturalHeight]"
        )
        assert shown[0].endswith("/images/lumen-v2-five.png") and shown[1:] == [800, 480]
        frame, picture = stage.locator(".screen").bounding_box(), still.bounding_box()
        assert abs(frame["width"] / frame["height"] - 800 / 480) < 0.01
        assert all(abs(frame[side] - picture[side]) < 1 for side in ("x", "y", "width", "height"))
        expect(stage.get_by_role("radio", name='5"', exact=True)).to_be_checked()
        expect(stage).not_to_have_class(re.compile(r"\bis-live\b"))  # nothing was loaded
        # on a wide window it is the bar's again, as long as nothing has started
        page.set_viewport_size({"width": 1280, "height": 800})
        expect(stage.get_by_role("radio", name='9.2" bar', exact=True)).to_be_checked()
        page.wait_for_function(
            "document.querySelector('#live .still').currentSrc.endsWith('/media/light.png')"
        )


def test_asked_for_less_motion_the_panel_waits_for_the_visitor(site):
    with opened(site, reduced_motion="reduce") as page:
        stage = page.locator("#live")
        expect(stage.locator(".live-text")).to_contain_text("waits for you")
        page.wait_for_timeout(1500)
        expect(stage).not_to_have_class(re.compile(r"\bis-live\b"))  # nothing was loaded
        stage.locator('[data-act="pause"]').click()
        expect(stage).to_have_class(re.compile(r"\bis-live\b"), timeout=60_000)
