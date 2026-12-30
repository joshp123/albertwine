"""DirckIII (dirckiii.nl) wine catalogue & promo collector.

Queries DirckIII's public Magento 2 GraphQL endpoint across:
  - Category 3: Wijn (rood, wit, rosé, port, sherry, alcoholvrij, etc.)
  - Category 5: Bubbels (champagne, prosecco, cava, bubbels overig)
  - Category 43: Vermouth (under Sterke drank -> Soort)

Prices include BTW (21% Dutch retail). Handles single-bottle special prices
and Magento price_tiers multibuy pricing.
"""

from __future__ import annotations

import html as html_mod
import json
import re
from typing import Any

from albertwine.stores.common import (
    detect_alcohol_free,
    http_request,
    infer_wine_type,
    parse_iso_date,
    parse_volume_ml,
)


DIRCKIII_BASE = "https://www.dirckiii.nl"
DIRCKIII_GRAPHQL = f"{DIRCKIII_BASE}/graphql"
# The shop answers 403 to the browser name http_request sends by default, and 200 to our own.
DIRCKIII_USER_AGENT = "albertwine (+https://albertwine.jjpcodes.com)"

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
    "bier",
}

PRODUCTS_QUERY = """
query DirckIIIProducts($catId: String!, $page: Int!, $pageSize: Int!) {
  products(filter: {category_id: {eq: $catId}}, pageSize: $pageSize, currentPage: $page) {
    page_info {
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
        final_price {
          value
        }
      }
      price_range {
        minimum_price {
          regular_price {
            value
          }
          final_price {
            value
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
        name
      }
    }
  }
}
"""


def dirckiii_graphql(query: str, variables: dict[str, Any]) -> dict[str, Any]:
    raw = http_request(
        DIRCKIII_GRAPHQL,
        data=json.dumps({"query": query, "variables": variables}).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "User-Agent": DIRCKIII_USER_AGENT,
        },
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


def fetch_dirckiii_wines() -> list[dict[str, Any]]:
    items_by_sku: dict[str, dict[str, Any]] = {}

    for cat_id in WINE_CATEGORY_IDS:
        page = 1
        while True:
            data = dirckiii_graphql(
                PRODUCTS_QUERY,
                {"catId": cat_id, "page": page, "pageSize": 100},
            )
            block = data.get("products") or {}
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

        price_was_eur = regular_price if is_offer else None
        bonus_start = parse_iso_date(it.get("special_from_date")) if is_offer else None
        bonus_end = parse_iso_date(it.get("special_to_date")) if is_offer else None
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
                "category": category,
                "wine_type": wtype,
                "is_alcohol_free": is_af,
                "is_multipack": is_multipack,
                "size": size,
                "volume_ml": vol_ml,
                "in_stock": in_stock,
                "price_eur": final_price,
                "regular_price_eur": regular_price,
                "price_was_eur": price_was_eur,
                "is_offer": is_offer,
                "is_multibuy": is_multibuy,
                "min_qualifying_qty": min_qty,
                "multibuy_desc": multibuy_desc,
                "multibuy_effective_unit_eur": multibuy_eff,
                "discount_desc": discount_desc,
                "bonus_start_date": bonus_start,
                "bonus_end_date": bonus_end,
                "image_url": img_url,
                "product_url": product_url,
            }
        )

    return records
