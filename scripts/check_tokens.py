#!/usr/bin/env python3
"""
Structural design-token, separator, ownership, and data-schema gate across all sites.

Enforces four deterministic structural contracts (no semantic heuristics):
1. Closed design-token contract across `sites/shared/base.css` and every shared-system site
   (sites that symlink `shared -> ../shared`, i.e. albertwine and beerculator):
   - Geometry tokens (--text-*, --radius-*, --space-*, --control-h) live ONLY in `sites/shared/base.css`.
   - Raw colour/shadow literals (#hex, rgb(), rgba()) live ONLY in per-site `styles/tokens.css`.
   - Zero raw font-size px, border-radius px, #hex, or rgb()/rgba() outside those contracts.
2. Strict separator ban across ALL sites under `sites/` (HTML, CSS, JS):
   - Zero literal or escaped middot/bullet separators (`·`, `•`, `‣`, `∙`, `●`, `・`,
     `\\u00b7`, `\\u2022`, `\\xb7`, `&middot;`, `&bull;`, `&#183;`, `&#8226;`, CSS `\\00b7`/`\\b7`).
3. Shared-renderer ownership contract on shared-system sites:
   - Row, mobile card, price, store-also, KV, and tooltip markup live in `sites/shared/`
     (`render.js` and `chart.js`). Per-site `app.js` files must NOT hand-roll shared row/card/price/tooltip
     classes (`m-meta`, `price-main`, `store-also`, `kv-row`, `tt-meta`) or tooltip overrides
     (`formatClusterTooltip`, `formatLowerTooltip`).
4. Exported JSON structural safety check:
   - Generated/structured metadata fields (`pack_label`, `discount_desc`, `multibuy_desc`, `style_label`)
     must contain zero middots, bullets, or ` | ` separators; `pack_label` must match
     `N × M ml`, `M ml`, or `M(.M) L`. Product names are exempt (e.g. Catalan `Xarel·lo`).

Usage:
  python3 scripts/check_tokens.py                          # validates shared + all sites + data
  python3 scripts/check_tokens.py --data-dir /path/to/data # also validate an external export dir
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SITES_DIR = os.path.join(ROOT, "sites")
SHARED_DIR = os.path.join(SITES_DIR, "shared")
BASE_CSS_PATH = os.path.join(SHARED_DIR, "base.css")

EXPECTED_FONT_TOKENS = {
    "--text-xs": "12px",
    "--text-sm": "13.5px",
    "--text-base": "15px",
    "--text-lg": "19px",
    "--text-title": "26px",
}
EXPECTED_RADIUS_TOKENS = {
    "--radius-sm": "4px",
    "--radius-md": "6px",
    "--radius-lg": "10px",
    "--radius-pill": "999px",
}
EXPECTED_SPACE_TOKENS = {
    "--space-1": "4px",
    "--space-2": "8px",
    "--space-3": "12px",
    "--space-4": "16px",
    "--space-5": "20px",
    "--space-6": "24px",
}

RE_COMMENT_BLOCK = re.compile(r"/\*.*?\*/", re.S)
RE_JS_LINE_COMMENT = re.compile(r"(^|[^\:])//.*$", re.M)
RE_RAW_FONT_SIZE = re.compile(r"\bfont-size\s*:\s*\d+(?:\.\d+)?px\b", re.I)
RE_RAW_BORDER_RADIUS = re.compile(r"\bborder-radius\s*:[^;]*\b\d+(?:\.\d+)?px\b", re.I)
RE_RGB = re.compile(r"\brgba?\s*\(", re.I)
RE_CSS_HEX_VALUE = re.compile(
    r":[^;{}]*#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})\b"
)
RE_GEOMETRY_TOKEN_DECL = re.compile(
    r"(--(?:text|radius|space)-[a-z0-9-]+|--control-h)\s*:", re.I
)
RE_BANNED_SOURCE_SEP = re.compile(
    r"[·•‣∙●・]|\\u00b7|\\u2022|\\xb7|&middot;|&bull;|&#183;|&#8226;|\\0*b7\b",
    re.I,
)
RE_BANNED_DATA_SEP = re.compile(r"[·•‣∙●・]|\s\|\s")
RE_PACK_LABEL = re.compile(r"^(\d+ × \d+ ml|\d+ ml|\d+(?:\.\d+)? L)$")

# Shared markup classes and tooltip overrides that belong exclusively in sites/shared/
FORBIDDEN_SITE_APP_PATTERNS = [
    (re.compile(r"\bm-meta\b"), "mobile card meta markup belongs in sites/shared/render.js"),
    (re.compile(r"\bprice-main\b"), "price block markup belongs in sites/shared/render.js"),
    (re.compile(r"\bstore-also\b"), "also-at markup belongs in sites/shared/render.js"),
    (re.compile(r"\bkv-row\b"), "drawer KV markup belongs in sites/shared/render.js"),
    (re.compile(r"\btt-meta\b"), "tooltip markup belongs in sites/shared/chart.js"),
    (re.compile(r"\bformatClusterTooltip\b"), "tooltip rendering belongs in sites/shared/chart.js"),
    (re.compile(r"\bformatLowerTooltip\b"), "tooltip rendering belongs in sites/shared/chart.js"),
]


def strip_css_comments(text: str) -> str:
    return RE_COMMENT_BLOCK.sub(lambda m: "\n" * m.group(0).count("\n"), text)


def strip_js_comments(text: str) -> str:
    text = RE_COMMENT_BLOCK.sub(lambda m: "\n" * m.group(0).count("\n"), text)
    return RE_JS_LINE_COMMENT.sub(lambda m: m.group(1), text)


def check_no_separators(path: str, raw_text: str | None = None) -> list[str]:
    errors: list[str] = []
    rel = os.path.relpath(path, ROOT)
    text = raw_text if raw_text is not None else open(path, encoding="utf-8").read()
    for lineno, line in enumerate(text.splitlines(), 1):
        m = RE_BANNED_SOURCE_SEP.search(line)
        if m:
            errors.append(f"{rel}:{lineno}: disallowed separator {m.group(0)!r} -> {line.strip()}")
    return errors


def check_base_css() -> list[str]:
    errors: list[str] = []
    if not os.path.exists(BASE_CSS_PATH):
        return [f"Missing shared base stylesheet: {BASE_CSS_PATH}"]
    raw_orig = open(BASE_CSS_PATH, encoding="utf-8").read()
    errors.extend(check_no_separators(BASE_CSS_PATH, raw_orig))
    cleaned = strip_css_comments(raw_orig)

    decls = re.findall(r"(--[a-z0-9-]+)\s*:\s*([^;]+);", cleaned, re.I)
    text_tokens: dict[str, str] = {}
    radius_tokens: dict[str, str] = {}
    space_tokens: dict[str, str] = {}
    control_h_values: list[str] = []

    for name, val in decls:
        val = val.strip()
        if name.startswith("--text-"):
            text_tokens[name] = val
        elif name.startswith("--radius-"):
            radius_tokens[name] = val
        elif name.startswith("--space-"):
            space_tokens[name] = val
        elif name == "--control-h":
            control_h_values.append(val)

    if text_tokens != EXPECTED_FONT_TOKENS:
        errors.append(
            f"sites/shared/base.css font-size tokens mismatch: got {text_tokens}, expected {EXPECTED_FONT_TOKENS}"
        )
    if radius_tokens != EXPECTED_RADIUS_TOKENS:
        errors.append(
            f"sites/shared/base.css radius tokens mismatch: got {radius_tokens}, expected {EXPECTED_RADIUS_TOKENS}"
        )
    if space_tokens != EXPECTED_SPACE_TOKENS:
        errors.append(
            f"sites/shared/base.css spacing tokens mismatch: got {space_tokens}, expected {EXPECTED_SPACE_TOKENS}"
        )
    if "34px" not in control_h_values or "36px" not in control_h_values:
        errors.append(
            f"sites/shared/base.css --control-h must declare 34px (desktop) and 36px (mobile), got {control_h_values}"
        )

    errors.extend(check_css_file(BASE_CSS_PATH, check_seps=False))
    return errors


def check_site_tokens_file(path: str) -> list[str]:
    errors: list[str] = []
    rel = os.path.relpath(path, ROOT)
    if not os.path.exists(path):
        return [f"Missing tokens file: {rel}"]
    raw_orig = open(path, encoding="utf-8").read()
    errors.extend(check_no_separators(path, raw_orig))
    cleaned = strip_css_comments(raw_orig)
    for lineno, line in enumerate(cleaned.splitlines(), 1):
        m = RE_GEOMETRY_TOKEN_DECL.search(line)
        if m:
            errors.append(
                f"{rel}:{lineno}: geometry token '{m.group(1)}' belongs in sites/shared/base.css -> {line.strip()}"
            )
        if RE_RAW_FONT_SIZE.search(line):
            errors.append(f"{rel}:{lineno}: raw font-size px literal -> {line.strip()}")
        if RE_RAW_BORDER_RADIUS.search(line):
            errors.append(f"{rel}:{lineno}: raw border-radius px literal -> {line.strip()}")
    return errors


def check_css_file(path: str, *, check_seps: bool = True) -> list[str]:
    errors: list[str] = []
    rel = os.path.relpath(path, ROOT)
    raw_orig = open(path, encoding="utf-8").read()
    if check_seps:
        errors.extend(check_no_separators(path, raw_orig))
    cleaned = strip_css_comments(raw_orig)
    for lineno, line in enumerate(cleaned.splitlines(), 1):
        if RE_RAW_FONT_SIZE.search(line):
            errors.append(f"{rel}:{lineno}: raw font-size px literal -> {line.strip()}")
        if RE_RAW_BORDER_RADIUS.search(line):
            errors.append(f"{rel}:{lineno}: raw border-radius px literal -> {line.strip()}")
        if RE_RGB.search(line):
            errors.append(f"{rel}:{lineno}: raw rgb()/rgba() literal -> {line.strip()}")
        line_no_url = re.sub(r"url\([^)]*\)", "", line)
        if RE_CSS_HEX_VALUE.search(line_no_url):
            errors.append(f"{rel}:{lineno}: raw #hex colour literal -> {line.strip()}")
    return errors


def check_js_file(path: str, *, enforce_shared_ownership: bool = False) -> list[str]:
    errors: list[str] = []
    rel = os.path.relpath(path, ROOT)
    raw_orig = open(path, encoding="utf-8").read()
    errors.extend(check_no_separators(path, raw_orig))
    cleaned = strip_js_comments(raw_orig)
    for lineno, line in enumerate(cleaned.splitlines(), 1):
        if RE_RAW_FONT_SIZE.search(line):
            errors.append(f"{rel}:{lineno}: raw font-size px literal -> {line.strip()}")
        if RE_RAW_BORDER_RADIUS.search(line):
            errors.append(f"{rel}:{lineno}: raw border-radius px literal -> {line.strip()}")
        if RE_RGB.search(line):
            errors.append(f"{rel}:{lineno}: raw rgb()/rgba() literal -> {line.strip()}")
        line_safe = line.replace("&#39;", "").replace("url(#bandHatch)", "")
        for m in re.finditer(
            r"(?:#|%23)([0-9a-fA-F]{3}|[0-9a-fA-F]{4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})\b",
            line_safe,
        ):
            end = m.end()
            if end < len(line_safe) and line_safe[end] in "-_":
                continue
            errors.append(
                f"{rel}:{lineno}: raw #hex colour literal '{m.group(0)}' -> {line.strip()}"
            )
        if enforce_shared_ownership:
            for pat, reason in FORBIDDEN_SITE_APP_PATTERNS:
                if pat.search(line):
                    errors.append(f"{rel}:{lineno}: {reason} -> {line.strip()}")
    return errors


def check_data_dir(data_dir: str) -> list[str]:
    errors: list[str] = []
    if not os.path.isdir(data_dir):
        return errors
    for dirpath, _, filenames in os.walk(data_dir):
        for fname in sorted(filenames):
            if not fname.endswith(".json"):
                continue
            fpath = os.path.join(dirpath, fname)
            rel = os.path.relpath(fpath, ROOT) if fpath.startswith(ROOT) else fpath
            try:
                payload = json.load(open(fpath, encoding="utf-8"))
            except Exception as exc:
                errors.append(f"{rel}: invalid JSON ({exc})")
                continue

            if isinstance(payload, dict) and isinstance(payload.get("beers"), list):
                for b in payload["beers"]:
                    bid = b.get("bid")
                    for pk in b.get("packs") or []:
                        pl = pk.get("pack_label")
                        if not isinstance(pl, str) or not RE_PACK_LABEL.match(pl):
                            errors.append(
                                f"{rel}: bid={bid} {pk.get('store')}:{pk.get('sku')} invalid pack_label={pl!r}"
                            )
                        for fld in ("discount_desc",):
                            val = pk.get(fld)
                            if isinstance(val, str) and RE_BANNED_DATA_SEP.search(val):
                                errors.append(
                                    f"{rel}: bid={bid} {pk.get('store')}:{pk.get('sku')} {fld} has disallowed separator: {val!r}"
                                )
                        mb = pk.get("multibuy")
                        if isinstance(mb, dict):
                            dd = mb.get("discount_desc")
                            if isinstance(dd, str) and RE_BANNED_DATA_SEP.search(dd):
                                errors.append(
                                    f"{rel}: bid={bid} {pk.get('store')}:{pk.get('sku')} multibuy has disallowed separator: {dd!r}"
                                )

            if isinstance(payload, dict) and isinstance(payload.get("wines"), list):
                for w in payload["wines"]:
                    sku = w.get("sku")
                    for fld in ("discount_desc", "multibuy_desc", "style_label"):
                        val = w.get(fld)
                        if isinstance(val, str) and RE_BANNED_DATA_SEP.search(val):
                            errors.append(f"{rel}: sku={sku} {fld} has disallowed separator: {val!r}")
    return errors


def is_shared_system_site(site_name: str) -> bool:
    shared_link = os.path.join(SITES_DIR, site_name, "shared")
    return os.path.islink(shared_link) and os.path.realpath(shared_link) == os.path.realpath(SHARED_DIR)


def check_site(site_name: str, *, check_data: bool = True) -> tuple[list[str], int]:
    errors: list[str] = []
    site_dir = os.path.join(SITES_DIR, site_name)
    if not os.path.isdir(site_dir):
        return [f"Site directory not found: sites/{site_name}"], 0

    shared_site = is_shared_system_site(site_name)

    index_path = os.path.join(site_dir, "index.html")
    if os.path.exists(index_path):
        errors.extend(check_no_separators(index_path))

    if shared_site:
        tokens_path = os.path.join(site_dir, "styles", "tokens.css")
        errors.extend(check_site_tokens_file(tokens_path))

        for css_path in sorted(glob.glob(os.path.join(site_dir, "styles", "*.css"))):
            base = os.path.basename(css_path)
            if base in ("tokens.css", "fonts.css"):
                continue
            errors.extend(check_css_file(css_path))

        js_files = sorted(glob.glob(os.path.join(site_dir, "src", "*.js")))
        if not js_files:
            errors.append(f"No JS files matched: sites/{site_name}/src/*.js")
        for path in js_files:
            is_app_js = os.path.basename(path) == "app.js"
            errors.extend(check_js_file(path, enforce_shared_ownership=is_app_js))

        if check_data:
            errors.extend(check_data_dir(os.path.join(site_dir, "data")))
        return errors, len(js_files)

    # Non-shared standalone sites (e.g. sites/ah): enforce separator ban across all HTML/CSS/JS
    for css_path in sorted(glob.glob(os.path.join(site_dir, "styles", "*.css"))):
        errors.extend(check_no_separators(css_path))
    js_files = sorted(glob.glob(os.path.join(site_dir, "src", "*.js")))
    for path in js_files:
        errors.extend(check_no_separators(path))
    return errors, len(js_files)


def discover_all_sites() -> list[str]:
    sites: list[str] = []
    for entry in sorted(os.listdir(SITES_DIR)):
        if entry == "shared":
            continue
        if os.path.isdir(os.path.join(SITES_DIR, entry)):
            sites.append(entry)
    return sites


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate shared token, separator, ownership, and data contracts.")
    parser.add_argument(
        "--site",
        action="append",
        dest="sites",
        help="Optional subset of site directories under sites/ to validate. Defaults to all sites.",
    )
    parser.add_argument(
        "--data-dir",
        action="append",
        dest="extra_data_dirs",
        default=[],
        help="Optional extra exported data directory to validate (used by daily publishers).",
    )
    parser.add_argument(
        "--skip-repo-data",
        action="store_true",
        help="Skip scanning sites/<site>/data (useful when validating a fresh export dir via --data-dir).",
    )
    args = parser.parse_args(argv)

    target_sites = args.sites if args.sites else discover_all_sites()

    errors: list[str] = []
    errors.extend(check_base_css())

    shared_js_files = sorted(glob.glob(os.path.join(SHARED_DIR, "*.js")))
    if not shared_js_files:
        errors.append("No shared JS files matched: sites/shared/*.js")
    for path in shared_js_files:
        errors.extend(check_js_file(path))

    total_site_js = 0
    for site_name in target_sites:
        site_errors, js_count = check_site(site_name, check_data=not args.skip_repo_data)
        errors.extend(site_errors)
        total_site_js += js_count

    for ddir in args.extra_data_dirs:
        errors.extend(check_data_dir(ddir))

    if errors:
        print(f"FAIL: {len(errors)} contract violation(s):", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    sites_label = ", ".join(target_sites)
    print(
        f"OK: Contract verified (sites/shared + {len(shared_js_files)} shared JS + [{sites_label}] {total_site_js} JS files, 0 violations)."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
