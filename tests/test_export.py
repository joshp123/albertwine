"""End-to-end exporter tests for Albert Wine and Beerculator."""

from __future__ import annotations

import json
from pathlib import Path

from albertwine.delta import write_daily_delta
from albertwine.export_beer import build_beer_site
from albertwine.export_wine import build_wine_site
from albertwine.ratings import vivino


def test_wine_export_drops_unrated_and_keeps_gall_ah_separate(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    out_dir = tmp_path / "out_wine"

    listings = {
        ("gall", "wine", "1001"): {
            "store": "gall",
            "drink": "wine",
            "sku": "1001",
            "title": "Mucho Mas Tinto",
            "volume_ml": 750,
            "price_eur": 7.99,
            "product_url": "https://www.gall.nl/1001",
        },
        ("gall_ah", "wine", "9001"): {
            "store": "gall_ah",
            "drink": "wine",
            "sku": "9001",
            "title": "Mucho Mas Tinto",
            "volume_ml": 750,
            "price_eur": 5.99,
            "regular_price_eur": 7.99,
            "is_offer": True,
            "discount_desc": "Bonus",
            "product_url": "https://www.ah.nl/producten/product/wi9001",
        },
        ("ah", "wine", "5001"): {
            "store": "ah",
            "drink": "wine",
            "sku": "5001",
            "title": "Brand New Unclassified Wine",
            "wine_type": "white",
            "volume_ml": 750,
            "price_eur": 6.49,
        },
    }
    matches = {
        ("gall", "wine", "1001"): {
            "store": "gall",
            "drink": "wine",
            "sku": "1001",
            "sellable_wine": True,
            "color": "red",
            "volume_ml": 750,
            "vivino_wine_id": 6266660,
            "vivino_winery": "Felix Solis",
            "vivino_name": "Mucho Mas Tinto",
            "vivino_rating": 4.1,
            "vivino_ratings_count": 120000,
            "vivino_country": "Spain",
            "vivino_region": "Castilla-La Mancha",
            "vivino_grapes": ["Tempranillo", "Garnacha", "Syrah"],
            "main_grape": "Tempranillo",
            "style": "Rich & fruity",
        },
        ("gall_ah", "wine", "9001"): {
            "store": "gall_ah",
            "drink": "wine",
            "sku": "9001",
            "sellable_wine": True,
            "color": "red",
            "volume_ml": 750,
            "vivino_wine_id": 6266660,
            "vivino_winery": "Felix Solis",
            "vivino_name": "Mucho Mas Tinto",
            "vivino_rating": 4.1,
            "vivino_ratings_count": 120000,
            "vivino_country": "Spain",
            "vivino_region": "Castilla-La Mancha",
            "vivino_grapes": ["Tempranillo", "Garnacha", "Syrah"],
            "main_grape": "Tempranillo",
            "style": "Rich & fruity",
        },
    }

    write_daily_delta(
        data_dir / "listings",
        "2026-12-02",
        listings,
        touched_scopes={("gall", "wine"), ("gall_ah", "wine"), ("ah", "wine")},
        status_lines=[
            {"store": "gall", "drink": "wine", "seen": 1},
            {"store": "gall_ah", "drink": "wine", "seen": 1},
            {"store": "ah", "drink": "wine", "seen": 1},
        ],
    )
    write_daily_delta(
        data_dir / "matches",
        "2026-12-02",
        matches,
        touched_scopes={("gall", "wine"), ("gall_ah", "wine")},
        status_lines=[
            {"store": "gall", "drink": "wine", "seen": 1},
            {"store": "gall_ah", "drink": "wine", "seen": 1},
        ],
    )

    summary = build_wine_site(data_dir=data_dir, out_dir=out_dir, today_nl="2026-12-02")
    assert (out_dir / "wines-extra-red.json").exists()
    assert (out_dir / "wines-extra-white.json").exists()
    assert summary["total_active_skus"] == 3  # gall and gall_ah stay separate per shop until shop choice is known
    assert summary["unclassified_skus"] == 1
    assert summary["total_distinct_rated"] == 1
    assert summary["all_shops_type_totals"]["red"] + summary["all_shops_type_totals"]["white"] == 1
    assert "ah" in summary["store_freshness"]

    wines = json.loads((out_dir / "wines.json").read_text(encoding="utf-8"))["wines"]
    by_pair = {(w["store"], w["sku"]): w for w in wines}
    gall_row = by_pair[("gall", 1001)]
    ah_row = by_pair[("ah", 9001)]
    assert gall_row["price_eur"] == 7.99
    assert gall_row.get("ah_sku") is None
    assert gall_row["product_url"] == "https://www.gall.nl/1001"
    assert ah_row["price_eur"] == 5.99
    assert ah_row["ah_sku"] == 9001
    assert ah_row["product_url"] == "https://www.ah.nl/producten/product/wi9001"
    assert gall_row["country"] == "Spain"
    assert gall_row["region"] == "Castilla-La Mancha"
    assert gall_row["main_grape"] == "Tempranillo"
    assert gall_row["grapes"][0] == "Tempranillo"
    assert ("ah", 5001) not in by_pair  # no Vivino rating, so nothing to compare it with


def test_wine_export_keeps_card_only_discount_separate_from_shelf_price_and_preserves_multibuy(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    out_dir = tmp_path / "out_wine"

    listings = {
        ("gall", "wine", "105457"): {
            "store": "gall",
            "drink": "wine",
            "sku": "105457",
            "title": "Mirabeau Etoile Rosé",
            "volume_ml": 750,
            "price_eur": 18.29,
            "regular_price_eur": 18.29,
            "product_url": "https://www.gall.nl/mirabeau-etoile-rose-rose-75cl-105457.html",
        },
        ("gall_ah", "wine", "421907"): {
            "store": "gall_ah",
            "drink": "wine",
            "sku": "421907",
            "title": "Mirabeau Etoile Rosé",
            "volume_ml": 750,
            "price_eur": 16.46,
            "regular_price_eur": 18.29,
            "price_was_eur": 18.29,
            "is_offer": True,
            "promo_eligibility": "GALL_CARD",
            "discount_desc": "10% Gall & Gall Kaartkorting",
            "product_url": "https://www.ah.nl/producten/product/wi421907",
        },
        ("dekamarkt", "wine", "6553"): {
            "store": "dekamarkt",
            "drink": "wine",
            "sku": "6553",
            "title": "I Am Cabernet Sauvignon",
            "volume_ml": 750,
            "price_eur": 5.29,
            "regular_price_eur": 5.29,
            "is_multibuy": True,
            "min_qualifying_qty": 2,
            "discount_desc": "2 voor 7,99",
            "multibuy_effective_unit_eur": 4.0,
            "product_url": "https://www.dekamarkt.nl/p/6553",
        },
        ("dirk", "wine", "6553"): {
            "store": "dirk",
            "drink": "wine",
            "sku": "6553",
            "title": "I Am Cabernet Sauvignon",
            "volume_ml": 750,
            "price_eur": 5.29,
            "regular_price_eur": 5.29,
            "product_url": "https://www.dirk.nl/p/6553",
        },
    }
    matches = {
        ("gall", "wine", "105457"): {
            "store": "gall",
            "drink": "wine",
            "sku": "105457",
            "sellable_wine": True,
            "color": "rose",
            "volume_ml": 750,
            "vivino_wine_id": 500001,
            "vivino_rating": 4.1,
            "vivino_ratings_count": 5000,
        },
        ("gall_ah", "wine", "421907"): {
            "store": "gall_ah",
            "drink": "wine",
            "sku": "421907",
            "sellable_wine": True,
            "color": "rose",
            "volume_ml": 750,
            "vivino_wine_id": 500001,
            "vivino_rating": 4.1,
            "vivino_ratings_count": 5000,
        },
        ("dekamarkt", "wine", "6553"): {
            "store": "dekamarkt",
            "drink": "wine",
            "sku": "6553",
            "sellable_wine": True,
            "color": "red",
            "volume_ml": 750,
            "vivino_wine_id": 2141114,
            "vivino_rating": 3.7,
            "vivino_ratings_count": 12000,
        },
        ("dirk", "wine", "6553"): {
            "store": "dirk",
            "drink": "wine",
            "sku": "6553",
            "sellable_wine": True,
            "color": "red",
            "volume_ml": 750,
            "vivino_wine_id": 2141114,
            "vivino_rating": 3.7,
            "vivino_ratings_count": 12000,
        },
    }
    write_daily_delta(
        data_dir / "listings",
        "2026-12-04",
        listings,
        touched_scopes={("gall", "wine"), ("gall_ah", "wine"), ("dekamarkt", "wine"), ("dirk", "wine")},
        status_lines=[
            {"store": "gall", "drink": "wine", "seen": 1},
            {"store": "gall_ah", "drink": "wine", "seen": 1},
            {"store": "dekamarkt", "drink": "wine", "seen": 1},
            {"store": "dirk", "drink": "wine", "seen": 1},
        ],
    )
    write_daily_delta(
        data_dir / "matches",
        "2026-12-04",
        matches,
        touched_scopes={("gall", "wine"), ("gall_ah", "wine"), ("dekamarkt", "wine"), ("dirk", "wine")},
        status_lines=[
            {"store": "gall", "drink": "wine", "seen": 1},
            {"store": "gall_ah", "drink": "wine", "seen": 1},
            {"store": "dekamarkt", "drink": "wine", "seen": 1},
            {"store": "dirk", "drink": "wine", "seen": 1},
        ],
    )

    build_wine_site(data_dir=data_dir, out_dir=out_dir, today_nl="2026-12-04")
    wines = json.loads((out_dir / "wines.json").read_text(encoding="utf-8"))["wines"]
    by_pair = {(w["store"], w["sku"]): w for w in wines}
    assert len(wines) == 4

    gall_rose = by_pair[("gall", 105457)]
    ah_rose = by_pair[("ah", 421907)]
    assert gall_rose["price_eur"] == 18.29
    assert gall_rose.get("card_price_eur") is None
    assert gall_rose.get("ah_sku") is None
    assert ah_rose["price_eur"] == 18.29  # shelf price stays headline
    assert ah_rose["card_price_eur"] == 16.46
    assert ah_rose["promo_eligibility"] == "GALL_CARD"
    assert not ah_rose.get("is_offer")
    assert not ah_rose.get("is_bonus")
    assert ah_rose["product_url"] == "https://www.ah.nl/producten/product/wi421907"

    deka = by_pair[("dekamarkt", 6553)]
    assert deka["is_multibuy"] is True
    assert deka["multibuy_desc"] == "2 voor 7,99"
    assert deka["multibuy_effective_unit_eur"] == 4.0


def test_vivino_country_and_grape_normalization() -> None:
    assert vivino.iso_country_name("fr") == "France"
    assert vivino.iso_country_name("us") == "United States"
    assert vivino.iso_country_name({"code": "it", "name": "Italy"}) == "Italy"
    hit = vivino._normalize_hit(
        {
            "id": 42,
            "name": "Reserve",
            "winery": {"name": "Domaine"},
            "region": {"name": "Alsace", "country": "fr"},
            "grapes": [13, 34],
            "statistics": {"ratings_average": 4.1, "ratings_count": 500},
        },
        grape_catalog={13: "Pinot Gris/Grigio", 34: "Pinot Gris/Grigio"},
    )
    assert hit["country"] == "France"
    assert hit["region"] == "Alsace"
    assert hit["grapes"] == ["Pinot Gris/Grigio"]


def test_beer_export_nl_and_gb_loyalty_and_keg_filter(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    out_dir = tmp_path / "out_beer"

    listings = {
        ("ah", "beer", "10"): {
            "store": "ah",
            "drink": "beer",
            "sku": "10",
            "title": "Hertog Jan Pilsener 6 x 30cl",
            "pack_count": 6,
            "unit_ml": 300,
            "volume_l": 1.8,
            "price_eur": 5.49,
            "price_was_eur": 6.99,
            "bonus_start_date": "2026-12-01",
            "bonus_end_date": "2026-12-06",
            "discount_desc": "Bonus",
            "product_url": "https://www.ah.nl/producten/product/wi10",
        },
        ("ah", "beer", "11"): {
            "store": "ah",
            "drink": "beer",
            "sku": "11",
            "title": "Hertog Jan PerfectDraft 6L fust",
            "pack_count": 1,
            "unit_ml": 6000,
            "volume_l": 6.0,
            "price_eur": 24.99,
        },
        ("tesco_uk", "beer_gb", "20"): {
            "store": "tesco_uk",
            "drink": "beer_gb",
            "sku": "20",
            "title": "Guinness Draught 4 x 440ml",
            "pack_count": 4,
            "unit_ml": 440,
            "volume_l": 1.76,
            "price_gbp": 5.0,
            "regular_price_gbp": 6.5,
            "discount_desc": "£5.00 Clubcard Price",
            "product_url": "https://www.tesco.com/groceries/en-GB/products/20",
        },
    }
    matches = {
        ("ah", "beer", "10"): {
            "store": "ah",
            "drink": "beer",
            "sku": "10",
            "match_status": "matched",
            "bid": 4010,
            "beer_name": "Pilsener",
            "brewery_name": "Hertog Jan",
            "country": "Netherlands",
            "type_name": "Pilsner - Other",
            "beer_abv": 5.1,
            "rating": 3.45,
            "ratings_count": 200000,
        },
        ("ah", "beer", "11"): {
            "store": "ah",
            "drink": "beer",
            "sku": "11",
            "match_status": "matched",
            "bid": 4010,
            "beer_name": "Pilsener",
            "brewery_name": "Hertog Jan",
            "country": "Netherlands",
            "type_name": "Pilsner - Other",
            "beer_abv": 5.1,
            "rating": 3.45,
            "ratings_count": 200000,
        },
        ("tesco_uk", "beer_gb", "20"): {
            "store": "tesco_uk",
            "drink": "beer_gb",
            "sku": "20",
            "match_status": "matched",
            "bid": 4473,
            "beer_name": "Guinness Draught",
            "brewery_name": "Guinness",
            "country": "Ireland",
            "type_name": "Stout - Irish Dry",
            "beer_abv": 4.2,
            "rating": 3.76,
            "ratings_count": 600000,
        },
    }

    write_daily_delta(
        data_dir / "listings",
        "2026-12-02",
        listings,
        touched_scopes={("ah", "beer"), ("tesco_uk", "beer_gb")},
        status_lines=[
            {"store": "ah", "drink": "beer", "seen": 2},
            {"store": "tesco_uk", "drink": "beer_gb", "seen": 1},
        ],
    )
    write_daily_delta(
        data_dir / "matches",
        "2026-12-02",
        matches,
        touched_scopes={("ah", "beer"), ("tesco_uk", "beer_gb")},
        status_lines=[
            {"store": "ah", "drink": "beer", "seen": 2},
            {"store": "tesco_uk", "drink": "beer_gb", "seen": 1},
        ],
    )

    res = build_beer_site(data_dir=data_dir, out_dir=out_dir, today_nl="2026-12-02", today_uk="2026-12-02")
    first, rest = (
        json.loads((out_dir / f"beers-{part}.json").read_text(encoding="utf-8")) for part in ("supermarkets", "extra")
    )
    assert first["stores"] == rest["stores"] == ["ah"]
    assert [b["bid"] for b in first["beers"]] == [4010]
    assert rest["beers"] == []
    assert res["nl"]["published_beers"] == 1
    assert res["nl"]["stores_sku_coverage"]["ah"]["excluded_keg"] == 1
    assert res["gb"]["published_beers"] == 1

    nl_beers = json.loads((out_dir / "beers.json").read_text(encoding="utf-8"))["beers"]
    assert nl_beers[0]["country"] == "Netherlands"

    gb_payload = json.loads((out_dir / "gb" / "beers.json").read_text(encoding="utf-8"))
    assert gb_payload["today_uk"] == "2026-12-02"
    gb_beers = gb_payload["beers"]
    assert gb_beers[0]["country"] == "Ireland"
    pk = gb_beers[0]["packs"][0]
    assert pk["price_eur"] == 6.5  # shelf price is headline
    assert pk["card_price_eur"] == 5.0
    assert pk["card_per_litre"] == round(5.0 / 1.76, 2)
    assert pk["card_label"] == "Clubcard"


def test_bundle_site_inlines_css_prerenders_and_compresses_browser_assets(tmp_path: Path) -> None:
    import brotli

    from albertwine.bundle import bundle_site

    repo_root = Path(__file__).resolve().parent.parent
    data_dir = tmp_path / "data"
    wine_out = tmp_path / "wine_data"
    beer_out = tmp_path / "beer_data"
    dist_dir = tmp_path / "dist"

    listings = {
        ("ah", "wine", "1001"): {
            "store": "ah",
            "drink": "wine",
            "sku": "1001",
            "title": "Mucho Mas Tinto",
            "volume_ml": 750,
            "price_eur": 6.99,
            "product_url": "https://www.ah.nl/producten/product/wi1001",
        },
        ("ah", "beer", "10"): {
            "store": "ah",
            "drink": "beer",
            "sku": "10",
            "title": "Hertog Jan Pilsener 6 x 30cl",
            "pack_count": 6,
            "unit_ml": 300,
            "volume_l": 1.8,
            "price_eur": 5.49,
            "product_url": "https://www.ah.nl/producten/product/wi10",
        },
    }
    matches = {
        ("ah", "wine", "1001"): {
            "store": "ah",
            "drink": "wine",
            "sku": "1001",
            "sellable_wine": True,
            "color": "red",
            "volume_ml": 750,
            "vivino_wine_id": 6266660,
            "vivino_rating": 4.1,
            "vivino_ratings_count": 120000,
            "vivino_country": "Spain",
            "main_grape": "Tempranillo",
        },
        ("ah", "beer", "10"): {
            "store": "ah",
            "drink": "beer",
            "sku": "10",
            "match_status": "matched",
            "bid": 4010,
            "beer_name": "Pilsener",
            "brewery_name": "Hertog Jan",
            "country": "Netherlands",
            "type_name": "Pilsner - Other",
            "beer_abv": 5.1,
            "rating": 3.45,
            "ratings_count": 200000,
        },
    }
    write_daily_delta(
        data_dir / "listings",
        "2026-12-02",
        listings,
        touched_scopes={("ah", "wine"), ("ah", "beer")},
        status_lines=[
            {"store": "ah", "drink": "wine", "seen": 1},
            {"store": "ah", "drink": "beer", "seen": 1},
        ],
    )
    write_daily_delta(
        data_dir / "matches",
        "2026-12-02",
        matches,
        touched_scopes={("ah", "wine"), ("ah", "beer")},
        status_lines=[
            {"store": "ah", "drink": "wine", "seen": 1},
            {"store": "ah", "drink": "beer", "seen": 1},
        ],
    )

    build_wine_site(data_dir=data_dir, out_dir=wine_out, today_nl="2026-12-02")
    build_beer_site(data_dir=data_dir, out_dir=beer_out, today_nl="2026-12-02", today_uk="2026-12-02")

    w_info = bundle_site("albertwine", repo_root=repo_root, dist_dir=dist_dir, data_dir=wine_out)
    b_info = bundle_site("beerculator", repo_root=repo_root, dist_dir=dist_dir, data_dir=beer_out)

    w_html = (dist_dir / "albertwine" / "index.html").read_text(encoding="utf-8")
    assert "<style>" in w_html
    assert 'rel="stylesheet"' not in w_html
    assert 'rel="modulepreload"' not in w_html
    assert 'rel="alternate" type="text/plain" title="LLMs" href="/llms.txt"' in w_html
    assert (dist_dir / "albertwine" / "robots.txt").exists()
    assert f'./{w_info["js_bundle"]}' in w_html
    assert "Mucho Mas Tinto" in w_html
    assert w_info["ssr_rows"] == 1

    # Browser-only assets are valid Brotli-11; llms.txt-advertised JSON (including per-tab extras) stays plain UTF-8.
    w_js = brotli.decompress((dist_dir / "albertwine" / w_info["js_bundle"]).read_bytes())
    assert b"wines-extra-" in w_js
    w_super = json.loads(brotli.decompress((dist_dir / "albertwine" / "data" / "wines-supermarkets.json").read_bytes()))
    assert isinstance(w_super["wines"], list)
    w_red = json.loads((dist_dir / "albertwine" / "data" / "wines-extra-red.json").read_text(encoding="utf-8"))
    assert w_red["wines"] == []
    w_plain = json.loads((dist_dir / "albertwine" / "data" / "wines.json").read_text(encoding="utf-8"))
    assert len(w_plain["wines"]) == 1

    b_html = (dist_dir / "beerculator" / "index.html").read_text(encoding="utf-8")
    assert "<style>" in b_html
    assert 'rel="alternate" type="text/plain" title="LLMs" href="/llms.txt"' in b_html
    assert (dist_dir / "beerculator" / "robots.txt").exists()
    assert f'./{b_info["js_bundle"]}' in b_html
    assert "Hertog Jan" in b_html
    assert b_info["ssr_rows"] == 1
    b_super = json.loads(brotli.decompress((dist_dir / "beerculator" / "data" / "beers-supermarkets.json").read_bytes()))
    assert len(b_super["beers"]) == 1
    b_plain = json.loads((dist_dir / "beerculator" / "data" / "beers.json").read_text(encoding="utf-8"))
    assert len(b_plain["beers"]) == 1
