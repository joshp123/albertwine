#!/usr/bin/env python3
"""Collect Hoogvliet's public wine category from its server-rendered pages."""

import argparse
import concurrent.futures
import json
import re
from pathlib import Path

from albertwine.stores.common import (USER_AGENT, atomic_write_json, detect_alcohol_free,
                    http_request, infer_wine_type, parse_multibuy_mechanic, parse_volume_ml,
                    summarize_records)

BASE = "https://hoogvliet.nl"
CATEGORY = "/bier-wijn-sterke-drank/wijn"


def fetch_page(page):
    url = BASE + CATEGORY + (f"/q/page/{page}" if page > 1 else "")
    html = http_request(url, headers={"User-Agent": USER_AGENT}, timeout=30).decode("utf-8")
    match = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', html)
    if not match:
        raise ValueError(f"Missing product data on page {page}")
    data = json.loads(json.loads(match.group(1))["props"]["pageProps"]["fallbackData"])
    if data["page"] != page:
        raise ValueError(f"Requested page {page}, got {data['page']}")
    return data


def normalize(item):
    title = item["display_name"]
    cats = [c["name"] for c in item["categories"] if c.get("url_path", "").startswith(CATEGORY.lstrip("/"))]
    sub = item.get("sub_title_attributes") or {}
    size = f"{sub.get('volume', '')} {sub.get('unit', '')}".strip()
    size = size.replace("milliliter", "ml").replace("Milliliter", "ml").replace("liter", "l").replace("Liter", "l")
    volume, multipack = parse_volume_ml(size, title)
    metadata = json.loads(item.get("metadata") or "{}")
    multipack = multipack or str(metadata.get("verpakking", "")).lower() == "doos"
    prices = item["price_range"]["minimum_price"]
    regular = prices["regular_price"]["value"]
    price = prices["final_price"]["value"]
    desc = item.get("discount_label") or item.get("discount_label_top") or item.get("discount_label_bottom")
    multi, qty, effective = parse_multibuy_mechanic(desc, regular)
    info = {x.get("title"): x.get("content") for x in item.get("product_information", [])}
    return {"store": "hoogvliet", "sku": item["sku"], "title": title,
            "brand": (item.get("brand") or {}).get("value"), "category": "Wijn",
            "subcategories": cats, "wine_type": infer_wine_type("Wijn", cats, title),
            "is_alcohol_free": detect_alcohol_free(title, cats), "is_multipack": multipack,
            "size": size or None, "volume_ml": volume,
            "is_standard_75cl": bool(volume and 700 <= volume <= 760 and not multipack),
            "in_stock": item.get("stock_status") == "IN_STOCK", "availability": item.get("stock_status"),
            "price_eur": price, "regular_price_eur": regular,
            "promo_price_eur": price if price < regular else None,
            "price_was_eur": regular if price < regular else None,
            "price_per_75cl_eur": round(price * 750 / volume, 2) if volume else None,
            "is_offer": price < regular, "is_multibuy": multi, "min_qualifying_qty": qty,
            "multibuy_desc": desc if multi else None, "multibuy_effective_unit_eur": effective,
            "discount_desc": desc, "bonus_start_date": None, "bonus_end_date": None,
            "bonus_period_desc": None, "upcoming_bonus": None, "ean": item.get("gtin13"),
            "abv": info.get("supplier_alcoholvolumegehalte"), "origin": None,
            "image_url": (item.get("small_image") or {}).get("url"),
            "product_url": BASE + item["product_link"]}


def fetch_hoogvliet_wines() -> list[dict]:
    first = fetch_page(1)
    items = list(first["items"])
    total_pages = int(first["totalPages"])
    if total_pages > 1:
        pages = list(range(2, total_pages + 1))
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(pages))) as pool:
            for data in pool.map(fetch_page, pages):
                if data["total_count"] != first["total_count"]:
                    raise ValueError("Catalogue count changed during fetch")
                items.extend(data["items"])
    records = [normalize(item) for item in items]
    if len(records) != first["total_count"] or len({r["sku"] for r in records}) != len(records):
        raise ValueError("Incomplete or duplicate catalogue; refusing to write")
    return records


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json-out", required=True)
    args = parser.parse_args()
    records = fetch_hoogvliet_wines()
    summary = summarize_records("hoogvliet", records)
    summary["source_url"] = BASE + CATEGORY
    atomic_write_json(Path(args.json_out), {"summary": summary, "wines": records})
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
