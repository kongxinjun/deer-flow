"""Summarize a real_suite JSON: lead vs summary vs aux calls, cache, latency."""
import json, sys
f = json.load(open(sys.argv[1]))
rows = f["proxy"]["rows"]
def kind(r):
    if r["n_tools"]:
        return "lead"
    return "summary" if r["n_messages"] == 1 else "aux(memory/title)"
agg = {}
for r in rows:
    u = r.get("usage") or {}
    e = agg.setdefault(kind(r), {"calls": 0, "prompt": 0, "cached": 0, "out": 0, "latency_s": 0.0})
    e["calls"] += 1; e["prompt"] += u.get("prompt") or 0; e["cached"] += u.get("cached") or 0; e["out"] += u.get("completion") or 0; e["latency_s"] += r.get("latency_s") or 0
for k, e in agg.items():
    e["uncached"] = e["prompt"] - e["cached"]; e["latency_s"] = round(e["latency_s"], 1)
print(json.dumps({"thread": f["thread"], "wall_s": f["wall_s"], "by_kind": agg}, indent=1))
seq = "".join({"lead": "L", "summary": "S"}.get(kind(r), "a") for r in rows)
print("sequence:", seq)
