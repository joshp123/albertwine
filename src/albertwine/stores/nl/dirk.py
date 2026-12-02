#!/usr/bin/env python3
"""Dirk van den Broek wine catalogue & promo collector.

Dynamically discovers Dirk's public GraphQL gateway, API key, and default storeId
from dirk.nl's SSR config, then pulls:
  - All active wines in WebGroup 58 (Wijn) + WebSubGroups (330..338) for exact
    subcategory & alcohol-free tagging
  - Fortified wines in Aperitieven & mixen (Port 257, Sherry 258, Vermouth 259)
  - Current and upcoming offers via offersBySection (capturing next
    week's Wednesday–Tuesday deals and weekend-only VR, ZA & ZO disclaimer dates)
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import urllib.parse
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

DIRK_WIJN_URL = "https://www.dirk.nl/boodschappen/dranken-sap-koffie-thee/wijn"
DIRK_FILES_BASE = "https://web-fileserver.dirk.nl/"
DRANKEN_DEPARTMENT_ID = 5
WIJN_WEBGROUP_ID = 58

WINE_SUBGROUPS: dict[int, str] = {
    330: "Alcoholvrije wijn",
    331: "Biologische wijn",
    332: "Cadeauartikelen",
    333: "Mousserende wijn",
    334: "Proefdozen",
    335: "Rode wijn",
    336: "Rosé",
    337: "Witte wijn",
    338: "Overige wijn",
}

FORTIFIED_SUBGROUPS: dict[int, str] = {
    257: "Port",
    258: "Sherry",
    259: "Vermouth",
}

PRODUCT_ASSORTMENT_FIELDS = """
productId
normalPrice
offerPrice
isSingleUsePlastic
singleUsePlasticValue
startDate
endDate
priceDate
offers {
  offerId
  bannerText
  actionPrice
  minPrice
  maxPrice
  startDate
  endDate
  disclaimerStartDate
  disclaimerEndDate
  embargoDate
}
productInformation {
  productId
  headerText
  subText
  packaging
  image
  department
  webgroup
  brand
  logos {
    description
    position
    link
    image
  }
}
"""

SECTION_OFFER_FIELDS = """
id
name
offers {
  offerId
  promotionId
  description
  packagingDescription
  bannerText
  actionPrice
  minPrice
  maxPrice
  imageFilename
  startDate
  endDate
  disclaimerStartDate
  disclaimerEndDate
  embargoDate
  articles {
    productId
    offerPrice
    normalPrice
    productInformation {
      headerText
      packaging
      department
      webgroup
      brand
    }
  }
}
"""

OFFER_FIELDS = SECTION_OFFER_FIELDS


def discover_dirk_config() -> tuple[str, str, int]:
    """Fetch dirk.nl's wine page and extract public GraphQL gateway, key, and storeId."""
    html = http_request(DIRK_WIJN_URL).decode("utf-8", errors="replace")
    m_gw = re.search(r'apiGateway:"([^"]+)"', html)
    m_key = re.search(r'gatewayApiKey:"([^"]+)"', html)
    m_store = re.search(r"storeId:(\d+)", html)
    if not (m_gw and m_key):
        raise RuntimeError("Could not extract apiGateway/gatewayApiKey from dirk.nl HTML")
    store_id = int(m_store.group(1)) if m_store else 66
    return m_gw.group(1), m_key.group(1), store_id


def dirk_graphql(gateway: str, api_key: str, query: str) -> dict[str, Any]:
    raw = http_request(
        gateway,
        data=json.dumps({"query": query}).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "api_key": api_key,
        },
    )
    payload = json.loads(raw.decode("utf-8"))
    if payload.get("errors"):
        raise RuntimeError(f"Dirk GraphQL errors: {payload['errors'][:2]}")
    return payload["data"]


def clean_dirk_sign(sign: str | None) -> str | None:
    if not sign:
        return None
    s = re.sub(r"\s+", " ", sign).strip()
    s = re.sub(r"_+", " ", s).strip()
    return s or None


def build_dirk_product_url(webgroup: str | None, header_text: str, product_id: int) -> str:
    wg_slug = "aperitieven-mixen" if (webgroup or "").lower().startswith("aperitieven") else "wijn"
    slug = urllib.parse.quote(header_text.strip().lower(), safe="")
    return f"https://www.dirk.nl/boodschappen/dranken-sap-koffie-thee/{wg_slug}/{slug}/{product_id}"


def build_dirk_image_url(image: str | None) -> str | None:
    if not image:
        return None
    if image.startswith("http://") or image.startswith("https://"):
        return image
    return DIRK_FILES_BASE + image.lstrip("/")


def effective_offer_dates(po: dict[str, Any] | None, fallback_start: str | None, fallback_end: str | None) -> tuple[str | None, str | None]:
    """Resolve true validity window, preferring disclaimer dates for weekend-only offers."""
    if not po:
        return parse_iso_date(fallback_start), parse_iso_date(fallback_end)
    start = parse_iso_date(po.get("startDate")) or parse_iso_date(fallback_start)
    end = parse_iso_date(po.get("endDate")) or parse_iso_date(fallback_end)
    disc_start = parse_iso_date(po.get("disclaimerStartDate"))
    disc_end = parse_iso_date(po.get("disclaimerEndDate"))
    # Dirk sets disclaimerEndDate < disclaimerStartDate on some upcoming offers (CMS typo),
    # so only trust disclaimer dates when disc_start <= disc_end.
    if disc_start and disc_end and disc_start <= disc_end:
        return disc_start, disc_end
    return start, end


def next_dirk_week_date(today_nl: str) -> str:
    """Return next Wednesday (ISO YYYY-MM-DD), when Dirk's next weekly folder starts."""
    d = dt.date.fromisoformat(today_nl)
    days_to_wed = (2 - d.weekday()) % 7 or 7
    return (d + dt.timedelta(days=days_to_wed)).isoformat()


def extract_offer_sign(offer: dict[str, Any] | None) -> str | None:
    if not offer:
        return None
    return clean_dirk_sign(offer.get("bannerText") or offer.get("textPriceSign"))


def select_product_offer(item: dict[str, Any], today_nl: str) -> dict[str, Any] | None:
    """Pick the active BatchOfferDto from productAssortment.offers (or earliest upcoming)."""
    raw_offers = [o for o in (item.get("offers") or []) if isinstance(o, dict)]
    if not raw_offers:
        legacy = item.get("productOffer")
        return legacy if isinstance(legacy, dict) else None
    if len(raw_offers) == 1:
        return raw_offers[0]

    active: list[dict[str, Any]] = []
    upcoming: list[tuple[str, dict[str, Any]]] = []
    for o in raw_offers:
        s, e = effective_offer_dates(o, item.get("startDate"), item.get("endDate"))
        if s and s > today_nl:
            upcoming.append((s, o))
        elif not e or e >= today_nl:
            active.append(o)
    if active:
        return active[0]
    if upcoming:
        upcoming.sort(key=lambda pair: pair[0])
        return upcoming[0][1]
    return raw_offers[0]


def index_upcoming_section_offers(
    sections: list[dict[str, Any]] | None,
    today_nl: str,
) -> tuple[dict[int, dict[str, Any]], int]:
    """Index upcoming offers from offersBySection by productId; returns (by_pid, offer_count)."""
    upcoming_by_pid: dict[int, dict[str, Any]] = {}
    offer_count = 0
    for sec in sections or []:
        if not isinstance(sec, dict):
            continue
        for offer in sec.get("offers") or []:
            if not isinstance(offer, dict):
                continue
            offer_count += 1
            offer_price = float(offer.get("actionPrice") or offer.get("offerPrice") or 0)
            start_d, end_d = effective_offer_dates(offer, offer.get("startDate"), offer.get("endDate"))
            if (start_d and start_d <= today_nl) or (end_d and end_d < today_nl):
                continue
            sign = extract_offer_sign(offer)
            articles = offer.get("articles") or offer.get("products") or []
            for p in articles:
                if not isinstance(p, dict) or p.get("productId") is None:
                    continue
                pid = int(p["productId"])
                p_offer = float(p.get("offerPrice") or 0) or offer_price
                if p_offer <= 0:
                    continue
                p_norm = float(p.get("normalPrice") or offer.get("minPrice") or offer.get("maxPrice") or 0) or None
                is_mb, min_qty, eff_unit = parse_multibuy_mechanic(sign, p_norm)
                upcoming_by_pid[pid] = {
                    "price_eur": round(p_offer, 2),
                    "start_date": start_d,
                    "end_date": end_d,
                    "discount_desc": sign or "ACTIE",
                    "is_multibuy": is_mb,
                    "min_qualifying_qty": min_qty,
                    "multibuy_effective_unit_eur": eff_unit,
                    "offer_id": offer.get("offerId"),
                }
    return upcoming_by_pid, offer_count


def fetch_dirk_wines(store_id: int | None = None, include_fortified: bool = True) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    gateway, api_key, default_store_id = discover_dirk_config()
    sid = store_id if store_id is not None else default_store_id
    today_nl = amsterdam_today()
    next_week_iso = next_dirk_week_date(today_nl)

    # 1. Fetch WG 58 + subgroup IDs + optional fortified subgroups + current/upcoming section offers
    parts = [
        f"wijn: listWebGroupProducts(webGroupId: {WIJN_WEBGROUP_ID}) {{ productAssortment(storeId: {sid}) {{ {PRODUCT_ASSORTMENT_FIELDS} }} }}"
    ]
    for wsg_id in WINE_SUBGROUPS:
        parts.append(
            f"wsg_{wsg_id}: listWebSubGroupProducts(webSubGroupId: {wsg_id}) {{ productAssortment(storeId: {sid}) {{ productId }} }}"
        )
    if include_fortified:
        for wsg_id in FORTIFIED_SUBGROUPS:
            parts.append(
                f"fort_{wsg_id}: listWebSubGroupProducts(webSubGroupId: {wsg_id}) {{ productAssortment(storeId: {sid}) {{ {PRODUCT_ASSORTMENT_FIELDS} }} }}"
            )
    parts.append(f"curr_offers: offersBySection {{ {SECTION_OFFER_FIELDS} }}")
    parts.append(f'next_offers: offersBySection(date: "{next_week_iso}") {{ {SECTION_OFFER_FIELDS} }}')

    data = dirk_graphql(gateway, api_key, "{\n" + "\n".join(parts) + "\n}")

    # Build subgroup membership map
    subgroups_by_pid: dict[int, list[str]] = {}
    for wsg_id, label in WINE_SUBGROUPS.items():
        for item in (data.get(f"wsg_{wsg_id}") or {}).get("productAssortment") or []:
            if item and item.get("productId") is not None:
                pid = int(item["productId"])
                lst = subgroups_by_pid.setdefault(pid, [])
                if label not in lst:
                    lst.append(label)

    # Collect unique products (deduped by productId; Dirk's WSG responses can repeat IDs)
    products_by_pid: dict[int, dict[str, Any]] = {}
    for item in (data.get("wijn") or {}).get("productAssortment") or []:
        if item and item.get("productId") is not None:
            products_by_pid[int(item["productId"])] = item

    if include_fortified:
        for wsg_id, label in FORTIFIED_SUBGROUPS.items():
            for item in (data.get(f"fort_{wsg_id}") or {}).get("productAssortment") or []:
                if item and item.get("productId") is not None:
                    pid = int(item["productId"])
                    lst = subgroups_by_pid.setdefault(pid, [])
                    if label not in lst:
                        lst.append(label)
                    if pid not in products_by_pid:
                        products_by_pid[pid] = item

    # Index current and upcoming offers by productId
    curr_sections = data.get("curr_offers") or []
    curr_offers_count = sum(
        len([o for o in (sec.get("offers") or []) if o])
        for sec in curr_sections
        if isinstance(sec, dict)
    )
    upcoming_by_pid, upcoming_offers_count = index_upcoming_section_offers(
        data.get("next_offers"), today_nl
    )
    records: list[dict[str, Any]] = []

    for pid in sorted(products_by_pid):
        item = products_by_pid[pid]
        pi = item.get("productInformation") or {}
        title = (pi.get("headerText") or "").strip()
        if not title:
            continue
        brand = (pi.get("brand") or "").strip() or None
        packaging = (pi.get("packaging") or "").strip() or None
        webgroup = (pi.get("webgroup") or "Wijn").strip()
        subs = subgroups_by_pid.get(pid, [])
        category = f"{webgroup} / {subs[0]}" if subs else webgroup

        normal_price = float(item.get("normalPrice") or 0)
        raw_offer_price = float(item.get("offerPrice") or 0)
        if normal_price <= 0 and raw_offer_price <= 0:
            continue
        regular_price = round(normal_price if normal_price > 0 else raw_offer_price, 2)
        has_price_drop = raw_offer_price > 0 and raw_offer_price < regular_price

        po = select_product_offer(item, today_nl)
        sign = extract_offer_sign(po)
        start_d, end_d = effective_offer_dates(po, item.get("startDate"), item.get("endDate"))

        is_future = bool(start_d and start_d > today_nl)
        is_expired = bool(end_d and end_d < today_nl)
        is_active_window = not is_future and not is_expired

        is_mb, min_qty, eff_unit = parse_multibuy_mechanic(sign, regular_price)

        price_eur = regular_price
        promo_price_eur = None
        price_was_eur = None
        is_offer = False
        multibuy_desc = None
        discount_desc = None
        bonus_start = None
        bonus_end = None
        bonus_period_desc = None
        upcoming_bonus = upcoming_by_pid.get(pid)

        if has_price_drop:
            if is_future:
                # Future weekend/weekly promo already attached to assortment
                upcoming_bonus = {
                    "price_eur": round(raw_offer_price, 2),
                    "start_date": start_d,
                    "end_date": end_d,
                    "discount_desc": sign or "ACTIE",
                    "is_multibuy": is_mb,
                    "min_qualifying_qty": min_qty,
                    "multibuy_effective_unit_eur": eff_unit,
                }
            elif is_active_window:
                bonus_start = start_d
                bonus_end = end_d
                if start_d and end_d:
                    bonus_period_desc = f"{start_d} t/m {end_d}"
                if is_mb:
                    multibuy_desc = sign
                    discount_desc = sign
                else:
                    price_eur = round(raw_offer_price, 2)
                    promo_price_eur = round(raw_offer_price, 2)
                    price_was_eur = regular_price
                    is_offer = True
                    discount_desc = sign or "ACTIE"

        vol_ml, is_multipack = parse_volume_ml(packaging, title)
        is_standard_75cl = bool(vol_ml is not None and 700 <= vol_ml <= 760 and not is_multipack)
        price_per_75cl = round(price_eur * 750.0 / vol_ml, 2) if vol_ml else None
        is_af = detect_alcohol_free(title, subs)
        wtype = infer_wine_type(webgroup, subs, title)

        records.append(
            {
                "store": "dirk",
                "sku": str(pid),
                "title": title,
                "brand": brand,
                "category": category,
                "subcategories": subs,
                "wine_type": wtype,
                "is_alcohol_free": is_af,
                "is_multipack": is_multipack,
                "size": packaging,
                "volume_ml": vol_ml,
                "is_standard_75cl": is_standard_75cl,
                "in_stock": True,
                "availability": "AVAILABLE",
                "price_eur": price_eur,
                "regular_price_eur": regular_price,
                "promo_price_eur": promo_price_eur,
                "price_was_eur": price_was_eur,
                "price_per_75cl_eur": price_per_75cl,
                "is_offer": is_offer,
                "is_multibuy": bool(multibuy_desc),
                "min_qualifying_qty": min_qty if multibuy_desc else 1,
                "multibuy_desc": multibuy_desc,
                "multibuy_effective_unit_eur": eff_unit if multibuy_desc else None,
                "discount_desc": discount_desc,
                "bonus_start_date": bonus_start,
                "bonus_end_date": bonus_end,
                "bonus_period_desc": bonus_period_desc,
                "upcoming_bonus": upcoming_bonus,
                "ean": None,
                "abv": None,
                "origin": None,
                "image_url": build_dirk_image_url(pi.get("image")),
                "product_url": build_dirk_product_url(webgroup, title, pid),
                "_raw": {
                    "assortment": item,
                    "subgroups": subs,
                    "upcoming_offer": upcoming_by_pid.get(pid),
                },
            }
        )

    meta = {
        "store_id": sid,
        "gateway": gateway,
        "include_fortified": include_fortified,
        "next_week_query_date": next_week_iso,
        "current_offers_count": curr_offers_count,
        "upcoming_offers_count": upcoming_offers_count,
    }
    return records, meta


def main() -> None:
    p = argparse.ArgumentParser(description="Sync Dirk Dutch wine catalogue & promos")
    p.add_argument("--db", default=DEFAULT_STORES_DB, help="SQLite DB path (empty to skip DB write)")
    p.add_argument("--json-out", help="Optional path to write clean normalized JSON")
    p.add_argument("--store-id", type=int, default=None, help="Override Dirk storeId (default: auto-discovered)")
    p.add_argument(
        "--no-fortified",
        action="store_true",
        help="Skip Port/Sherry/Vermouth subgroups under Aperitieven & mixen",
    )
    args = p.parse_args()

    conn = connect_store_db(args.db) if args.db else None
    run_id = start_sync_run(conn, "dirk") if conn else None
    try:
        records, meta = fetch_dirk_wines(
            store_id=args.store_id,
            include_fortified=not args.no_fortified,
        )
        obs_added = 0
        if conn and run_id is not None:
            obs_added = save_store_snapshot(conn, run_id=run_id, store="dirk", records=records)
            finish_sync_run(conn, run_id, "ok", len(records), obs_added, meta=meta)

        summary = summarize_records("dirk", records)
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
