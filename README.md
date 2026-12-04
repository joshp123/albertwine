# Albert Wine & Beerculator

Open-source supermarket drink price-to-rating trackers for the Netherlands and the UK:

- **Albert Wine** ([albertwine.jjpcodes.com](https://albertwine.jjpcodes.com)): compares ~23,000 Dutch supermarket and wine-shop listings across 21 retailers against Vivino ratings.
- **Beerculator** ([beerculator.jjpcodes.com](https://beerculator.jjpcodes.com)): compares Dutch and UK supermarket beer and cider packs across 17 retailers against Untappd ratings, normalised by price per litre and per alcohol unit.

Scraped product catalogues and rating matches live in git as compact, immutable daily delta JSONL files under `data/`. Anyone can clone the repository and build both static sites offline with zero API keys.

## Quickstart (zero keys)

```sh
git clone https://github.com/joshp123/albertwine.git
cd albertwine
python3 -m venv .venv && . .venv/bin/activate
pip install -e .

# Build both static sites from the committed daily delta history
albertwine build --site all

# Preview locally
albertwine serve --site wine --port 8000
# or: albertwine serve --site beer --port 8001
```

Or with Nix:

```sh
nix run . -- build --site all
```

## Architecture

```text
albertwine/
├── data/
│   ├── listings/YYYY/YYYY-MM-DD.jsonl   # Daily product/price deltas (NL wine, NL beer, GB beer)
│   └── matches/YYYY/YYYY-MM-DD.jsonl    # Daily Vivino & Untappd match/rating deltas
├── sites/
│   ├── shared/                          # Shared design tokens, chart, and row renderers
│   ├── albertwine/                      # Albert Wine static frontend
│   └── beerculator/                     # Beerculator static frontend (NL + GB)
├── src/albertwine/
│   ├── delta.py                         # Daily delta JSONL writer, replayer, and shrink guards
│   ├── stores/nl/                       # 21 NL wine + 9 NL beer collectors (stdlib HTTP)
│   ├── stores/gb/                       # 8 GB beer collectors (stdlib + optional browser extras)
│   ├── ratings/                         # Vivino & Untappd public Algolia search + batch refresh
│   ├── classify.py                      # OpenAI-compatible LLM wine classifier (unseen SKUs only)
│   ├── export_wine.py                   # Replays data/ -> sites/albertwine/data/
│   ├── export_beer.py                   # Replays data/ -> sites/beerculator/data/
│   └── cli.py                           # `albertwine` CLI entrypoint
├── scripts/check_tokens.py              # Design-token, separator, and exported JSON contract gate
└── tests/
```

### Relationship to `ah-catalogue`

`albertwine` is standalone and has no runtime dependency on [`joshp123/ah-catalogue`](https://github.com/joshp123/ah-catalogue). `ah-catalogue` tracks the full ~25,000-SKU Albert Heijn grocery catalogue, receipt parsing, and full-store price history in Go/Protobuf/SQLite (`ah.jjpcodes.com`), whereas `albertwine` fetches only Albert Heijn's wine and beer shelves directly via Python stdlib HTTP (~8 seconds) alongside 30+ other Dutch and UK drink retailers.

## Daily pipeline

```sh
# 1. Collect fresh store listings (writes only changed fields/prices/delistings to today's delta file)
albertwine collect --drink wine
albertwine collect --drink beer

# 2. Match new or changed SKUs only
#    - Beer uses Untappd's public search index (no LLM needed)
albertwine classify --drink beer
#    - Wine uses any OpenAI-compatible Chat Completions API for unseen/changed bottles
export ALBERTWINE_LLM_URL="https://api.openai.com/v1"
export ALBERTWINE_LLM_MODEL="gpt-4.1-mini"
export ALBERTWINE_LLM_API_KEY="..."
albertwine classify --drink wine

# 3. Refresh Vivino & Untappd ratings for already-matched IDs (writes a delta only when rating changes)
albertwine refresh-ratings --drink all

# 4. Rebuild static site JSON
albertwine build --site all
```

Or run everything in one command (optionally committing the daily delta files):

```sh
albertwine run --drink all --commit
```

### Optional dependencies & credentials

- **Core (all NL stores, Vivino/Untappd search & refresh, site builder):** Python 3.9+ standard library only.
- **Picnic NL:** requires `PICNIC_TOKEN` or `PICNIC_TOKEN_FILE` (skipped cleanly if unset).
- **UK browser-rendered stores (M&S, Waitrose, Sainsbury's, Tesco, Ocado):** `pip install -e ".[uk]"` (Aldi UK, Lidl UK, and Asda UK work with stdlib/optional extras).
- **Public search credentials:** Vivino's client-side Algolia search key is discovered dynamically from Vivino's web bundle (or set via `VIVINO_ALGOLIA_APP_ID` / `VIVINO_ALGOLIA_API_KEY`). Untappd's public read-only client search key is overridable via `UNTAPPD_ALGOLIA_APP_ID` / `UNTAPPD_ALGOLIA_API_KEY`.

## Testing & checks

```sh
pytest
albertwine build --site all
python3 scripts/check_tokens.py
node --test sites/albertwine/test/core.test.mjs
```

## Licence

The code in this repository is licensed under the [MIT License](LICENSE).

Third-party product metadata, images, and community ratings referenced in `data/` (supermarket catalogues, Vivino, and Untappd) remain the property of their respective owners and are not covered by the MIT code licence.
