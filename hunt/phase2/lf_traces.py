"""Resolve Langfuse trace ids and links for agent runs (one thread = one session).

    python hunt/phase2/lf_traces.py --runs /tmp/lrseam2/agent/runs --out /tmp/lrseam2/agent/traces.json

Reads LANGFUSE_PUBLIC_KEY / LANGFUSE_SECRET_KEY / LANGFUSE_BASE_URL from the
owner's DeerFlow ``.env`` at run time (nothing is written but the trace map).
Uses ``GET /api/public/v2/observations`` filtered on ``sessionId`` and
``isRootObservation``; the v3 traces endpoint was removed from Langfuse Cloud.
"""

from __future__ import annotations

import argparse
import base64
import json
from pathlib import Path

import httpx

DF_ENV = Path("/Users/zwx/LearnSpace/deer-flow/.env")


def env() -> dict[str, str]:
    out = {}
    for line in DF_ENV.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            if k.startswith("LANGFUSE_"):
                out[k] = v.strip().strip('"').strip("'")
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    e = env()
    auth = {"Authorization": "Basic " + base64.b64encode(f"{e['LANGFUSE_PUBLIC_KEY']}:{e['LANGFUSE_SECRET_KEY']}".encode()).decode()}
    known = json.loads(args.out.read_text()) if args.out.exists() else {}
    threads = []
    for path in sorted(args.runs.glob("*.jsonl")):
        threads += [json.loads(line)["thread_id"] for line in path.read_text().splitlines() if line.strip()]
    with httpx.Client(base_url=e["LANGFUSE_BASE_URL"], headers=auth, timeout=60) as http:
        for tid in threads:
            if known.get(tid):
                continue
            r = http.get("/api/public/v2/observations", params={"sessionId": tid, "isRootObservation": "true", "fields": "core", "limit": 5})
            data = r.json().get("data", []) if r.status_code == 200 else []
            if data:
                o = data[0]
                known[tid] = f"{e['LANGFUSE_BASE_URL']}/project/{o['projectId']}/traces/{o['traceId']}"
    args.out.write_text(json.dumps(known, indent=1))
    print(json.dumps({"threads": len(threads), "resolved": sum(1 for t in threads if known.get(t))}))


if __name__ == "__main__":
    main()
