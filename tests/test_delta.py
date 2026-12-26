"""Unit tests for the daily delta JSONL store."""

from __future__ import annotations

from pathlib import Path

from albertwine.delta import (
    check_shrink_guard,
    listing_identity_hash,
    replay_deltas,
    write_daily_delta,
)


def test_multi_day_delta_replay_and_delisting(tmp_path: Path) -> None:
    listings_dir = tmp_path / "listings"

    # Day 1: initial two bottles at AH
    day1 = {
        ("ah", "wine", "101"): {
            "store": "ah",
            "drink": "wine",
            "sku": "101",
            "title": "Domaine Test Blanc",
            "price_eur": 8.99,
            "discount_desc": "Bonus",
        },
        ("ah", "wine", "102"): {
            "store": "ah",
            "drink": "wine",
            "sku": "102",
            "title": "Chateau Delisted Rouge",
            "price_eur": 12.50,
        },
    }
    p1 = write_daily_delta(
        listings_dir,
        "2026-12-01",
        day1,
        touched_scopes={("ah", "wine")},
        status_lines=[{"store": "ah", "drink": "wine", "seen": 2}],
    )
    assert p1.exists()

    # Day 2: 101 drops promo (discount_desc removed) & changes price; 102 is delisted; 103 added
    day2 = {
        ("ah", "wine", "101"): {
            "store": "ah",
            "drink": "wine",
            "sku": "101",
            "title": "Domaine Test Blanc",
            "price_eur": 9.49,
        },
        ("ah", "wine", "103"): {
            "store": "ah",
            "drink": "wine",
            "sku": "103",
            "title": "New Arrival Rose",
            "price_eur": 7.99,
        },
    }
    p2 = write_daily_delta(
        listings_dir,
        "2026-12-02",
        day2,
        touched_scopes={("ah", "wine")},
        status_lines=[{"store": "ah", "drink": "wine", "seen": 2}],
    )
    # Day 2 delta file should contain only 1 status line + 3 delta lines (101 diff, 102 gone, 103 new)
    lines = p2.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 4
    assert '"discount_desc":null' in p2.read_text(encoding="utf-8")
    assert '"gone":true' in p2.read_text(encoding="utf-8")

    # Full replay matches Day 2 exactly; point-in-time replay matches Day 1
    state_now, freshness = replay_deltas(listings_dir, drink="wine")
    assert set(state_now.keys()) == {("ah", "wine", "101"), ("ah", "wine", "103")}
    assert state_now[("ah", "wine", "101")]["price_eur"] == 9.49
    assert "discount_desc" not in state_now[("ah", "wine", "101")]
    assert freshness[("ah", "wine")]["last_ok"] == "2026-12-02"

    state_d1, _ = replay_deltas(listings_dir, up_to_date="2026-12-01", drink="wine")
    assert set(state_d1.keys()) == {("ah", "wine", "101"), ("ah", "wine", "102")}


def test_same_day_multi_scope_preservation_and_error_freshness(tmp_path: Path) -> None:
    listings_dir = tmp_path / "listings"

    write_daily_delta(
        listings_dir,
        "2026-12-02",
        {("ah", "wine", "1"): {"store": "ah", "drink": "wine", "sku": "1", "title": "W", "price_eur": 6.0}},
        touched_scopes={("ah", "wine")},
        status_lines=[{"store": "ah", "drink": "wine", "seen": 1}],
    )
    write_daily_delta(
        listings_dir,
        "2026-12-02",
        {("ah", "beer", "2"): {"store": "ah", "drink": "beer", "sku": "2", "title": "B", "price_eur": 2.0}},
        touched_scopes={("ah", "beer")},
        status_lines=[
            {"store": "ah", "drink": "beer", "seen": 1},
            {"store": "dirk", "drink": "beer", "error": "timeout"},
        ],
    )

    wine_state, _ = replay_deltas(listings_dir, drink="wine")
    beer_state, beer_fresh = replay_deltas(listings_dir, drink="beer")
    assert ("ah", "wine", "1") in wine_state
    assert ("ah", "beer", "2") in beer_state
    assert beer_fresh[("dirk", "beer")]["last_error"] == "timeout"


def test_identity_hash_ignores_price_and_shrink_guard() -> None:
    a = {"title": "Chateau X", "brand": "X", "size": "750 ml", "volume_ml": 750, "price_eur": 8.99}
    b = {"title": "Chateau X", "brand": "X", "size": "750 ml", "volume_ml": 750, "price_eur": 6.99}
    c = {"title": "Chateau X Reserve", "brand": "X", "size": "750 ml", "volume_ml": 750, "price_eur": 8.99}
    assert listing_identity_hash(a) == listing_identity_hash(b)
    assert listing_identity_hash(a) != listing_identity_hash(c)

    # Beer identity hashes ignore price/promo fields but catch metadata changes.
    beer_base = {
        "store": "tesco_uk",
        "drink": "beer_gb",
        "sku": "1",
        "title": "Hazy Jane 4x330ml",
        "brand": "BrewDog",
        "size": "4 x 330 ml",
        "volume_l": 1.32,
        "pack_count": 4,
        "unit_ml": 330,
        "abv": 5.0,
        "is_alcohol_free": False,
        "origin": "Scotland",
        "brewer": "BrewDog",
        "category": "Craft Beer",
        "price_gbp": 6.0,
    }
    beer_price_only = {**beer_base, "price_gbp": 4.5, "discount_desc": "Clubcard", "in_stock": False}
    assert listing_identity_hash(beer_base) == listing_identity_hash(beer_price_only)
    for field, changed in (
        ("abv", 4.6),
        ("is_alcohol_free", True),
        ("origin", "United Kingdom"),
        ("brewer", "Another Brewery"),
        ("category", "Alcohol Free"),
        ("pack_count", 6),
        ("unit_ml", 440),
        ("volume_l", 1.98),
    ):
        assert listing_identity_hash(beer_base) != listing_identity_hash({**beer_base, field: changed}), field

    # Wine identity hash stays unchanged even if beer-only fields appear.
    assert listing_identity_hash({**a, "drink": "wine", "abv": 13.0}) == listing_identity_hash(
        {**a, "drink": "wine", "abv": 14.0}
    )

    assert check_shrink_guard(200, 180)[0] is True
    assert check_shrink_guard(200, 40)[0] is False
    assert check_shrink_guard(0, 5)[0] is False


def test_same_day_idempotency_and_failed_rerun_preserves_deltas(tmp_path: Path) -> None:
    listings_dir = tmp_path / "listings"

    # Day 1 baseline
    write_daily_delta(
        listings_dir,
        "2026-12-01",
        {("picnic", "wine", "p1"): {"store": "picnic", "drink": "wine", "sku": "p1", "title": "Picnic Red", "price_eur": 7.0}},
        touched_scopes={("picnic", "wine")},
        status_lines=[{"store": "picnic", "drink": "wine", "seen": 1}],
    )

    # Day 2 run 1: picnic succeeds with a price drop
    day2_records = {
        ("picnic", "wine", "p1"): {"store": "picnic", "drink": "wine", "sku": "p1", "title": "Picnic Red", "price_eur": 5.99},
    }
    p_day2 = write_daily_delta(
        listings_dir,
        "2026-12-02",
        day2_records,
        touched_scopes={("picnic", "wine")},
        status_lines=[{"store": "picnic", "drink": "wine", "seen": 1}],
    )
    first_bytes = p_day2.read_text(encoding="utf-8")

    # Day 2 run 2: identical rerun must produce byte-for-byte identical JSONL
    write_daily_delta(
        listings_dir,
        "2026-12-02",
        day2_records,
        touched_scopes={("picnic", "wine")},
        status_lines=[{"store": "picnic", "drink": "wine", "seen": 1}],
    )
    assert p_day2.read_text(encoding="utf-8") == first_bytes

    # Day 2 run 3: picnic fails on a later rerun -> earlier Day 2 price drop & last_ok MUST be preserved
    write_daily_delta(
        listings_dir,
        "2026-12-02",
        {},
        touched_scopes=set(),
        status_lines=[{"store": "picnic", "drink": "wine", "error": "HTTP 403"}],
    )
    state, fresh = replay_deltas(listings_dir, drink="wine")
    assert state[("picnic", "wine", "p1")]["price_eur"] == 5.99
    assert fresh[("picnic", "wine")]["last_ok"] == "2026-12-02"
    assert fresh[("picnic", "wine")]["last_error"] == "HTTP 403"

    # Day 2 run 4: another failure replaces previous error line instead of duplicating it
    write_daily_delta(
        listings_dir,
        "2026-12-02",
        {},
        touched_scopes=set(),
        status_lines=[{"store": "picnic", "drink": "wine", "error": "HTTP 503"}],
    )
    lines = p_day2.read_text(encoding="utf-8").strip().splitlines()
    err_lines = [ln for ln in lines if '"error"' in ln]
    assert len(err_lines) == 1
    assert "HTTP 503" in err_lines[0]

    # Day 2 run 5: picnic succeeds again -> clears error and restores clean byte-for-byte file
    write_daily_delta(
        listings_dir,
        "2026-12-02",
        day2_records,
        touched_scopes={("picnic", "wine")},
        status_lines=[{"store": "picnic", "drink": "wine", "seen": 1}],
    )
    assert p_day2.read_text(encoding="utf-8") == first_bytes
    _, fresh_ok = replay_deltas(listings_dir, drink="wine")
    assert "last_error" not in fresh_ok[("picnic", "wine")]


def test_concurrent_write_daily_delta_is_race_free(tmp_path: Path) -> None:
    import concurrent.futures

    listings_dir = tmp_path / "listings"

    def _write(scope_idx: int) -> None:
        st = f"shop_{scope_idx}"
        write_daily_delta(
            listings_dir,
            "2026-12-02",
            {(st, "wine", "1"): {"store": st, "drink": "wine", "sku": "1", "title": f"Wine {scope_idx}", "price_eur": 9.99}},
            touched_scopes={(st, "wine")},
            status_lines=[{"store": st, "drink": "wine", "seen": 1}],
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(_write, range(8)))

    state, fresh = replay_deltas(listings_dir, drink="wine")
    assert len(state) == 8
    assert len(fresh) == 8
    # Lock files must live outside data/listings so `git add data/listings` never stages them
    non_jsonl = [p for p in listings_dir.rglob("*") if p.is_file() and p.suffix != ".jsonl"]
    assert non_jsonl == []
    assert (tmp_path / ".locks" / "listings.lock").exists()
