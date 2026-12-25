"""Wijnbeurs (wijnbeurs.nl) & Wijnvoordeel (wijnvoordeel.nl) Adobe Commerce Catalog Service collector.

Both storefronts run on the same Adobe Commerce Edge Delivery / Catalog Service
GraphQL stack. Dynamically reads /config.json from the target domain to discover
the public GraphQL endpoint and store headers, then paginates productSearch.

Pricing notes:
  - Regular wine SKUs (p_is_package == "0") are priced PER BOTTLE incl. BTW,
    even when import_productincrement / import_bottlespercase is 6. The increment
    is the smallest online order, so it is stored as online_min_order_qty.
  - Package/proefdoos SKUs (p_is_package == "1") are priced PER PACKAGE/CASE
    containing import_bottlespercase bottles (marked is_multipack=True, total
    volume_ml = bottles * single_bottle_ml).
  - Non-wine items (gift cards, tickets, welcome letters, glassware) are filtered.
"""

from __future__ import annotations

import concurrent.futures
import html as html_mod
import json
import re
from typing import Any

from albertwine.stores.common import (
    detect_alcohol_free,
    http_request,
    infer_wine_type,
    parse_volume_ml,
)


STORES_DOMAINS = {
    "wijnbeurs": "https://www.wijnbeurs.nl",
    "wijnvoordeel": "https://www.wijnvoordeel.nl",
}

NON_WINE_KEYWORDS = (
    "cadeaukaart",
    "cadeaubon",
    "welkomsbrief",
    "welkomstbrief",
    "combi ticket",
    "ticket ",
    "proeverij ticket",
    "wijnglas",
    "wijnglazen",
    "kurkentrekker",
    "kelnersmes",
    "wijnkoeler",
    "decanter",
    "karaf",
    "abonnement",
)

SEARCH_QUERY = """
query CatalogSearch($page: Int!, $pageSize: Int!) {
  productSearch(phrase: "", page_size: $pageSize, current_page: $page) {
    total_count
    page_info {
      current_page
      page_size
      total_pages
    }
    items {
      productView {
        sku
        name
        url
        urlKey
        inStock
        images(roles: ["small_image", "image"]) {
          url
        }
        attributes {
          name
          label
          value
        }
        ... on SimpleProductView {
          price {
            regular { amount { value currency } }
            final { amount { value currency } }
          }
        }
        ... on ComplexProductView {
          priceRange {
            minimum {
              regular { amount { value currency } }
              final { amount { value currency } }
            }
          }
        }
      }
    }
  }
}
"""


def _as_list(val: Any) -> list[str]:
    if val is None:
        return []
    if isinstance(val, list):
        return [str(v).strip() for v in val if str(v).strip()]
    s = str(val).strip()
    return [s] if s else []


def _parse_abv(val: str | None) -> float | None:
    if not val:
        return None
    m = re.search(r"(\d+(?:[.,]\d+)?)", val)
    if not m:
        return None
    v = float(m.group(1).replace(",", "."))
    return v if 0 <= v <= 60 else None


def discover_adobe_config(base_url: str) -> tuple[str, dict[str, str]]:
    raw = http_request(f"{base_url}/config.json")
    cfg = json.loads(raw.decode("utf-8"))["public"]["default"]
    endpoint = cfg["commerce-endpoint"]
    headers = {"Content-Type": "application/json"}
    headers.update(cfg.get("headers", {}).get("all", {}))
    headers.update(cfg.get("headers", {}).get("cs", {}))
    return endpoint, headers


def fetch_adobe_wines(store: str) -> list[dict[str, Any]]:
    if store not in STORES_DOMAINS:
        raise ValueError(f"Unsupported store: {store}")
    base_url = STORES_DOMAINS[store]
    endpoint, headers = discover_adobe_config(base_url)

    all_views: dict[str, dict[str, Any]] = {}

    def _fetch_page(pg: int) -> dict[str, Any]:
        raw = http_request(
            endpoint,
            data=json.dumps({"query": SEARCH_QUERY, "variables": {"page": pg, "pageSize": 50}}).encode("utf-8"),
            headers=headers,
        )
        payload = json.loads(raw.decode("utf-8"))
        if payload.get("errors"):
            raise RuntimeError(f"{store} GraphQL errors: {payload['errors'][:2]}")
        return (payload.get("data") or {}).get("productSearch") or {}

    ps1 = _fetch_page(1)
    total_pages = int((ps1.get("page_info") or {}).get("total_pages") or 1)
    all_pages = [ps1]
    if total_pages > 1:
        pages = list(range(2, total_pages + 1))
        # wijnbeurs and wijnvoordeel share the same Baarsma GraphQL backend, so cap at 5 per store.
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(5, len(pages))) as ex:
            all_pages.extend(ex.map(_fetch_page, pages))

    for ps in all_pages:
        for it in ps.get("items") or []:
            pv = it.get("productView") or {}
            sku = str(pv.get("sku") or "").strip()
            if sku and sku not in all_views:
                all_views[sku] = pv

    records: list[dict[str, Any]] = []

    for sku in sorted(all_views):
        pv = all_views[sku]
        title = re.sub(r"\s+", " ", html_mod.unescape(pv.get("name") or "")).strip()
        if not title:
            continue

        attrs: dict[str, Any] = {}
        for a in pv.get("attributes") or []:
            nm = a.get("name")
            if nm and nm != "description":
                attrs[nm] = a.get("value")

        # Filter out non-wine items (gift cards, events, welcome letters, tickets)
        low_title = title.lower()
        if (
            attrs.get("custom_gift_card") == "1"
            or attrs.get("is_event") == "1"
            or any(k in low_title for k in NON_WINE_KEYWORDS)
        ):
            continue

        # Price extraction
        price_obj = pv.get("price") or (pv.get("priceRange") or {}).get("minimum") or {}
        reg_val = float(((price_obj.get("regular") or {}).get("amount") or {}).get("value") or 0)
        fin_val = float(((price_obj.get("final") or {}).get("amount") or {}).get("value") or 0)
        if (reg_val <= 0 and fin_val <= 0) or fin_val >= 9000 or reg_val >= 9000:
            continue
        regular_price = round(reg_val if reg_val > 0 else fin_val, 2)
        final_price = round(fin_val if fin_val > 0 else regular_price, 2)

        color_vals = _as_list(attrs.get("color"))
        type_vals = _as_list(attrs.get("pf_type"))
        subcats = list(dict.fromkeys(type_vals + color_vals))
        is_pkg = str(attrs.get("p_is_package") or "0") == "1"

        # If neither color nor pf_type is set and it's not clearly a wine package, skip non-wine
        if not subcats and not any(k in low_title for k in ("wijn", "pakket", "proefdoos", "champagne", "prosecco", "cava", "port", "sherry", "cabernet", "merlot", "chardonnay", "sauvignon", "pinot", "riesling", "syrah", "malbec", "rioja", "bordeaux", "bourgogne")):
            continue

        # Packaging & volume handling:
        # p_vpe_content is bottle volume in liters (e.g. "0.750000" -> 750ml, "1.500000" -> 1500ml)
        vpe_raw = attrs.get("p_vpe_content")
        single_ml: int | None = None
        if vpe_raw not in (None, ""):
            try:
                vpe_f = float(str(vpe_raw).replace(",", "."))
                if 0.05 <= vpe_f <= 20.0:
                    single_ml = int(round(vpe_f * 1000))
            except ValueError:
                pass
        if single_ml is None:
            single_ml = parse_volume_ml(None, title)[0] or None
        if not is_pkg and "magnum" in low_title and (single_ml is None or single_ml == 750):
            single_ml = 1500

        bpc_raw = attrs.get("import_bottlespercase")
        inc_raw = attrs.get("import_productincrement")
        try:
            bpc = int(float(str(bpc_raw))) if bpc_raw not in (None, "") else 0
        except ValueError:
            bpc = 0
        try:
            inc = int(float(str(inc_raw))) if inc_raw not in (None, "") else 1
        except ValueError:
            inc = 1

        is_multipack = False
        vol_ml = single_ml
        size: str | None = f"{int(single_ml / 10)} cl" if (single_ml and single_ml % 10 == 0) else (f"{single_ml} ml" if single_ml else None)

        if is_pkg:
            is_multipack = True
            pack_bottles = bpc if bpc > 1 else None
            if not pack_bottles:
                m_cnt = re.search(r"\b(\d+)\s*(?:flessen|x\s*75)\b", low_title)
                if m_cnt:
                    pack_bottles = int(m_cnt.group(1))
            if pack_bottles and pack_bottles > 1:
                bottle_ml = single_ml or 750
                vol_ml = pack_bottles * bottle_ml
                size = f"{pack_bottles} x {int(bottle_ml / 10)} cl"
            elif vol_ml is None:
                # Try title fallback
                vol_ml, _ = parse_volume_ml(None, title)
        elif single_ml is None:
            # Default standard bottle if title says nothing and not a package
            vol_ml = 750
            size = "75 cl"

        # Offers & promotions
        is_offer = final_price < regular_price
        price_was_eur = regular_price if is_offer else None
        discount_desc = None
        if is_offer:
            off_eur = round(regular_price - final_price, 2)
            pct = round(100.0 * off_eur / regular_price)
            discount_desc = f"-{pct}% (€{off_eur:.2f} korting)"

        # Check "2de Doos Halve Prijs" dynamic step promo
        dynstep = str(attrs.get("p_dynstep_status") or "0") == "1"
        is_multibuy = False
        min_qty = 1
        multibuy_desc = None
        multibuy_eff = None
        if dynstep:
            is_multibuy = True
            case_qty = bpc if bpc > 1 else 6
            min_qty = case_qty * 2
            multibuy_desc = "2e doos halve prijs"
            multibuy_eff = round(final_price * 0.75, 2)
            if not discount_desc:
                discount_desc = multibuy_desc

        # Metadata: EAN, ABV, vintage, category, alcohol-free
        ean = (str(attrs.get("p_ean") or "").strip()) or None
        abv = _parse_abv(str(attrs.get("pf_alcohol") or ""))

        vintage = str(attrs.get("pf_vintage") or "").strip()
        if vintage and re.fullmatch(r"20\d{2}|19\d{2}", vintage) and vintage not in title:
            title_with_vintage = f"{title} {vintage}"
        else:
            title_with_vintage = title

        is_af = (
            str(attrs.get("web_wine_nonalcoholic") or "").lower() == "yes"
            or detect_alcohol_free(title_with_vintage, subcats)
        )
        category = f"Wijn / {subcats[0]}" if subcats else ("Wijnpakket" if is_pkg else "Wijn")
        wtype = infer_wine_type(category, subcats, title_with_vintage)

        in_stock = bool(pv.get("inStock"))
        url_key = (pv.get("urlKey") or "").strip()
        product_url = f"{base_url}/{url_key}" if url_key else None
        imgs = pv.get("images") or []
        image_url = imgs[0].get("url") if imgs and isinstance(imgs[0], dict) else None

        records.append(
            {
                "store": store,
                "sku": sku,
                "title": title_with_vintage,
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
                "online_min_order_qty": inc if (not is_pkg and inc > 1) else None,
                "multibuy_desc": multibuy_desc,
                "multibuy_effective_unit_eur": multibuy_eff,
                "discount_desc": discount_desc,
                "ean": ean,
                "abv": abv,
                "country": ", ".join(_as_list(attrs.get("pf_country"))) or None,
                "region": ", ".join(_as_list(attrs.get("pf_region"))) or None,
                "grape": ", ".join(_as_list(attrs.get("pf_grape"))) or None,
                "image_url": image_url,
                "product_url": product_url,
            }
        )

    return records
