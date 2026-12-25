"""HANOS NL wine catalogue & promo collector.

Uses HANOS's public Algolia product index (`hanos-product-nl_nl`) and public
SAP Commerce OCC price proxy (`/api/proxy/occ/v2/hanos-nl/hanosProducts/prices`)
— no login required — to pull all active wines across:
  - Rode wijn, Witte wijn, Rosé, Mousserende wijn, Dessertwijn, Grand Cru's,
    Alcoholvrije wijn (excluding Kookwijn)
  - Port, Sherry, and Vermouth

VAT (BTW) handling:
  HANOS is a Dutch horeca wholesaler whose batch price API returns ex-BTW EUR
  prices (`price.value`, `price.oldPrice`, `price.dynamic[*].value.value`).
  Verified against HANOS's own `valueWithVat` field on individual product pages:
    - Alcoholic wines carry 21% BTW
    - Alcohol-free wines (0.0%) carry 9% BTW
    - HANOS rounds incl-BTW prices up to the nearest cent (`ceil` to 2 decimals)
  All prices are emitted **incl. BTW** so HANOS is directly comparable with
  Dutch consumer supermarkets.
"""

from __future__ import annotations

import concurrent.futures
import json
import math
import re
import urllib.parse
from datetime import datetime, timedelta
from typing import Any

from albertwine.stores.common import (  # noqa: E402
    AMSTERDAM_TZ,
    amsterdam_today,
    detect_alcohol_free,
    http_request,
    infer_wine_type,
    parse_volume_ml,
)


HANOS_WEB_BASE = "https://www.hanos.nl"
HANOS_ALGOLIA_APP_ID = "WZ02525496"
HANOS_ALGOLIA_API_KEY = "f5fcb04d1a7ca361592715d424158203"
HANOS_ALGOLIA_INDEX = "hanos-product-nl_nl"
HANOS_ALGOLIA_URL = (
    f"https://{HANOS_ALGOLIA_APP_ID}-dsn.algolia.net/1/indexes/{HANOS_ALGOLIA_INDEX}/query"
)
HANOS_PRICES_URL = (
    "https://www.hanos.nl/api/proxy/occ/v2/hanos-nl/hanosProducts/prices"
)

ALGOLIA_ATTRIBUTES = [
    "code",
    "name",
    "manufacturer",
    "numberContentUnits",
    "contentUnit",
    "priceCode",
    "priceUnit",
    "aumPriceUnitLabels",
    "orderableAumConversionTable",
    "allCategoryNames",
    "allCategoryCodes",
    "inPromotion",
    "images",
    "features",
    "url",
]

# Categories under Wijn (excluding Kookwijn 001011006004)
WINE_CATEGORIES: list[tuple[str | None, str, str, bool]] = [
    # (wine_type_hint, label, algolia_facet_value, partition_by_country)
    ("red", "Rode wijn", "Assortiment|001 > Dranken|001011 > Wijn|001011006 > Rode wijn|001011006006", True),
    ("white", "Witte wijn", "Assortiment|001 > Dranken|001011 > Wijn|001011006 > Witte wijn|001011006008", True),
    ("rose", "Rosé", "Assortiment|001 > Dranken|001011 > Wijn|001011006 > Rosé|001011006007", False),
    ("sparkling", "Mousserende wijn", "Assortiment|001 > Dranken|001011 > Wijn|001011006 > Mousserende wijn|001011006005", False),
    ("dessert", "Dessertwijn", "Assortiment|001 > Dranken|001011 > Wijn|001011006 > Dessertwijn|001011006002", False),
    (None, "Grand Cru's", "Assortiment|001 > Dranken|001011 > Wijn|001011006 > Grand Cru's|001011006003", False),
    (None, "Alcoholvrije wijn", "Assortiment|001 > Dranken|001011 > Wijn|001011006 > Alcoholvrije wijn|001011006001", False),
]

FORTIFIED_CATEGORIES: list[tuple[str, str, str, bool]] = [
    ("fortified", "Port", "Assortiment|001 > Dranken|001011 > Port, Sherry en Vermouth|001011004 > Port|001011004001", False),
    ("fortified", "Sherry", "Assortiment|001 > Dranken|001011 > Port, Sherry en Vermouth|001011004 > Sherry|001011004002", False),
    ("fortified", "Vermouth", "Assortiment|001 > Dranken|001011 > Port, Sherry en Vermouth|001011004 > Vermouth|001011004003", False),
]

NON_WINE_TITLE_RE = re.compile(
    r"\b(koffiefilter|wijntas|wijntassen|geschenkdoos\s+leeg|flute\s+class.*glz|wijnglas|wijnglazen|kurkentrekker)\b",
    re.IGNORECASE,
)


def algolia_query(params_dict: dict[str, Any]) -> dict[str, Any]:
    params = urllib.parse.urlencode(params_dict)
    raw = http_request(
        HANOS_ALGOLIA_URL,
        data=json.dumps({"params": params}).encode("utf-8"),
        headers={
            "X-Algolia-Application-Id": HANOS_ALGOLIA_APP_ID,
            "X-Algolia-API-Key": HANOS_ALGOLIA_API_KEY,
            "Content-Type": "application/json",
        },
    )
    return json.loads(raw.decode("utf-8"))


def fetch_algolia_filter(facet_filters: list[str]) -> list[dict[str, Any]]:
    hits: list[dict[str, Any]] = []
    page = 0
    while True:
        resp = algolia_query(
            {
                "query": "",
                "hitsPerPage": 1000,
                "page": page,
                "facetFilters": json.dumps(facet_filters),
                "attributesToRetrieve": json.dumps(ALGOLIA_ATTRIBUTES),
            }
        )
        batch = resp.get("hits") or []
        hits.extend(batch)
        nb_pages = int(resp.get("nbPages") or 1)
        if page + 1 >= nb_pages or not batch:
            break
        page += 1
    return hits


def crawl_algolia_category(facet_value: str, partition_by_country: bool) -> list[dict[str, Any]]:
    """Fetch all hits for a HANOS Algolia category, partitioning >1000-hit categories by country."""
    if not partition_by_country:
        return fetch_algolia_filter([f"allCategoryNamesAndCodes:{facet_value}"])

    facet_resp = algolia_query(
        {
            "query": "",
            "hitsPerPage": 0,
            "facets": json.dumps(["features.countryOfOrigin"]),
            "facetFilters": json.dumps([f"allCategoryNamesAndCodes:{facet_value}"]),
        }
    )
    reported_total = int(facet_resp.get("nbHits") or 0)
    countries = (facet_resp.get("facets") or {}).get("features.countryOfOrigin") or {}
    if reported_total <= 1000 or not countries:
        return fetch_algolia_filter([f"allCategoryNamesAndCodes:{facet_value}"])

    by_code: dict[str, dict[str, Any]] = {}
    sorted_countries = sorted(countries)
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(10, len(sorted_countries))) as ex:
        country_results = list(
            ex.map(
                lambda country: fetch_algolia_filter(
                    [
                        f"allCategoryNamesAndCodes:{facet_value}",
                        f"features.countryOfOrigin:{country}",
                    ]
                ),
                sorted_countries,
            )
        )
    for c_hits in country_results:
        for h in c_hits:
            code = str(h.get("code") or "").strip()
            if code:
                by_code[code] = h

    # Safety net: if any wine lacked countryOfOrigin, grab via negative facet filter
    if len(by_code) < reported_total:
        neg_filters = [f"allCategoryNamesAndCodes:{facet_value}"] + [
            f"features.countryOfOrigin:-{c}" for c in countries
        ]
        for h in fetch_algolia_filter(neg_filters):
            code = str(h.get("code") or "").strip()
            if code:
                by_code[code] = h

    return list(by_code.values())


def fetch_price_batch(codes: list[str]) -> list[dict[str, Any]]:
    qs = urllib.parse.urlencode(
        {
            "fields": "FULL",
            "productCodeList": ",".join(codes),
            "lang": "nl",
            "curr": "EUR",
        }
    )
    raw = http_request(
        f"{HANOS_PRICES_URL}?{qs}",
        headers={
            "Accept": "application/json",
            "Referer": "https://www.hanos.nl/nl/assortiment/dranken/wijn",
        },
        timeout=30,
    )
    payload = json.loads(raw.decode("utf-8"))
    return payload.get("products") or []


def fetch_all_prices(codes: list[str]) -> dict[str, dict[str, Any]]:
    batches = [codes[i : i + 50] for i in range(0, len(codes), 50)]
    prices_by_code: dict[str, dict[str, Any]] = {}

    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
        futs = [ex.submit(fetch_price_batch, b) for b in batches]
        for fut in concurrent.futures.as_completed(futs):
            for item in fut.result():
                c = str(item.get("code") or "").strip()
                if c:
                    prices_by_code[c] = item
    return prices_by_code


def ex_to_incl_btw(ex_eur: float, vat_rate: float) -> float:
    """Convert HANOS ex-BTW price to incl-BTW matching HANOS's own cent-ceiling rounding."""
    return math.ceil(round(ex_eur * (1.0 + vat_rate), 6) * 100) / 100.0


def parse_hanos_promo_date(ts: str | None, *, is_end: bool = False) -> str | None:
    """Convert HANOS OCC ISO timestamp (e.g. 2026-11-15T23:00:00+0000) to Amsterdam YYYY-MM-DD."""
    if not ts:
        return None
    s = ts.strip()
    # Normalize +0000 -> +00:00 for Python fromisoformat compatibility
    s = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", s)
    try:
        dt = datetime.fromisoformat(s).astimezone(AMSTERDAM_TZ)
    except ValueError:
        return s[:10] if re.match(r"^\d{4}-\d{2}-\d{2}", s) else None
    if is_end and dt.hour == 0 and dt.minute == 0 and dt.second == 0:
        # Exclusive midnight boundary -> inclusive previous calendar day
        dt = dt - timedelta(seconds=1)
    return dt.date().isoformat()


def parse_hanos_volume(hit: dict[str, Any]) -> tuple[str | None, int | None, bool]:
    """Return (size_display, volume_ml, is_multipack)."""
    price_unit = (hit.get("priceUnit") or "").strip()
    if not price_unit:
        for lbl in hit.get("aumPriceUnitLabels") or []:
            s = str(lbl)
            if s.startswith("ST_") and "|" in s:
                price_unit = s.split("|", 1)[1].strip()
                break
    title = (hit.get("name") or "").strip()
    norm_title = re.sub(r"(?i)(?<=\d)\s*ltr\b|\bltr\b", "l", title)
    content_unit = (hit.get("contentUnit") or "").strip().lower()
    num_units_raw = str(hit.get("numberContentUnits") or "").strip().replace(",", ".")

    size_display = re.sub(r"^per\s+", "", price_unit, flags=re.IGNORECASE).strip() or None
    lower_pu = price_unit.lower()

    # Explicit case/pack sold as 1 selling unit: "per doos 6 fles", "per folie 4 blik", "per tray 60 centiliter"
    if content_unit in ("fles", "blik", "stuks"):
        cnt = 1
        try:
            cnt = int(round(float(num_units_raw)))
        except ValueError:
            pass
        # HANOS data-entry quirk: single 75cl bottles sometimes entered as contentUnit="fles", numberContentUnits=75
        # (with priceUnit=None and aumPriceUnitLabels=["ST_STUKS_1.0|75 fles", "COL_COLLO_6.0|per COLLO à 6 fles"]).
        if content_unit == "fles" and cnt == 75 and not any(k in lower_pu for k in ("doos", "tray", "folie", "pak")):
            return "fles 75 centiliter", 750, False
        is_mp = cnt > 1 or any(k in lower_pu for k in ("doos", "tray", "folie", "pak"))
        # Try extracting per-bottle volume from title (e.g., "0,75ltr" or "75cl")
        title_ml, title_mp = parse_volume_ml(None, norm_title)
        if title_ml and cnt > 1 and not title_mp:
            vol_ml = title_ml * cnt
        else:
            vol_ml = title_ml
        return size_display, vol_ml, is_mp

    # Parse from priceUnit (normalize Dutch units: centiliter -> cl, milliliter -> ml, liter -> l)
    norm_pu = (
        lower_pu.replace("centiliter", "cl")
        .replace("milliliter", "ml")
        .replace("liter", "l")
    )
    vol_ml, pu_mp = parse_volume_ml(norm_pu, norm_title)
    if vol_ml is None and num_units_raw and content_unit in ("centiliter", "milliliter", "liter"):
        try:
            val = float(num_units_raw)
            mult = 10.0 if content_unit == "centiliter" else (1.0 if content_unit == "milliliter" else 1000.0)
            vol_ml = int(round(val * mult))
        except ValueError:
            vol_ml = None

    # A title like "3x75cl" describes a case only if the price unit holds that much too.
    title_ml, title_mp = parse_volume_ml(None, norm_title)
    is_mp = pu_mp or (title_mp and title_ml == vol_ml) or any(k in lower_pu for k in ("tray", "folie", "pak "))
    return size_display, vol_ml, is_mp


def build_hanos_product_url(hit: dict[str, Any], code: str) -> str:
    raw_url = (hit.get("url") or "").strip()
    # Algolia url format: "/p/8565670/amarama-primitivo" -> canonical "/nl/product/amarama-primitivo-8565670"
    m = re.match(r"^/p/([^/]+)/([^/?#]+)$", raw_url)
    if m:
        return f"{HANOS_WEB_BASE}/nl/product/{m.group(2)}-{m.group(1)}"
    if raw_url.startswith("/nl/"):
        return HANOS_WEB_BASE + raw_url
    if raw_url.startswith("/"):
        return f"{HANOS_WEB_BASE}/nl{raw_url}"
    return f"{HANOS_WEB_BASE}/nl/p/{code}"


def extract_hanos_image(hit: dict[str, Any], *, preferred_size: str = "914Wx914H") -> str | None:
    imgs = hit.get("images") or {}
    if isinstance(imgs, dict):
        return imgs.get(preferred_size) or imgs.get("914Wx914H") or imgs.get("256Wx256H") or imgs.get("main") or imgs.get("96Wx96H")
    return None


def extract_hanos_country(hit: dict[str, Any]) -> str | None:
    feats = hit.get("features")
    countries = feats.get("countryOfOrigin") if isinstance(feats, dict) else None
    return (countries[0] if isinstance(countries, list) and countries else countries) or None


def extract_hanos_brand(hit: dict[str, Any]) -> str | None:
    # Prefer structured `features.wijnhuis` (actual producer/winery) over `manufacturer`,
    # which on HANOS often contains the importer/négociant (e.g. Kressmann, HANOS) or typos.
    feats = hit.get("features") or {}
    wh = feats.get("wijnhuis") if isinstance(feats, dict) else None
    if isinstance(wh, list) and wh:
        val = str(wh[0]).strip()
        if val and val.lower() != "hanos":
            return val
    elif isinstance(wh, str) and wh.strip() and wh.strip().lower() != "hanos":
        return wh.strip()
    mfr = (hit.get("manufacturer") or "").strip()
    if mfr and mfr.lower() != "hanos":
        return mfr
    return None


def extract_hanos_subcategories(hit: dict[str, Any], fallback_label: str) -> tuple[str, list[str]]:
    all_names = hit.get("allCategoryNames") or []
    subs: list[str] = []
    deepest = fallback_label
    for path in all_names:
        parts = [p.strip() for p in str(path).split(">") if p.strip()]
        if len(parts) >= 4:
            # Skip "Assortiment > Dranken > Wijn" prefix -> keep leaf labels
            for seg in parts[3:]:
                if seg not in subs:
                    subs.append(seg)
            deepest = " / ".join(parts[2:])
    if not subs:
        subs = [fallback_label]
    if deepest == fallback_label:
        deepest = f"Wijn / {fallback_label}"
    return deepest, subs


def extract_hanos_pricing(
    price_item: dict[str, Any],
    vat_rate: float,
    today_nl: str,
) -> dict[str, Any] | None:
    """Normalize HANOS OCC price object (ex-BTW) into incl-BTW schema fields."""
    pr = price_item.get("price") or {}
    val_ex = pr.get("value")
    if val_ex is None:
        return None
    val_ex = float(val_ex)
    if val_ex <= 0:
        return None

    old_ex_raw = pr.get("oldPrice")
    old_ex = float(old_ex_raw) if old_ex_raw is not None else None
    has_direct_drop = old_ex is not None and old_ex > val_ex

    promo_label = (pr.get("promotionLabel") or pr.get("longPromotionLabel") or "").strip() or None
    start_d = parse_hanos_promo_date(pr.get("promotionFromDate"), is_end=False)
    end_d = parse_hanos_promo_date(pr.get("promotionToDate"), is_end=True)

    is_future = bool(start_d and start_d > today_nl)
    is_expired = bool(end_d and end_d < today_nl)

    val_incl = ex_to_incl_btw(val_ex, vat_rate)
    old_incl = ex_to_incl_btw(old_ex, vat_rate) if has_direct_drop and old_ex is not None else None

    # Default (no active single-bottle price drop)
    regular_ex = old_ex if (has_direct_drop and old_ex is not None) else val_ex
    regular_incl = old_incl if old_incl is not None else val_incl

    price_ex = regular_ex
    price_eur = regular_incl
    price_was_eur: float | None = None
    is_offer = False
    discount_desc: str | None = None
    bonus_start: str | None = None
    bonus_end: str | None = None
    upcoming_bonus: dict[str, Any] | None = None

    if has_direct_drop:
        if is_future:
            upcoming_bonus = {
                "price_eur": val_incl,
                "price_ex_btw_eur": round(val_ex, 2),
                "start_date": start_d,
                "end_date": end_d,
                "discount_desc": promo_label or "Actie",
                "is_multibuy": False,
                "min_qualifying_qty": 1,
                "multibuy_effective_unit_eur": None,
            }
        elif not is_expired:
            price_ex = val_ex
            price_eur = val_incl
            price_was_eur = regular_incl
            is_offer = True
            discount_desc = promo_label or "Actie"
            bonus_start = start_d
            bonus_end = end_d

    # Parse dynamic quantity tiers (staffel / collo multi-buy discounts)
    tiers: list[tuple[int, float]] = []
    for entry in pr.get("dynamic") or []:
        if not isinstance(entry, dict):
            continue
        k = entry.get("key") or {}
        v = entry.get("value") or {}
        qty_raw = k.get("value")
        tier_ex_raw = v.get("value")
        if qty_raw is None or tier_ex_raw is None:
            continue
        try:
            qty = int(round(float(qty_raw)))
            tier_ex = float(tier_ex_raw)
        except (TypeError, ValueError):
            continue
        if qty > 1 and 0 < tier_ex < price_ex:
            tiers.append((qty, tier_ex))

    is_multibuy = False
    min_qualifying_qty = 1
    multibuy_desc: str | None = None
    multibuy_eff_incl: float | None = None
    if tiers:
        tiers.sort(key=lambda t: t[0])
        min_qualifying_qty, best_tier_ex = tiers[0]
        multibuy_eff_incl = ex_to_incl_btw(best_tier_ex, vat_rate)
        is_multibuy = True
        multibuy_desc = f"vanaf {min_qualifying_qty} stuks €{multibuy_eff_incl:.2f}/st"
        if not discount_desc:
            discount_desc = multibuy_desc
        if not bonus_start and start_d and not is_future and not is_expired:
            bonus_start = start_d
            bonus_end = end_d

    return {
        "price_eur": price_eur,
        "regular_price_eur": regular_incl,
        "price_was_eur": price_was_eur,
        "is_offer": is_offer,
        "is_multibuy": is_multibuy,
        "min_qualifying_qty": min_qualifying_qty,
        "multibuy_desc": multibuy_desc,
        "multibuy_effective_unit_eur": multibuy_eff_incl,
        "discount_desc": discount_desc,
        "bonus_start_date": bonus_start,
        "bonus_end_date": bonus_end,
        "upcoming_bonus": upcoming_bonus,
    }


def fetch_hanos_wines() -> list[dict[str, Any]]:
    categories = WINE_CATEGORIES + FORTIFIED_CATEGORIES

    hits_by_code: dict[str, dict[str, Any]] = {}
    hint_by_code: dict[str, tuple[str | None, str]] = {}

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(10, len(categories))) as ex:
        cat_results = list(ex.map(lambda c: crawl_algolia_category(c[2], c[3]), categories))

    for (wtype_hint, label, _facet_val, _part_country), hits in zip(categories, cat_results):
        for h in hits:
            code = str(h.get("code") or "").strip()
            if not code:
                continue
            if code not in hits_by_code:
                hits_by_code[code] = h
                hint_by_code[code] = (wtype_hint, label)

    all_codes = sorted(hits_by_code)
    prices_by_code = fetch_all_prices(all_codes)

    today_nl = amsterdam_today()
    records: list[dict[str, Any]] = []

    for code in all_codes:
        hit = hits_by_code[code]
        title = (hit.get("name") or "").strip()
        if not title:
            continue
        if NON_WINE_TITLE_RE.search(title):
            continue

        size_display, vol_ml, is_multipack = parse_hanos_volume(hit)
        # Skip non-beverage items with unit "stuks" and no liquid volume
        if (hit.get("contentUnit") or "").lower() == "stuks" and vol_ml is None:
            continue

        price_item = prices_by_code.get(code)
        if not price_item:
            continue

        wtype_hint, cat_label = hint_by_code[code]
        category, subs = extract_hanos_subcategories(hit, cat_label)
        is_af = detect_alcohol_free(title, subs) or (cat_label == "Alcoholvrije wijn")
        vat_rate = 0.09 if is_af else 0.21

        pricing = extract_hanos_pricing(price_item, vat_rate, today_nl)
        if not pricing:
            continue

        if wtype_hint in ("red", "white", "rose", "sparkling", "fortified", "dessert"):
            wtype = wtype_hint
            if wtype == "dessert" and re.search(r"\bdry\b", title, re.IGNORECASE):
                wtype = "white"
        else:
            # Grand Cru's and other untyped categories: avoid false "rose" match on "Montrose"
            if re.search(r"\b(montrose|brunello|barolo|barbaresco|pauillac|margaux|pomerol|saint[- ]emilion)\b", title, re.IGNORECASE):
                wtype = "red"
            else:
                wtype = infer_wine_type(category, subs, title)

        records.append(
            {
                "store": "hanos",
                "sku": code,
                "title": title,
                "brand": extract_hanos_brand(hit),
                "category": category,
                "wine_type": wtype,
                "is_alcohol_free": is_af,
                "is_multipack": is_multipack,
                "size": size_display,
                "volume_ml": vol_ml,
                "in_stock": not price_item.get("nonOrderableProduct"),
                "price_eur": pricing["price_eur"],
                "regular_price_eur": pricing["regular_price_eur"],
                "price_was_eur": pricing["price_was_eur"],
                "is_offer": pricing["is_offer"],
                "is_multibuy": pricing["is_multibuy"],
                "min_qualifying_qty": pricing["min_qualifying_qty"],
                "multibuy_desc": pricing["multibuy_desc"],
                "multibuy_effective_unit_eur": pricing["multibuy_effective_unit_eur"],
                "discount_desc": pricing["discount_desc"],
                "bonus_start_date": pricing["bonus_start_date"],
                "bonus_end_date": pricing["bonus_end_date"],
                "upcoming_bonus": pricing["upcoming_bonus"],
                "country": extract_hanos_country(hit),
                "image_url": extract_hanos_image(hit),
                "product_url": build_hanos_product_url(hit, code),
            }
        )

    return records
