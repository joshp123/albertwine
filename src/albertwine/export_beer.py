"""Build static Beerculator (NL + GB) JSON exports from `data/listings` + `data/matches`."""

from __future__ import annotations

import json
import os
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from albertwine.delta import amsterdam_today, default_data_dir, default_repo_root, replay_deltas
from albertwine.ratings.untappd import UK_CANONICAL_BID_REMAP, UK_SKU_BID_OVERRIDES

STYLE_MAP_PATH = Path(__file__).resolve().parent / "ratings" / "style_map.json"

CLOSED_STYLE_KEYS = {
    "beer:pils_lager",
    "beer:blond",
    "beer:tripel_strong",
    "beer:dubbel_quad",
    "beer:ipa",
    "beer:wit_weizen",
    "beer:bock_stout",
    "beer:lambic_wild",
    "beer:strong_lager",
    "beer:other_beer",
    "beer:fruit_pastry",
    "cider_radler:cider",
    "cider_radler:radler_shandy",
    "na:pils_lager",
    "na:blond_dark",
    "na:ipa",
    "na:wit_weizen",
    "na:radler_fruit",
}

TAP_KEG_RE = re.compile(
    r"\b(tapvat|biervat|partyvat|partytap|vaatje|vaatjes|fust|keykeg|perfect\s*draft|"
    r"blade|mini[\s-]*keg|lager[\s-]*kegs|beer[\s-]*kegs?|keg|torp|draught\s*master)\b",
    re.I,
)
PACK_LABEL_RE = re.compile(r"^(\d+ × \d+ ml|\d+ ml|\d+(?:\.\d+)? L)$")
BANNED_DATA_SEP_RE = re.compile(r"[·•‣∙●・]|\s\|\s")

EXACT_MULTIPACK_ML: dict[int, tuple[int, int]] = {
    1320: (4, 330),
    1760: (4, 440),
    1980: (6, 330),
    2130: (6, 355),
    2640: (8, 330),
    3520: (8, 440),
    3960: (12, 330),
    4260: (12, 355),
    4400: (10, 440),
    5280: (12, 440),
    6600: (15, 440),
    7200: (24, 300),
}


def _load_style_map() -> tuple[set[str], dict[str, tuple[str, str]]]:
    raw = json.loads(STYLE_MAP_PATH.read_text(encoding="utf-8"))
    excluded = {s.strip() for s in raw.get("exclude", []) if s}
    mapped = {k.strip(): (v[0], v[1]) for k, v in raw.get("styles", {}).items() if v}
    return excluded, mapped


STYLE_EXCLUDED, STYLE_MAP = _load_style_map()
UNMAPPED_STYLES_SEEN: set[str] = set()


def utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def london_today() -> str:
    return datetime.now(ZoneInfo("Europe/London")).strftime("%Y-%m-%d")


def resolve_multipack(
    pack_count: int,
    unit_ml: int | None,
    vol_l: float,
    *,
    title: str = "",
    url: str = "",
    country: str = "nl",
) -> tuple[int, int | None, float]:
    pc = int(pack_count or 1)
    uml = int(unit_ml) if unit_ml else None
    total_ml = int(round(vol_l * 1000)) if vol_l > 0 else (pc * uml if (pc and uml) else 0)
    if pc > 1 or total_ml <= 750:
        return pc, uml, vol_l

    combined = f"{title or ''} {(url or '').replace('-', ' ').replace('%20', ' ')}".lower()
    m_cnt = re.search(r"\b(\d+)\s*[-]?\s*(?:pack|stuks|flesjes|blikken|flessen|cans|bottles)\b", combined)
    word_cnt = 6 if "sixpack" in combined else (4 if "fourpack" in combined else (12 if "twelvepack" in combined else 0))
    cnt = int(m_cnt.group(1)) if m_cnt else word_cnt
    if 2 <= cnt <= 36:
        cand = int(round(total_ml / cnt))
        if 200 <= cand <= 660 and abs(cand * cnt - total_ml) <= max(20, cnt * 2):
            return cnt, cand, round(cnt * cand / 1000.0, 4)

    if "krat" in combined:
        krat_map = {7200: (24, 300), 7920: (24, 330), 6000: (24, 250), 3960: (12, 330), 3600: (12, 300)}
        if total_ml in krat_map:
            kc, kml = krat_map[total_ml]
            return kc, kml, round(kc * kml / 1000.0, 4)

    if total_ml == 7920:
        kc, kml = (18, 440) if country == "gb" else (24, 330)
        return kc, kml, round(kc * kml / 1000.0, 4)

    if total_ml in EXACT_MULTIPACK_ML:
        kc, kml = EXACT_MULTIPACK_ML[total_ml]
        return kc, kml, round(kc * kml / 1000.0, 4)

    return pc, uml, vol_l


def is_tap_keg(
    title: str = "",
    url: str = "",
    category: str = "",
    pack_count: int = 1,
    unit_ml: int | None = None,
) -> bool:
    hay = f"{title or ''} {(url or '').replace('-', ' ').replace('/', ' ')} {category or ''}"
    if TAP_KEG_RE.search(hay):
        return True
    return int(pack_count or 1) == 1 and unit_ml is not None and int(unit_ml) >= 4000


def clean_text_separators(text: str | None) -> str | None:
    if text is None:
        return None
    s = str(text).strip()
    if not s:
        return ""
    s = re.sub(r"\s*[·•‣∙●・]\s*", ", ", s)
    s = re.sub(r"\s*\|\s*", ": ", s)
    s = re.sub(r"\s{2,}", " ", s)
    return s.strip()


def clean_brewery_name(brewery_name: str | None) -> str:
    br = (brewery_name or "").strip()
    if " / " in br:
        br = br.split(" / ", 1)[0].strip()
    return clean_text_separators(br) or ""


def pack_bucket(pack_count: int, vol_l: float) -> str:
    if pack_count >= 12 or vol_l >= 5.0:
        return "crate"
    if pack_count >= 4 or vol_l >= 1.1:
        return "multipack"
    return "single"


def format_pack_label(pc: int, uml: int | None, raw_size: str | None) -> str:
    if pc > 1 and uml:
        return f"{pc} × {uml} ml"
    if uml:
        return f"{uml} ml" if uml < 2000 else f"{uml / 1000:.1f} L"
    return raw_size or ""


def detect_uk_loyalty_label(discount_desc: str | None) -> str | None:
    dd = discount_desc or ""
    if re.search(r"clubcard", dd, re.I):
        return "Clubcard"
    if re.search(r"nectar", dd, re.I):
        return "Nectar"
    if re.search(r"lidl\s+plus", dd, re.I):
        return "Lidl Plus"
    return None


def clean_display_name(beer_name: str, brewery_name: str) -> str:
    bn = (beer_name or "").strip()
    br = clean_brewery_name(brewery_name)
    if " / " in bn:
        bn = bn.split(" / ", 1)[0].strip()
    bn = re.sub(r"\s*\(\d+(?:\.\d+)?%(?:\s+UK(?:\s+(?:Release|Can))?)?\)\s*$", "", bn, flags=re.I).strip()
    bn = clean_text_separators(bn) or bn
    short_br = br
    for prefix in (
        "Brouwerij der Trappisten van ",
        "Abbaye Notre-Dame de ",
        "Bierbrouwerij de ",
        "Bierbrouwerij ",
        "Koninklijke ",
        "Royal ",
        "Brouwerij ",
        "Brasserie ",
        "Abbaye de ",
        "Bières de ",
        "Bayerische Staatsbrauerei ",
        "Delirium - ",
    ):
        if short_br.lower().startswith(prefix.lower()):
            short_br = short_br[len(prefix) :].strip()
    for suffix in ("Bierbrouwerij", "Brewing Company", "Brewing Co.", "Brewery"):
        short_br = short_br.replace(suffix, "").strip()
    if " (" in short_br and short_br.endswith(")"):
        short_br = short_br.split(" (", 1)[0].strip()
    bn_l = bn.lower()
    if short_br and any(
        w in bn_l
        for w in short_br.lower().split()
        if len(w) >= 5 and w not in ("beers", "brewing", "brewery", "craft", "drinks", "company")
    ):
        return bn
    brand_cues = [
        "leffe", "grimbergen", "kasteel", "karmeliet", "rochefort", "la trappe",
        "chimay", "chouffe", "duvel", "delirium", "straffe hendrik", "affligem",
        "heineken", "amstel", "grolsch", "bavaria", "stella artois", "corona",
        "guinness", "pilsner urquell", "weihenstephaner", "vedett", "cornet",
        "paix dieu", "gulden draak", "westmalle", "orval", "brugse zot",
        "warsteiner", "birra moretti", "peroni", "desperados", "somersby",
        "apple bandit", "strongbow", "brouwers", "kwaremont", "omer", "sportzot",
        "texels", "skuumkoppe", "ijwit", "jopen", "lowlander", "uiltje", "frontaal",
        "vandestreek", "alfa", "brand ", "gulpener", "de klok", "8.6", "lander bräu",
        "st. pierre", "grisette", "lindemans", "hoegaarden", "erdinger", "paulaner",
        "franziskaner", "schultenbräu", "kordaat", "ayinger", "benediktiner", "weihenstephan",
        "st.bernardus", "westvleteren", "cantillon", "3 fonteinen", "tilquin",
    ]
    if any(c in bn_l for c in brand_cues) or (short_br and short_br.lower().split()[0] in bn_l):
        return bn
    if short_br and short_br.lower() not in (
        "aldi nederland",
        "lidl nederland",
        "lidl deutschland",
        "jumbo supermarkten",
        "aldi stores uk",
        "aldi stores germany south",
        "spaten-franziskaner-löwenbräu-gruppe",
    ):
        return f"{short_br} {bn}"
    return bn


def classify_beer(
    style: str | None,
    display_name: str,
    abv: float,
    is_na: bool,
    packs: list[dict[str, Any]],
) -> tuple[str | None, str | None]:
    st = (style or "").strip()
    stl = st.lower()
    nm = display_name.lower()

    if st in STYLE_EXCLUDED or stl.startswith("mead"):
        return None, None
    if not any((p.get("volume_l") or 0) > 0 for p in packs):
        return None, None

    if is_na or abv <= 0.55:
        mapped = STYLE_MAP.get(st)
        if mapped:
            m_tab, m_grp = mapped
            if m_tab == "cider_radler" or m_grp in ("fruit_pastry", "lambic_wild") or "desperados" in nm or "radler" in nm:
                return "na", "radler_fruit"
            if m_grp in ("ipa", "wit_weizen", "pils_lager"):
                return "na", m_grp
            if m_tab == "na":
                return "na", m_grp
            return "na", "blond_dark"
        if any(stl.startswith(p) for p in ("non-alcoholic - ipa", "non-alcoholic - pale ale")):
            return "na", "ipa"
        if stl.startswith("non-alcoholic - wheat"):
            return "na", "wit_weizen"
        if any(stl.startswith(p) for p in ("non-alcoholic - lager", "non-alcoholic - pilsner")):
            return "na", "pils_lager"
        if "radler" in nm or "desperados" in nm or "cider" in stl:
            return "na", "radler_fruit"
        return "na", "blond_dark"

    if "desperados" in nm:
        return "cider_radler", "radler_shandy"

    mapped = STYLE_MAP.get(st)
    if mapped:
        m_tab, m_grp = mapped
        if m_tab == "beer" and m_grp == "blond" and abv >= 7.5:
            return "beer", "tripel_strong"
        return m_tab, m_grp

    if st and st not in UNMAPPED_STYLES_SEEN:
        UNMAPPED_STYLES_SEEN.add(st)
        print(f"WARNING: unmapped Untappd style -> other_beer: {st!r}", file=sys.stderr)
    return "beer", "other_beer"


def assert_clean_export(beers: list[dict[str, Any]]) -> None:
    for b in beers:
        sk = f"{b.get('tab')}:{b.get('style_group')}"
        if sk not in CLOSED_STYLE_KEYS:
            raise ValueError(f"Unrecognized style key in export: {sk!r} (bid={b.get('bid')})")
        for field in ("display_name", "brewery"):
            val = b.get(field) or ""
            if BANNED_DATA_SEP_RE.search(val):
                raise ValueError(f"Banned separator in {field}={val!r} (bid={b.get('bid')})")
        for pk in b.get("packs") or []:
            pl = pk.get("pack_label") or ""
            if not PACK_LABEL_RE.match(pl):
                raise ValueError(f"Invalid pack_label={pl!r} for {pk.get('store')}:{pk.get('sku')}")
            dd = pk.get("discount_desc") or ""
            if dd and BANNED_DATA_SEP_RE.search(dd):
                raise ValueError(f"Banned separator in discount_desc={dd!r} for {pk.get('store')}:{pk.get('sku')}")
            mb = pk.get("multibuy")
            if isinstance(mb, dict) and mb.get("discount_desc") and BANNED_DATA_SEP_RE.search(mb["discount_desc"]):
                raise ValueError(f"Banned separator in multibuy={mb['discount_desc']!r} for {pk.get('store')}:{pk.get('sku')}")


def atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp, path)


def _build_nl_beer(
    data_dir: Path,
    out_dir: Path,
    *,
    today_nl: str,
    min_ratings: int = 50,
) -> dict[str, Any]:
    listings, store_freshness = replay_deltas(data_dir / "listings", drink="beer")
    matches, _ = replay_deltas(data_dir / "matches", drink="beer")

    by_bid: dict[int, list[dict[str, Any]]] = defaultdict(list)
    meta_by_bid: dict[int, dict[str, Any]] = {}
    store_sku_stats: dict[str, Counter[str]] = defaultdict(Counter)
    promo_stats: Counter[str] = Counter()

    for (st, _drink, sku), r in sorted(listings.items()):
        store_sku_stats[st]["total"] += 1
        m = matches.get((st, "beer", sku))
        if not m or m.get("match_status") != "matched" or not m.get("bid"):
            store_sku_stats[st]["unmatched"] += 1
            continue
        bid = int(m["bid"])
        meta_by_bid.setdefault(bid, m)

        vol_l = float(r.get("volume_l") or 0)
        if vol_l <= 0:
            store_sku_stats[st]["no_volume"] += 1
            continue
        url = r.get("product_url") or (f"https://www.ah.nl{r['web_path']}" if r.get("web_path") else None)
        pc, uml, vol_l = resolve_multipack(
            int(r.get("pack_count") or 1),
            int(r["unit_ml"]) if r.get("unit_ml") else None,
            vol_l,
            title=r.get("title") or "",
            url=url or "",
            country="nl",
        )
        if is_tap_keg(r.get("title") or "", url or "", r.get("category") or "", pc, uml):
            store_sku_stats[st]["excluded_keg"] += 1
            continue

        if st == "ah" and r.get("price_now_cents"):
            now_c = int(r["price_now_cents"] or 0)
            was_c = int(r.get("price_was_cents") or 0)
            eff_c = int(r.get("effective_unit_price_cents") or 0)
            min_qty = int(r.get("min_qualifying_qty") or 1)
            promo_elig = (r.get("promo_eligibility") or "").upper()
            bonus_start = r.get("bonus_start_date")
            bonus_end = r.get("bonus_end_date")
            discount_desc = clean_text_separators(r.get("discount_desc"))

            is_online_only = promo_elig == "ONLINE_ONLY"
            is_future = bool(bonus_start and str(bonus_start) > today_nl)
            is_expired = bool(bonus_end and str(bonus_end) < today_nl)
            is_active = not is_future and not is_expired
            is_multibuy = min_qty > 1

            has_drop = was_c > now_c > 0
            regular_eur = round((was_c if has_drop else now_c) / 100.0, 2)
            promo_single_eur = round(now_c / 100.0, 2) if has_drop else None
            multibuy_eff_eur = round(eff_c / 100.0, 2) if (is_multibuy and 0 < eff_c < now_c) else None

            open_eur = regular_eur
            was_eur = None
            is_bonus_today = False
            is_online_offer = False
            upcoming_bonus = None
            multibuy_info = None

            if is_future:
                promo_stats["upcoming_bonus"] += 1
                next_p = multibuy_eff_eur or promo_single_eur
                if next_p and next_p < regular_eur:
                    upcoming_bonus = {
                        "price_eur": next_p,
                        "start_date": bonus_start,
                        "end_date": bonus_end,
                        "discount_desc": discount_desc,
                        "min_qty": min_qty if is_multibuy else 1,
                        "online_only": is_online_only,
                    }
            elif is_active and promo_elig != "NO_SAVING":
                if is_multibuy and multibuy_eff_eur:
                    promo_stats["multibuy"] += 1
                    open_eur = regular_eur
                    multibuy_info = {
                        "effective_eur": multibuy_eff_eur,
                        "min_qty": min_qty,
                        "discount_desc": discount_desc,
                        "online_only": is_online_only,
                    }
                elif promo_single_eur is not None:
                    open_eur = promo_single_eur
                    was_eur = regular_eur
                    is_bonus_today = True
                    is_online_offer = is_online_only
                    promo_stats["today_offer"] += 1
        else:
            open_eur = round(float(r.get("price_eur") or 0), 2)
            if open_eur <= 0:
                continue
            regular_eur = round(float(r.get("regular_price_eur") or open_eur), 2)
            was_eur = round(float(r["price_was_eur"]), 2) if r.get("price_was_eur") else None
            is_bonus_today = bool(r.get("is_offer")) and bool(was_eur and was_eur > open_eur)
            is_online_offer = bool(r.get("is_online_only"))
            bonus_start = r.get("bonus_start_date")
            bonus_end = r.get("bonus_end_date")
            if is_bonus_today:
                promo_stats["today_offer"] += 1
            multibuy_info = None
            if r.get("is_multibuy") and r.get("multibuy_desc"):
                promo_stats["multibuy"] += 1
                multibuy_info = {
                    "effective_eur": round(float(r["multibuy_effective_unit_eur"]), 2)
                    if r.get("multibuy_effective_unit_eur")
                    else None,
                    "min_qty": int(r.get("min_qualifying_qty") or 2),
                    "discount_desc": clean_text_separators(r.get("multibuy_desc")),
                    "online_only": is_online_offer,
                }
            upcoming_bonus = None
            up = r.get("upcoming_bonus")
            if isinstance(up, dict) and up.get("price_eur") and up.get("start_date") and str(up["start_date"]) > today_nl:
                promo_stats["upcoming_bonus"] += 1
                upcoming_bonus = {
                    "price_eur": round(float(up["price_eur"]), 2),
                    "start_date": up["start_date"],
                    "end_date": up.get("end_date"),
                    "discount_desc": clean_text_separators(up.get("discount_desc")),
                    "min_qty": int(up.get("min_qualifying_qty") or up.get("min_qty") or 1),
                    "online_only": is_online_offer,
                }

        abv = float(m.get("beer_abv") or 0)
        units = round(vol_l * abv, 3) if abv > 0.55 else 0.0
        eur_per_unit = round(open_eur / units, 3) if units > 0 else None
        eur_per_litre = round(open_eur / vol_l, 2)
        store_sku_stats[st]["matched"] += 1

        by_bid[bid].append(
            {
                "store": st,
                "sku": sku,
                "pack_label": format_pack_label(pc, uml, r.get("size")),
                "pack_count": pc,
                "unit_ml": uml,
                "pack_bucket": pack_bucket(pc, vol_l),
                "volume_l": vol_l,
                "price_eur": open_eur,
                "regular_price_eur": regular_eur,
                "price_was_eur": was_eur,
                "is_bonus": is_bonus_today,
                "is_online_only": is_online_offer,
                "bonus_start_date": bonus_start,
                "bonus_end_date": bonus_end,
                "multibuy": multibuy_info,
                "upcoming_bonus": upcoming_bonus,
                "eur_per_litre": eur_per_litre,
                "eur_per_unit": eur_per_unit,
                "url": url,
                "image_url": r.get("image_url"),
                "_is_na_hint": bool(r.get("is_alcohol_free")),
            }
        )

    beers: list[dict[str, Any]] = []
    tab_counts: Counter[str] = Counter()
    style_counts: Counter[str] = Counter()
    store_beer_counts: Counter[str] = Counter()

    for bid, packs in by_bid.items():
        ub = meta_by_bid[bid]
        rating = round(float(ub["rating"]), 2) if ub.get("rating") else None
        ratings_count = int(ub.get("ratings_count") or 0)
        if not rating or ratings_count < min_ratings:
            continue

        packs.sort(key=lambda p: (p["eur_per_litre"], p["price_eur"], p["store"]))
        abv = round(float(ub.get("beer_abv") or 0), 1)
        is_na = bool(ub.get("is_non_alcoholic")) or abv <= 0.55 or all(p.get("_is_na_hint") for p in packs)
        display_name = clean_display_name(ub.get("beer_name") or "", ub.get("brewery_name") or "")
        tab, style_group = classify_beer(ub.get("type_name"), display_name, abv, is_na, packs)
        if not tab or not style_group:
            continue

        img = next((p["image_url"] for p in packs if p.get("image_url") and p["store"] == "ah"), None)
        if not img:
            img = next((p["image_url"] for p in packs if p.get("image_url") and p["store"] != "drankdozijn"), None)
        if not img:
            img = ub.get("beer_label")

        stores_present = sorted({p["store"] for p in packs})
        for st in stores_present:
            store_beer_counts[st] += 1
        tab_counts[tab] += 1
        style_counts[f"{tab}:{style_group}"] += 1

        clean_packs = []
        for p in packs:
            cp = {k: v for k, v in p.items() if k not in ("image_url", "_is_na_hint")}
            if p["store"] == "ah":
                cp["ah_url"] = p["url"]
            clean_packs.append(cp)

        beers.append(
            {
                "bid": bid,
                "tab": tab,
                "style_group": style_group,
                "name": ub.get("beer_name") or "",
                "brewery": clean_brewery_name(ub.get("brewery_name")),
                "country": (ub.get("country") or "").strip() or None,
                "display_name": display_name,
                "style": ub.get("type_name") or "",
                "abv": abv,
                "ibu": int(ub["beer_ibu"]) if ub.get("beer_ibu") else None,
                "rating": rating,
                "ratings_count": ratings_count,
                "untappd_url": f"https://untappd.com/b/{ub['beer_slug']}/{bid}" if ub.get("beer_slug") else None,
                "image_url": img,
                "stores": stores_present,
                "packs": clean_packs,
            }
        )

    beers.sort(key=lambda b: (b["packs"][0]["eur_per_litre"], -b["rating"]))
    assert_clean_export(beers)

    generated_at = utcnow()
    freshness_out = {
        st: {k: v for k, v in info.items() if k not in ("store", "drink")}
        for (st, _dr), info in sorted(store_freshness.items())
    }
    summary = {
        "generated_at": generated_at,
        "today_nl": today_nl,
        "published_beers": len(beers),
        "tabs": dict(tab_counts),
        "stores_unique_beers": dict(sorted(store_beer_counts.items())),
        "stores_sku_coverage": {st: dict(c) for st, c in sorted(store_sku_stats.items())},
        "store_freshness": freshness_out,
        "styles": dict(sorted(style_counts.items())),
        "promos": dict(promo_stats),
    }
    atomic_write_json(out_dir / "beers.json", {"generated_at": generated_at, "today_nl": today_nl, "beers": beers})
    atomic_write_json(out_dir / "summary.json", summary)
    return summary


def _build_gb_beer(
    data_dir: Path,
    out_dir: Path,
    *,
    today_uk: str,
    min_ratings: int = 50,
) -> dict[str, Any]:
    listings, store_freshness = replay_deltas(data_dir / "listings", drink="beer_gb")
    matches, _ = replay_deltas(data_dir / "matches", drink="beer_gb")

    by_bid: dict[int, list[dict[str, Any]]] = defaultdict(list)
    meta_by_bid: dict[int, dict[str, Any]] = {}
    store_sku_stats: dict[str, Counter[str]] = defaultdict(Counter)

    for (st, _drink, sku), item in sorted(listings.items()):
        store_sku_stats[st]["total"] += 1
        m = matches.get((st, "beer_gb", sku))
        if not m:
            store_sku_stats[st]["unmatched"] += 1
            continue
        if m.get("match_status") != "matched" or not m.get("bid"):
            store_sku_stats[st][str(m.get("match_status") or "unmatched")] += 1
            continue
        bid = int(m["bid"])
        bid = UK_SKU_BID_OVERRIDES.get((st, sku), UK_CANONICAL_BID_REMAP.get(bid, bid))
        meta_by_bid.setdefault(bid, m)

        vol_l = float(item.get("volume_l") or 0)
        price_gbp = float(item.get("price_gbp") or 0)
        if vol_l <= 0 or price_gbp <= 0:
            store_sku_stats[st]["no_volume"] += 1
            continue

        pc, uml, vol_l = resolve_multipack(
            int(item.get("pack_count") or 1),
            int(item["unit_ml"]) if item.get("unit_ml") else None,
            vol_l,
            title=item.get("title") or "",
            url=item.get("product_url") or "",
            country="gb",
        )
        if is_tap_keg(item.get("title") or "", item.get("product_url") or "", item.get("category") or "", pc, uml):
            store_sku_stats[st]["excluded_keg"] += 1
            continue

        regular_gbp = float(item.get("regular_price_gbp") or price_gbp)
        was_gbp = float(item["price_was_gbp"]) if item.get("price_was_gbp") else None
        raw_desc = clean_text_separators(item.get("discount_desc"))
        loyalty_label = detect_uk_loyalty_label(raw_desc)

        card_price_gbp = None
        card_label = None
        if loyalty_label and price_gbp < regular_gbp - 0.001:
            card_price_gbp = round(price_gbp, 2)
            card_label = loyalty_label
            shelf_gbp = round(regular_gbp, 2)
            was_out = None
            is_offer = False
        elif item.get("card_price_gbp") is not None:
            card_price_gbp = round(float(item["card_price_gbp"]), 2)
            card_label = item.get("card_label") or loyalty_label
            shelf_gbp = round(price_gbp, 2)
            was_out = None
            is_offer = False
        else:
            shelf_gbp = round(price_gbp, 2)
            is_offer = bool(item.get("is_offer")) and bool(was_gbp and was_gbp > shelf_gbp + 0.001)
            was_out = round(was_gbp, 2) if is_offer else None

        abv = float(m.get("beer_abv") or item.get("abv") or 0)
        units = round(vol_l * abv, 3) if abv > 0.55 else 0.0
        ppu = round(shelf_gbp / units, 3) if units > 0 else None
        ppl = round(shelf_gbp / vol_l, 2)
        store_sku_stats[st]["matched"] += 1

        by_bid[bid].append(
            {
                "store": st,
                "sku": sku,
                "pack_label": format_pack_label(pc, uml, item.get("size")),
                "pack_count": pc,
                "unit_ml": uml,
                "pack_bucket": pack_bucket(pc, vol_l),
                "volume_l": vol_l,
                "price_eur": shelf_gbp,
                "regular_price_eur": round(regular_gbp, 2),
                "price_was_eur": was_out,
                "card_price_eur": card_price_gbp,
                "card_label": card_label,
                "is_bonus": is_offer,
                "is_online_only": st == "ocado_uk" or bool(item.get("is_online_only")),
                "discount_desc": raw_desc,
                "bonus_start_date": None,
                "bonus_end_date": None,
                "multibuy": None,
                "upcoming_bonus": None,
                "eur_per_litre": ppl,
                "eur_per_unit": ppu,
                "url": item.get("product_url"),
                "image_url": item.get("image_url"),
                "_is_na_hint": bool(item.get("is_alcohol_free")),
            }
        )

    beers: list[dict[str, Any]] = []
    tab_counts: Counter[str] = Counter()
    style_counts: Counter[str] = Counter()
    store_beer_counts: Counter[str] = Counter()

    for bid, packs in by_bid.items():
        ub = meta_by_bid[bid]
        rating = round(float(ub["rating"]), 2) if ub.get("rating") else None
        ratings_count = int(ub.get("ratings_count") or 0)
        if not rating or ratings_count < min_ratings:
            continue

        packs.sort(key=lambda p: (p["eur_per_litre"], p["price_eur"], p["store"]))
        abv = round(float(ub.get("beer_abv") or 0), 1)
        is_na = bool(ub.get("is_non_alcoholic")) or abv <= 0.55 or all(p.get("_is_na_hint") for p in packs)
        display_name = clean_display_name(ub.get("beer_name") or "", ub.get("brewery_name") or "")
        tab, style_group = classify_beer(ub.get("type_name"), display_name, abv, is_na, packs)
        if not tab or not style_group:
            continue

        img = next((p["image_url"] for p in packs if p.get("image_url")), None) or ub.get("beer_label")
        stores_present = sorted({p["store"] for p in packs})
        for st in stores_present:
            store_beer_counts[st] += 1
        tab_counts[tab] += 1
        style_counts[f"{tab}:{style_group}"] += 1

        clean_packs = [{k: v for k, v in p.items() if k not in ("image_url", "_is_na_hint")} for p in packs]
        beers.append(
            {
                "bid": bid,
                "tab": tab,
                "style_group": style_group,
                "name": ub.get("beer_name") or "",
                "brewery": clean_brewery_name(ub.get("brewery_name")),
                "country": (ub.get("country") or "").strip() or None,
                "display_name": display_name,
                "style": ub.get("type_name") or "",
                "abv": abv,
                "ibu": int(ub["beer_ibu"]) if ub.get("beer_ibu") else None,
                "rating": rating,
                "ratings_count": ratings_count,
                "untappd_url": f"https://untappd.com/b/{ub['beer_slug']}/{bid}" if ub.get("beer_slug") else None,
                "image_url": img,
                "stores": stores_present,
                "packs": clean_packs,
            }
        )

    beers.sort(key=lambda b: (b["packs"][0]["eur_per_litre"], -b["rating"]))
    assert_clean_export(beers)

    generated_at = utcnow()
    freshness_out = {
        st: {k: v for k, v in info.items() if k not in ("store", "drink")}
        for (st, _dr), info in sorted(store_freshness.items())
    }
    gb_dir = out_dir / "gb"
    summary = {
        "country": "gb",
        "currency": "GBP",
        "symbol": "£",
        "generated_at": generated_at,
        "today_uk": today_uk,
        "published_beers": len(beers),
        "tabs": dict(tab_counts),
        "stores_unique_beers": dict(sorted(store_beer_counts.items())),
        "stores_sku_coverage": {st: dict(c) for st, c in sorted(store_sku_stats.items())},
        "store_freshness": freshness_out,
        "styles": dict(sorted(style_counts.items())),
    }
    atomic_write_json(
        gb_dir / "beers.json",
        {
            "country": "gb",
            "currency": "GBP",
            "symbol": "£",
            "generated_at": generated_at,
            "today_nl": today_uk,
            "beers": beers,
        },
    )
    atomic_write_json(gb_dir / "summary.json", summary)
    return summary


def build_beer_site(
    *,
    data_dir: Path | None = None,
    out_dir: Path | None = None,
    today_nl: str | None = None,
    today_uk: str | None = None,
    min_ratings: int = 50,
) -> dict[str, Any]:
    data_dir = data_dir or default_data_dir()
    out_dir = out_dir or (default_repo_root() / "sites" / "beerculator" / "data")
    nl_summary = _build_nl_beer(data_dir, out_dir, today_nl=today_nl or amsterdam_today(), min_ratings=min_ratings)
    gb_summary = _build_gb_beer(data_dir, out_dir, today_uk=today_uk or london_today(), min_ratings=min_ratings)
    return {"nl": nl_summary, "gb": gb_summary}
