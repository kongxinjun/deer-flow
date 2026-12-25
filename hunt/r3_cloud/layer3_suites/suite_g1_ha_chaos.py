#!/usr/bin/env python3
"""Experiment G1 (GCP 8c VM, ~60 min): Multi-Gateway HA + Redis/Postgres/Toxiproxy chaos.

Targets:
  - RedisStreamBridge observer liveness under Toxiproxy TCP RST / latency / partition
  - #9740 _pending_tool_updates preservation under real SIGKILL of active Gateway
  - AgentRuns.wait() committed status consistency across Gateway-A and Gateway-B
  - Concurrent cross-node thread deletion vs active run streaming

Run with --dry-run locally to validate the scenario matrix without touching GCP/Docker.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

SCENARIOS = [
    {
        "id": "G1-1",
        "name": "RedisStreamBridge observer liveness on Toxiproxy RST/timeout",
        "oracle": "O3-crash-liveness",
        "toxiproxy_target": "redis",
    },
    {
        "id": "G1-2",
        "name": "#9740 completed tool results preserved across Gateway SIGKILL",
        "oracle": "O3-crash-liveness",
        "signal": "SIGKILL",
    },
    {
        "id": "G1-3",
        "name": "AgentRuns.wait() committed status across dual Gateways",
        "oracle": "O3-crash-liveness",
        "gateways": ["gateway-a", "gateway-b"],
    },
    {
        "id": "G1-4",
        "name": "Cross-node thread delete race while stream active",
        "oracle": "O5-resource-leak",
        "gateways": ["gateway-a", "gateway-b"],
    },
]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Experiment G1: Multi-Gateway HA Chaos")
    parser.add_argument("--dry-run", action="store_true", help="Validate plan without launching containers")
    parser.add_argument("--stack", default=str(Path(__file__).resolve().parents[1] / "layer1_infra" / "stack_ha.yaml"))
    parser.add_argument("--nginx-url", default="http://127.0.0.1:2026")
    parser.add_argument("--toxiproxy-url", default="http://127.0.0.1:8474")
    args = parser.parse_args(argv)

    if args.dry_run:
        print(json.dumps({"suite": "G1", "status": "dry-run-ok", "stack": args.stack, "scenarios": SCENARIOS}, indent=2))
        return 0

    print("ERROR: Live G1 execution requires an approved ephemeral GCP VM with stack_ha.yaml running.", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
