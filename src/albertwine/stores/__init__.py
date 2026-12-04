"""Store collectors for NL wine/beer and GB beer."""

from __future__ import annotations

from typing import Any

from albertwine.stores.gb import GB_BEER_STORES, collect_gb_beer
from albertwine.stores.nl import NL_BEER_STORES, NL_WINE_STORES, collect_nl_beer, collect_nl_wine

ALL_WINE_STORES: tuple[str, ...] = NL_WINE_STORES
ALL_NL_BEER_STORES: tuple[str, ...] = NL_BEER_STORES
ALL_GB_BEER_STORES: tuple[str, ...] = GB_BEER_STORES


def collect_store(
    store: str,
    drink: str,
    *,
    cached_br: dict[str, tuple[float | None, int | None]] | None = None,
    cached_records: dict[str, dict[str, Any]] | None = None,
    daily_refresh: bool = True,
) -> list[dict[str, Any]]:
    """Collect normalized listings for one `(store, drink)` scope."""
    if drink == "wine":
        return collect_nl_wine(store, cached_records=cached_records, daily_refresh=daily_refresh)
    if drink == "beer":
        return collect_nl_beer(store, cached_br=cached_br)
    if drink == "beer_gb":
        return collect_gb_beer(store, cached_records=cached_records, daily_refresh=daily_refresh)
    raise ValueError(f"Unsupported drink scope: {drink!r}")


def stores_for_drink(drink: str) -> tuple[str, ...]:
    if drink == "wine":
        return ALL_WINE_STORES
    if drink == "beer":
        return ALL_NL_BEER_STORES
    if drink == "beer_gb":
        return ALL_GB_BEER_STORES
    raise ValueError(f"Unsupported drink scope: {drink!r}")
