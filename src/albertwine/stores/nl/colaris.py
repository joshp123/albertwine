"""Colaris (colaris.nl) public wine catalogue & promo collector.

Uses Colaris's public Magento 2 GraphQL endpoint (`/graphql` with header
`Store: colaris_nl`) to pull all active wines across:
  - Alle wijnen bij Colaris (category 8346: Rood, Wit, Rosé, Mousserend,
    Dessertwijn, Port, Alcoholvrij, Halve flessen, Magnums, Primeurverkoop)
  - Wijnpakketten (category 9488) and Sparkling tea (category 14251)
while excluding Wijnaccessoires (category 9491) and gift cards.

VAT (BTW) & case-pricing notes:
  - Colaris is a Dutch consumer webshop; all prices are incl. BTW (confirmed
    in colaris.nl Algemene Voorwaarden).
  - Standard bottle listings (`p_is_package != "1"`) are priced **per bottle**
    (even when shipped in a wooden box / `KIST`).
  - Multi-bottle packs / mystery cases (`p_is_package == "1"`, category 9488
    Wijnpakketten, or titles with `(N flessen)`) are priced **per pack/case**.
    Because Colaris stores single-bottle volume in `p_vpe_content` (e.g.
    `0.750000`) and bottle count in `import_bottlespercase` (e.g. `12`), we
    compute total pack volume `bottle_vol_ml * bottle_count`.
"""

from __future__ import annotations

import concurrent.futures
import json
import re
from typing import Any

from albertwine.stores.common import (
    detect_alcohol_free,
    http_request,
    infer_wine_type,
    parse_volume_ml,
)


COLARIS_BASE = "https://www.colaris.nl"
COLARIS_GRAPHQL_URL = f"{COLARIS_BASE}/graphql"
COLARIS_STORE_CODE = "colaris_nl"

PAGE_SIZE = 50
MAX_WORKERS = 12

CAT_ALL_WINES = "8346"
CAT_PAKKETTEN = "9488"
CAT_ACCESSOIRES = 9491
CAT_ALCOHOLVRIJ = 12417
CAT_SPARKLING_TEA = "14251"
CAT_PORT_DESSERT = 11123
CAT_ROOD = 8349
CAT_WIT = 8355
CAT_ROSE = 8358
CAT_MOUSSEREND = 8361

NON_WINE_TITLE_RE = re.compile(
    r"\b(wijnglas|wijnglazen|coravin|cadeaucard|cadeaubon|kadobon|"
    r"kurkentrekker|wijnkoeler|karaf|verpakking|geschenkverpakking|houten\s+kist\s+leeg|"
    r"wijnboek|proefglas|decanter)\b",
    re.IGNORECASE,
)

PRODUCTS_QUERY = """
query ColarisProducts($catId: String!, $pageSize: Int!, $page: Int!) {
  products(
    filter: { category_id: { eq: $catId } }
    pageSize: $pageSize
    currentPage: $page
  ) {
    page_info {
      total_pages
    }
    items {
      sku
      name
      url_key
      canonical_url
      stock_status
      image { url }
      small_image { url }
      categories {
        id
        name
        url_path
      }
      price_range {
        minimum_price {
          regular_price { value }
          final_price { value }
          discount { percent_off }
        }
      }
    }
  }
}
"""

ATTRS_BY_SKU_QUERY = """
query ColarisAttrsBySku($skus: [String!]!, $pageSize: Int!) {
  products(filter: { sku: { in: $skus } }, pageSize: $pageSize) {
    items {
      sku
      comp: custom_attributesV2(filters: { is_comparable: true }) {
        items {
          code
          ... on AttributeValue { value }
          ... on AttributeSelectedOptions { selected_options { label value } }
        }
      }
      front: custom_attributesV2(filters: { is_visible_on_front: true }) {
        items {
          code
          ... on AttributeValue { value }
          ... on AttributeSelectedOptions { selected_options { label value } }
        }
      }
      listing: custom_attributesV2(filters: { used_in_product_listing: true }) {
        items {
          code
          ... on AttributeValue { value }
          ... on AttributeSelectedOptions { selected_options { label value } }
        }
      }
    }
  }
}
"""


def colaris_graphql(
    query: str, variables: dict[str, Any] | None = None
) -> dict[str, Any]:
    payload: dict[str, Any] = {"query": query}
    if variables is not None:
        payload["variables"] = variables
    raw = http_request(
        COLARIS_GRAPHQL_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Store": COLARIS_STORE_CODE,
        },
        timeout=45,
    )
    body = json.loads(raw.decode("utf-8"))
    if body.get("errors") and not body.get("data"):
        raise RuntimeError(f"Colaris GraphQL errors: {body['errors'][:2]}")
    return body["data"]


def _fetch_catalogue() -> dict[str, dict[str, Any]]:
    category_ids = (CAT_ALL_WINES, CAT_PAKKETTEN, CAT_SPARKLING_TEA)
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(category_ids)) as ex:
        firsts = list(
            ex.map(
                lambda cid: colaris_graphql(PRODUCTS_QUERY, {"catId": cid, "pageSize": PAGE_SIZE, "page": 1}),
                category_ids,
            )
        )

    pages_by_cat: dict[int, dict[int, list[dict[str, Any]]]] = {}
    extra_tasks: list[tuple[int, str, int]] = []

    for idx, (cid, first_data) in enumerate(zip(category_ids, firsts)):
        prods = first_data.get("products") or {}
        total_pages = int((prods.get("page_info") or {}).get("total_pages") or 1)
        pages_by_cat[idx] = {1: list(prods.get("items") or [])}
        for p in range(2, total_pages + 1):
            extra_tasks.append((idx, cid, p))

    if extra_tasks:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(MAX_WORKERS, len(extra_tasks))) as ex:
            futs = {
                ex.submit(colaris_graphql, PRODUCTS_QUERY, {"catId": cid, "pageSize": PAGE_SIZE, "page": p}): (idx, p)
                for idx, cid, p in extra_tasks
            }
            for fut in concurrent.futures.as_completed(futs):
                idx, p = futs[fut]
                pages_by_cat[idx][p] = list(((fut.result() or {}).get("products") or {}).get("items") or [])

    items_by_sku: dict[str, dict[str, Any]] = {}
    for idx in range(len(category_ids)):
        for p in sorted(pages_by_cat[idx]):
            for it in pages_by_cat[idx][p]:
                sku = (it.get("sku") or "").strip()
                if sku and sku not in items_by_sku:
                    items_by_sku[sku] = it
    return items_by_sku


def _fetch_attrs_for_skus(skus: list[str]) -> dict[str, dict[str, Any]]:
    if not skus:
        return {}
    chunks = [skus[i : i + PAGE_SIZE] for i in range(0, len(skus), PAGE_SIZE)]
    out: dict[str, dict[str, Any]] = {}

    def _run(batch: list[str]) -> list[dict[str, Any]]:
        data = colaris_graphql(ATTRS_BY_SKU_QUERY, {"skus": batch, "pageSize": len(batch)})
        return list((data.get("products") or {}).get("items") or [])

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(MAX_WORKERS, len(chunks))) as ex:
        for items in ex.map(_run, chunks):
            for it in items:
                sku = (it.get("sku") or "").strip()
                if sku:
                    out[sku] = merge_custom_attrs(it)
    return out


def merge_custom_attrs(item: dict[str, Any]) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for bucket in ("listing", "comp", "front"):
        for a in (item.get(bucket) or {}).get("items") or []:
            code = a.get("code")
            if not code:
                continue
            if "selected_options" in a:
                labels = [
                    str(o.get("label") or "").strip()
                    for o in (a.get("selected_options") or [])
                    if str(o.get("label") or "").strip()
                ]
                if labels:
                    merged[code] = labels
            else:
                val = a.get("value")
                if val is not None and str(val).strip() != "":
                    merged[code] = str(val).strip()
    return merged


def first_str(val: Any) -> str | None:
    if isinstance(val, list):
        return val[0].strip() if val and str(val[0]).strip() else None
    if isinstance(val, str) and val.strip():
        return val.strip()
    return None


def join_list(val: Any) -> str | None:
    if isinstance(val, list):
        cleaned = [str(v).strip() for v in val if str(v).strip()]
        return ", ".join(cleaned) if cleaned else None
    if isinstance(val, str) and val.strip():
        return val.strip()
    return None


def parse_abv(val: Any) -> float | None:
    s = first_str(val)
    if not s:
        return None
    m = re.search(r"([0-9]+(?:[.,][0-9]+)?)", s)
    if not m:
        return None
    try:
        v = float(m.group(1).replace(",", "."))
        return round(v, 2) if 0.0 <= v <= 60.0 else None
    except ValueError:
        return None


def parse_colaris_volume(
    attrs: dict[str, Any],
    cat_ids: set[int],
    title: str,
) -> tuple[str | None, int | None, bool]:
    """Return (size_display, total_volume_ml, is_multipack)."""
    is_pkg_attr = str(attrs.get("p_is_package") or "0") == "1"
    in_pkg_cat = int(CAT_PAKKETTEN) in cat_ids

    # Check explicit bottle count in title like "(12 flessen)" or "6 flessen"
    m_fl = re.search(r"\b(\d+)\s*(?:flessen|flesjes)\b", title, re.IGNORECASE)
    title_count = int(m_fl.group(1)) if m_fl else None

    # Check explicit pack expression in title like "6 x 0,75L" or "3x75cl"
    t_vol, t_mp = parse_volume_ml(None, title)

    # Per-bottle volume from p_vpe_content (liters, e.g. "0.750000", "1.500000", "0.375000")
    vpe_liters: float | None = None
    raw_vpe = first_str(attrs.get("p_vpe_content"))
    if raw_vpe:
        try:
            v = float(raw_vpe.replace(",", "."))
            if v > 0:
                vpe_liters = v
        except ValueError:
            pass
    single_ml = int(round(vpe_liters * 1000)) if vpe_liters else (t_vol if not t_mp else None)

    is_package = (
        is_pkg_attr
        or in_pkg_cat
        or t_mp
        or bool(title_count and title_count > 1)
        or bool(re.search(r"\b(mystery\s*doos|proefpakket|wijnpakket|pakket)\b", title, re.IGNORECASE))
    )

    if is_package:
        bottles = title_count
        if not bottles:
            raw_bpc = first_str(attrs.get("import_bottlespercase"))
            if raw_bpc and raw_bpc.isdigit() and int(raw_bpc) > 1:
                bottles = int(raw_bpc)
        if t_mp and t_vol:
            return f"{bottles}x{single_ml}ml" if (bottles and single_ml) else None, t_vol, True
        if bottles and single_ml:
            # Colaris inconsistently stores p_vpe_content on packs: some packs store per-bottle
            # volume (e.g. 0.75L for a 12-pack -> 9.0L total) while others already pre-multiply
            # (e.g. 4.5L for a 6-pack or 2.25L for a 3-pack). Detect pre-multiplied totals cleanly.
            per_bottle_if_total = single_ml / bottles
            if any(abs(per_bottle_if_total - std) <= 15 for std in (375, 500, 750, 1000, 1500)):
                total_ml = single_ml
                per_l = round(per_bottle_if_total / 1000.0, 3)
                size_disp = f"{bottles} x {per_l:g}L"
            else:
                total_ml = bottles * single_ml
                size_disp = f"{bottles} x {vpe_liters:g}L" if vpe_liters else f"{bottles} flessen"
            return size_disp, total_ml, True
        if bottles:
            return f"{bottles} flessen", bottles * 750, True
        return "Pakket", single_ml, True

    # Single-bottle listing
    if single_ml:
        if vpe_liters:
            size_disp = f"{vpe_liters:g}L".replace(".", ",")
        else:
            size_disp = f"{single_ml}ml"
        return size_disp, single_ml, False

    return None, None, False


def classify_colaris_wine_type(
    attrs: dict[str, Any],
    cat_ids: set[int],
    subs: list[str],
    title: str,
) -> str:
    colors = [c.lower() for c in (attrs.get("color") or []) if isinstance(c, str)]
    pf_types = [t.lower() for t in (attrs.get("pf_type") or []) if isinstance(t, str)]
    combined = " ".join(colors + pf_types)

    if any(k in combined for k in ("port", "sherry", "vermouth", "madeira")):
        return "fortified"
    if CAT_MOUSSEREND in cat_ids or any(
        k in combined for k in ("mousserend", "champagne", "cava", "prosecco", "sparkling")
    ):
        return "sparkling"
    if CAT_ROSE in cat_ids or "rosé" in colors or "rose" in colors or any("rosé" in t for t in pf_types):
        return "rose"
    if "dessertwijn" in combined:
        if any(k in title.lower() for k in ("port", "sherry", "madeira", "banyuls", "maury")):
            return "fortified"
        return "other"
    if CAT_WIT in cat_ids or "wit" in colors or any("witte" in t for t in pf_types):
        return "white"
    if CAT_ROOD in cat_ids or "rood" in colors or any("rode" in t for t in pf_types):
        return "red"
    if CAT_PORT_DESSERT in cat_ids:
        if any(k in title.lower() for k in ("port", "sherry", "madeira", "marsala")):
            return "fortified"
    return infer_wine_type("Wijn", subs, title)


def extract_producer(cats: list[dict[str, Any]], attrs: dict[str, Any]) -> str | None:
    for c in cats:
        up = (c.get("url_path") or "").lower()
        name = (c.get("name") or "").strip()
        if up.startswith("wijnhuizen/") and name:
            # Strip marketing suffix like " - wijnmaker van het jaar"
            name = re.sub(r"\s*-\s*wijnmaker.*$", "", name, flags=re.IGNORECASE).strip()
            return name
    wh = first_str(attrs.get("pf_winehouse"))
    if wh:
        return wh
    return None


def fetch_colaris_wines(cached_records: dict[str, dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    cached_records = cached_records or {}
    items_by_sku = _fetch_catalogue()

    # The volume, origin and grapes come from a slower query, so only ask for new or renamed wines.
    need_attrs = []
    for sku, it in items_by_sku.items():
        title = (it.get("name") or "").strip()
        in_accessories = any(str(c.get("id")) == str(CAT_ACCESSOIRES) for c in it.get("categories") or [])
        if not title or NON_WINE_TITLE_RE.search(title) or in_accessories or (it.get("stock_status") or "").upper() != "IN_STOCK":
            continue
        if cached_records.get(sku, {}).get("title") != title:
            need_attrs.append(sku)
    fetched_attrs = _fetch_attrs_for_skus(sorted(need_attrs))

    records: list[dict[str, Any]] = []

    for sku in sorted(items_by_sku):
        it = items_by_sku[sku]
        title = (it.get("name") or "").strip()
        if not title:
            continue

        cats = it.get("categories") or []
        cat_ids = {int(c["id"]) for c in cats if c.get("id") is not None}
        prev = cached_records.get(sku)
        attrs = fetched_attrs.get(sku) or {}

        if CAT_ACCESSOIRES in cat_ids or str(attrs.get("custom_gift_card") or "0") == "1":
            continue
        if NON_WINE_TITLE_RE.search(title):
            continue

        min_price = ((it.get("price_range") or {}).get("minimum_price") or {})
        reg_val = (min_price.get("regular_price") or {}).get("value")
        fin_val = (min_price.get("final_price") or {}).get("value")
        if fin_val is None or float(fin_val) <= 0:
            continue

        price_eur = round(float(fin_val), 2)
        regular_price = round(
            float(reg_val) if (reg_val is not None and float(reg_val) > 0) else price_eur,
            2,
        )
        has_discount = regular_price > price_eur
        price_was = regular_price if has_discount else None
        is_offer = has_discount

        discount_desc: str | None = None
        if has_discount:
            pct = (min_price.get("discount") or {}).get("percent_off")
            if pct and float(pct) > 0:
                discount_desc = f"{round(float(pct))}% korting"
            else:
                discount_desc = "Aanbieding"

        subs: list[str] = []
        for c in cats:
            cname = (c.get("name") or "").strip()
            up = (c.get("url_path") or "").lower()
            if not cname or up.startswith("wijnhuizen/"):
                continue
            if cname not in subs:
                subs.append(cname)

        if attrs or prev is None:
            wtype = classify_colaris_wine_type(attrs, cat_ids, subs, title)
            is_af = (
                CAT_ALCOHOLVRIJ in cat_ids
                or str(attrs.get("web_wine_nonalcoholic") or "0") == "1"
                or detect_alcohol_free(title, subs)
            )
            abv = parse_abv(attrs.get("pf_alcohol"))
            if abv is not None and abv == 0.0:
                is_af = True
            size_disp, vol_ml, is_mp = parse_colaris_volume(attrs, cat_ids, title)
            country = join_list(attrs.get("pf_country"))
            region = join_list(attrs.get("pf_region"))
            grape = join_list(attrs.get("pf_grape"))
            producer = extract_producer(cats, attrs)
            color_lbl = first_str(attrs.get("color"))
            category = f"Wijnen / {color_lbl}" if color_lbl else "Wijnen"
        else:
            wtype = prev.get("wine_type") or classify_colaris_wine_type(attrs, cat_ids, subs, title)
            is_af = bool(prev.get("is_alcohol_free"))
            abv = prev.get("abv")
            size_disp = prev.get("size")
            vol_ml = prev.get("volume_ml")
            is_mp = bool(prev.get("is_multipack"))
            country = prev.get("country")
            region = prev.get("region")
            grape = prev.get("grape")
            producer = extract_producer(cats, attrs) or prev.get("brand")
            category = prev.get("category") or "Wijnen"

        in_stock = (it.get("stock_status") or "").upper() == "IN_STOCK"
        url_key = (it.get("url_key") or it.get("canonical_url") or "").strip().lstrip("/")
        product_url = f"{COLARIS_BASE}/{url_key}" if url_key else COLARIS_BASE

        raw_img = ((it.get("image") or {}).get("url") or (it.get("small_image") or {}).get("url") or "").strip()
        image_url = raw_img.split("?")[0] if raw_img else None

        records.append(
            {
                "store": "colaris",
                "sku": sku,
                "title": title,
                "brand": producer,
                "category": category,
                "wine_type": wtype,
                "is_alcohol_free": is_af,
                "is_multipack": is_mp,
                "size": size_disp,
                "volume_ml": vol_ml,
                "in_stock": in_stock,
                "price_eur": price_eur,
                "regular_price_eur": regular_price,
                "price_was_eur": price_was,
                "is_offer": is_offer,
                "is_multibuy": False,
                "min_qualifying_qty": 1,
                "discount_desc": discount_desc,
                "abv": abv,
                "country": country,
                "region": region,
                "grape": grape,
                "image_url": image_url,
                "product_url": product_url,
            }
        )

    return records
