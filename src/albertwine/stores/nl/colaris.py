#!/usr/bin/env python3
"""Colaris (colaris.nl) public wine catalogue & promo collector.

Uses Colaris's public Magento 2 GraphQL endpoint (`/graphql` with header
`Store: colaris_nl`) to pull all active wines across:
  - Alle wijnen bij Colaris (category 8346: Rood, Wit, Rosé, Mousserend,
    Dessertwijn, Port, Alcoholvrij, Halve flessen, Magnums, Primeurverkoop)
  - Wijnpakketten (category 9488) and Sparkling tea (category 14251)
while excluding Wijnaccessoires (category 9491) and gift cards.

VAT (BTW) & case-pricing notes:
  - Colaris is a Dutch consumer webshop; all prices are incl. BTW (confirmed
    in colaris.nl Algemene Voorwaarden).
  - Standard bottle listings (`p_is_package != "1"`) are priced **per bottle**
    (even when shipped in a wooden box / `KIST`).
  - Multi-bottle packs / mystery cases (`p_is_package == "1"`, category 9488
    Wijnpakketten, or titles with `(N flessen)`) are priced **per pack/case**.
    Because Colaris stores single-bottle volume in `p_vpe_content` (e.g.
    `0.750000`) and bottle count in `import_bottlespercase` (e.g. `12`), we
    compute total pack volume `bottle_vol_ml * bottle_count` so
    `is_multipack = true`, `is_standard_75cl = false`, and `price_per_75cl_eur`
    reflects the true per-75cl bottle equivalent.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

from albertwine.stores.common import (  # noqa: E402
    atomic_write_json,
    connect_store_db,
    detect_alcohol_free,
    finish_sync_run,
    http_request,
    infer_wine_type,
    parse_iso_date,
    parse_volume_ml,
    save_store_snapshot,
    select_refresh_skus,
    start_sync_run,
    strip_private_fields,
    summarize_records,
)

DEFAULT_STORES_DB = os.environ.get(
    "STORES_DB", str(Path(os.environ.get("ALBERTWINE_DATA", "data")) / ".cache" / "stores.sqlite")
)

COLARIS_BASE = "https://www.colaris.nl"
COLARIS_GRAPHQL_URL = f"{COLARIS_BASE}/graphql"
COLARIS_STORE_CODE = "colaris_nl"

CAT_ALL_WINES = "8346"
CAT_PAKKETTEN = "9488"
CAT_ACCESSOIRES = 9491
CAT_ALCOHOLVRIJ = 12417
CAT_SPARKLING_TEA = "14251"
CAT_PORT_DESSERT = 11123
CAT_ROOD = 8349
CAT_WIT = 8355
CAT_ROSE = 8358
CAT_MOUSSEREND = 8361

NON_WINE_TITLE_RE = re.compile(
    r"\b(wijnglas|wijnglazen|coravin|cadeaucard|cadeaubon|kadobon|"
    r"kurkentrekker|wijnkoeler|karaf|verpakking|geschenkverpakking|houten\s+kist\s+leeg|"
    r"wijnboek|proefglas|decanter)\b",
    re.IGNORECASE,
)

PRODUCTS_QUERY = """
query ColarisProducts($catId: String!, $pageSize: Int!, $page: Int!) {
  products(
    filter: { category_id: { eq: $catId } }
    pageSize: $pageSize
    currentPage: $page
  ) {
    total_count
    page_info {
      current_page
      page_size
      total_pages
    }
    items {
      uid
      sku
      name
      url_key
      canonical_url
      stock_status
      only_x_left_in_stock
      special_price
      special_to_date
      image { url }
      small_image { url }
      categories {
        id
        name
        url_path
      }
      price_range {
        minimum_price {
          regular_price { value currency }
          final_price { value currency }
          discount { amount_off percent_off }
        }
      }
      price_tiers {
        quantity
        final_price { value currency }
        discount { amount_off percent_off }
      }
      comp: custom_attributesV2(filters: { is_comparable: true }) {
        items {
          code
          ... on AttributeValue { value }
          ... on AttributeSelectedOptions { selected_options { label value } }
        }
      }
      front: custom_attributesV2(filters: { is_visible_on_front: true }) {
        items {
          code
          ... on AttributeValue { value }
          ... on AttributeSelectedOptions { selected_options { label value } }
        }
      }
      listing: custom_attributesV2(filters: { used_in_product_listing: true }) {
        items {
          code
          ... on AttributeValue { value }
          ... on AttributeSelectedOptions { selected_options { label value } }
        }
      }
    }
  }
}
"""


SLIM_PRODUCTS_QUERY = """
query ColarisProductsSlim($catId: String!, $pageSize: Int!, $page: Int!) {
  products(
    filter: { category_id: { eq: $catId } }
    pageSize: $pageSize
    currentPage: $page
  ) {
    total_count
    page_info {
      current_page
      page_size
      total_pages
    }
    items {
      uid
      sku
      name
      url_key
      canonical_url
      stock_status
      only_x_left_in_stock
      special_price
      special_to_date
      image { url }
      small_image { url }
      categories {
        id
        name
        url_path
      }
      price_range {
        minimum_price {
          regular_price { value currency }
          final_price { value currency }
          discount { amount_off percent_off }
        }
      }
      price_tiers {
        quantity
        final_price { value currency }
        discount { amount_off percent_off }
      }
    }
  }
}
"""

ATTRS_BY_SKU_QUERY = """
query ColarisAttrsBySku($skus: [String!]!, $pageSize: Int!) {
  products(filter: { sku: { in: $skus } }, pageSize: $pageSize) {
    items {
      sku
      comp: custom_attributesV2(filters: { is_comparable: true }) {
        items {
          code
          ... on AttributeValue { value }
          ... on AttributeSelectedOptions { selected_options { label value } }
        }
      }
      front: custom_attributesV2(filters: { is_visible_on_front: true }) {
        items {
          code
          ... on AttributeValue { value }
          ... on AttributeSelectedOptions { selected_options { label value } }
        }
      }
      listing: custom_attributesV2(filters: { used_in_product_listing: true }) {
        items {
          code
          ... on AttributeValue { value }
          ... on AttributeSelectedOptions { selected_options { label value } }
        }
      }
    }
  }
}
"""


def colaris_graphql(
    query: str, variables: dict[str, Any] | None = None, *, delay: float = 0.0
) -> dict[str, Any]:
    if delay > 0:
        time.sleep(delay)
    payload: dict[str, Any] = {"query": query}
    if variables is not None:
        payload["variables"] = variables
    raw = http_request(
        COLARIS_GRAPHQL_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Store": COLARIS_STORE_CODE,
        },
        timeout=45,
    )
    body = json.loads(raw.decode("utf-8"))
    if body.get("errors") and not body.get("data"):
        raise RuntimeError(f"Colaris GraphQL errors: {body['errors'][:2]}")
    return body["data"]


def fetch_category_pages(
    cat_id: str,
    *,
    page_size: int = 100,
    workers: int = 8,
    delay: float = 0.0,
    query: str = PRODUCTS_QUERY,
) -> tuple[int, list[dict[str, Any]]]:
    first_data = colaris_graphql(
        query,
        {"catId": cat_id, "pageSize": page_size, "page": 1},
        delay=delay,
    )
    prods = first_data.get("products") or {}
    total = int(prods.get("total_count") or 0)
    total_pages = int((prods.get("page_info") or {}).get("total_pages") or 1)
    items = list(prods.get("items") or [])
    if total_pages <= 1:
        return total, items

    pages = list(range(2, total_pages + 1))
    if workers <= 1:
        for p in pages:
            d = colaris_graphql(
                query,
                {"catId": cat_id, "pageSize": page_size, "page": p},
                delay=delay,
            )
            items.extend((d.get("products") or {}).get("items") or [])
        return total, items

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(workers, len(pages))) as ex:
        futs = {
            ex.submit(
                colaris_graphql,
                query,
                {"catId": cat_id, "pageSize": page_size, "page": p},
                delay=delay,
            ): p
            for p in pages
        }
        by_page: dict[int, list[dict[str, Any]]] = {}
        for fut in concurrent.futures.as_completed(futs):
            p = futs[fut]
            by_page[p] = list(((fut.result() or {}).get("products") or {}).get("items") or [])
        for p in sorted(by_page):
            items.extend(by_page[p])
    return total, items


def _fetch_all_categories_parallel(
    *,
    query: str,
    page_size: int,
    workers: int,
    delay: float,
) -> tuple[dict[str, dict[str, Any]], dict[str, int]]:
    cat_specs = (
        ("Alle wijnen", CAT_ALL_WINES),
        ("Wijnpakketten", CAT_PAKKETTEN),
        ("Sparkling tea", CAT_SPARKLING_TEA),
    )
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(cat_specs)) as ex:
        firsts = list(
            ex.map(
                lambda c: colaris_graphql(query, {"catId": c[1], "pageSize": page_size, "page": 1}, delay=delay),
                cat_specs,
            )
        )

    pages_by_cat: dict[int, dict[int, list[dict[str, Any]]]] = {}
    reported_by_cat: dict[str, int] = {}
    extra_tasks: list[tuple[int, str, int]] = []

    for idx, ((label, cid), first_data) in enumerate(zip(cat_specs, firsts)):
        prods = first_data.get("products") or {}
        reported_by_cat[label] = int(prods.get("total_count") or 0)
        total_pages = int((prods.get("page_info") or {}).get("total_pages") or 1)
        pages_by_cat[idx] = {1: list(prods.get("items") or [])}
        for p in range(2, total_pages + 1):
            extra_tasks.append((idx, cid, p))

    if extra_tasks:
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(workers, len(extra_tasks)))) as ex:
            futs = {
                ex.submit(colaris_graphql, query, {"catId": cid, "pageSize": page_size, "page": p}, delay=delay): (idx, p)
                for idx, cid, p in extra_tasks
            }
            for fut in concurrent.futures.as_completed(futs):
                idx, p = futs[fut]
                pages_by_cat[idx][p] = list(((fut.result() or {}).get("products") or {}).get("items") or [])

    items_by_sku: dict[str, dict[str, Any]] = {}
    for idx in range(len(cat_specs)):
        for p in sorted(pages_by_cat[idx]):
            for it in pages_by_cat[idx][p]:
                sku = (it.get("sku") or "").strip()
                if sku and sku not in items_by_sku:
                    items_by_sku[sku] = it
    return items_by_sku, reported_by_cat


def _fetch_attrs_for_skus(skus: list[str], *, chunk_size: int = 50, workers: int = 8) -> dict[str, dict[str, Any]]:
    if not skus:
        return {}
    chunks = [skus[i : i + chunk_size] for i in range(0, len(skus), chunk_size)]
    out: dict[str, dict[str, Any]] = {}

    def _run(batch: list[str]) -> list[dict[str, Any]]:
        data = colaris_graphql(ATTRS_BY_SKU_QUERY, {"skus": batch, "pageSize": len(batch)})
        return list((data.get("products") or {}).get("items") or [])

    if len(chunks) == 1 or workers <= 1:
        for ch in chunks:
            for it in _run(ch):
                sku = (it.get("sku") or "").strip()
                if sku:
                    out[sku] = merge_custom_attrs(it)
        return out

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(workers, len(chunks))) as ex:
        for items in ex.map(_run, chunks):
            for it in items:
                sku = (it.get("sku") or "").strip()
                if sku:
                    out[sku] = merge_custom_attrs(it)
    return out


def merge_custom_attrs(item: dict[str, Any]) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for bucket in ("listing", "comp", "front"):
        for a in (item.get(bucket) or {}).get("items") or []:
            code = a.get("code")
            if not code:
                continue
            if "selected_options" in a:
                labels = [
                    str(o.get("label") or "").strip()
                    for o in (a.get("selected_options") or [])
                    if str(o.get("label") or "").strip()
                ]
                if labels:
                    merged[code] = labels
            else:
                val = a.get("value")
                if val is not None and str(val).strip() != "":
                    merged[code] = str(val).strip()
    return merged


def first_str(val: Any) -> str | None:
    if isinstance(val, list):
        return val[0].strip() if val and str(val[0]).strip() else None
    if isinstance(val, str) and val.strip():
        return val.strip()
    return None


def join_list(val: Any) -> str | None:
    if isinstance(val, list):
        cleaned = [str(v).strip() for v in val if str(v).strip()]
        return ", ".join(cleaned) if cleaned else None
    if isinstance(val, str) and val.strip():
        return val.strip()
    return None


def parse_abv(val: Any) -> float | None:
    s = first_str(val)
    if not s:
        return None
    m = re.search(r"([0-9]+(?:[.,][0-9]+)?)", s)
    if not m:
        return None
    try:
        v = float(m.group(1).replace(",", "."))
        return round(v, 2) if 0.0 <= v <= 60.0 else None
    except ValueError:
        return None


def parse_vintage(attrs: dict[str, Any], title: str) -> str | None:
    v = first_str(attrs.get("pf_vintage"))
    if v:
        if re.fullmatch(r"(19|20)\d{2}", v):
            return v
        if v.lower() in ("nv", "n.v.", "non vintage", "non-vintage", "geen jaargang"):
            return "NV"
    m = re.search(r"\b(19[5-9]\d|20[0-3]\d)\b", title)
    return m.group(1) if m else None


def parse_colaris_volume(
    attrs: dict[str, Any],
    cat_ids: set[int],
    title: str,
) -> tuple[str | None, int | None, bool, int | None]:
    """Return (size_display, total_volume_ml, is_multipack, case_bottle_count)."""
    is_pkg_attr = str(attrs.get("p_is_package") or "0") == "1"
    in_pkg_cat = int(CAT_PAKKETTEN) in cat_ids

    # Check explicit bottle count in title like "(12 flessen)" or "6 flessen"
    m_fl = re.search(r"\b(\d+)\s*(?:flessen|flesjes)\b", title, re.IGNORECASE)
    title_count = int(m_fl.group(1)) if m_fl else None

    # Check explicit pack expression in title like "6 x 0,75L" or "3x75cl"
    t_vol, t_mp = parse_volume_ml(None, title)

    # Per-bottle volume from p_vpe_content (liters, e.g. "0.750000", "1.500000", "0.375000")
    vpe_liters: float | None = None
    raw_vpe = first_str(attrs.get("p_vpe_content"))
    if raw_vpe:
        try:
            v = float(raw_vpe.replace(",", "."))
            if v > 0:
                vpe_liters = v
        except ValueError:
            pass
    single_ml = int(round(vpe_liters * 1000)) if vpe_liters else (t_vol if not t_mp else None)

    is_package = (
        is_pkg_attr
        or in_pkg_cat
        or t_mp
        or bool(title_count and title_count > 1)
        or bool(re.search(r"\b(mystery\s*doos|proefpakket|wijnpakket|pakket)\b", title, re.IGNORECASE))
    )

    if is_package:
        bottles = title_count
        if not bottles:
            raw_bpc = first_str(attrs.get("import_bottlespercase"))
            if raw_bpc and raw_bpc.isdigit() and int(raw_bpc) > 1:
                bottles = int(raw_bpc)
        if t_mp and t_vol:
            return f"{bottles}x{single_ml}ml" if (bottles and single_ml) else None, t_vol, True, bottles
        if bottles and single_ml:
            # Colaris inconsistently stores p_vpe_content on packs: some packs store per-bottle
            # volume (e.g. 0.75L for a 12-pack -> 9.0L total) while others already pre-multiply
            # (e.g. 4.5L for a 6-pack or 2.25L for a 3-pack). Detect pre-multiplied totals cleanly.
            per_bottle_if_total = single_ml / bottles
            if any(abs(per_bottle_if_total - std) <= 15 for std in (375, 500, 750, 1000, 1500)):
                total_ml = single_ml
                per_l = round(per_bottle_if_total / 1000.0, 3)
                size_disp = f"{bottles} x {per_l:g}L"
            else:
                total_ml = bottles * single_ml
                size_disp = f"{bottles} x {vpe_liters:g}L" if vpe_liters else f"{bottles} flessen"
            return size_disp, total_ml, True, bottles
        if bottles:
            return f"{bottles} flessen", bottles * 750, True, bottles
        return "Pakket", single_ml, True, None

    # Single-bottle listing
    if single_ml:
        if vpe_liters:
            size_disp = f"{vpe_liters:g}L".replace(".", ",")
        else:
            size_disp = f"{single_ml}ml"
        return size_disp, single_ml, False, None

    return None, None, False, None


def classify_colaris_wine_type(
    attrs: dict[str, Any],
    cat_ids: set[int],
    subs: list[str],
    title: str,
) -> str:
    colors = [c.lower() for c in (attrs.get("color") or []) if isinstance(c, str)]
    pf_types = [t.lower() for t in (attrs.get("pf_type") or []) if isinstance(t, str)]
    combined = " ".join(colors + pf_types)

    if any(k in combined for k in ("port", "sherry", "vermouth", "madeira")):
        return "fortified"
    if CAT_MOUSSEREND in cat_ids or any(
        k in combined for k in ("mousserend", "champagne", "cava", "prosecco", "sparkling")
    ):
        return "sparkling"
    if CAT_ROSE in cat_ids or "rosé" in colors or "rose" in colors or any("rosé" in t for t in pf_types):
        return "rose"
    if "dessertwijn" in combined:
        # Preserve still color for sweet white/red if clear, else "other" like HANOS/Valk Wijn
        if any(k in title.lower() for k in ("port", "sherry", "madeira", "banyuls", "maury")):
            return "fortified"
        return "other"
    if CAT_WIT in cat_ids or "wit" in colors or any("witte" in t for t in pf_types):
        return "white"
    if CAT_ROOD in cat_ids or "rood" in colors or any("rode" in t for t in pf_types):
        return "red"
    if CAT_PORT_DESSERT in cat_ids:
        if any(k in title.lower() for k in ("port", "sherry", "madeira", "marsala")):
            return "fortified"
    return infer_wine_type("Wijn", subs, title)


def extract_producer(cats: list[dict[str, Any]], attrs: dict[str, Any]) -> str | None:
    for c in cats:
        up = (c.get("url_path") or "").lower()
        name = (c.get("name") or "").strip()
        if up.startswith("wijnhuizen/") and name:
            # Strip marketing suffix like " - wijnmaker van het jaar"
            name = re.sub(r"\s*-\s*wijnmaker.*$", "", name, flags=re.IGNORECASE).strip()
            return name
    wh = first_str(attrs.get("pf_winehouse"))
    if wh:
        return wh
    return None


def extract_tier_pricing(
    price_tiers: list[dict[str, Any]] | None,
    unit_price_eur: float,
) -> tuple[bool, int, str | None, float | None]:
    if not price_tiers:
        return False, 1, None, None
    tiers: list[tuple[int, float]] = []
    for t in price_tiers:
        qty = int(round(float(t.get("quantity") or 0)))
        fp = (t.get("final_price") or {}).get("value")
        if qty > 1 and fp is not None and 0 < float(fp) < unit_price_eur:
            tiers.append((qty, round(float(fp), 2)))
    if not tiers:
        return False, 1, None, None
    tiers.sort(key=lambda x: x[0])
    qty, eff = tiers[0]
    return True, qty, f"vanaf {qty} flessen €{eff:.2f}/st", eff


def fetch_colaris_wines(
    *,
    include_fortified: bool = True,
    page_size: int = 50,
    workers: int = 12,
    delay: float = 0.0,
    cached_records: dict[str, dict[str, Any]] | None = None,
    daily_refresh: bool = True,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    use_slim = bool(cached_records)
    if use_slim:
        assert cached_records is not None
        # Overlap the known daily revalidation / incomplete-retry attr lookup with
        # the slim catalogue pagination, keeping total concurrency <= `workers`.
        prefetch_skus: list[str] = []
        if daily_refresh:
            pre_inc = [
                sku
                for sku, prev in cached_records.items()
                if prev.get("abv") is None or prev.get("volume_ml") is None or not prev.get("country")
            ]
            pre_comp = [
                sku
                for sku, prev in cached_records.items()
                if not (prev.get("abv") is None or prev.get("volume_ml") is None or not prev.get("country"))
            ]
            prefetch_skus = sorted(
                select_refresh_skus(
                    pre_inc,
                    pre_comp,
                    incomplete_budget=100,
                    revalidate_period_days=14,
                    revalidate_budget=100,
                )
            )

        attr_workers = min(4, max(1, workers // 4)) if prefetch_skus else 0
        slim_workers = max(1, workers - attr_workers)
        fetched_attrs: dict[str, dict[str, Any]] = {}
        if prefetch_skus:
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pf_pool:
                pf_fut = pf_pool.submit(
                    _fetch_attrs_for_skus,
                    prefetch_skus,
                    chunk_size=50,
                    workers=attr_workers,
                )
                items_by_sku, reported_by_cat = _fetch_all_categories_parallel(
                    query=SLIM_PRODUCTS_QUERY,
                    page_size=page_size,
                    workers=slim_workers,
                    delay=delay,
                )
                fetched_attrs.update(pf_fut.result())
        else:
            items_by_sku, reported_by_cat = _fetch_all_categories_parallel(
                query=SLIM_PRODUCTS_QUERY,
                page_size=page_size,
                workers=workers,
                delay=delay,
            )

        # Fetch full custom_attributesV2 for any genuinely new or title-changed SKUs
        # not already covered by the overlapped refresh batch.
        need_attrs: set[str] = set()
        for sku, it in items_by_sku.items():
            title = (it.get("name") or "").strip()
            if not title or NON_WINE_TITLE_RE.search(title):
                continue
            cats = it.get("categories") or []
            cat_ids = {int(c["id"]) for c in cats if c.get("id") is not None}
            if CAT_ACCESSOIRES in cat_ids:
                continue
            if (it.get("stock_status") or "").upper() != "IN_STOCK":
                # Out-of-stock items are filtered out downstream in normalize_wine_listing
                continue
            prev = cached_records.get(sku)
            if (prev is None or prev.get("title") != title) and sku not in fetched_attrs:
                need_attrs.add(sku)
        if need_attrs:
            fetched_attrs.update(_fetch_attrs_for_skus(sorted(need_attrs), chunk_size=50, workers=workers))
    else:
        items_by_sku, reported_by_cat = _fetch_all_categories_parallel(
            query=PRODUCTS_QUERY,
            page_size=min(page_size, 50),
            workers=max(workers, 12),
            delay=delay,
        )
        fetched_attrs = {}

    records: list[dict[str, Any]] = []
    skipped_non_wine = 0
    skipped_fortified = 0
    skipped_no_price = 0

    for sku in sorted(items_by_sku):
        it = items_by_sku[sku]
        title = (it.get("name") or "").strip()
        if not title:
            continue

        cats = it.get("categories") or []
        cat_ids = {int(c["id"]) for c in cats if c.get("id") is not None}
        prev = cached_records.get(sku) if (use_slim and cached_records) else None
        has_live_attrs = (not use_slim) or (sku in fetched_attrs)
        attrs = fetched_attrs[sku] if sku in fetched_attrs else merge_custom_attrs(it)

        if CAT_ACCESSOIRES in cat_ids or str(attrs.get("custom_gift_card") or "0") == "1":
            skipped_non_wine += 1
            continue
        if NON_WINE_TITLE_RE.search(title):
            skipped_non_wine += 1
            continue

        # Pricing (always 100% live from SLIM_PRODUCTS_QUERY)
        min_price = ((it.get("price_range") or {}).get("minimum_price") or {})
        reg_val = (min_price.get("regular_price") or {}).get("value")
        fin_val = (min_price.get("final_price") or {}).get("value")
        if fin_val is None or float(fin_val) <= 0:
            skipped_no_price += 1
            continue

        price_eur = round(float(fin_val), 2)
        regular_price = round(
            float(reg_val) if (reg_val is not None and float(reg_val) > 0) else price_eur,
            2,
        )
        has_discount = regular_price > price_eur
        promo_price = price_eur if has_discount else None
        price_was = regular_price if has_discount else None
        is_offer = has_discount

        discount_desc: str | None = None
        if has_discount:
            pct = (min_price.get("discount") or {}).get("percent_off")
            if pct and float(pct) > 0:
                discount_desc = f"{round(float(pct))}% korting"
            else:
                discount_desc = "Aanbieding"

        bonus_end = parse_iso_date(it.get("special_to_date")) if has_discount else None

        is_mb, min_qty, mb_desc, mb_eff = extract_tier_pricing(
            it.get("price_tiers"), price_eur
        )
        if is_mb and not discount_desc:
            discount_desc = mb_desc

        # Clean subcategory labels
        skip_cat_names = {
            "Alle wijnen bij Colaris",
            "Wijnlanden",
            "Wijngebieden",
            "Druivenrassen",
            "Wijnhuizen",
            "Wijnen boven >€ 25",
            "Wijnen <€1000",
            "Wijnen boven 150 euro",
            "Automation personalisatieflow mailing",
            "Uw wijnselectie",
        }
        subs: list[str] = []
        for c in cats:
            cname = (c.get("name") or "").strip()
            up = (c.get("url_path") or "").lower()
            if not cname or cname in skip_cat_names or up.startswith("wijnhuizen/"):
                continue
            if cname not in subs:
                subs.append(cname)

        if has_live_attrs or prev is None:
            wtype = classify_colaris_wine_type(attrs, cat_ids, subs, title)
            is_af = (
                CAT_ALCOHOLVRIJ in cat_ids
                or str(attrs.get("web_wine_nonalcoholic") or "0") == "1"
                or detect_alcohol_free(title, subs)
            )
            abv = parse_abv(attrs.get("pf_alcohol"))
            if abv is not None and abv == 0.0:
                is_af = True
            size_disp, vol_ml, is_mp, case_bottles = parse_colaris_volume(attrs, cat_ids, title)
            country = join_list(attrs.get("pf_country"))
            region = join_list(attrs.get("pf_region"))
            grape = join_list(attrs.get("pf_grape"))
            vintage = parse_vintage(attrs, title)
            producer = extract_producer(cats, attrs)
            color_lbl = first_str(attrs.get("color"))
            category = f"Wijnen / {color_lbl}" if color_lbl else "Wijnen"
        else:
            wtype = prev.get("wine_type") or classify_colaris_wine_type(attrs, cat_ids, subs, title)
            is_af = bool(prev.get("is_alcohol_free"))
            abv = prev.get("abv")
            size_disp = prev.get("size")
            vol_ml = prev.get("volume_ml")
            is_mp = bool(prev.get("is_multipack"))
            case_bottles = None
            country = prev.get("country")
            region = prev.get("region")
            grape = prev.get("grape")
            vintage = parse_vintage({}, title)
            producer = extract_producer(cats, attrs) or prev.get("brand")
            category = prev.get("category") or "Wijnen"

        if not include_fortified and wtype == "fortified":
            skipped_fortified += 1
            continue

        tax_cls = (first_str(attrs.get("tax_class_id")) or "").lower()
        if "low" in tax_cls or "laag" in tax_cls or is_af:
            vat_rate = 0.09
        else:
            vat_rate = 0.21

        is_standard_75cl = bool(
            vol_ml is not None and 700 <= vol_ml <= 760 and not is_mp
        )
        price_per_75cl = (
            round(price_eur * 750.0 / vol_ml, 2) if (vol_ml and vol_ml > 0) else None
        )

        stock_status = (it.get("stock_status") or "").upper()
        in_stock = stock_status == "IN_STOCK"
        availability = "AVAILABLE" if in_stock else (stock_status or "OUT_OF_STOCK")

        origin = (
            f"{country} — {region}"
            if (country and region)
            else (country or region or None)
        )

        url_key = (it.get("url_key") or it.get("canonical_url") or "").strip().lstrip("/")
        product_url = f"{COLARIS_BASE}/{url_key}" if url_key else COLARIS_BASE

        raw_img = ((it.get("image") or {}).get("url") or (it.get("small_image") or {}).get("url") or "").strip()
        image_url = raw_img.split("?")[0] if raw_img else None

        records.append(
            {
                "store": "colaris",
                "sku": sku,
                "title": title,
                "brand": producer,
                "producer": producer,
                "category": category,
                "subcategories": subs,
                "wine_type": wtype,
                "is_alcohol_free": is_af,
                "is_multipack": is_mp,
                "case_bottle_count": case_bottles,
                "size": size_disp,
                "volume_ml": vol_ml,
                "is_standard_75cl": is_standard_75cl,
                "in_stock": in_stock,
                "availability": availability,
                "price_eur": price_eur,
                "regular_price_eur": regular_price,
                "vat_rate": vat_rate,
                "promo_price_eur": promo_price,
                "price_was_eur": price_was,
                "price_per_75cl_eur": price_per_75cl,
                "is_offer": is_offer,
                "is_multibuy": is_mb,
                "min_qualifying_qty": min_qty,
                "multibuy_desc": mb_desc,
                "multibuy_effective_unit_eur": mb_eff,
                "discount_desc": discount_desc,
                "bonus_start_date": None,
                "bonus_end_date": bonus_end,
                "bonus_period_desc": f"t/m {bonus_end}" if bonus_end else None,
                "upcoming_bonus": None,
                "ean": None,
                "abv": abv,
                "origin": origin,
                "country": country,
                "region": region,
                "grape": grape,
                "vintage": vintage,
                "is_en_primeur": str(attrs.get("en_primeur") or "0") == "1",
                "image_url": image_url,
                "product_url": product_url,
                "_raw": {
                    "sku": sku,
                    "price_range": it.get("price_range"),
                    "attrs": attrs,
                },
            }
        )

    meta = {
        "include_fortified": include_fortified,
        "store_code": COLARIS_STORE_CODE,
        "vat_policy": "prices incl. BTW (Dutch consumer webshop, confirmed in colaris.nl terms)",
        "reported_by_category": reported_by_cat,
        "skipped_non_wine": skipped_non_wine,
        "skipped_fortified": skipped_fortified,
        "skipped_no_price": skipped_no_price,
    }
    return records, meta


def main() -> None:
    p = argparse.ArgumentParser(description="Sync Colaris (colaris.nl) wine catalogue")
    p.add_argument(
        "--db",
        default=DEFAULT_STORES_DB,
        help="SQLite DB path (empty to skip DB write)",
    )
    p.add_argument(
        "--no-db",
        action="store_true",
        help="Skip writing to SQLite DB (emit JSON/summary only)",
    )
    p.add_argument("--json-out", help="Optional path to write clean normalized JSON")
    p.add_argument(
        "--no-fortified",
        action="store_true",
        help="Skip Port / Sherry / fortified wines",
    )
    p.add_argument("--page-size", type=int, default=100, help="GraphQL page size")
    p.add_argument("--workers", type=int, default=3, help="Concurrent page fetch workers")
    p.add_argument("--delay", type=float, default=0.05, help="Per-page delay (seconds)")
    args = p.parse_args()

    use_db = bool(args.db) and not args.no_db
    conn = connect_store_db(args.db) if use_db else None
    run_id = start_sync_run(conn, "colaris") if conn else None
    try:
        records, meta = fetch_colaris_wines(
            include_fortified=not args.no_fortified,
            page_size=min(max(args.page_size, 1), 200),
            workers=max(args.workers, 1),
            delay=args.delay,
        )
        obs_added = 0
        if conn and run_id is not None:
            obs_added = save_store_snapshot(
                conn, run_id=run_id, store="colaris", records=records
            )
            finish_sync_run(conn, run_id, "ok", len(records), obs_added, meta=meta)

        summary = summarize_records("colaris", records)
        summary["observations_added"] = obs_added
        summary["meta"] = meta

        if args.json_out:
            atomic_write_json(
                Path(args.json_out),
                {
                    "summary": summary,
                    "wines": strip_private_fields(records),
                },
            )
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    except Exception as e:
        if conn and run_id is not None:
            finish_sync_run(conn, run_id, "error", 0, 0, error=str(e))
        print(f"ERROR: {e}", file=sys.stderr)
        raise
    finally:
        if conn:
            conn.close()


if __name__ == "__main__":
    main()
