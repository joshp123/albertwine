#!/usr/bin/env python3
"""Jumbo Dutch wine catalogue & promo collector.

Uses Jumbo's public GraphQL endpoint (https://www.jumbo.com/api/graphql) with
the JUMBO_WEB-search Apollo client headers (no login required) to pull:
  - All wines across Witte wijn, Rode wijn, Rosé wijn, Bubbels, and Port/Sherry/Vermouth
  - Exact sub-category & alcohol-free membership via Jumbo's category sub-tiles
  - Active single-bottle promos (price.promoPrice), multi-buy offers (1+1 gratis,
    2e halve prijs, volumeDiscounts), promo start/end dates, and any upcoming
    promos exposed by Jumbo's promotionTab / product promotions.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

from albertwine.stores.common import (
    amsterdam_today,
    atomic_write_json,
    connect_store_db,
    detect_alcohol_free,
    finish_sync_run,
    http_request,
    infer_wine_type,
    parse_dutch_day_month,
    parse_iso_date,
    parse_multibuy_mechanic,
    parse_volume_ml,
    save_store_snapshot,
    start_sync_run,
    strip_private_fields,
    summarize_records,
)

DEFAULT_STORES_DB = os.environ.get(
    "STORES_DB", str(Path(os.environ.get("ALBERTWINE_DATA", "data")) / ".cache" / "stores.sqlite")
)

JUMBO_GRAPHQL_URL = "https://www.jumbo.com/api/graphql"
JUMBO_WEB_BASE = "https://www.jumbo.com"

JUMBO_HEADERS = {
    "Content-Type": "application/json",
    "apollographql-client-name": "JUMBO_WEB-search",
    "apollographql-client-version": "master",
}

WINE_CATEGORIES: list[tuple[str, str, str]] = [
    ("sparkling", "Bubbels", "bier-en-wijn/bubbels/"),
    ("white", "Witte wijn", "bier-en-wijn/witte-wijn/"),
    ("red", "Rode wijn", "bier-en-wijn/rode-wijn/"),
    ("rose", "Rosé wijn", "bier-en-wijn/rose-wijn/"),
]

FORTIFIED_CATEGORY: tuple[str, str, str] = (
    "fortified",
    "Port, sherry en vermouth",
    "bier-en-wijn/port,-sherry-en-vermouth/",
)

# Sub-tiles worth querying (small SKU counts) for exact alcohol-free and style tagging
TAG_SUBTILES: list[tuple[str, str]] = [
    ("Alcoholvrij", "bier-en-wijn/witte-wijn/alcoholvrij/"),
    ("Alcoholvrij", "bier-en-wijn/rode-wijn/alcoholvrij/"),
    ("Alcoholvrij", "bier-en-wijn/rose-wijn/alcoholvrij/"),
    ("Alcoholvrij", "bier-en-wijn/bubbels/alcoholvrij/"),
    ("Champagne", "bier-en-wijn/bubbels/champagne/"),
    ("Cava", "bier-en-wijn/bubbels/cava/"),
    ("Prosecco", "bier-en-wijn/bubbels/prosecco/"),
    ("Hugo", "bier-en-wijn/bubbels/hugo/"),
    ("Rosé bubbels", "bier-en-wijn/bubbels/rose-bubbels/"),
    ("Port", "bier-en-wijn/port,-sherry-en-vermouth/port/"),
    ("Sherry", "bier-en-wijn/port,-sherry-en-vermouth/sherry/"),
    ("Vermouth", "bier-en-wijn/port,-sherry-en-vermouth/vermouth/"),
]

SEARCH_PRODUCTS_QUERY = """
query SearchProducts($input: ProductSearchInput!) {
  searchProducts(input: $input) {
    start
    count
    categoryId
    categoryTiles {
      count
      catId
      name
      friendlyUrl
    }
    products {
      id
      sku
      brand
      category: rootCategory
      subtitle: packSizeDisplay
      title
      image
      inAssortment
      assortmentEligibility {
        orderable
        orderabilityStatus
      }
      availability {
        availability
        isAvailable
        label
        reason
      }
      link
      retailSet
      sponsored
      price {
        price
        promoPrice
        pricePerUnit {
          price
          unit
        }
      }
      promotions {
        id
        group
        isKiesAndMix
        tags {
          text
          inverse
        }
        start {
          dayShort
          date
          monthShort
        }
        end {
          dayShort
          date
          monthShort
        }
        primaryBadges {
          alt
          image
        }
        volumeDiscounts {
          discount
          volume
        }
        durationTexts {
          shortTitle
        }
        maxPromotionQuantity
        url
      }
      characteristics {
        tags {
          name
          value
        }
      }
    }
  }
}
"""

SUBTILE_SKUS_QUERY = """
query SearchProducts($input: ProductSearchInput!) {
  searchProducts(input: $input) {
    count
    products {
      sku
      sponsored
    }
  }
}
"""

PROMOTION_TAB_QUERY = """
query promotionTab($id: String!) {
  promotionTab(id: $id) {
    id
    title
    runtimes {
      id
      title
      shortTitle
      sections {
        id
        title
        promotions {
          id
          title
          subtitle
          group
          active
          start { iso }
          end { iso }
          tags { text inverse }
        }
      }
    }
  }
}
"""

PRODUCT_DETAIL_QUERY = """
query productDetail($sku: String!) {
  product(sku: $sku) {
    sku
    ean
    alcoholByVolume
    origin
    categories {
      name
      path
    }
  }
}
"""


def jumbo_graphql(query: str, variables: dict[str, Any], operation_name: str) -> dict[str, Any]:
    body = json.dumps(
        {
            "operationName": operation_name,
            "query": query,
            "variables": variables,
        }
    ).encode("utf-8")
    raw = http_request(JUMBO_GRAPHQL_URL, data=body, headers=JUMBO_HEADERS)
    payload = json.loads(raw.decode("utf-8"))
    if payload.get("errors"):
        raise RuntimeError(f"Jumbo GraphQL errors ({operation_name}): {payload['errors'][:2]}")
    return payload["data"]


def crawl_category(
    friendly_url: str,
    *,
    query: str = SEARCH_PRODUCTS_QUERY,
    delay: float = 0.0,
    workers: int = 8,
) -> tuple[int, list[dict[str, Any]]]:
    """Paginate a Jumbo category concurrently using offSet steps of 24."""

    def _fetch_offset(off: int) -> dict[str, Any]:
        if off > 0 and delay > 0:
            time.sleep(delay)
        data = jumbo_graphql(
            query,
            {
                "input": {
                    "searchType": "category",
                    "searchTerms": "producten",
                    "friendlyUrl": friendly_url,
                    "offSet": off,
                }
            },
            "SearchProducts",
        )
        return data["searchProducts"]

    sp0 = _fetch_offset(0)
    reported_total = int(sp0.get("count") or 0)
    prods0 = sp0.get("products") or []
    pages: list[list[dict[str, Any]]] = [prods0]

    extra_offsets = list(range(24, reported_total, 24)) if prods0 and reported_total > 24 else []
    if extra_offsets:
        if workers <= 1 or len(extra_offsets) == 1:
            for off in extra_offsets:
                pages.append(_fetch_offset(off).get("products") or [])
        else:
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(workers, len(extra_offsets))) as ex:
                for sp in ex.map(_fetch_offset, extra_offsets):
                    pages.append(sp.get("products") or [])

    by_sku: dict[str, dict[str, Any]] = {}
    ordered_skus: list[str] = []
    seen_ordered: set[str] = set()
    for prods in pages:
        for p in prods:
            sku = str(p["sku"])
            # Prefer non-sponsored copy if a sponsored slot precedes an organic copy
            if sku not in by_sku or (by_sku[sku].get("sponsored") and not p.get("sponsored")):
                by_sku[sku] = p
                if sku not in seen_ordered:
                    seen_ordered.add(sku)
                    ordered_skus.append(sku)

    return reported_total, [by_sku[sku] for sku in ordered_skus]


def fetch_promotion_tab_runtimes() -> list[dict[str, Any]]:
    """Inspect Jumbo's actieprijs promotionTab runtimes (detects upcoming promo weeks when published)."""
    try:
        data = jumbo_graphql(PROMOTION_TAB_QUERY, {"id": "actieprijs"}, "promotionTab")
        tab = data.get("promotionTab") or {}
        runtimes = []
        for rt in tab.get("runtimes") or []:
            runtimes.append(
                {
                    "id": rt.get("id"),
                    "title": rt.get("title"),
                    "shortTitle": rt.get("shortTitle"),
                    "sections_count": len(rt.get("sections") or []),
                }
            )
        return runtimes
    except Exception:
        return []


def extract_promo_info(
    p: dict[str, Any],
    regular_price: float,
    today_nl: str,
) -> dict[str, Any]:
    """Classify Jumbo price.promoPrice and promotions[] into honest active/multibuy/upcoming fields."""
    price_block = p.get("price") or {}
    promo_cents = price_block.get("promoPrice")
    raw_promo_eur = round(int(promo_cents) / 100.0, 2) if promo_cents is not None else None
    has_direct_drop = raw_promo_eur is not None and raw_promo_eur < regular_price

    # Ignore delivery-fee promos (GeenBestelkosten / bezorgkorting) for bottle pricing
    promos = [
        pr
        for pr in (p.get("promotions") or [])
        if (pr.get("group") or "").lower() != "geenbestelkosten"
    ]

    active_direct: dict[str, Any] | None = None
    active_multibuy: dict[str, Any] | None = None
    upcoming_bonus: dict[str, Any] | None = None
    highlight_note: str | None = None

    for pr in promos:
        tags = [t.get("text", "").strip() for t in (pr.get("tags") or []) if t.get("text")]
        primary_tags = [t.get("text", "").strip() for t in (pr.get("tags") or []) if t.get("text") and not t.get("inverse")]
        label = ", ".join(tags) if tags else None
        primary_label = ", ".join(primary_tags) if primary_tags else label

        st = pr.get("start") or {}
        en = pr.get("end") or {}
        start_d = parse_iso_date(st.get("iso")) or parse_dutch_day_month(st.get("date"), st.get("monthShort"))
        end_d = parse_iso_date(en.get("iso")) or parse_dutch_day_month(en.get("date"), en.get("monthShort"))
        if start_d and end_d and start_d > end_d:
            # Annual/long-running promo where start month rolled into next year relative to end_d
            sy = int(start_d[:4]) - 1
            start_d = f"{sy:04d}{start_d[4:]}"
        period_desc = (pr.get("durationTexts") or {}).get("shortTitle") or (
            f"{start_d} t/m {end_d}" if (start_d and end_d) else None
        )

        is_future = bool(start_d and start_d > today_nl)
        is_expired = bool(end_d and end_d < today_nl)
        if is_expired:
            continue

        is_mb, min_qty, eff_unit = parse_multibuy_mechanic(
            primary_label,
            regular_price,
            pr.get("volumeDiscounts") or [],
        )

        if is_future:
            upcoming_bonus = {
                "price_eur": raw_promo_eur if has_direct_drop and not is_mb else None,
                "start_date": start_d,
                "end_date": end_d,
                "discount_desc": label,
                "is_multibuy": is_mb,
                "min_qualifying_qty": min_qty,
                "multibuy_effective_unit_eur": eff_unit,
                "promotion_id": pr.get("id"),
            }
            continue

        if is_mb:
            active_multibuy = {
                "desc": label,
                "min_qty": min_qty,
                "eff_unit": eff_unit,
                "start_date": start_d,
                "end_date": end_d,
                "period_desc": period_desc,
            }
        elif has_direct_drop:
            active_direct = {
                "price_eur": raw_promo_eur,
                "desc": label or f"voor €{raw_promo_eur:.2f}",
                "start_date": start_d,
                "end_date": end_d,
                "period_desc": period_desc,
            }
        else:
            # Folder highlight without a price drop on this SKU (e.g. "Vanaf 4,99 · OP=OP")
            highlight_note = label

    if active_direct:
        return {
            "price_eur": active_direct["price_eur"],
            "promo_price_eur": active_direct["price_eur"],
            "price_was_eur": regular_price,
            "is_offer": True,
            "is_multibuy": False,
            "min_qualifying_qty": 1,
            "multibuy_desc": None,
            "multibuy_effective_unit_eur": None,
            "discount_desc": active_direct["desc"],
            "bonus_start_date": active_direct["start_date"],
            "bonus_end_date": active_direct["end_date"],
            "bonus_period_desc": active_direct["period_desc"],
            "upcoming_bonus": upcoming_bonus,
        }

    if active_multibuy:
        # Keep 1-bottle shelf price honest; attach multi-buy separately.
        return {
            "price_eur": regular_price,
            "promo_price_eur": None,
            "price_was_eur": None,
            "is_offer": False,
            "is_multibuy": True,
            "min_qualifying_qty": active_multibuy["min_qty"],
            "multibuy_desc": active_multibuy["desc"],
            "multibuy_effective_unit_eur": active_multibuy["eff_unit"],
            "discount_desc": active_multibuy["desc"],
            "bonus_start_date": active_multibuy["start_date"],
            "bonus_end_date": active_multibuy["end_date"],
            "bonus_period_desc": active_multibuy["period_desc"],
            "upcoming_bonus": upcoming_bonus,
        }

    if has_direct_drop and not upcoming_bonus:
        return {
            "price_eur": raw_promo_eur,
            "promo_price_eur": raw_promo_eur,
            "price_was_eur": regular_price,
            "is_offer": True,
            "is_multibuy": False,
            "min_qualifying_qty": 1,
            "multibuy_desc": None,
            "multibuy_effective_unit_eur": None,
            "discount_desc": f"voor €{raw_promo_eur:.2f}",
            "bonus_start_date": None,
            "bonus_end_date": None,
            "bonus_period_desc": None,
            "upcoming_bonus": None,
        }

    return {
        "price_eur": regular_price,
        "promo_price_eur": None,
        "price_was_eur": None,
        "is_offer": False,
        "is_multibuy": False,
        "min_qualifying_qty": 1,
        "multibuy_desc": None,
        "multibuy_effective_unit_eur": None,
        "discount_desc": highlight_note,
        "bonus_start_date": None,
        "bonus_end_date": None,
        "bonus_period_desc": None,
        "upcoming_bonus": upcoming_bonus,
    }


def fetch_jumbo_wines(
    *,
    include_fortified: bool = True,
    enrich_details: bool = False,
    delay: float = 0.0,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    categories = list(WINE_CATEGORIES)
    if include_fortified:
        categories.append(FORTIFIED_CATEGORY)

    subtiles = [
        (tag_label, friendly_url)
        for tag_label, friendly_url in TAG_SUBTILES
        if include_fortified or "port,-sherry-en-vermouth" not in friendly_url
    ]

    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
        cat_futs = [ex.submit(crawl_category, url, delay=delay, workers=6) for _, _, url in categories]
        sub_futs = [ex.submit(crawl_category, url, query=SUBTILE_SKUS_QUERY, delay=delay, workers=4) for _, url in subtiles]
        rt_fut = ex.submit(fetch_promotion_tab_runtimes)
        cat_results = [f.result() for f in cat_futs]
        sub_results = [f.result() for f in sub_futs]
        runtimes = rt_fut.result()

    products_by_sku: dict[str, dict[str, Any]] = {}
    primary_cat_by_sku: dict[str, tuple[str, str]] = {}
    subcats_by_sku: dict[str, list[str]] = {}
    reported_by_cat: dict[str, int] = {}

    for (wtype_hint, cat_label, _url), (rep_count, prods) in zip(categories, cat_results):
        reported_by_cat[cat_label] = rep_count
        for p in prods:
            sku = str(p["sku"])
            if sku not in products_by_sku:
                products_by_sku[sku] = p
                primary_cat_by_sku[sku] = (wtype_hint, cat_label)
            subs = subcats_by_sku.setdefault(sku, [])
            if cat_label not in subs:
                subs.append(cat_label)

    # Tag exact sub-tile memberships (Alcoholvrij, Champagne, Cava, Prosecco, Port, Sherry, Vermouth)
    for (tag_label, _url), (_, tag_prods) in zip(subtiles, sub_results):
        for tp in tag_prods:
            sku = str(tp["sku"])
            if sku in products_by_sku:
                subs = subcats_by_sku.setdefault(sku, [])
                if tag_label not in subs:
                    subs.append(tag_label)

    # Optional per-SKU productDetail enrichment for EAN / ABV / origin
    details_by_sku: dict[str, dict[str, Any]] = {}
    if enrich_details:
        for sku in sorted(products_by_sku):
            try:
                d = jumbo_graphql(PRODUCT_DETAIL_QUERY, {"sku": sku}, "productDetail")
                if d.get("product"):
                    details_by_sku[sku] = d["product"]
            except Exception as e:
                print(f"  [warn] productDetail {sku}: {e}", file=sys.stderr, flush=True)
            if delay > 0:
                time.sleep(delay)

    today_nl = amsterdam_today()
    records: list[dict[str, Any]] = []

    for sku in sorted(products_by_sku):
        p = products_by_sku[sku]
        title = (p.get("title") or "").strip()
        if not title:
            continue
        # Skip non-beverage wine accessories (e.g. paper wine gift bags "Wijntas")
        if title.lower().strip() in ("wijntas", "wijntassen") or title.lower().startswith("wijntas "):
            continue
        price_block = p.get("price") or {}
        if price_block.get("price") is None:
            continue
        regular_price = round(int(price_block["price"]) / 100.0, 2)
        if regular_price <= 0:
            continue

        wtype_hint, cat_label = primary_cat_by_sku[sku]
        subs = subcats_by_sku.get(sku, [cat_label])
        category = f"Bier en wijn / {cat_label}"
        brand = (p.get("brand") or "").strip() or None
        size = (p.get("subtitle") or "").strip() or None

        vol_ml, is_multipack = parse_volume_ml(size, title)
        if p.get("retailSet"):
            is_multipack = True

        promo_info = extract_promo_info(p, regular_price, today_nl)
        price_eur = promo_info["price_eur"]
        is_standard_75cl = bool(vol_ml is not None and 700 <= vol_ml <= 760 and not is_multipack)
        price_per_75cl = round(price_eur * 750.0 / vol_ml, 2) if vol_ml else None

        is_af = detect_alcohol_free(title, subs)
        if p.get("retailSet") and vol_ml is None:
            wtype = "other"
        elif wtype_hint in ("red", "white", "rose", "sparkling", "fortified"):
            wtype = wtype_hint
        else:
            wtype = infer_wine_type(category, subs, title)

        avail_block = p.get("availability") or {}
        avail_code = avail_block.get("availability") or ("AVAILABLE" if avail_block.get("isAvailable", True) else "UNAVAILABLE")
        in_stock = bool(avail_block.get("isAvailable", avail_code == "AVAILABLE"))

        link = p.get("link") or ""
        product_url = (JUMBO_WEB_BASE + link) if link.startswith("/") else (link or None)

        det = details_by_sku.get(sku) or {}

        records.append(
            {
                "store": "jumbo",
                "sku": sku,
                "title": title,
                "brand": brand,
                "category": category,
                "subcategories": subs,
                "wine_type": wtype,
                "is_alcohol_free": is_af,
                "is_multipack": is_multipack,
                "size": size,
                "volume_ml": vol_ml,
                "is_standard_75cl": is_standard_75cl,
                "in_stock": in_stock,
                "availability": avail_code,
                "price_eur": price_eur,
                "regular_price_eur": regular_price,
                "promo_price_eur": promo_info["promo_price_eur"],
                "price_was_eur": promo_info["price_was_eur"],
                "price_per_75cl_eur": price_per_75cl,
                "is_offer": promo_info["is_offer"],
                "is_multibuy": promo_info["is_multibuy"],
                "min_qualifying_qty": promo_info["min_qualifying_qty"],
                "multibuy_desc": promo_info["multibuy_desc"],
                "multibuy_effective_unit_eur": promo_info["multibuy_effective_unit_eur"],
                "discount_desc": promo_info["discount_desc"],
                "bonus_start_date": promo_info["bonus_start_date"],
                "bonus_end_date": promo_info["bonus_end_date"],
                "bonus_period_desc": promo_info["bonus_period_desc"],
                "upcoming_bonus": promo_info["upcoming_bonus"],
                "ean": det.get("ean"),
                "abv": det.get("alcoholByVolume"),
                "origin": det.get("origin"),
                "image_url": p.get("image"),
                "product_url": product_url,
                "_raw": p,
            }
        )

    meta = {
        "include_fortified": include_fortified,
        "enrich_details": enrich_details,
        "reported_by_category": reported_by_cat,
        "promotion_tab_runtimes": runtimes,
    }
    return records, meta


def main() -> None:
    p = argparse.ArgumentParser(description="Sync Jumbo Dutch wine catalogue & promos")
    p.add_argument("--db", default=DEFAULT_STORES_DB, help="SQLite DB path (empty to skip DB write)")
    p.add_argument("--json-out", help="Optional path to write clean normalized JSON")
    p.add_argument(
        "--no-fortified",
        action="store_true",
        help="Skip Port, sherry en vermouth category",
    )
    p.add_argument(
        "--enrich-details",
        action="store_true",
        help="Fetch productDetail per SKU for EAN, ABV, and origin (slower)",
    )
    p.add_argument("--delay", type=float, default=0.05, help="Delay between GraphQL requests in seconds")
    args = p.parse_args()

    conn = connect_store_db(args.db) if args.db else None
    run_id = start_sync_run(conn, "jumbo") if conn else None
    try:
        records, meta = fetch_jumbo_wines(
            include_fortified=not args.no_fortified,
            enrich_details=args.enrich_details,
            delay=args.delay,
        )
        obs_added = 0
        if conn and run_id is not None:
            obs_added = save_store_snapshot(conn, run_id=run_id, store="jumbo", records=records)
            finish_sync_run(conn, run_id, "ok", len(records), obs_added, meta=meta)

        summary = summarize_records("jumbo", records)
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
