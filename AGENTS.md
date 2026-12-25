# AGENTS.md

This is the public `albertwine` repository (`albertwine.jjpcodes.com` and `beerculator.jjpcodes.com`). Never commit secrets, API keys, personal paths, receipts, or generated `sites/*/data/` outputs.

A daily job rebuilds and publishes both sites from `main` at 05:00 CET: anything pushed to `main` goes live the next morning.

## Repo layout

- `src/albertwine/delta.py`: immutable daily delta JSONL store (`data/listings/YYYY/YYYY-MM-DD.jsonl` and `data/matches/YYYY/YYYY-MM-DD.jsonl`). Never edit past day files; write new changes to today's file.
- `src/albertwine/stores/`: NL wine/beer and GB beer store collectors.
- `src/albertwine/ratings/`: Vivino and Untappd public Algolia search + batch rating refresh.
- `src/albertwine/classify.py`: Bitter-Lesson OpenAI-compatible LLM classifier for unseen/changed wine SKUs (no hand-crafted wine matching regexes).
- `src/albertwine/export_wine.py`, `export_beer.py`: build static frontend JSON and `.json.gz` from replayed delta history.
- `sites/shared/`, `sites/albertwine/`, `sites/beerculator/`: static frontends sharing `sites/shared/` via relative symlinks (`sites/<site>/shared -> ../shared`).

## Frontend and copy rules

- Keep all non-colour geometry tokens (`--text-*`, `--radius-*`, `--space-*`, `--control-h`) in `sites/shared/base.css`.
- Keep per-site colours and shadows only in `sites/<site>/styles/tokens.css`.
- Keep shared row, mobile card, price, drawer, and tooltip markup in `sites/shared/render.js` and `sites/shared/chart.js`.
- Keep middots (`·`) and bullets (`•`) out of `sites/shared/`, site HTML/CSS/JS, and generated metadata fields.
- Linux publishers must dereference symlinks (`cp -rL`); `aws s3 sync` follows symlinks directly.
- Never rewrite user-facing copy (including `llms.txt` taglines or UI labels) without explicit approval from Josh.

## Required checks and git hooks

Enable the committed git hooks once per clone:

```sh
git config core.hooksPath .githooks
```

- `pre-commit` runs `./scripts/check.sh --fast` (staged-data guard, token contract, JS unit tests, non-browser pytest).
- `pre-push` runs `./scripts/check.sh --full` (`albertwine build --site all`, `scripts/check_tokens.py`, both sites' Node tests, and full `pytest` including browser tests).
