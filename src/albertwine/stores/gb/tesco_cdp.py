#!/usr/bin/env python3
"""Collect Tesco UK beer & cider catalogue in real Google Chrome under Xvfb via raw CDP.

Avoids Playwright's --enable-automation flag (which Tesco's Akamai security check rejects)
and pipes the collected pages straight into tesco_uk.py --input - for normalization.
Written by AI on 2026.11.29 by model gemini 4 neon.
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
from pathlib import Path

import websockets

from albertwine.stores.gb import common, tesco


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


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


async def eval_collect(ws_url: str, url: str) -> list:
    async with websockets.connect(ws_url, max_size=50_000_000) as ws:
        call_id = 0

        async def _eval(expression: str, *, await_promise: bool = False):
            nonlocal call_id
            call_id += 1
            cid = call_id
            await ws.send(
                json.dumps(
                    {
                        "id": cid,
                        "method": "Runtime.evaluate",
                        "params": {
                            "expression": expression,
                            "awaitPromise": await_promise,
                            "returnByValue": True,
                        },
                    }
                )
            )
            while True:
                msg = json.loads(await ws.recv())
                if msg.get("id") != cid:
                    continue
                if "error" in msg:
                    raise RuntimeError(f"CDP error: {msg['error']}")
                res = msg.get("result", {})
                if "exceptionDetails" in res:
                    raise RuntimeError(f"Tesco JS error: {res['exceptionDetails']}")
                return res["result"].get("value")

        # Wait for Tesco's Akamai JS challenge (if shown) to resolve into the hydrated category page
        ready_deadline = time.time() + 18
        hydrated = False
        while time.time() < ready_deadline:
            ready = await _eval(
                "Boolean(document.readyState === 'complete' && document.querySelector('script[type=\"application/discover+json\"]'))"
            )
            if ready:
                hydrated = True
                break
            await asyncio.sleep(0.25)

        if not hydrated:
            diag = await _eval(
                "JSON.stringify({url: location.href, title: document.title, snippet: (document.body?.innerText || '').replace(/\\s+/g, ' ').trim().slice(0, 240)})"
            )
            raise RuntimeError(f"Tesco page did not hydrate discover+json (possible Akamai block): {diag}")

        expr = f"({tesco.COLLECT})({json.dumps({'url': url})})"
        return await _eval(expr, await_promise=True)


def _stderr_tail(path: Path, limit: int = 500) -> str:
    try:
        txt = path.read_text(encoding="utf-8", errors="replace").strip()
        return txt[-limit:] if txt else ""
    except OSError:
        return ""


def collect_sources(
    chrome: str | None = None,
    xvfb_run: str | None = None,
) -> list:
    chrome_bin = chrome or os.environ.get("CHROME_BIN", "google-chrome-stable")
    xvfb_bin = xvfb_run or os.environ.get("XVFB_RUN", "xvfb-run")
    port = free_port()
    prof = tempfile.mkdtemp(prefix="tesco-chrome-")
    stderr_path = Path(prof) / "chrome-stderr.log"
    proc = None
    stderr_fh = None
    try:
        with common.xvfb_display() as display:
            cmd = [
                xvfb_bin,
                "-n",
                str(display),
                "-s",
                "-screen 0 1366x900x24",
                chrome_bin,
                f"--user-data-dir={prof}",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-gpu-sandbox",
                "--no-sandbox",
                "--window-size=1366,900",
                f"--remote-debugging-port={port}",
                f"{tesco.URL}?page=1&count=96&sortBy=relevance",
            ]
            stderr_fh = stderr_path.open("w", encoding="utf-8")
            proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=stderr_fh, start_new_session=True)

            ws_url = None
            last_target: str | None = None
            deadline = time.time() + 30
            while time.time() < deadline:
                if proc.poll() is not None:
                    tail = _stderr_tail(stderr_path)
                    raise RuntimeError(
                        f"Tesco Chrome/Xvfb exited early (rc={proc.returncode}, display=:{display}): {tail}"
                    )
                try:
                    targets = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=2).read())
                    page = next(
                        (t for t in targets if t.get("type") == "page" and "tesco.com" in (t.get("url") or "")),
                        None,
                    )
                    if page:
                        last_target = f"title={page.get('title')!r} url={page.get('url')!r}"
                        if page.get("webSocketDebuggerUrl"):
                            ws_url = page["webSocketDebuggerUrl"]
                            break
                except Exception:
                    pass
                time.sleep(0.25)

            if not ws_url:
                tail = _stderr_tail(stderr_path)
                detail = f"last_target=({last_target}) stderr={tail!r}" if (last_target or tail) else "no CDP target"
                raise RuntimeError(f"Timed out waiting for Tesco page in real Chrome under Xvfb (display=:{display}, {detail})")

            return asyncio.run(eval_collect(ws_url, tesco.URL))
    finally:
        if proc is not None:
            stop(proc)
        if stderr_fh is not None:
            stderr_fh.close()
        shutil.rmtree(prof, ignore_errors=True)


def scrape() -> list[dict]:
    sources = collect_sources()
    beers, _ = common.normalize_sources(tesco.STORE, sources, tesco.convert)
    return beers


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--chrome", default=os.environ.get("CHROME_BIN", "google-chrome-stable"))
    ap.add_argument("--xvfb-run", default=os.environ.get("XVFB_RUN", "xvfb-run"))
    ap.add_argument("--output", type=Path, required=True)
    args = ap.parse_args()

    sources = collect_sources(chrome=args.chrome, xvfb_run=args.xvfb_run)
    tesco_py = Path(__file__).resolve().parent / "tesco.py"
    subprocess.run(
        [sys.executable, str(tesco_py), "--input", "-", "--output", str(args.output)],
        input=json.dumps(sources).encode("utf-8"),
        check=True,
    )


if __name__ == "__main__":
    main()
