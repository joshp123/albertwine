"""Albert Heijn + AH-sold Gall & Gall drinks collector via AH mobile REST v2.

Sweeps AH's wine and beer taxonomies anonymously (~45 requests, ~8 seconds)
instead of sweeping the full 22k-item supermarket catalogue.
"""

from __future__ import annotations

import concurrent.futures
import json
import re
import threading
import urllib.error
from typing import Any

from albertwine.stores.common import http_request, parse_multibuy_mechanic
from albertwine.stores.nl.beer import parse_beer_pack

AUTH_URL = "https://api.ah.nl/mobile-auth/v1/auth/token/anonymous"
SEARCH_URL = "https://api.ah.nl/mobile-services/product/search/v2"
USER_AGENT = "Appie/8.22.3"

# Sub-taxonomies under "Bier, wijn, aperitieven" (each well below AH's 3,000-item cap)
WINE_TAXONOMIES: list[tuple[int, str]] = [
    (1462, "red"),        # Rode wijn
    (1701, "white"),      # Witte wijn
    (1473, "rose"),       # Rosé
    (6956, "sparkling"),  # Bubbels en mousserende wijn
    (881, "fortified"),   # Aperitieven, port, sherry
    (11796, "other"),     # Wijn kleine flesjes, wijntaps
]
BEER_TAXONOMIES: list[tuple[int, str]] = [
    (1753, "beer"),       # Bier (incl. speciaalbier, alcoholvrij, radler, cider)
]

NON_WINE_SUBCATS = (
    "alcoholvrij",
    "wijncocktail",
    "wijnpakketten",
    "advocaat",
    "likorettes",
    "mixdranken",
    "seltzers",
    "cadeau",
    "glaswerk",
)


def _fetch_anonymous_token() -> str:
    raw = http_request(
        AUTH_URL,
        data=b'{"clientId":"appie"}',
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        },
        timeout=20,
    )
    return str(json.loads(raw.decode("utf-8"))["access_token"])


def _get_json(url: str, token: str) -> dict[str, Any]:
    raw = http_request(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "X-Application": "AHWEBSHOP",
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        },
        timeout=25,
    )
    return json.loads(raw.decode("utf-8"))


RE_FIXED_PRICE = re.compile(r"^voor\s+(\d+[.,]\d{2})$", re.I)


def evaluate_discount(prod: dict[str, Any]) -> dict[str, Any]:
    """Port of AH promo eligibility, qualifying quantity, and effective unit price."""
    now_eur = prod.get("currentPrice")
    was_eur = prod.get("priceBeforeBonus")
    now_c = int(round(float(now_eur) * 100)) if now_eur is not None else 0
    was_c = int(round(float(was_eur) * 100)) if was_eur is not None else 0
    reg_c = was_c if was_c > 0 else now_c

    desc = (prod.get("bonusMechanism") or "").strip()
    seg = (prod.get("segmentType") or "").strip().upper()
    ptype = (prod.get("promotionType") or "").strip().upper()
    desc_l = desc.lower()

    if seg == "GALL_CUSTOMER_CARD" or ptype == "GALLCARD" or "kaartkorting" in desc_l:
        return {
            "promo_eligibility": "GALL_CARD",
            "min_qualifying_qty": 1,
            "effective_unit_eur": round(now_c / 100.0, 2) if 0 < now_c < reg_c else None,
            "discount_desc": desc or None,
        }
    if seg == "FESTIVE_FAVOURITE" or desc_l == "feestfavoriet":
        return {
            "promo_eligibility": "NO_SAVING",
            "min_qualifying_qty": 1,
            "effective_unit_eur": None,
            "discount_desc": None,
        }

    elig = "ONLINE_ONLY" if (seg in ("AH_ONLINE_ONLY", "GALL_ONLINE_ONLY", "AHOO", "GAOO") or ptype == "AHONLINE") else "PUBLIC"

    # Prefer structured REST v2 discountLabels
    for lbl in prod.get("discountLabels") or []:
        code = (lbl.get("code") or "").strip().upper()
        cnt = int(lbl["count"]) if lbl.get("count") is not None else 0
        free_cnt = int(lbl["freeCount"]) if lbl.get("freeCount") is not None else 0
        lbl_price = float(lbl["price"]) if lbl.get("price") is not None else 0.0
        if not desc and lbl.get("defaultDescription"):
            desc = str(lbl["defaultDescription"]).strip()

        if code == "DISCOUNT_X_FOR_Y" and cnt > 0 and lbl_price > 0:
            eff_c = int(round((lbl_price * 100.0) / cnt))
            if 0 < eff_c < reg_c:
                return {"promo_eligibility": elig, "min_qualifying_qty": cnt, "effective_unit_eur": round(eff_c / 100.0, 2), "discount_desc": desc or None}
        if code in ("DISCOUNT_X_PLUS_Y_FREE", "DISCOUNT_BONUS") and cnt > 0 and free_cnt > 0 and reg_c > 0:
            tot = cnt + free_cnt
            eff_c = int(round(reg_c * cnt / tot))
            if 0 < eff_c < reg_c:
                return {"promo_eligibility": elig, "min_qualifying_qty": tot, "effective_unit_eur": round(eff_c / 100.0, 2), "discount_desc": desc or None}
        if code == "DISCOUNT_ONE_HALF_PRICE" and reg_c > 0:
            eff_c = int(round(reg_c * 0.75))
            return {"promo_eligibility": elig, "min_qualifying_qty": 2, "effective_unit_eur": round(eff_c / 100.0, 2), "discount_desc": desc or None}

    if 0 < now_c < reg_c:
        return {"promo_eligibility": elig, "min_qualifying_qty": 1, "effective_unit_eur": round(now_c / 100.0, 2), "discount_desc": desc or None}

    is_multibuy, qty, unit_eur = parse_multibuy_mechanic(desc, reg_c / 100.0)
    if is_multibuy and unit_eur and unit_eur < reg_c / 100.0:
        return {"promo_eligibility": elig, "min_qualifying_qty": qty, "effective_unit_eur": unit_eur, "discount_desc": desc}

    if desc_l in ("", "bonus", "actie"):
        return {"promo_eligibility": "NO_SAVING", "min_qualifying_qty": 1, "effective_unit_eur": None, "discount_desc": None}
    return {"promo_eligibility": elig, "min_qualifying_qty": 1, "effective_unit_eur": None, "discount_desc": desc or None}


def _pick_image(images: list[dict[str, Any]] | None) -> str | None:
    if not images:
        return None
    best = sorted(images, key=lambda im: abs(int(im.get("width") or 0) - 400))
    return best[0].get("url") if best else None


def _sweep_taxonomies(taxonomies: list[tuple[int, str]]) -> list[tuple[dict[str, Any], str]]:
    token_lock = threading.Lock()
    token_box = [_fetch_anonymous_token()]

    def _fetch_page(tax_id: int, page: int) -> dict[str, Any]:
        url = f"{SEARCH_URL}?taxonomyId={tax_id}&size=100&page={page}"
        tok = token_box[0]
        try:
            return _get_json(url, tok)
        except urllib.error.HTTPError as exc:
            if exc.code == 401:
                with token_lock:
                    if token_box[0] == tok:
                        token_box[0] = _fetch_anonymous_token()
                    tok = token_box[0]
                return _get_json(url, tok)
            raise

    with concurrent.futures.ThreadPoolExecutor(max_workers=len(taxonomies)) as pool:
        first_pages = list(pool.map(lambda t: _fetch_page(t[0], 0), taxonomies))

    extra_tasks: list[tuple[int, int, int]] = []
    pages_by_tax: dict[int, dict[int, list[dict[str, Any]]]] = {}
    for idx, ((tax_id, _hint), data0) in enumerate(zip(taxonomies, first_pages)):
        pages_by_tax[idx] = {0: list(data0.get("products") or [])}
        total_pages = min(30, int((data0.get("page") or {}).get("totalPages") or 1))
        for p in range(1, total_pages):
            extra_tasks.append((idx, tax_id, p))

    if extra_tasks:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(extra_tasks))) as pool:
            futs = {
                pool.submit(_fetch_page, tax_id, p): (idx, p)
                for idx, tax_id, p in extra_tasks
            }
            for fut in concurrent.futures.as_completed(futs):
                idx, p = futs[fut]
                pages_by_tax[idx][p] = list((fut.result() or {}).get("products") or [])

    seen: dict[int, tuple[dict[str, Any], str]] = {}
    for idx, (_tax_id, kind_hint) in enumerate(taxonomies):
        for p in sorted(pages_by_tax[idx]):
            for prod in pages_by_tax[idx][p]:
                wid = prod.get("webshopId")
                if not wid:
                    continue
                if int(wid) not in seen:
                    seen[int(wid)] = (prod, kind_hint)

    return list(seen.values())


def _is_sellable_wine(p: dict[str, Any], kind_hint: str) -> bool:
    sub = (p.get("subCategory") or "").lower()
    title = (p.get("title") or "").lower()
    if any(bad in sub for bad in NON_WINE_SUBCATS):
        return False
    if kind_hint == "fortified" and not any(k in sub or k in title for k in ("port", "sherry", "madeira", "marsala")):
        return False
    if kind_hint == "other" and ("alcoholvrij" in sub or "0.0" in title or "0,0" in title):
        return False
    return True


def collect(drink: str) -> list[dict[str, Any]]:
    """Collect live AH + AH-sold Gall & Gall listings for `wine` or `beer`."""
    taxonomies = WINE_TAXONOMIES if drink == "wine" else BEER_TAXONOMIES
    raw_items = _sweep_taxonomies(taxonomies)

    out: list[dict[str, Any]] = []
    for p, kind_hint in raw_items:
        status = (p.get("orderAvailabilityStatus") or "").upper()
        if status and status not in ("IN_ASSORTMENT", ""):
            continue
        raw_now = p.get("currentPrice")
        raw_was = p.get("priceBeforeBonus")
        price_now = raw_now if raw_now is not None else raw_was
        if price_now is None or float(price_now) <= 0:
            continue

        if drink == "wine" and not _is_sellable_wine(p, kind_hint):
            continue

        sku = str(p["webshopId"])
        shop_type_raw = (p.get("shopType") or "AH").upper()
        shop_type = "GA" if shop_type_raw in ("GA", "GALL") else shop_type_raw
        store = "gall_ah" if (drink == "wine" and shop_type == "GA") else "ah"
        if drink == "beer" and shop_type != "AH":
            continue

        price_now_f = round(float(price_now), 2)
        price_was_f = (
            round(float(raw_was), 2)
            if (raw_now is not None and raw_was is not None and float(raw_was) > price_now_f)
            else None
        )
        regular_f = price_was_f or price_now_f

        disc = evaluate_discount(p)
        # On the last day of an offer AH already returns the normal price beside "VOOR 3.99".
        m_fixed = RE_FIXED_PRICE.match(disc["discount_desc"] or "")
        if m_fixed and disc["promo_eligibility"] != "GALL_CARD":
            fixed = float(m_fixed.group(1).replace(",", "."))
            if fixed < price_now_f:
                price_was_f, price_now_f = regular_f, fixed
        min_qty = int(disc["min_qualifying_qty"] or 1)
        is_multibuy = min_qty > 1
        eff_unit = disc["effective_unit_eur"]

        size = p.get("salesUnitSize") or ""
        pack_count, unit_ml, volume_l = parse_beer_pack(size)
        total_ml = round(volume_l * 1000) if volume_l else None

        main_cat = p.get("mainCategory") or "Bier, wijn, aperitieven"
        sub_cat = p.get("subCategory") or ""
        category = f"{main_cat}/{sub_cat}" if sub_cat else main_cat

        rec: dict[str, Any] = {
            "store": store,
            "drink": drink,
            "sku": sku,
            "shop_type": shop_type,
            "title": (p.get("title") or "").strip(),
            "brand": (p.get("brand") or "").strip() or None,
            "category": category,
            "size": size or None,
            "volume_ml": total_ml,
            "pack_count": pack_count,
            "unit_ml": unit_ml,
            "price_eur": price_now_f,
            "regular_price_eur": regular_f,
            "price_was_eur": price_was_f,
            "is_offer": bool(price_was_f and price_was_f > price_now_f) or bool(disc["discount_desc"]),
            "is_multibuy": is_multibuy,
            "min_qualifying_qty": min_qty,
            "multibuy_effective_unit_eur": eff_unit if is_multibuy else None,
            "discount_desc": disc["discount_desc"],
            "promo_eligibility": disc["promo_eligibility"],
            # AH restarts its bundle promotions every day, and a listing without a volume is never
            # published, so its start date would only fill the history.
            "bonus_start_date": (p.get("bonusStartDate") or None) if total_ml else None,
            "bonus_end_date": p.get("bonusEndDate") or None,
            "image_url": _pick_image(p.get("images")),
            "product_url": f"https://www.ah.nl/producten/product/wi{sku}",
            "in_stock": True,
        }
        if drink == "wine":
            rec["wine_type"] = kind_hint
            title_l = rec["title"].lower()
            rec["is_multipack"] = pack_count > 1 or bool(
                re.search(r"\b(?:[2-9]|1[0-9]|24)\s*(?:flessen|flesjes|blikjes|stuks|pack)\b", title_l)
            )
            rec["is_alcohol_free"] = bool(
                "alcoholvrij" in sub_cat.lower() or "0.0" in title_l or "0,0" in title_l
            )
        else:
            rec["volume_l"] = volume_l
            rec["is_alcohol_free"] = bool(
                "alcoholvrij" in sub_cat.lower() or "0.0" in rec["title"].lower() or "0,0" in rec["title"].lower()
            )

        out.append({k: v for k, v in rec.items() if v is not None})

    return out
