#!/usr/bin/env python3
"""Experiment G3 (GCP 8c VM, ~45 min): SQLite (normal/full) vs Postgres 17 stateful differential.

Targets:
  - #9710 sqlite_durability.py across ORM, AsyncSqliteSaver, AsyncSqliteStore, task_continuity/archive.py, health.py
  - #8011 SubagentBatchRepository conservative recovery & expired-lease / manual-decision transitions (avoiding #9674)
  - Scheduler concurrent claim_due_runs / claim_due_deliveries under SQLite vs Postgres 17

Run with --dry-run locally to validate the scenario matrix without touching GCP/Postgres.
"""

from __future__ import annotations

import argparse
import json
import sys

SCENARIOS = [
    {"id": "G3-1", "name": "SQLite normal/full vs Postgres 17 checkpoint & store durability", "oracle": "O2-db-differential"},
    {"id": "G3-2", "name": "#8011 SubagentBatchRepository expired-lease & conservative recovery diff", "oracle": "O2-db-differential"},
    {"id": "G3-3", "name": "Scheduler concurrent claim & stale lease recovery diff", "oracle": "O2-db-differential"},
]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Experiment G3: SQLite vs Postgres 17 Differential")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--postgres-dsn", default="postgresql+asyncpg://deerflow:deerflow_hunt_local_only@127.0.0.1:5432/deerflow")
    args = parser.parse_args(argv)

    if args.dry_run:
        print(json.dumps({"suite": "G3", "status": "dry-run-ok", "scenarios": SCENARIOS}, indent=2))
        return 0

    print("ERROR: Live G3 execution requires an approved ephemeral GCP VM with Postgres 17.", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
