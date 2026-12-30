"""Build static Albert Wine JSON exports from `data/listings` + `data/matches`."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from albertwine.delta import amsterdam_today, replay_deltas
from albertwine.export_common import (
    atomic_write_json,
    clean_text_separators,
    freshness_by_store,
    utcnow,
)

SUPERMARKETS = {
    "ah",
    "gall",
    "jumbo",
    "dirk",
    "picnic",
    "plus",
    "hoogvliet",
    "hema",
    "dekamarkt",
    "vomar",
    "aldi",
    "lidl",
}
VALID_CHART_TYPES = {"red", "white", "rose", "sparkling"}
MIN_REVIEWS = 100
BAND_DELTA = 0.15
RATING_FLOOR = 3.5

DUTCH_COUNTRIES = {
    "italië": "Italy",
    "frankrijk": "France",
    "spanje": "Spain",
    "duitsland": "Germany",
    "argentinië": "Argentina",
    "chili": "Chile",
    "zuid-afrika": "South Africa",
    "australië": "Australia",
    "nieuw-zeeland": "New Zealand",
    "oostenrijk": "Austria",
    "verenigde staten": "United States",
    "portugal": "Portugal",
    "griekenland": "Greece",
    "hongarije": "Hungary",
    "roemenië": "Romania",
    "bulgarije": "Bulgaria",
    "moldavië": "Moldova",
    "georgië": "Georgia",
    "kroatië": "Croatia",
    "slovenië": "Slovenia",
    "zwitserland": "Switzerland",
    "nederland": "Netherlands",
    "belgië": "Belgium",
    "luxemburg": "Luxembourg",
    "engeland": "United Kingdom",
    "verenigd koninkrijk": "United Kingdom",
    "libanon": "Lebanon",
    "israël": "Israel",
    "uruguay": "Uruguay",
    "brazilië": "Brazil",
}


def normalize_country(val: str | None) -> str | None:
    if not val:
        return None
    s = str(val).strip()
    return DUTCH_COUNTRIES.get(s.lower(), s)


def style_to_id(color: str, style_label: str | None) -> str | None:
    if not style_label:
        return None
    s = style_label.strip().lower()
    if color == "red":
        if "smooth" in s or "soft" in s or "easy" in s:
            return "smooth"
        if "bold" in s or "full" in s:
            return "bold"
        if "rich" in s or "fruity" in s or "sweet" in s:
            return "sweet"
    elif color == "white":
        if "crisp" in s:
            return "crisp"
        if "full" in s or "rich" in s:
            return "rich"
        if "off-dry" in s or "sweet" in s:
            return "sweet"
    elif color in ("rose", "sparkling"):
        if "sweet" in s:
            return "sweet"
        if "dry" in s:
            return "dry"
    return None


def is_valid_volume(vol_ml: int, regular_price_eur: float) -> bool:
    """A half bottle to a magnum, or a box wine. The page has the same rule in core.js."""
    return 375 <= vol_ml <= 1500 or (2000 <= vol_ml <= 3000 and regular_price_eur <= 45)


def build_wine_site(
    *,
    data_dir: Path,
    out_dir: Path,
    today_nl: str | None = None,
) -> dict[str, Any]:
    """Replay `data/listings` + `data/matches` and write Albert Wine static JSON."""
    today_nl = today_nl or amsterdam_today()

    listings, store_freshness = replay_deltas(data_dir / "listings", drink="wine")
    matches, _ = replay_deltas(data_dir / "matches", drink="wine")

    raw_rows: list[dict[str, Any]] = []
    unclassified_count = 0

    # Loop over active listings (never silently drop new unclassified SKUs).
    for (st, _drink, sku), raw in sorted(listings.items()):
        c = matches.get((st, "wine", sku))
        if c is not None and c.get("sellable_wine") is False:
            continue
        if c is None:
            # Skip obvious non-sellable alcohol-free / multipack items until LLM classifies them.
            if raw.get("is_alcohol_free") or raw.get("is_multipack"):
                continue
            unclassified_count += 1
            c = {}

        color = (c.get("color") or "other").lower()
        price = raw.get("price_eur")
        if not price or float(price) <= 0:
            continue
        price = round(float(price), 2)

        reg = raw.get("regular_price_eur") or raw.get("price_was_eur")
        reg = round(float(reg), 2) if reg and float(reg) > price else None

        bonus_start = raw.get("bonus_start_date")
        bonus_end = raw.get("bonus_end_date")
        is_multibuy = bool(raw.get("is_multibuy"))
        promo_label = clean_text_separators(raw.get("discount_desc") or raw.get("multibuy_desc"))
        upcoming_bonus = raw.get("upcoming_bonus")

        promo_elig = (raw.get("promo_eligibility") or "").upper()
        is_card_only = promo_elig in ("GALL_CARD", "CARD_ONLY")
        is_online_only = promo_elig == "ONLINE_ONLY"

        card_price: float | None = None
        if bonus_start and str(bonus_start) > today_nl:
            if reg and reg > price and not is_multibuy and not is_card_only:
                ub_obj: dict[str, Any] = {
                    "price_eur": price,
                    "start_date": str(bonus_start),
                    "end_date": str(bonus_end) if bonus_end else None,
                    "discount_desc": promo_label,
                }
                if is_online_only:
                    ub_obj["online_only"] = True
                upcoming_bonus = ub_obj
            if reg and reg > price:
                price = reg
                reg = None
            is_offer = False
            bonus_start = None
            bonus_end = None
            promo_label = None
            is_multibuy = False
        elif bonus_end and str(bonus_end) < today_nl:
            if reg and reg > price:
                price = reg
                reg = None
            is_offer = False
            bonus_start = None
            bonus_end = None
            promo_label = None
            is_multibuy = False
        elif is_card_only and not is_multibuy:
            # Card-only discounts keep the regular shelf price as headline price_eur
            if reg and reg > price + 0.001:
                card_price = price
                price = reg
            reg = None
            is_offer = False
            is_multibuy = False
        else:
            is_offer = bool(raw.get("is_offer") or reg or is_multibuy)

        vol = c.get("volume_ml") or raw.get("volume_ml")
        vol = int(vol) if isinstance(vol, (int, float)) and vol > 0 else 750
        is_75cl = vol == 750
        p75 = round(price * 750.0 / vol, 2) if vol and vol != 750 else price

        vid = c.get("vivino_wine_id")
        rating = c.get("vivino_rating")
        rcount = c.get("vivino_ratings_count") or 0
        rating = round(float(rating), 2) if rating else None

        match_status = "matched" if vid else ("private_label" if c.get("own_label") else "unmatched")
        # Keep gall_ah listings under Albert Heijn (their actual storefront, URL, and basket)
        store_out = "ah" if st == "gall_ah" else st
        ah_sku = int(sku) if st in ("ah", "gall_ah") else None

        grapes = c.get("vivino_grapes") or []
        main_grape = grapes[0] if len(grapes) == 1 else c.get("main_grape")
        if main_grape in grapes:
            grapes = [main_grape] + [g for g in grapes if g != main_grape]

        multibuy_desc = clean_text_separators(raw.get("multibuy_desc") or promo_label) if is_multibuy else None
        regular_out = reg if (reg and reg > price) else price
        promo_out = price if (is_offer and reg and reg > price) else None

        clean_title = str(raw["title"]).replace("\ufffd\x80\x99", "'").replace("â€™", "'")
        row: dict[str, Any] = {
            "sku": int(sku) if sku.isdigit() else sku,
            "ah_sku": ah_sku,
            "title": clean_title,
            "brand": raw.get("brand") or c.get("vivino_winery"),
            "store": store_out,
            "price_branch": raw.get("price_branch"),
            "wine_type": color,
            "size": raw.get("size") or f"{vol} ml",
            "volume_ml": vol,
            "is_standard_75cl": is_75cl,
            "price_eur": price,
            "regular_price_eur": regular_out,
            "promo_price_eur": promo_out,
            "card_price_eur": card_price,
            "price_per_75cl_eur": p75,
            "price_was_eur": reg,
            "is_offer": is_offer,
            "is_bonus": is_offer and not is_multibuy,
            "is_online_only_offer": is_online_only and is_offer,
            "promo_eligibility": promo_elig or None,
            "discount_desc": promo_label,
            "bonus_start_date": bonus_start,
            "bonus_end_date": bonus_end,
            "upcoming_bonus": upcoming_bonus,
            "is_multibuy": is_multibuy,
            "multibuy_desc": multibuy_desc,
            "min_qualifying_qty": raw.get("min_qualifying_qty"),
            "online_min_order_qty": raw.get("online_min_order_qty"),
            "multibuy_effective_unit_eur": raw.get("multibuy_effective_unit_eur"),
            "image_url": raw.get("image_url"),
            "product_url": raw.get("product_url"),
            "match_status": match_status,
            "vivino_wine_id": int(vid) if vid else None,
            "vivino_name": c.get("vivino_name"),
            "winery": c.get("vivino_winery"),
            "region": c.get("vivino_region") or raw.get("region"),
            "country": c.get("vivino_country") or normalize_country(raw.get("country")),
            "grapes": grapes or None,
            "main_grape": main_grape,
            "rating": rating,
            "ratings_count": int(rcount) if rcount else 0,
            "style_id": style_to_id(color, c.get("style")),
            "style_label": clean_text_separators(c.get("style")),
            "taste_note": c.get("taste_note"),
        }
        row = {k: v for k, v in row.items() if v is not None and v is not False}
        row["is_standard_75cl"] = is_75cl
        raw_rows.append(row)

    def chart_eligible(w: dict[str, Any]) -> bool:
        return (
            w.get("wine_type") in VALID_CHART_TYPES
            and w.get("match_status") == "matched"
            and w.get("vivino_wine_id") is not None
            and (w.get("rating") or 0) > 0
            and (w.get("ratings_count") or 0) >= MIN_REVIEWS
            and is_valid_volume(w["volume_ml"], w["regular_price_eur"])
        )

    # A wine without a Vivino rating can't be compared, so the site never shows it.
    rated_rows = [w for w in raw_rows if w.get("match_status") == "matched" and (w.get("rating") or 0) > 0]
    sup_rows = [w for w in rated_rows if w["store"] in SUPERMARKETS]
    ext_rows = [w for w in rated_rows if w["store"] not in SUPERMARKETS]

    frontier_keys: set[tuple[str, Any]] = set()
    for wt in VALID_CHART_TYPES:
        elig = [w for w in sup_rows if w.get("wine_type") == wt and chart_eligible(w)]
        elig.sort(key=lambda w: (w["price_per_75cl_eur"], -(w["rating"] or 0)))
        best = 0.0
        for w in elig:
            r = w["rating"]
            if r > best:
                best = r
            if r >= RATING_FLOOR and r >= best - BAND_DELTA:
                frontier_keys.add((w["store"], w["sku"]))

    tier1 = [w for w in sup_rows if (w["store"], w["sku"]) in frontier_keys]
    tier2 = [w for w in sup_rows if (w["store"], w["sku"]) not in frontier_keys]

    by_store = Counter(w["store"] for w in raw_rows)
    # The page shows a wine once however many shops sell it, so the counts are of distinct wines.
    store_wines: dict[str, dict[str, set[tuple[int, int]]]] = {wt: defaultdict(set) for wt in VALID_CHART_TYPES}
    for w in filter(chart_eligible, raw_rows):
        store_wines[w["wine_type"]][w["store"]].add((w["vivino_wine_id"], w["volume_ml"]))

    def distinct(wine_type: str, stores: Iterable[str]) -> int:
        return len(set().union(*(store_wines[wine_type][st] for st in stores)))

    now_iso = utcnow()
    summary = {
        "generated_at": now_iso,
        "total_active_skus": len(raw_rows),
        "unclassified_skus": unclassified_count,
        "total_distinct_rated": sum(distinct(wt, list(store_wines[wt])) for wt in VALID_CHART_TYPES),
        "by_store": dict(sorted(by_store.items())),
        "all_shops_type_totals": {wt: distinct(wt, list(store_wines[wt])) for wt in sorted(VALID_CHART_TYPES)},
        "supermarket_type_totals": {wt: distinct(wt, SUPERMARKETS) for wt in sorted(VALID_CHART_TYPES)},
        "store_eligible_counts": {
            wt: {st: len(wines) for st, wines in sorted(store_wines[wt].items()) if wines}
            for wt in sorted(VALID_CHART_TYPES)
        },
        "store_freshness": freshness_by_store(store_freshness),
        "frontier_skus": len(tier1),
        "supermarket_skus": len(tier2),
        "extra_skus": len(ext_rows),
    }

    atomic_write_json(out_dir / "wines-frontier.json", {"generated_at": now_iso, "wines": tier1}, compact=True)
    atomic_write_json(out_dir / "wines-supermarkets.json", {"generated_at": now_iso, "wines": tier2}, compact=True)
    atomic_write_json(out_dir / "wines-extra.json", {"generated_at": now_iso, "wines": ext_rows}, compact=True)
    # Per-tab extra splits so ticking wholesale/specialists downloads only the active wine tab.
    ext_by_bucket: dict[str, list[dict[str, Any]]] = {wt: [] for wt in (*sorted(VALID_CHART_TYPES), "other")}
    for w in ext_rows:
        bucket = w["wine_type"] if w.get("wine_type") in VALID_CHART_TYPES else "other"
        ext_by_bucket[bucket].append(w)
    for bucket, rows in ext_by_bucket.items():
        atomic_write_json(out_dir / f"wines-extra-{bucket}.json", {"generated_at": now_iso, "wines": rows}, compact=True)
    atomic_write_json(out_dir / "wines.json", {"generated_at": now_iso, "wines": sup_rows}, compact=True)
    atomic_write_json(out_dir / "summary.json", summary)
    return summary
