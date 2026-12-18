"""Browser regressions for asynchronous scan navigation.

Run with [full,web], Chrome or Chromium on PATH and
`uv run --no-sync --with playwright pytest tests/test_browser.py`.
"""

import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.conftest import needs_web
from tests.test_shutdown import _start

pw = pytest.importorskip("playwright.sync_api")
pytestmark = pytest.mark.integration
CELL = '.grid [data-pq="0,1"]'
SCAN = '#selectors [name="scan"]'
PANEL_SCAN = '#waterfall [name="wf_scan"]'


@pytest.fixture(scope="module")
def browser() -> Iterator[pw.Browser]:
    executable = shutil.which("google-chrome") or shutil.which("chromium")
    if not executable:
        pytest.skip("requires Chrome or Chromium")
    with pw.sync_playwright() as playwright:
        instance = playwright.chromium.launch(executable_path=executable, chromium_sandbox=True)
        yield instance
        instance.close()


@pytest.fixture
def page(chi2_zarr: dict, tmp_path: Path, browser: pw.Browser) -> Iterator[pw.Page]:
    # _start copies the MS. Recomputing writes to the zarr too.
    zarr = shutil.copytree(chi2_zarr["zarr"], tmp_path / "private.zarr")
    tab = browser.new_page()
    proc, base = _start({**chi2_zarr, "zarr": zarr}, tmp_path)
    errors = []
    try:
        tab.set_default_timeout(10000)
        tab.on("pageerror", lambda error: errors.append(error))
        tab.goto(base)
        with tab.expect_response("**/flag/state"):
            tab.locator(CELL).click()
        yield tab
        assert not errors
    finally:
        tab.close()
        proc.terminate()
        proc.wait(timeout=10)


def _select(page: pw.Page) -> None:
    canvas = page.locator(".wf-canvas")
    canvas.hover(position={"x": 190, "y": 137})
    page.mouse.down()
    canvas.hover(position={"x": 320, "y": 200})
    page.mouse.up()
    page.locator(".wf-apply:enabled").wait_for()


@needs_web
@pytest.mark.parametrize("destination", ["all", "2"])
def test_failed_panel_retires_edit_tool(page: pw.Page, destination: str) -> None:
    _select(page)
    page.route(
        "**/waterfall?*", lambda route: route.fulfill(status=500) if destination == "all" else route.abort(), times=1
    )
    page.locator(PANEL_SCAN).select_option(destination)
    page.locator("#waterfall .problems").wait_for()
    assert not page.locator(".wf-apply").count()
    page.keyboard.press("Enter")
    with page.expect_response("**/flag/state") as response:
        page.locator(CELL).click()
    assert response.value.json()["edits"] == []
    assert not page.locator(".wf-apply").is_visible()


@needs_web
@pytest.mark.parametrize("endpoint", ["scans", "heatmap"])
def test_failed_summary_clears_grid_and_histogram(page: pw.Page, endpoint: str) -> None:
    page.route(f"**/{endpoint}?*", lambda route: route.fulfill(status=503), times=1)
    page.locator(SCAN).select_option("all")
    page.locator("#heatmap .problems").wait_for()
    assert not page.locator("#grid-data, #heatmap img, .wf").count()
    assert page.locator("#baseline").is_hidden()
    page.locator(SCAN).select_option("2")
    page.locator(".wf-lock:enabled").wait_for()
    assert page.locator(PANEL_SCAN).input_value() == "2"


@needs_web
def test_failed_scan_drops_pending_selection(page: pw.Page) -> None:
    _select(page)
    # A baseline change within a scan should still carry the selection.
    page.locator('.grid [data-pq="0,2"]').click()
    page.locator("#waterfall:not(.loading) .wf-apply:enabled").wait_for()
    page.route("**/waterfall.bin?*", lambda route: route.fulfill(status=404, json={"detail": "missing scan"}), times=1)
    page.locator(PANEL_SCAN).select_option("2")
    page.locator("#waterfall .problems").wait_for()
    with page.expect_response("**/flag/state") as response:
        page.locator(PANEL_SCAN).select_option("1")
    response.value.finished()
    assert not page.locator(".wf-apply").is_visible()


@needs_web
def test_reset_retries_interrupted_flag_refresh(page: pw.Page) -> None:
    _select(page)
    # Hold both the post-write request and its zoom replacement. Reset must
    # read the original window again, even though the bounds match exactly.
    held = []
    page.route("**/waterfall.bin?*", lambda route: held.append(route), times=2)
    with page.expect_request("**/waterfall.bin?*") as first:
        page.locator(".wf-apply").click()
    page.locator(".wf-flagbar[inert]").wait_for()
    page.locator(".wf-canvas").hover()
    with page.expect_request("**/waterfall.bin?*") as zoom:
        page.mouse.wheel(0, -450)
    assert zoom.value.url != first.value.url
    with page.expect_response("**/waterfall.bin?*") as fresh:
        page.locator(".wf-reset").click()
    assert fresh.value.ok and fresh.value.url == first.value.url
    page.locator(".wf-flagbar:not([inert]) .wf-undo:enabled").wait_for()

    page.route("**/waterfall.bin?*", lambda route: route.abort(), times=1)
    page.locator(".wf-undo").click()
    page.locator(".wf-errors").wait_for()
    assert "Reset view" in page.locator(".wf-errors").text_content()
    page.locator(".wf-reset").click()
    page.locator(".wf-flagbar:not([inert])").wait_for()
    assert page.locator(".wf-errors").is_hidden()


@needs_web
def test_recompute_refreshes_combined_summary(page: pw.Page) -> None:
    _select(page)
    page.locator(".wf-apply").click()
    held = []
    page.route("**/recompute", lambda route: held.append(route))
    with page.expect_request("**/recompute"):
        page.locator("#recompute").click()
    page.locator(SCAN).select_option("all")
    page.locator(".wf-overview").wait_for()
    assert page.locator(CELL).evaluate("e => e.classList.contains('stale')")
    held[0].continue_()
    page.locator("#recomputed").wait_for()
    assert not page.locator(".grid .stale").count()
    assert page.locator(PANEL_SCAN).input_value() == "all"


@needs_web
def test_late_recompute_redraw_keeps_new_product(page: pw.Page) -> None:
    _select(page)
    page.locator(".wf-apply").click()
    held = []
    page.route("**/heatmap?*", lambda route: held.append(route), times=1)
    with page.expect_request("**/heatmap?*") as old:
        page.locator("#recompute").click()
    page.locator('#selectors [name="c"]').select_option("YY")
    page.locator('#heatmap h2:has-text("YY")').wait_for()
    with page.expect_response(old.value.url) as late:
        held[0].continue_()
    late.value.finished()
    # Let the response body and the redraw's DOM updates settle.
    page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
    assert "YY" in page.locator("#heatmap h2").text_content()
    assert "c=YY" in page.locator("#grid-data").text_content()


@needs_web
def test_overview_reads_ahead_without_changing_reference(page: pw.Page) -> None:
    held = []
    page.route("**/waterfall.bin?*&band=1", lambda route: held.append(route))
    with page.expect_response("**/waterfall.bin?*&band=2") as response:
        page.locator(PANEL_SCAN).select_option("all")
    assert response.value.ok
    # The first request is held while the second finishes.
    assert page.locator(".wf-scale").text_content() == ""
    held[0].continue_()
    page.locator('.wf-progress:has-text("2/2")').wait_for()
    assert page.locator(".wf-scale").text_content() == "Scale from scan 1"
