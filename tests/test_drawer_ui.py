"""End-to-end headless browser tests driving the actual detail drawers and next-week legend."""

from __future__ import annotations

import functools
import http.server
import json
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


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


def _answer_catalogue(page, pattern: str, payload: dict) -> None:
    """Answer the page's catalogue downloads with `payload`."""

    page.route(pattern, lambda route: route.fulfill(json=payload))


@pytest.fixture(scope="module")
def browser_and_server():
    sync_api = pytest.importorskip("playwright.sync_api")  # the Nix build has no browser

    srv, base_url = _serve_sites()
    try:
        with sync_api.sync_playwright() as p:
            try:
                browser = p.chromium.launch(headless=True)
            except Exception:
                browser = p.chromium.launch(headless=True, channel="chrome")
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

    fixed_beers = {
        "generated_at": "2026-12-04T17:59:00Z",
        "today_nl": "2026-12-04",
        "stores": ["ah"],
        "beers": [
            {
                "bid": 5860,
                "tab": "beer",
                "style_group": "pils_lager",
                "name": "Heineken",
                "brewery": "Heineken",
                "country": "Netherlands",
                "display_name": "Heineken",
                "style": "Lager - Pale",
                "abv": 5.0,
                "ibu": 19,
                "rating": 3.6,
                "ratings_count": 734210,
                "untappd_url": "https://untappd.com/b/heineken-heineken/5860",
                "image_url": "",
                "stores": ["ah"],
                "packs": [
                    {
                        "store": "ah",
                        "sku": "wi1001",
                        "pack_label": "24 × 300 ml",
                        "pack_count": 24,
                        "unit_ml": 300,
                        "volume_l": 7.2,
                        "price_eur": 14.99,
                        "regular_price_eur": 19.99,
                        "price_was_eur": 19.99,
                        "is_bonus": True,
                        "is_online_only": False,
                        "bonus_start_date": "2026-12-01",
                        "bonus_end_date": "2026-12-06",
                        "multibuy": None,
                        "upcoming_bonus": None,
                        "eur_per_litre": 2.08,
                        "eur_per_unit": 0.416,
                        "url": "https://www.ah.nl/producten/product/wi1001",
                    },
                    {
                        "store": "ah",
                        "sku": "wi1002",
                        "pack_label": "6 × 500 ml",
                        "pack_count": 6,
                        "unit_ml": 500,
                        "volume_l": 3.0,
                        "price_eur": 9.99,
                        "regular_price_eur": 9.99,
                        "price_was_eur": None,
                        "is_bonus": False,
                        "is_online_only": False,
                        "bonus_start_date": None,
                        "bonus_end_date": None,
                        "multibuy": None,
                        "upcoming_bonus": {
                            "price_eur": 7.49,
                            "start_date": "2026-12-07",
                            "end_date": "2026-12-13",
                            "desc": "25% korting",
                        },
                        "eur_per_litre": 3.33,
                        "eur_per_unit": 0.666,
                        "url": "https://www.ah.nl/producten/product/wi1002",
                    },
                ],
            }
        ],
    }

    try:
        page.clock.set_fixed_time("2026-12-04T17:59:00Z")
        _answer_catalogue(page, "**/data/beers-supermarkets.json", fixed_beers)
        _answer_catalogue(page, "**/data/beers-extra.json", {"stores": ["ah"], "beers": []})
        page.route("**/data/summary.json", lambda route: route.fulfill(json={}))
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
        page.click("#bonus-next-week")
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

    fixed_wines = {
        "wines": [
            {
                "store": "ah",
                "sku": 100001,
                "vivino_wine_id": 990001,
                "title": "Faustino I Gran Reserva",
                "wine_type": "red",
                "country": "Spain",
                "main_grape": "Tempranillo",
                "volume_ml": 750,
                "is_standard_75cl": True,
                "rating": 4.1,
                "ratings_count": 12000,
                "price_eur": 9.99,
                "regular_price_eur": 9.99,
            },
            {
                "store": "jumbo",
                "sku": "j-100001",
                "vivino_wine_id": 990001,
                "title": "Faustino I Gran Reserva",
                "wine_type": "red",
                "country": "Spain",
                "main_grape": "Tempranillo",
                "volume_ml": 750,
                "is_standard_75cl": True,
                "rating": 4.1,
                "ratings_count": 12000,
                "price_eur": 11.49,
                "regular_price_eur": 11.49,
            },
        ]
    }

    try:
        page.clock.set_fixed_time("2026-12-04T17:59:00Z")
        _answer_catalogue(page, "**/data/wines*.json*", fixed_wines)
        page.route("**/data/summary.json", lambda route: route.fulfill(json={}))
        page.goto(f"{base_url}/albertwine/", wait_until="networkidle")
        page.locator("[data-preset-id=all]").click()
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


def test_adding_gall_compares_baglio_at_the_selected_weeks_price(browser_and_server):
    browser, base_url = browser_and_server
    context = browser.new_context(viewport={"width": 1366, "height": 1024}, has_touch=True)
    try:
        page = context.new_page()
        page.clock.set_fixed_time("2026-12-04T17:59:00Z")
        grape = "Nero d'Avola"
        bottle = {
            "wine_type": "red",
            "country": "Italy",
            "main_grape": grape,
            "volume_ml": 750,
            "is_standard_75cl": True,
            "ratings_count": 4500,
        }
        wines = [
            {
                **bottle,
                "store": "ah",
                "sku": 396204,
                "vivino_wine_id": 3979395,
                "title": f"Baglio di Grisi {grape}",
                "price_eur": 8.99,
                "regular_price_eur": 8.99,
                "rating": 3.8,
                "upcoming_bonus": {"price_eur": 6.74, "start_date": "2026-12-07", "end_date": "2026-12-13"},
            },
            {
                **bottle,
                "store": "gall",
                "sku": "riporta",
                "vivino_wine_id": 2,
                "title": f"Riporta {grape} Appassite",
                "price_eur": 7.99,
                "regular_price_eur": 7.99,
                "rating": 4.0,
            },
        ]
        _answer_catalogue(page, "**/data/wines*.json*", {"wines": wines})
        page.route("**/data/summary.json", lambda route: route.fulfill(json={}))
        page.goto(f"{base_url}/albertwine/", wait_until="networkidle")
        page.locator("[data-preset-id=all]").click()
        page.locator("#country-dropdown-btn").click()
        page.locator('[data-focus-key="country:Italy"]').check()
        page.locator("#country-dropdown-btn").click()
        page.locator("#grape-dropdown-btn").click()
        page.locator(f'[data-focus-key="opt:{grape}"]').check()
        page.locator("#grape-dropdown-btn").click()

        shops = page.locator("#store-dropdown-btn")
        shops.click()
        page.get_by_role("button", name="Select only Albert Heijn", exact=True).click()
        baglio = page.locator("#wine-tbody tr", has_text="Baglio")
        assert baglio.locator(".price-main").inner_text() == "€8.99"
        assert baglio.locator(".price-note").inner_text() == "From Mon €6.74"

        baglio_dot = page.locator('.chart-dot[data-sku="ah:396204"]')
        dot = baglio_dot.bounding_box()
        assert dot
        gall = page.locator('[data-store-id="gall"] input')
        gall.check()
        assert baglio.count() == 0
        assert page.locator("#wine-tbody tr .price-main").all_inner_texts() == ["€7.99"]

        # Baglio is still on the chart at today's price, now as a lower-rated point.
        page.touchscreen.tap(dot["x"] + dot["width"] / 2, dot["y"] + dot["height"] / 2)
        page.locator("#detail-drawer").wait_for(state="visible")
        assert page.locator("#drawer-title").inner_text() == wines[0]["title"]
        page.locator("#drawer-close").click()
        shops.click()
        gall.uncheck()
        shops.click()
        page.locator("#bonus-next-week").click()
        assert baglio.locator(".price-main").inner_text() == "€6.74"
        shops.click()
        gall.check()
        assert baglio.locator(".price-main").inner_text() == "€6.74"
        assert baglio_dot.get_attribute("data-listed") == "true"
        assert page.locator("#wine-tbody tr").count() == 2
    finally:
        context.close()


def test_bundled_dist_renders_pre_js_and_hydrates_both_sites(browser_and_server, tmp_path):
    browser, _ = browser_and_server
    from albertwine.bundle import BROTLI_DATA_FILES, bundle_site
    from albertwine.cli import _BrotliDistHandler

    wine_data = ROOT / "sites" / "albertwine" / "data"
    beer_data = ROOT / "sites" / "beerculator" / "data"
    if not (wine_data / "wines-supermarkets.json").exists() or not (beer_data / "beers-supermarkets.json").exists():
        pytest.skip("built sites/*/data not present")

    dist_dir = tmp_path / "dist"
    bundle_site("albertwine", repo_root=ROOT, dist_dir=dist_dir, data_dir=wine_data, brotli_quality=4)
    bundle_site("beerculator", repo_root=ROOT, dist_dir=dist_dir, data_dir=beer_data, brotli_quality=4)

    def _serve_dist(site_name: str):
        br_paths = frozenset(f"data/{name}" for name in BROTLI_DATA_FILES[site_name])

        class QuietBrotliHandler(_BrotliDistHandler):
            brotli_rel_paths = br_paths

            def log_message(self, format: str, *args: object) -> None:
                pass

        handler = functools.partial(QuietBrotliHandler, directory=str(dist_dir / site_name))
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        host, port = srv.server_address
        return srv, f"http://{host}:{port}"

    # 1. Albert Wine: pre-rendered rows exist even with JS disabled, and hydrate cleanly with JS enabled.
    w_srv, w_url = _serve_dist("albertwine")
    try:
        nojs = browser.new_context(viewport={"width": 1280, "height": 900}, java_script_enabled=False)
        p_nojs = nojs.new_page()
        p_nojs.route("https://**", lambda r: r.abort())
        p_nojs.goto(f"{w_url}/", wait_until="domcontentloaded")
        ssr_skus = p_nojs.locator("#wine-tbody tr").evaluate_all("els => els.map(e => e.dataset.sku)")
        assert len(ssr_skus) > 0
        assert p_nojs.locator("#type-nav .type-btn").count() == 4
        nojs.close()

        ctx = browser.new_context(viewport={"width": 1280, "height": 900})
        page = ctx.new_page()
        page.route("https://**", lambda r: r.abort())
        errors: list[str] = []
        extra_reqs: list[str] = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.on("request", lambda req: extra_reqs.append(req.url) if "wines-extra-" in req.url else None)
        page.goto(f"{w_url}/", wait_until="networkidle")
        hydrated_skus = page.locator("#wine-tbody tr").evaluate_all("els => els.map(e => e.dataset.sku)")
        assert hydrated_skus == ssr_skus
        assert page.url == f"{w_url}/"
        assert page.locator("#band-svg .chart-dot").count() > 0

        # Switching to White tab works after SSR hydration and updates the URL
        page.locator('#type-nav .type-btn[data-wine-type="white"]').click()
        assert page.locator('#type-nav .type-btn[data-wine-type="white"]').get_attribute("aria-selected") == "true"
        assert "type=white" in page.url

        # Chart dots stay hidden from the accessibility tree so browser agents use the table
        assert page.locator('#band-svg .chart-dot[aria-hidden="true"]').count() > 0

        # Enabling specialists fetches only the active tab's extra bucket (white), not all 5
        page.locator("#chart-summary .chart-scale-link").click()
        page.wait_for_load_state("networkidle")
        assert any("wines-extra-white.json" in u for u in extra_reqs)
        assert not any("wines-extra-rose.json" in u for u in extra_reqs)

        # Tabs not opened yet count every shop too, and opening one doesn't change its number
        page.locator("#store-dropdown-btn").click()
        page.locator("#store-dd-preset-all").click()
        rose_count = page.locator('#type-nav .type-btn[data-wine-type="rose"] .type-count')
        before = rose_count.inner_text()
        page.keyboard.press("Escape")
        page.locator('#type-nav .type-btn[data-wine-type="rose"]').click()
        page.wait_for_load_state("networkidle")
        assert before and rose_count.inner_text() == before

        # Deep-linking straight to a wine opens its drawer automatically
        from urllib.parse import parse_qs, urlparse

        first_sku = hydrated_skus[0]
        page.goto(f"{w_url}/?wine={first_sku}", wait_until="domcontentloaded")
        page.wait_for_selector("#detail-drawer:not([hidden])", timeout=10000)
        assert parse_qs(urlparse(page.url).query).get("wine") == [first_sku]
        assert not errors, f"Unexpected Albert Wine dist errors: {errors}"
        ctx.close()
    finally:
        w_srv.shutdown()
        w_srv.server_close()

    # 2. Beerculator: pre-rendered rows exist pre-JS and hydrate cleanly with Brotli-11 assets.
    b_srv, b_url = _serve_dist("beerculator")
    try:
        nojs = browser.new_context(viewport={"width": 1280, "height": 900}, java_script_enabled=False)
        p_nojs = nojs.new_page()
        p_nojs.route("https://**", lambda r: r.abort())
        p_nojs.goto(f"{b_url}/", wait_until="domcontentloaded")
        assert p_nojs.locator("#beer-tbody tr").count() > 0
        assert p_nojs.locator("#type-nav .type-btn").count() == 3
        nojs.close()

        ctx = browser.new_context(viewport={"width": 1280, "height": 900})
        page = ctx.new_page()
        page.route("https://**", lambda r: r.abort())
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.goto(f"{b_url}/", wait_until="networkidle")
        assert page.locator("#beer-tbody tr").count() > 0
        assert page.locator("#band-svg .chart-dot").count() > 0
        # Tab click works after SSR hydration and updates the URL
        page.locator('#type-nav .type-btn[data-beer-tab="na"]').click()
        assert page.locator('#type-nav .type-btn[data-beer-tab="na"]').get_attribute("aria-pressed") == "true"
        assert "tab=" in page.url

        # Deep-linking to ?tab=na loads cleanly with zero errors
        page.goto(f"{b_url}/?tab=na", wait_until="domcontentloaded")
        page.wait_for_selector('#type-nav .type-btn[data-beer-tab="na"][aria-pressed="true"]', timeout=10000)
        page.wait_for_selector("#band-svg .chart-dot", timeout=10000)
        assert not errors, f"Unexpected Beerculator dist errors: {errors}"
        ctx.close()
    finally:
        b_srv.shutdown()
        b_srv.server_close()


@pytest.mark.parametrize("site", ["albertwine", "beerculator"])
def test_header_tabs_do_not_cover_the_controls(browser_and_server, site):
    browser, base_url = browser_and_server
    context = browser.new_context()
    page = context.new_page()
    page.route("https://**", lambda r: r.abort())
    # Phone, iPad portrait, iPad landscape, laptop
    for width in (390, 820, 1024, 1280):
        page.set_viewport_size({"width": width, "height": 900})
        page.goto(f"{base_url}/{site}/", wait_until="domcontentloaded")
        page.wait_for_selector("#type-nav .type-btn")
        covered = page.evaluate(
            """() => {
              const box = (el) => el.getBoundingClientRect();
              const seen = (sel) => [...document.querySelectorAll(sel)].map(box).filter((b) => b.width);
              const controls = seen(".brand, .topbar .site-switch, .saved-nav-btn, .mobile-search-btn, .search-wrap");
              return seen("#type-nav .type-btn").some((t) => t.right > innerWidth || controls.some(
                (c) => t.left < c.right && c.left < t.right && t.top < c.bottom && c.top < t.bottom));
            }"""
        )
        assert not covered, f"{site} header overlaps at {width}px"
    context.close()
