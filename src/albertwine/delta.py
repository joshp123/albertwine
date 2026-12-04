"""Immutable daily delta JSONL store for listings and matches.

Layout:
  data/listings/YYYY/YYYY-MM-DD.jsonl
  data/matches/YYYY/YYYY-MM-DD.jsonl

Every record is keyed by `(store, drink, sku)` (or `(store, sku)` when `drink`
is omitted, defaulting to `"wine"`). First sightings store the full record;
subsequent days store only changed fields, `None` for removed fields, or
`{"store": ..., "drink": ..., "sku": ..., "gone": true}` for delistings.
Store status lines have no `sku` field (`{"store": ..., "drink": ..., "seen": N}`
or `{"store": ..., "drink": ..., "error": "..."}`).
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import threading
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator
from zoneinfo import ZoneInfo


@contextmanager
def _delta_write_lock(kind_dir: Path) -> Iterator[None]:
    """Serialize concurrent multi-process writes to the same delta directory.

    Stores lock files in `<data_dir>/.locks/<kind>.lock` (outside `data/listings`
    and `data/matches`) so wholesale `git add data/listings data/matches` never
    stages lock artifacts.
    """
    kind_dir.mkdir(parents=True, exist_ok=True)
    lock_dir = kind_dir.parent / ".locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_path = lock_dir / f"{kind_dir.name}.lock"
    with lock_path.open("a+", encoding="utf-8") as lock_fh:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)


def amsterdam_today() -> str:
    return datetime.now(ZoneInfo("Europe/Amsterdam")).strftime("%Y-%m-%d")


def default_repo_root() -> Path:
    env = os.environ.get("ALBERTWINE_ROOT")
    if env:
        return Path(env).expanduser().resolve()
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "pyproject.toml").exists() and (parent / "sites").exists():
            return parent
    return Path.cwd()


def default_data_dir() -> Path:
    env = os.environ.get("ALBERTWINE_DATA")
    if env:
        return Path(env).expanduser().resolve()
    return default_repo_root() / "data"


def listing_identity_hash(rec: dict[str, Any]) -> str:
    """Stable hash of identity fields so price-only changes do not re-trigger classification."""
    payload = {
        "title": rec.get("title") or "",
        "brand": rec.get("brand") or "",
        "size": rec.get("size") or "",
        "volume_ml": rec.get("volume_ml"),
        "product_url": rec.get("product_url") or "",
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _record_key(rec: dict[str, Any]) -> tuple[str, str, str]:
    return (str(rec["store"]), str(rec.get("drink") or "wine"), str(rec["sku"]))


def _apply_delta(state: dict[tuple[str, str, str], dict[str, Any]], rec: dict[str, Any]) -> None:
    key = _record_key(rec)
    if rec.get("gone") is True:
        state.pop(key, None)
        return
    cur = state.get(key)
    if cur is None:
        cleaned = {k: v for k, v in rec.items() if v is not None and k != "gone"}
        cleaned.setdefault("drink", key[1])
        cleaned["sku"] = key[2]
        cleaned["store"] = key[0]
        state[key] = cleaned
    else:
        for k, v in rec.items():
            if k == "gone":
                continue
            if v is None:
                cur.pop(k, None)
            else:
                cur[k] = v


def replay_deltas(
    kind_dir: Path,
    *,
    before_date: str | None = None,
    up_to_date: str | None = None,
    drink: str | None = None,
) -> tuple[dict[tuple[str, str, str], dict[str, Any]], dict[tuple[str, str], dict[str, Any]]]:
    """Replay sorted daily delta JSONL files into current state + per-store freshness map."""
    state: dict[tuple[str, str, str], dict[str, Any]] = {}
    store_status: dict[tuple[str, str], dict[str, Any]] = {}
    if not kind_dir.exists():
        return state, store_status

    files = sorted(kind_dir.glob("*/*.jsonl"))
    for fp in files:
        day = fp.stem
        if before_date and day >= before_date:
            continue
        if up_to_date and day > up_to_date:
            continue
        with fp.open("r", encoding="utf-8") as fh:
            for line in fh:
                s = line.strip()
                if not s:
                    continue
                rec = json.loads(s)
                rec_drink = str(rec.get("drink") or "wine")
                if drink and rec_drink != drink:
                    continue
                if "sku" not in rec:
                    st = str(rec["store"])
                    prev = store_status.get((st, rec_drink), {})
                    entry = dict(prev)
                    entry["store"] = st
                    entry["drink"] = rec_drink
                    entry["last_attempt"] = day
                    if "error" in rec:
                        entry["last_error"] = rec["error"]
                        entry["last_error_date"] = day
                    else:
                        entry["last_ok"] = day
                        entry["seen"] = rec.get("seen", 0)
                        entry.pop("last_error", None)
                    store_status[(st, rec_drink)] = entry
                    continue
                _apply_delta(state, rec)
    return state, store_status


def compute_delta_lines(
    prev_state: dict[tuple[str, str, str], dict[str, Any]],
    new_records: dict[tuple[str, str, str], dict[str, Any]],
    *,
    touched_scopes: set[tuple[str, str]],
    status_lines: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Build deterministic sorted delta lines for the touched `(store, drink)` scopes."""
    deltas: list[dict[str, Any]] = []

    # 1. Status lines first (sorted by store, drink)
    status_sorted = sorted(status_lines, key=lambda r: (str(r["store"]), str(r.get("drink") or "wine")))

    # 2. Record diffs for touched scopes only (untouched/failed stores keep previous state)
    all_keys = sorted(
        {k for k in prev_state if (k[0], k[1]) in touched_scopes}
        | {k for k in new_records if (k[0], k[1]) in touched_scopes}
    )
    for key in all_keys:
        store, drink, sku = key
        old = prev_state.get(key)
        raw_new = new_records.get(key)
        if raw_new is None:
            if old is not None:
                deltas.append({"store": store, "drink": drink, "sku": sku, "gone": True})
            continue
        new = {k: v for k, v in raw_new.items() if v is not None and k != "gone"}
        new["store"] = store
        new["drink"] = drink
        new["sku"] = sku
        if old is None:
            deltas.append(new)
            continue
        diff: dict[str, Any] = {"store": store, "drink": drink, "sku": sku}
        changed = False
        for k in sorted(set(old.keys()) | set(new.keys())):
            if k in ("store", "drink", "sku"):
                continue
            ov = old.get(k)
            nv = new.get(k)
            if ov != nv:
                diff[k] = nv  # explicit None removes deleted keys on replay
                changed = True
        if changed:
            deltas.append(diff)

    return status_sorted + deltas


def write_daily_delta(
    kind_dir: Path,
    day: str,
    new_records: dict[tuple[str, str, str], dict[str, Any]],
    *,
    touched_scopes: set[tuple[str, str]],
    status_lines: list[dict[str, Any]],
    preserve_other_scopes_on_same_day: bool = True,
) -> Path:
    """Write `kind_dir/YYYY/YYYY-MM-DD.jsonl` atomically and verify replay parity.

    If `day`'s file already exists and `preserve_other_scopes_on_same_day` is True,
    existing lines for scopes NOT in `touched_scopes` are preserved so wine and beer
    jobs can write to the same day's file independently, and a failed rerun for a
    scope that already succeeded earlier on `day` never wipes its earlier listing
    deltas or `last_ok` status.
    """
    with _delta_write_lock(kind_dir):
        prev_state, _ = replay_deltas(kind_dir, before_date=day)

        out_path = kind_dir / day[:4] / f"{day}.jsonl"
        out_path.parent.mkdir(parents=True, exist_ok=True)

        error_only_scopes = {
            (str(s["store"]), str(s.get("drink") or "wine"))
            for s in status_lines
            if "error" in s and (str(s["store"]), str(s.get("drink") or "wine")) not in touched_scopes
        }
        fresh_seen_scopes = {
            (str(s["store"]), str(s.get("drink") or "wine"))
            for s in status_lines
            if "error" not in s
        } | touched_scopes

        kept_status: list[dict[str, Any]] = []
        kept_records: list[dict[str, Any]] = []
        if preserve_other_scopes_on_same_day and out_path.exists():
            with out_path.open("r", encoding="utf-8") as fh:
                for line in fh:
                    s = line.strip()
                    if not s:
                        continue
                    rec = json.loads(s)
                    sc = (str(rec["store"]), str(rec.get("drink") or "wine"))
                    if "sku" not in rec:
                        if sc in fresh_seen_scopes:
                            continue
                        if sc in error_only_scopes and "error" in rec:
                            # Replace previous error line for this scope, while preserving
                            # any earlier successful `seen` status line from the same day.
                            continue
                        kept_status.append(rec)
                    else:
                        if sc in touched_scopes:
                            continue
                        kept_records.append(rec)

        fresh_lines = compute_delta_lines(
            prev_state,
            new_records,
            touched_scopes=touched_scopes,
            status_lines=status_lines,
        )
        fresh_status = [r for r in fresh_lines if "sku" not in r]
        fresh_records = [r for r in fresh_lines if "sku" in r]

        # Sort status lines deterministically; within the same `(store, drink)`, keep any
        # earlier `seen` line before a later `error` line so replay preserves `last_ok`.
        all_status = sorted(
            kept_status + fresh_status,
            key=lambda r: (str(r["store"]), str(r.get("drink") or "wine"), 1 if "error" in r else 0),
        )
        all_records = sorted(
            kept_records + fresh_records,
            key=lambda r: (str(r["store"]), str(r.get("drink") or "wine"), str(r["sku"])),
        )
        combined = all_status + all_records

        # Self-verify replay before touching disk (single O(N) pass across scopes)
        sim_state = {k: dict(v) for k, v in prev_state.items()}
        for rec in all_records:
            _apply_delta(sim_state, rec)
        expected_by_scope: dict[tuple[str, str], dict[tuple[str, str, str], dict[str, Any]]] = {
            sc: {} for sc in touched_scopes
        }
        for k, v in new_records.items():
            sc = (k[0], k[1])
            if sc in expected_by_scope:
                expected_by_scope[sc][k] = {
                    fk: fv for fk, fv in v.items() if fv is not None and fk != "gone"
                } | {"store": k[0], "drink": k[1], "sku": k[2]}
        actual_by_scope: dict[tuple[str, str], dict[tuple[str, str, str], dict[str, Any]]] = {
            sc: {} for sc in touched_scopes
        }
        for k, v in sim_state.items():
            sc = (k[0], k[1])
            if sc in actual_by_scope:
                actual_by_scope[sc][k] = v
        for scope in touched_scopes:
            if actual_by_scope[scope] != expected_by_scope[scope]:
                raise AssertionError(
                    f"Delta replay verification failed for {scope}: expected {len(expected_by_scope[scope])} records, got {len(actual_by_scope[scope])}"
                )

        tmp = out_path.with_name(f".{out_path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            with tmp.open("w", encoding="utf-8") as fh:
                for rec in combined:
                    fh.write(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n")
            os.replace(tmp, out_path)
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass
        return out_path


def check_shrink_guard(
    prev_count: int,
    new_count: int,
    *,
    min_ok: int = 10,
    min_ratio: float = 0.5,
) -> tuple[bool, str | None]:
    """Reject empty or sharply shrunk scrapes so transient outages never wipe a store."""
    if new_count < min_ok:
        return False, f"count {new_count} below minimum {min_ok}"
    if prev_count > 0 and new_count < prev_count * min_ratio:
        return False, f"count shrank from {prev_count} to {new_count} (< {int(min_ratio * 100)}%)"
    return True, None
