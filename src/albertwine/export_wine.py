"""Build static Albert Wine JSON exports from `data/listings` + `data/matches`."""

from __future__ import annotations

import datetime as dt
import json
import os
from collections import Counter
from pathlib import Path
from typing import Any

from albertwine.delta import amsterdam_today, default_data_dir, default_repo_root, replay_deltas

SUPERMARKETS = {
    "ah",
    "gall",
    "jumbo",
    "dirk",
    "picnic",
    "plus",
    "hoogvliet",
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


def atomic_write_json(path: Path, payload: Any, *, compact: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    if compact:
        text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    else:
        text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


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


def is_valid_volume(vol_ml: int | None, title: str) -> bool:
    if vol_ml is None:
        return True
    if 375 <= vol_ml <= 1500:
        return True
    tl = (title or "").lower()
    if 2000 <= vol_ml <= 3000 and any(k in tl for k in ("box", "bib", "tap", "pak", "bag")):
        return True
    return False


def _clean_promo(text: str | None) -> str | None:
    if not text:
        return None
    s = str(text).strip()
    for ch in ("·", "•", "‣", "∙", "●", "・"):
        s = s.replace(ch, ",")
    s = s.replace(" | ", ": ")
    return s.strip() or None


def build_wine_site(
    *,
    data_dir: Path | None = None,
    out_dir: Path | None = None,
    today_nl: str | None = None,
) -> dict[str, Any]:
    """Replay `data/listings` + `data/matches` and write Albert Wine static JSON."""
    data_dir = data_dir or default_data_dir()
    out_dir = out_dir or (default_repo_root() / "sites" / "albertwine" / "data")
    today_nl = today_nl or amsterdam_today()

    listings, store_freshness = replay_deltas(data_dir / "listings", drink="wine")
    matches, _ = replay_deltas(data_dir / "matches", drink="wine")

    raw_rows: list[dict[str, Any]] = []
    gall_ah_by_vid: dict[tuple[int, int | None], dict[str, Any]] = {}
    gall_ah_unmatched: list[dict[str, Any]] = []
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

        color = (c.get("color") or raw.get("wine_type") or "other").lower()
        price = raw.get("price_eur")
        if price is None and raw.get("price_now_cents") is not None:
            price = round(float(raw["price_now_cents"]) / 100.0, 2)
        if not price or float(price) <= 0:
            continue
        price = round(float(price), 2)

        reg = raw.get("regular_price_eur") or raw.get("price_was_eur")
        if reg is None and raw.get("price_was_cents") is not None:
            reg = round(float(raw["price_was_cents"]) / 100.0, 2)
        reg = round(float(reg), 2) if reg and float(reg) > price else None

        bonus_start = raw.get("bonus_start_date")
        bonus_end = raw.get("bonus_end_date")
        min_qty = int(raw.get("min_qualifying_qty") or 1)
        is_multibuy = bool(raw.get("is_multibuy") or min_qty > 1)
        promo_label = _clean_promo(c.get("promo_english") or raw.get("discount_desc") or raw.get("multibuy_desc"))
        upcoming_bonus = raw.get("upcoming_bonus")

        promo_elig = (raw.get("promo_eligibility") or "").upper()
        is_card_only = promo_elig in ("GALL_CARD", "CARD_ONLY")
        is_online_only = promo_elig == "ONLINE_ONLY"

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
        else:
            is_offer = bool(raw.get("is_offer") or (reg and reg > price) or promo_label)

        vol = c.get("volume_ml") or raw.get("volume_ml")
        vol = int(vol) if isinstance(vol, (int, float)) and vol > 0 else 750
        is_75cl = vol == 750
        p75 = round(price * 750.0 / vol, 2) if vol and vol != 750 else price

        vid = c.get("vivino_wine_id")
        rating = c.get("vivino_rating")
        rcount = c.get("vivino_ratings_count") or 0
        if vid is not None and (rating is None or float(rating) <= 0):
            rating = None
        else:
            rating = round(float(rating), 2) if rating is not None else None

        match_status = "matched" if vid else ("private_label" if c.get("own_label") else "unmatched")
        store_out = "gall" if st == "gall_ah" else st
        ah_sku = int(sku) if st in ("ah", "gall_ah") and sku.isdigit() else raw.get("ah_sku")
        url = raw.get("product_url") or (f"https://www.ah.nl{raw['web_path']}" if raw.get("web_path") else None)
        img = raw.get("image_url") or raw.get("primary_image_url")

        raw_grapes = [str(g) for g in c.get("vivino_grapes") if g] if isinstance(c.get("vivino_grapes"), list) else []
        main_grape = c.get("main_grape") if isinstance(c.get("main_grape"), str) else None
        if not main_grape and len(raw_grapes) == 1:
            main_grape = raw_grapes[0]
        if main_grape and main_grape in raw_grapes:
            ordered_grapes = [main_grape] + [g for g in raw_grapes if g != main_grape]
        else:
            ordered_grapes = list(raw_grapes)

        row: dict[str, Any] = {
            "sku": int(sku) if sku.isdigit() else sku,
            "ah_sku": ah_sku,
            "title": raw.get("title") or raw.get("name") or "",
            "brand": raw.get("brand") or raw.get("producer") or c.get("vivino_winery"),
            "store": store_out,
            "wine_type": color,
            "size": raw.get("size") or raw.get("sales_unit_size") or f"{vol} ml",
            "volume_ml": vol,
            "is_standard_75cl": is_75cl,
            "price_eur": price,
            "price_per_75cl_eur": p75,
            "price_was_eur": reg,
            "is_offer": is_offer,
            "is_bonus": is_offer,
            "discount_desc": promo_label,
            "bonus_start_date": bonus_start,
            "bonus_end_date": bonus_end,
            "upcoming_bonus": upcoming_bonus,
            "is_multibuy": is_multibuy,
            "min_qualifying_qty": raw.get("min_qualifying_qty"),
            "multibuy_effective_unit_eur": raw.get("multibuy_effective_unit_eur"),
            "image_url": img,
            "product_url": url,
            "match_status": match_status,
            "vivino_wine_id": int(vid) if vid else None,
            "vivino_name": c.get("vivino_name"),
            "winery": c.get("vivino_winery"),
            "region": c.get("vivino_region") or raw.get("region"),
            "country": c.get("vivino_country") or normalize_country(raw.get("country")),
            "grapes": ordered_grapes or None,
            "main_grape": main_grape,
            "rating": rating,
            "ratings_count": int(rcount) if rcount else 0,
            "style_id": style_to_id(color, c.get("style")),
            "style_label": _clean_promo(c.get("style")),
            "taste_note": c.get("taste_note"),
            "confidence": c.get("confidence"),
        }
        row = {k: v for k, v in row.items() if v is not None and v is not False}
        row["is_standard_75cl"] = is_75cl
        row["match_status"] = match_status

        if st == "gall_ah":
            if vid:
                gall_ah_by_vid[(int(vid), vol)] = row
            else:
                gall_ah_unmatched.append(row)
        else:
            raw_rows.append(row)

    # Deduplicate gall_ah into gall.nl rows, attaching ah_sku and keeping lower active/upcoming price
    merged_gall_vids: set[tuple[int, int | None]] = set()
    for row in raw_rows:
        if row["store"] == "gall" and row.get("vivino_wine_id"):
            k = (row["vivino_wine_id"], row.get("volume_ml"))
            if k in gall_ah_by_vid:
                gah = gall_ah_by_vid[k]
                row["ah_sku"] = gah.get("ah_sku")
                if gah["price_eur"] < row["price_eur"]:
                    row["price_eur"] = gah["price_eur"]
                    row["price_per_75cl_eur"] = gah["price_per_75cl_eur"]
                    if gah.get("price_was_eur"):
                        row["price_was_eur"] = gah["price_was_eur"]
                    if gah.get("is_bonus"):
                        row["is_bonus"] = True
                        row["is_offer"] = True
                    if gah.get("discount_desc"):
                        row["discount_desc"] = gah["discount_desc"]
                gah_ub = gah.get("upcoming_bonus")
                if gah_ub and gah_ub.get("price_eur") is not None:
                    row_reg = (
                        row.get("price_was_eur")
                        if (row.get("price_was_eur") or 0) > row["price_eur"]
                        else row["price_eur"]
                    )
                    if gah_ub["price_eur"] < row_reg - 0.001:
                        cur_ub = row.get("upcoming_bonus")
                        if not cur_ub or gah_ub["price_eur"] < cur_ub.get("price_eur", float("inf")):
                            row["upcoming_bonus"] = gah_ub
                if not row.get("image_url") and gah.get("image_url"):
                    row["image_url"] = gah["image_url"]
                merged_gall_vids.add(k)

    for k, gah in gall_ah_by_vid.items():
        if k not in merged_gall_vids:
            raw_rows.append(gah)
    raw_rows.extend(gall_ah_unmatched)

    def chart_eligible(w: dict[str, Any]) -> bool:
        return (
            w.get("wine_type") in VALID_CHART_TYPES
            and w.get("match_status") == "matched"
            and w.get("vivino_wine_id") is not None
            and (w.get("rating") or 0) > 0
            and (w.get("ratings_count") or 0) >= MIN_REVIEWS
            and is_valid_volume(w.get("volume_ml"), w.get("title", ""))
        )

    sup_rows = [w for w in raw_rows if w["store"] in SUPERMARKETS]
    ext_rows = [w for w in raw_rows if w["store"] not in SUPERMARKETS]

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
    store_elig: dict[str, Counter[str]] = {wt: Counter() for wt in VALID_CHART_TYPES}
    sup_dedup: dict[str, set[tuple[int, int | None]]] = {wt: set() for wt in VALID_CHART_TYPES}
    all_dedup: set[tuple[str, int, int | None]] = set()

    for w in raw_rows:
        if chart_eligible(w):
            wt = w["wine_type"]
            store_elig[wt][w["store"]] += 1
            all_dedup.add((wt, w["vivino_wine_id"], w.get("volume_ml")))
            if w["store"] in SUPERMARKETS:
                sup_dedup[wt].add((w["vivino_wine_id"], w.get("volume_ml")))

    now_iso = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    freshness_out = {
        st: {k: v for k, v in info.items() if k not in ("store", "drink")}
        for (st, _dr), info in sorted(store_freshness.items())
    }
    summary = {
        "generated_at": now_iso,
        "total_active_skus": len(raw_rows),
        "unclassified_skus": unclassified_count,
        "total_matched_eligible": sum(sum(c.values()) for c in store_elig.values()),
        "total_distinct_rated": len(all_dedup),
        "by_store": dict(sorted(by_store.items())),
        "supermarket_type_totals": {wt: len(sup_dedup[wt]) for wt in sorted(VALID_CHART_TYPES)},
        "store_eligible_counts": {wt: dict(sorted(c.items())) for wt, c in sorted(store_elig.items())},
        "extra_store_counts": {
            wt: {st: cnt for st, cnt in sorted(c.items()) if st not in SUPERMARKETS}
            for wt, c in sorted(store_elig.items())
        },
        "store_freshness": freshness_out,
        "frontier_skus": len(tier1),
        "supermarket_skus": len(tier2),
        "extra_skus": len(ext_rows),
    }

    atomic_write_json(out_dir / "wines-frontier.json", {"generated_at": now_iso, "wines": tier1}, compact=True)
    atomic_write_json(out_dir / "wines-supermarkets.json", {"generated_at": now_iso, "wines": tier2}, compact=True)
    atomic_write_json(out_dir / "wines-extra.json", {"generated_at": now_iso, "wines": ext_rows}, compact=True)
    atomic_write_json(out_dir / "wines.json", {"generated_at": now_iso, "wines": sup_rows}, compact=True)
    atomic_write_json(out_dir / "summary.json", summary, compact=False)
    return summary
