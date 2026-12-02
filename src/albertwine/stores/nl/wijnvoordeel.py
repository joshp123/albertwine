#!/usr/bin/env python3
"""Wijnvoordeel (wijnvoordeel.nl) wine catalogue & promo collector.

Thin entrypoint over wijnbeurs_sync's shared Adobe Commerce Catalog Service
GraphQL collector.
"""

from __future__ import annotations

from albertwine.stores.nl.wijnbeurs import run_store_cli

if __name__ == "__main__":
    run_store_cli("wijnvoordeel")
