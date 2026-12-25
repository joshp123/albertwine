# Contributing

Contributions are welcome, especially store collector fixes, new retailers, and frontend improvements.

## Local setup

With Nix + [devenv](https://devenv.sh) (recommended — provides Python 3.13, Node, esbuild, brotli, pytest, Playwright, and enables `.githooks` automatically):

```sh
devenv shell
albertwine build --site all
```

Or with a standard Python virtualenv:

```sh
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
playwright install chromium
albertwine build --site all
```

## Before opening a pull request

Enable the local git hooks (`git config core.hooksPath .githooks`) or run the full verification suite directly:

```sh
./scripts/check.sh --full
```

(That runs `albertwine build --site all`, `python3 scripts/check_tokens.py`, `node --test sites/*/test/core.test.mjs`, and `pytest`.)

## Adding or fixing a store collector

1. Return normalized listing dicts from your store module and wire it into `src/albertwine/stores/nl/__init__.py` or `src/albertwine/stores/gb/__init__.py`.
2. Never commit built `sites/*/data/*.json`, credentials, or raw HTML dumps.
3. Frontend changes follow the rules in [sites/README.md](sites/README.md).
