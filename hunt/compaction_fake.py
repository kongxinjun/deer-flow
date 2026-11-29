"""Deterministic compaction thrash probe with the fake model (DF_BASE :8102, proxy :8198).

One run reads N distinct uploaded files (each ~40 KB) one per model step.
Counts summarization calls (tool-less single-message requests) per lead step.
Usage: compaction_fake.py <label> [steps]
"""
import json, sys, time
from dfapi import DF, proxy_log

label = sys.argv[1]
n = int(sys.argv[2]) if len(sys.argv) > 2 else 10
d = DF()
tid = d.thread(f"compact-fake-{label}")
files = {f"big{i}.txt": ("".join(f"file {i} line {k} " + "lorem ipsum dolor sit amet " * 3 + "\n" for k in range(450))).encode() for i in range(n)}
d.upload(tid, files)
i0 = len(proxy_log())
steps = "|".join(["read_file"] * n)
t0 = time.time()
r = d.wait(tid, DF.body(f"[[fake:steps={steps};readpath=/mnt/user-data/uploads/big{{i}}.txt;final=DONE]] read them", model="hunt-fake"))
rows = [x for x in proxy_log(i0) if x["upstream"] == "fake"]
seq = "".join("L" if x["n_tools"] else ("S" if x["n_messages"] == 1 else "a") for x in rows)
lead = [x for x in rows if x["n_tools"]]
out = {"label": label, "thread": tid, "http": r.status_code, "wall": round(time.time() - t0, 1), "file_chars": len(next(iter(files.values()))),
       "sequence": seq, "lead_calls": len(lead), "summary_calls": seq.count("S"), "lead_n_messages": [x["n_messages"] for x in lead],
       "lead_prompt_chars": [x["prompt_chars"] for x in lead]}
print(json.dumps(out))
json.dump(out, open(f"/tmp/dfhunt/compaction-fake-{label}.json", "w"), indent=1)
