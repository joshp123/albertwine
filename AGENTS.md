# AGENTS.md

This is the public `albertwine` repository (`albertwine.jjpcodes.com` and `beerculator.jjpcodes.com`). Never commit secrets, API keys, personal paths, or generated `sites/*/data/*.json` outputs.

## Repo layout

- `src/albertwine/delta.py`: immutable daily delta JSONL store (`data/listings/YYYY/YYYY-MM-DD.jsonl` and `data/matches/YYYY/YYYY-MM-DD.jsonl`).
- `src/albertwine/stores/`: NL wine/beer and GB beer store collectors.
- `src/albertwine/ratings/`: Vivino and Untappd public Algolia search + batch rating refresh.
- `src/albertwine/classify.py`: Bitter-Lesson OpenAI-compatible LLM classifier for unseen/changed wine SKUs (no hand-crafted wine matching regexes).
- `src/albertwine/export_wine.py`, `export_beer.py`: build static frontend JSON from replayed delta history.
- `sites/shared/`, `sites/albertwine/`, `sites/beerculator/`: static frontends sharing `sites/shared/` via relative symlinks (`sites/<site>/shared -> ../shared`).

## Rules and checks

- Before changing UI, copy, matching or product behaviour, read Josh's own words rather than a summary. `AGENTS.md` in [`ah-catalogue`](https://github.com/joshp123/ah-catalogue) lists the threads.
- The frontend rules are in `sites/README.md`, the checks to run before a commit in `CONTRIBUTING.md`.
- A daily job rebuilds and publishes both sites from `main`: whatever is pushed there is live the next morning.
