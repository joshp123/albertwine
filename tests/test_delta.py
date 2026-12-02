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

    assert check_shrink_guard(200, 180)[0] is True
    assert check_shrink_guard(200, 40)[0] is False
    assert check_shrink_guard(0, 5)[0] is False
