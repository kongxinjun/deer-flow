#!/usr/bin/env python3
"""Layer 0 Radar: hotspot PR scanner, nested AGENTS.md indexer, and 3D GitHub dedup.

Runs locally on Mac at zero cost against ``origin/main`` and ``bytedance/deer-flow``.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

REPO_SLUG = "bytedance/deer-flow"
PR_NUMBER_RE = re.compile(r"\(#(\d+)\)\s*$")


@dataclass
class HotspotCommit:
    sha: str
    pr_number: int | None
    subject: str
    date: str
    insertions: int
    deletions: int
    total_loc: int
    files: list[str] = field(default_factory=list)


@dataclass
class DedupResult:
    keyword: str
    open_prs: list[dict[str, Any]]
    closed_prs: list[dict[str, Any]]
    issues: list[dict[str, Any]]

    @property
    def total_hits(self) -> int:
        return len(self.open_prs) + len(self.closed_prs) + len(self.issues)


def _run(cmd: list[str], *, cwd: Path | None = None, check: bool = True) -> str:
    proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, check=False)
    if check and proc.returncode != 0:
        raise RuntimeError(f"Command failed ({proc.returncode}): {' '.join(cmd)}\n{proc.stderr.strip()}")
    return proc.stdout


def repo_root(start: Path | None = None) -> Path:
    out = _run(["git", "rev-parse", "--show-toplevel"], cwd=start)
    return Path(out.strip())


def scan_hotspot_commits(
    root: Path,
    *,
    ref: str = "origin/main",
    days: int = 7,
    min_loc: int = 100,
    max_commits: int = 200,
) -> list[HotspotCommit]:
    """Scan recent commits on *ref* whose total LOC exceeds *min_loc*."""
    fmt = "%H%x1f%cs%x1f%s"
    raw = _run(
        [
            "git",
            "log",
            ref,
            f"--since={days} days ago",
            f"-n{max_commits}",
            f"--format=COMMIT%x1e{fmt}",
            "--numstat",
        ],
        cwd=root,
    )
    hotspots: list[HotspotCommit] = []
    for block in raw.split("COMMIT\x1e"):
        block = block.strip()
        if not block:
            continue
        lines = block.splitlines()
        header = lines[0].split("\x1f")
        if len(header) != 3:
            continue
        sha, date_str, subject = header
        ins_total = 0
        del_total = 0
        files: list[str] = []
        for stat_line in lines[1:]:
            parts = stat_line.split("\t")
            if len(parts) != 3:
                continue
            ins_s, del_s, path = parts
            if path.endswith(".test_durations") or path.endswith("uv.lock") or path.endswith("pnpm-lock.yaml"):
                continue
            ins = int(ins_s) if ins_s.isdigit() else 0
            dels = int(del_s) if del_s.isdigit() else 0
            ins_total += ins
            del_total += dels
            files.append(path)
        total = ins_total + del_total
        if total >= min_loc:
            m = PR_NUMBER_RE.search(subject)
            pr_num = int(m.group(1)) if m else None
            hotspots.append(
                HotspotCommit(
                    sha=sha[:9],
                    pr_number=pr_num,
                    subject=subject,
                    date=date_str,
                    insertions=ins_total,
                    deletions=del_total,
                    total_loc=total,
                    files=files,
                )
            )
    hotspots.sort(key=lambda c: c.total_loc, reverse=True)
    return hotspots


def index_agents_md(root: Path) -> list[dict[str, Any]]:
    """Index all nested AGENTS.md contract files across the repository."""
    results: list[dict[str, Any]] = []
    for path in sorted(root.rglob("AGENTS.md")):
        rel = path.relative_to(root).as_posix()
        if ".venv" in rel or "node_modules" in rel or rel.startswith("hunt/"):
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        headings = [line.lstrip("# ").strip() for line in text.splitlines() if line.startswith("#")]
        results.append(
            {
                "path": rel,
                "directory": path.parent.relative_to(root).as_posix() if path.parent != root else ".",
                "bytes": len(text.encode("utf-8")),
                "headings": headings[:6],
            }
        )
    return results


def dedup_keyword(keyword: str, *, repo: str = REPO_SLUG, limit: int = 10) -> DedupResult:
    """Run 3D deduplication against Open PRs, Closed PRs, and Issues via `gh`."""

    def _gh_json(args: list[str]) -> list[dict[str, Any]]:
        out = _run(["gh", *args], check=False)
        if not out.strip():
            return []
        try:
            data = json.loads(out)
            return data if isinstance(data, list) else []
        except json.JSONDecodeError:
            return []

    open_prs = _gh_json(
        [
            "pr",
            "list",
            "--repo",
            repo,
            "--state",
            "open",
            "--search",
            keyword,
            "--limit",
            str(limit),
            "--json",
            "number,title,url,updatedAt",
        ]
    )
    closed_prs = _gh_json(
        [
            "pr",
            "list",
            "--repo",
            repo,
            "--state",
            "closed",
            "--search",
            keyword,
            "--limit",
            str(limit),
            "--json",
            "number,title,state,url,closedAt",
        ]
    )
    issues = _gh_json(
        [
            "issue",
            "list",
            "--repo",
            repo,
            "--state",
            "all",
            "--search",
            keyword,
            "--limit",
            str(limit),
            "--json",
            "number,title,state,url,updatedAt",
        ]
    )
    return DedupResult(keyword=keyword, open_prs=open_prs, closed_prs=closed_prs, issues=issues)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="DeerFlow Layer 0 Hotspot Radar & 3D Dedup")
    parser.add_argument("--ref", default="origin/main", help="Git ref to scan (default: origin/main)")
    parser.add_argument("--days", type=int, default=7, help="Lookback window in days (default: 7)")
    parser.add_argument("--min-loc", type=int, default=100, help="Minimum changed LOC threshold (default: 100)")
    parser.add_argument("--dedup", action="append", default=[], help="Keyword(s) to 3D-dedup via gh")
    parser.add_argument("--json", action="store_true", help="Output JSON")
    args = parser.parse_args(argv)

    root = repo_root()
    hotspots = scan_hotspot_commits(root, ref=args.ref, days=args.days, min_loc=args.min_loc)
    agents_index = index_agents_md(root)
    dedups = [dedup_keyword(kw) for kw in args.dedup]

    payload = {
        "ref": args.ref,
        "days": args.days,
        "min_loc": args.min_loc,
        "hotspot_count": len(hotspots),
        "hotspots": [asdict(h) for h in hotspots],
        "agents_md_count": len(agents_index),
        "agents_md": agents_index,
        "dedup": [asdict(d) for d in dedups],
    }

    if args.json:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 0

    print(f"=== Layer 0 Radar ({args.ref}, last {args.days}d, >={args.min_loc} LOC) ===")
    print(f"Hotspot commits: {len(hotspots)} | Indexed AGENTS.md contracts: {len(agents_index)}")
    for h in hotspots[:20]:
        pr_label = f"PR #{h.pr_number}" if h.pr_number else h.sha
        prod_files = [f for f in h.files if not f.startswith(("backend/tests/", "frontend/tests/", "docs/"))]
        print(f"  [{h.date}] {pr_label:>9} (+{h.insertions}/-{h.deletions}, {len(prod_files)} prod files): {h.subject}")
    if dedups:
        print("\n=== 3D Deduplication ===")
        for d in dedups:
            print(f"  Keyword {d.keyword!r}: open_prs={len(d.open_prs)}, closed_prs={len(d.closed_prs)}, issues={len(d.issues)}")
            for item in d.open_prs[:3]:
                print(f"    [OPEN PR #{item['number']}] {item['title']}")
            for item in d.issues[:3]:
                print(f"    [ISSUE #{item['number']} ({item['state']})] {item['title']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
