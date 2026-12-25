"""Rating provider clients (Vivino and Untappd), which both search a public Algolia index."""

from __future__ import annotations

import concurrent.futures
import json
import urllib.request
from collections.abc import Iterable
from typing import Any


def fetch_algolia_objects(
    app_id: str,
    headers: dict[str, str],
    index: str,
    object_ids: Iterable[int],
    attributes: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Fetch records by id, 500 at a time. Ids the index doesn't know are left out."""
    wanted = {"indexName": index} | ({"attributesToRetrieve": attributes} if attributes else {})
    requests = [wanted | {"objectID": str(i)} for i in sorted({int(i) for i in object_ids if i})]
    if not requests:
        return []

    def fetch(batch: list[dict[str, Any]]) -> list[dict[str, Any]]:
        req = urllib.request.Request(
            f"https://{app_id.lower()}-dsn.algolia.net/1/indexes/*/objects",
            data=json.dumps({"requests": batch}).encode("utf-8"),
            headers=headers,
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            return [item for item in json.load(resp)["results"] if item]

    batches = [requests[i : i + 500] for i in range(0, len(requests), 500)]
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        return [item for items in pool.map(fetch, batches) for item in items]
