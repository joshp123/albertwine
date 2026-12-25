"""Aldi NL wine catalogue & promo collector (aldi.nl).

Reads the Next.js SSR catalogue (`algoliaState.initialResults`) of every wine category,
the port, sherry and vermouth in Mixdranken, aperitieven en likeuren, and the current
`/aanbiedingen` offers (`OFFER_GET` `algoliaDataMap`).
"""

from __future__ import annotations

import concurrent.futures
import json
import re
from datetime import datetime
from typing import Any

from albertwine.stores.common import (  # noqa: E402
    AMSTERDAM_TZ,
    amsterdam_today,
    detect_alcohol_free,
    http_request,
    infer_wine_type,
    parse_multibuy_mechanic,
    parse_volume_ml,
)


ALDI_BASE = "https://www.aldi.nl"

ALDI_WINE_PAGES: list[tuple[str, str, str | None]] = [
    # (path, subcategory_label, wine_type_hint)
    ("/producten/wijn/rood.html", "Rode wijn", "red"),
    ("/producten/wijn/wit.html", "Witte wijn", "white"),
    ("/producten/wijn/rose-wijn.html", "Rosé", "rose"),
    ("/producten/wijn/mousserende-wijn.html", "Mousserende wijn", "sparkling"),
    ("/producten/wijn/alcoholvrije-wijn.html", "Alcoholvrije wijn", None),
    ("/producten/wijn/bekroonde-topwijnen.html", "Bekroonde topwijnen", None),
    ("/producten/feestassortiment/feestelijke-wijnen.html", "Feestelijke wijnen", None),
]

ALDI_FORTIFIED_PAGE = "/producten/bier-en-likeuren/mixdranken-aperitieven-en-likeuren.html"
ALDI_OFFERS_CURRENT_PAGE = "/aanbiedingen.html"

FORTIFIED_INCLUDE_RE = re.compile(
    r"\b(port|sherry|vermouth|madeira|marsala|vruchtenwijn|gl[uü]hwein|bisschopswijn)\b",
    re.IGNORECASE,
)

OFFER_WINE_INCLUDE_RE = re.compile(
    r"\b("
    r"wijn|wijnen|prosecco|cava|champagne|spumante|frizzante|cr[eé]mant|"
    r"chardonnay|merlot|sauvignon|cabernet|pinot|primitivo|shiraz|syrah|malbec|"
    r"riesling|verdejo|viognier|pecorino|rioja|chianti|bordeaux|bourgogne|"
    r"chablis|sancerre|amarone|valpolicella|barolo|ros[eé]|gl[uü]hwein|"
    r"port|sherry|vermouth|madeira|pays\s*d[`'’]?oc|alberone|ballaturi"
    r")\b",
    re.IGNORECASE,
)

OFFER_WINE_EXCLUDE_RE = re.compile(
    r"\b(azijn|wijnazijn|balsamico|saus|marinade|glazen|wijnglas|kurkentrekker|"
    r"kaas|worst|salami|ham\b|biefstuk|kotelet|chocolade|jam\b|bier|likeur|whisky|gin\b|rum\b|vodka)\b",
    re.IGNORECASE,
)


def extract_next_data(html: str) -> dict[str, Any]:
    m = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', html, re.S)
    if not m:
        raise RuntimeError("Could not locate __NEXT_DATA__ JSON on aldi.nl page")
    return json.loads(m.group(1))


def _ts_to_nl_date(ts: int | float | None) -> str | None:
    if not ts or ts > 32503680000:  # year 3000, past what fromtimestamp needs to handle
        return None
    dt = datetime.fromtimestamp(ts, tz=AMSTERDAM_TZ)
    return None if dt.year >= 2090 else dt.strftime("%Y-%m-%d")  # 2099 means no end date


def _parse_aldi_long_desc(long_desc: str | None) -> dict[str, Any]:
    """Parse Aldi NL markdown-like bullet list in longDescription."""
    out: dict[str, Any] = {
        "color": None,
        "grapes": [],
        "country": None,
        "region": None,
        "abv": None,
    }
    if not long_desc:
        return out

    for raw_line in long_desc.splitlines():
        line = raw_line.strip().lstrip("*•-").strip()
        if not line or ":" not in line:
            continue
        key, val = line.split(":", 1)
        k = key.strip().lower()
        v = re.sub(r"\s+", " ", val.replace("\xa0", " ")).strip()
        if not v:
            continue
        if k == "kleur":
            out["color"] = v
        elif k in ("druiven", "druif", "druivensoort", "druivenras"):
            out["grapes"] = [g.strip() for g in re.split(r"[,/&]+|\ben\b", v) if g.strip()]
        elif k in ("herkomst", "land"):
            # Sometimes "Frankrijk, Bordeaux" or "Italië"
            parts = [p.strip() for p in re.split(r"[,/-]+", v) if p.strip()]
            if parts:
                out["country"] = parts[0]
                if len(parts) > 1:
                    out["region"] = ", ".join(parts[1:])
        elif k in ("regio", "streek"):
            out["region"] = v
        elif "alcohol" in k:
            m_abv = re.search(r"(\d+(?:[,.]\d+)?)\s*%?", v)
            if m_abv:
                out["abv"] = float(m_abv.group(1).replace(",", "."))
    return out


def extract_aldi_primary_image(assets: list[dict[str, Any]] | None) -> str | None:
    if not assets:
        return None
    for a in assets:
        if a.get("type") == "primary" and a.get("url"):
            return a["url"]
    for a in assets:
        if a.get("url") and "NIX18" not in a["url"]:
            return a["url"]
    return None


def fetch_aldi_category_hits(path: str) -> list[dict[str, Any]]:
    html = http_request(ALDI_BASE + path, timeout=25).decode("utf-8", errors="replace")
    nd = extract_next_data(html)
    pp = nd.get("props", {}).get("pageProps", {})
    ir = (pp.get("algoliaState") or {}).get("initialResults") or {}
    hits: list[dict[str, Any]] = []
    for val in ir.values():
        results = val.get("results") or []
        if results:
            hits.extend(results[0].get("hits") or [])
    return hits


def _fetch_aldi_offer_wines() -> dict[str, dict[str, Any]]:
    """Parse Aldi's current offers page and return wine offer entries keyed by objectID."""
    html = http_request(ALDI_BASE + ALDI_OFFERS_CURRENT_PAGE, timeout=25).decode("utf-8", errors="replace")
    nd = extract_next_data(html)
    pp = nd.get("props", {}).get("pageProps", {})
    api_raw = pp.get("apiData")
    api_entries = json.loads(api_raw) if isinstance(api_raw, str) else (api_raw or [])

    offers: dict[str, dict[str, Any]] = {}
    for entry in api_entries:
        if not isinstance(entry, list) or len(entry) < 2 or entry[0] != "OFFER_GET":
            continue
        res = entry[1].get("res") or {}
        dm = res.get("algoliaDataMap") or {}
        # Map category item -> start/end dates
        date_by_oid: dict[str, tuple[str | None, str | None]] = {}
        for cat in res.get("categories") or []:
            c_start = cat.get("startDate")
            c_end = cat.get("endDate")
            cat_str = json.dumps(cat)
            for oid in dm:
                if f'"{oid}"' in cat_str:
                    date_by_oid[oid] = (c_start, c_end)

        for oid, item in dm.items():
            name = str(item.get("name") or "")
            cats = " ".join(item.get("categoryIDs") or [])
            hc = json.dumps(item.get("hierarchicalCategories") or {})
            hay = f"{name} {cats} {hc}"
            if OFFER_WINE_EXCLUDE_RE.search(name):
                continue
            is_wine_cat = any(k in (cats + " " + hc).lower() for k in ("wijn", "mousserend", "feestwijnen"))
            if is_wine_cat or OFFER_WINE_INCLUDE_RE.search(hay):
                c_start, c_end = date_by_oid.get(oid, (None, None))
                offers[str(oid)] = {
                    "hit": item,
                    "cat_start_date": c_start,
                    "cat_end_date": c_end,
                }
    return offers


def _normalize_aldi_hit(
    hit: dict[str, Any],
    *,
    subcategories: list[str],
    wine_type_hint: str | None,
    today_nl: str,
    offer_override: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    oid = str(hit.get("objectID") or "").strip()
    title = str(hit.get("name") or "").strip()
    if not oid or not title:
        return None

    cp = hit.get("currentPrice") or {}
    if offer_override and offer_override.get("hit", {}).get("currentPrice"):
        cp = offer_override["hit"]["currentPrice"]

    price_val = cp.get("priceValue")
    if price_val is None or float(price_val) <= 0:
        return None
    price_val = round(float(price_val), 2)

    strike_obj = cp.get("strikePrice") or {}
    strike_val = strike_obj.get("strikePriceValue")
    strike_val = round(float(strike_val), 2) if strike_val else None

    ptl = cp.get("priceTagLabels") or {}
    promo_tag = " ".join(
        str(ptl.get(k) or "").strip() for k in ("promoText1", "promoText2", "promoText3") if ptl.get(k)
    ).strip() or None

    valid_from = _ts_to_nl_date(cp.get("validFrom"))
    valid_until = _ts_to_nl_date(cp.get("validUntil"))
    if offer_override:
        valid_from = offer_override.get("cat_start_date") or valid_from
        valid_until = offer_override.get("cat_end_date") or valid_until

    is_future = bool(valid_from and valid_from > today_nl)
    is_expired = bool(valid_until and valid_until < today_nl)
    is_active_window = not is_future and not is_expired

    # Handle "2 VOOR €7.98" style multi-buy tags in Aldi offers
    is_mb = False
    min_qty = 1
    mb_desc = None
    mb_eff = None
    if promo_tag:
        m_n_voor = re.search(r"\b(\d+)\s+voor\b", promo_tag, re.I)
        if m_n_voor:
            qty = int(m_n_voor.group(1))
            if qty > 1:
                is_mb = True
                min_qty = qty
                mb_desc = f"{qty} voor €{price_val:.2f}"
                mb_eff = round(price_val / qty, 2)
        else:
            is_mb, min_qty, mb_eff = parse_multibuy_mechanic(promo_tag, strike_val or price_val)
            if is_mb:
                mb_desc = promo_tag

    regular_price = strike_val if (strike_val and strike_val > price_val) else price_val
    price_eur = price_val
    price_was_eur = None
    is_offer = False
    discount_desc = None
    bonus_start = None
    bonus_end = None
    upcoming_bonus = None

    if is_mb:
        if is_future:
            price_eur = regular_price = strike_val or mb_eff or price_val
            is_mb = False
            min_qty = 1
            mb_desc = None
            mb_eff = None
        elif is_active_window:
            price_eur = mb_eff or price_val
            regular_price = strike_val or price_eur
            discount_desc = mb_desc or promo_tag
            bonus_start = valid_from
            bonus_end = valid_until
    elif strike_val and strike_val > price_val:
        if is_active_window:
            price_was_eur = strike_val
            is_offer = True
            discount_desc = promo_tag or "ACTIE"
            bonus_start = valid_from
            bonus_end = valid_until
        elif is_future:
            price_eur = strike_val
            regular_price = strike_val
            upcoming_bonus = {
                "price_eur": price_val,
                "start_date": valid_from,
                "end_date": valid_until,
                "discount_desc": promo_tag or "ACTIE",
                "is_multibuy": False,
                "min_qualifying_qty": 1,
                "multibuy_effective_unit_eur": None,
            }

    sales_unit = (hit.get("salesUnit") or "").strip() or None
    vol_ml, is_multipack = parse_volume_ml(sales_unit, title)
    if vol_ml is None:
        # Check basePrice ratio if available (e.g. priceValue 4.99 / basePriceValue 6.65 per l -> 750ml)
        bp = cp.get("basePrice") or []
        if bp and bp[0].get("basePriceScale") == "l" and bp[0].get("basePriceValue"):
            est = round(price_val / float(bp[0]["basePriceValue"]) * 1000.0)
            if 150 <= est <= 5000:
                vol_ml = int(round(est / 5.0) * 5)

    parsed_desc = _parse_aldi_long_desc(hit.get("longDescription"))
    cats = list(subcategories)
    if parsed_desc["color"] and parsed_desc["color"] not in cats:
        cats.append(parsed_desc["color"])
    is_af = detect_alcohol_free(title, cats) or "alcoholvrije-wijn" in (hit.get("categoryIDs") or [])

    if wine_type_hint:
        wtype = wine_type_hint
    else:
        wtype = infer_wine_type(None, cats, title)
        if wtype == "other" and parsed_desc["color"]:
            c_low = parsed_desc["color"].lower()
            if "rood" in c_low:
                wtype = "red"
            elif "wit" in c_low:
                wtype = "white"
            elif "ros" in c_low:
                wtype = "rose"
        if wtype == "other" and hit.get("shortDescription"):
            wtype = infer_wine_type(None, cats, hit["shortDescription"])
    # Refine fortified & sparkling from title
    if FORTIFIED_INCLUDE_RE.search(title) and not re.search(r"vruchtenwijn|gl[uü]hwein", title, re.I):
        wtype = "fortified"
    elif wtype in ("white", "rose", "red", "other") and re.search(
        r"\b(prosecco|cava|champagne|spumante|frizzante|cr[eé]mant|sparkling)\b", title, re.I
    ):
        wtype = "sparkling"

    country = parsed_desc["country"]
    region = parsed_desc["region"]

    slug = hit.get("productSlug")
    product_url = f"{ALDI_BASE}/product/{slug}.html" if slug else None
    hc = hit.get("hierarchicalCategories") or {}
    lvl1 = (hc.get("lvl1") or [None])[0]
    category = lvl1.replace(" > ", " / ") if isinstance(lvl1, str) else (f"Wijn / {cats[0]}" if cats else "Wijn")

    return {
        "store": "aldi",
        "sku": oid,
        "title": title,
        "category": category,
        "wine_type": wtype,
        "is_alcohol_free": is_af,
        "is_multipack": is_multipack,
        "size": sales_unit,
        "volume_ml": vol_ml,
        "in_stock": bool(hit.get("isAvailable", True)),
        "price_eur": price_eur,
        "regular_price_eur": regular_price,
        "price_was_eur": price_was_eur,
        "is_offer": is_offer,
        "is_multibuy": is_mb,
        "min_qualifying_qty": min_qty if is_mb else 1,
        "multibuy_desc": mb_desc,
        "multibuy_effective_unit_eur": mb_eff if is_mb else None,
        "discount_desc": discount_desc,
        "bonus_start_date": bonus_start,
        "bonus_end_date": bonus_end,
        "upcoming_bonus": upcoming_bonus,
        "abv": parsed_desc["abv"],
        "grape": ", ".join(parsed_desc["grapes"]) or None,
        "country": country,
        "region": region,
        "image_url": extract_aldi_primary_image(hit.get("assets")),
        "product_url": product_url,
    }


def fetch_aldi_wines() -> list[dict[str, Any]]:
    """Pull the complete Aldi NL wine catalogue from aldi.nl."""
    today_nl = amsterdam_today()

    # Fetch every category page and the current offers in parallel
    cat_paths = [p for p, _lbl, _hint in ALDI_WINE_PAGES] + [ALDI_FORTIFIED_PAGE]

    with concurrent.futures.ThreadPoolExecutor(max_workers=len(cat_paths) + 1) as pool:
        cat_futs = {path: pool.submit(fetch_aldi_category_hits, path) for path in cat_paths}
        cur_off_fut = pool.submit(_fetch_aldi_offer_wines)
        # 1. Merge aldi.nl wine categories in deterministic order
        hits_by_oid: dict[str, dict[str, Any]] = {}
        subs_by_oid: dict[str, list[str]] = {}
        hint_by_oid: dict[str, str | None] = {}

        for path, label, wtype_hint in ALDI_WINE_PAGES:
            hits = cat_futs[path].result()
            for h in hits:
                oid = str(h.get("objectID") or "").strip()
                if not oid:
                    continue
                hits_by_oid.setdefault(oid, h)
                lst = subs_by_oid.setdefault(oid, [])
                if label not in lst:
                    lst.append(label)
                if wtype_hint and not hint_by_oid.get(oid):
                    hint_by_oid[oid] = wtype_hint

        f_hits = cat_futs[ALDI_FORTIFIED_PAGE].result()
        for h in f_hits:
            nm = str(h.get("name") or "")
            if not FORTIFIED_INCLUDE_RE.search(nm):
                continue
            oid = str(h.get("objectID") or "").strip()
            if not oid:
                continue
            hits_by_oid.setdefault(oid, h)
            lst = subs_by_oid.setdefault(oid, [])
            if "Port, Sherry & Vermouth" not in lst:
                lst.append("Port, Sherry & Vermouth")
            if not hint_by_oid.get(oid):
                hint_by_oid[oid] = "fortified" if not re.search(r"vruchtenwijn|gl[uü]hwein", nm, re.I) else "other"

        cur_offers = cur_off_fut.result()

    # Add offer-only wines (e.g. promotional/seasonal wines not in permanent /producten/wijn/).
    # A promo card's objectID can be '9' + the SKU of a wine already listed: skip those.
    for oid, off in cur_offers.items():
        if oid in hits_by_oid or (oid.startswith("9") and len(oid) >= 7 and oid[1:] in hits_by_oid):
            continue
        hits_by_oid[oid] = off["hit"]
        subs_by_oid.setdefault(oid, []).append("Aanbieding")

    # Normalize all aldi.nl records
    aldi_records: list[dict[str, Any]] = []
    for oid in sorted(hits_by_oid):
        hit = hits_by_oid[oid]
        rec = _normalize_aldi_hit(
            hit,
            subcategories=subs_by_oid.get(oid, []),
            wine_type_hint=hint_by_oid.get(oid),
            today_nl=today_nl,
            offer_override=cur_offers.get(oid),
        )
        if rec is not None:
            aldi_records.append(rec)

    return aldi_records
