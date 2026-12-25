"""Dutch (NL) supermarket and specialist wine & beer collectors."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

NL_WINE_STORES: tuple[str, ...] = (
    "ah",
    "gall",
    "jumbo",
    "dirk",
    "picnic",
    "plus",
    "hoogvliet",
    "hema",
    "dekamarkt",
    "vomar",
    "aldi",
    "lidl",
    "hanos",
    "makro",
    "valkwijn",
    "colaris",
    "okhuysen",
    "mitra",
    "dirckiii",
    "wijnbeurs",
    "wijnvoordeel",
    "bovino",
)

NL_BEER_STORES: tuple[str, ...] = (
    "ah",
    "dirk",
    "jumbo",
    "picnic",
    "lidl",
    "aldi",
    "hanos",
    "drankdozijn",
    "beerrepublic",
)

# Fields kept in canonical git delta records (drops debug/raw HTML blobs like `_raw`).
_WINE_KEEP_FIELDS = (
    "store",
    "drink",
    "sku",
    "shop_type",
    "price_branch",
    "title",
    "brand",
    "category",
    "wine_type",
    "is_alcohol_free",
    "is_multipack",
    "size",
    "volume_ml",
    "price_eur",
    "regular_price_eur",
    "price_was_eur",
    "is_offer",
    "is_multibuy",
    "min_qualifying_qty",
    "online_min_order_qty",
    "multibuy_desc",
    "multibuy_effective_unit_eur",
    "discount_desc",
    "promo_eligibility",
    "bonus_start_date",
    "bonus_end_date",
    "upcoming_bonus",
    "ean",
    "abv",
    "country",
    "region",
    "grape",
    "image_url",
    "product_url",
    "web_path",
    "in_stock",
)

_BEER_KEEP_FIELDS = (
    "store",
    "drink",
    "sku",
    "title",
    "brand",
    "category",
    "size",
    "pack_count",
    "unit_ml",
    "volume_l",
    "abv",
    "is_alcohol_free",
    "price_eur",
    "regular_price_eur",
    "price_was_eur",
    "price_now_cents",
    "price_was_cents",
    "effective_unit_price_cents",
    "is_offer",
    "is_multibuy",
    "min_qualifying_qty",
    "multibuy_desc",
    "multibuy_effective_unit_eur",
    "discount_desc",
    "promo_eligibility",
    "is_online_only",
    "bonus_start_date",
    "bonus_end_date",
    "upcoming_bonus",
    "ean",
    "image_url",
    "product_url",
    "web_path",
    "in_stock",
)


def _picnic_token() -> str:
    token = os.environ.get("PICNIC_TOKEN", "").strip()
    if token:
        return token
    token_file = os.environ.get("PICNIC_TOKEN_FILE", "").strip()
    if token_file:
        from albertwine.stores.nl.picnic import load_token

        return load_token(Path(token_file).expanduser())
    raise RuntimeError("Picnic requires PICNIC_TOKEN or PICNIC_TOKEN_FILE")


def normalize_wine_listing(raw: dict[str, Any], default_store: str) -> dict[str, Any] | None:
    if raw.get("in_stock") is False:
        return None
    sku = str(raw.get("sku") or raw.get("id") or raw.get("product_id") or "").strip()
    if not sku:
        return None
    store = str(raw.get("store") or default_store)
    if store == "ah" and raw.get("shop_type") == "GA":
        store = "gall_ah"

    price = raw.get("price_eur")
    if price is None and raw.get("price_now_cents") is not None:
        price = round(float(raw["price_now_cents"]) / 100.0, 2)
    reg = raw.get("regular_price_eur") or raw.get("price_was_eur")
    if reg is None and raw.get("price_was_cents") is not None:
        reg = round(float(raw["price_was_cents"]) / 100.0, 2)

    out: dict[str, Any] = {
        "store": store,
        "drink": "wine",
        "sku": sku,
        "title": raw.get("title") or raw.get("name") or "",
        "brand": raw.get("brand") or raw.get("producer"),
        "category": raw.get("category"),
        "wine_type": raw.get("wine_type"),
        "size": raw.get("size") or raw.get("sales_unit_size"),
        "volume_ml": raw.get("volume_ml"),
        "price_eur": round(float(price), 2) if price is not None else None,
        "regular_price_eur": round(float(reg), 2) if reg is not None else None,
        "price_was_eur": round(float(raw["price_was_eur"]), 2) if raw.get("price_was_eur") is not None else None,
        "image_url": raw.get("image_url") or raw.get("primary_image_url"),
        "product_url": raw.get("product_url")
        or (f"https://www.ah.nl{raw['web_path']}" if raw.get("web_path") else None),
    }
    for k in _WINE_KEEP_FIELDS:
        if k not in out and raw.get(k) is not None:
            out[k] = raw[k]
    return {k: v for k, v in out.items() if v is not None and v != ""}


def normalize_beer_listing(raw: dict[str, Any], default_store: str) -> dict[str, Any] | None:
    if raw.get("in_stock") is False:
        return None
    sku = str(raw.get("sku") or raw.get("id") or "").strip()
    if not sku:
        return None
    store = str(raw.get("store") or default_store)
    out: dict[str, Any] = {"store": store, "drink": "beer", "sku": sku}
    for k in _BEER_KEEP_FIELDS:
        if k in ("store", "drink", "sku"):
            continue
        val = raw.get(k)
        if val is not None and val != "":
            out[k] = val
    if "image_url" not in out and raw.get("primary_image_url"):
        out["image_url"] = raw["primary_image_url"]
    if "product_url" not in out and raw.get("web_path"):
        out["product_url"] = f"https://www.ah.nl{raw['web_path']}"
    if "price_eur" not in out and out.get("price_now_cents"):
        out["price_eur"] = round(float(out["price_now_cents"]) / 100.0, 2)
    return out


def collect_nl_wine(
    store: str,
    *,
    cached_records: dict[str, dict[str, Any]] | None = None,
    daily_refresh: bool = True,
) -> list[dict[str, Any]]:
    if store == "ah":
        from albertwine.stores.nl.ah import collect

        raw_rows = collect("wine")
    elif store == "gall":
        from albertwine.stores.nl.gall import collect_normalized

        raw_rows = collect_normalized()
    elif store == "jumbo":
        from albertwine.stores.nl.jumbo import fetch_jumbo_wines

        raw_rows = fetch_jumbo_wines()
    elif store == "dirk":
        from albertwine.stores.nl.dirk import fetch_dirk_wines

        raw_rows = fetch_dirk_wines()
    elif store == "picnic":
        from albertwine.stores.nl.picnic import fetch_picnic_wines

        raw_rows = fetch_picnic_wines(_picnic_token())
    elif store == "plus":
        from albertwine.stores.nl.plus import collect_normalized

        raw_rows = collect_normalized()
    elif store == "hoogvliet":
        from albertwine.stores.nl.hoogvliet import fetch_hoogvliet_wines

        raw_rows = fetch_hoogvliet_wines()
    elif store == "hema":
        from albertwine.stores.nl.hema import fetch_hema_wines

        raw_rows = fetch_hema_wines()
    elif store == "dekamarkt":
        from albertwine.stores.nl.dekamarkt import fetch_dekamarkt_wines

        raw_rows = fetch_dekamarkt_wines()
    elif store == "vomar":
        from albertwine.stores.nl.vomar import fetch_vomar_wines

        raw_rows = fetch_vomar_wines()
    elif store == "aldi":
        from albertwine.stores.nl.aldi import fetch_aldi_wines

        raw_rows = fetch_aldi_wines(include_hamersma_only=True, cached_records=cached_records)
    elif store == "lidl":
        from albertwine.stores.nl.lidl import fetch_lidl_wines

        raw_rows, _ = fetch_lidl_wines(cached_records=cached_records)
    elif store == "hanos":
        from albertwine.stores.nl.hanos import fetch_hanos_wines

        raw_rows = fetch_hanos_wines()
    elif store == "makro":
        from albertwine.stores.nl.makro import fetch_makro_wines

        raw_rows = fetch_makro_wines(use_cache=cached_records is not None, daily_refresh=daily_refresh)
    elif store == "valkwijn":
        from albertwine.stores.nl.valkwijn import fetch_valkwijn_wines

        raw_rows = fetch_valkwijn_wines()
    elif store == "colaris":
        from albertwine.stores.nl.colaris import fetch_colaris_wines

        raw_rows = fetch_colaris_wines(cached_records=cached_records, daily_refresh=daily_refresh)
    elif store == "okhuysen":
        from albertwine.stores.nl.okhuysen import fetch_okhuysen_wines

        raw_rows = fetch_okhuysen_wines()
    elif store == "mitra":
        from albertwine.stores.nl.mitra import fetch_mitra_wines

        raw_rows = fetch_mitra_wines()
    elif store == "dirckiii":
        from albertwine.stores.nl.dirckiii import fetch_dirckiii_wines

        raw_rows = fetch_dirckiii_wines()
    elif store in ("wijnbeurs", "wijnvoordeel"):
        from albertwine.stores.nl.wijnbeurs import fetch_adobe_wines

        raw_rows = fetch_adobe_wines(store)
    elif store == "bovino":
        from albertwine.stores.nl.bovino import fetch_bovino_wines

        raw_rows = fetch_bovino_wines()
    else:
        raise ValueError(f"Unknown NL wine store: {store!r}")

    out: list[dict[str, Any]] = []
    for r in raw_rows:
        norm = normalize_wine_listing(r, store)
        if norm:
            out.append(norm)
    return out


def collect_nl_beer(
    store: str,
    *,
    cached_records: dict[str, dict[str, Any]] | None = None,
    daily_refresh: bool = True,
) -> list[dict[str, Any]]:
    from albertwine.stores.nl import ah, beer

    if store == "ah":
        raw_rows = ah.collect("beer")
    elif store == "dirk":
        raw_rows = beer.fetch_dirk_beers()
    elif store == "jumbo":
        raw_rows = beer.fetch_jumbo_beers()
    elif store == "picnic":
        raw_rows = beer.fetch_picnic_beers(_picnic_token())
    elif store == "lidl":
        raw_rows = beer.fetch_lidl_beers()
    elif store == "aldi":
        raw_rows = beer.fetch_aldi_beers()
    elif store == "hanos":
        raw_rows = beer.fetch_hanos_beers()
    elif store == "drankdozijn":
        raw_rows = beer.fetch_drankdozijn_beers()
    elif store == "beerrepublic":
        # BeerRepublic keeps ABV and volume on its product pages, so known ones are not fetched
        # again. A page without a volume is retried once a day.
        known = {
            sku: (rec.get("abv"), rec.get("unit_ml"))
            for sku, rec in (cached_records or {}).items()
            if not daily_refresh or rec.get("unit_ml") is not None
        }
        raw_rows = beer.fetch_beerrepublic_beers(known)
    else:
        raise ValueError(f"Unknown NL beer store: {store!r}")

    out: list[dict[str, Any]] = []
    for r in raw_rows:
        norm = normalize_beer_listing(r, store)
        if norm:
            out.append(norm)
    return out
