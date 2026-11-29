"""Analyze a Langfuse dump written by lf.py (--out).

Usage: lf_analyze.py <dump.json>
Reports per trace: trace names, GENERATION/TOOL counts, tool names, ERROR/WARNING
observations, prompt tokens (input + cache_read), cache hit rate, orphan parents
(parentObservationId not present in the trace), and the ancestor chain of every
generation whose name is not the lead model (subagent / memory / title calls).
"""

from __future__ import annotations

import collections
import json
import sys


def main(path: str):
    d = json.load(open(path))
    for tid, obs in d["traces"].items():
        by_id = {o["id"]: o for o in obs}
        root = [o for o in obs if not o.get("parentObservationId")]
        gens = [o for o in obs if o.get("type") == "GENERATION"]
        tools = [o for o in obs if o.get("type") == "TOOL"]
        prompt = sum(((o.get("usageDetails") or {}).get("input") or 0) + ((o.get("usageDetails") or {}).get("input_cache_read") or 0) for o in gens)
        cache = sum((o.get("usageDetails") or {}).get("input_cache_read") or 0 for o in gens)
        orphans = [o["id"][:8] for o in obs if o.get("parentObservationId") and o["parentObservationId"] not in by_id]
        bad = [(o.get("type"), o.get("name"), o.get("level"), (o.get("statusMessage") or "")[:160]) for o in obs if o.get("level") in ("ERROR", "WARNING")]
        print(f"trace {tid[:12]} roots={[r.get('name') for r in root]} obs={len(obs)} gens={len(gens)} tools={len(tools)} prompt={prompt} cache={cache} hit={cache / prompt if prompt else 0:.2f}")
        print("  tool names:", dict(collections.Counter(o.get("name") for o in tools)))
        print("  gen names:", dict(collections.Counter(o.get("name") for o in gens)))
        if orphans:
            print("  ORPHAN parents:", orphans[:10])
        for b in bad[:15]:
            print("  LEVEL", b)
        for g in gens:
            chain, cur = [], g
            while cur.get("parentObservationId") and cur["parentObservationId"] in by_id and len(chain) < 12:
                cur = by_id[cur["parentObservationId"]]
                chain.append(f"{cur.get('type')}:{cur.get('name')}")
            g["_chain"] = chain
        kinds = collections.Counter(" < ".join(g["_chain"][:4]) for g in gens)
        for k, v in kinds.most_common(8):
            print(f"  gen ancestry x{v}: {k}")


if __name__ == "__main__":
    main(sys.argv[1])
