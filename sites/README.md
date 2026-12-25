# Static Sites

`sites/albertwine/` and `sites/beerculator/` are zero-build-step static sites sharing a common design system and chart/table renderer in `sites/shared/` via committed relative symlinks (`sites/<site>/shared -> ../shared`). To copy a site elsewhere, follow the links (`cp -rL`).

## Build and preview

Generated JSON files under `sites/*/data/` are gitignored and built from `data/` on demand:

```sh
albertwine build --site all
albertwine serve --site wine --port 8000
albertwine serve --site beer --port 8001
```

## Contract rules

Validated by `python3 scripts/check_tokens.py`:

1. Geometry tokens (`--text-*`, `--radius-*`, `--space-*`, `--control-h`) live exclusively in `sites/shared/base.css`.
2. Colours and shadows (`#hex`, `rgb()`, `rgba()`) live exclusively in `sites/<site>/styles/tokens.css`.
3. Shared row, mobile card, price, drawer and tooltip markup lives in `sites/shared/render.js` and `sites/shared/chart.js`.
4. No middot or bullet separators (`·`, `•`) in site source or generated metadata fields.
