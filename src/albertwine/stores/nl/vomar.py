"""Vomar Voordeelmarkt (vomar.nl) wine catalogue collector.

Fetches Vomar's category page /producten/bier-wijn-sterke-drank/wijnen-port-sherry-s
and parses the embedded Nuxt 3 `__NUXT_DATA__` payload, which contains the full
wine, port, sherry, and vermouth assortment in one request.
Filters out non-wine ready-to-drink spirit mixes/cocktails (sub-group 12 hard seltzers,
plus Aperol, Limoncello, premixed cocktails, etc.).

Prices include BTW (21% Dutch retail).
"""

from __future__ import annotations

import json
import re
import unicodedata
from typing import Any

from albertwine.stores.common import (
    detect_alcohol_free,
    http_request,
    infer_wine_type,
    parse_volume_ml,
)


VOMAR_BASE = "https://www.vomar.nl"
VOMAR_WIJN_URL = f"{VOMAR_BASE}/producten/bier-wijn-sterke-drank/wijnen-port-sherry-s"
VOMAR_IMG_BASE = "https://d3vricquk1sjgf.cloudfront.net"

# Vomar webshop sub-group IDs inside mainGroupWebShopNumber=152 (Wijnen, port & sherry's)
SUBGROUP_WINE_TYPE: dict[int, str] = {
    13: "sparkling",
    14: "fortified",  # Port
    15: "red",
    16: "rose",
    17: "fortified",  # Sherry
    18: "white",
}
NON_WINE_SUBGROUPS = {12}  # Hard seltzers & canned premixes

# Non-wine spirit premixes/liqueurs/hard seltzers Vomar groups into the same aisle
NON_WINE_PATTERNS = (
    r"\bbacardi\b",
    r"\bjack daniel",
    r"\bgordon'?s\b",
    r"\bsmirnoff\b",
    r"\bmalibu\b",
    r"\bflugel\b",
    r"\bflügel\b",
    r"\bbreezer\b",
    r"\bstelz\b",
    r"\bsonnema\b",
    r"\bberenburg\b",
    r"\baperol\b",
    r"\bcampari\b",
    r"\blimoncello",
    r"\bamaretto\b",
    r"\bwhiskey cocktail\b",
    r"\bwhisky\b",
    r"\bgin\b",
    r"\bvodka\b",
    r"\brum\b",
    r"\bsir james\b",
    r"\bcocktail\b",
    r"\bpornstar\b",
    r"\bmojito\b",
    r"\bpiña colada\b",
    r"\bpina colada\b",
    r"\bpasoa\b",
    r"\bpassoa\b",
    r"\bsafari\b",
    r"\bpisang\b",
    r"\bstrohrum\b",
    r"\bhard seltzer\b",
    r"\bcrodino\b",
    r"\badvocaat\b",
    r"\bde kuyper\b",
    r"\bsex on the beach\b",
    r"\bpassionfruit martini\b",
)


def is_non_wine_item(title: str) -> bool:
    low = title.lower()
    return any(re.search(pat, low) for pat in NON_WINE_PATTERNS)


def _slugify(title: str) -> str:
    ascii_text = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode("ascii").lower()
    return re.sub(r"[^a-z0-9]+", "-", ascii_text).strip("-")


def _extract_nuxt_products(page_html: str) -> list[dict[str, Any]]:
    m = re.search(r'<script[^>]*id="__NUXT_DATA__"[^>]*>(.*?)</script>', page_html, re.S)
    if not m:
        return []
    arr = json.loads(m.group(1))
    if not isinstance(arr, list):
        return []

    def deref(idx: Any, depth: int = 0) -> Any:
        if depth > 6 or not isinstance(idx, int) or idx < 0 or idx >= len(arr):
            return idx
        v = arr[idx]
        if isinstance(v, list):
            if len(v) == 2 and v[0] in ("ShallowReactive", "Reactive", "Ref", "EmptyRef", "Set"):
                return deref(v[1], depth + 1)
            return [deref(x, depth + 1) if isinstance(x, int) else x for x in v]
        if isinstance(v, dict):
            return {k: deref(val, depth + 1) if isinstance(val, int) else val for k, val in v.items()}
        return v

    return [
        deref(i)
        for i, v in enumerate(arr)
        if isinstance(v, dict) and "articleNumber" in v and "description" in v and "price" in v
    ]


def parse_vomar_html(page_html: str) -> list[dict[str, Any]]:
    records_by_sku: dict[str, dict[str, Any]] = {}

    for prod in _extract_nuxt_products(page_html):
        art = prod.get("articleNumber")
        title = str(prod.get("description") or "").strip()
        if not art or not title:
            continue
        sub = prod.get("subGroupWebShopNumber")
        if sub in NON_WINE_SUBGROUPS or is_non_wine_item(title):
            continue

        try:
            price_eur = round(float(prod.get("price") or 0), 2)
        except (TypeError, ValueError):
            continue
        if price_eur <= 0:
            continue

        sku = str(art)
        contents = str(prod.get("contents") or "").strip()
        unit = str(prod.get("unit") or "").strip()
        size = f"{contents} {unit}".strip() or None

        image_url: str | None = None
        images = prod.get("images")
        if isinstance(images, list) and images:
            first_img = images[0]
            if isinstance(first_img, dict) and first_img.get("fileName"):
                image_url = f"{VOMAR_IMG_BASE}/{str(first_img['fileName']).lstrip('/')}"

        labels = [str(x).strip() for x in (prod.get("labels") or []) if str(x).strip()]
        brand = str(prod.get("brand") or "").strip() or None
        vol_ml, is_multipack = parse_volume_ml(size, title)
        is_af = detect_alcohol_free(title, labels)
        wtype = SUBGROUP_WINE_TYPE.get(sub) if isinstance(sub, int) else None
        if not wtype:
            wtype = infer_wine_type("Wijn", labels, title)

        slug = _slugify(title)
        product_url = f"{VOMAR_WIJN_URL}/{slug}/{sku}" if slug else f"{VOMAR_WIJN_URL}/{sku}"

        records_by_sku[sku] = {
            "store": "vomar",
            "sku": sku,
            "title": title,
            "brand": brand,
            "category": "Wijnen, port & sherry's",
            "wine_type": wtype,
            "is_alcohol_free": is_af,
            "is_multipack": is_multipack,
            "size": size,
            "volume_ml": vol_ml,
            "in_stock": True,
            "price_eur": price_eur,
            "regular_price_eur": price_eur,
            "is_offer": False,
            "is_multibuy": False,
            "min_qualifying_qty": 1,
            "image_url": image_url,
            "product_url": product_url,
        }

    return [records_by_sku[k] for k in sorted(records_by_sku)]


def fetch_vomar_wines() -> list[dict[str, Any]]:
    page_html = http_request(VOMAR_WIJN_URL).decode("utf-8", errors="replace")
    return parse_vomar_html(page_html)
