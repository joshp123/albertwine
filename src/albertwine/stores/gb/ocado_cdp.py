#!/usr/bin/env python3
"""Collect the Ocado beer catalogue in real Google Chrome under Xvfb via raw CDP.

Ocado answers Playwright's bundled Chromium with an AWS WAF challenge page, so the
React catalogue never renders. Real Chrome under Xvfb completes the challenge on load
and serves the same listing. This collector drives that browser over CDP, reuses the
listing and detail expressions from ocado_uk.py, and pipes the capture into it for
normalization. Written by AI on 2026.11.29 by model gemini 4 neon.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import websockets

from albertwine.stores.gb import asda_ocado_common, ocado


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def stop(process: subprocess.Popen) -> None:
    """Kill the whole xvfb-run tree; terminating the wrapper alone leaves Chrome running."""

    def signal_group(number: int) -> bool:
        try:
            os.killpg(process.pid, number)
            return True
        except ProcessLookupError:
            return False

    signal_group(signal.SIGTERM)
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass
    deadline = time.time() + 10
    while signal_group(0) and time.time() < deadline:
        time.sleep(0.25)
    if signal_group(0):
        signal_group(signal.SIGKILL)


class DevTools:
    def __init__(self, socket) -> None:
        self.socket = socket
        self.calls = 0

    async def call(self, method: str, params: dict | None = None) -> dict:
        self.calls += 1
        await self.socket.send(json.dumps({"id": self.calls, "method": method, "params": params or {}}))
        while True:
            message = json.loads(await self.socket.recv())
            if message.get("id") != self.calls:
                continue
            if "error" in message:
                raise RuntimeError(f"{method}: {message['error']}")
            return message.get("result", {})

    async def evaluate(self, expression: str):
        result = await self.call(
            "Runtime.evaluate",
            {
                "expression": expression,
                "awaitPromise": True,
                "returnByValue": True,
                "timeout": 300000,
            },
        )
        if details := result.get("exceptionDetails"):
            raise RuntimeError(f"page error: {details.get('exception', {}).get('description') or details.get('text')}")
        return result["result"].get("value")

    async def open(self, url: str, timeout: float = 90) -> None:
        await self.call("Page.navigate", {"url": url})
        deadline = time.time() + timeout
        while time.time() < deadline:
            state = await self.evaluate(
                "({ready: document.readyState, path: location.pathname, main: !!document.querySelector('main')})"
            )
            if state["ready"] == "complete" and state["main"] and state["path"].startswith("/categories/"):
                return
            await asyncio.sleep(0.5)
        raise RuntimeError(f"{url}: catalogue did not render in real Chrome")


async def collect(port: int) -> dict:
    socket_url = None
    deadline = time.time() + 40
    while time.time() < deadline and not socket_url:
        try:
            targets = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=2).read())
            page = next((t for t in targets if t.get("type") == "page" and "ocado.com" in (t.get("url") or "")), None)
            socket_url = (page or {}).get("webSocketDebuggerUrl")
        except Exception:
            pass
        if not socket_url:
            await asyncio.sleep(0.5)
    if not socket_url:
        raise RuntimeError("Timed out waiting for the Ocado tab in real Chrome under Xvfb")

    async with websockets.connect(socket_url, max_size=200_000_000) as channel:
        devtools = DevTools(channel)
        await devtools.call("Page.enable")
        rows: dict[str, dict] = {}
        counts: dict[str, dict] = {}
        for name, url in ocado.CATEGORIES.items():
            await devtools.open(url)
            data = await devtools.evaluate(f"({ocado.LIST})()")
            counts[name] = {"listed": data["listed"], "reported": data.get("reported"), "kept": len(data["rows"])}
            for row in data["rows"]:
                rows.setdefault(row["sku"], row)
        details = await devtools.evaluate(f"({ocado.DETAIL})({json.dumps(list(rows.values()))})")

    for sku, row in rows.items():
        row["details"] = details[sku]
    return {
        "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "meta": {"catalogues": counts, "details_retrieved": sum("error" not in d for d in details.values())},
        "rows": list(rows.values()),
    }


def collect_capture(
    chrome: str | None = None,
    xvfb_run: str | None = None,
) -> dict:
    chrome_bin = chrome or os.environ.get("CHROME_BIN", "google-chrome-stable")
    xvfb_bin = xvfb_run or os.environ.get("XVFB_RUN", "xvfb-run")
    port = free_port()
    profile = tempfile.mkdtemp(prefix="ocado-chrome-")
    process = None
    try:
        process = subprocess.Popen(
            [
                xvfb_bin, "-a", "-s", "-screen 0 1366x900x24",
                chrome_bin,
                f"--user-data-dir={profile}",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-gpu-sandbox",
                "--no-sandbox",
                f"--remote-debugging-port={port}",
                next(iter(ocado.CATEGORIES.values())),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return asyncio.run(collect(port))
    finally:
        if process is not None:
            stop(process)
        shutil.rmtree(profile, ignore_errors=True)


def scrape() -> list[dict]:
    capture = collect_capture()
    beers, _ = asda_ocado_common.normalize_capture("ocado_uk", capture)
    return beers


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chrome", default=os.environ.get("CHROME_BIN", "google-chrome-stable"))
    parser.add_argument("--xvfb-run", default=os.environ.get("XVFB_RUN", "xvfb-run"))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    capture = collect_capture(chrome=args.chrome, xvfb_run=args.xvfb_run)
    asda_ocado_common.save("ocado_uk", capture, args.output)


if __name__ == "__main__":
    main()
