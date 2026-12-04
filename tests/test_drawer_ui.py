"""End-to-end headless browser tests driving the actual detail drawers and next-week legend."""

from __future__ import annotations

import functools
import http.server
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
BEERCULATOR_DATA = ROOT / "sites" / "beerculator" / "data" / "beers.json"
ALBERTWINE_DATA = ROOT / "sites" / "albertwine" / "data" / "wines-supermarkets.json"


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        pass


def _serve_sites() -> tuple[http.server.ThreadingHTTPServer, str]:
    handler = functools.partial(_QuietHandler, directory=str(ROOT / "sites"))
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    host, port = srv.server_address
    return srv, f"http://{host}:{port}"


@pytest.fixture(scope="module")
def browser_and_server():
    sync_api = pytest.importorskip("playwright.sync_api")
    if not (BEERCULATOR_DATA.exists() and ALBERTWINE_DATA.exists()):
        pytest.skip("Built site data not present; run `albertwine build --site all` first.")

    srv, base_url = _serve_sites()
    try:
        with sync_api.sync_playwright() as p:
            try:
                browser = p.chromium.launch(headless=True)
            except Exception as exc:
                pytest.skip(f"Headless Chromium unavailable: {exc}")
            try:
                yield browser, base_url
            finally:
                browser.close()
    finally:
        srv.shutdown()
        srv.server_close()


def test_beerculator_detail_drawer_saves_and_removes_both_ah_packs_independently(browser_and_server):
    browser, base_url = browser_and_server
    context = browser.new_context(viewport={"width": 1280, "height": 900})
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda err: errors.append(str(err)))

    try:
        page.goto(f"{base_url}/beerculator/", wait_until="networkidle")
        page.wait_for_selector("#beer-tbody tr")

        # Open Heineken detail drawer from search
        page.fill("#desktop-search", "Heineken")
        page.wait_for_selector("#desktop-search-results .search-item")
        page.locator("#desktop-search-results .search-item", has_text="Heineken").first.click()
        page.wait_for_selector("#detail-drawer:not([hidden])")
        page.wait_for_selector("#drawer-packs tr")

        # Locate AH's 24 x 300 ml crate and AH's 6 x 500 ml six-pack rows in "All packs across shops"
        ah_crate_row = page.locator("#drawer-packs tr[data-listing-key^='ah:']", has_text="24 × 300 ml").first
        ah_six_row = page.locator("#drawer-packs tr[data-listing-key^='ah:']", has_text="6 × 500 ml").first
        crate_key = ah_crate_row.get_attribute("data-listing-key")
        six_key = ah_six_row.get_attribute("data-listing-key")
        assert crate_key and six_key and crate_key != six_key

        crate_heart = ah_crate_row.locator(".heart-btn")
        six_heart = ah_six_row.locator(".heart-btn")
        main_save = page.locator("#drawer-save-btn")

        # Initially neither AH pack is saved
        assert crate_heart.get_attribute("aria-pressed") == "false"
        assert six_heart.get_attribute("aria-pressed") == "false"
        assert main_save.get_attribute("aria-pressed") == "false"

        # Save ONLY the 6 x 500 ml six-pack via its row heart
        six_heart.click()
        assert six_heart.get_attribute("aria-pressed") == "true"
        assert crate_heart.get_attribute("aria-pressed") == "false"
        # Main Save button acts on the featured pack only (not the six-pack)
        assert main_save.get_attribute("aria-pressed") == "false"

        # Now also save the AH 24 x 300 ml crate via its row heart
        crate_heart.click()
        assert crate_heart.get_attribute("aria-pressed") == "true"
        assert six_heart.get_attribute("aria-pressed") == "true"
        assert page.locator("#saved-nav-count-desktop").text_content().strip() == "2 saved"

        # Verify both AH packs appear as distinct rows in the Saved beers drawer
        page.click("#drawer-close")
        page.click("#saved-nav-btn-desktop")
        page.wait_for_selector("#saved-drawer:not([hidden])")
        saved_keys = page.locator("#saved-drawer .heart-btn").evaluate_all(
            "els => els.map(el => el.dataset.savedKey)"
        )
        assert set(saved_keys) == {crate_key, six_key}

        # Re-open Heineken detail drawer focused on the crate, then remove the six-pack on its own
        page.locator("#saved-drawer .saved-item", has_text="24 × 300 ml").first.click()
        page.wait_for_selector("#detail-drawer:not([hidden])")
        assert page.locator("#drawer-save-btn").get_attribute("aria-pressed") == "true"

        page.locator(f"#drawer-packs tr[data-listing-key='{six_key}'] .heart-btn").click()
        assert page.locator(f"#drawer-packs tr[data-listing-key='{six_key}'] .heart-btn").get_attribute("aria-pressed") == "false"
        assert page.locator(f"#drawer-packs tr[data-listing-key='{crate_key}'] .heart-btn").get_attribute("aria-pressed") == "true"
        assert page.locator("#drawer-save-btn").get_attribute("aria-pressed") == "true"
        assert page.locator("#saved-nav-count-desktop").text_content().strip() == "1 saved"

        # Re-save the six-pack, then remove the crate on its own via the main Save button
        page.locator(f"#drawer-packs tr[data-listing-key='{six_key}'] .heart-btn").click()
        assert page.locator("#saved-nav-count-desktop").text_content().strip() == "2 saved"

        page.locator("#drawer-save-btn").click()
        assert page.locator("#drawer-save-btn").get_attribute("aria-pressed") == "false"
        assert page.locator(f"#drawer-packs tr[data-listing-key='{crate_key}'] .heart-btn").get_attribute("aria-pressed") == "false"
        assert page.locator(f"#drawer-packs tr[data-listing-key='{six_key}'] .heart-btn").get_attribute("aria-pressed") == "true"
        assert page.locator("#saved-nav-count-desktop").text_content().strip() == "1 saved"

        # Next-week preview legend must say "Cheaper next week", never "Cheaper now"
        page.click("#drawer-close")
        next_week_btn = page.locator("#bonus-next-week")
        if next_week_btn.is_visible() and not next_week_btn.is_disabled():
            next_week_btn.click()
            legend_text = page.locator("#chart-legend").text_content() or ""
            assert "Cheaper now" not in legend_text
            assert "Cheaper next week 1" in legend_text
            assert page.locator("#saved-nav-deal-desktop").is_hidden()

        assert not errors, f"Unexpected page errors: {errors}"
    finally:
        context.close()


def test_albertwine_detail_drawer_saves_and_removes_other_shops_independently(browser_and_server):
    browser, base_url = browser_and_server
    context = browser.new_context(viewport={"width": 1280, "height": 900})
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda err: errors.append(str(err)))

    try:
        page.goto(f"{base_url}/albertwine/", wait_until="networkidle")
        page.wait_for_selector("#wine-tbody tr")

        # Open a multi-shop wine that has "also at" in the browse table (e.g. Faustino I Gran Reserva)
        multi_row = page.locator("#wine-tbody tr", has=page.locator(".store-also")).first
        multi_row.click()
        page.wait_for_selector("#detail-drawer:not([hidden])")
        page.wait_for_selector("#drawer-other-stores:not([hidden])")

        other_row = page.locator("#drawer-other-stores-body tr").first
        other_key = other_row.get_attribute("data-listing-key")
        assert other_key

        other_heart = other_row.locator(".heart-btn")
        main_save = page.locator("#drawer-save-btn")

        assert other_heart.get_attribute("aria-pressed") == "false"
        assert main_save.get_attribute("aria-pressed") == "false"

        # Save the other shop's listing from "Also at" -> featured Save stays unsaved
        other_heart.click()
        assert other_heart.get_attribute("aria-pressed") == "true"
        assert main_save.get_attribute("aria-pressed") == "false"
        assert page.locator("#saved-nav-count-desktop").text_content().strip() == "1 saved"

        # Save the featured shop's listing via main Save -> both are saved
        main_save.click()
        assert main_save.get_attribute("aria-pressed") == "true"
        assert other_heart.get_attribute("aria-pressed") == "true"
        assert page.locator("#saved-nav-count-desktop").text_content().strip() == "2 saved"

        # Remove the other shop on its own -> featured stays saved
        other_heart.click()
        assert other_heart.get_attribute("aria-pressed") == "false"
        assert main_save.get_attribute("aria-pressed") == "true"
        assert page.locator("#saved-nav-count-desktop").text_content().strip() == "1 saved"

        # Re-save the other shop, then remove the featured shop on its own -> other stays saved
        other_heart.click()
        assert page.locator("#saved-nav-count-desktop").text_content().strip() == "2 saved"
        main_save.click()
        assert main_save.get_attribute("aria-pressed") == "false"
        assert other_heart.get_attribute("aria-pressed") == "true"
        assert page.locator("#saved-nav-count-desktop").text_content().strip() == "1 saved"

        assert not errors, f"Unexpected page errors: {errors}"
    finally:
        context.close()
