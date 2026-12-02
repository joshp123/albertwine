#!/usr/bin/env python3
"""Fetch UK beer & cider catalogues from Aldi UK (public JSON API) and Lidl UK (SSR grid JSON).

Written by AI on 2026.11.28 by model gemini 4 neon.
"""

from __future__ import annotations

import argparse
import html as htmllib
import json
import re
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from albertwine.stores.nl.beer import extract_abv_from_text, is_non_beer_noise, make_pack_label, parse_beer_pack

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def http_get(url: str, accept: str = "*/*") -> bytes:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": UA,
            "Accept": accept,
            "Accept-Language": "en-GB,en;q=0.9",
        },
    )
    with urllib.request.urlopen(req, timeout=25) as resp:
        return resp.read()


def detect_af_uk(title: str, category: str = "") -> bool:
    s = f"{title} {category}".lower()
    return bool(
        re.search(
            r"\b0[.,]0%?\b|\b0[.,][1-5]%\b|alcohol[- ]?free|non[- ]?alcoholic|zero alcohol|\bzero\b(?=.*(?:lager|beer|pils|ipa|cider|stout|heineken|peroni|guinness|moretti|corona|stella|carlsberg|becks|madri))",
            s,
        )
    )


def parse_gbp(raw: str | None) -> float | None:
    if not raw:
        return None
    m = re.search(r"£\s*([0-9]+(?:\.[0-9]{1,2})?)", raw)
    return round(float(m.group(1)), 2) if m else None


def is_uk_non_beer(title: str, category: str = "") -> bool:
    if is_non_beer_noise(title, category):
        return True
    tl = (title or "").lower()
    if re.search(
        r"\b(wine|prosecco|champagne|cava|cremant|crémant|sherry|port|vermouth|valpolicella|amarone|primitivo|barolo|chianti|rioja|malbec|sauvignon|chardonnay|pinot|merlot|cabernet|shiraz|syrah|bordeaux|burgundy|chablis|sancerre|doc|docg|igt|aop|aoc|gin|vodka|rum|whisky|whiskey|bourbon|tequila|brandy|liqueur|baileys|aperol|campari|pimm'?s|spritz|cocktail|seltzer|alcopop|wkd|hooch|buzzballz|root beer|tonic|cola|lemonade|sparkling water|hamper|gift set|glassware|pint glass|beer bread|beer batter|battered|steak & ale|steak and ale|pie|pies|sausage|crisps|cheese|chutney|mustard|gravy|sauce|marinade|cake|fudge|shampoo|soap|candle|opener|t-shirt|socks|mug|cooler)\b",
        tl,
    ):
        if "crabbie" in tl:
            return False
        return True
    if "ginger beer" in tl and "crabbie" not in tl and "alcoholic" not in tl:
        return True
    return False


def fetch_aldi_uk(service_point: str = "C091") -> tuple[list[dict[str, Any]], dict[str, Any]]:
    raw_by_sku: dict[str, dict[str, Any]] = {}
    offset = 0
    while True:
        url = (
            "https://asl.api.aldi.co.uk/commerce/v3/product-search"
            f"?currency=GBP&serviceType=walk-in&categoryKey=1588161416978055001"
            f"&limit=30&offset={offset}&sort=relevance&servicePoint={urllib.parse.quote(service_point)}"
        )
        data = json.loads(http_get(url, accept="application/json").decode("utf-8"))
        rows = data.get("data") or []
        for p in rows:
            sku = str(p.get("sku") or "").strip()
            if sku:
                raw_by_sku[sku] = p
        total = ((data.get("meta") or {}).get("pagination") or {}).get("totalCount") or 0
        offset += 30
        if not rows or offset >= total:
            break

    beers: list[dict[str, Any]] = []
    for sku, p in sorted(raw_by_sku.items()):
        if p.get("discontinued"):
            continue
        title = (p.get("name") or "").strip()
        brand = (p.get("brandName") or "").strip() or None
        if not title or is_uk_non_beer(title):
            continue
        price_obj = p.get("price") or {}
        amt = price_obj.get("amountRelevant") or price_obj.get("amount")
        if not amt or amt <= 0:
            continue
        price_gbp = round(float(amt) / 100.0, 2)
        was_gbp = parse_gbp(price_obj.get("wasPriceDisplay"))
        has_offer = bool(was_gbp and was_gbp > price_gbp)
        regular_gbp = was_gbp if has_offer else price_gbp
        savings = (price_obj.get("savingsDisplay") or "").strip()
        discount_desc = f"−{savings}" if (has_offer and savings) else (f"−{round((1 - price_gbp / regular_gbp) * 100)}%" if has_offer else None)

        selling_size = (p.get("sellingSize") or "").strip()
        pc, uml, vol_l = parse_beer_pack(selling_size, title)
        # Fallback to Aldi's comparison £/L if volume missing
        comp_pence = price_obj.get("comparison")
        if (not vol_l or vol_l <= 0) and comp_pence and comp_pence > 0:
            vol_l = round(price_gbp / (float(comp_pence) / 100.0), 4)
        # Infer per-unit ml when title gives pack count (e.g. "20 Pack" + "6 l" -> 20 × 300 ml)
        if pc == 1 and vol_l and vol_l > 0:
            m_pk = re.search(r"\b(\d+)\s*[-]?\s*pack\b", title, re.I)
            if m_pk:
                cnt = int(m_pk.group(1))
                if 2 <= cnt <= 36:
                    cand_uml = int(round((vol_l * 1000.0) / cnt))
                    if 200 <= cand_uml <= 660:
                        pc, uml = cnt, cand_uml
        gbp_per_l = round(price_gbp / vol_l, 2) if (vol_l and vol_l > 0) else None

        assets = p.get("assets") or []
        img = None
        for a in assets:
            u = a.get("url")
            if isinstance(u, str) and u.startswith("http"):
                img = u.replace("{width}", "400").replace("{slug}", p.get("urlSlugText") or "beer")
                break

        slug = p.get("urlSlugText") or ""
        prod_url = f"https://www.aldi.co.uk/product/{slug}-{sku}" if slug else "https://www.aldi.co.uk/products/alcohol/beers-ciders/k/1588161416978055001"
        cats = [c.get("name") for c in (p.get("categories") or []) if c.get("name")]
        cat_str = " / ".join(cats) or "Aldi UK / Beers & Ciders"

        beers.append(
            {
                "store": "aldi_uk",
                "sku": sku,
                "title": f"{brand} {title}".strip() if (brand and brand.lower() not in title.lower()) else title,
                "brand": brand,
                "category": cat_str,
                "is_alcohol_free": detect_af_uk(title, cat_str),
                "pack_count": pc,
                "unit_ml": uml,
                "volume_l": vol_l,
                "size": make_pack_label(pc, uml, selling_size),
                "abv": extract_abv_from_text(title),
                "origin": None,
                "brewer": None,
                "in_stock": True,
                "price_gbp": price_gbp,
                "regular_price_gbp": regular_gbp,
                "price_was_gbp": was_gbp if has_offer else None,
                "gbp_per_litre": gbp_per_l,
                "is_offer": has_offer,
                "discount_desc": discount_desc,
                "image_url": img,
                "product_url": prod_url,
            }
        )

    return beers, {"service_point": service_point, "raw_count": len(raw_by_sku), "kept": len(beers)}


def fetch_lidl_uk() -> tuple[list[dict[str, Any]], dict[str, Any]]:
    terms = ("beer", "lager", "cider", "ale", "ipa", "stout", "pilsner", "alcohol free beer")
    by_sku: dict[str, dict[str, Any]] = {}
    today_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    for term in terms:
        url = f"https://www.lidl.co.uk/q/search?q={urllib.parse.quote(term)}"
        page = http_get(url).decode("utf-8", "replace")
        for raw_attr in re.findall(r'data-grid-data="([^"]+)"', page):
            try:
                p = json.loads(htmllib.unescape(raw_attr))
            except Exception:
                continue
            sku = str(p.get("productId") or p.get("erpNumber") or "").strip()
            title = (p.get("fullTitle") or "").strip()
            if not sku or not title or sku in by_sku:
                continue
            if is_uk_non_beer(title, str(p.get("category") or "")):
                continue
            # Ensure title itself is a beer/cider (Lidl search mixes wine & liqueurs into beer queries)
            keyfacts = json.dumps(p.get("keyfacts") or {}, ensure_ascii=False).lower()
            beer_re = re.compile(
                r"\b(beer|biere|bière|lager|pilsner|pils|ale|ipa|stout|porter|cider|weissbier|weizen|witbier|radler|shandy|bock|bitter|kolsch|helles|"
                r"budweiser|carlsberg|heineken|stella artois|kronenbourg|1664|san miguel|peroni|moretti|madri|cruzcampo|corona|desperados|"
                r"guinness|foster'?s|carling|coors|strongbow|thatchers|kopparberg|inch'?s|rekorderlig|magners|bulmers|henry westons|old mout|"
                r"perlenbacher|woodgate|hatherwood|steam brew|estrella|amstel|grolsch|beck'?s|holsten|camden|brewdog|neck oil|beavertown|"
                r"hobgoblin|doom bar|ghost ship|punk ipa|crabbie'?s)\b",
                re.I,
            )
            if not beer_re.search(title):
                continue

            # Resolve regular price & Lidl Plus offer price
            price_obj = p.get("price") or {}
            base_price = price_obj.get("price")
            pkg_txt = ((price_obj.get("packaging") or {}).get("text") or "").strip()
            lp_list = p.get("lidlPlus") or []

            price_gbp: float | None = float(base_price) if isinstance(base_price, (int, float)) and base_price > 0 else None
            regular_gbp: float | None = price_gbp
            was_gbp: float | None = None
            is_offer = False
            discount_desc: str | None = None

            if isinstance(lp_list, list):
                for lp in lp_list:
                    lp_price_obj = (lp or {}).get("price") or {}
                    lp_p = lp_price_obj.get("price")
                    if not pkg_txt:
                        pkg_txt = ((lp_price_obj.get("packaging") or {}).get("text") or "").strip()
                    reg_txt = ((lp_price_obj.get("basePrice") or {}).get("text") or "").strip()
                    parsed_reg = parse_gbp(reg_txt)
                    # Check validity window if present
                    valid_from = (lp.get("validity") or {}).get("startDate") or ""
                    valid_to = (lp.get("validity") or {}).get("endDate") or ""
                    is_future = bool(valid_from and valid_from[:10] > today_iso)
                    is_expired = bool(valid_to and valid_to[:10] < today_iso)
                    if parsed_reg and (regular_gbp is None or parsed_reg > regular_gbp):
                        regular_gbp = parsed_reg
                    if isinstance(lp_p, (int, float)) and lp_p > 0 and not is_future and not is_expired:
                        if price_gbp is None or lp_p < price_gbp:
                            price_gbp = round(float(lp_p), 2)
                            if regular_gbp and regular_gbp > price_gbp:
                                was_gbp = regular_gbp
                                is_offer = True
                                discount_desc = "Lidl Plus"

            if price_gbp is None and regular_gbp is not None:
                price_gbp = regular_gbp
            if price_gbp is None or price_gbp <= 0:
                continue
            if regular_gbp is None or regular_gbp < price_gbp:
                regular_gbp = price_gbp

            # Parse pack from packaging text (e.g. "20 x 300 ml | £2.00/l") and title
            pkg_left = pkg_txt.split("|")[0].strip() if pkg_txt else ""
            pc, uml, vol_l = parse_beer_pack(pkg_left, title)
            if (not vol_l or vol_l <= 0) and pkg_txt:
                m_ppl = re.search(r"£\s*([0-9]+(?:\.[0-9]+)?)\s*/\s*l\b", pkg_txt, re.I)
                if m_ppl and float(m_ppl.group(1)) > 0:
                    vol_l = round(price_gbp / float(m_ppl.group(1)), 4)
            gbp_per_l = round(price_gbp / vol_l, 2) if (vol_l and vol_l > 0) else None

            img = p.get("image") or (p.get("cutoutimageV2") or {}).get("image")
            if isinstance(img, dict):
                img = img.get("url")
            canon = p.get("canonicalUrl") or p.get("canonicalPath") or ""
            prod_url = f"https://www.lidl.co.uk{canon}" if canon.startswith("/") else (canon or "https://www.lidl.co.uk/q/search?q=beer")
            brand_obj = p.get("brand")
            brand = (brand_obj.get("name") if isinstance(brand_obj, dict) else brand_obj) or None

            by_sku[sku] = {
                "store": "lidl_uk",
                "sku": sku,
                "title": title,
                "brand": brand,
                "category": f"Lidl UK / {p.get('category') or 'Beer & Cider'}",
                "is_alcohol_free": detect_af_uk(title),
                "pack_count": pc,
                "unit_ml": uml,
                "volume_l": vol_l,
                "size": make_pack_label(pc, uml, pkg_left),
                "abv": extract_abv_from_text(title, keyfacts),
                "origin": None,
                "brewer": None,
                "in_stock": True,
                "price_gbp": round(price_gbp, 2),
                "regular_price_gbp": round(regular_gbp, 2),
                "price_was_gbp": round(was_gbp, 2) if was_gbp else None,
                "gbp_per_litre": gbp_per_l,
                "is_offer": is_offer,
                "discount_desc": discount_desc,
                "image_url": img if isinstance(img, str) and img.startswith("http") else None,
                "product_url": prod_url,
            }

    beers = sorted(by_sku.values(), key=lambda x: (x["title"].lower(), x["sku"]))
    return beers, {"terms": list(terms), "kept": len(beers)}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out-dir", type=Path, required=True)
    args = ap.parse_args()
    args.out_dir.mkdir(parents=True, exist_ok=True)

    aldi_beers, aldi_meta = fetch_aldi_uk()
    lidl_beers, lidl_meta = fetch_lidl_uk()

    ts = utcnow()
    (args.out_dir / "aldi_uk.json").write_text(
        json.dumps({"store": "aldi_uk", "fetched_at": ts, "meta": aldi_meta, "beers": aldi_beers}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (args.out_dir / "lidl_uk.json").write_text(
        json.dumps({"store": "lidl_uk", "fetched_at": ts, "meta": lidl_meta, "beers": lidl_beers}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(json.dumps({"aldi_uk": aldi_meta, "lidl_uk": lidl_meta}, indent=2))


if __name__ == "__main__":
    main()
