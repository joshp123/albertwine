"""Untappd public Algolia search, NL/GB beer matching, and batch rating refresh.

Uses Untappd's public read-only client-side Algolia search credentials (overridable
via UNTAPPD_ALGOLIA_APP_ID / UNTAPPD_ALGOLIA_API_KEY).
"""

from __future__ import annotations

import concurrent.futures
import json
import os
import re
import unicodedata
import urllib.parse
import urllib.request
from typing import Any

# Public client-side read-only search credentials embedded in untappd.com's frontend.
APP_ID = os.environ.get("UNTAPPD_ALGOLIA_APP_ID", "9WBO4RQ3HO")
API_KEY = os.environ.get("UNTAPPD_ALGOLIA_API_KEY", "1d347324d67ec472bb7132c66aead485")
MULTI_URL = f"https://{APP_ID.lower()}-dsn.algolia.net/1/indexes/*/queries"
OBJECTS_URL = f"https://{APP_ID.lower()}-dsn.algolia.net/1/indexes/*/objects"

STOPWORDS = {
    "bier", "beer", "beers", "speciaalbier", "pils", "pilsener", "pilsner", "blond", "blonde",
    "tripel", "triple", "dubbel", "wit", "witbier", "weizen", "weissbier", "ipa", "lager", "radler", "cider",
    "ale", "bitter", "stout", "porter", "wheat", "white", "draught", "draft", "cerveza", "biere",
    "alcoholvrij", "alcohol", "free", "non", "alcoholic", "zero", "low",
    "fles", "flesje", "blik", "blikje", "krat", "pack", "fust", "vat",
    "can", "cans", "bottle", "bottles", "btl", "case", "box", "pint", "pints", "mini", "keg", "multipack",
    "beugel", "draaidop", "premium", "original", "extra", "classic", "klassiek", "smooth", "crisp", "refreshing",
    "new", "england", "hazy", "session", "strong", "infused", "flavored", "flavoured", "trappist", "abbey",
    "spanish", "italian", "german", "belgian", "czech", "mexican", "irish", "scottish", "british", "english",
    "munich", "mediterranean",
    "van", "het", "een", "the", "and", "met", "voor", "per", "uit", "de", "la", "le", "les", "with", "of",
    "brouwerij", "brasserie", "brewery", "brewing", "brew", "co", "company", "bierbrouwerij", "koninklijke",
    "cl", "ml", "l", "ltr", "litre", "liter", "lt", "abv", "vol", "alc", "0", "0.0",
}

GENERIC_STYLE_WORDS = {
    "pils", "pilsener", "pilsner", "lager", "blond", "blonde", "tripel", "dubbel",
    "quadrupel", "ipa", "neipa", "dipa", "stout", "porter", "bock", "herfstbok",
    "lentebok", "wit", "witbier", "weizen", "hefeweizen", "radler", "cider", "kriek",
    "amber", "saison", "sour", "gose", "barleywine", "ale", "pale", "wheat", "strong",
    "dark", "gold", "golden", "red", "white", "black", "brown", "fruit", "zero", "free",
}

GENERIC_BRANDS = {
    "best", "export", "gold", "premium", "classic", "bier", "beer", "eigen", "huismerk",
    "ah", "jumbo", "dirk", "aldi", "lidl",
}

VARIANT_NUMBERS = {"6", "7", "8", "9", "10", "12", "45", "150", "175", "666", "8.6"}

# Dedicated UK Untappd entries for UK-cut / UK-specific brews so they never borrow continental ratings.
UK_EXPLICIT_BIDS: list[tuple[re.Pattern[str], int, str]] = [
    (re.compile(r"\bgrolsch\b", re.I), 6127514, "uk_grolsch_3_4"),
    (re.compile(r"\bcarlsberg\b(?!.*(?:export|special brew|0\.0|zero|alcohol[- ]?free))", re.I), 6239045, "uk_carlsberg_3_4"),
    (re.compile(r"\b(?:kronenbourg\s+)?1664\b(?!.*(?:blanc|0\.0|zero|alcohol[- ]?free))", re.I), 6013718, "uk_1664_4_6"),
    (re.compile(r"\bbeck'?s\b(?!.*(?:blue|0\.0|zero|alcohol[- ]?free|non[- ]?alcoholic))", re.I), 28778, "uk_becks_vier_4_0"),
    (re.compile(r"\bcruzcampo\b(?!.*(?:0\.0|zero|gran reserva|especial|radler|orange))", re.I), 5448988, "uk_cruzcampo_sevilla_4_4"),
    (re.compile(r"\bmadr[ií]\b(?!.*(?:0\.0|zero|limon))", re.I), 4220038, "uk_madri_4_6"),
    (re.compile(r"\bleffe\s+blond(?:e)?\b(?!.*(?:0\.0|zero|alcohol[- ]?free))", re.I), 6184921, "uk_leffe_blonde_6_0"),
    (re.compile(r"\bbudweiser\b(?!.*(?:budvar|zero|0\.0|alcohol[- ]?free))", re.I), 4672242, "uk_budweiser_4_5"),
    (re.compile(r"\bblack\s+sheep\b(?!.*(?:milk\s+stout|golden|riggwelter|best\s+bitter|respire|0\.0|zero))", re.I), 23059, "uk_black_sheep_ale"),
    (re.compile(r"\btribute\b(?!.*(?:extra|0\.0|zero))", re.I), 5512, "uk_st_austell_tribute"),
    (re.compile(r"\bbrewdog\s+lost\b(?!.*(?:0\.0|zero))", re.I), 2593729, "uk_brewdog_lost_lager"),
]

UK_CANONICAL_BID_REMAP: dict[int, int] = {
    4139257: 2593729,  # BrewDog Lost -> BrewDog Lost Lager
}

UK_SKU_BID_OVERRIDES: dict[tuple[str, str], int] = {
    ("asda_uk", "628702"): 23059,
    ("ms_uk", "60073090"): 5512,
}


def norm_text(s: str | None) -> str:
    if not s:
        return ""
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii").lower()
    s = re.sub(r"(\d),(\d)", r"\1.\2", s)
    s = re.sub(r"\b6\.66\b", "666", s)
    s = re.sub(r"[^a-z0-9.]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _tokens(s: str | None, drop_stops: bool = True) -> set[str]:
    out = set()
    for w in norm_text(s).split():
        if w in VARIANT_NUMBERS:
            out.add(w)
            continue
        if len(w) <= 1 or re.fullmatch(r"\d+(?:\.\d+)?", w):
            continue
        if drop_stops and w in STOPWORDS:
            continue
        out.add(w)
    return out


def clean_query(title: str, brand: str | None) -> list[tuple[str, bool]]:
    t = re.sub(r"(\d),(\d)", r"\1.\2", title or "")
    replacements = [
        (r"\bGebrouwen door vrouw\b", "Gebrouwen door Vrouwen"),
        (r"\bAntwerpse Brouw Comp\b", "Antwerpse Brouw Compagnie"),
        (r"\bDraugt\b", "Draught"),
        (r"\bNEIPA\b", "New England IPA"),
        (r"\bglutenfree\b", "gluten free"),
    ]
    for pat, rep in replacements:
        t = re.sub(pat, rep, t, flags=re.I)

    noise = [
        r"\b\d+\s*[x×]\s*\d+(?:\.\d+)?\s*(?:ml|cl|l)?\b",
        r"\b\d+\s*[-–]?\s*(?:pack|krat|stuks|blikken|flesjes|flessen|pk)\b",
        r"\b\d+(?:\.\d+)?\s*(?:ml|cl)\b",
        r"\buit\s*\d+\s*pk\b",
        r"\b(?:krat|fles|flesje|blik|blikje|draaidop|beugel|fl|kruik|tap|vat|fust|mini)\b",
        r"\b(?:speciaalbier|abdijbier|trappistenbier|tarwebier|witbier|bockbier|fruitbier|seizoensbier|glutenvrij|biologisch|biologische|robuust|flavoured|bier)\b",
        r"\b(?:alcoholvrij|alcoholarm|non[- ]alcoholic)\b",
    ]
    q1 = t
    for pat in noise:
        q1 = re.sub(pat, " ", q1, flags=re.I)
    q1 = re.sub(r"\b0\.0%", "0.0", q1)
    q1 = re.sub(r"\b0\.[1-5]%", " ", q1)
    q1 = re.sub(r"[^\w\s.'&+-]", " ", q1)
    q1 = re.sub(r"\s+", " ", q1).strip()

    is_af = bool(re.search(r"\b0[.,]0\b|alcoholvrij|non[- ]alcoholic|0[.,][1-5]%|alkoholfrei", t, re.I))
    if is_af and not re.search(r"0\.[0-5]|free|zero|non|vrij|malt|alkoholfrei", q1, re.I):
        q1 = f"{q1} 0.0"

    queries: list[tuple[str, bool]] = [(q1, False)]
    q2 = re.sub(r"\b(?:premium|pilsener|pilsner|pils|extra|original|klassiek|sterk|holland|the)\b", " ", q1, flags=re.I)
    q2 = re.sub(r"\s+", " ", q2).strip()
    if brand and brand.lower() not in q2.lower() and brand.lower() not in ("ah", "huismerk"):
        b_fixed = brand
        for pat, rep in replacements:
            b_fixed = re.sub(pat, rep, b_fixed, flags=re.I)
        q2 = f"{b_fixed} {q2}".strip()
    if q2 and len(q2) >= 3:
        queries.append((q2, True))

    if brand and brand.lower() == "brouwers":
        if is_af:
            queries.append(("Brouwers 0.0", True))
        elif "radler" in t.lower():
            queries.append(("Brouwers Radler", True))
        else:
            queries.append(("Brouwers Pilsener", True))
    if "klok" in t.lower():
        queries.append(("De Klok Bier", False))
    if (brand or "").lower() == "brand":
        queries.append(("Brand Bierbrouwerij " + re.sub(r"^brand\s+", "", q1, flags=re.I), True))
    if is_af:
        queries.append((re.sub(r"\b0\.0\b", "0.0%", q1), True))

    seen: set[tuple[str, bool]] = set()
    out: list[tuple[str, bool]] = []
    for q, opt in queries:
        k = (q.lower().strip(), opt)
        if k[0] and k not in seen:
            seen.add(k)
            out.append((q.strip(), opt))
    return out


def build_store_queries(row: dict[str, Any]) -> list[tuple[str, bool]]:
    store = str(row.get("store") or "")
    title = row.get("title") or ""
    brand = row.get("brand") or ""

    t_clean = re.sub(r"\b\d+\s*[x×]\s*\d+(?:[.,]\d+)?\s*(?:ml|cl|ltr|litre|liter|l)\b", " ", title, flags=re.I)
    t_clean = re.sub(r"\b\d+(?:[.,]\d+)?\s*(?:ml|cl|ltr|litre|liter|l)\b", " ", t_clean, flags=re.I)
    t_clean = re.sub(r"\b\d{1,2}(?:[.,]\d)?\s*%\s*(?:abv|vol)?\b", " ", t_clean, flags=re.I)
    t_clean = re.sub(r"\b\d+\s*[-]?\s*(?:pack|pk|cans?|bottles?|btls?|pints?)\b", " ", t_clean, flags=re.I)
    t_clean = re.sub(r"\b(?:cans?|bottles?|btls?|multipack|abv|alc|vol)\b", " ", t_clean, flags=re.I)
    t_clean = re.sub(r"\s+", " ", t_clean).strip()

    queries: list[tuple[str, bool]] = []
    if store == "beerrepublic":
        queries.append((t_clean, False))
        if brand and t_clean.lower().startswith(brand.lower()):
            bare = t_clean[len(brand) :].strip(" -–:")
            if len(bare) >= 3:
                queries.append((f"{brand} {bare}", True))
        else:
            queries.append((t_clean, True))
    else:
        queries.extend(clean_query(t_clean, brand))
        if brand and brand.lower() not in t_clean.lower():
            queries.append((f"{brand} {t_clean}", True))

    seen: set[tuple[str, bool]] = set()
    out: list[tuple[str, bool]] = []
    for q, opt in queries:
        qn = re.sub(r"\s+", " ", q).strip()
        k = (qn.lower(), opt)
        if qn and len(qn) >= 2 and k not in seen:
            seen.add(k)
            out.append((qn, opt))
    return out[:3]


def _algolia_headers() -> dict[str, str]:
    return {
        "X-Algolia-Application-Id": APP_ID,
        "X-Algolia-API-Key": API_KEY,
        "Content-Type": "application/json",
    }


def _algolia_chunk(chunk: list[tuple[str, bool]], hits_per_page: int) -> list[list[dict[str, Any]]]:
    reqs = []
    for q, opt in chunk:
        p: dict[str, Any] = {"query": q, "hitsPerPage": hits_per_page}
        if opt:
            p["removeWordsIfNoResults"] = "allOptional"
        reqs.append({"indexName": "beer", "params": urllib.parse.urlencode(p)})
    req = urllib.request.Request(
        MULTI_URL,
        data=json.dumps({"requests": reqs}).encode("utf-8"),
        headers=_algolia_headers(),
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return [r.get("hits", []) for r in data.get("results", [])]


def algolia_batch(
    queries: list[tuple[str, bool]],
    *,
    hits_per_page: int = 8,
    workers: int = 6,
) -> list[list[dict[str, Any]]]:
    chunk_size = 40
    chunks = [queries[i : i + chunk_size] for i in range(0, len(queries), chunk_size)]
    if len(chunks) <= 1 or workers <= 1:
        results: list[list[dict[str, Any]]] = []
        for ch in chunks:
            results.extend(_algolia_chunk(ch, hits_per_page))
        return results

    chunk_results: list[list[list[dict[str, Any]]]] = [[] for _ in chunks]
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futs = {pool.submit(_algolia_chunk, ch, hits_per_page): idx for idx, ch in enumerate(chunks)}
        for fut in concurrent.futures.as_completed(futs):
            chunk_results[futs[fut]] = fut.result()
    results = []
    for cr in chunk_results:
        results.extend(cr)
    return results


def normalize_untappd_hit(h: dict[str, Any]) -> dict[str, Any]:
    rating = h.get("rating_score")
    brewery_id = h.get("brewery_id")
    country = h.get("brewery_country") or h.get("country")
    out: dict[str, Any] = {
        "bid": int(h["bid"]),
        "beer_name": h.get("beer_name") or "",
        "brewery_name": h.get("brewery_name") or "",
        "type_name": h.get("type_name") or "",
        "beer_abv": round(float(h["beer_abv"]), 2) if h.get("beer_abv") is not None else None,
        "beer_ibu": int(round(float(h["beer_ibu"]))) if h.get("beer_ibu") else None,
        "is_non_alcoholic": bool(h.get("is_non_alcoholic")),
        "rating": round(float(rating), 2) if rating is not None else None,
        "ratings_count": int(h.get("rating_count") or 0),
        "beer_slug": h.get("beer_slug"),
        "beer_label": h.get("beer_label_hd") or h.get("beer_label"),
    }
    if brewery_id is not None and str(brewery_id).isdigit():
        out["brewery_id"] = int(brewery_id)
    if isinstance(country, str) and country.strip():
        out["country"] = country.strip()
    return out


def fetch_brewery_countries(
    brewery_ids: list[int],
    *,
    batch_size: int = 500,
    workers: int = 4,
) -> dict[int, str]:
    """Fetch brewery country names by brewery_id from Untappd's public Algolia brewery index."""
    unique_ids = sorted({int(b) for b in brewery_ids if b})
    if not unique_ids:
        return {}
    batches = [unique_ids[i : i + batch_size] for i in range(0, len(unique_ids), batch_size)]

    def _fetch(batch: list[int]) -> dict[int, str]:
        payload = {
            "requests": [
                {
                    "indexName": "brewery",
                    "objectID": str(bid),
                    "attributesToRetrieve": ["brewery_id", "brewery_country"],
                }
                for bid in batch
            ]
        }
        req = urllib.request.Request(
            OBJECTS_URL,
            data=json.dumps(payload).encode("utf-8"),
            headers=_algolia_headers(),
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=25) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        out: dict[int, str] = {}
        for item in data.get("results") or []:
            if not item or not item.get("brewery_id"):
                continue
            ctry = (item.get("brewery_country") or "").strip()
            if ctry:
                out[int(item["brewery_id"])] = ctry
        return out

    merged: dict[int, str] = {}
    if len(batches) == 1 or workers <= 1:
        for b in batches:
            merged.update(_fetch(b))
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            for res in pool.map(_fetch, batches):
                merged.update(res)
    return merged


def fetch_beers_by_ids(
    bids: list[int],
    *,
    batch_size: int = 500,
    workers: int = 4,
    include_country: bool = True,
) -> dict[int, dict[str, Any]]:
    """Fetch fresh Untappd beer metadata + ratings (and brewery country) by BID via Algolia `/objects`."""
    unique_bids = sorted({int(b) for b in bids if b})
    if not unique_bids:
        return {}
    batches = [unique_bids[i : i + batch_size] for i in range(0, len(unique_bids), batch_size)]

    def _fetch(batch: list[int]) -> dict[int, dict[str, Any]]:
        payload = {"requests": [{"indexName": "beer", "objectID": str(b)} for b in batch]}
        req = urllib.request.Request(
            OBJECTS_URL,
            data=json.dumps(payload).encode("utf-8"),
            headers=_algolia_headers(),
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=25) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        out: dict[int, dict[str, Any]] = {}
        for item in data.get("results") or []:
            if not item or not item.get("bid"):
                continue
            norm = normalize_untappd_hit(item)
            out[int(norm["bid"])] = norm
        return out

    merged: dict[int, dict[str, Any]] = {}
    if len(batches) == 1 or workers <= 1:
        for b in batches:
            merged.update(_fetch(b))
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            for res in pool.map(_fetch, batches):
                merged.update(res)

    if include_country and merged:
        brewery_ids = [int(v["brewery_id"]) for v in merged.values() if v.get("brewery_id") and not v.get("country")]
        if brewery_ids:
            countries = fetch_brewery_countries(brewery_ids, batch_size=batch_size, workers=workers)
            for rec in merged.values():
                brid = rec.get("brewery_id")
                if brid and not rec.get("country") and int(brid) in countries:
                    rec["country"] = countries[int(brid)]

    return merged


def check_uk_unrated_variant(item: dict[str, Any]) -> str | None:
    """Reject UK licence-brewed / ABV-cut continental beers that lack a dedicated UK Untappd entry."""
    title = (item.get("title") or "").strip()
    tl = title.lower()
    is_af = bool(item.get("is_alcohol_free"))
    abv = item.get("abv")
    origin = (item.get("origin") or "").lower()
    brewer = (item.get("brewer") or "").lower()

    if is_af or (abv is not None and float(abv) <= 0.55):
        return None
    if "stella" in tl and "artois" in tl and "unfiltered" not in tl and "cidre" not in tl:
        if abv is None or float(abv) < 4.9:
            return "uk_variant_no_untappd_entry(stella_uk_4.6)"
    if "perfect draft" in tl or "perfectdraft" in tl:
        return "uk_keg_excluded(perfectdraft)"
    if "san miguel" in tl and "gluten" not in tl and "radler" not in tl:
        if abv is None or float(abv) <= 5.1:
            return "uk_variant_no_untappd_entry(san_miguel_uk_5.0)"
    if "estrella damm" in tl and "inedit" not in tl and "inédit" not in tl and "daura" not in tl:
        if abv is None or float(abv) <= 4.8:
            return "uk_variant_no_untappd_entry(estrella_damm_uk_4.6)"
    if "moretti" in tl and "sale di mare" not in tl and "la rossa" not in tl:
        if "italy" not in origin or "united kingdom" in origin or "uk" in origin or not origin:
            return "uk_variant_no_untappd_entry(moretti_uk_manchester)"
    if re.search(r"\bheineken\b", tl) and "silver" not in tl:
        is_can = any(k in tl for k in ("can", "cans", "440ml", "500ml", "568ml", "pint"))
        uk_origin = any(k in f"{origin} {brewer}" for k in ("united kingdom", "uk", "manchester", "heineken uk"))
        nl_only = ("netherlands" in origin or "holland" in origin) and not uk_origin
        if (is_can or uk_origin) and not nl_only:
            return "uk_variant_no_untappd_entry(heineken_uk_manchester)"
    return None


def score_candidate(row: dict[str, Any], hit: dict[str, Any]) -> tuple[float, str]:
    title = row.get("title") or ""
    brand = (row.get("brand") or "").strip()
    is_af = bool(row.get("is_alcohol_free")) or bool(
        re.search(r"\b0[.,]0\b|alcoholvrij|alkoholfrei|non[- ]alcoholic", title, re.I)
    )
    store_abv = row.get("abv")

    h_name = hit.get("beer_name") or ""
    h_brew = hit.get("brewery_name") or ""
    h_type = (hit.get("type_name") or "").lower()
    h_abv = float(hit.get("beer_abv") or 0)
    h_na = bool(hit.get("is_non_alcoholic")) or h_abv <= 0.55
    h_cnt = int(hit.get("rating_count") or 0)

    if is_af != h_na:
        return -10.0, "na_mismatch"

    src_is_cider = bool(re.search(r"\b(cider|cidre|perry|scrumpy)\b", f"{brand} {title}", re.I))
    cand_is_cider = ("cider" in h_type) or ("perry" in h_type)
    if src_is_cider != cand_is_cider:
        return -10.0, "cider_mismatch"

    src_clean_len = re.sub(r"\b\d+\s*[x×]\s*\d+(?:[.,]\d+)?\s*(?:ml|cl|ltr|litre|liter|l)\b", " ", title, flags=re.I)
    src_clean_len = re.sub(r"\b\d+(?:[.,]\d+)?\s*(?:ml|cl|ltr|litre|liter|l)\b", " ", src_clean_len, flags=re.I)
    if len(_tokens(f"{brand} {src_clean_len}", drop_stops=True)) == 1 and norm_text(src_clean_len) != norm_text(h_name):
        return -3.0, "single_generic_token_non_exact"

    if store_abv is not None and not is_af and h_abv > 0 and abs(float(store_abv) - h_abv) > 1.5:
        return -5.0, f"abv_mismatch({store_abv} vs {h_abv})"

    src_full = norm_text(f"{brand} {title}")
    cand_full = norm_text(f"{h_brew} {h_name}")
    cand_name = norm_text(h_name)
    cand_brew = norm_text(h_brew)

    title_clean = re.sub(r"\b\d+\s*\+\s*\d+\b", " ", title)
    title_clean = re.sub(r"\b\d+\s*[x×]\s*\d+(?:[.,]\d+)?\s*(?:ml|cl|ltr|litre|liter|l)\b", " ", title_clean, flags=re.I)
    title_clean = re.sub(r"\b\d+(?:[.,]\d+)?\s*(?:ml|cl|ltr|litre|liter|l)\b", " ", title_clean, flags=re.I)
    title_clean = re.sub(r"\b\d{1,2}(?:[.,]\d)?\s*%\b", " ", title_clean)
    src_toks = _tokens(f"{brand} {title_clean}", drop_stops=True)
    src_all = _tokens(f"{brand} {title_clean}", drop_stops=False)
    cand_toks = _tokens(f"{h_brew} {h_name}", drop_stops=True)
    cand_brew_toks = _tokens(h_brew, drop_stops=True)
    brand_norm = norm_text(brand)
    brand_toks = set() if brand_norm in GENERIC_BRANDS else _tokens(brand, drop_stops=True)

    if not src_toks or not cand_toks:
        return -1.0, "empty_tokens"

    overlap = src_toks & cand_toks
    distinctive_src = src_toks - GENERIC_STYLE_WORDS - GENERIC_BRANDS
    distinctive_cand = cand_toks - GENERIC_STYLE_WORDS - GENERIC_BRANDS
    dist_overlap = distinctive_src & distinctive_cand

    if brand_norm == "brand" and "brand bierbrouwerij" not in cand_brew and cand_brew != "brand":
        return -4.0, f"brand_brewery_mismatch({h_brew})"

    brand_hit = bool(brand_toks and (brand_toks & (cand_brew_toks | _tokens(h_name, drop_stops=True))))
    if not dist_overlap and not brand_hit:
        return -2.0, "no_distinctive_overlap"

    style_pen = 0.0
    src_style_ctx = f"{src_full} {(row.get('category') or '').lower()}"
    if re.search(r"\b(pils|pilsener|pilsner)\b", src_full) and not any(
        k in h_type for k in ("pils", "lager", "helles", "kölsch", "kolsch", "kellerbier", "non-alcoholic")
    ):
        style_pen -= 0.55
    if re.search(r"\b(witbier|weizen|weissbier|hefeweizen|hefe weiss)\b", src_full) and not any(
        k in h_type for k in ("wheat", "wit", "weizen", "weiss")
    ):
        style_pen -= 0.55
    if re.search(r"\b(ipa|neipa)\b", src_full) and not any(k in h_type for k in ("ipa", "pale ale", "ipl")):
        style_pen -= 0.55
    if re.search(r"\btripel\b", src_full) and not any(k in h_type for k in ("tripel", "strong golden")):
        style_pen -= 0.40
    if re.search(r"\bquadrup(?:el|le)\b", src_full) and not any(k in h_type for k in ("quadrupel", "strong dark")):
        style_pen -= 0.40
    if re.search(r"\bbitter\b", src_style_ctx) and any(k in h_type for k in ("stout", "porter", "sour", "lager", "pilsner")):
        return -5.0, f"style_contradiction(bitter vs {h_type})"
    if re.search(r"\b(stout|porter)\b", src_full) and any(k in h_type for k in ("lager", "pilsner", "wheat", "wit")):
        return -5.0, f"style_contradiction(dark vs {h_type})"
    if (
        re.search(r"\b(ale|pale ale|golden ale|amber ale)\b", src_full)
        and not re.search(r"\b(stout|porter|dark|black)\b", src_full)
        and any(k in h_type for k in ("stout", "porter"))
    ):
        return -5.0, f"style_contradiction(ale vs {h_type})"

    src_nums = set(re.findall(r"(?<![0-9])(666|6\.66|1664|1936|1845|1906|1898)(?![0-9])", f"{brand} {title}"))
    cand_nums = set(re.findall(r"(?<![0-9])(666|6\.66|1664|1936|1845|1906|1898)(?![0-9])", f"{h_brew} {h_name}"))
    if src_nums and not (src_nums & cand_nums):
        return -4.0, f"numeric_variant_mismatch({sorted(src_nums)} vs {sorted(cand_nums)})"

    src_cov = len(overlap) / max(1, len(src_toks))
    name_cov = len(src_all & _tokens(h_name, drop_stops=False)) / max(1, len(_tokens(h_name, drop_stops=False)))

    brew_bonus = 0.0
    if brand and brand_norm not in GENERIC_BRANDS:
        if brand_norm and (brand_norm in cand_brew or cand_brew in brand_norm or brand_norm in cand_name):
            brew_bonus = 0.30
        elif brand_hit:
            brew_bonus = 0.22
        elif row.get("store") == "beerrepublic":
            return -3.0, f"br_brewery_mismatch({brand} vs {h_brew})"
    elif cand_brew_toks and (cand_brew_toks & distinctive_src):
        brew_bonus = 0.20

    exact_bonus = 0.0
    if cand_name and len(cand_name) >= 4 and cand_name in src_full:
        exact_bonus = 0.22
    elif src_full and cand_full and src_full == cand_full:
        exact_bonus = 0.35

    abv_bonus = 0.0
    if store_abv is not None and h_abv > 0:
        diff = abs(float(store_abv) - h_abv)
        abv_bonus = 0.18 if diff <= 0.3 else (0.08 if diff <= 0.8 else -0.15)

    if brew_bonus == 0.0 and len(src_toks) >= 2 and cand_brew_toks and not (cand_brew_toks & src_all):
        brew_bonus -= 0.45

    edition_pen = 0.0
    unprompted_variants = (
        "proeftuin", "vatgerijpt", "tarwewijn", "heritage", "mega blend", "horal",
        "gisttank", "barrel aged", "barrel selection", "bourbon", "whisky", "whiskey",
        "rum", "rhum", "gin", "oak aged", "dunkel", "kristall", "dark", "special edition",
        "grand cru", "cuvee", "reserve", "reserva", "limited", "radler", "kriek",
        "cherry", "mango", "lemon", "grapefruit", "coffee", "cold brew", "nitro",
        "milk", "chocolate", "vanilla", "coconut", "peanut", "marshmallow", "ruby", "unfiltered",
    )
    for kw in unprompted_variants:
        if kw in cand_full and kw not in src_full:
            if kw in ("whisky", "whiskey") and ("whisky" in src_full or "whiskey" in src_full):
                continue
            if kw in ("rum", "rhum") and ("rum" in src_full or "rhum" in src_full):
                continue
            edition_pen -= 0.35

    barrel_cues = (
        "barrel aged", "oak aged", "vatgerijpt", "bourbon", "whisky", "whiskey",
        "rum", "rhum", "cognac", "calvados", "sherry", "sauternes", "unfiltered",
        "cold brew", "coffee", "gluten free",
    )
    for kw in barrel_cues:
        if kw in src_full and kw not in cand_full:
            if kw in ("whisky", "whiskey") and ("whisky" in cand_full or "whiskey" in cand_full):
                continue
            if kw in ("rum", "rhum") and ("rum" in cand_full or "rhum" in cand_full):
                continue
            edition_pen -= 0.45

    src_vnums = src_all & VARIANT_NUMBERS
    cand_vnums = _tokens(h_name, drop_stops=False) & VARIANT_NUMBERS
    if src_vnums and cand_vnums and not (src_vnums & cand_vnums):
        edition_pen -= 0.55

    cand_years = set(re.findall(r"\b(19\d{2}|20\d{2})\b", cand_name))
    src_years = set(re.findall(r"\b(19\d{2}|20\d{2})\b", src_full))
    if cand_years - src_years:
        edition_pen -= 0.30

    pop_bonus = (
        0.18 if h_cnt >= 50000 else
        0.12 if h_cnt >= 5000 else
        0.06 if h_cnt >= 500 else
        0.02 if h_cnt >= 50 else
        -0.12 if h_cnt < 15 else 0.0
    )

    score = (0.45 * src_cov) + (0.35 * name_cov) + brew_bonus + exact_bonus + abv_bonus + edition_pen + style_pen + pop_bonus
    reason = f"src={src_cov:.2f} name={name_cov:.2f} brew={brew_bonus:.2f} ex={exact_bonus:.2f} ed={edition_pen:.2f} st={style_pen:.2f} pop={pop_bonus:.2f}"
    return round(score, 3), reason


def match_beer_listings(
    listings: list[dict[str, Any]],
    *,
    is_gb: bool = False,
    min_score: float = 0.72,
) -> list[dict[str, Any]]:
    """Match unseen NL or GB beer listings to Untappd via Algolia."""
    if not listings:
        return []

    explicit_meta: dict[int, dict[str, Any]] = {}
    if is_gb:
        explicit_meta = fetch_beers_by_ids([bid for _, bid, _ in UK_EXPLICIT_BIDS])

    results: list[dict[str, Any]] = []
    to_query: list[tuple[dict[str, Any], list[tuple[str, bool]]]] = []
    unique_queries: list[tuple[str, bool]] = []
    q_seen: set[tuple[str, bool]] = set()

    for item in listings:
        store = str(item["store"])
        drink = str(item.get("drink") or ("beer_gb" if is_gb else "beer"))
        sku = str(item["sku"])

        if is_gb:
            unrated_reason = check_uk_unrated_variant(item)
            if unrated_reason:
                results.append(
                    {
                        "store": store,
                        "drink": drink,
                        "sku": sku,
                        "match_status": "uk_variant_unrated",
                        "reason": unrated_reason,
                    }
                )
                continue

            explicit_hit = None
            if not item.get("is_alcohol_free") and (item.get("abv") is None or float(item["abv"]) > 0.55):
                for pat, bid, tag in UK_EXPLICIT_BIDS:
                    if pat.search(item.get("title") or "") and bid in explicit_meta:
                        u_abv = float(explicit_meta[bid].get("beer_abv") or 0)
                        s_abv = item.get("abv")
                        if s_abv is None or abs(float(s_abv) - u_abv) <= 0.45:
                            explicit_hit = (bid, tag)
                            break
            if explicit_hit:
                bid, tag = explicit_hit
                meta = explicit_meta[bid]
                results.append(
                    {
                        "store": store,
                        "drink": drink,
                        "sku": sku,
                        "match_status": "matched",
                        "reason": tag,
                        **meta,
                    }
                )
                continue

        qs = build_store_queries(item)
        to_query.append((item, qs))
        for q in qs:
            if q not in q_seen:
                q_seen.add(q)
                unique_queries.append(q)

    if unique_queries:
        hit_lists = algolia_batch(unique_queries, hits_per_page=8)
        query_hits = dict(zip(unique_queries, hit_lists))
        for item, qs in to_query:
            store = str(item["store"])
            drink = str(item.get("drink") or ("beer_gb" if is_gb else "beer"))
            sku = str(item["sku"])
            cands: dict[int, dict[str, Any]] = {}
            for q in qs:
                for h in query_hits.get(q, [])[:8]:
                    cands.setdefault(int(h["bid"]), h)

            scored = sorted(
                ((score_candidate(item, h)[0], h, score_candidate(item, h)[1]) for h in cands.values()),
                key=lambda t: t[0],
                reverse=True,
            )
            best_score = scored[0][0] if scored else -99.0
            best_hit = scored[0][1] if scored else None
            best_reason = scored[0][2] if scored else "no_hits"
            is_tie = (
                len(scored) >= 2
                and best_score >= min_score
                and (best_score - scored[1][0]) < 0.03
                and int(scored[0][1]["bid"]) != int(scored[1][1]["bid"])
            )

            if best_hit is not None and best_score >= min_score and not is_tie:
                s_abv = item.get("abv")
                h_abv = float(best_hit.get("beer_abv") or 0)
                if is_gb and s_abv is not None and float(s_abv) > 0.55 and h_abv > 0.55 and abs(float(s_abv) - h_abv) > 0.4:
                    results.append(
                        {
                            "store": store,
                            "drink": drink,
                            "sku": sku,
                            "match_status": "uk_variant_unrated",
                            "reason": f"abv_cut({s_abv} vs {h_abv})",
                        }
                    )
                    continue
                meta = normalize_untappd_hit(best_hit)
                results.append(
                    {
                        "store": store,
                        "drink": drink,
                        "sku": sku,
                        "match_status": "matched",
                        "confidence": best_score,
                        "reason": best_reason,
                        **meta,
                    }
                )
            elif is_tie:
                results.append(
                    {
                        "store": store,
                        "drink": drink,
                        "sku": sku,
                        "match_status": "ambiguous",
                        "reason": f"tie({scored[0][1]['bid']} vs {scored[1][1]['bid']})",
                    }
                )
            else:
                results.append(
                    {
                        "store": store,
                        "drink": drink,
                        "sku": sku,
                        "match_status": "unmatched",
                        "reason": best_reason,
                    }
                )

    # Populate brewery country on all newly matched results in one batched lookup
    missing_country_brids = [
        int(r["brewery_id"])
        for r in results
        if r.get("match_status") == "matched" and r.get("brewery_id") and not r.get("country")
    ]
    if missing_country_brids:
        countries = fetch_brewery_countries(missing_country_brids)
        for r in results:
            brid = r.get("brewery_id")
            if brid and not r.get("country") and int(brid) in countries:
                r["country"] = countries[int(brid)]

    return results
