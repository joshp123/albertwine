"""Unit tests for store collector wiring, shrink guard edge cases, and classifier batch resilience."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from albertwine import classify, cli
from albertwine.ratings import untappd, vivino
from albertwine.delta import amsterdam_today, replay_deltas, write_daily_delta
from albertwine.export_wine import build_wine_site
from albertwine.stores.gb import asda_ocado_common, common as gb_common, sainsburys, tesco
from albertwine.stores.nl import beer, collect_nl_wine


def test_gb_normalizes_raw_shop_rows() -> None:
    sains_catalogs = [
        {
            "url": "https://www.sainsburys.co.uk/test",
            "total": 1,
            "pages": [
                [
                    {
                        "id": "12345",
                        "title": "Test IPA 4x330ml 0.5%",
                        "category": "Beer",
                        "brand": "Test",
                        "price": 6.0,
                        "unitPrice": 4.55,
                        "unit": "litre",
                        "inStock": True,
                        "image": "https://example.com/a.jpg",
                        "url": "https://example.com/p/12345",
                        "offers": [],
                    }
                ]
            ],
        }
    ]
    beers = gb_common.normalize_sources(sainsburys.STORE, sains_catalogs, sainsburys.convert)
    assert len(beers) == 1
    assert beers[0]["sku"] == "12345"
    assert beers[0]["pack_count"] == 4
    assert beers[0]["unit_ml"] == 330
    assert beers[0]["is_alcohol_free"] is True

    tesco_sources = [
        {
            "url": tesco.URL,
            "total": 1,
            "pages": [
                [
                    {
                        "id": "999",
                        "title": "Clubcard Lager 4x440ml 4.5%",
                        "category": "Lager",
                        "brand": "Brand",
                        "price": 6.5,
                        "unitPrice": 3.69,
                        "unit": "litre",
                        "inStock": True,
                        "image": None,
                        "url": "https://www.tesco.com/products/999",
                        "offers": [{"text": "£5.50 Clubcard Price"}],
                    }
                ]
            ],
        }
    ]
    t_beers = gb_common.normalize_sources(tesco.STORE, tesco_sources, tesco.convert)
    assert t_beers[0]["price_gbp"] == 5.5
    assert t_beers[0]["regular_price_gbp"] == 6.5

    ocado_rows = [
        {
            "sku": "77",
            "title": "Ocado Stout 440ml",
            "brand": "Brew",
            "category": "Beer / Stout",
            "size": "440ml",
            "price": 3.0,
            "in_stock": True,
            "details": {"abv": "5.2%"},
        }
    ]
    o_beers = asda_ocado_common.normalize_rows("ocado_uk", ocado_rows)
    assert len(o_beers) == 1
    assert o_beers[0]["abv"] == 5.2


def test_collect_gb_accepts_a_small_lidl_and_reports_a_failed_shop(monkeypatch: Any, tmp_path: Path) -> None:
    write_daily_delta(
        tmp_path / "listings",
        "2026-12-01",
        {
            ("lidl_uk", "beer_gb", "l-1"): {
                "store": "lidl_uk",
                "drink": "beer_gb",
                "sku": "l-1",
                "title": "Lidl Lager 1",
                "price_gbp": 1.5,
            },
        },
        touched_scopes={("lidl_uk", "beer_gb")},
        status_lines=[{"store": "lidl_uk", "drink": "beer_gb", "seen": 1}],
    )

    def fake_collect_store(store: str, drink: str, **_cache: Any) -> list[dict[str, Any]]:
        if store == "lidl_uk":
            return [
                {"store": "lidl_uk", "drink": "beer_gb", "sku": f"l-{i}", "title": f"Lidl {i}", "price_gbp": 1.6}
                for i in range(4)
            ]
        raise RuntimeError("transient outage")

    monkeypatch.setattr(cli, "collect_store", fake_collect_store)

    collect_gb = ["--data-dir", str(tmp_path), "collect", "--drink", "beer_gb", "--date", "2026-12-02"]
    collect_gb += ["--store", "lidl_uk", "--store", "aldi_uk"]
    # Any failed shop makes collect return non-zero while still saving healthy shops + error status
    assert cli.main(collect_gb) == 1
    gb_state, gb_fresh = replay_deltas(tmp_path / "listings", drink="beer_gb")
    assert sum(1 for k in gb_state if k[0] == "lidl_uk") == 4
    assert "transient outage" in gb_fresh[("aldi_uk", "beer_gb")]["last_error"]


def test_classify_leaves_failed_wines_for_the_next_run(monkeypatch: Any, tmp_path: Path) -> None:
    listings = {
        ("ah", "wine", f"{i}"): {
            "store": "ah",
            "drink": "wine",
            "sku": f"{i}",
            "title": f"Test Wine {i}",
            "price_eur": 7.99,
        }
        for i in range(5)
    }
    write_daily_delta(
        tmp_path / "listings",
        "2026-12-02",
        listings,
        touched_scopes={("ah", "wine")},
        status_lines=[{"store": "ah", "drink": "wine", "seen": 5}],
    )

    monkeypatch.setenv("ALBERTWINE_LLM_URL", "https://example.test/v1")
    monkeypatch.setenv("ALBERTWINE_LLM_MODEL", "test-model")
    monkeypatch.setenv("ALBERTWINE_LLM_API_KEY", "test-key")

    def fake_search(query: str, _hits: int) -> list[dict[str, Any]]:
        if query == "Test Wine 4":
            raise TimeoutError("simulated timeout")
        return []

    monkeypatch.setattr(vivino, "discover_algolia_config", lambda: ("app", "key", "index"))
    monkeypatch.setattr(vivino, "fetch_grapes_catalog", lambda: {})
    monkeypatch.setattr(vivino, "_search", fake_search)

    def fake_llm(payload: list[dict[str, Any]], **kwargs: Any) -> list[dict[str, Any]]:
        if any(item["sku"] == "2" for item in payload):
            raise RuntimeError("simulated 502")
        return [
            {
                "store": item["store"],
                "sku": item["sku"],
                "sellable_wine": True,
                "color": "red",
                "volume_ml": 750,
                "own_label": True,
                "vivino_wine_id": None,
                "main_grape": None,
                "confidence": "high",
            }
            for item in payload
        ]

    monkeypatch.setattr(classify, "_call_openai_compat", fake_llm)
    summary = classify.classify_pending_wines(
        data_dir=tmp_path,
        day="2026-12-02",
        batch_size=2,
        workers=2,
    )
    assert summary["pending"] == 5
    assert summary["classified"] == 2
    assert summary["failed_searches"] == 1
    assert summary["failed_batches"] == 1

    matches, _ = replay_deltas(tmp_path / "matches", drink="wine")
    assert ("ah", "wine", "0") in matches
    assert ("ah", "wine", "1") in matches
    assert ("ah", "wine", "2") not in matches
    assert ("ah", "wine", "4") not in matches


def test_cmd_collect_runs_stores_in_parallel_and_passes_cached_records(monkeypatch: Any, tmp_path: Path) -> None:
    import threading
    import time

    write_daily_delta(
        tmp_path / "listings",
        "2026-12-01",
        {
            ("ah", "wine", "1"): {"store": "ah", "drink": "wine", "sku": "1", "title": "A", "price_eur": 7.0},
            ("dirk", "wine", "2"): {"store": "dirk", "drink": "wine", "sku": "2", "title": "D", "price_eur": 6.0},
        },
        touched_scopes={("ah", "wine"), ("dirk", "wine")},
        status_lines=[
            {"store": "ah", "drink": "wine", "seen": 1},
            {"store": "dirk", "drink": "wine", "seen": 1},
        ],
    )

    active = 0
    max_active = 0
    lock = threading.Lock()
    received_caches: dict[str, set[str]] = {}

    def fake_collect(store: str, drink: str, *, cached_records: Any, **_kw: Any) -> list[dict[str, Any]]:
        nonlocal active, max_active
        with lock:
            active += 1
            max_active = max(max_active, active)
            received_caches[store] = set((cached_records or {}).keys())
        time.sleep(0.12)
        with lock:
            active -= 1
        return [
            {"store": store, "drink": drink, "sku": f"{i}", "title": f"{store} {i}", "price_eur": 8.0}
            for i in range(12)
        ]

    monkeypatch.setattr(cli, "collect_store", fake_collect)
    collect = ["--data-dir", str(tmp_path), "collect", "--drink", "wine", "--date", "2026-12-02"]
    assert cli.main([*collect, "--store", "ah", "--store", "dirk"]) == 0
    assert max_active == 2
    assert received_caches == {"ah": {"1"}, "dirk": {"2"}}


def test_collect_reports_a_shop_that_returns_nothing_and_keeps_its_listings(monkeypatch: Any, tmp_path: Path) -> None:
    old = {("vomar", "wine", "1"): {"store": "vomar", "drink": "wine", "sku": "1", "title": "V", "price_eur": 5.0}}
    write_daily_delta(
        tmp_path / "listings",
        "2026-12-07",
        old,
        touched_scopes={("vomar", "wine")},
        status_lines=[{"store": "vomar", "drink": "wine", "seen": 1}],
    )
    monkeypatch.setattr(cli, "collect_store", lambda *_a, **_kw: [])

    collect = ["--data-dir", str(tmp_path), "collect", "--drink", "wine", "--store", "vomar", "--date", "2026-12-08"]
    assert cli.main(collect) == 1
    listings, status = replay_deltas(tmp_path / "listings")
    assert listings == old
    assert status["vomar", "wine"]["last_ok"] == "2026-12-07"
    assert status["vomar", "wine"]["last_error"] == "collector returned no listings"


def test_select_refresh_skus_retries_incomplete_and_rotates() -> None:
    from datetime import date, timedelta

    from albertwine.stores.common import select_refresh_skus

    incomplete = [f"inc-{i:03d}" for i in range(50)]
    complete = [f"ok-{i:03d}" for i in range(140)]

    day1 = select_refresh_skus(incomplete, complete, day="2026-12-04", incomplete_budget=20, revalidate_period_days=14, revalidate_budget=15)
    # Deterministic on same day
    assert day1 == select_refresh_skus(incomplete, complete, day="2026-12-04", incomplete_budget=20, revalidate_period_days=14, revalidate_budget=15)
    assert sum(1 for s in day1 if s.startswith("inc-")) == 20
    assert 1 <= sum(1 for s in day1 if s.startswith("ok-")) <= 15

    # Rotates across days so 100% of a small shop (206 complete, budget=8) and Ocado (561 complete, budget=15) get covered
    base = date(2026, 12, 1)
    small_complete = [f"w-{i:04d}" for i in range(206)]
    seen_small: set[str] = set()
    for offset in range(26):
        d = (base + timedelta(days=offset)).isoformat()
        seen_small.update(
            select_refresh_skus([], small_complete, day=d, incomplete_budget=6, revalidate_period_days=14, revalidate_budget=8)
        )
    assert seen_small == set(small_complete)

    ocado_complete = [f"o-{i:04d}" for i in range(561)]
    seen_ocado: set[str] = set()
    for offset in range(38):
        d = (base + timedelta(days=offset)).isoformat()
        seen_ocado.update(
            select_refresh_skus([], ocado_complete, day=d, incomplete_budget=15, revalidate_period_days=14, revalidate_budget=15)
        )
    assert seen_ocado == set(ocado_complete)

    seen_inc: set[str] = set()
    for offset in range(3):
        d = (base + timedelta(days=offset)).isoformat()
        seen_inc.update(
            select_refresh_skus(incomplete, [], day=d, incomplete_budget=20, revalidate_period_days=14, revalidate_budget=15)
        )
    assert seen_inc == set(incomplete)


def test_beerrepublic_retries_incomplete_on_fresh_day_and_stays_idempotent_on_rerun(
    monkeypatch: Any, tmp_path: Path
) -> None:
    write_daily_delta(
        tmp_path / "listings",
        "2026-12-03",
        {
            ("beerrepublic", "beer", "br-ok"): {
                "store": "beerrepublic",
                "drink": "beer",
                "sku": "br-ok",
                "title": "Complete Beer",
                "abv": 6.0,
                "unit_ml": 440,
                "price_eur": 4.5,
            },
            ("beerrepublic", "beer", "br-missing"): {
                "store": "beerrepublic",
                "drink": "beer",
                "sku": "br-missing",
                "title": "Missing Vol Beer",
                "price_eur": 5.0,
            },
        },
        touched_scopes={("beerrepublic", "beer")},
        status_lines=[{"store": "beerrepublic", "drink": "beer", "seen": 2}],
    )

    seen_calls: list[dict[str, Any]] = []

    def fake_fetch(known: dict[str, Any]) -> list[dict[str, Any]]:
        seen_calls.append(known)
        return [
            {
                "store": "beerrepublic",
                "sku": f"br-{i}",
                "title": f"Beer {i}",
                "price_eur": 4.0,
                **({"unit_ml": 440, "abv": 6.0} if i < 10 else {}),
            }
            for i in range(12)
        ]

    monkeypatch.setattr(beer, "fetch_beerrepublic_beers", fake_fetch)
    collect = ["--data-dir", str(tmp_path), "collect", "--drink", "beer", "--store", "beerrepublic", "--date", "2026-12-04"]
    assert cli.main(collect) == 0
    # Fresh run omits incomplete SKU (`br-missing`) so BeerRepublic retries its HTML page
    assert seen_calls[0] == {"br-ok": (6.0, 440)}

    assert cli.main(collect) == 0
    # Same-day rerun includes all SKUs seen today (including still-blank ones) to avoid backlog churn
    assert "br-11" in seen_calls[1]


def _pdf(*texts: tuple[int, int, int, str]) -> bytes:
    """Build a one-page PDF with (x, y, font size, text) on it."""
    stream = "".join(f"BT /F1 {size} Tf {x} {y} Td ({text}) Tj ET\n" for x, y, size, text in texts).encode("latin-1")
    objects = [
        b"<</Type/Catalog/Pages 2 0 R>>",
        b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
        b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 500 750]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>",
        b"<</Length %d>>stream\n%sendstream" % (len(stream), stream),
        b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica/Encoding/WinAnsiEncoding>>",
    ]
    out, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj%sendobj\n" % (number, body)
    xref = b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    return out + b"xref\n0 6\n0000000000 65535 f \n%strailer<</Size 6/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % (xref, len(out))


def test_lidl_combines_reviews_with_the_wines_in_its_flyers(monkeypatch: Any, tmp_path: Path) -> None:
    from albertwine.stores.nl import lidl

    today = amsterdam_today()
    review = """<h3 class="winebyslug__name">Allini</h3><h5 class="winebyslug__labels">Merlot Puglia 2025</h5>
        <table class="table wineinfo__salepoints--table"><tr><td>%s</td><td>4,99</td></tr></table>"""
    pdf = _pdf(
        (40, 600, 11, "Allini Merlot Puglia"), (40, 590, 8, "rode wijn 0,75 l"), (40, 550, 40, "3.99"),
        (60, 600, 12, "Lidl Plus"), (90, 580, 10, "4.99"),
        (240, 600, 11, "Brut Champagne"), (240, 590, 8, "0,75 l"), (240, 550, 40, "12.99"),
        (40, 300, 11, "Bakkerij oliebollen"), (40, 290, 11, "Cava brut"), (40, 280, 8, "0,75 l"), (40, 240, 40, "2.99"),
    )
    flyer = {"pdfUrl": "https://assets.test/f.pdf", "startDate": "2020-01-01", "offerStartDate": today, "offerEndDate": today,
             "pages": [{"number": 1, "keyWords": "wijn", "image": "https://assets.test/p1.jpg"}]}
    pages = {
        "/wijn/?": '<a href="https://www.degrotehamersma.nl/wijn/rood/11/allini/">'
                   '<a href="https://www.degrotehamersma.nl/wijn/rood/12/elders/">',
        "/alcoholvrij/?": "",
        "/rood/11/": review % "Lidl",
        "/rood/12/": review % "Gall &amp; Gall",
        "service-contact-folders": "/folders/hah-wk52/",
        "flyer_identifier=hah-wk52": json.dumps({"flyer": flyer}),
    }
    downloads = []

    def fake_http(url: str, timeout: int = 25) -> bytes:
        if url.endswith(".pdf"):
            downloads.append(url)
            return pdf
        return next(body for part, body in pages.items() if part in url).encode()

    monkeypatch.setenv("ALBERTWINE_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(lidl, "http_request", fake_http)
    monkeypatch.setattr(lidl, "_pdf_version", lambda url: "v1")

    rows = {row["title"]: row for row in collect_nl_wine("lidl")}
    assert set(rows) == {"Allini Merlot Puglia", "Brut Champagne"}
    merlot = rows["Allini Merlot Puglia"]
    assert (merlot["price_eur"], merlot["price_was_eur"], merlot["promo_eligibility"]) == (3.99, 4.99, "CARD_ONLY")
    assert (merlot["bonus_start_date"], merlot["bonus_end_date"]) == (today, today)
    assert rows["Brut Champagne"]["price_eur"] == 12.99

    collect_nl_wine("lidl")
    assert len(downloads) == 1  # the unchanged PDF came from the cache


def test_sainsburys_missing_payload_fails_run(monkeypatch: Any) -> None:
    import pytest

    from albertwine.stores.gb import sainsburys_cffi

    class FakeResp:
        status_code = 200
        text = "<html><body>no flight payload</body></html>"

    class FakeSess:
        def get(self, url: str, **kwargs: Any) -> FakeResp:
            return FakeResp()

    monkeypatch.setattr(sainsburys_cffi.time, "sleep", lambda _s: None)
    monkeypatch.setattr(sainsburys_cffi.requests, "Session", lambda **kw: FakeSess())
    with pytest.raises(RuntimeError, match="Missing productImpressions payload"):
        sainsburys_cffi.fetch_page(FakeSess(), "beer/c:1019285", 3, max_attempts=2)


def test_asda_ms_waitrose_stop_uncached_pdps_after_throttle(monkeypatch: Any) -> None:
    import pytest

    from albertwine.stores.gb import asda, ms, waitrose

    # 1. Asda: after a 429 on the first uncached PDP, workers=1 must not dispatch remaining uncached PDPs
    asda_calls: list[str] = []
    monkeypatch.setattr(
        asda,
        "_algolia_query",
        lambda *_a, **_kw: {"facets": {"PRIMARY_TAXONOMY.AISLE_NAME": {"Beer": 5}}},
    )
    monkeypatch.setattr(
        asda,
        "_algolia_multi_query",
        lambda *_a, **_kw: [
            {
                "nbHits": 4,
                "hits": [
                    {
                        "CIN": f"sku-{i}",
                        "NAME": f"Beer {i} 440ml",
                        "BRAND": "Brew",
                        "IS_BWS": True,
                        "PACK_SIZE": "440ml",
                        "PRICES": {"EN": {"PRICE": 2.0}},
                        "STOCK": {asda.ASDA_DEFAULT_STORE_ID: 10},
                        "PRIMARY_TAXONOMY": {"AISLE_NAME": "Beer"},
                    }
                    for i in range(4)
                ],
            },
            {"nbHits": 0, "hits": []},
            {"nbHits": 0, "hits": []},
        ],
    )

    def fake_asda_pdp(_sess: Any, url: str) -> dict[str, Any]:
        asda_calls.append(url)
        return {"error": 429}

    monkeypatch.setattr(asda, "_fetch_pdp_detail", fake_asda_pdp)
    rows = asda._collect_rows(cached_records=None, workers=1)
    assert len(asda_calls) == 1
    assert sum(1 for r in rows if r["details"].get("error") == "throttled") == 3

    # 2. M&S: after 429 on first uncached PDP, remaining uncached PDPs are NOT requested and collect raises
    ms_pdp_calls: list[str] = []

    class FakeMSResp:
        def __init__(self, status: int, text: str = "", payload: Any = None) -> None:
            self.status_code = status
            self.text = text
            self._payload = payload

        def json(self) -> Any:
            return self._payload

    class FakeMSSess:
        class _Cookies:
            def set(self, *_a: Any, **_kw: Any) -> None:
                pass

        cookies = _Cookies()

        def get(self, url: str, **kwargs: Any) -> FakeMSResp:
            if "/food/l/" in url:
                return FakeMSResp(200, text='<script>window.__INITIAL_STATE__={"categoryId":"cat1"}</script>')
            if "/_data/api/fetch-plp" in url:
                return FakeMSResp(
                    200,
                    payload={
                        "pagination": {"totalPages": 1, "totalItems": 4},
                        "productLists": {
                            "main": [
                                {
                                    "id": f"ms-{i}",
                                    "title": f"MS Beer {i}",
                                    "price": {"currentPrice": 2.5},
                                    "weight": "440ml",
                                    "stockLevelIndicator": {"trackingValue": "in_stock"},
                                    "seoUrl": f"/food/p/ms-{i}",
                                }
                                for i in range(4)
                            ]
                        },
                    },
                )
            ms_pdp_calls.append(url)
            return FakeMSResp(429, text="throttled")

    monkeypatch.setattr(ms.time, "sleep", lambda _s: None)
    monkeypatch.setattr(ms, "_extract_view_model", lambda _u, _h: {"categoryId": "cat1"})
    monkeypatch.setattr(ms.cffi_requests, "Session", lambda **kw: FakeMSSess())
    with pytest.raises(RuntimeError, match="M&S PDP"):
        ms.collect(cached_records=None, workers=1)
    assert len(ms_pdp_calls) == 1

    # 3. Waitrose: after 429 on first uncached PDP, remaining uncached PDPs are NOT requested and collect raises
    w_pdp_calls: list[str] = []

    class FakeWResp:
        def __init__(self, status: int, text: str = "", payload: Any = None) -> None:
            self.status_code = status
            self.text = text
            self._payload = payload

        def json(self) -> Any:
            return self._payload

    class FakeWSess:
        def get(self, url: str, **kwargs: Any) -> FakeWResp:
            if "/ecom/shop/browse/" in url:
                return FakeWResp(200, text="ok")
            w_pdp_calls.append(url)
            return FakeWResp(429, text="throttled")

        def post(self, url: str, **kwargs: Any) -> FakeWResp:
            return FakeWResp(
                200,
                payload={
                    "productsInResultset": 4,
                    "componentsAndProducts": [
                        {
                            "searchProduct": {
                                "id": f"id-{i}",
                                "lineNumber": f"w-{i}",
                                "name": f"Waitrose Beer {i}",
                                "size": "440ml",
                                "displayPrice": "£2.50",
                                "currentSaleUnitPrice": {"price": {"amount": 2.5}},
                            }
                        }
                        for i in range(4)
                    ],
                },
            )

    monkeypatch.setattr(waitrose.time, "sleep", lambda _s: None)
    monkeypatch.setattr(
        waitrose,
        "_extract_next_props",
        lambda _u, _h: {"category": "c1", "response": {"totalMatches": 4}},
    )
    monkeypatch.setattr(waitrose.cffi_requests, "Session", lambda **kw: FakeWSess())
    with pytest.raises(RuntimeError, match="Waitrose PDP"):
        waitrose.collect(cached_records=None, workers=1)
    assert len(w_pdp_calls) == 1


def test_xvfb_display_allocates_distinct_numbers() -> None:
    from albertwine.stores.gb.common import xvfb_display

    with xvfb_display() as d1:
        with xvfb_display() as d2:
            assert d1 != d2
    with xvfb_display() as d3:
        assert d3 == d1


def test_gall_collect_handles_injected_promo_tiles_and_rejects_truncation(monkeypatch: Any) -> None:
    import pytest

    from albertwine.stores.nl import gall

    def _make_card(sku: str) -> dict[str, Any]:
        return {"product": {"id": sku, "name": f"Wine {sku}", "category": "Wijn/Rood", "price": 9.99}}

    # Simulate /mousserende-wijn/: total=335, page 0 has 13 injected editorial tiles (35 products),
    # chunks 48..288 have 48 products each (288), and chunk 336 has the final 12 products -> 335 exact.
    def fake_fetch_ok(path: str, start: int, page_size: int, *, allow_empty: bool = False):
        if path == "/mousserende-wijn/":
            if start == 0:
                return ([_make_card(f"m-{i}") for i in range(35)], 335)
            if start in (48, 96, 144, 192, 240, 288):
                return ([_make_card(f"m-{start + i}") for i in range(48)], 335)
            if start == 336:
                return ([_make_card(f"m-{start + i}") for i in range(12)], 335)
            return ([], 335)
        if path == "/wijn/":
            # Simulate 2-SKU mid-fetch churn (total 100 -> 98 received at real tail)
            if start == 0:
                return ([_make_card(f"w-{i}") for i in range(36)], 100)
            if start == 48:
                return ([_make_card(f"w-{48 + i}") for i in range(48)], 100)
            if start == 96:
                return ([_make_card(f"w-{96 + i}") for i in range(14)], 98)
            return ([], 98)
        return ([_make_card(f"p-{i}") for i in range(20)], 20)

    monkeypatch.setattr(gall, "_fetch_chunk", fake_fetch_ok)
    cards = gall.collect(page_size=48, workers=4)
    assert len(cards) == 335 + 98 + 20

    # Real truncation (missing final chunk -> 323 of 335) must still fail loudly
    def fake_fetch_truncated(path: str, start: int, page_size: int, *, allow_empty: bool = False):
        if path == "/mousserende-wijn/" and start >= 336:
            return ([], 335)
        return fake_fetch_ok(path, start, page_size, allow_empty=allow_empty)

    monkeypatch.setattr(gall, "_fetch_chunk", fake_fetch_truncated)
    with pytest.raises(ValueError, match="/mousserende-wijn/"):
        gall.collect(page_size=48, workers=4)


def test_hoogvliet_tolerates_cdn_count_drift_and_rejects_truncation(monkeypatch: Any) -> None:
    import pytest

    from albertwine.stores.nl import hoogvliet

    def _hv_item(sku: str) -> dict[str, Any]:
        return {
            "sku": sku,
            "display_name": f"Hoogvliet Wine {sku}",
            "categories": [{"name": "Rood", "url_path": "bier-wijn-sterke-drank/wijn/rood"}],
            "sub_title_attributes": {"volume": "750", "unit": "ml"},
            "metadata": "{}",
            "price_range": {"minimum_price": {"regular_price": {"value": 6.99}, "final_price": {"value": 6.99}}},
            "stock_status": "IN_STOCK",
            "product_information": [],
            "product_link": f"/product/{sku}",
        }

    # Page 1 cached at total_count=41 (2 pages), page 2 revalidated to total_count=42 (3 pages) with 1 boundary dup
    pages_drift = {
        1: {"page": 1, "total_count": 41, "totalPages": 2, "items": [_hv_item(f"h-{i}") for i in range(20)]},
        2: {"page": 2, "total_count": 42, "totalPages": 3, "items": [_hv_item("h-19")] + [_hv_item(f"h-{20 + i}") for i in range(19)]},
        3: {"page": 3, "total_count": 42, "totalPages": 3, "items": [_hv_item("h-39"), _hv_item("h-40")]},
    }
    monkeypatch.setattr(hoogvliet, "fetch_page", lambda pg: pages_drift[pg])
    recs = hoogvliet.fetch_hoogvliet_wines()
    assert len(recs) == 41

    # Missing a whole page (21 of 42) must still fail loudly
    pages_trunc = {
        1: {"page": 1, "total_count": 42, "totalPages": 2, "items": [_hv_item(f"h-{i}") for i in range(20)]},
        2: {"page": 2, "total_count": 42, "totalPages": 2, "items": [_hv_item("h-20")]},
    }
    monkeypatch.setattr(hoogvliet, "fetch_page", lambda pg: pages_trunc[pg])
    with pytest.raises(ValueError, match="Incomplete catalogue"):
        hoogvliet.fetch_hoogvliet_wines()


def test_wijnbeurs_discount_is_a_bottle_price_even_when_sold_per_six(monkeypatch: Any, tmp_path: Path) -> None:
    from albertwine.stores.nl import wijnbeurs

    def amount(value: float) -> dict[str, Any]:
        return {"amount": {"value": value, "currency": "EUR"}}

    attributes = {"pf_type": "Mousserend", "import_productincrement": "6", "p_vpe_content": "0.750000",
                  "pf_country": "Italië", "pf_region": ["Veneto"], "pf_grape": "Glera"}
    product = {"sku": "bella", "name": "Bella Vittoria Prosecco", "urlKey": "bella", "inStock": True,
               "attributes": [{"name": k, "value": v} for k, v in attributes.items()],
               "price": {"regular": amount(11.99), "final": amount(9.99)}}
    page = {"data": {"productSearch": {"page_info": {"total_pages": 1}, "items": [{"productView": product}]}}}
    config = {"public": {"default": {"commerce-endpoint": "https://example.test/graphql"}}}
    monkeypatch.setattr(wijnbeurs, "http_request",
                        lambda url, **kw: json.dumps(config if url.endswith("config.json") else page).encode())

    wine, = collect_nl_wine("wijnbeurs")
    assert (wine["country"], wine["region"], wine["grape"]) == ("Italië", "Veneto", "Glera")
    match = {"store": "wijnbeurs", "drink": "wine", "sku": "bella", "sellable_wine": True, "color": "sparkling",
             "vivino_wine_id": 1, "vivino_rating": 4.0, "vivino_ratings_count": 500}
    key = ("wijnbeurs", "wine", "bella")
    for kind, rec in (("listings", wine), ("matches", match)):
        write_daily_delta(tmp_path / kind, "2026-12-24", {key: rec}, touched_scopes={key[:2]})
    build_wine_site(data_dir=tmp_path, out_dir=tmp_path / "out", today_nl="2026-12-24")
    row, = json.loads((tmp_path / "out" / "wines-extra.json").read_text())["wines"]
    assert (row["promo_price_eur"], row["regular_price_eur"], row["online_min_order_qty"]) == (9.99, 11.99, 6)
    assert "is_multibuy" not in row


def test_jumbo_reads_yearless_promotion_dates_and_ignores_slogans() -> None:
    from albertwine.stores.nl.jumbo import extract_promo_info

    def day(date: int, month: str) -> dict[str, Any]:
        return {"date": date, "monthShort": month}

    crate = {"price": {"promoPrice": 2399}, "promotions": [
        {"tags": [{"text": "voor 23,99"}], "start": day(1, "jan"), "end": day(5, "jan")}]}
    today = amsterdam_today()
    promo = extract_promo_info(crate, 27.95, today)
    assert (promo["price_eur"], promo["price_was_eur"], promo["is_offer"]) == (23.99, 27.95, True)
    assert promo["bonus_start_date"] <= today

    slogan = {"price": {}, "promotions": [{"tags": [{"text": "Vanaf 4,99"}, {"text": "OP=OP"}]}]}
    promo = extract_promo_info(slogan, 12.99, today)
    assert (promo["price_eur"], promo["is_offer"], promo["discount_desc"]) == (12.99, False, None)


def test_shop_text_is_cleaned_to_what_the_shop_means() -> None:
    from albertwine.stores.nl import gall, okhuysen

    nested = r'''{\"item_id\":\"1\",\"item_name\":\"X\",\"item_brand\":\"Terre de l'\\u00c9lu\",'''
    nested += r'''\"item_category\":\"Ros\\u00e9 wijn\",\"price\":9.5,\"discount\":0}'''
    item = okhuysen.parse_ga4_items(nested)["1"]
    assert (item["item_brand"], item["item_category"]) == ("Terre de l'Élu", "Rosé wijn")
    quoted = okhuysen.parse_ga4_items(nested.replace(r"\"X\"", r"\"Maupiti \\\"Rouge\\\"\""))["1"]
    assert quoted["item_name"] == 'Maupiti "Rouge"'

    card = {"product": {"id": 1, "name": "Merlot", "category": "Wijn/Rood", "price": 10.0}, "href": "/1"}
    sticker = gall.normalize({**card, "labels": ["Zacht &\n Fruitig 2e halve prijs Nieuw"]})
    assert (sticker["multibuy_desc"], sticker["multibuy_effective_unit_eur"]) == ("2e halve prijs", 7.5)
    assert gall.normalize({**card, "labels": ["Wijnbox Gratis verzending"]})["discount_desc"] is None
    assert gall.normalize({**card, "labels": ["2e 50% korting"]})["min_qualifying_qty"] == 2


def test_second_one_free_is_a_multibuy_at_albert_heijn() -> None:
    from albertwine.stores.nl.ah import evaluate_discount

    offer = evaluate_discount({"currentPrice": 8.0, "bonusMechanism": "2e gratis"})
    assert (offer["min_qualifying_qty"], offer["effective_unit_eur"]) == (2, 4.0)


def test_aldi_beer_offer_shows_the_old_price(monkeypatch: Any) -> None:
    from albertwine.stores.nl import aldi, collect_nl_beer

    hit = {"objectID": "7", "name": "Schultenbräu Pils 0,5 l", "currentPrice": {
        "priceValue": 0.79, "strikePrice": {"strikePriceValue": 0.99}}}
    results = {"props": {"pageProps": {"algoliaState": {"initialResults": {"x": {"results": [{"hits": [hit]}]}}}}}}
    page = f'<script id="__NEXT_DATA__" type="application/json">{json.dumps(results)}</script>'
    monkeypatch.setattr(aldi, "http_request", lambda url, **kw: page.encode())

    beer_, = collect_nl_beer("aldi")
    assert (beer_["price_eur"], beer_["price_was_eur"], beer_["is_offer"]) == (0.79, 0.99, True)


def test_makro_prices_available_packs_across_branches(monkeypatch, tmp_path):
    from albertwine.stores.nl import makro

    branches = {"1": {"city": "Amsterdam"}, "2": {"city": "Den Bosch"}}
    skus = ["A0032", "G0032"]
    monkeypatch.setattr(makro, "http_request", lambda *a, **kw: b'window.exploreOnlineVisibleStores=["1","2"];')
    monkeypatch.setenv("ALBERTWINE_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(makro, "select_refresh_skus", lambda *args, **kwargs: set())
    identity_calls = []
    def api(path, **params):
        if path.startswith("cia/"):
            return {"storeInformationMap": branches}
        if path.endswith("/search"):
            return {"page": 1, "resultIds": skus, "totalPages": 1, "amount": 2,
                    "results": {s: {"stores": ["1", "2"]} for s in skus}}
        ids = {"bettyVariantId": skus[0], "articleNumber": "A", "variantNumber": "0032"}
        packs = {n: {"bundleId": dict(ids, bundleNumber=n), "bundleSize": count,
                     "description": "Test Merlot 75 cl"} for n, count in (("B", 1), ("C", 6))}
        wine = {"categories": [], "group": {"mainGroupName": "RODE WIJN"}, "bundles": packs}
        if params["attribute"] == makro.TAXONOMY:
            identity_calls.append(params["ids"])
            glass = {"categories": [], "group": {"mainGroupName": "GLAZEN"}}
            return {"result": {"A": {"variants": {"0032": wine}}, "G": {"variants": {"0032": glass}}}}
        if params["attribute"] == makro.IDENTITY_FIELDS:
            return {"result": {"A": {"variants": {"0032": wine}}}}
        if params["attribute"] == makro.PACK_FIELDS:
            assert params["storeIds"] == "1,2"
        else:
            branch = params["storeIds"]
            if params["attribute"] == makro.OFFER_FIELDS:
                assert params["ids"] == ["A0032B"]
                del packs["C"]
            else:
                assert params["ids"] == ["A0032"]
            for number, pack in packs.items():
                pack["availability"] = "UNAVAILABLE" if branch == "1" and number == "B" else "AVAILABLE"
                price = 10.89 if number == "C" else {"1": 6.05, "2": 12.10}[branch]
                pack["stores"] = {branch: {"sellingPriceInfo": {
                    "valid": True, "currency": "EUR", "finalPrice": price,
                    "promotionLabels": {}, "grossStrikeThrough": None,
                    "dnrInfo": {"1": {"logic": "ML", "name": "3 = 2 OP WIJN"}},
                }}}
        return {"result": {"A": {"variants": {"0032": wine}}}}

    monkeypatch.setattr(makro, "_get", api)
    cached = None
    for _ in range(2):
        wine, = collect_nl_wine("makro", cached_records=cached)
        cached = {wine["sku"]: wine}
        assert (wine["title"], wine["volume_ml"], wine["wine_type"]) == ("Test Merlot", 750, "red")
        assert (wine["price_eur"], wine["price_branch"]) == (12.10, "Den Bosch")
        assert wine["min_qualifying_qty"] == 3
        assert wine["multibuy_effective_unit_eur"] == 8.07
    assert identity_calls == [skus]

    # A missing branch quote or a throttle must leave the successful same-day
    # delta intact, including a product added earlier that day.
    import urllib.error

    args = ["--data-dir", str(tmp_path), "collect", "--drink", "wine", "--store", "makro", "--date", "2026-12-05",
            "--no-shrink-guard"]
    assert cli.main(args) == 0
    before, _ = replay_deltas(tmp_path / "listings")
    assert set(before) == {("makro", "wine", skus[0])}
    for fault in ("missing", "throttled"):
        def incomplete(path, **params):
            if params.get("attribute") == makro.QUOTE_FIELDS:
                if fault == "throttled":
                    raise urllib.error.HTTPError(path, 429, "Too Many Requests", {}, None)
                return {"result": {}}
            return api(path, **params)

        monkeypatch.setattr(makro, "_get", incomplete)
        assert cli.main(args) != 0
        after, status = replay_deltas(tmp_path / "listings")
        assert after == before
        assert status["makro", "wine"]["last_ok"] == "2026-12-05"
        assert status["makro", "wine"]["last_error"]


def test_makro_bulk_discount_uses_displayed_net_tier_price() -> None:
    from albertwine.stores.nl.makro import _offer

    offer = _offer({
        "netPrice": 5.25, "finalPrice": 6.35, "vatPercent": 0.21,
        "promotionLabels": {"dnr": {}},
        "dnrInfo": {"1": {"type": "002", "logic": "QD", "name": "Bulkbeloning wijn kies en mix",
                          "levels": {"6.00": {"value": "10.00"}}}},
    })
    assert "mix and match" in offer["multibuy_desc"]
    assert offer["regular_price_eur"] == 6.35
    assert offer["multibuy_effective_unit_eur"] == 5.72


def test_beer_search_queries_keep_identity_tokens_and_merge_round_robin() -> None:
    from albertwine import classify

    hazy = {"store": "tesco_uk", "drink": "beer_gb", "title": "BrewDog Hazy Jane 4x330ml", "brand": "BrewDog", "abv": 5.0}
    hazy_qs = untappd.build_beer_search_queries(hazy, is_gb=True)
    assert any("Hazy Jane" in q for q in hazy_qs)
    assert any(q.endswith("UK") for q in hazy_qs)
    assert any("5" in q for q in hazy_qs)
    tropical = {**hazy, "title": "BrewDog Hazy Jane Tropical New England IPA 4x330ml"}
    assert "BrewDog Hazy Jane Tropical" in untappd.build_beer_search_queries(tropical, is_gb=True)

    af = {"store": "jumbo", "drink": "beer", "title": "Leffe Blond 0.0% 24-pack", "brand": "Leffe", "abv": 0.0}
    af_qs = untappd.build_beer_search_queries(af, is_gb=False)
    assert any("0.0" in q for q in af_qs)
    assert "Leffe Blond" in af_qs
    low = untappd.build_beer_search_queries({"title": "Adnams Ghost Ship 0,5% 500ml"})
    assert "Adnams Ghost Ship 0.5" in low
    assert not any("0.0" in q for q in low)

    # Round-robin merge guarantees hits from query 2 survive even when query 1 fills 10+ hits.
    q1_hits = [{"bid": i, "beer_name": f"Wrong {i}", "brewery_name": "X", "beer_abv": 5.0} for i in range(1, 16)]
    q2_hits = [{"bid": 999, "beer_name": "Exact Match", "brewery_name": "BrewDog", "beer_abv": 5.0}]
    merged = classify.merge_beer_candidates(["q1", "q2"], {"q1": q1_hits, "q2": q2_hits}, limit=10)
    assert 999 in merged
    assert len(merged) == 10

    # LLM payload carries raw retailer context and excludes Untappd popularity/ratings.
    payload = classify.build_beer_llm_payload(
        {
            **hazy,
            "sku": "305529260",
            "origin": "Scotland",
            "brewer": "BrewDog",
            "category": "Craft Beer",
            "product_url": "https://example.test/hazy",
        },
        [{"bid": 3560731, "beer_name": "Hazy Jane", "brewery_name": "BrewDog", "type_name": "IPA", "beer_abv": 5.0, "rating": 3.7, "ratings_count": 200000}],
        drink="beer_gb",
    )
    assert payload["market"] == "GB"
    assert payload["origin"] == "Scotland"
    assert payload["brewer"] == "BrewDog"
    assert "rating" not in payload["untappd_candidates"][0]
    assert "ratings_count" not in payload["untappd_candidates"][0]


def test_albert_heijn_offer_still_applies_on_its_last_day(monkeypatch: Any) -> None:
    from albertwine.stores.nl import ah

    wine = {"webshopId": 1, "title": "Campo Viejo", "currentPrice": 7.29, "bonusMechanism": "VOOR 5.49", "salesUnitSize": "0,75 l"}
    monkeypatch.setattr(ah, "_sweep_taxonomies", lambda taxonomies: [(wine, "red")])
    [row] = ah.collect("wine")
    assert (row["price_eur"], row["price_was_eur"], row["is_offer"]) == (5.49, 7.29, True)


def test_makro_retries_a_server_error_once_but_stops_when_throttled(monkeypatch: Any) -> None:
    from urllib.error import HTTPError

    import pytest

    from albertwine.stores.nl import makro

    replies: list[Any] = [HTTPError("u", 500, "", {}, None), b"{}", HTTPError("u", 429, "", {}, None)]  # type: ignore[arg-type]

    def reply(*_a: Any, **_kw: Any) -> bytes:
        answer = replies.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(makro.time, "sleep", lambda _s: None)
    monkeypatch.setattr(makro, "http_request", reply)
    assert makro._get("x") == {}
    with pytest.raises(HTTPError):
        makro._get("x")
    assert replies == []


def test_vomar_parses_nuxt_data_and_filters_seltzers() -> None:
    from albertwine.stores.nl.vomar import parse_vomar_html

    nuxt = [
        {"products": 1},
        [2, 9],
        {"articleNumber": 3, "description": 4, "brand": 5, "contents": 6, "unit": 7, "price": 8, "subGroupWebShopNumber": 15, "labels": 16, "images": 17},
        302097,
        "2 Familias Merlot Cabernet Sauvignon",
        "2 Familias",
        "750",
        "ml",
        4.99,
        {"articleNumber": 10, "description": 11, "brand": 12, "contents": 13, "unit": 7, "price": 14, "subGroupWebShopNumber": 19, "labels": 16, "images": 17},
        307860,
        "Stelz Hard Seltzer Mango",
        "Stelz",
        "250",
        2.29,
        15,
        [],
        [18],
        {"fileName": 20},
        12,
        "product-images/merlot.png",
    ]
    html = f'<html><script id="__NUXT_DATA__" type="application/json">{json.dumps(nuxt)}</script></html>'
    [wine] = parse_vomar_html(html)
    assert wine["sku"] == "302097"
    assert wine["wine_type"] == "red"
    assert wine["volume_ml"] == 750
    assert wine["price_eur"] == 4.99
    assert wine["image_url"] == "https://d3vricquk1sjgf.cloudfront.net/product-images/merlot.png"
    assert wine["product_url"].endswith("/2-familias-merlot-cabernet-sauvignon/302097")


def test_lidl_beers_filters_out_wines_by_primary_category(monkeypatch: Any) -> None:
    from albertwine.stores.nl import beer

    payload = {
        "items": [
            {
                "gridbox": {
                    "data": {
                        "productId": 1,
                        "fullTitle": "Champagne Brut",
                        "price": {"price": 9.99, "packaging": {"text": "0,75 l"}},
                        "keyfacts": {"wonCategoryPrimary": "Wijn, bier en sterke drank/Champagne"},
                    }
                }
            },
            {
                "gridbox": {
                    "data": {
                        "productId": 2,
                        "fullTitle": "KORDAAT Krat Kordaat",
                        "price": {"price": 12.39, "packaging": {"text": "24 x 0,3 l"}},
                        "keyfacts": {
                            "wonCategoryPrimary": "Wijn, bier en sterke drank/Bier & Cider",
                            "description": "<ul><li>24 x 0,3 l</li><li>Alc. 4,8% vol.</li></ul>",
                        },
                    }
                }
            },
        ]
    }
    def page(url, **_kw):
        if "offset=0&" in url:
            packs = [
                {"gridbox": {"data": {**payload["items"][1]["gridbox"]["data"], "productId": i, **attrs}}}
                for i, attrs in enumerate([{"store": False}, {"storeStartDate": 200}, {"storeEndDate": 50}], 3)
            ]
            return json.dumps({"offset": 0, "numFound": 5, "items": packs}).encode()
        assert "offset=3&" in url
        return json.dumps({"offset": 3, "numFound": 5, **payload}).encode()

    monkeypatch.setattr(beer.time, "time", lambda: 100)
    monkeypatch.setattr(beer, "http_request", page)
    [row] = beer.fetch_lidl_beers()
    assert (row["sku"], row["title"], row["abv"], row["pack_count"]) == ("2", "KORDAAT Krat Kordaat", 4.8, 24)


def test_classify_pending_beers_uses_llm_for_nl_and_gb_with_guards(monkeypatch: Any, tmp_path: Path) -> None:
    from albertwine import classify, cli
    from albertwine.delta import listing_identity_hash
    from albertwine.ratings import untappd

    listings_gb = {
        ("tesco_uk", "beer_gb", "stella-uk"): {
            "store": "tesco_uk", "drink": "beer_gb", "sku": "stella-uk",
            "title": "Stella Artois 4.6% Lager 4x440ml", "brand": "Stella Artois", "abv": 4.6,
        },
        ("asda_uk", "beer_gb", "abv-cut"): {
            "store": "asda_uk", "drink": "beer_gb", "sku": "abv-cut",
            "title": "Euro Brew Lager 4.0%", "brand": "Euro Brew", "abv": 4.0,
        },
        ("asda_uk", "beer_gb", "af-beer"): {
            "store": "asda_uk", "drink": "beer_gb", "sku": "af-beer",
            "title": "Ghost Ship 0.5% Alcohol Free", "brand": "Adnams", "abv": 0.5, "is_alcohol_free": True,
        },
        ("tesco_uk", "beer_gb", "duvel"): {
            "store": "tesco_uk", "drink": "beer_gb", "sku": "duvel",
            "title": "Duvel 330ml Bottle", "brand": "Duvel", "abv": 8.5,
        },
        ("asda_uk", "beer_gb", "1664-af"): {
            "store": "asda_uk", "drink": "beer_gb", "sku": "1664-af",
            "title": "Kronenbourg 1664 Biere 0% Lager Beer Cans 6x330ml", "brand": "Kronenbourg", "abv": 0.0,
        },
        ("waitrose_uk", "beer_gb", "leffe-66"): {
            "store": "waitrose_uk", "drink": "beer_gb", "sku": "leffe-66",
            "title": "Leffe Blonde", "brand": "Leffe", "abv": 6.6,
        },
        ("asda_uk", "beer_gb", "hallucinated"): {
            "store": "asda_uk", "drink": "beer_gb", "sku": "hallucinated",
            "title": "Mystery Beer 5%", "brand": "Mystery", "abv": 5.0,
        },
        ("asda_uk", "beer_gb", "leffe-60"): {
            "store": "asda_uk", "drink": "beer_gb", "sku": "leffe-60",
            "title": "Leffe Blonde Beer 4x330ml", "brand": "Leffe", "abv": 6.0,
        },
    }
    listings_nl = {
        ("ah", "beer", "hazy-nl"): {
            "store": "ah", "drink": "beer", "sku": "hazy-nl",
            "title": "BrewDog Hazy Jane 4-pack", "brand": "BrewDog", "abv": 5.0,
        },
        ("ah", "beer", "no-hash-nl"): {
            "store": "ah", "drink": "beer", "sku": "no-hash-nl",
            "title": "Old Inherited Beer", "brand": "Old", "abv": 5.0,
        },
        ("ah", "beer", "title-af-nl"): {
            "store": "ah", "drink": "beer", "sku": "title-af-nl",
            "title": "Ypra Hoppy alcoholfree 4-pack", "brand": "Ypra", "is_alcohol_free": False,
        },
    }
    write_daily_delta(
        tmp_path / "listings",
        "2026-12-25",
        listings_gb,
        touched_scopes={("tesco_uk", "beer_gb"), ("asda_uk", "beer_gb"), ("waitrose_uk", "beer_gb")},
        status_lines=[
            {"store": "tesco_uk", "drink": "beer_gb", "seen": 2},
            {"store": "asda_uk", "drink": "beer_gb", "seen": 5},
            {"store": "waitrose_uk", "drink": "beer_gb", "seen": 1},
        ],
    )
    write_daily_delta(
        tmp_path / "listings",
        "2026-12-25",
        listings_nl,
        touched_scopes={("ah", "beer")},
        status_lines=[{"store": "ah", "drink": "beer", "seen": 3}],
    )
    # Seed inherited NL match without listing_hash and with legacy heuristic confidence/bid.
    write_daily_delta(
        tmp_path / "matches",
        "2026-12-24",
        {
            ("ah", "beer", "no-hash-nl"): {
                "store": "ah", "drink": "beer", "sku": "no-hash-nl",
                "match_status": "matched", "bid": 99999, "rating": 4.2, "confidence": 0.88, "reason": "BRAND_MAP_OK",
            },
            ("ah", "beer", "hazy-nl"): {
                "store": "ah", "drink": "beer", "sku": "hazy-nl",
                "listing_hash": "old-hash",
                "match_status": "matched", "bid": 5702, "rating": 3.7, "confidence": 0.88, "reason": "src=0.40",
            },
        },
        touched_scopes={("ah", "beer")},
    )

    cands = [
        {"bid": 50, "beer_name": "Stella Artois", "brewery_name": "Stella Artois", "beer_abv": 5.0, "rating_score": 3.3, "rating_count": 500000, "type_name": "Lager"},
        {"bid": 100, "beer_name": "Euro Brew", "brewery_name": "Euro", "beer_abv": 5.0, "rating_score": 3.4, "rating_count": 5000, "type_name": "Lager"},
        {"bid": 200, "beer_name": "Ghost Ship", "brewery_name": "Adnams", "beer_abv": 4.5, "rating_score": 3.6, "rating_count": 90000, "type_name": "Pale Ale"},
        {"bid": 6868, "beer_name": "Duvel", "brewery_name": "Duvel Moortgat", "beer_abv": 8.5, "rating_score": 3.71, "rating_count": 450000, "type_name": "Belgian Strong Golden Ale"},
        {"bid": 300, "beer_name": "1664 0.0%", "brewery_name": "Kronenbourg", "beer_abv": 0.0, "rating_score": 2.9, "rating_count": 12000, "type_name": "Non-Alcoholic - Lager"},
        {"bid": 5941, "beer_name": "Leffe Blonde", "brewery_name": "Abbaye de Leffe", "beer_abv": 6.6, "rating_score": 3.58, "rating_count": 650000, "type_name": "Belgian Blonde"},
        {"bid": 6184921, "beer_name": "Leffe Blonde (6% UK Release)", "brewery_name": "Abbaye de Leffe", "beer_abv": 6.0, "rating_score": 3.4, "rating_count": 5000, "type_name": "Belgian Blonde"},
        {"bid": 3560731, "beer_name": "Hazy Jane", "brewery_name": "BrewDog", "beer_abv": 5.0, "rating_score": 3.7, "rating_count": 200000, "type_name": "IPA - New England"},
    ]
    monkeypatch.setattr(untappd, "search_batch", lambda qs, hits=8: {q: cands for q in dict.fromkeys(qs)})
    monkeypatch.setattr(untappd, "_add_missing_countries", lambda _recs: None)

    seen_payloads: list[dict[str, Any]] = []

    def fake_llm(payloads: list[list[dict[str, Any]]], **_kw: Any) -> list[list[dict[str, Any]]]:
        for batch in payloads:
            seen_payloads.extend(batch)
        decisions = {
            "stella-uk": {"bid": 50, "status": "matched", "reason": "wrong 5.0"},
            "abv-cut": {"bid": 100, "status": "matched", "reason": "same name"},
            "af-beer": {"bid": 200, "status": "matched", "reason": "same name"},
            "duvel": {"bid": 6868, "status": "matched", "reason": "exact"},
            "1664-af": {"bid": 300, "status": "matched", "reason": "exact 0%"},
            "leffe-66": {"bid": 5941, "status": "matched", "reason": "exact 6.6%"},
            "hallucinated": {"bid": 777777, "status": "matched", "reason": "invented"},
            "leffe-60": {"bid": 6184921, "status": "matched", "reason": "exact UK 6.0%"},
            "hazy-nl": {"bid": 3560731, "status": "matched", "reason": "exact hazy jane"},
            "no-hash-nl": {"bid": None, "status": "unmatched", "reason": "not on untappd"},
            "title-af-nl": {"bid": 3560731, "status": "matched", "reason": "wrong regular"},
        }
        return [
            [{"store": it["store"], "sku": it["sku"], **decisions[it["sku"]]} for it in batch]
            for batch in payloads
        ]

    monkeypatch.setattr(classify, "_run_llm_batches", fake_llm)

    # CLI routes both GB and NL beer through the LLM classifier (no heuristic branch).
    assert cli.main(["--data-dir", str(tmp_path), "classify", "--drink", "beer_gb", "--date", "2026-12-25"]) == 0
    assert cli.main(["--data-dir", str(tmp_path), "classify", "--drink", "beer", "--date", "2026-12-25"]) == 0

    # Even stella-uk and leffe-60 went through the LLM (no pre-LLM bypass) with no ratings leaked.
    seen_skus = {p["sku"] for p in seen_payloads}
    assert {"stella-uk", "leffe-60", "hazy-nl", "no-hash-nl", "title-af-nl"}.issubset(seen_skus)
    assert all("rating" not in c and "ratings_count" not in c for p in seen_payloads for c in p["untappd_candidates"])

    gb_out, _ = replay_deltas(tmp_path / "matches", drink="beer_gb")
    assert gb_out[("tesco_uk", "beer_gb", "stella-uk")]["match_status"] == "uk_variant_unrated"
    assert gb_out[("asda_uk", "beer_gb", "abv-cut")]["match_status"] == "uk_variant_unrated"
    assert gb_out[("asda_uk", "beer_gb", "af-beer")]["match_status"] == "unmatched"
    assert gb_out[("asda_uk", "beer_gb", "hallucinated")]["match_status"] == "unmatched"
    assert gb_out[("tesco_uk", "beer_gb", "duvel")]["bid"] == 6868
    assert gb_out[("asda_uk", "beer_gb", "1664-af")]["bid"] == 300
    assert gb_out[("waitrose_uk", "beer_gb", "leffe-66")]["bid"] == 5941
    assert gb_out[("asda_uk", "beer_gb", "leffe-60")]["bid"] == 6184921

    nl_out, _ = replay_deltas(tmp_path / "matches", drink="beer")
    assert nl_out[("ah", "beer", "hazy-nl")]["bid"] == 3560731
    assert "confidence" not in nl_out[("ah", "beer", "hazy-nl")]
    assert nl_out[("ah", "beer", "hazy-nl")]["listing_hash"] == listing_identity_hash(listings_nl[("ah", "beer", "hazy-nl")])
    # Inherited hashless match was re-evaluated and its obsolete fields were cleared.
    no_hash_rec = nl_out[("ah", "beer", "no-hash-nl")]
    assert no_hash_rec["match_status"] == "unmatched"
    assert "bid" not in no_hash_rec
    assert "rating" not in no_hash_rec
    assert "confidence" not in no_hash_rec
    # Title-only AF beer cannot match a full-strength Untappd entry.
    assert nl_out[("ah", "beer", "title-af-nl")]["match_status"] == "unmatched"


def test_classify_pending_beers_leaves_failed_searches_pending_and_reassess_all(monkeypatch: Any, tmp_path: Path) -> None:
    from albertwine import classify
    from albertwine.ratings import untappd

    listing = {
        "store": "ah", "drink": "beer", "sku": "1",
        "title": "BrewDog Hazy Jane", "brand": "BrewDog", "abv": 5.0,
    }
    write_daily_delta(
        tmp_path / "listings",
        "2026-12-25",
        {("ah", "beer", "1"): listing},
        touched_scopes={("ah", "beer")},
        status_lines=[{"store": "ah", "drink": "beer", "seen": 1}],
    )

    # Failed Algolia search leaves listing pending instead of saving no_hits.
    monkeypatch.setattr(untappd, "search_batch", lambda qs, hits=8: {})
    res_fail = classify.classify_pending_beers(data_dir=tmp_path, day="2026-12-25", drink="beer")
    assert res_fail["failed_searches"] == 1
    assert res_fail["classified"] == 0
    assert replay_deltas(tmp_path / "matches", drink="beer")[0] == {}

    # Missing LLM model raises instead of silently falling back to heuristics.
    monkeypatch.delenv("ALBERTWINE_LLM_MODEL", raising=False)
    monkeypatch.setattr(
        untappd,
        "search_batch",
        lambda qs, hits=8: {q: [{"bid": 3560731, "beer_name": "Hazy Jane", "brewery_name": "BrewDog", "beer_abv": 5.0}] for q in qs},
    )
    monkeypatch.setattr(untappd, "_add_missing_countries", lambda _recs: None)
    import pytest
    with pytest.raises(RuntimeError, match="ALBERTWINE_LLM_MODEL"):
        classify.classify_pending_beers(data_dir=tmp_path, day="2026-12-25", drink="beer")

    # With LLM response it records the match; reassess_all re-evaluates it even with matching hash.
    calls = 0

    def fake_llm(payloads: list[list[dict[str, Any]]], **_kw: Any) -> list[list[dict[str, Any]]]:
        nonlocal calls
        calls += 1
        return [[{"store": "ah", "sku": "1", "bid": 3560731, "status": "matched", "reason": "ok"}]]

    monkeypatch.setattr(classify, "_run_llm_batches", fake_llm)
    assert classify.classify_pending_beers(data_dir=tmp_path, day="2026-12-25", drink="beer")["matched"] == 1
    assert classify.classify_pending_beers(data_dir=tmp_path, day="2026-12-25", drink="beer")["pending"] == 0
    assert calls == 1
    assert classify.classify_pending_beers(data_dir=tmp_path, day="2026-12-25", drink="beer", reassess_all=True)["pending"] == 1
    assert calls == 2

    # A missing decision must not count as success, or let the old rating
    # follow a replacement product with the same supermarket SKU.
    changed = {**listing, "title": "BrewDog Punk IPA", "volume_l": 0.33, "price_eur": 2.49}
    write_daily_delta(
        tmp_path / "listings", "2026-12-26", {("ah", "beer", "1"): changed}, touched_scopes={("ah", "beer")}
    )
    monkeypatch.setattr(classify, "_run_llm_batches", lambda *args, **kwargs: [[]])
    failed = classify.classify_pending_beers(data_dir=tmp_path, day="2026-12-26", drink="beer")
    assert failed["failed_batches"] == 1
    assert failed["classified"] == 0
    from albertwine.export_beer import build_beer_site

    summary = build_beer_site(data_dir=tmp_path, out_dir=tmp_path / "out")
    assert summary["nl"]["stores_sku_coverage"]["ah"] == {"total": 1, "unmatched": 1}
