"""Bitter-Lesson LLM wine classifier (stdlib OpenAI-compatible HTTP client).

Zero hand-crafted wine regexes or heuristic matchers:
1. Finds active wine listings in `data/listings/` that have no match in `data/matches/`
   or whose `listing_identity_hash` changed (ignoring price-only changes).
2. Fetches Vivino Algolia search candidates for each pending listing.
3. Calls an OpenAI-compatible Chat Completions endpoint (`ALBERTWINE_LLM_URL`,
   `ALBERTWINE_LLM_MODEL`, `ALBERTWINE_LLM_API_KEY`) to classify each listing and
   pick the exact Vivino wine ID (strictly validated against the returned candidates).
4. Writes only the new/updated match records into `data/matches/YYYY/YYYY-MM-DD.jsonl`.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.request
from pathlib import Path
from typing import Any

from albertwine.delta import (
    amsterdam_today,
    default_data_dir,
    listing_identity_hash,
    replay_deltas,
    write_daily_delta,
)
from albertwine.ratings import vivino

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
- "promo_english": short plain English promo label if the input has a discount/multibuy description, else null
- "style": for red pick one of "Smooth & easy", "Bold & dry", "Rich & fruity"; for white pick one of "Crisp & dry", "Full & rich", "Off-dry & sweet"; for rose or sparkling pick "Dry" or "Sweet"; else null
- "taste_note": one plain English sentence (max 12 words) on how the wine tastes for a non-expert (or null if not sellable_wine)
- "confidence": "high", "medium", or "low"
- "reason": short note (<=12 words)"""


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
    timeout: int = 180,
) -> list[dict[str, Any]]:
    endpoint = api_url.rstrip("/")
    if not endpoint.endswith("/chat/completions"):
        endpoint = f"{endpoint}/chat/completions"

    body = {
        "model": model,
        "temperature": 0,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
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
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    content = data["choices"][0]["message"]["content"]
    parsed = json.loads(content)
    if isinstance(parsed, dict) and isinstance(parsed.get("results"), list):
        return parsed["results"]
    if isinstance(parsed, list):
        return parsed
    raise ValueError("LLM response did not contain a `results` list")


def classify_pending_wines(
    *,
    data_dir: Path | None = None,
    day: str | None = None,
    limit: int = 0,
    batch_size: int = 20,
    stores: set[str] | None = None,
) -> dict[str, int]:
    """Classify unseen or identity-changed wine listings and write daily match deltas."""
    data_dir = data_dir or default_data_dir()
    day = day or amsterdam_today()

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

    api_url = os.environ.get("ALBERTWINE_LLM_URL", "https://api.openai.com/v1").strip()
    model = os.environ.get("ALBERTWINE_LLM_MODEL", "").strip()
    api_key = os.environ.get("ALBERTWINE_LLM_API_KEY") or os.environ.get("OPENAI_API_KEY")
    if not model:
        raise RuntimeError(
            f"{len(pending)} new/changed wine listings need classification, but ALBERTWINE_LLM_MODEL is not set. "
            "Set ALBERTWINE_LLM_URL, ALBERTWINE_LLM_MODEL, and ALBERTWINE_LLM_API_KEY (any OpenAI-compatible API)."
        )

    all_queries: list[str] = []
    for _, listing, _ in pending:
        all_queries.extend(_candidate_queries(listing))
    cand_by_query = vivino.search_batch(all_queries, hits=8)

    updated_matches = {k: dict(v) for k, v in matches.items()}
    touched_scopes: set[tuple[str, str]] = set()
    classified = 0
    matched = 0

    for i in range(0, len(pending), batch_size):
        chunk = pending[i : i + batch_size]
        batch_payload: list[dict[str, Any]] = []
        allowed_cands: dict[tuple[str, str], dict[int, dict[str, Any]]] = {}

        for (store, _drink, sku), listing, _lhash in chunk:
            cands_by_id: dict[int, dict[str, Any]] = {}
            for q in _candidate_queries(listing):
                for h in cand_by_query.get(q, []):
                    if isinstance(h, dict) and h.get("id"):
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
                    "discount_desc": listing.get("discount_desc") or listing.get("multibuy_desc"),
                    "country": listing.get("country"),
                    "region": listing.get("region"),
                    "grape": listing.get("grape"),
                    "vivino_candidates": list(cands_by_id.values())[:10],
                }
            )

        rows = _call_openai_compat(batch_payload, api_url=api_url, model=model, api_key=api_key)
        hash_map = {(k[0], k[2]): h for k, _, h in chunk}

        for r in rows:
            st = str(r.get("store") or "")
            sku = str(r.get("sku") or "")
            if (st, sku) not in allowed_cands:
                continue
            vid = r.get("vivino_wine_id")
            cand = allowed_cands[(st, sku)].get(int(vid)) if vid else None
            if vid and not cand:
                # Never accept hallucinated Vivino IDs not returned by Algolia search.
                vid = None

            rec: dict[str, Any] = {
                "store": st,
                "drink": "wine",
                "sku": sku,
                "listing_hash": hash_map[(st, sku)],
                "sellable_wine": bool(r.get("sellable_wine")),
                "color": r.get("color") or "other",
                "volume_ml": r.get("volume_ml"),
                "own_label": bool(r.get("own_label")),
                "vivino_wine_id": int(cand["id"]) if cand else None,
                "vivino_winery": cand.get("winery") if cand else None,
                "vivino_name": cand.get("name") if cand else None,
                "vivino_rating": cand.get("rating") if cand else None,
                "vivino_ratings_count": cand.get("ratings_count") if cand else None,
                "promo_english": r.get("promo_english"),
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
        print(f"Classified {min(i + batch_size, len(pending))}/{len(pending)} wine SKUs...", file=sys.stderr)

    if touched_scopes:
        status_lines = [
            {
                "store": st,
                "drink": dr,
                "seen": sum(1 for k in updated_matches if (k[0], k[1]) == (st, dr)),
            }
            for st, dr in sorted(touched_scopes)
        ]
        write_daily_delta(
            data_dir / "matches",
            day,
            updated_matches,
            touched_scopes=touched_scopes,
            status_lines=status_lines,
        )

    return {"pending": len(pending), "classified": classified, "matched": matched}
