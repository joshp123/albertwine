#!/usr/bin/env python3
"""DirckIII (dirckiii.nl) wine catalogue & promo collector.

Queries DirckIII's public Magento 2 GraphQL endpoint across:
  - Category 3: Wijn (rood, wit, rosé, port, sherry, alcoholvrij, etc.)
  - Category 5: Bubbels (champagne, prosecco, cava, bubbels overig)
  - Category 43: Vermouth (under Sterke drank -> Soort)

Prices include BTW (21% Dutch retail). Handles single-bottle special prices
and Magento price_tiers multibuy pricing.
"""

from __future__ import annotations

import argparse
import html as html_mod
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

from albertwine.stores.common import (
    atomic_write_json,
    connect_store_db,
    detect_alcohol_free,
    finish_sync_run,
    http_request,
    infer_wine_type,
    parse_iso_date,
    parse_volume_ml,
    save_store_snapshot,
    start_sync_run,
    strip_private_fields,
    summarize_records,
)

DEFAULT_STORES_DB = os.environ.get(
    "STORES_DB", str(Path(os.environ.get("ALBERTWINE_DATA", "data")) / ".cache" / "stores.sqlite")
)

DIRCKIII_BASE = "https://www.dirckiii.nl"
DIRCKIII_GRAPHQL = f"{DIRCKIII_BASE}/graphql"

# Category IDs: 3 = Wijn, 5 = Bubbels, 43 = Vermouth
WINE_CATEGORY_IDS = ("3", "5", "43")

# Generic navigation/promo category names to exclude from wine subcategories
IGNORED_CAT_NAMES = {
    "soort",
    "smaak",
    "land",
    "druif",
    "prijs",
    "merk",
    "aanbiedingen (slider op home)",
    "top aanbieding (home block)",
    "uitgelichte acties (onder slider)",
    "extra webshop acties!",
    "bestsellers",
    "nieuw",
    "sterke drank",
    "kado",
}

PRODUCTS_QUERY = """
query DirckIIIProducts($catId: String!, $page: Int!, $pageSize: Int!) {
  products(filter: {category_id: {eq: $catId}}, pageSize: $pageSize, currentPage: $page) {
    total_count
    page_info {
      current_page
      page_size
      total_pages
    }
    items {
      id
      sku
      name
      url_key
      stock_status
      special_price
      special_from_date
      special_to_date
      price_tiers {
        quantity
        discount {
          amount_off
          percent_off
        }
        final_price {
          value
        }
      }
      price_range {
        minimum_price {
          regular_price {
            value
            currency
          }
          final_price {
            value
            currency
          }
          discount {
            amount_off
            percent_off
          }
        }
      }
      small_image {
        url
      }
      categories {
        id
        name
        url_key
      }
    }
  }
}
"""


def dirckiii_graphql(query: str, variables: dict[str, Any]) -> dict[str, Any]:
    raw = http_request(
        DIRCKIII_GRAPHQL,
        data=json.dumps({"query": query, "variables": variables}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    payload = json.loads(raw.decode("utf-8"))
    if payload.get("errors"):
        raise RuntimeError(f"DirckIII GraphQL errors: {payload['errors'][:2]}")
    return payload["data"]


def extract_size_from_title(title: str) -> str | None:
    m = re.search(
        r"(\d+\s*x\s*[0-9]+(?:[.,][0-9]+)?\s*(?:ml|cl|l|liter)|[0-9]+(?:[.,][0-9]+)?\s*(?:ml|cl|l|liter))\b",
        title,
        re.I,
    )
    return m.group(1).strip() if m else None


def map_dirckiii_wine_type(cats: list[str], title: str) -> str:
    joined = " ".join(c.lower() for c in cats)
    if any(k in joined for k in ("port", "sherry", "vermouth")):
        return "fortified"
    if any(k in joined for k in ("bubbels", "champagne", "prosecco", "cava", "mousserend")):
        return "sparkling"
    if "rosé" in joined or "rose" in joined:
        return "rose"
    if "wit" in joined:
        return "white"
    if "rood" in joined:
        return "red"
    return infer_wine_type("Wijn", cats, title)


def fetch_dirckiii_wines(include_fortified: bool = True) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    cat_ids = WINE_CATEGORY_IDS if include_fortified else ("3", "5")
    items_by_sku: dict[str, dict[str, Any]] = {}
    cat_counts: dict[str, int] = {}

    for cat_id in cat_ids:
        page = 1
        page_size = 100
        while True:
            data = dirckiii_graphql(
                PRODUCTS_QUERY,
                {"catId": cat_id, "page": page, "pageSize": page_size},
            )
            block = data.get("products") or {}
            if page == 1:
                cat_counts[cat_id] = int(block.get("total_count") or 0)
            items = block.get("items") or []
            for it in items:
                sku = str(it.get("sku") or it.get("id") or "").strip()
                if not sku:
                    continue
                if sku not in items_by_sku:
                    items_by_sku[sku] = it
            page_info = block.get("page_info") or {}
            total_pages = int(page_info.get("total_pages") or 1)
            if page >= total_pages or not items:
                break
            page += 1

    records: list[dict[str, Any]] = []
    for sku in sorted(items_by_sku):
        it = items_by_sku[sku]
        title = re.sub(r"\s+", " ", html_mod.unescape(it.get("name") or "")).strip()
        if not title:
            continue

        # Exclude obvious non-wine giftware/accessories if any sneak into Wijn/Bubbels
        low_title = title.lower()
        if any(k in low_title for k in ("cadeaukaart", "kadokaart", "kadotas", "wijnglas", "champagneglas")):
            continue

        min_price = ((it.get("price_range") or {}).get("minimum_price") or {})
        reg_val = float((min_price.get("regular_price") or {}).get("value") or 0)
        fin_val = float((min_price.get("final_price") or {}).get("value") or 0)
        if reg_val <= 0 and fin_val <= 0:
            continue
        regular_price = round(reg_val if reg_val > 0 else fin_val, 2)
        final_price = round(fin_val if fin_val > 0 else regular_price, 2)

        disc = min_price.get("discount") or {}
        amount_off = float(disc.get("amount_off") or 0)
        percent_off = float(disc.get("percent_off") or 0)
        is_offer = final_price < regular_price and amount_off > 0

        promo_price_eur = final_price if is_offer else None
        price_was_eur = regular_price if is_offer else None
        bonus_start = parse_iso_date(it.get("special_from_date")) if is_offer else None
        bonus_end = parse_iso_date(it.get("special_to_date")) if is_offer else None
        bonus_period_desc = (
            f"{bonus_start} t/m {bonus_end}"
            if (bonus_start and bonus_end)
            else (f"vanaf {bonus_start}" if bonus_start else None)
        )
        discount_desc = None
        if is_offer:
            if percent_off > 0:
                discount_desc = f"-{round(percent_off)}% (€{amount_off:.2f} korting)"
            else:
                discount_desc = f"€{amount_off:.2f} korting"

        # Check Magento tier pricing for multibuy deals
        tiers = [
            t for t in (it.get("price_tiers") or [])
            if isinstance(t, dict) and (t.get("quantity") or 0) > 1
            and ((t.get("final_price") or {}).get("value") or 0) > 0
        ]
        is_multibuy = False
        min_qty = 1
        multibuy_desc = None
        multibuy_eff = None
        if tiers:
            tiers.sort(key=lambda t: int(t["quantity"]))
            t0 = tiers[0]
            q0 = int(t0["quantity"])
            p0 = round(float(t0["final_price"]["value"]), 2)
            if p0 < final_price:
                is_multibuy = True
                min_qty = q0
                multibuy_eff = p0
                multibuy_desc = f"Vanaf {q0} stuks €{p0:.2f} per fles"
                if not discount_desc:
                    discount_desc = multibuy_desc

        raw_cats = it.get("categories") or []
        subcats: list[str] = []
        for c in raw_cats:
            cname = html_mod.unescape((c.get("name") or "").strip())
            if not cname or cname.lower() in IGNORED_CAT_NAMES:
                continue
            if cname not in subcats:
                subcats.append(cname)

        # Keep Wijn/Bubbels primary category label clean
        primary_subs = [s for s in subcats if s.lower() not in ("wijn", "bubbels")]
        top_cat = "Bubbels" if "Bubbels" in subcats and "Wijn" not in subcats else "Wijn"
        category = f"{top_cat} / {primary_subs[0]}" if primary_subs else top_cat

        size = extract_size_from_title(title)
        vol_ml, is_multipack = parse_volume_ml(size, title)
        if vol_ml is None and not is_multipack and not re.search(r"\b(mini|piccolo|magnum|jeroboam|box|bib|tap|pak)\b", title, re.I):
            vol_ml = 750
            size = "75 cl"
        is_standard_75cl = bool(vol_ml is not None and 700 <= vol_ml <= 760 and not is_multipack)
        price_per_75cl = round(final_price * 750.0 / vol_ml, 2) if vol_ml else None
        is_af = detect_alcohol_free(title, subcats)
        wtype = map_dirckiii_wine_type(subcats, title)

        stock_status = (it.get("stock_status") or "IN_STOCK").upper()
        in_stock = stock_status == "IN_STOCK"
        url_key = (it.get("url_key") or "").strip()
        product_url = f"{DIRCKIII_BASE}/{url_key}" if url_key else None
        img_url = (it.get("small_image") or {}).get("url") or None

        records.append(
            {
                "store": "dirckiii",
                "sku": sku,
                "title": title,
                "brand": None,
                "category": category,
                "subcategories": subcats,
                "wine_type": wtype,
                "is_alcohol_free": is_af,
                "is_multipack": is_multipack,
                "size": size,
                "volume_ml": vol_ml,
                "is_standard_75cl": is_standard_75cl,
                "in_stock": in_stock,
                "availability": stock_status,
                "price_eur": final_price,
                "regular_price_eur": regular_price,
                "promo_price_eur": promo_price_eur,
                "price_was_eur": price_was_eur,
                "price_per_75cl_eur": price_per_75cl,
                "is_offer": is_offer,
                "is_multibuy": is_multibuy,
                "min_qualifying_qty": min_qty,
                "multibuy_desc": multibuy_desc,
                "multibuy_effective_unit_eur": multibuy_eff,
                "discount_desc": discount_desc,
                "bonus_start_date": bonus_start,
                "bonus_end_date": bonus_end,
                "bonus_period_desc": bonus_period_desc,
                "upcoming_bonus": None,
                "ean": None,
                "abv": None,
                "origin": None,
                "image_url": img_url,
                "product_url": product_url,
                "_raw": it,
            }
        )

    meta = {
        "endpoint": DIRCKIII_GRAPHQL,
        "category_counts": cat_counts,
        "include_fortified": include_fortified,
    }
    return records, meta


def main() -> None:
    p = argparse.ArgumentParser(description="Sync DirckIII Dutch wine catalogue & promos")
    p.add_argument("--db", default=DEFAULT_STORES_DB, help="SQLite DB path (empty to skip DB write)")
    p.add_argument("--json-out", help="Optional path to write clean normalized JSON")
    p.add_argument("--no-fortified", action="store_true", help="Skip Vermouth category")
    args = p.parse_args()

    conn = connect_store_db(args.db) if args.db else None
    run_id = start_sync_run(conn, "dirckiii") if conn else None
    try:
        records, meta = fetch_dirckiii_wines(include_fortified=not args.no_fortified)
        obs_added = 0
        if conn and run_id is not None:
            obs_added = save_store_snapshot(conn, run_id=run_id, store="dirckiii", records=records)
            finish_sync_run(conn, run_id, "ok", len(records), obs_added, meta=meta)

        summary = summarize_records("dirckiii", records)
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
