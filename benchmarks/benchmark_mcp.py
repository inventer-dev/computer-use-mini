#!/usr/bin/env python3
"""Read-only latency and payload benchmark for computer-use-mini MCP tools."""
from __future__ import annotations

import argparse
import json
import select
import subprocess
import sys
import time
from pathlib import Path

from metrics import summarize

ROOT = Path(__file__).resolve().parents[1]


class MCPClient:
    def __init__(self) -> None:
        self.process = subprocess.Popen(
            [sys.executable, str(ROOT / "cu_mini.py")],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            bufsize=1,
        )
        self.request_id = 0
        try:
            self.request("initialize", {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "computer-use-mini-benchmark", "version": "1"},
            })
            self.notify("notifications/initialized")
        except Exception:
            self.close()
            raise

    def notify(self, method: str) -> None:
        assert self.process.stdin
        self.process.stdin.write(json.dumps({"jsonrpc": "2.0", "method": method}) + "\n")
        self.process.stdin.flush()

    def request(self, method: str, params: dict) -> dict:
        self.request_id += 1
        message = {"jsonrpc": "2.0", "id": self.request_id,
                   "method": method, "params": params}
        assert self.process.stdin and self.process.stdout
        self.process.stdin.write(json.dumps(message) + "\n")
        self.process.stdin.flush()
        ready, _, _ = select.select([self.process.stdout], [], [], 180)
        if not ready:
            raise RuntimeError("MCP request timed out")
        response = json.loads(self.process.stdout.readline())
        if response.get("id") != self.request_id:
            raise RuntimeError("MCP response id mismatch")
        if "error" in response:
            raise RuntimeError("MCP request failed")
        return response.get("result") or {}

    def call(self, name: str, arguments: dict) -> dict:
        result = self.request("tools/call", {"name": name, "arguments": arguments})
        if result.get("isError"):
            raise RuntimeError(f"{name} returned an error")
        return result

    def close(self) -> None:
        if self.process.stdin and not self.process.stdin.closed:
            self.process.stdin.close()
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            self.process.wait(timeout=5)


def _payload_sizes(result: dict) -> dict:
    text_bytes = sum(len(block.get("text", "").encode("utf-8"))
                     for block in result.get("content", []) if block.get("type") == "text")
    image_chars = sum(len(block.get("data", ""))
                      for block in result.get("content", []) if block.get("type") == "image")
    total_bytes = len(json.dumps(result, ensure_ascii=False,
                                 separators=(",", ":")).encode("utf-8"))
    return {"response_bytes": total_bytes,
            "text_bytes": text_bytes,
            "image_base64_chars": image_chars}


def _measure(client: MCPClient, name: str, arguments: dict, samples: int) -> dict:
    # One warmup primes the MCP bridge and the CuaDriver session.
    client.call(name, arguments)
    durations = []
    sizes = []
    for _ in range(samples):
        started = time.perf_counter()
        result = client.call(name, arguments)
        durations.append(time.perf_counter() - started)
        sizes.append(_payload_sizes(result))
    timing = summarize(durations)
    return {
        "warmups": 1,
        "timing_ms": {key: round(value * 1000, 3) if key != "samples" else value
                      for key, value in timing.items()},
        "mean_response_bytes": round(sum(row["response_bytes"] for row in sizes) / samples),
        "mean_text_bytes": round(sum(row["text_bytes"] for row in sizes) / samples),
        "mean_image_base64_chars": round(sum(row["image_base64_chars"] for row in sizes) / samples),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--window-id", type=int, required=True,
                        help="window_id selected explicitly from the windows tool")
    parser.add_argument("--samples", type=int, default=5)
    args = parser.parse_args()
    if args.window_id <= 0 or args.samples < 1:
        parser.error("window-id must be positive and samples must be at least one")

    client = None
    try:
        client = MCPClient()
        window_result = client.call("windows", {})
        windows = (window_result.get("structuredContent") or {}).get("windows") or []
        visible_ids = {row.get("window_id") for row in windows}
        if args.window_id not in visible_ids:
            raise RuntimeError("window_id is not present in the current windows result")
        cases = {
            "windows": ("windows", {}),
            "screen_fast": ("screen_fast", {"window_id": args.window_id}),
            "screen_image_false": ("screen", {"window_id": args.window_id,
                                                   "image": False}),
            "screen_image_true": ("screen", {"window_id": args.window_id,
                                                  "image": True}),
            "screen_since_latest": ("screen", {"window_id": args.window_id,
                                                   "since": "latest", "image": False}),
        }
        report = {
            "benchmark": "computer-use-mini-mcp",
            "samples": args.samples,
            "window_count": len(windows),
            "cases": {label: _measure(client, name, arguments, args.samples)
                      for label, (name, arguments) in cases.items()},
            "screen_content_printed": False,
        }
        print(json.dumps(report, indent=2))
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"benchmark failed: {type(exc).__name__}", file=sys.stderr)
        return 1
    finally:
        if client is not None:
            client.close()


if __name__ == "__main__":
    raise SystemExit(main())
