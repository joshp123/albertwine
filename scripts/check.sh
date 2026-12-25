#!/usr/bin/env bash
set -euo pipefail

ROOT="$(git rev-parse --show-toplevel)"
cd "$ROOT"

MODE="${1:---full}"
if [[ "$MODE" != "--fast" && "$MODE" != "--full" ]]; then
  echo "Usage: $0 [--fast|--full]" >&2
  exit 2
fi

export PYTHONPATH="$ROOT/src${PYTHONPATH:+:$PYTHONPATH}"
if [[ -d "$ROOT/.devenv/profile/bin" ]]; then
  export PATH="$ROOT/.devenv/profile/bin:$PATH"
fi

# Block accidentally staged generated site data
if git diff --cached --name-only | grep -qE '^sites/[^/]+/data/'; then
  echo "ERROR: generated files under sites/*/data/ must not be committed." >&2
  exit 1
fi

PYTHON="${PYTHON:-python3}"
if [[ -x "$ROOT/.devenv/profile/bin/python3" ]]; then
  PYTHON="$ROOT/.devenv/profile/bin/python3"
elif [[ -x "$ROOT/.venv/bin/python" ]]; then
  PYTHON="$ROOT/.venv/bin/python"
fi

if [[ "$MODE" == "--fast" ]]; then
  "$PYTHON" scripts/check_tokens.py --skip-repo-data
  if [[ ! -f "$ROOT/sites/albertwine/data/summary.json" || ! -f "$ROOT/sites/beerculator/data/summary.json" ]]; then
    "$PYTHON" -m albertwine.cli build --site all >/dev/null
  fi
  if command -v node >/dev/null 2>&1; then
    node --test sites/albertwine/test/core.test.mjs sites/beerculator/test/core.test.mjs
  else
    echo "warn: node not on PATH; run inside devenv shell to run JS unit tests" >&2
  fi
  if "$PYTHON" -c 'import pytest' 2>/dev/null; then
    "$PYTHON" -m pytest -q --ignore=tests/test_drawer_ui.py
  fi
  exit 0
fi

# --full: build both sites, check design tokens + generated contracts, JS tests, and full pytest suite
if ! command -v node >/dev/null 2>&1; then
  echo "ERROR: node not on PATH; run inside devenv shell (or set PATH to include node)." >&2
  exit 1
fi
if ! "$PYTHON" -c 'import pytest' 2>/dev/null; then
  echo "ERROR: pytest not available in $PYTHON; run inside devenv shell or activate a venv." >&2
  exit 1
fi
"$PYTHON" -m albertwine.cli build --site all >/dev/null
"$PYTHON" scripts/check_tokens.py
node --test sites/albertwine/test/core.test.mjs sites/beerculator/test/core.test.mjs
"$PYTHON" -m pytest -q
