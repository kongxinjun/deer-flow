"""Thread token usage vs proxy-observed usage for a durable batch_task run (fake model).

Usage: DF_BASE=http://127.0.0.1:8102 HUNT_PROXY=http://127.0.0.1:8198 batch_usage.py [cont]
"""
import json, sys, time
from dfapi import DF, proxy_log

cont = "cont" in sys.argv
d = DF()
tid = d.thread("batch-usage")
i0 = len(proxy_log())
prompt = "[[fake:steps=batch_task;substeps=ls+ls;items=3" + (";cont=1" if cont else "") + ";final=LEAD-DONE]] run a batch"
r = d.wait(tid, DF.body(prompt, model="hunt-fake", extra_ctx={"subagent_enabled": True}))
print("lead http", r.status_code)
# wait for batch items to finish
for _ in range(120):
    b = d.c.get(f"/api/threads/{tid}/subagent-batches").json()
    batches = b.get("data", b) if isinstance(b, dict) else b
    st = [x.get("status") for x in batches] if isinstance(batches, list) else batches
    if isinstance(st, list) and st and all(s in ("completed", "failed", "cancelled") for s in st):
        break
    time.sleep(2)
time.sleep(10)
rows = [x for x in proxy_log(i0) if x["upstream"] == "fake"]
runs = d.runs(tid)
tu = d.token_usage(tid)
by_kind = {}
for x in rows:
    k = "lead" if "batch_task" in x["tools"] else ("aux" if not x["n_tools"] else "item")
    e = by_kind.setdefault(k, {"calls": 0, "in": 0, "out": 0})
    e["calls"] += 1; e["in"] += x["usage"]["prompt"]; e["out"] += x["usage"]["completion"]
out = {"thread": tid, "batches": st, "proxy_by_kind": by_kind, "proxy_total_in": sum(e["in"] for e in by_kind.values()),
       "runs": [{k: r.get(k) for k in ("status", "total_input_tokens", "total_output_tokens", "llm_call_count", "lead_agent_tokens", "subagent_tokens", "middleware_tokens")} for r in runs],
       "thread_usage": {k: v for k, v in tu.items() if k != "context_usage"}}
print(json.dumps(out, indent=1))
