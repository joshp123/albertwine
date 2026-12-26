"""Bitter-Lesson LLM wine and beer classifier (stdlib OpenAI-compatible HTTP client).

Zero hand-crafted matching regexes or heuristic scorers:
1. Finds active listings in `data/listings/` that have no match in `data/matches/`
   or whose `listing_identity_hash` changed or is missing (ignoring price-only changes).
2. Fetches Vivino (wine) or Untappd (beer) Algolia search candidates for each pending listing.
3. Calls an OpenAI-compatible Chat Completions endpoint (`ALBERTWINE_LLM_URL`,
   `ALBERTWINE_LLM_MODEL`, `ALBERTWINE_LLM_API_KEY`) to classify each listing and
   pick the exact rating-provider ID (strictly validated against the returned candidates).
4. Writes only the new/updated match records into `data/matches/YYYY/YYYY-MM-DD.jsonl`.
"""

from __future__ import annotations

import concurrent.futures
import json
import os
import sys
import urllib.request
from itertools import zip_longest
from pathlib import Path
from typing import Any

from albertwine.delta import (
    beer_identity,
    listing_identity_hash,
    replay_deltas,
    write_daily_delta,
)
from albertwine.ratings import untappd, vivino

SYSTEM_PROMPT = """You are classifying Dutch supermarket and wine-shop product listings for a wine value-for-money site.
For each input item (which includes top Vivino search candidates), determine what the product actually is and which exact Vivino wine ID (if any) it matches.

Return a JSON object: {"results": [ ... ]} with one entry per input `(store, sku)`.
Each entry MUST have:
- "store": string (exact input store)
- "sku": string (exact input sku)
- "sellable_wine": bool (true for single wine bottles and 2L-3L box wines; false for multi-bottle cases/packs, gift sets with glasses, 0.0% alcohol-free, cooking wine, cocktails/gluhwein/sangria, non-wine)
- "color": one of "red", "white", "rose", "sparkling", "fortified", "dessert", "other" (use the wine's true color, fixing shop mis-tags)
- "volume_ml": integer or null (e.g. 750, 375, 1500, 3000)
- "own_label": bool (true if generic supermarket own-label / unbranded house wine with no matching Vivino wine)
- "vivino_wine_id": integer or null (ONLY an exact `id` from that item's provided `vivino_candidates` list; never match plain regional wines to Premier/Grand Cru or different cuvees; null if not found or own_label or not sellable_wine)
- "main_grape": string or null (ONLY an exact grape string from the matched candidate's `grapes` list; pick the single dominant/primary grape variety for that wine or appellation, or null if unmatched, no grapes listed, or a truly equal blend with no dominant grape)
- "style": for red pick one of "Smooth & easy", "Bold & dry", "Rich & fruity"; for white pick one of "Crisp & dry", "Full & rich", "Off-dry & sweet"; for rose or sparkling pick "Dry" or "Sweet"; else null
- "taste_note": one plain English sentence (max 12 words) on how the wine tastes for a non-expert (or null if not sellable_wine)
- "confidence": "high", "medium", or "low"
- "reason": short note (<=12 words)"""

MAIN_GRAPE_SYSTEM_PROMPT = """You are identifying the dominant (primary) grape variety for multi-grape wines.
For each wine in `items`, look at its `winery`, `name`, `region`, `country`, `color`, and `grapes` list (the grapes Vivino lists for this wine).

Return a JSON object: {"results": [ ... ]} with one entry per input `vivino_wine_id`.
Each entry MUST have:
- "vivino_wine_id": integer (exact input vivino_wine_id)
- "main_grape": string or null
  - MUST be either an EXACT string from that wine's `grapes` list, or null.
  - Pick the single dominant grape variety when one leads by title, producer cuvee, or classic appellation blend (e.g. Left Bank Bordeaux -> Cabernet Sauvignon; Saint-Emilion/Pomerol/Right Bank -> Merlot; Rioja -> Tempranillo; Chianti/Brunello/Rosso di Montalcino -> Sangiovese; Valpolicella/Ripasso/Amarone -> Corvina; Chateauneuf-du-Pape/Cotes du Rhone/Gigondas -> Grenache; Cava -> Macabeo; Port -> Touriga Nacional; Vinho Verde -> Loureiro or Alvarinho if named; Primitivo/Appassimento -> Primitivo if listed).
  - Return null ONLY when it is a truly equal or unidentifiable blend with no clear leading grape."""

BEER_SYSTEM_PROMPT = """You are matching Dutch and UK supermarket beer and cider listings to their exact Untappd beer entry.
For each item in `items`, inspect all retailer fields (`market`, `store`, `title`, `brand`, `category`, `size`, `pack_count`, `unit_ml`, `volume_l`, `abv`, `is_alcohol_free`, `origin`, `brewer`, `product_url`) and the `untappd_candidates` list.

Return a JSON object: {"results": [ ... ]} with one entry per input `(store, sku)`.
Each entry MUST have:
- "store": string (exact input store)
- "sku": string (exact input sku)
- "bid": integer or null (ONLY an exact `bid` from that item's `untappd_candidates` list, or null if none is a true match)
- "status": one of "matched", "uk_variant_unrated", or "unmatched"
- "reason": short note (<=12 words)

Strict accuracy rules:
1. NEVER invent a `bid` outside `untappd_candidates`.
2. Candidates intentionally omit ratings and popularity; match strictly on product identity (brewery/brand, beer name, variant/flavour, style, ABV, origin/brewer, alcohol-free status).
3. Exact product and variant only. Never substitute a flagship or sibling beer. If the evidence is insufficient, return unmatched. Do not assume ABV or origin merely from the market.
4. For GB, check for UK-specific recipes and local brewing under licence BEFORE matching names. Equal ABV is insufficient. A UK-brewed version of an imported brand needs its own matching entry. Otherwise return uk_variant_unrated and a null bid. For example, a Moretti made by Heineken UK cannot take the Italian beer's rating even when both are 4.6%. When a brand has distinct UK and overseas versions and the listing doesn't distinguish them, abstain. Candidate country is the brewery's home country, not proof of where this pack was made.
5. Distinguish zero, low-alcohol and regular variants. Do not substitute 0.0% for 0.5% or vice versa. A missing ABV does not mean zero.
6. Supermarket own-label beers (e.g. Brouwers, Kordaat, Schultenbräu, Galahad, Sainte Etienne, Taurus, M&S, Sainsbury's) ONLY match if Untappd actually has that exact supermarket/brand entry; never match them to a third-party brand.
7. Exclude non-beer/non-cider items, gift sets, mixed packs, kegs, packs requiring separate dispensing equipment and hard seltzers. Return unmatched with `bid: null`."""

MAX_BEER_CANDIDATES = 15


def _candidate_queries(listing: dict[str, Any]) -> list[str]:
    title = str(listing.get("title") or "").strip()
    brand = str(listing.get("brand") or "").strip()
    queries = []
    if brand and brand.lower() not in title.lower():
        queries.append(f"{brand} {title}".strip())
    if title:
        queries.append(title)
    return queries


def _call_openai_compat(
    batch_payload: list[dict[str, Any]],
    *,
    api_url: str,
    model: str,
    api_key: str | None,
    system_prompt: str,
) -> list[dict[str, Any]]:
    endpoint = api_url.rstrip("/")
    if not endpoint.endswith("/chat/completions"):
        endpoint = f"{endpoint}/chat/completions"

    body = {
        "model": model,
        "temperature": 0,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": json.dumps({"items": batch_payload}, ensure_ascii=False)},
        ],
    }
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    req = urllib.request.Request(
        endpoint,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=180) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    content = data["choices"][0]["message"]["content"]
    parsed = json.loads(content)
    if isinstance(parsed, dict) and isinstance(parsed.get("results"), list):
        return parsed["results"]
    if isinstance(parsed, list):
        return parsed
    raise ValueError("LLM response did not contain a `results` list")


def _run_llm_batches(
    payloads: list[list[dict[str, Any]]], *, system_prompt: str, label: str, workers: int
) -> list[list[dict[str, Any]] | None]:
    """Send each payload to the configured LLM. A batch that fails three times comes back as None."""
    api_url = os.environ.get("ALBERTWINE_LLM_URL", "https://api.openai.com/v1").strip()
    model = os.environ.get("ALBERTWINE_LLM_MODEL", "").strip()
    api_key = os.environ.get("ALBERTWINE_LLM_API_KEY")
    if not model:
        raise RuntimeError(
            f"{label} has work for an LLM, but ALBERTWINE_LLM_MODEL is not set. "
            "Set ALBERTWINE_LLM_URL, ALBERTWINE_LLM_MODEL, and ALBERTWINE_LLM_API_KEY (any OpenAI-compatible API)."
        )

    def run(number_and_payload: tuple[int, list[dict[str, Any]]]) -> list[dict[str, Any]] | None:
        number, payload = number_and_payload
        for attempt in range(3):
            try:
                return _call_openai_compat(
                    payload, api_url=api_url, model=model, api_key=api_key, system_prompt=system_prompt
                )
            except Exception as exc:
                if attempt == 2:
                    print(
                        f"[{label}] batch {number}/{len(payloads)} failed: {type(exc).__name__}: {exc}", file=sys.stderr
                    )
        return None

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(run, enumerate(payloads, 1)))


def classify_pending_wines(
    *,
    data_dir: Path,
    day: str,
    limit: int = 0,
    batch_size: int = 20,
    workers: int = 6,
    stores: set[str] | None = None,
) -> dict[str, int]:
    """Classify unseen or identity-changed wine listings and write daily match deltas."""
    listings, _ = replay_deltas(data_dir / "listings", drink="wine")
    matches, _ = replay_deltas(data_dir / "matches", drink="wine")

    pending: list[tuple[tuple[str, str, str], dict[str, Any], str]] = []
    for key, listing in sorted(listings.items()):
        store, _drink, _sku = key
        if stores and store not in stores:
            continue
        lhash = listing_identity_hash(listing)
        prev = matches.get(key)
        if prev is not None and (prev.get("listing_hash") in (None, lhash)):
            continue
        pending.append((key, listing, lhash))

    if limit > 0:
        pending = pending[:limit]
    if not pending:
        return {"pending": 0, "classified": 0, "matched": 0}

    all_queries: list[str] = []
    for _, listing, _ in pending:
        all_queries.extend(_candidate_queries(listing))
    cand_by_query = vivino.search_batch(all_queries, hits=8)
    # Without its search results a wine would be stored as "no match" for good. Leave it for the next run.
    pending_n = len(pending)
    pending = [p for p in pending if all(q in cand_by_query for q in _candidate_queries(p[1]))]

    updated_matches = {k: dict(v) for k, v in matches.items()}
    touched_scopes: set[tuple[str, str]] = set()
    classified = 0
    matched = 0
    failed_batches = 0

    payloads: list[list[dict[str, Any]]] = []
    allowed_cands: dict[tuple[str, str], dict[int, dict[str, Any]]] = {}
    for i in range(0, len(pending), batch_size):
        batch_payload: list[dict[str, Any]] = []

        for (store, _drink, sku), listing, _lhash in pending[i : i + batch_size]:
            cands_by_id: dict[int, dict[str, Any]] = {}
            for q in _candidate_queries(listing):
                for h in cand_by_query[q]:
                    if h.get("id"):
                        cands_by_id.setdefault(int(h["id"]), h)
            allowed_cands[(store, sku)] = cands_by_id
            batch_payload.append(
                {
                    "store": store,
                    "sku": sku,
                    "title": listing.get("title"),
                    "brand": listing.get("brand"),
                    "category": listing.get("category"),
                    "size": listing.get("size"),
                    "volume_ml": listing.get("volume_ml"),
                    "price_eur": listing.get("price_eur"),
                    "country": listing.get("country"),
                    "region": listing.get("region"),
                    "grape": listing.get("grape"),
                    "vivino_candidates": list(cands_by_id.values())[:10],
                }
            )
        payloads.append(batch_payload)

    hash_by_listing = {(store, sku): lhash for (store, _drink, sku), _, lhash in pending}
    for rows in _run_llm_batches(payloads, system_prompt=SYSTEM_PROMPT, label="classify", workers=workers):
        if rows is None:
            failed_batches += 1
            continue
        for r in rows:
            if not isinstance(r, dict):
                continue
            st = str(r.get("store") or "")
            sku = str(r.get("sku") or "")
            if (st, sku) not in allowed_cands:
                continue
            vid = r.get("vivino_wine_id")
            cand = None
            if vid is not None:
                try:
                    cand = allowed_cands[(st, sku)].get(int(vid))
                except (TypeError, ValueError):
                    cand = None
            if vid and not cand:
                # Never accept hallucinated Vivino IDs not returned by Algolia search.
                vid = None

            cand_grapes = (cand or {}).get("grapes") or []
            main_grape = r.get("main_grape") if r.get("main_grape") in cand_grapes else None

            rec: dict[str, Any] = {
                "store": st,
                "drink": "wine",
                "sku": sku,
                "listing_hash": hash_by_listing[(st, sku)],
                "sellable_wine": bool(r.get("sellable_wine")),
                "color": r.get("color") or "other",
                "volume_ml": r.get("volume_ml"),
                "own_label": bool(r.get("own_label")),
                "vivino_wine_id": int(cand["id"]) if cand else None,
                "vivino_winery": cand.get("winery") if cand else None,
                "vivino_name": cand.get("name") if cand else None,
                "vivino_country": cand.get("country") if cand else None,
                "vivino_region": cand.get("region") if cand else None,
                "vivino_grapes": cand_grapes or None,
                "main_grape": main_grape,
                "main_grape_checked": True if (len(cand_grapes) >= 2 and main_grape is None) else None,
                "vivino_rating": cand.get("rating") if cand else None,
                "vivino_ratings_count": cand.get("ratings_count") if cand else None,
                "style": r.get("style"),
                "taste_note": r.get("taste_note"),
                "confidence": r.get("confidence") or "medium",
                "reason": r.get("reason"),
            }
            updated_matches[(st, "wine", sku)] = {k: v for k, v in rec.items() if v is not None}
            touched_scopes.add((st, "wine"))
            classified += 1
            if cand:
                matched += 1

    if touched_scopes:
        write_daily_delta(data_dir / "matches", day, updated_matches, touched_scopes=touched_scopes)

    return {
        "pending": pending_n,
        "classified": classified,
        "matched": matched,
        "failed_searches": pending_n - len(pending),
        "failed_batches": failed_batches,
    }


def classify_main_grapes(
    *,
    data_dir: Path,
    day: str,
    limit: int = 0,
    batch_size: int = 40,
    workers: int = 6,
) -> dict[str, int]:
    """Identify the dominant grape for multi-grape matched wines using an OpenAI-compatible LLM.

    Groups by unique `vivino_wine_id` so each distinct blend is classified once across all shops.
    A single-grape wine needs no answer: the exporter shows its only grape.
    """
    matches, _ = replay_deltas(data_dir / "matches", drink="wine")
    updated = {k: dict(v) for k, v in matches.items()}
    touched_scopes: set[tuple[str, str]] = set()

    blends_by_vid: dict[int, dict[str, Any]] = {}
    keys_by_vid: dict[int, list[tuple[str, str, str]]] = {}

    for key, m in sorted(matches.items()):
        vid = m.get("vivino_wine_id")
        grapes = m.get("vivino_grapes")
        if not vid or not grapes or len(grapes) == 1:
            continue
        if m.get("main_grape") in grapes or m.get("main_grape_checked"):
            continue
        keys_by_vid.setdefault(vid, []).append(key)
        blends_by_vid.setdefault(
            vid,
            {
                "vivino_wine_id": vid,
                "winery": m.get("vivino_winery"),
                "name": m.get("vivino_name"),
                "region": m.get("vivino_region"),
                "country": m.get("vivino_country"),
                "color": m.get("color"),
                "grapes": grapes,
            },
        )

    pending_vids = sorted(blends_by_vid.keys())
    if limit > 0:
        pending_vids = pending_vids[:limit]

    picked_wines = 0
    null_blends = 0
    failed_batches = 0

    chunks = [
        [blends_by_vid[v] for v in pending_vids[i : i + batch_size]] for i in range(0, len(pending_vids), batch_size)
    ]
    if chunks:
        results = _run_llm_batches(
            chunks, system_prompt=MAIN_GRAPE_SYSTEM_PROMPT, label="classify-grapes", workers=workers
        )
        for chunk, rows in zip(chunks, results):
            if rows is None:
                failed_batches += 1
                continue
            result_by_vid: dict[int, Any] = {}
            for r in rows:
                try:
                    result_by_vid[int(r["vivino_wine_id"])] = r.get("main_grape")
                except (AttributeError, KeyError, TypeError, ValueError):
                    continue
            for item in chunk:
                vid = item["vivino_wine_id"]
                if vid not in result_by_vid:
                    continue
                main_grape = result_by_vid[vid] if result_by_vid[vid] in item["grapes"] else None
                if main_grape:
                    picked_wines += 1
                else:
                    null_blends += 1
                for key in keys_by_vid[vid]:
                    rec = dict(updated[key])
                    if main_grape:
                        rec["main_grape"] = main_grape
                    else:
                        rec.pop("main_grape", None)
                        rec["main_grape_checked"] = True
                    updated[key] = rec
                    touched_scopes.add((key[0], "wine"))

    if touched_scopes:
        write_daily_delta(data_dir / "matches", day, updated, touched_scopes=touched_scopes)

    return {
        "pending_blends": len(pending_vids),
        "picked_blends": picked_wines,
        "equal_blends": null_blends,
        "failed_batches": failed_batches,
    }


def merge_beer_candidates(
    queries: list[str],
    hits_by_query: dict[str, list[dict[str, Any]]],
    *,
    limit: int = MAX_BEER_CANDIDATES,
) -> dict[int, dict[str, Any]]:
    """Deduplicate normalized Untappd candidates round-robin across queries up to `limit`."""
    merged: dict[int, dict[str, Any]] = {}
    for level in zip_longest(*(hits_by_query[q] for q in queries)):
        for hit in level:
            if hit and hit.get("bid") and int(hit["bid"]) not in merged:
                merged[int(hit["bid"])] = untappd.normalize_untappd_hit(hit)
                if len(merged) >= limit:
                    return merged
    return merged


def build_beer_llm_payload(
    listing: dict[str, Any],
    candidates: list[dict[str, Any]],
    *,
    drink: str,
) -> dict[str, Any]:
    """Build one beer LLM input item with raw retailer context and rating-free Untappd candidates."""
    return {
        "store": str(listing["store"]),
        "sku": str(listing["sku"]),
        "market": "GB" if drink == "beer_gb" else "NL",
        **beer_identity(listing),
        "untappd_candidates": [
            {
                ck: cv
                for ck, cv in {
                    "bid": c["bid"],
                    "beer_name": c.get("beer_name"),
                    "brewery_name": c.get("brewery_name"),
                    "style": c.get("type_name"),
                    "abv": c.get("beer_abv"),
                    "is_non_alcoholic": bool(c.get("is_non_alcoholic")),
                    "country": c.get("country"),
                }.items()
                if cv is not None
            }
            for c in candidates
        ],
    }


def apply_beer_match_decision(
    listing: dict[str, Any],
    decision: dict[str, Any],
    allowed_cands: dict[int, dict[str, Any]],
    *,
    drink: str,
    listing_hash: str,
) -> dict[str, Any]:
    """Validate one beer match decision against candidates and structural safety guards."""
    store = str(listing["store"])
    sku = str(listing["sku"])
    is_gb = drink == "beer_gb"

    cand = None
    bid = decision.get("bid")
    status = decision.get("status")
    if status == "matched" and type(bid) is int:
        cand = allowed_cands.get(bid)
    reason = str(decision.get("reason") or status)

    if cand is not None:
        src_abv = listing.get("abv")
        cand_abv = cand.get("beer_abv")
        src_is_af = untappd.is_alcohol_free_listing(listing)
        cand_is_af = bool(cand.get("is_non_alcoholic")) or (cand_abv is not None and float(cand_abv) <= 0.55)
        if cand_abv is None or (cand_abv == 0 and not cand.get("is_non_alcoholic") and not src_is_af):
            cand, status, reason = None, "unmatched", "missing_abv"
        elif src_is_af and float(cand_abv) > 0.55:
            cand, status, reason = None, "unmatched", "af_mismatch"
        elif not src_is_af and src_abv is not None and float(src_abv) > 0.55 and cand_is_af:
            cand, status, reason = None, "unmatched", "af_mismatch"
        elif is_gb and src_abv is not None and round(abs(float(src_abv) - float(cand_abv)), 2) >= 0.4:
            cand, status, reason = None, "uk_variant_unrated", f"abv_mismatch_uk ({src_abv} vs {cand_abv})"

    if cand is not None:
        rec = {
            "store": store,
            "drink": drink,
            "sku": sku,
            "listing_hash": listing_hash,
            "match_status": "matched",
            "reason": f"llm: {reason}",
            **cand,
        }
        return {k: v for k, v in rec.items() if v is not None}

    if status not in ("uk_variant_unrated", "unmatched"):
        status = "unmatched"
    return {
        "store": store,
        "drink": drink,
        "sku": sku,
        "listing_hash": listing_hash,
        "match_status": status,
        "reason": f"llm: {reason}",
    }


def classify_pending_beers(
    *,
    data_dir: Path,
    day: str,
    drink: str = "beer_gb",
    limit: int = 0,
    batch_size: int = 20,
    workers: int = 6,
    stores: set[str] | None = None,
    retry_unmatched: bool = False,
    reassess_all: bool = False,
) -> dict[str, int]:
    """Match NL or GB beers to Untappd strictly via LLM (no heuristic matcher or brand bypass)."""
    is_gb = drink == "beer_gb"
    listings, _ = replay_deltas(data_dir / "listings", drink=drink)
    matches, _ = replay_deltas(data_dir / "matches", drink=drink)

    pending: list[tuple[tuple[str, str, str], dict[str, Any], str]] = []
    for key, listing in sorted(listings.items()):
        store, _dr, _sku = key
        if stores and store not in stores:
            continue
        lhash = listing_identity_hash(listing)
        prev = matches.get(key)
        if not reassess_all and prev is not None and prev.get("listing_hash") == lhash:
            if not (retry_unmatched and prev.get("match_status") in ("unmatched", "ambiguous")):
                continue
        pending.append((key, listing, lhash))

    if limit > 0:
        pending = pending[:limit]
    if not pending:
        return {"pending": 0, "classified": 0, "matched": 0, "failed_searches": 0, "failed_batches": 0}

    queries_by_key: dict[tuple[str, str, str], list[str]] = {}
    all_queries: list[str] = []
    for key, listing, _ in pending:
        qs = untappd.build_beer_search_queries(listing, is_gb=is_gb)
        queries_by_key[key] = qs
        all_queries.extend(qs)

    hits_by_q = untappd.search_batch(all_queries, hits=8)
    pending_total = len(pending)
    pending = [p for p in pending if all(q in hits_by_q for q in queries_by_key[p[0]])]
    failed_searches = pending_total - len(pending)

    updated_matches = {k: dict(v) for k, v in matches.items()}
    touched_scopes: set[tuple[str, str]] = set()
    classified = 0
    matched = 0
    failed_batches = 0

    candidates = {
        key: merge_beer_candidates(queries_by_key[key], hits_by_q)
        for key, _, _ in pending
    }
    untappd._add_missing_countries(c for choices in candidates.values() for c in choices.values())
    items = []
    for key, listing, lhash in pending:
        store, _, sku = key
        if not candidates[key]:
            updated_matches[key] = {
                "store": store,
                "drink": drink,
                "sku": sku,
                "listing_hash": lhash,
                "match_status": "unmatched",
                "reason": "no_hits",
            }
            touched_scopes.add((store, drink))
            classified += 1
            continue
        items.append(build_beer_llm_payload(listing, list(candidates[key].values()), drink=drink))

    if items:
        payloads = [items[i : i + batch_size] for i in range(0, len(items), batch_size)]
        responses = _run_llm_batches(
            payloads, system_prompt=BEER_SYSTEM_PROMPT, label=f"classify-{drink}", workers=workers
        )
        for batch, rows in zip(payloads, responses, strict=True):
            expected = {(item["store"], item["sku"]) for item in batch}
            actual = {
                (str(r.get("store")), str(r.get("sku")))
                for r in rows or []
                if isinstance(r, dict) and "bid" in r and r.get("status") in ("matched", "unmatched", "uk_variant_unrated")
            }
            if not rows or actual != expected or len(rows) != len(expected):
                failed_batches += 1
                continue
            for r in rows:
                st, sku = str(r["store"]), str(r["sku"])
                key = (st, drink, sku)
                listing = listings[key]
                rec = apply_beer_match_decision(
                    listing, r, candidates[key], drink=drink, listing_hash=listing_identity_hash(listing)
                )
                updated_matches[key] = rec
                if rec.get("match_status") == "matched":
                    matched += 1
                touched_scopes.add((st, drink))
                classified += 1

    if touched_scopes:
        write_daily_delta(data_dir / "matches", day, updated_matches, touched_scopes=touched_scopes)

    return {
        "pending": pending_total,
        "classified": classified,
        "matched": matched,
        "failed_searches": failed_searches,
        "failed_batches": failed_batches,
    }
