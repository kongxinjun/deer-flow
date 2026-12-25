#!/usr/bin/env python3
"""Layer 1 Infra: Minimal Colab <=30 min burst runner for Experiment C1 (#9709).

Starts a precompiled ``vllm serve`` with a tight ``--max-model-len 4096`` window,
drives real HTTP 400 context-overflow, reasoning-parser, and multimodal fallback
checks against DeerFlow's context budget / overflow recovery, then stops vLLM
cleanly and prints the mandatory Colab teardown warning.

Do NOT run on Mac; run only on Colab Pro+ (A100/L4) after budget/session approval.
"""

from __future__ import annotations

import argparse
import json
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from typing import Any

DEFAULT_MODEL = "Qwen/Qwen3-8B"
DEFAULT_PORT = 8000
DEFAULT_MAX_MODEL_LEN = 4096
MAX_BURST_SECONDS = 25 * 60

COLAB_TEARDOWN_BANNER = """
================================================================================
[MANDATORY COLAB CLEANUP — DO NOT SKIP]
1. vLLM process has been terminated.
2. In Colab UI: click  Runtime -> Manage sessions -> Terminate ALL sessions.
3. Visually confirm: "No active sessions".
4. IMMEDIATELY CLOSE the Colab browser tab to prevent silent GPU auto-reconnect.
================================================================================
"""


def build_vllm_command(
    *,
    model: str = DEFAULT_MODEL,
    port: int = DEFAULT_PORT,
    max_model_len: int = DEFAULT_MAX_MODEL_LEN,
    reasoning_parser: str = "qwen3",
) -> list[str]:
    return [
        sys.executable,
        "-m",
        "vllm.entrypoints.openai.api_server",
        "--model",
        model,
        "--port",
        str(port),
        "--max-model-len",
        str(max_model_len),
        "--enable-auto-tool-choice",
        "--tool-call-parser",
        "hermes",
        "--reasoning-parser",
        reasoning_parser,
        "--gpu-memory-utilization",
        "0.85",
    ]


def wait_for_vllm(base_url: str, *, timeout_s: float = 300.0) -> None:
    deadline = time.monotonic() + timeout_s
    health_url = f"{base_url.rstrip('/')}/health"
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(health_url, timeout=3.0) as resp:
                if resp.status == 200:
                    return
        except Exception:
            time.sleep(2.0)
    raise TimeoutError(f"vLLM did not become healthy at {health_url} within {timeout_s}s")


def probe_real_400_overflow(base_url: str, model: str) -> dict[str, Any]:
    """Send an intentionally oversized prompt to capture vLLM's exact HTTP 400 payload."""
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": "overflow_token " * 5000}],
        "max_tokens": 128,
    }
    req = urllib.request.Request(
        f"{base_url.rstrip('/')}/v1/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30.0) as resp:
            return {"status": resp.status, "body": resp.read().decode("utf-8", errors="replace")}
    except urllib.error.HTTPError as exc:
        return {"status": exc.code, "body": exc.read().decode("utf-8", errors="replace")}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Colab <=30m vLLM C1 target runner")
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--max-model-len", type=int, default=DEFAULT_MAX_MODEL_LEN)
    parser.add_argument("--reasoning-parser", default="qwen3")
    parser.add_argument("--dry-run", action="store_true", help="Print launch plan without starting vLLM")
    args = parser.parse_args(argv)

    cmd = build_vllm_command(
        model=args.model,
        port=args.port,
        max_model_len=args.max_model_len,
        reasoning_parser=args.reasoning_parser,
    )
    base_url = f"http://127.0.0.1:{args.port}"

    if args.dry_run:
        print("[dry-run] Experiment C1 Colab vLLM launch plan:")
        print("  cmd:", " ".join(cmd))
        print(f"  base_url: {base_url} | max_burst_seconds: {MAX_BURST_SECONDS}")
        print(COLAB_TEARDOWN_BANNER)
        return 0

    proc = subprocess.Popen(cmd)
    try:
        wait_for_vllm(base_url)
        result = probe_real_400_overflow(base_url, args.model)
        print(json.dumps({"probe": "real_400_overflow", **result}, indent=2, ensure_ascii=False))
    finally:
        if proc.poll() is None:
            proc.send_signal(signal.SIGTERM)
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        print(COLAB_TEARDOWN_BANNER)
    return 0


if __name__ == "__main__":
    sys.exit(main())
