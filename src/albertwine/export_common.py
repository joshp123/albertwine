"""Helpers shared by the wine and beer exporters."""

from __future__ import annotations

import gzip
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def atomic_write_json(path: Path, payload: Any, *, compact: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    if compact:
        text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    else:
        text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def atomic_write_json_gz(path: Path, payload: Any) -> None:
    """Write a `.json.gz` catalogue file, which the page unpacks itself.

    CloudFront sends files over 10 MB uncompressed and compresses files over about 1 MB poorly.
    """
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(gzip.compress(text.encode("utf-8"), mtime=0))
    os.replace(tmp, path)


def clean_text_separators(text: str | None) -> str | None:
    """Replace middots, bullets and pipes in shop text. Returns None when nothing is left."""
    if not text:
        return None
    s = re.sub(r"\s*[·•‣∙●・]\s*", ", ", text)
    s = re.sub(r"\s*\|\s*", ": ", s)
    s = re.sub(r"\s{2,}", " ", s)
    return s.strip() or None


def freshness_by_store(store_status: dict[tuple[str, str], dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {
        store: {k: v for k, v in info.items() if k not in ("store", "drink")}
        for (store, _drink), info in sorted(store_status.items())
    }
