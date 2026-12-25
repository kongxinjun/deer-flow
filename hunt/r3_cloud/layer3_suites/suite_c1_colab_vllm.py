#!/usr/bin/env python3
"""Experiment C1 (Colab A100/L4, <=30 min burst): Real vLLM #9709 ContextBudget & Fallback Verification.

Targets:
  - Real vLLM HTTP 400 context-overflow payload parsing (`--max-model-len 4096`)
  - Inner-boundary fallback budget tightening & retry monotonicity
  - Streaming tool_call truncation & reasoning_content token accounting (Qwen3)
  - Multimodal image input switching to non-vision fallback model (Qwen3-VL -> Qwen3)

Run with --dry-run locally to validate the scenario matrix without launching Colab.
"""

from __future__ import annotations

import argparse
import json
import sys

SCENARIOS = [
    {"id": "C1-1", "name": "Real vLLM HTTP 400 overflow parsing & inner-boundary budget tightening", "oracle": "O6-context-fidelity"},
    {"id": "C1-2", "name": "Streaming tool_call truncation & SSE frame ordering", "oracle": "O6-context-fidelity"},
    {"id": "C1-3", "name": "Qwen3 reasoning_content budget accounting", "oracle": "O6-context-fidelity"},
    {"id": "C1-4", "name": "Multimodal -> non-vision fallback model handoff", "oracle": "O6-context-fidelity"},
]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Experiment C1: Colab vLLM #9709 Context Fidelity")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--vllm-base-url", default="http://127.0.0.1:8000/v1")
    args = parser.parse_args(argv)

    if args.dry_run:
        print(json.dumps({"suite": "C1", "status": "dry-run-ok", "vllm_base_url": args.vllm_base_url, "scenarios": SCENARIOS}, indent=2))
        return 0

    print("ERROR: Live C1 execution requires an approved <=30 min Colab GPU session running colab_vllm_target.py.", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
