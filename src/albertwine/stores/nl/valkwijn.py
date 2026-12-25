"""Valk Wijn (valkwijn.nl) public wine catalogue & promo collector.

Dynamically extracts BigCommerce's public Storefront GraphQL JWT from
valkwijn.nl's wine catalogue page, then pages through `searchProducts` in five
price bands via `/graphql` to pull all active wines across:
  - Rood, Wit, Rosé, Mousserend (Champagne/Cava/Prosecco/Pet Nat),
    Dessertwijn, Alcoholvrij, Bijzondere formaten, and Wijnpakketten
  - Port en Sherry

VAT (BTW) & pricing notes:
  - Valk Wijn is a Dutch consumer webshop; `prices(includeTax: true)` returns
    incl-BTW EUR prices (21% alcoholic, 9% alcohol-free, verified against
    `prices(includeTax: false)`).
  - Single-bottle prices are per bottle (`minPurchaseQuantity` is 1/null).
    Multi-bottle packs (e.g. `6 x 0,75L` or `__Unit == "Pakket"`) are flagged
    with `is_multipack = true` and `is_standard_75cl = false`.
  - Volume/staffel discounts from BigCommerce `bulkPricing` are captured in
    `is_multibuy`, `min_qualifying_qty`, `multibuy_desc`, and
    `multibuy_effective_unit_eur`.
"""

from __future__ import annotations

import concurrent.futures
import json
import re
from typing import Any

from albertwine.stores.common import (  # noqa: E402
    detect_alcohol_free,
    http_request,
    infer_wine_type,
    parse_volume_ml,
)


VALKWIJN_BASE = "https://www.valkwijn.nl"
VALKWIJN_WIJNEN_URL = f"{VALKWIJN_BASE}/wijnen/"
VALKWIJN_GRAPHQL_URL = f"{VALKWIJN_BASE}/graphql"

# BigCommerce category IDs on valkwijn.nl
CAT_WIJNEN = 1176
CAT_ROOD = 1177
CAT_WIT = 1178
CAT_ROSE = 1179
CAT_MOUSSEREND = 1180
CAT_DESSERT = 1181
CAT_PORT_SHERRY = 1182
CAT_ALCOHOLVRIJ = 1183

WINE_CAT_IDS = {
    CAT_WIJNEN,
    CAT_ROOD,
    CAT_WIT,
    CAT_ROSE,
    CAT_MOUSSEREND,
    CAT_DESSERT,
    CAT_PORT_SHERRY,
    CAT_ALCOHOLVRIJ,
}

# Explicit non-wine categories to exclude even if cross-listed in gift/pack categories
NON_WINE_CAT_IDS = {
    1405,  # Gedistilleerd
    1357,  # Wijnaccessoires
    1358,  # Glaswerk
    1420,  # Coravin
    1663,  # Bieren
    2301,  # Valk Cadeaucard
}

NON_WINE_SOORT = {
    "olijfolie",
    "extra vergine",
    "premium olijfolie van gastronomisch niveau",
    "grappa",
    "sap",
    "cocktail",
    "bier",
    "likeur",
    "gin",
    "rum",
    "vodka",
    "whisky",
    "whiskey",
    "cognac",
}

NON_WINE_TITLE_RE = re.compile(
    r"\b(wijnglas|wijnglazen|glazenset|kelnersmes|kurkentrekker|coravin|cadeaucard|"
    r"kadobon|cadeaubon|olijfolie|snoepgoedpakket|scent pakket|slaappakket|"
    r"toucan\s+(?:6-pack|ipa|tripel|bier)|bier\s+pakket|koffie|wijnkoeler|karaf)\b",
    re.IGNORECASE,
)

PRODUCTS_QUERY_TEMPLATE = """
query ValkWijnProducts($first: Int!, $after: String) {
  site {
    products(first: $first, after: $after) {
      collectionInfo {
        totalItems
      }
      pageInfo {
        hasNextPage
        endCursor
      }
      edges {
        node {
          entityId
          sku
          name
          path
          gtin
          minPurchaseQuantity
          brand {
            name
          }
          availabilityV2 {
            status
            description
          }
          inventory {
            isInStock
            hasVariantInventory
            aggregated {
              availableToSell
            }
          }
          prices(includeTax: true) {
            price { value currencyCode }
            basePrice { value currencyCode }
            salePrice { value currencyCode }
            retailPrice { value currencyCode }
            bulkPricing {
              minimumQuantity
              maximumQuantity
              ... on BulkPricingFixedPriceDiscount { price }
              ... on BulkPricingPercentageDiscount { percentOff }
              ... on BulkPricingRelativePriceDiscount { priceAdjustment }
            }
          }
          defaultImage {
            url(width: 600)
          }
          categories(first: 50) {
            edges {
              node {
                entityId
                name
                path
              }
            }
          }
          customFields(first: 50) {
            edges {
              node {
                name
                value
              }
            }
          }
        }
      }
    }
  }
}
"""


def discover_storefront_token() -> str:
    """Fetch valkwijn.nl's wine page and extract the public BigCommerce Storefront JWT."""
    html = http_request(VALKWIJN_WIJNEN_URL).decode("utf-8", errors="replace")
    m = re.search(
        r"eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}", html
    )
    if not m:
        raise RuntimeError(
            "Could not extract BigCommerce Storefront API JWT from valkwijn.nl HTML"
        )
    return m.group(0)


def valkwijn_graphql(
    token: str, query: str, variables: dict[str, Any] | None = None
) -> dict[str, Any]:
    payload = {"query": query}
    if variables is not None:
        payload["variables"] = variables
    raw = http_request(
        VALKWIJN_GRAPHQL_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        timeout=30,
    )
    body = json.loads(raw.decode("utf-8"))
    if body.get("errors"):
        raise RuntimeError(f"Valk Wijn GraphQL errors: {body['errors'][:2]}")
    return body["data"]


def parse_custom_fields(node: dict[str, Any]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for edge in (node.get("customFields") or {}).get("edges") or []:
        cf = (edge or {}).get("node") or {}
        name = (cf.get("name") or "").strip()
        val = (cf.get("value") or "").strip()
        if name and val:
            out.setdefault(name, [])
            if val not in out[name]:
                out[name].append(val)
    return out


def parse_abv(vals: list[str] | None) -> float | None:
    if not vals:
        return None
    for raw in vals:
        m = re.search(r"([0-9]+(?:[.,][0-9]+)?)", raw)
        if m:
            try:
                v = float(m.group(1).replace(",", "."))
                if 0.0 <= v <= 60.0:
                    return round(v, 2)
            except ValueError:
                continue
    return None


def is_wine_product(
    cat_ids: set[int], cf: dict[str, list[str]], title: str
) -> bool:
    if cat_ids & NON_WINE_CAT_IDS:
        return False
    if NON_WINE_TITLE_RE.search(title):
        return False
    soort_vals = [v.lower() for v in cf.get("Soort") or []]
    if any(s in NON_WINE_SOORT for s in soort_vals):
        return False
    if cat_ids & WINE_CAT_IDS:
        return True
    if "wijn" in soort_vals:
        return True
    return False


def classify_wine_type(
    cat_ids: set[int],
    cf: dict[str, list[str]],
    subcategories: list[str],
    title: str,
) -> str:
    cf_types = [v.lower() for v in cf.get("Type") or []]
    cf_soorts = [v.lower() for v in cf.get("Soort") or []]
    combined = " ".join(cf_types + cf_soorts)

    if CAT_PORT_SHERRY in cat_ids or any(
        k in combined for k in ("port", "sherry", "vermouth", "madeira")
    ):
        return "fortified"
    if CAT_MOUSSEREND in cat_ids or any(
        k in combined for k in ("mousserend", "sparkling", "champagne", "cava", "prosecco")
    ):
        return "sparkling"
    if CAT_ROSE in cat_ids or "rosé" in cf_types or "rose" in cf_types:
        return "rose"
    if CAT_WIT in cat_ids or "wit" in cf_types or "orange" in cf_types:
        return "white"
    if CAT_ROOD in cat_ids or "rood" in cf_types:
        return "red"
    return infer_wine_type("Wijn", subcategories, title)


def extract_producer(
    node: dict[str, Any],
    cat_nodes: list[dict[str, Any]],
) -> str | None:
    # Prefer the specific Wijnhuizen/<producer> category if present, else BigCommerce brand
    for c in cat_nodes:
        path = (c.get("path") or "").lower()
        name = (c.get("name") or "").strip()
        if path.startswith("/wijnhuizen/") and name and name.lower() != "wijnhuizen":
            return name
    brand = ((node.get("brand") or {}).get("name") or "").strip()
    return brand or None


def extract_bulk_pricing(
    bulk_list: list[dict[str, Any]] | None,
    unit_price_eur: float,
) -> tuple[bool, int, str | None, float | None]:
    """Normalize BigCommerce bulkPricing tiers into multibuy fields."""
    if not bulk_list:
        return False, 1, None, None
    tiers: list[tuple[int, float, str]] = []
    for tier in bulk_list:
        if not isinstance(tier, dict):
            continue
        min_qty = int(tier.get("minimumQuantity") or 0)
        if min_qty <= 1:
            continue
        eff: float | None = None
        label = ""
        if tier.get("percentOff") is not None:
            pct = float(tier["percentOff"])
            if 0 < pct < 100:
                eff = round(unit_price_eur * (1.0 - pct / 100.0), 2)
                pct_str = f"{pct:g}%"
                label = f"vanaf {min_qty} flessen {pct_str} korting (€{eff:.2f}/st)"
        elif tier.get("price") is not None:
            fixed = float(tier["price"])
            if 0 < fixed < unit_price_eur:
                eff = round(fixed, 2)
                label = f"vanaf {min_qty} flessen €{eff:.2f}/st"
        elif tier.get("priceAdjustment") is not None:
            adj = float(tier["priceAdjustment"])
            cand = round(unit_price_eur - adj, 2)
            if 0 < cand < unit_price_eur:
                eff = cand
                label = f"vanaf {min_qty} flessen €{eff:.2f}/st"
        if eff is not None and eff < unit_price_eur:
            tiers.append((min_qty, eff, label))
    if not tiers:
        return False, 1, None, None
    tiers.sort(key=lambda t: t[0])
    min_qty, eff, label = tiers[0]
    return True, min_qty, label, eff


_INNER_PRODUCT_FIELDS = PRODUCTS_QUERY_TEMPLATE.split("products(first: $first, after: $after) {", 1)[1].rsplit("    }\n  }\n}", 1)[0]
SEARCH_BAND_QUERY = (
    "query ValkWijnBand($first: Int!, $after: String, $minP: Float, $maxP: Float) {\n"
    "  site {\n"
    "    search {\n"
    "      searchProducts(filters: { price: { minPrice: $minP, maxPrice: $maxP } }) {\n"
    "        products(first: $first, after: $after) {"
    + _INNER_PRODUCT_FIELDS
    + "        }\n"
    "      }\n"
    "    }\n"
    "  }\n"
    "}\n"
)

PRICE_BANDS: tuple[tuple[float, float | None], ...] = (
    (0.0, 15.0),
    (15.0, 25.0),
    (25.0, 50.0),
    (50.0, 100.0),
    (100.0, None),
)


def fetch_valkwijn_wines() -> list[dict[str, Any]]:
    token = discover_storefront_token()
    all_nodes: list[dict[str, Any]] = []

    def _fetch_band(band: tuple[float, float | None]) -> list[dict[str, Any]]:
        lo, hi = band
        cursor: str | None = None
        nodes: list[dict[str, Any]] = []
        while True:
            data = valkwijn_graphql(
                token,
                SEARCH_BAND_QUERY,
                {"first": 50, "after": cursor, "minP": lo, "maxP": hi},
            )
            prods = (((data.get("site") or {}).get("search") or {}).get("searchProducts") or {}).get("products") or {}
            for edge in prods.get("edges") or []:
                node = (edge or {}).get("node")
                if node:
                    nodes.append(node)
            page_info = prods.get("pageInfo") or {}
            if not page_info.get("hasNextPage") or not page_info.get("endCursor"):
                break
            cursor = str(page_info["endCursor"])
        return nodes

    with concurrent.futures.ThreadPoolExecutor(max_workers=len(PRICE_BANDS)) as ex:
        for nodes in ex.map(_fetch_band, PRICE_BANDS):
            all_nodes.extend(nodes)

    records: list[dict[str, Any]] = []
    seen_ids: set[int] = set()

    # Two products can share a SKU. The newest entity comes last, so it is the one that is kept.
    for node in sorted(all_nodes, key=lambda n: int(n["entityId"])):
        entity_id = int(node["entityId"])
        if entity_id in seen_ids:
            continue
        seen_ids.add(entity_id)

        title = (node.get("name") or "").strip()
        if not title:
            continue

        cat_nodes = [
            e["node"]
            for e in ((node.get("categories") or {}).get("edges") or [])
            if e and e.get("node")
        ]
        cat_ids = {int(c["entityId"]) for c in cat_nodes}
        cf = parse_custom_fields(node)

        if not is_wine_product(cat_ids, cf, title):
            continue

        # Build clean subcategory list (skip root structural buckets like Landen/Druiven/Wijnhuizen)
        subs: list[str] = []
        for c in cat_nodes:
            cname = (c.get("name") or "").strip()
            cpath = (c.get("path") or "").lower()
            if not cname or cname in ("Wijnen", "Landen", "Druiven", "Wijnhuizen"):
                continue
            if cpath.startswith("/wijnhuizen/"):
                continue
            if cname not in subs:
                subs.append(cname)

        wtype = classify_wine_type(cat_ids, cf, subs, title)

        prices = node.get("prices") or {}
        price_val = (prices.get("price") or {}).get("value")
        base_val = (prices.get("basePrice") or {}).get("value")
        sale_val = (prices.get("salePrice") or {}).get("value")
        if price_val is None or float(price_val) <= 0:
            continue

        price_eur = round(float(price_val), 2)
        regular_price = round(
            float(base_val) if (base_val is not None and float(base_val) > 0) else price_eur,
            2,
        )
        has_sale = (
            sale_val is not None
            and float(sale_val) > 0
            and round(float(sale_val), 2) < regular_price
        )
        promo_price = round(float(sale_val), 2) if has_sale else None
        if has_sale and promo_price is not None:
            price_eur = promo_price
        price_was = regular_price if has_sale else None
        is_offer = has_sale

        discount_desc: str | None = None
        if has_sale and regular_price > 0 and promo_price is not None:
            pct_off = round((1.0 - promo_price / regular_price) * 100)
            discount_desc = f"{pct_off}% korting" if pct_off > 0 else "Aanbieding"

        is_mb, min_qty, mb_desc, mb_eff = extract_bulk_pricing(
            prices.get("bulkPricing"), price_eur
        )
        if is_mb and not discount_desc:
            discount_desc = mb_desc

        is_af = (
            CAT_ALCOHOLVRIJ in cat_ids
            or any(v.lower() == "alcoholvrij" for v in cf.get("Type") or [])
            or detect_alcohol_free(title, subs)
        )
        abv = parse_abv(cf.get("Alcohol"))
        if abv is not None and abv == 0.0:
            is_af = True

        # Volume & multipack detection
        inhoud = (cf.get("Inhoud") or [None])[0]
        unit_label = (cf.get("__Unit") or [None])[0]
        vol_ml, is_mp = parse_volume_ml(inhoud, title)
        if unit_label and unit_label.lower() in ("pakket", "doos", "kist", "set"):
            is_mp = True
        if re.search(r"\b(pakket|proefdoos|wijnbox|6-pack|5\+1)\b", title, re.IGNORECASE):
            is_mp = True

        # Stock / availability
        avail_v2 = node.get("availabilityV2") or {}
        avail_status = (avail_v2.get("status") or "").strip()
        inv = node.get("inventory") or {}
        in_stock = bool(inv.get("isInStock", True)) and avail_status.lower() != "unavailable"

        # Rich wine metadata
        country = (cf.get("Land") or [None])[0]
        regions = cf.get("Streek") or []
        region = ", ".join(regions) if regions else None
        grapes = cf.get("Druif") or []
        grape = ", ".join(grapes) if grapes else None
        producer = extract_producer(node, cat_nodes)
        brand = ((node.get("brand") or {}).get("name") or "").strip() or producer

        # Category display
        type_label = (cf.get("Type") or [None])[0]
        category = f"Wijnen / {type_label}" if type_label else "Wijnen"

        sku = (node.get("sku") or "").strip() or str(entity_id)
        ean = (node.get("gtin") or "").strip() or None
        path = (node.get("path") or "").strip()
        product_url = (
            f"{VALKWIJN_BASE}{path}" if path.startswith("/") else f"{VALKWIJN_BASE}/{path}"
        )
        image_url = ((node.get("defaultImage") or {}).get("url") or "").strip() or None

        records.append(
            {
                "store": "valkwijn",
                "sku": sku,
                "title": title,
                "brand": brand,
                "category": category,
                "wine_type": wtype,
                "is_alcohol_free": is_af,
                "is_multipack": is_mp,
                "size": inhoud or unit_label,
                "volume_ml": vol_ml,
                "in_stock": in_stock,
                "price_eur": price_eur,
                "regular_price_eur": regular_price,
                "price_was_eur": price_was,
                "is_offer": is_offer,
                "is_multibuy": is_mb,
                "min_qualifying_qty": min_qty,
                "multibuy_desc": mb_desc,
                "multibuy_effective_unit_eur": mb_eff,
                "discount_desc": discount_desc,
                "ean": ean,
                "abv": abv,
                "country": country,
                "region": region,
                "grape": grape,
                "image_url": image_url,
                "product_url": product_url,
            }
        )

    return records
