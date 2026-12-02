# Contributing

Contributions are welcome, especially store collector fixes, new retailers, and frontend improvements.

## Local setup

```sh
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
albertwine build --site all
```

## Before opening a pull request

Run the full verification suite:

```sh
pytest
albertwine build --site all
python3 scripts/check_tokens.py
node --test sites/albertwine/test/core.test.mjs
```

## Adding or fixing a store collector

1. Keep core NL collectors on the Python standard library wherever possible.
2. Return normalized listing dicts from your store module and wire it into `src/albertwine/stores/nl/__init__.py` or `src/albertwine/stores/gb/__init__.py`.
3. Never commit built `sites/*/data/*.json`, SQLite caches, credentials, or raw HTML dumps.
4. Keep frontend geometry tokens in `sites/shared/base.css`, per-site colours in `sites/<site>/styles/tokens.css`, and avoid middot (`·`) separators in UI source or generated metadata fields.
