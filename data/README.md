# Scraped data (`data/`)

The MIT licence in the repository root covers the source code only, not third-party retailer prices, product images, Vivino/Untappd ratings, or model-written tasting notes.

## Daily delta format

Daily scrapes are stored as immutable, sorted JSONL delta files:

- `data/listings/YYYY/YYYY-MM-DD.jsonl` — supermarket and merchant product listings (wine and beer)
- `data/matches/YYYY/YYYY-MM-DD.jsonl` — matched wine/beer identities and ratings

Rules:

1. A day's file is written once and never edited on later days (re-running the same day rewrites only that day's file).
2. In `listings`, each store emits a status line without a `sku` field (`{"store":"jumbo","drink":"wine","seen":397}` or `{"store":"picnic","drink":"wine","error":"..."}`), or both when a later run that day failed. Failed or unexpectedly shrunk scrapes emit only the error line so stale data is never hidden.
3. Listing lines carry `store`, `drink`, `sku`, and only the fields that changed since the previous day. First sightings contain the full record. A field set to `null` was removed. Delistings emit `{"store":...,"drink":...,"sku":...,"gone":true}`.
4. Status lines come first, then listings sorted by `(store, drink, sku)`.
5. Before writing, the delta writer replays all prior files plus today's delta and asserts exact parity with the scraped state.
6. Rating refreshes emit a match delta only when the displayed score changes (not daily review count ticks).
