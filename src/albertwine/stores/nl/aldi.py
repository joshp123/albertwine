#!/usr/bin/env python3
"""Aldi NL wine catalogue & promo collector (aldi.nl + De Grote Hamersma merge).

Pulls two public, no-login data sources for Aldi NL:
  1. aldi.nl Next.js SSR catalogue (`algoliaState.initialResults`) across all wine
     categories (Rode wijn, Witte wijn, Rosé, Mousserende wijn, Alcoholvrije wijn,
     Bekroonde topwijnen, Feestelijke wijnen) + fortified wines (Port/Sherry/Vermouth)
     from Mixdranken, aperitieven en likeuren + current & next-week `/aanbiedingen`
     offers (`OFFER_GET` `algoliaDataMap`).
  2. De Grote Hamersma (`_sfm_search_salespoints=Aldi`, both `/wijn` and `/alcoholvrij`):
     enriches matching aldi.nl bottles with exact tasting dates, Hamersma scores &
     Sterwijn flags, vintages, ABV, regions, grapes, and tasting notes, and preserves
     additional Aldi NL wines reviewed on Hamersma (seasonal / rotating in-store picks)
     that are not currently listed on aldi.nl.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from albertwine.stores.common import (  # noqa: E402
    AMSTERDAM_TZ,
    amsterdam_today,
    atomic_write_json,
    connect_store_db,
    detect_alcohol_free,
    finish_sync_run,
    http_request,
    infer_wine_type,
    parse_multibuy_mechanic,
    parse_volume_ml,
    save_store_snapshot,
    start_sync_run,
    strip_private_fields,
    summarize_records,
)
from albertwine.stores.nl.lidl import (  # noqa: E402
    discover_hamersma_cards,
    fetch_hamersma_catalogue,
    match_tokens,
    normalize_match_text,
    parse_hamersma_text_score,
)

DEFAULT_STORES_DB = os.environ.get(
    "STORES_DB", str(Path(os.environ.get("ALBERTWINE_DATA", "data")) / ".cache" / "stores.sqlite")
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
ALDI_OFFERS_NEXT_PAGE = "/aanbiedingen-volgende-week.html"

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


def _extract_next_data(html: str) -> dict[str, Any]:
    m = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', html, re.S)
    if not m:
        raise RuntimeError("Could not locate __NEXT_DATA__ JSON on aldi.nl page")
    return json.loads(m.group(1))


def _ts_to_nl_date(ts: int | float | None) -> str | None:
    if not ts or ts > 32503680000:  # ignore sentinel dates like year 2099
        return None
    try:
        dt = datetime.fromtimestamp(float(ts), tz=AMSTERDAM_TZ)
        if dt.year >= 2090:
            return None
        return dt.strftime("%Y-%m-%d")
    except (ValueError, OSError, OverflowError):
        return None


def _parse_aldi_long_desc(long_desc: str | None) -> dict[str, Any]:
    """Parse Aldi NL markdown-like bullet list in longDescription."""
    out: dict[str, Any] = {
        "color": None,
        "taste_profile": None,
        "grapes": [],
        "country": None,
        "region": None,
        "abv": None,
        "hamersma_text": None,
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
        elif k in ("smaakprofiel", "smaak"):
            out["taste_profile"] = v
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
        elif "bekroond" in k or "hamersma" in v.lower():
            if "hamersma" in v.lower():
                out["hamersma_text"] = v
    return out


def _extract_aldi_primary_image(assets: list[dict[str, Any]] | None) -> str | None:
    if not assets:
        return None
    for a in assets:
        if a.get("type") == "primary" and a.get("url"):
            return a["url"]
    for a in assets:
        if a.get("url") and "NIX18" not in a["url"]:
            return a["url"]
    return None


def _extract_aldi_seal_hamersma(assets: list[dict[str, Any]] | None) -> str | None:
    """Extract Hamersma score hint from Aldi seal asset URL (e.g. Hamersma_zegel_8min -> '8-')."""
    if not assets:
        return None
    for a in assets:
        u = str(a.get("url") or "")
        m = re.search(r"Hamersma_zegel_([0-9a-zA-Z_+.-]+)", u, re.I)
        if m:
            tok = m.group(1).lower()
            tok = tok.replace("min", "-").replace("plus", "+").replace("_", ",")
            return tok
    return None


def _fetch_aldi_category_hits(path: str) -> tuple[list[dict[str, Any]], int]:
    html = http_request(ALDI_BASE + path, timeout=25).decode("utf-8", errors="replace")
    nd = _extract_next_data(html)
    pp = nd.get("props", {}).get("pageProps", {})
    ir = (pp.get("algoliaState") or {}).get("initialResults") or {}
    hits: list[dict[str, Any]] = []
    nb_hits = 0
    for _idx, val in ir.items():
        results = val.get("results") or []
        if results:
            res = results[0]
            nb_hits = max(nb_hits, int(res.get("nbHits") or 0))
            hits.extend(res.get("hits") or [])
    return hits, nb_hits


def _fetch_aldi_offer_wines(path: str) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """Parse Aldi's current or next-week offers page and return wine offer entries keyed by objectID."""
    html = http_request(ALDI_BASE + path, timeout=25).decode("utf-8", errors="replace")
    nd = _extract_next_data(html)
    pp = nd.get("props", {}).get("pageProps", {})
    api_raw = pp.get("apiData")
    api_entries = json.loads(api_raw) if isinstance(api_raw, str) else (api_raw or [])

    offers: dict[str, dict[str, Any]] = {}
    window_meta: dict[str, Any] = {"path": path, "total_offers": 0, "wine_offers": 0}
    for entry in api_entries:
        if not isinstance(entry, list) or len(entry) < 2 or entry[0] != "OFFER_GET":
            continue
        res = entry[1].get("res") or {}
        dm = res.get("algoliaDataMap") or {}
        window_meta["total_offers"] = len(dm)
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
        window_meta["wine_offers"] = len(offers)
    return offers, window_meta


def _normalize_aldi_hit(
    hit: dict[str, Any],
    *,
    subcategories: list[str],
    wine_type_hint: str | None,
    today_nl: str,
    offer_override: dict[str, Any] | None = None,
    upcoming_offer: dict[str, Any] | None = None,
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
    promo_price_eur = None
    price_was_eur = None
    is_offer = False
    discount_desc = None
    bonus_start = None
    bonus_end = None
    bonus_period_desc = None
    upcoming_bonus = None

    if is_mb:
        # For multibuy offers like "2 VOOR €7.98", emit effective per-bottle price cleanly if it's a future offer
        if is_future:
            upcoming_bonus = {
                "price_eur": mb_eff or price_val,
                "bundle_price_eur": price_val,
                "start_date": valid_from,
                "end_date": valid_until,
                "discount_desc": mb_desc or promo_tag,
                "is_multibuy": True,
                "min_qualifying_qty": min_qty,
                "multibuy_effective_unit_eur": mb_eff,
            }
            price_eur = mb_eff or price_val
            regular_price = mb_eff or price_val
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
            if valid_from and valid_until:
                bonus_period_desc = f"{valid_from} t/m {valid_until}"
    elif strike_val and strike_val > price_val:
        if is_active_window:
            promo_price_eur = price_val
            price_was_eur = strike_val
            is_offer = True
            discount_desc = promo_tag or "ACTIE"
            bonus_start = valid_from
            bonus_end = valid_until
            if valid_from and valid_until:
                bonus_period_desc = f"{valid_from} t/m {valid_until}"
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
    elif offer_override and is_future:
        # Promo-only wine appearing in next week's offers without strikePrice
        upcoming_bonus = {
            "price_eur": price_val,
            "start_date": valid_from,
            "end_date": valid_until,
            "discount_desc": promo_tag or "ALDI Aanbieding",
            "is_multibuy": False,
            "min_qualifying_qty": 1,
            "multibuy_effective_unit_eur": None,
        }

    # Attach explicit next-week offer if matched onto an existing regular catalogue item
    if upcoming_offer and not upcoming_bonus:
        u_hit = upcoming_offer["hit"]
        u_cp = u_hit.get("currentPrice") or {}
        u_price = round(float(u_cp.get("priceValue") or 0), 2)
        u_ptl = u_cp.get("priceTagLabels") or {}
        u_tag = " ".join(str(u_ptl.get(k) or "").strip() for k in ("promoText1", "promoText2") if u_ptl.get(k)).strip()
        if u_price > 0:
            u_is_mb = False
            u_qty = 1
            u_eff = None
            u_desc = u_tag or "ALDI Aanbieding"
            m_uv = re.search(r"\b(\d+)\s+voor\b", u_tag, re.I)
            if m_uv:
                q = int(m_uv.group(1))
                if q > 1:
                    u_is_mb = True
                    u_qty = q
                    u_eff = round(u_price / q, 2)
                    u_desc = f"{q} voor €{u_price:.2f}"
            upcoming_bonus = {
                "price_eur": u_eff or u_price,
                "start_date": upcoming_offer.get("cat_start_date") or _ts_to_nl_date(u_cp.get("validFrom")),
                "end_date": upcoming_offer.get("cat_end_date") or _ts_to_nl_date(u_cp.get("validUntil")),
                "discount_desc": u_desc,
                "is_multibuy": u_is_mb,
                "min_qualifying_qty": u_qty,
                "multibuy_effective_unit_eur": u_eff,
            }
            if u_is_mb:
                upcoming_bonus["bundle_price_eur"] = u_price

    sales_unit = (hit.get("salesUnit") or "").strip() or None
    vol_ml, is_multipack = parse_volume_ml(sales_unit, title)
    if vol_ml is None:
        # Check basePrice ratio if available (e.g. priceValue 4.99 / basePriceValue 6.65 per l -> 750ml)
        bp = cp.get("basePrice") or []
        if bp and bp[0].get("basePriceScale") == "l" and bp[0].get("basePriceValue"):
            est = round(price_val / float(bp[0]["basePriceValue"]) * 1000.0)
            if 150 <= est <= 5000:
                vol_ml = int(round(est / 5.0) * 5)
    is_standard_75cl = bool(vol_ml is not None and 700 <= vol_ml <= 760 and not is_multipack)
    price_per_75cl = round(price_eur * 750.0 / vol_ml, 2) if vol_ml else None
    price_per_liter = round(price_eur * 1000.0 / vol_ml, 2) if vol_ml else None

    parsed_desc = _parse_aldi_long_desc(hit.get("longDescription"))
    # Parse Hamersma badge from Aldi's own description/seals as baseline before Hamersma merge
    h_text = parsed_desc["hamersma_text"] or _extract_aldi_seal_hamersma(hit.get("assets"))
    h_score, h_label, h_ster = parse_hamersma_text_score(h_text)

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
    origin = f"{country} / {region}" if (country and region) else (country or region)

    slug = hit.get("productSlug")
    product_url = f"{ALDI_BASE}/product/{slug}.html" if slug else None
    hc = hit.get("hierarchicalCategories") or {}
    lvl1 = (hc.get("lvl1") or [None])[0]
    category = lvl1.replace(" > ", " / ") if isinstance(lvl1, str) else (f"Wijn / {cats[0]}" if cats else "Wijn")

    return {
        "store": "aldi",
        "sku": oid,
        "title": title,
        "brand": None,
        "category": category,
        "subcategories": cats,
        "wine_type": wtype,
        "is_alcohol_free": is_af,
        "is_multipack": is_multipack,
        "size": sales_unit,
        "volume_ml": vol_ml,
        "is_standard_75cl": is_standard_75cl,
        "in_stock": bool(hit.get("isAvailable", True)),
        "availability": "AVAILABLE" if hit.get("isAvailable", True) else "OUT_OF_STOCK",
        "price_eur": price_eur,
        "regular_price_eur": regular_price,
        "promo_price_eur": promo_price_eur,
        "price_was_eur": price_was_eur,
        "price_per_75cl_eur": price_per_75cl,
        "price_per_liter_eur": price_per_liter,
        "is_offer": is_offer,
        "is_multibuy": is_mb,
        "min_qualifying_qty": min_qty if is_mb else 1,
        "multibuy_desc": mb_desc,
        "multibuy_effective_unit_eur": mb_eff if is_mb else None,
        "discount_desc": discount_desc,
        "bonus_start_date": bonus_start,
        "bonus_end_date": bonus_end,
        "bonus_period_desc": bonus_period_desc,
        "upcoming_bonus": upcoming_bonus,
        "ean": None,
        "abv": parsed_desc["abv"],
        "origin": origin,
        "country": country,
        "region": region,
        "vintage": None,
        "grapes": parsed_desc["grapes"],
        "taste_profile": parsed_desc["taste_profile"],
        "hamersma_score": h_score,
        "hamersma_score_label": h_label,
        "hamersma_sterwijn": h_ster,
        "tasted_date": None,
        "hamersma_url": None,
        "tasting_note": hit.get("shortDescription"),
        "source": "aldi_nl",
        "in_online_catalogue": True,
        "image_url": _extract_aldi_primary_image(hit.get("assets")),
        "product_url": product_url,
        "_raw": {
            "aldi_hit": hit,
            "offer_override": offer_override,
            "upcoming_offer": upcoming_offer,
        },
    }


def _score_aldi_hamersma_match(aldi_rec: dict[str, Any], h_rec: dict[str, Any]) -> float:
    """Conservatively match an aldi.nl wine to a De Grote Hamersma Aldi review."""
    if aldi_rec["is_alcohol_free"] != h_rec["is_alcohol_free"]:
        return 0.0
    if (
        aldi_rec["wine_type"] not in ("other",)
        and h_rec["wine_type"] not in ("other",)
        and aldi_rec["wine_type"] != h_rec["wine_type"]
    ):
        return 0.0

    at = match_tokens(aldi_rec["title"])
    ht = match_tokens(h_rec["title"])
    if not at or not ht:
        return 0.0

    a_norm = normalize_match_text(aldi_rec["title"])
    h_norm = normalize_match_text(h_rec["title"])
    if a_norm == h_norm:
        return 1.0

    inter = at & ht
    if not inter:
        return 0.0

    cov_a = len(inter) / len(at)
    cov_h = len(inter) / len(ht)
    jaccard = len(inter) / len(at | ht)

    # Require either strong overlap (>=2 shared tokens & decent coverage) or exact distinctive single-brand match
    if len(inter) >= 2 and (cov_a >= 0.65 or cov_h >= 0.65 or jaccard >= 0.55):
        price_diff = abs(aldi_rec["regular_price_eur"] - h_rec["regular_price_eur"])
        price_bonus = 0.10 if price_diff <= 1.25 else (-0.15 if price_diff > 4.0 else 0.0)
        return round(0.45 * cov_a + 0.45 * cov_h + price_bonus, 4)
    return 0.0


def fetch_aldi_wines(
    *,
    workers: int = 12,
    delay: float = 0.0,
    include_fortified: bool = True,
    skip_hamersma: bool = False,
    include_hamersma_only: bool = False,
    cached_records: dict[str, dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Pull complete Aldi NL wine catalogue from aldi.nl + De Grote Hamersma concurrently."""
    today_nl = amsterdam_today()

    # Fetch all aldi.nl pages (categories, fortified, current/next offers) and Hamersma in parallel
    cat_paths = [p for p, _lbl, _hint in ALDI_WINE_PAGES]
    if include_fortified:
        cat_paths.append(ALDI_FORTIFIED_PAGE)

    def _safe_next_offers() -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
        try:
            return _fetch_aldi_offer_wines(ALDI_OFFERS_NEXT_PAGE)
        except Exception as exc:
            return {}, {"path": ALDI_OFFERS_NEXT_PAGE, "error": str(exc)}

    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(workers, len(cat_paths) + 3))) as pool:
        cat_futs = {path: pool.submit(_fetch_aldi_category_hits, path) for path in cat_paths}
        cur_off_fut = pool.submit(_fetch_aldi_offer_wines, ALDI_OFFERS_CURRENT_PAGE)
        next_off_fut = pool.submit(_safe_next_offers)
        ham_cards_fut = (
            pool.submit(discover_hamersma_cards, "Aldi", True)
            if (not skip_hamersma and cached_records)
            else None
        )
        ham_fut = (
            pool.submit(
                fetch_hamersma_catalogue,
                "Aldi",
                store_key="aldi",
                workers=workers,
                delay=delay,
                include_alcohol_free=True,
                cached_records=cached_records,
            )
            if (not skip_hamersma and not cached_records)
            else None
        )

        # 1. Merge aldi.nl wine categories in deterministic order
        hits_by_oid: dict[str, dict[str, Any]] = {}
        subs_by_oid: dict[str, list[str]] = {}
        hint_by_oid: dict[str, str | None] = {}
        reported_by_page: dict[str, dict[str, int]] = {}

        for path, label, wtype_hint in ALDI_WINE_PAGES:
            hits, nb_hits = cat_futs[path].result()
            reported_by_page[label] = {"nbHits": nb_hits, "fetched": len(hits)}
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

        if include_fortified:
            f_hits, f_nb = cat_futs[ALDI_FORTIFIED_PAGE].result()
            kept_f = 0
            for h in f_hits:
                nm = str(h.get("name") or "")
                if not FORTIFIED_INCLUDE_RE.search(nm):
                    continue
                oid = str(h.get("objectID") or "").strip()
                if not oid:
                    continue
                kept_f += 1
                hits_by_oid.setdefault(oid, h)
                lst = subs_by_oid.setdefault(oid, [])
                if "Port, Sherry & Vermouth" not in lst:
                    lst.append("Port, Sherry & Vermouth")
                if not hint_by_oid.get(oid):
                    hint_by_oid[oid] = "fortified" if not re.search(r"vruchtenwijn|gl[uü]hwein", nm, re.I) else "other"
            reported_by_page["Fortified (filtered)"] = {"nbHits": f_nb, "kept": kept_f}

        # 2. Current & next-week offers
        cur_offers, cur_offer_meta = cur_off_fut.result()
        next_offers, next_offer_meta = next_off_fut.result()

        ham_cards = ham_cards_fut.result() if ham_cards_fut is not None else None
        hamersma_records: list[dict[str, Any]] = []
        hamersma_meta: dict[str, Any] = {"skipped": skip_hamersma}
        if ham_fut is not None:
            hamersma_records, hamersma_meta = ham_fut.result()

    # Add offer-only wines (e.g. promotional/seasonal wines not in permanent /producten/wijn/).
    # For Aldi multi-variant promo cards whose objectID is '9' + an existing regular SKU,
    # map next-week promos onto the base SKU (and skip duplicating an already-priced current promo).
    upcoming_by_oid: dict[str, dict[str, Any]] = dict(next_offers)
    offer_only_oids: set[str] = set()
    for oid, off in list(cur_offers.items()) + list(next_offers.items()):
        if oid in hits_by_oid:
            continue
        if oid.startswith("9") and len(oid) >= 7 and oid[1:] in hits_by_oid:
            base_oid = oid[1:]
            if oid in next_offers and base_oid not in upcoming_by_oid:
                upcoming_by_oid[base_oid] = off
            continue
        hits_by_oid[oid] = off["hit"]
        subs_by_oid.setdefault(oid, []).append("Aanbieding")
        offer_only_oids.add(oid)

    # Normalize all aldi.nl records
    aldi_records: list[dict[str, Any]] = []
    for oid in sorted(hits_by_oid):
        hit = hits_by_oid[oid]
        rec = _normalize_aldi_hit(
            hit,
            subcategories=subs_by_oid.get(oid, []),
            wine_type_hint=hint_by_oid.get(oid),
            today_nl=today_nl,
            offer_override=cur_offers.get(oid) or (next_offers.get(oid) if oid in offer_only_oids else None),
            upcoming_offer=upcoming_by_oid.get(oid) if oid not in offer_only_oids else None,
        )
        if rec is not None:
            aldi_records.append(rec)

    # When cached_records exist, reuse static Hamersma enrichment for unchanged aldi.nl wines
    # and skip re-fetching Hamersma detail pages whose listing card already matches a cached aldi.nl wine.
    used_aldi_skus: set[str] = set()
    if ham_cards is not None and cached_records:
        cached_aldi_recs: list[dict[str, Any]] = []
        for a_rec in aldi_records:
            prev = cached_records.get(a_rec["sku"])
            if prev is not None and prev.get("title") == a_rec.get("title"):
                if a_rec.get("abv") is None and prev.get("abv") is not None:
                    a_rec["abv"] = prev["abv"]
                if not a_rec.get("country") and prev.get("country"):
                    a_rec["country"] = prev["country"]
                if not a_rec.get("region") and prev.get("region"):
                    a_rec["region"] = prev["region"]
                if not a_rec.get("grapes") and prev.get("grape"):
                    a_rec["grapes"] = [g.strip() for g in str(prev["grape"]).split(",") if g.strip()]
                if not a_rec.get("brand") and prev.get("brand"):
                    a_rec["brand"] = prev["brand"]
                if a_rec.get("wine_type") == "other" and prev.get("wine_type") not in (None, "other"):
                    a_rec["wine_type"] = prev["wine_type"]
                cached_aldi_recs.append(a_rec)

        skip_urls: set[str] = set()
        def _card_post_id(c: dict[str, Any]) -> int:
            m = re.search(r"/(\d+)/[^/]+/?$", c["url"])
            return int(m.group(1)) if m else 0

        for card in sorted(ham_cards, key=_card_post_id, reverse=True):
            if not card.get("title") or card.get("regular_price_eur") is None:
                continue
            m_id = re.search(r"/(\d+)/[^/]+/?$", card["url"])
            if m_id and f"dgh-{m_id.group(1)}" in cached_records:
                continue
            best_sku: str | None = None
            best_sc = 0.0
            for a_rec in cached_aldi_recs:
                if a_rec["sku"] in used_aldi_skus:
                    continue
                sc = _score_aldi_hamersma_match(a_rec, card)
                if sc > best_sc:
                    best_sc = sc
                    best_sku = a_rec["sku"]
            if best_sku is not None and best_sc >= 0.72:
                used_aldi_skus.add(best_sku)
                skip_urls.add(card["url"])

        hamersma_records, hamersma_meta = fetch_hamersma_catalogue(
            "Aldi",
            store_key="aldi",
            workers=workers,
            delay=delay,
            include_alcohol_free=True,
            cached_records=cached_records,
            url_pairs=[(c["url"], bool(c["is_af"])) for c in ham_cards],
            skip_urls=skip_urls,
        )

    # Merge De Grote Hamersma Aldi NL wines
    hamersma_matched = 0
    hamersma_only_records: list[dict[str, Any]] = []

    if not skip_hamersma:
        matched_aldi_skus: set[str] = set(used_aldi_skus)
        for h_rec in hamersma_records:
            best_aldi = None
            best_sc = 0.0
            for a_rec in aldi_records:
                if a_rec["sku"] in matched_aldi_skus:
                    continue
                sc = _score_aldi_hamersma_match(a_rec, h_rec)
                if sc > best_sc:
                    best_sc = sc
                    best_aldi = a_rec
            if best_aldi is not None and best_sc >= 0.72:
                matched_aldi_skus.add(best_aldi["sku"])
                hamersma_matched += 1
                best_aldi["source"] = "aldi_nl+hamersma"
                # Prefer Hamersma's detailed score/sterwijn/tasted_date/vintage/ABV/region/grapes/note
                if h_rec.get("hamersma_score") is not None:
                    best_aldi["hamersma_score"] = h_rec["hamersma_score"]
                    best_aldi["hamersma_score_label"] = h_rec["hamersma_score_label"]
                    best_aldi["hamersma_sterwijn"] = h_rec["hamersma_sterwijn"]
                if best_aldi["wine_type"] == "other" and h_rec.get("wine_type") not in (None, "other"):
                    best_aldi["wine_type"] = h_rec["wine_type"]
                best_aldi["tasted_date"] = h_rec.get("tasted_date")
                best_aldi["hamersma_url"] = h_rec.get("hamersma_url")
                if h_rec.get("vintage"):
                    best_aldi["vintage"] = h_rec["vintage"]
                if h_rec.get("abv") is not None and best_aldi.get("abv") is None:
                    best_aldi["abv"] = h_rec["abv"]
                if h_rec.get("grapes") and not best_aldi.get("grapes"):
                    best_aldi["grapes"] = h_rec["grapes"]
                if h_rec.get("region") and not best_aldi.get("region"):
                    best_aldi["region"] = h_rec["region"]
                    if best_aldi.get("country"):
                        best_aldi["origin"] = f"{best_aldi['country']} / {h_rec['region']}"
                    else:
                        best_aldi["origin"] = h_rec.get("origin")
                if h_rec.get("brand") and not best_aldi.get("brand"):
                    best_aldi["brand"] = h_rec["brand"]
                if h_rec.get("tasting_note"):
                    best_aldi["hamersma_tasting_note"] = h_rec["tasting_note"]
                if isinstance(best_aldi.get("_raw"), dict):
                    best_aldi["_raw"]["hamersma_match_score"] = best_sc
                    best_aldi["_raw"]["hamersma_post_id"] = (h_rec.get("_raw") or {}).get("hamersma_post_id")
            else:
                h_rec["in_online_catalogue"] = False
                hamersma_only_records.append(h_rec)

    merged = aldi_records + (hamersma_only_records if include_hamersma_only else [])
    merged.sort(
        key=lambda r: (
            1 if r.get("in_online_catalogue") else 0,
            1 if r.get("is_offer") else 0,
            1 if r.get("upcoming_bonus") else 0,
            r.get("hamersma_score") or 0.0,
            r.get("tasted_date") or "",
        ),
        reverse=True,
    )

    meta = {
        "aldi_nl_pages": reported_by_page,
        "offers_current": cur_offer_meta,
        "offers_next": next_offer_meta,
        "hamersma": hamersma_meta,
        "counts": {
            "aldi_nl_wines": len(aldi_records),
            "aldi_nl_offer_only_wines": len(offer_only_oids),
            "hamersma_wines": len(hamersma_records),
            "hamersma_matched_to_aldi_nl": hamersma_matched,
            "hamersma_only_wines": len(hamersma_only_records),
            "merged_total_wines": len(merged),
        },
    }
    return merged, meta


def main() -> None:
    p = argparse.ArgumentParser(description="Sync Aldi NL wine catalogue & promos")
    p.add_argument("--db", default=DEFAULT_STORES_DB, help="SQLite DB path (empty to skip DB write)")
    p.add_argument("--json-out", help="Optional path to write clean normalized JSON")
    p.add_argument("--workers", type=int, default=8, help="Concurrent workers for Hamersma detail pages")
    p.add_argument("--delay", type=float, default=0.05, help="Per-request polite delay in seconds")
    p.add_argument("--no-fortified", action="store_true", help="Skip Port/Sherry/Vermouth from Mixdranken")
    p.add_argument("--skip-hamersma", action="store_true", help="Skip De Grote Hamersma enrichment")
    p.add_argument("--include-hamersma-only", action="store_true", help="Include Hamersma reviews not on live aldi.nl")
    args = p.parse_args()

    conn = connect_store_db(args.db) if args.db else None
    run_id = start_sync_run(conn, "aldi") if conn else None
    try:
        records, meta = fetch_aldi_wines(
            workers=args.workers,
            delay=args.delay,
            include_fortified=not args.no_fortified,
            skip_hamersma=args.skip_hamersma,
            include_hamersma_only=args.include_hamersma_only,
        )
        obs_added = 0
        if conn and run_id is not None:
            obs_added = save_store_snapshot(conn, run_id=run_id, store="aldi", records=records)
            finish_sync_run(conn, run_id, "ok", len(records), obs_added, meta=meta)

        summary = summarize_records("aldi", records)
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
    except Exception as exc:
        if conn and run_id is not None:
            finish_sync_run(conn, run_id, "error", 0, 0, error=str(exc))
        print(f"ERROR: {exc}", file=sys.stderr)
        raise
    finally:
        if conn:
            conn.close()


if __name__ == "__main__":
    main()
