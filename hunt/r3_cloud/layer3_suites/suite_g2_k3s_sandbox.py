#!/usr/bin/env python3
"""Experiment G2 (GCP 8c VM, ~60 min): Real k3s + Provisioner + AIO Sandbox + network_proxy + OpenSandbox.

Targets:
  - Concurrent POST /api/sandboxes 409 Pod/Service race & orphan Pod sweep
  - DELETE /api/sandboxes/{id}/recovery generation-UID race
  - Native x86_64 AIO sandbox + network_proxy sidecar raw byte-stream protocol smuggling
  - /tmp 16MiB tmpfs exhaustion recovery & OpenSandbox PVC handoff

Run with --dry-run locally to validate the scenario matrix without touching GCP/k3s.
"""

from __future__ import annotations

import argparse
import json
import sys

SCENARIOS = [
    {"id": "G2-1", "name": "Provisioner concurrent create 409 race & orphan Pod cleanup", "oracle": "O5-resource-leak"},
    {"id": "G2-2", "name": "DELETE /recovery Pod-UID / Service-UID generation race", "oracle": "O3-crash-liveness"},
    {"id": "G2-3", "name": "AIO network_proxy sidecar raw TCP smuggling & SNI confusion", "oracle": "O1-security-diff"},
    {"id": "G2-4", "name": "AIO sandbox /tmp 16MiB tmpfs exhaustion recovery", "oracle": "O3-crash-liveness"},
    {"id": "G2-5", "name": "DeerFlow x OpenSandbox ReadWriteOnce PVC handoff & stale holder kill", "oracle": "O5-resource-leak"},
]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Experiment G2: k3s Provisioner & Sandbox Chaos")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--provisioner-url", default="http://127.0.0.1:8002")
    args = parser.parse_args(argv)

    if args.dry_run:
        print(json.dumps({"suite": "G2", "status": "dry-run-ok", "provisioner_url": args.provisioner_url, "scenarios": SCENARIOS}, indent=2))
        return 0

    print("ERROR: Live G2 execution requires an approved ephemeral GCP VM with k3s + provisioner.", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
