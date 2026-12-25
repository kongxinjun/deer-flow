#!/usr/bin/env python3
"""Experiment G4 (GCP 8c VM, ~45 min): Real MCP Ecosystem (#9743) + IM Outbox (#9692) Concurrency.

Targets:
  - Local DNS Rebinding server + real stdio / Streamable-HTTP / SSE / OAuth MCP servers
  - Cross-user / anonymous-vs-default / SDK graph reuse / batch_task / mcp_tasks credential isolation
  - DingTalk & Feishu multi-worker outbox claim + stale_sending 600s race & opt-out preemption

Run with --dry-run locally to validate the scenario matrix without touching GCP.
"""

from __future__ import annotations

import argparse
import json
import sys

SCENARIOS = [
    {"id": "G4-1", "name": "Real DNS Rebinding against MCP HTTP/SSE transport", "oracle": "O1-security-diff"},
    {"id": "G4-2", "name": "#9743 Cross-user / anonymous vs 'default' under live stdio & HTTP MCP servers", "oracle": "O4-identity-isolation"},
    {"id": "G4-3", "name": "#9692 DingTalk/Feishu multi-worker outbox claim & stale_sending race", "oracle": "O3-crash-liveness"},
]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Experiment G4: Real MCP & IM Outbox Concurrency")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    if args.dry_run:
        print(json.dumps({"suite": "G4", "status": "dry-run-ok", "scenarios": SCENARIOS}, indent=2))
        return 0

    print("ERROR: Live G4 execution requires an approved ephemeral GCP VM.", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
