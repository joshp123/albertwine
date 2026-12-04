"""UK (GB) supermarket beer collectors."""

from __future__ import annotations

from typing import Any

GB_BEER_STORES: tuple[str, ...] = (
    "aldi_uk",
    "lidl_uk",
    "asda_uk",
    "ms_uk",
    "ocado_uk",
    "sainsburys_uk",
    "tesco_uk",
    "waitrose_uk",
)

_GB_KEEP_FIELDS = (
    "store",
    "drink",
    "sku",
    "title",
    "brand",
    "brewer",
    "origin",
    "category",
    "size",
    "pack_count",
    "unit_ml",
    "volume_l",
    "abv",
    "is_alcohol_free",
    "price_gbp",
    "regular_price_gbp",
    "price_was_gbp",
    "is_offer",
    "discount_desc",
    "is_online_only",
    "ean",
    "image_url",
    "product_url",
    "in_stock",
)


def normalize_gb_beer_listing(raw: dict[str, Any], default_store: str) -> dict[str, Any] | None:
    if raw.get("in_stock") is False:
        return None
    sku = str(raw.get("sku") or raw.get("id") or "").strip()
    if not sku:
        return None
    out: dict[str, Any] = {"store": str(raw.get("store") or default_store), "drink": "beer_gb", "sku": sku}
    for k in _GB_KEEP_FIELDS:
        if k in ("store", "drink", "sku"):
            continue
        val = raw.get(k)
        if val is not None and val != "":
            out[k] = val
    return out


def collect_gb_beer(
    store: str,
    *,
    cached_records: dict[str, dict[str, Any]] | None = None,
    daily_refresh: bool = True,
) -> list[dict[str, Any]]:
    if store == "aldi_uk":
        from albertwine.stores.gb.aldi_lidl import fetch_aldi_uk

        raw_rows, _ = fetch_aldi_uk()
    elif store == "lidl_uk":
        from albertwine.stores.gb.aldi_lidl import fetch_lidl_uk

        raw_rows, _ = fetch_lidl_uk()
    elif store == "asda_uk":
        from albertwine.stores.gb.asda import collect

        raw_rows = collect(cached_records=cached_records, daily_refresh=daily_refresh)
    elif store == "ocado_uk":
        from albertwine.stores.gb.ocado_cdp import scrape

        raw_rows = scrape(cached_records=cached_records, daily_refresh=daily_refresh)
    elif store == "ms_uk":
        from albertwine.stores.gb.ms import collect

        raw_rows, _, _, _ = collect(cached_records=cached_records, daily_refresh=daily_refresh)
    elif store == "waitrose_uk":
        from albertwine.stores.gb.waitrose import collect

        raw_rows, _, _ = collect(cached_records=cached_records, daily_refresh=daily_refresh)
    elif store == "sainsburys_uk":
        from albertwine.stores.gb.sainsburys_cffi import scrape

        raw_rows = scrape()
    elif store == "tesco_uk":
        from albertwine.stores.gb.tesco_cdp import scrape

        raw_rows = scrape()
    else:
        raise ValueError(f"Unknown GB beer store: {store!r}")

    out: list[dict[str, Any]] = []
    for r in raw_rows:
        norm = normalize_gb_beer_listing(r, store)
        if norm:
            out.append(norm)
    return out
