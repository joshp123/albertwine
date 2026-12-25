"""Single CLI entrypoint for collecting, matching, refreshing, building, and serving Albert Wine & Beerculator."""

from __future__ import annotations

import argparse
import concurrent.futures
import functools
import http.server
import json
import os
import multiprocessing
import sys
import time
from contextlib import ExitStack
from pathlib import Path
from typing import Any

from albertwine.bundle import BROTLI_DATA_FILES, bundle_site
from albertwine.classify import classify_main_grapes, classify_pending_beers, classify_pending_wines
from albertwine.delta import (
    amsterdam_today,
    check_shrink_guard,
    default_data_dir,
    default_repo_root,
    listing_identity_hash,
    replay_deltas,
    write_daily_delta,
)
from albertwine.export_beer import MIN_RATINGS, build_beer_site
from albertwine.export_wine import MIN_REVIEWS, build_wine_site
from albertwine.ratings import untappd, vivino
from albertwine.stores import STORES_BY_DRINK, collect_store


def _drinks_from_arg(drink: str) -> list[str]:
    if drink == "all":
        return ["wine", "beer", "beer_gb"]
    return [drink]


def _collect_one_store(
    store: str,
    drink: str,
    *,
    cached_records: dict[str, dict[str, Any]] | None,
    daily_refresh: bool,
) -> tuple[str, str, list[dict[str, Any]] | None, str | None, float]:
    t0 = time.perf_counter()
    try:
        rows = collect_store(store, drink, cached_records=cached_records, daily_refresh=daily_refresh)
        return store, drink, rows, None, time.perf_counter() - t0
    except Exception as exc:
        return store, drink, None, f"{type(exc).__name__}: {exc}", time.perf_counter() - t0


def cmd_collect(args: argparse.Namespace) -> int:
    t_total = time.perf_counter()
    data_dir = Path(args.data_dir) if args.data_dir else default_data_dir()
    day = args.date or amsterdam_today()
    drinks = _drinks_from_arg(args.drink)
    store_filter = set(args.stores or ())
    use_cache = not args.no_cache

    day_file = data_dir / "listings" / day[:4] / f"{day}.jsonl"
    prev_state, prev_status = replay_deltas(data_dir / "listings", before_date=day)
    if use_cache:
        if day_file.exists():
            cache_state, cache_status = replay_deltas(data_dir / "listings", up_to_date=day)
        else:
            cache_state, cache_status = prev_state, prev_status
    else:
        cache_state, cache_status = {}, {}

    prev_counts: dict[tuple[str, str], int] = {}
    for st, dr, _ in prev_state:
        prev_counts[(st, dr)] = prev_counts.get((st, dr), 0) + 1

    cache_by_scope: dict[tuple[str, str], dict[str, dict[str, Any]]] = {}
    if use_cache:
        for (st, dr, sku), rec in cache_state.items():
            cache_by_scope.setdefault((st, dr), {})[sku] = rec

    new_records: dict[tuple[str, str, str], dict[str, Any]] = {}
    touched_scopes: set[tuple[str, str]] = set()
    status_lines: list[dict[str, Any]] = []
    failures = 0

    tasks: list[tuple[str, str]] = []
    for drink in drinks:
        for store in STORES_BY_DRINK[drink]:
            if not store_filter or store in store_filter:
                tasks.append((store, drink))
    if not tasks:
        print(f"[collect] none of these shops sells {args.drink}: {', '.join(sorted(store_filter))}", file=sys.stderr)
        return 2

    def _build_args(store: str, drink: str) -> dict[str, Any]:
        ran_today = cache_status.get((store, drink), {}).get("last_ok") == day
        return {"cached_records": cache_by_scope.get((store, drink)), "daily_refresh": not ran_today}

    # Start slowest / browser-backed shops first so they never queue behind fast shops
    slow_priority = {
        ("makro", "wine"): 0,
        ("tesco_uk", "beer_gb"): 0,
        ("ocado_uk", "beer_gb"): 1,
        ("lidl", "wine"): 2,
        ("gall", "wine"): 3,
        ("colaris", "wine"): 4,
        ("asda_uk", "beer_gb"): 5,
        ("beerrepublic", "beer"): 6,
        ("mitra", "wine"): 7,
        ("wijnbeurs", "wine"): 8,
        ("wijnvoordeel", "wine"): 9,
        ("aldi", "wine"): 10,
        ("hanos", "wine"): 11,
        ("okhuysen", "wine"): 12,
        ("valkwijn", "wine"): 13,
        ("waitrose_uk", "beer_gb"): 14,
        ("ms_uk", "beer_gb"): 15,
        ("sainsburys_uk", "beer_gb"): 16,
    }
    scheduled_tasks = sorted(tasks, key=lambda pair: (slow_priority.get(pair, 50), tasks.index(pair)))

    results: list[tuple[str, str, list[dict[str, Any]] | None, str | None, float]] = []
    max_w = min(args.workers, len(tasks))
    with ExitStack() as stack:
        # Together, Makro's branch catalogue and Gall's HTML parser contend
        # for the GIL with the other shops during a full collection.
        separate = {("makro", "wine"), ("gall", "wine")}.intersection(tasks)
        processes = None
        if ("makro", "wine") in separate and max_w > len(separate):
            n = len(separate)
            processes = stack.enter_context(concurrent.futures.ProcessPoolExecutor(
                max_workers=n, mp_context=multiprocessing.get_context("spawn")
            ))
            max_w -= n
        threads = stack.enter_context(concurrent.futures.ThreadPoolExecutor(max_workers=max_w))
        futs = []
        for store, drink in scheduled_tasks:
            pool = processes if processes and (store, drink) in separate else threads
            futs.append(pool.submit(_collect_one_store, store, drink, **_build_args(store, drink)))
        for fut in concurrent.futures.as_completed(futs):
            results.append(fut.result())

    # Process results in deterministic task order so logs & deltas are reproducible
    order_idx = {pair: idx for idx, pair in enumerate(tasks)}
    results.sort(key=lambda r: order_idx[(r[0], r[1])])

    for store, drink, rows, err, elapsed in results:
        if err is not None or not rows:
            failures += 1
            msg = err or "collector returned no listings"
            print(f"[collect] FAIL {store}/{drink} ({elapsed:.1f}s): {msg}", file=sys.stderr)
            status_lines.append({"store": store, "drink": drink, "error": msg})
            continue

        # Group by actual record store (e.g. AH wine produces both `ah` and `gall_ah`).
        by_store: dict[str, list[dict[str, Any]]] = {}
        for r in rows:
            by_store.setdefault(str(r["store"]), []).append(r)
        if (store, drink) == ("ah", "wine") and prev_counts.get(("gall_ah", "wine")):
            by_store.setdefault("gall_ah", [])  # so that the guard below notices when they are all gone

        for actual_store, srows in sorted(by_store.items()):
            prev_cnt = prev_counts.get((actual_store, drink), 0)
            min_ok = 1 if actual_store in ("gall_ah", "lidl_uk") else 10
            ok, reason = check_shrink_guard(prev_cnt, len(srows), min_ok=min_ok)
            if not ok and not args.no_shrink_guard:
                failures += 1
                print(f"[collect] GUARD {actual_store}/{drink} ({elapsed:.1f}s): {reason}", file=sys.stderr)
                status_lines.append({"store": actual_store, "drink": drink, "error": f"shrink_guard: {reason}"})
                continue
            touched_scopes.add((actual_store, drink))
            status_lines.append({"store": actual_store, "drink": drink, "seen": len(srows)})
            for r in srows:
                key = (actual_store, drink, str(r["sku"]))
                new_records[key] = r
            print(f"[collect] OK   {actual_store}/{drink}: {len(srows)} listings ({elapsed:.1f}s)", file=sys.stderr)

    if touched_scopes or status_lines:
        out_path = write_daily_delta(
            data_dir / "listings",
            day,
            new_records,
            touched_scopes=touched_scopes,
            status_lines=status_lines,
        )
        print(f"[collect] Wrote {out_path} (total {time.perf_counter() - t_total:.1f}s)", file=sys.stderr)

    if failures:
        if args.allow_partial and touched_scopes:
            return 0
        return 1
    return 0


def _classify_pending_beers(
    *,
    data_dir: Path,
    day: str,
    drink: str,
    limit: int = 0,
    stores: set[str] | None = None,
    retry_unmatched: bool = False,
) -> dict[str, int]:
    is_gb = drink == "beer_gb"
    if (is_gb and os.environ.get("ALBERTWINE_LLM_MODEL", "").strip()) or retry_unmatched:
        return classify_pending_beers(
            data_dir=data_dir,
            day=day,
            drink=drink,
            limit=limit,
            stores=stores,
            retry_unmatched=retry_unmatched,
        )
    listings, _ = replay_deltas(data_dir / "listings", drink=drink)
    matches, _ = replay_deltas(data_dir / "matches", drink=drink)

    pending: list[dict[str, Any]] = []
    for key, listing in sorted(listings.items()):
        store, _dr, _sku = key
        if stores and store not in stores:
            continue
        lhash = listing_identity_hash(listing)
        prev = matches.get(key)
        if prev is not None and (prev.get("listing_hash") in (None, lhash)):
            continue
        pending.append(listing)

    if limit > 0:
        pending = pending[:limit]
    if not pending:
        return {"pending": 0, "classified": 0, "matched": 0}

    matched_rows = untappd.match_beer_listings(pending, is_gb=is_gb)
    updated_matches = {k: dict(v) for k, v in matches.items()}
    touched_scopes: set[tuple[str, str]] = set()
    hash_by_key = {(str(r["store"]), str(r["sku"])): listing_identity_hash(r) for r in pending}
    matched_n = 0

    for m in matched_rows:
        st = str(m["store"])
        sku = str(m["sku"])
        rec = dict(m)
        rec["listing_hash"] = hash_by_key[(st, sku)]
        updated_matches[(st, drink, sku)] = {k: v for k, v in rec.items() if v is not None}
        touched_scopes.add((st, drink))
        if rec.get("match_status") == "matched":
            matched_n += 1

    if touched_scopes:
        write_daily_delta(data_dir / "matches", day, updated_matches, touched_scopes=touched_scopes)

    return {"pending": len(pending), "classified": len(matched_rows), "matched": matched_n}


def cmd_classify(args: argparse.Namespace) -> int:
    data_dir = Path(args.data_dir) if args.data_dir else default_data_dir()
    day = args.date or amsterdam_today()
    stores = set(args.stores) if args.stores else None
    drinks = _drinks_from_arg(args.drink)

    def _run_one(drink: str) -> tuple[str, dict[str, int]]:
        if drink == "wine":
            return drink, classify_pending_wines(
                data_dir=data_dir,
                day=day,
                limit=args.limit,
                stores=stores,
            )
        return drink, _classify_pending_beers(
            data_dir=data_dir,
            day=day,
            drink=drink,
            limit=args.limit,
            stores=stores,
            retry_unmatched=args.retry_unmatched,
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=len(drinks)) as pool:
        summary = dict(pool.map(_run_one, drinks))

    print(json.dumps(summary, indent=2))
    failed = any(
        d.get("failed_searches") or d.get("failed_batches")
        for d in summary.values()
        if isinstance(d, dict)
    )
    return 1 if failed else 0


def cmd_classify_grapes(args: argparse.Namespace) -> int:
    data_dir = Path(args.data_dir) if args.data_dir else default_data_dir()
    day = args.date or amsterdam_today()
    summary = classify_main_grapes(
        data_dir=data_dir,
        day=day,
        limit=args.limit,
    )
    print(json.dumps(summary, indent=2))
    return 1 if summary["failed_batches"] else 0


def _refresh_one_drink(data_dir: Path, day: str, drink: str) -> tuple[str, dict[str, int]]:
    matches, _ = replay_deltas(data_dir / "matches", drink=drink)
    updated = {k: dict(v) for k, v in matches.items()}
    touched_scopes: set[tuple[str, str]] = set()
    changed = 0

    if drink == "wine":
        vids = [int(m["vivino_wine_id"]) for m in matches.values() if m.get("vivino_wine_id")]
        fresh = vivino.fetch_wines_by_ids(vids)
        for key, m in matches.items():
            vid = m.get("vivino_wine_id")
            if not vid or int(vid) not in fresh:
                continue
            f = fresh[int(vid)]
            old_r = round(float(m["vivino_rating"]), 2) if m.get("vivino_rating") is not None else None
            new_r = f.get("rating")
            old_c = int(m.get("vivino_ratings_count") or 0)
            new_c = int(f.get("ratings_count") or 0)
            crossed_threshold = (old_c < MIN_REVIEWS) != (new_c < MIN_REVIEWS)
            rating_changed = new_r is not None and (new_r != old_r or crossed_threshold)

            new_country = f.get("country")
            new_region = f.get("region")
            new_grapes = f.get("grapes") or []
            meta_changed = (
                (new_country and m.get("vivino_country") != new_country)
                or (new_region and m.get("vivino_region") != new_region)
                or (new_grapes and m.get("vivino_grapes") != new_grapes)
            )

            if rating_changed or meta_changed:
                rec = dict(m)
                if rating_changed:
                    rec["vivino_rating"] = new_r
                    rec["vivino_ratings_count"] = new_c
                if new_country:
                    rec["vivino_country"] = new_country
                if new_region:
                    rec["vivino_region"] = new_region
                if new_grapes:
                    rec["vivino_grapes"] = new_grapes
                updated[key] = rec
                touched_scopes.add((key[0], drink))
                changed += 1
        drink_report = {"checked_ids": len(set(vids)), "changed_rows": changed}
    else:
        bids = [int(m["bid"]) for m in matches.values() if m.get("bid")]
        fresh = untappd.fetch_beers_by_ids(bids)
        for key, m in matches.items():
            bid = m.get("bid")
            if not bid or int(bid) not in fresh:
                continue
            f = fresh[int(bid)]
            old_r = round(float(m["rating"]), 2) if m.get("rating") is not None else None
            new_r = f.get("rating")
            old_c = int(m.get("ratings_count") or 0)
            new_c = int(f.get("ratings_count") or 0)
            crossed_threshold = (old_c < MIN_RATINGS) != (new_c < MIN_RATINGS)
            rating_changed = new_r is not None and (new_r != old_r or crossed_threshold)
            new_country = f.get("country")
            country_changed = bool(new_country and m.get("country") != new_country)
            if rating_changed or country_changed:
                rec = dict(m)
                if rating_changed:
                    rec["rating"] = new_r
                    rec["ratings_count"] = new_c
                if new_country:
                    rec["country"] = new_country
                updated[key] = rec
                touched_scopes.add((key[0], drink))
                changed += 1
        drink_report = {"checked_ids": len(set(bids)), "changed_rows": changed}

    if touched_scopes:
        write_daily_delta(data_dir / "matches", day, updated, touched_scopes=touched_scopes)
    return drink, drink_report


def cmd_refresh_ratings(args: argparse.Namespace) -> int:
    """Refresh Vivino/Untappd ratings and origin/grape metadata in bulk."""
    data_dir = Path(args.data_dir) if args.data_dir else default_data_dir()
    day = args.date or amsterdam_today()
    drinks = _drinks_from_arg(args.drink)

    with concurrent.futures.ThreadPoolExecutor(max_workers=len(drinks)) as pool:
        report = dict(pool.map(lambda drink: _refresh_one_drink(data_dir, day, drink), drinks))

    print(json.dumps(report, indent=2))
    return 0


def cmd_build(args: argparse.Namespace) -> int:
    if args.out_dir and args.site == "all":
        print("--out-dir takes one site: add --site wine or --site beer", file=sys.stderr)
        return 2
    data_dir = Path(args.data_dir) if args.data_dir else default_data_dir()
    repo_root = default_repo_root()
    sites = repo_root / "sites"
    out: dict[str, Any] = {}

    wine_data_dir = Path(args.out_dir or sites / "albertwine" / "data")
    beer_data_dir = Path(args.out_dir or sites / "beerculator" / "data")
    if args.site in ("wine", "all"):
        out["wine"] = build_wine_site(data_dir=data_dir, out_dir=wine_data_dir)
    if args.site in ("beer", "all"):
        out["beer"] = build_beer_site(data_dir=data_dir, out_dir=beer_data_dir)

    if args.dist:
        dist_dir = Path(args.dist)
        bundles: dict[str, Any] = {}
        if args.site in ("wine", "all"):
            bundles["albertwine"] = bundle_site(
                "albertwine", repo_root=repo_root, dist_dir=dist_dir, data_dir=wine_data_dir
            )
        if args.site in ("beer", "all"):
            bundles["beerculator"] = bundle_site(
                "beerculator", repo_root=repo_root, dist_dir=dist_dir, data_dir=beer_data_dir
            )
        out["dist"] = bundles

    print(json.dumps(out, indent=2))
    return 0


class _BrotliDistHandler(http.server.SimpleHTTPRequestHandler):
    """Serve a bundled dist site locally with Content-Encoding: br on pre-compressed assets."""

    brotli_rel_paths: frozenset[str] = frozenset()

    def end_headers(self) -> None:
        rel = self.path.split("?", 1)[0].lstrip("/")
        if rel.startswith("assets/") and rel.endswith(".js"):
            self.send_header("Content-Encoding", "br")
        elif rel in self.brotli_rel_paths:
            self.send_header("Content-Encoding", "br")
        super().end_headers()


def cmd_serve(args: argparse.Namespace) -> int:
    root = default_repo_root()
    site_name = "albertwine" if args.site == "wine" else "beerculator"
    if args.dist:
        site_dir = Path(args.dist) / site_name
        br_paths = frozenset(f"data/{name}" for name in BROTLI_DATA_FILES[site_name])

        class Handler(_BrotliDistHandler):
            brotli_rel_paths = br_paths

        handler = functools.partial(Handler, directory=str(site_dir))
    else:
        site_dir = root / "sites" / site_name
        handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(site_dir))
    server = http.server.ThreadingHTTPServer((args.host, args.port), handler)
    print(f"Serving {site_dir} on http://{args.host}:{args.port}/")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


def build_parser() -> argparse.ArgumentParser:
    shops = sorted({store for stores in STORES_BY_DRINK.values() for store in stores})
    p = argparse.ArgumentParser(prog="albertwine", description="Albert Wine & Beerculator data pipeline and site builder.")
    p.add_argument("--data-dir", default=None, help="Override data directory (defaults to ./data or $ALBERTWINE_DATA)")
    sub = p.add_subparsers(dest="command", required=True)

    c = sub.add_parser("collect", help="Scrape store catalogues and append daily listing deltas")
    c.add_argument("--drink", choices=["wine", "beer", "beer_gb", "all"], default="all")
    c.add_argument("--store", action="append", dest="stores", choices=shops, metavar="SHOP", help="Limit to one shop; repeat for more")
    c.add_argument("--date", default=None, help="Override YYYY-MM-DD delta date")
    c.add_argument("--workers", type=int, default=24, help="Concurrent store collectors (default: 24)")
    c.add_argument("--no-cache", action="store_true", help="Disable static metadata reuse from delta history")
    c.add_argument("--no-shrink-guard", action="store_true")
    c.add_argument(
        "--allow-partial",
        action="store_true",
        help="Exit 0 when at least one store succeeds even if other stores failed",
    )
    c.set_defaults(func=cmd_collect)

    cl = sub.add_parser("classify", help="Classify unseen/changed SKUs (LLM for wine & UK beer, Algolia for NL beer)")
    cl.add_argument("--drink", choices=["wine", "beer", "beer_gb", "all"], default="all")
    cl.add_argument("--store", action="append", dest="stores", choices=[*shops, "gall_ah"], metavar="SHOP")
    cl.add_argument("--date", default=None)
    cl.add_argument("--limit", type=int, default=0)
    cl.add_argument("--retry-unmatched", action="store_true", help="Re-evaluate existing unmatched/ambiguous beers via LLM")
    cl.set_defaults(func=cmd_classify)

    cg = sub.add_parser("classify-grapes", help="Pick dominant main_grape for multi-grape matched wines via LLM")
    cg.add_argument("--date", default=None)
    cg.add_argument("--limit", type=int, default=0)
    cg.set_defaults(func=cmd_classify_grapes)

    rr = sub.add_parser("refresh-ratings", help="Refresh Vivino/Untappd ratings for already-matched IDs")
    rr.add_argument("--drink", choices=["wine", "beer", "beer_gb", "all"], default="all")
    rr.add_argument("--date", default=None)
    rr.set_defaults(func=cmd_refresh_ratings)

    b = sub.add_parser("build", help="Build static site JSON (and optional production dist bundle) from git delta history")
    b.add_argument("--site", choices=["wine", "beer", "all"], default="all")
    b.add_argument("--out-dir", default=None, help="Write one site's JSON somewhere else")
    b.add_argument("--dist", default=None, help="Also build minified, prerendered, Brotli-11 dist bundles into this directory")
    b.set_defaults(func=cmd_build)

    s = sub.add_parser("serve", help="Serve a built static site locally")
    s.add_argument("--site", choices=["wine", "beer"], default="wine")
    s.add_argument("--dist", default=None, help="Serve a bundled dist directory instead of dev sites/")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8000)
    s.set_defaults(func=cmd_serve)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
