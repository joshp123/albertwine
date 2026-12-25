"""Production static site bundler for Albert Wine and Beerculator.

Produces a ready-to-upload directory for S3 + CloudFront:
- Single minified, content-hashed ESM bundle (`assets/app.<sha8>.js`), Brotli-11 pre-compressed.
- Combined, minified CSS inlined directly into `index.html` (zero render-blocking stylesheet hops).
- Pre-rendered default landing view injected into `index.html` (instant first paint before JS loads).
- Browser-only catalogue JSON files pre-compressed in place with Brotli-11 (`Content-Encoding: br` on S3).
- All `llms.txt`-advertised JSON files, `llms.txt`, and `index.html` left as plain UTF-8 so `curl`
  and LLM agents can read them directly while CloudFront compresses them on the fly for browsers.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

# Browser-only data files pre-compressed in place with Brotli-11.
# Never include files linked in llms.txt here (wines.json, wines-extra.json,
# wines-frontier.json, beers.json, gb/beers.json, *summary.json).
BROTLI_DATA_FILES: dict[str, tuple[str, ...]] = {
    "albertwine": (
        "wines-supermarkets.json",
        "wines-extra-red.json",
        "wines-extra-white.json",
        "wines-extra-rose.json",
        "wines-extra-sparkling.json",
        "wines-extra-other.json",
    ),
    "beerculator": (
        "beers-supermarkets.json",
        "beers-extra.json",
    ),
}

PRELOAD_FONTS = (
    "./fonts/karla-latin.woff2",
    "./fonts/young-serif-400-latin.woff2",
)


def compress_brotli(raw: bytes, *, quality: int = 11) -> bytes:
    try:
        import brotli  # type: ignore[import-not-found]

        return brotli.compress(raw, mode=brotli.MODE_TEXT, quality=quality)
    except ImportError:
        proc = subprocess.run(
            ["brotli", f"-q", str(quality), "-c"],
            input=raw,
            capture_output=True,
            check=True,
        )
        return proc.stdout


def _run_esbuild_js(entry_js: Path) -> bytes:
    proc = subprocess.run(
        [
            "esbuild",
            str(entry_js),
            "--bundle",
            "--minify",
            "--format=esm",
            "--target=es2020",
        ],
        capture_output=True,
        check=True,
    )
    return proc.stdout


def _run_esbuild_css(combined_css: str) -> str:
    proc = subprocess.run(
        ["esbuild", "--loader=css", "--minify"],
        input=combined_css.encode("utf-8"),
        capture_output=True,
        check=True,
    )
    return proc.stdout.decode("utf-8").strip()


def _inline_css_from_html(html: str, src_site_dir: Path) -> tuple[str, str]:
    """Read all local <link rel="stylesheet"> targets in order and minify into one CSS string."""
    chunks: list[str] = []
    for match in re.finditer(r'<link\s+rel="stylesheet"\s+href="([^"]+)"\s*/?>', html):
        href = match.group(1)
        css_path = (src_site_dir / href).resolve()
        css_text = css_path.read_text(encoding="utf-8")
        # Inlined styles live in index.html at site root instead of styles/*.css.
        if href.startswith("./styles/") or href.startswith("styles/"):
            css_text = css_text.replace('url("../fonts/', 'url("./fonts/')
            css_text = css_text.replace("url('../fonts/", "url('./fonts/")
        chunks.append(css_text)
    minified = _run_esbuild_css("\n".join(chunks))
    stripped = re.sub(r'[ \t]*<link\s+rel="stylesheet"\s+href="[^"]+"\s*/?>\n?', "", html)
    return stripped, minified


def _inject_slot(html: str, element_id: str, inner_html: str) -> str:
    pattern = re.compile(
        rf'(<(?P<tag>[a-zA-Z0-9]+)\b[^>]*\bid="{re.escape(element_id)}"[^>]*>)(</(?P=tag)>)'
    )
    replaced, count = pattern.subn(lambda m: f"{m.group(1)}{inner_html}{m.group(3)}", html, count=1)
    if count != 1:
        raise RuntimeError(f"Could not find empty SSR slot id={element_id!r} in index.html")
    return replaced


def _prerender_slots(site_kind: str, repo_root: Path, data_dir: Path) -> dict[str, Any]:
    proc = subprocess.run(
        [
            "node",
            str(repo_root / "scripts" / "prerender.mjs"),
            "--site",
            site_kind,
            "--data-dir",
            str(data_dir),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(proc.stdout)


def bundle_site(
    site_name: str,
    *,
    repo_root: Path,
    dist_dir: Path,
    data_dir: Path | None = None,
    brotli_quality: int = 11,
) -> dict[str, Any]:
    """Bundle one site (`albertwine` or `beerculator`) into `<dist_dir>/<site_name>`."""
    if site_name not in ("albertwine", "beerculator"):
        raise ValueError(f"Unknown site: {site_name}")

    site_kind = "wine" if site_name == "albertwine" else "beer"
    src_site_dir = repo_root / "sites" / site_name
    src_data_dir = data_dir or (src_site_dir / "data")
    out_site_dir = dist_dir / site_name

    if out_site_dir.exists():
        shutil.rmtree(out_site_dir)
    out_site_dir.mkdir(parents=True, exist_ok=True)

    # 1. Bundle & minify JS, content-hash filename, pre-compress with Brotli-11.
    js_raw = _run_esbuild_js(src_site_dir / "src" / "app.js")
    js_hash = hashlib.sha256(js_raw).hexdigest()[:8]
    js_rel = f"assets/app.{js_hash}.js"
    js_br = compress_brotli(js_raw, quality=brotli_quality)
    js_out = out_site_dir / js_rel
    js_out.parent.mkdir(parents=True, exist_ok=True)
    js_out.write_bytes(js_br)

    # 2. Inline minified CSS + inject prerendered default landing view into index.html.
    html = (src_site_dir / "index.html").read_text(encoding="utf-8")
    html, css_min = _inline_css_from_html(html, src_site_dir)
    # Remove dev modulepreload comments and tags now that all JS is a single hashed bundle.
    html = re.sub(r'[ \t]*<!--[^\n]*Fetch every module[^\n]*-->\n?', "", html)
    html = re.sub(r'[ \t]*<link\s+rel="modulepreload"\s+href="[^"]+"\s*/?>\n?', "", html)

    font_preloads = "\n".join(
        f'  <link rel="preload" as="font" type="font/woff2" crossorigin href="{href}" />'
        for href in PRELOAD_FONTS
    )
    head_inject = f"{font_preloads}\n  <style>{css_min}</style>\n</head>"
    if "</head>" not in html:
        raise RuntimeError(f"Missing </head> in {src_site_dir / 'index.html'}")
    html = html.replace("</head>", head_inject, 1)

    script_target = '<script type="module" src="./src/app.js"></script>'
    if script_target not in html:
        raise RuntimeError(f"Missing app.js script tag in {src_site_dir / 'index.html'}")
    html = html.replace(script_target, f'<script type="module" src="./{js_rel}"></script>', 1)

    ssr = _prerender_slots(site_kind, repo_root, src_data_dir)
    for slot_id, inner_html in ssr["slots"].items():
        html = _inject_slot(html, slot_id, inner_html)

    html_bytes = html.encode("utf-8")
    (out_site_dir / "index.html").write_bytes(html_bytes)

    # 3. Copy fonts, llms.txt, and data/.
    shutil.copytree(src_site_dir / "fonts", out_site_dir / "fonts")
    shutil.copy2(src_site_dir / "llms.txt", out_site_dir / "llms.txt")
    shutil.copytree(src_data_dir, out_site_dir / "data")

    # 4. Pre-compress browser-only data JSON files in place with Brotli-11.
    br_stats: dict[str, dict[str, int]] = {}
    for rel_name in BROTLI_DATA_FILES[site_name]:
        p = out_site_dir / "data" / rel_name
        if not p.exists():
            continue
        raw = p.read_bytes()
        comp = compress_brotli(raw, quality=brotli_quality)
        p.write_bytes(comp)
        br_stats[rel_name] = {"raw_bytes": len(raw), "br_bytes": len(comp)}

    return {
        "site": site_name,
        "dist_dir": str(out_site_dir),
        "js_bundle": js_rel,
        "js_raw_bytes": len(js_raw),
        "js_br_bytes": len(js_br),
        "css_min_bytes": len(css_min.encode("utf-8")),
        "html_bytes": len(html_bytes),
        "html_br_bytes": len(compress_brotli(html_bytes, quality=brotli_quality)),
        "ssr_rows": ssr["rowCount"],
        "brotli_data": br_stats,
    }
