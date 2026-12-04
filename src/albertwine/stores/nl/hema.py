"""Read HEMA's public Dutch wine catalogue from its paginated Salesforce storefront."""

from __future__ import annotations

import json
import re
from html import unescape
from urllib.parse import urljoin

from albertwine.stores.common import (
    detect_alcohol_free,
    http_request,
    infer_wine_type,
    parse_multibuy_mechanic,
    parse_volume_ml,
)

CATEGORY = "https://www.hema.nl/eten-drinken/wijn"
SIZE_SUFFIX = re.compile(r"\s+(?:-\s*)?(\d+(?:[.,]\d+)?\s*(?:ml|cl|l))\s*$", re.I)


def _attribute(text: str, name: str) -> str:
    match = re.search(rf'\b{name}="([^"]*)"', text)
    if not match:
        raise ValueError(f"Missing HEMA catalogue attribute: {name}")
    return unescape(match[1])


def _listing(tile: str) -> dict:
    item = json.loads(_attribute(tile, "data-gtmproduct"))
    thumb = json.loads(_attribute(tile, "data-thumb"))
    if item["id"] != thumb["pid"]:
        raise ValueError(f"Mismatched HEMA product link for {item['id']}")
    path = thumb["href"]
    category = path.split("/")[-2].replace("-", " ")
    categories = [category, item["productTypename"], item["subproductTypename"]]
    title = item["name"].strip()
    volume, pack = parse_volume_ml(None, title)
    size = SIZE_SUFFIX.search(title)
    if size and not pack:
        title = title[:size.start()].rstrip()
    price = float(item["price"])
    if price <= 0:
        raise ValueError(f"Invalid price for HEMA {item['id']}")
    regular = price
    if "discount-info" in tile or 'class="price discounted' in tile:
        was = re.search(
            r'<span class="price-info discount-info">\s*<span>(\d+)</span>\.\s*'
            r'<sup[^>]*>(\d{2}|&ndash;)</sup>',
            tile,
        )
        if not was:
            raise ValueError(f"Missing regular price for HEMA {item['id']}")
        regular = float(was[1]) + (int(was[2]) / 100 if was[2].isdigit() else 0)

    # Keep unit prices separate from both promotional quantities and online order multiples.
    label = item["promoLabel"]
    desc = None if label in ("empty", "laag geprijsd", "") else label.replace(" | ", ", ")
    multi, qty, effective = parse_multibuy_mechanic(desc, price)
    eligibility = None
    if "alleen online" in label.lower():
        eligibility = "ONLINE_ONLY"
    elif "hema pas" in label.lower():
        eligibility = "CARD_ONLY"
    online_qty = int(_attribute(tile, "data-minquantity"))
    return {
        "sku": item["id"],
        "title": title,
        "brand": "HEMA" if title.lower().startswith("huiswijn ") else None,
        "category": " / ".join(dict.fromkeys(categories)),
        "wine_type": infer_wine_type(category, categories, title),
        "is_alcohol_free": detect_alcohol_free(title, categories),
        "volume_ml": volume,
        "size": size[1] if size and not pack else None,
        "is_multipack": pack,
        "in_stock": item["stockStatus"] == "IN_STOCK",
        "price_eur": price,
        "regular_price_eur": regular,
        "is_offer": price < regular or multi,
        "discount_desc": desc,
        "promo_eligibility": eligibility,
        "is_multibuy": multi,
        "min_qualifying_qty": qty,
        "multibuy_desc": desc if multi else None,
        "multibuy_effective_unit_eur": effective,
        "online_min_order_qty": online_qty if online_qty > 1 else None,
        "product_url": urljoin(CATEGORY, path),
        "image_url": thumb["src"],
    }


def fetch_hema_wines() -> list[dict]:
    records = {}
    total = None
    url = CATEGORY
    while True:
        page = http_request(url).decode("utf-8")
        count = int(json.loads(_attribute(page, "data-gtmdata"))["searchResultsProduct"])
        if total is not None and count != total:
            raise ValueError("HEMA catalogue count changed during pagination")
        total = count
        tiles = re.split(r'(?=\bdata-gtmproduct=")', page)[1:]
        for tile in tiles:
            row = _listing(tile)
            if row["sku"] in records:
                raise ValueError(f"Repeated HEMA SKU {row['sku']} during pagination")
            records[row["sku"]] = row
        if not tiles or len(records) > total:
            raise ValueError(f"Incomplete HEMA catalogue: {len(records)} unique products, expected {total}")
        next_page = re.search(r'<link rel="next" href="([^"]+)"', page)
        if len(records) == total:
            if next_page:
                raise ValueError("HEMA pagination exceeds the advertised catalogue count")
            break
        if not next_page:
            raise ValueError(f"Truncated HEMA catalogue: {len(records)} of {total} products")
        url = urljoin(CATEGORY, unescape(next_page[1]))
    if not any(row["in_stock"] for row in records.values()):
        raise ValueError("HEMA returned no in-stock wines")
    return list(records.values())
