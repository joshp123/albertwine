"""Unit tests for store collector wiring, shrink guard edge cases, and classifier batch resilience."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from albertwine import classify, cli
from albertwine.delta import replay_deltas, write_daily_delta
from albertwine.stores import gb
from albertwine.stores.gb import asda_ocado_common, common as gb_common, sainsburys, tesco


def test_gb_normalize_sources_and_capture() -> None:
    sains_catalogs = [
        {
            "url": "https://www.sainsburys.co.uk/test",
            "total": 1,
            "pages": [
                [
                    {
                        "id": "12345",
                        "title": "Test IPA 4x330ml 5.4%",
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
    beers, meta = gb_common.normalize_sources(sainsburys.STORE, sains_catalogs, sainsburys.convert)
    assert len(beers) == 1
    assert beers[0]["sku"] == "12345"
    assert beers[0]["pack_count"] == 4
    assert beers[0]["unit_ml"] == 330
    assert meta["sources"][0]["unique_skus"] == 1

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
    t_beers, _ = gb_common.normalize_sources(tesco.STORE, tesco_sources, tesco.convert)
    assert t_beers[0]["price_gbp"] == 5.5
    assert t_beers[0]["regular_price_gbp"] == 6.5

    ocado_capture = {
        "meta": {"catalogues": {}},
        "rows": [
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
        ],
    }
    o_beers, o_meta = asda_ocado_common.normalize_capture("ocado_uk", ocado_capture)
    assert len(o_beers) == 1
    assert o_beers[0]["abv"] == 5.2
    assert o_meta["sku_count"] == 1


def test_collect_gb_lidl_min_ok_and_beerrepublic_cache(monkeypatch: Any, tmp_path: Path) -> None:
    # Seed previous beerrepublic listing with unit_ml + abv and previous lidl_uk with 4 items.
    write_daily_delta(
        tmp_path / "listings",
        "2026-12-01",
        {
            ("beerrepublic", "beer", "br-1"): {
                "store": "beerrepublic",
                "drink": "beer",
                "sku": "br-1",
                "title": "Cached IPA",
                "abv": 6.2,
                "unit_ml": 440,
                "price_eur": 4.5,
            },
            ("lidl_uk", "beer_gb", "l-1"): {
                "store": "lidl_uk",
                "drink": "beer_gb",
                "sku": "l-1",
                "title": "Lidl Lager 1",
                "price_gbp": 1.5,
            },
        },
        touched_scopes={("beerrepublic", "beer"), ("lidl_uk", "beer_gb")},
        status_lines=[
            {"store": "beerrepublic", "drink": "beer", "seen": 1},
            {"store": "lidl_uk", "drink": "beer_gb", "seen": 1},
        ],
    )

    seen_cached_br: dict[str, Any] = {}

    def fake_collect_store(store: str, drink: str, *, cached_br: Any = None) -> list[dict[str, Any]]:
        if store == "beerrepublic":
            seen_cached_br.update(cached_br or {})
            return [
                {
                    "store": "beerrepublic",
                    "drink": "beer",
                    "sku": f"br-{i}",
                    "title": f"Beer {i}",
                    "price_eur": 4.0,
                }
                for i in range(12)
            ]
        if store == "lidl_uk":
            return [
                {"store": "lidl_uk", "drink": "beer_gb", "sku": f"l-{i}", "title": f"Lidl {i}", "price_gbp": 1.6}
                for i in range(4)
            ]
        raise RuntimeError("transient outage")

    monkeypatch.setattr(cli, "collect_store", fake_collect_store)

    rc = cli.cmd_collect(
        argparse.Namespace(
            drink="beer",
            stores=["beerrepublic"],
            date="2026-12-02",
            data_dir=str(tmp_path),
            no_shrink_guard=False,
        )
    )
    assert rc == 0
    assert seen_cached_br == {"br-1": (6.2, 440)}

    rc_gb = cli.cmd_collect(
        argparse.Namespace(
            drink="beer_gb",
            stores=["lidl_uk", "aldi_uk"],
            date="2026-12-02",
            data_dir=str(tmp_path),
            no_shrink_guard=False,
        )
    )
    assert rc_gb == 0
    gb_state, gb_fresh = replay_deltas(tmp_path / "listings", drink="beer_gb")
    assert sum(1 for k in gb_state if k[0] == "lidl_uk") == 4
    assert "transient outage" in gb_fresh[("aldi_uk", "beer_gb")]["last_error"]


def test_gb_store_dispatch_names() -> None:
    assert set(gb.GB_BEER_STORES) == {
        "aldi_uk",
        "lidl_uk",
        "asda_uk",
        "ms_uk",
        "ocado_uk",
        "sainsburys_uk",
        "tesco_uk",
        "waitrose_uk",
    }


def test_classify_pending_wines_isolates_failed_batch(monkeypatch: Any, tmp_path: Path) -> None:
    listings = {
        ("ah", "wine", f"{i}"): {
            "store": "ah",
            "drink": "wine",
            "sku": f"{i}",
            "title": f"Test Wine {i}",
            "price_eur": 7.99,
        }
        for i in range(4)
    }
    write_daily_delta(
        tmp_path / "listings",
        "2026-12-02",
        listings,
        touched_scopes={("ah", "wine")},
        status_lines=[{"store": "ah", "drink": "wine", "seen": 4}],
    )

    monkeypatch.setenv("ALBERTWINE_LLM_URL", "https://example.test/v1")
    monkeypatch.setenv("ALBERTWINE_LLM_MODEL", "test-model")
    monkeypatch.setenv("ALBERTWINE_LLM_API_KEY", "test-key")
    monkeypatch.setattr(classify.vivino, "search_batch", lambda queries, hits=8: {})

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
    assert summary["pending"] == 4
    assert summary["classified"] == 2
    assert summary["failed_batches"] == 1

    matches, _ = replay_deltas(tmp_path / "matches", drink="wine")
    assert ("ah", "wine", "0") in matches
    assert ("ah", "wine", "1") in matches
    assert ("ah", "wine", "2") not in matches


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

    def fake_collect(store: str, drink: str, *, cached_br: Any = None, cached_records: Any = None) -> list[dict[str, Any]]:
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
    rc = cli.cmd_collect(
        argparse.Namespace(
            drink="wine",
            stores=["ah", "dirk"],
            date="2026-12-02",
            data_dir=str(tmp_path),
            workers=4,
            no_cache=False,
            no_shrink_guard=False,
        )
    )
    assert rc == 0
    assert max_active == 2
    assert received_caches == {"ah": {"1"}, "dirk": {"2"}}


def test_select_refresh_skus_retries_incomplete_and_rotates() -> None:
    from albertwine.stores.common import select_refresh_skus

    incomplete = [f"inc-{i:03d}" for i in range(50)]
    complete = [f"ok-{i:03d}" for i in range(140)]

    day1 = select_refresh_skus(incomplete, complete, day="2026-12-04", incomplete_budget=20, revalidate_period_days=14, revalidate_budget=15)
    # Deterministic on same day
    assert day1 == select_refresh_skus(incomplete, complete, day="2026-12-04", incomplete_budget=20, revalidate_period_days=14, revalidate_budget=15)
    assert sum(1 for s in day1 if s.startswith("inc-")) == 20
    assert 1 <= sum(1 for s in day1 if s.startswith("ok-")) <= 15

    # Rotates across days so all incomplete and complete SKUs get covered
    seen_inc: set[str] = set()
    seen_ok: set[str] = set()
    for d in range(1, 15):
        picked = select_refresh_skus(incomplete, complete, day=f"2026-12-{d:02d}", incomplete_budget=20, revalidate_period_days=14, revalidate_budget=50)
        seen_inc.update(s for s in picked if s.startswith("inc-"))
        seen_ok.update(s for s in picked if s.startswith("ok-"))
    assert seen_inc == set(incomplete)
    assert seen_ok == set(complete)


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

    def fake_collect(store: str, drink: str, *, cached_br: Any = None, cached_records: Any = None) -> list[dict[str, Any]]:
        seen_calls.append(dict(cached_br or {}))
        return [
            {
                "store": "beerrepublic",
                "drink": "beer",
                "sku": f"br-{i}",
                "title": f"Beer {i}",
                "price_eur": 4.0,
                **({"unit_ml": 440, "abv": 6.0} if i < 10 else {}),
            }
            for i in range(12)
        ]

    monkeypatch.setattr(cli, "collect_store", fake_collect)
    ns = argparse.Namespace(
        drink="beer",
        stores=["beerrepublic"],
        date="2026-12-04",
        data_dir=str(tmp_path),
        workers=1,
        no_cache=False,
        no_shrink_guard=False,
    )
    assert cli.cmd_collect(ns) == 0
    # Fresh run omits incomplete SKU (`br-missing`) so BeerRepublic retries its HTML page
    assert seen_calls[0] == {"br-ok": (6.0, 440)}

    assert cli.cmd_collect(ns) == 0
    # Same-day rerun includes all SKUs seen today (including still-blank ones) to avoid backlog churn
    assert "br-11" in seen_calls[1]


def test_asda_scrape_returns_raw_capture_for_standalone_save(monkeypatch: Any, tmp_path: Path) -> None:
    from albertwine.stores.gb import asda

    raw_capture = {
        "fetched_at": "2026-12-04T00:00:00+00:00",
        "meta": {"catalogues": {}},
        "rows": [
            {
                "sku": "123",
                "title": "Test Lager 4 x 440ml",
                "brand": "Test",
                "category": "Lager",
                "size": "4 x 440ml",
                "price": 5.5,
                "previous": 6.5,
                "retailer_per_litre": 3.13,
                "in_stock": True,
                "offer": "Rollback",
                "image": "https://example.com/123.jpg",
                "url": "https://www.asda.com/groceries/product/lager/test/123",
                "details": {"abv": "4.8%", "origin": "United Kingdom", "brewer": "Test"},
            }
        ],
    }
    monkeypatch.setattr(asda, "_collect_capture", lambda **kwargs: raw_capture)
    capture = asda.scrape()
    out = tmp_path / "asda.json"
    asda_ocado_common.save("asda_uk", capture, out)
    assert out.exists()
    assert '"price_gbp": 5.5' in out.read_text(encoding="utf-8")


def test_lidl_leaflet_pdf_cache_keys_by_url_and_content_hash(monkeypatch: Any, tmp_path: Path) -> None:
    from albertwine.stores.nl import lidl

    monkeypatch.setenv("ALBERTWINE_CACHE_DIR", str(tmp_path / "cache"))
    pdf_v1 = b"%PDF-1.4 fake leaflet content v1"
    pdf_v2 = b"%PDF-1.4 fake leaflet content v2"
    current_pdf = {"bytes": pdf_v1}
    current_head = {"validators": ('"etag-v1"', "Thu, 04 Dec 2026 00:00:00 GMT", str(len(pdf_v1)))}
    pdf_downloads = 0
    extract_calls = 0

    flyer_json = {
        "flyer": {
            "pdfUrl": "https://assets.leaflets.schwarz/files/test/flyer.pdf",
            "startDate": "2026-12-01",
            "endDate": "2026-12-07",
            "title": "Week 49",
            "pages": [{"number": 1, "keyWords": ["wijn", "merlot"], "image": "https://example.test/p1.jpg"}],
        }
    }

    def fake_http(url: str, timeout: int = 25) -> bytes:
        nonlocal pdf_downloads
        if "flyer_identifier=" in url:
            import json as _json

            return _json.dumps(flyer_json).encode("utf-8")
        pdf_downloads += 1
        return current_pdf["bytes"]

    def fake_extract(pdf_bytes: bytes, page_nums: list[int] | None = None) -> tuple[dict[int, dict[str, Any]], str]:
        nonlocal extract_calls
        extract_calls += 1
        return {1: {"spans": []}}, "pypdf"

    monkeypatch.setattr(lidl, "_head_validators", lambda _url: current_head["validators"])
    monkeypatch.setattr(lidl, "http_request", fake_http)
    monkeypatch.setattr(lidl, "extract_pdf_spans", fake_extract)
    monkeypatch.setattr(
        lidl,
        "parse_lidl_leaflet_page",
        lambda *a, **kw: [{"title": "Cached Merlot", "volume_ml": 750, "price_eur": 4.99}],
    )

    info1, items1, used1 = lidl._process_one_lidl_flyer("wk49")
    assert pdf_downloads == 1
    assert extract_calls == 1
    assert used1 == "pypdf"
    assert len(items1) == 1

    # Second run with matching HEAD ETag skips both PDF download and PDF parsing
    info2, items2, used2 = lidl._process_one_lidl_flyer("wk49")
    assert pdf_downloads == 1
    assert extract_calls == 1
    assert used2 == "cache"
    assert info2 is not None and info2.get("pdf_cache_hit") is True
    assert items2 == items1

    # Missing HEAD validators falls back to content SHA-256 and still skips parsing
    current_head["validators"] = (None, None, None)
    info3, items3, used3 = lidl._process_one_lidl_flyer("wk49")
    assert pdf_downloads == 2
    assert extract_calls == 1
    assert used3 == "cache"
    assert info3 is not None and info3.get("pdf_cache_hit") is True
    assert items3 == items1

    # Same URL with changed PDF bytes invalidates cache and re-parses
    current_head["validators"] = ('"etag-v2"', "Fri, 05 Dec 2026 00:00:00 GMT", str(len(pdf_v2)))
    current_pdf["bytes"] = pdf_v2
    _, _, used4 = lidl._process_one_lidl_flyer("wk49")
    assert pdf_downloads == 3
    assert extract_calls == 2
    assert used4 == "pypdf"
