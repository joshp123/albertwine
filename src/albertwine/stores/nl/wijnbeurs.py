#!/usr/bin/env python3
"""Wijnbeurs (wijnbeurs.nl) & Wijnvoordeel (wijnvoordeel.nl) Adobe Commerce Catalog Service collector.

Both storefronts run on the same Adobe Commerce Edge Delivery / Catalog Service
GraphQL stack. Dynamically reads /config.json from the target domain to discover
the public GraphQL endpoint and store headers, then paginates productSearch.

Pricing notes:
  - Regular wine SKUs (p_is_package == "0") are priced PER BOTTLE incl. BTW,
    even when import_productincrement / import_bottlespercase is 6 (captured as
    min_qualifying_qty when increment > 1, without marking as a promo multibuy).
  - Package/proefdoos SKUs (p_is_package == "1") are priced PER PACKAGE/CASE
    containing import_bottlespercase bottles (marked is_multipack=True, total
    volume_ml = bottles * single_bottle_ml).
  - Non-wine items (gift cards, tickets, welcome letters, glassware) are filtered.
"""

from __future__ import annotations

import argparse
import concurrent.futures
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
    parse_volume_ml,
    save_store_snapshot,
    start_sync_run,
    strip_private_fields,
    summarize_records,
)

DEFAULT_STORES_DB = os.environ.get(
    "STORES_DB", str(Path(os.environ.get("ALBERTWINE_DATA", "data")) / ".cache" / "stores.sqlite")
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


def fetch_adobe_wines(store: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    if store not in STORES_DOMAINS:
        raise ValueError(f"Unsupported store: {store}")
    base_url = STORES_DOMAINS[store]
    endpoint, headers = discover_adobe_config(base_url)

    all_views: dict[str, dict[str, Any]] = {}
    reported_total = 0
    page_size = 50

    def _fetch_page(pg: int) -> dict[str, Any]:
        raw = http_request(
            endpoint,
            data=json.dumps({"query": SEARCH_QUERY, "variables": {"page": pg, "pageSize": page_size}}).encode("utf-8"),
            headers=headers,
        )
        payload = json.loads(raw.decode("utf-8"))
        if payload.get("errors"):
            raise RuntimeError(f"{store} GraphQL errors: {payload['errors'][:2]}")
        return (payload.get("data") or {}).get("productSearch") or {}

    ps1 = _fetch_page(1)
    reported_total = int(ps1.get("total_count") or 0)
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
    skipped_non_wine = 0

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
            skipped_non_wine += 1
            continue

        # Price extraction
        price_obj = pv.get("price") or (pv.get("priceRange") or {}).get("minimum") or {}
        reg_val = float(((price_obj.get("regular") or {}).get("amount") or {}).get("value") or 0)
        fin_val = float(((price_obj.get("final") or {}).get("amount") or {}).get("value") or 0)
        if (reg_val <= 0 and fin_val <= 0) or fin_val >= 9000 or reg_val >= 9000:
            skipped_non_wine += 1
            continue
        regular_price = round(reg_val if reg_val > 0 else fin_val, 2)
        final_price = round(fin_val if fin_val > 0 else regular_price, 2)

        color_vals = _as_list(attrs.get("color"))
        type_vals = _as_list(attrs.get("pf_type"))
        subcats = list(dict.fromkeys(type_vals + color_vals))
        is_pkg = str(attrs.get("p_is_package") or "0") == "1"

        # If neither color nor pf_type is set and it's not clearly a wine package, skip non-wine
        if not subcats and not any(k in low_title for k in ("wijn", "pakket", "proefdoos", "champagne", "prosecco", "cava", "port", "sherry", "cabernet", "merlot", "chardonnay", "sauvignon", "pinot", "riesling", "syrah", "malbec", "rioja", "bordeaux", "bourgogne")):
            skipped_non_wine += 1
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
            parsed_ml, parsed_mp = parse_volume_ml(None, title)
            if parsed_ml:
                single_ml = parsed_ml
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

        is_standard_75cl = bool(vol_ml is not None and 700 <= vol_ml <= 760 and not is_multipack)
        price_per_75cl = round(final_price * 750.0 / vol_ml, 2) if vol_ml else None

        # Offers & promotions
        is_offer = final_price < regular_price
        promo_price_eur = final_price if is_offer else None
        price_was_eur = regular_price if is_offer else None
        discount_desc = None
        if is_offer:
            off_eur = round(regular_price - final_price, 2)
            pct = round(100.0 * off_eur / regular_price)
            discount_desc = f"-{pct}% (€{off_eur:.2f} korting)"

        # Check "2de Doos Halve Prijs" dynamic step promo
        dynstep = str(attrs.get("p_dynstep_status") or "0") == "1"
        is_multibuy = False
        min_qty = inc if (not is_pkg and inc > 1) else 1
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

        # Metadata: EAN, ABV, origin, vintage, category, alcohol-free
        ean = (str(attrs.get("p_ean") or "").strip()) or None
        abv = _parse_abv(str(attrs.get("pf_alcohol") or ""))
        country = ", ".join(_as_list(attrs.get("pf_country")))
        region = ", ".join(_as_list(attrs.get("pf_region")))
        classification = ", ".join(_as_list(attrs.get("pf_classification")))
        origin_parts = [p for p in (country, region) if p]
        origin = " - ".join(origin_parts) if origin_parts else (classification or None)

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
                "availability": "AVAILABLE" if in_stock else "OUT_OF_STOCK",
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
                "bonus_start_date": None,
                "bonus_end_date": None,
                "bonus_period_desc": None,
                "upcoming_bonus": None,
                "ean": ean,
                "abv": abv,
                "origin": origin,
                "image_url": image_url,
                "product_url": product_url,
                "_raw": {
                    "sku": sku,
                    "is_package": is_pkg,
                    "bottles_per_case": bpc,
                    "increment": inc,
                    "vintage": vintage or None,
                    "grape": attrs.get("pf_grape"),
                    "classification": classification or None,
                    "vivino_id": attrs.get("vivino_id"),
                    "vivino_rating": attrs.get("vivino_rating"),
                    "vivino_rating_count": attrs.get("vivino_rating_count"),
                },
            }
        )

    meta = {
        "endpoint": endpoint,
        "reported_total": reported_total,
        "skipped_non_wine": skipped_non_wine,
    }
    return records, meta


def run_store_cli(default_store: str) -> None:
    p = argparse.ArgumentParser(description=f"Sync {default_store} Dutch wine catalogue & promos")
    p.add_argument("--store", default=default_store, choices=sorted(STORES_DOMAINS), help="Storefront to sync")
    p.add_argument("--db", default=DEFAULT_STORES_DB, help="SQLite DB path (empty to skip DB write)")
    p.add_argument("--json-out", help="Optional path to write clean normalized JSON")
    args = p.parse_args()

    store = args.store
    conn = connect_store_db(args.db) if args.db else None
    run_id = start_sync_run(conn, store) if conn else None
    try:
        records, meta = fetch_adobe_wines(store)
        obs_added = 0
        if conn and run_id is not None:
            obs_added = save_store_snapshot(conn, run_id=run_id, store=store, records=records)
            finish_sync_run(conn, run_id, "ok", len(records), obs_added, meta=meta)

        summary = summarize_records(store, records)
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
    run_store_cli("wijnbeurs")
