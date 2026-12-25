#!/usr/bin/env python3
"""Layer 4 Triage: 3D GitHub dedup, owning AGENTS.md contract collector, and evidence bundler."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Any

from hunt.r3_cloud.layer0_radar.radar import dedup_keyword, repo_root


def collect_owning_agents_md(root: Path, target_file: str) -> list[str]:
    """Collect every AGENTS.md from *target_file*'s directory up to the repo root."""
    path = (root / target_file).resolve()
    current = path if path.is_dir() else path.parent
    found: list[str] = []
    root_resolved = root.resolve()
    while True:
        candidate = current / "AGENTS.md"
        if candidate.is_file():
            found.append(candidate.relative_to(root_resolved).as_posix())
        if current == root_resolved or current.parent == current:
            break
        current = current.parent
    return found


def build_evidence_bundle(
    *,
    title: str,
    target_file: str,
    severity: str,
    keywords: list[str],
    repro_command: str,
    summary: str,
) -> dict[str, Any]:
    root = repo_root()
    agents_chain = collect_owning_agents_md(root, target_file)
    dedups = [asdict(dedup_keyword(kw)) for kw in keywords]
    return {
        "title": title,
        "severity": severity,
        "target_file": target_file,
        "owning_agents_md": agents_chain,
        "repro_command": repro_command,
        "summary": summary,
        "dedup": dedups,
        "upstream_gates": [
            "1. 3D dedup (open PRs + closed PRs + all issues) == 0 duplicate",
            "2. Read every AGENTS.md in owning_agents_md; fold tests into existing module suite",
            "3. Fix the entire defect class + add property/regression tests",
            "4. Run in isolated worktree: pytest + make test-blocking-io + make lint + make format + make check-agent-guidance",
            "5. Draft bilingual PR description for owner review (respect 2-PR cap)",
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="DeerFlow Layer 4 Triage & Evidence Bundler")
    parser.add_argument("--title", required=True)
    parser.add_argument("--target", required=True, help="Relative path to affected file")
    parser.add_argument("--severity", default="P1", choices=["P0", "P1", "P2"])
    parser.add_argument("--keyword", action="append", default=[], help="3D dedup keyword(s)")
    parser.add_argument("--repro", default="", help="Minimal reproduction command")
    parser.add_argument("--summary", default="", help="Root cause summary")
    args = parser.parse_args(argv)

    bundle = build_evidence_bundle(
        title=args.title,
        target_file=args.target,
        severity=args.severity,
        keywords=args.keyword,
        repro_command=args.repro,
        summary=args.summary,
    )
    print(json.dumps(bundle, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
