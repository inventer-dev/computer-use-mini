#!/usr/bin/env python3
"""Measure streaming TTFT and usage on an OpenAI-compatible model endpoint."""
from __future__ import annotations

import argparse
from http.client import HTTPException
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from metrics import summarize

DEFAULT_BASE_URL = "http://127.0.0.1:12345/v1"
DEFAULT_PROMPT = "Reply with exactly the word OK."


def completion_url(base_url: str) -> str:
    base_url = base_url.rstrip("/")
    if base_url.endswith("/chat/completions"):
        return base_url
    return base_url + "/chat/completions"


def _content_text(value) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "".join(item.get("text", "") for item in value
                       if isinstance(item, dict) and item.get("type") == "text")
    return ""


def _sse_data(lines):
    """Yield complete SSE data events, including multiline data fields."""
    data = []
    for raw_line in lines:
        if isinstance(raw_line, bytes):
            line = raw_line.decode("utf-8", "replace").rstrip("\r\n")
        else:
            line = str(raw_line).rstrip("\r\n")
        if not line.strip():
            if data:
                yield "\n".join(data)
                data = []
            continue
        if line.startswith("data:"):
            value = line[5:]
            if value.startswith(" "):
                value = value[1:]
            if value.strip() == "[DONE]":
                if data:
                    yield "\n".join(data)
                    data = []
                yield "[DONE]"
                return
            data.append(value)
    if data:
        yield "\n".join(data)


def stream_completion(url: str, model: str, prompt: str, max_tokens: int,
                      headers: dict, include_usage: bool = True,
                      request_logprobs: bool = False,
                      reasoning_effort: str | None = None) -> dict:
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "stream": True,
        "max_tokens": max_tokens,
        "temperature": 0,
    }
    if include_usage:
        payload["stream_options"] = {"include_usage": True}
    if request_logprobs:
        payload["logprobs"] = True
        payload["top_logprobs"] = 5
    if reasoning_effort:
        payload["reasoning_effort"] = reasoning_effort

    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={**headers, "Content-Type": "application/json", "Accept": "text/event-stream"},
    )
    started = time.perf_counter()
    first_content = None
    last_content = None
    content_chunks = 0
    usage = None
    logprobs_seen = False
    try:
        response = urllib.request.urlopen(request, timeout=300)
    except urllib.error.HTTPError as exc:
        # Never print the provider body because some endpoints echo request metadata.
        raise RuntimeError(f"endpoint returned HTTP {exc.code}") from None
    except (OSError, TimeoutError) as exc:
        raise RuntimeError(f"endpoint request failed ({type(exc).__name__})") from None

    try:
        with response:
            for data in _sse_data(response):
                if data.strip() == "[DONE]":
                    break
                try:
                    event = json.loads(data)
                except json.JSONDecodeError:
                    continue
                if not isinstance(event, dict):
                    continue
                if isinstance(event.get("usage"), dict):
                    usage = event["usage"]
                choices = event.get("choices") or []
                if not isinstance(choices, list) or not choices:
                    continue
                choice = choices[0]
                if not isinstance(choice, dict):
                    continue
                if isinstance(choice.get("usage"), dict):
                    usage = choice["usage"]
                delta = choice.get("delta") or {}
                if not isinstance(delta, dict):
                    continue
                content = _content_text(delta.get("content"))
                if content:
                    elapsed = time.perf_counter() - started
                    content_chunks += 1
                    if first_content is None:
                        first_content = elapsed
                    last_content = elapsed
                if choice.get("logprobs") is not None or (delta.get("logprobs") is not None):
                    logprobs_seen = True
    except (OSError, TimeoutError, HTTPException, ValueError) as exc:
        raise RuntimeError(f"endpoint stream failed ({type(exc).__name__})") from None
    ended = time.perf_counter()
    prompt_tokens = (usage or {}).get("prompt_tokens", (usage or {}).get("input_tokens"))
    completion_tokens = (usage or {}).get("completion_tokens", (usage or {}).get("output_tokens"))
    return {
        "ttft_seconds": first_content,
        "total_seconds": ended - started,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "content_chunks": content_chunks,
        "last_content_seconds": last_content,
        "logprobs_seen": logprobs_seen,
    }


def _summary(samples: list[dict]) -> dict:
    ttft = [row["ttft_seconds"] for row in samples if row["ttft_seconds"] is not None]
    total = [row["total_seconds"] for row in samples]
    completion = [row["completion_tokens"] for row in samples
                  if isinstance(row["completion_tokens"], (int, float))]
    prompt = [row["prompt_tokens"] for row in samples
              if isinstance(row["prompt_tokens"], (int, float))]
    decode = []
    for row in samples:
        count, first, last = (row["completion_tokens"], row["ttft_seconds"],
                              row.get("last_content_seconds"))
        chunks = row.get("content_chunks", 0)
        if (isinstance(count, (int, float)) and count > 1 and chunks > 1 and
                first is not None and last is not None and last > first):
            decode.append((count - 1) / (last - first))
    return {
        "samples": len(samples),
        "ttft_ms_end_to_end": ({key: round(value * 1000, 3) if key != "samples" else value
                                for key, value in summarize(ttft).items()} if ttft else None),
        "total_ms": {key: round(value * 1000, 3) if key != "samples" else value
                     for key, value in summarize(total).items()},
        "mean_prompt_tokens": (round(sum(prompt) / len(prompt), 2) if prompt else None),
        "mean_completion_tokens": (round(sum(completion) / len(completion), 2)
                                   if completion else None),
        "decode_tokens_per_second_estimate": (round(sum(decode) / len(decode), 3)
                                               if decode else None),
        "decode_estimate_note": "Only reported with endpoint token usage and at least two visible content chunks; based on the first-to-last content interval, so server buffering can still distort it.",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default=os.environ.get("LOCAL_MODEL_BASE_URL", DEFAULT_BASE_URL))
    parser.add_argument("--model", default=os.environ.get("LOCAL_MODEL_NAME"), required=False)
    parser.add_argument("--prompt", default=DEFAULT_PROMPT)
    parser.add_argument("--samples", type=int, default=3)
    parser.add_argument("--warmups", type=int, default=1)
    parser.add_argument("--max-tokens", type=int, default=64)
    parser.add_argument("--reasoning-effort", choices=("low", "medium", "high", "xhigh"),
                        help="optional OpenAI-compatible reasoning effort setting")
    parser.add_argument("--api-key-env", default="LOCAL_MODEL_API_KEY",
                        help="environment variable containing the endpoint key")
    parser.add_argument("--no-include-usage", action="store_true",
                        help="omit stream_options for servers that reject it")
    parser.add_argument("--probe-logprobs", action="store_true",
                        help="make a separate one-token logprobs capability request")
    args = parser.parse_args()
    if not args.model:
        parser.error("pass --model or set LOCAL_MODEL_NAME")
    if args.samples < 1 or args.warmups < 0 or args.max_tokens < 1:
        parser.error("samples and max-tokens must be positive, warmups cannot be negative")

    api_key = os.environ.get(args.api_key_env, "")
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    url = completion_url(args.base_url)
    host = urllib.parse.urlsplit(args.base_url).hostname or "configured endpoint"
    results = []
    try:
        for _ in range(args.warmups):
            stream_completion(url, args.model, args.prompt, args.max_tokens,
                              headers, include_usage=not args.no_include_usage,
                              reasoning_effort=args.reasoning_effort)
        for _ in range(args.samples):
            results.append(stream_completion(url, args.model, args.prompt, args.max_tokens,
                                             headers, include_usage=not args.no_include_usage,
                                             reasoning_effort=args.reasoning_effort))
        report = {
            "benchmark": "openai-compatible-local-model",
            "endpoint_host": host,
            "model": args.model,
            "samples": args.samples,
            "warmups": args.warmups,
            "ttft_definition": "Request start to first non-empty visible content. It includes end-to-end prefill/request and server overhead, not isolated model prefill time.",
            "results": _summary(results),
        }
        if args.probe_logprobs:
            try:
                probe = stream_completion(url, args.model,
                                          "Choose A or B. Reply with one letter only.", 1,
                                          headers, include_usage=not args.no_include_usage,
                                          request_logprobs=True,
                                          reasoning_effort=args.reasoning_effort)
                report["logprobs_probe"] = {
                    "request_accepted": True,
                    "logprobs_returned": bool(probe["logprobs_seen"]),
                }
            except RuntimeError as exc:
                report["logprobs_probe"] = {
                    "request_accepted": False,
                    "detail": str(exc),
                }
        print(json.dumps(report, indent=2))
        return 0
    except RuntimeError as exc:
        print(f"benchmark failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
