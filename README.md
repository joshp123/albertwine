# Albert Wine & Beerculator

Open-source supermarket drink price-to-rating trackers for the Netherlands and the UK:

- **Albert Wine** ([albertwine.jjpcodes.com](https://albertwine.jjpcodes.com)): compares ~23,000 Dutch supermarket and wine-shop listings across 22 retailers against Vivino ratings.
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
│   ├── delta.py                         # Daily delta JSONL writer, replayer, and shrink guard
│   ├── stores/nl/                       # 22 NL wine + 9 NL beer collectors
│   ├── stores/gb/                       # 8 GB beer collectors
│   ├── ratings/                         # Vivino & Untappd public Algolia search + batch refresh
│   ├── classify.py                      # OpenAI-compatible LLM wine classifier (unseen SKUs only)
│   ├── export_wine.py                   # Replays data/ -> sites/albertwine/data/
│   ├── export_beer.py                   # Replays data/ -> sites/beerculator/data/
│   └── cli.py                           # `albertwine` CLI entrypoint
├── scripts/check_tokens.py              # Design-token, separator, and exported JSON contract gate
└── tests/
```

### Relationship to `ah-catalogue`

`albertwine` is standalone and has no runtime dependency on [`joshp123/ah-catalogue`](https://github.com/joshp123/ah-catalogue). `ah-catalogue` tracks the full ~25,000-SKU Albert Heijn grocery catalogue, receipt parsing, and full-store price history in Go/Protobuf/SQLite (`ah.jjpcodes.com`), whereas `albertwine` fetches only Albert Heijn's wine and beer shelves directly alongside 30+ other Dutch and UK drink retailers.

## Daily pipeline

```sh
albertwine collect --allow-partial    # shops -> data/listings; one failed shop doesn't stop the rest
export ALBERTWINE_LLM_URL="https://api.openai.com/v1"    # any OpenAI-compatible API
export ALBERTWINE_LLM_MODEL="gpt-4.1-mini"
export ALBERTWINE_LLM_API_KEY="..."
albertwine classify                   # new and changed products: wine by LLM, beer by Untappd search
albertwine refresh-ratings            # Vivino and Untappd ratings of what is already matched
albertwine classify-grapes            # the main grape of blends
albertwine build                      # data/ -> sites/*/data
```

They cover Dutch wine, Dutch beer and UK beer. `--drink` limits the first three to one of them.

### Dependencies & credentials

- **Picnic NL:** requires `PICNIC_TOKEN_FILE`. Without it Picnic counts as a failed shop.
- **Tesco and Ocado:** need Google Chrome (or set `CHROME_BIN`), and `xvfb-run` on Linux.
- **Vivino and Untappd:** the search keys are their own public ones; nothing to set up.

## Testing & checks

See [CONTRIBUTING.md](CONTRIBUTING.md).

## Licence

The code in this repository is licensed under the [MIT License](LICENSE).

Third-party product metadata, images, and community ratings referenced in `data/` (supermarket catalogues, Vivino, and Untappd) remain the property of their respective owners and are not covered by the MIT code licence.

---

[For AI agents](https://jjpcodes.com/agents/albert-wine/)
