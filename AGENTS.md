# AGENTS.md

This is the public `albertwine` repository (`albertwine.jjpcodes.com` and `beerculator.jjpcodes.com`). Never commit secrets, API keys, personal paths, receipts, or generated `sites/*/data/*.json` outputs.

## Repo layout

- `src/albertwine/delta.py`: immutable daily delta JSONL store (`data/listings/YYYY/YYYY-MM-DD.jsonl` and `data/matches/YYYY/YYYY-MM-DD.jsonl`).
- `src/albertwine/stores/`: NL wine/beer and GB beer store collectors.
- `src/albertwine/ratings/`: Vivino and Untappd public Algolia search + batch rating refresh.
- `src/albertwine/classify.py`: Bitter-Lesson OpenAI-compatible LLM classifier for unseen/changed wine SKUs (no hand-crafted wine matching regexes).
- `src/albertwine/export_wine.py`, `export_beer.py`: build static frontend JSON from replayed delta history.
- `sites/shared/`, `sites/albertwine/`, `sites/beerculator/`: static frontends sharing `sites/shared/` via relative symlinks (`sites/<site>/shared -> ../shared`).

## Frontend contract

- Keep all non-colour geometry tokens (`--text-*`, `--radius-*`, `--space-*`, `--control-h`) in `sites/shared/base.css`.
- Keep per-site colours and shadows only in `sites/<site>/styles/tokens.css`.
- Keep middots (`·`) and bullets (`•`) out of `sites/shared/`, site HTML/CSS/JS, and generated metadata fields.
- Linux publishers must dereference symlinks (`cp -rL`); `aws s3 sync` follows symlinks directly.

## Required checks

Run before committing changes:

```sh
pytest
albertwine build --site all
python3 scripts/check_tokens.py
node --test sites/albertwine/test/core.test.mjs
```
