"""Real-LLM long-horizon scenarios (economy model by default) against the traced Gateway.

Usage: real_suite.py <scenario> [...]   scenarios: data, subagents, compaction, bigout, uploads, cancel_bash
Each run saves facts to /tmp/dfhunt/real/<scenario>-<ts>.json: thread id, wall time,
tool sequence, provider-reported usage from the proxy, Gateway run counters, and
invariant results. Langfuse traces are pulled later with lf.py by thread id.
"""

from __future__ import annotations

import json
import os
import sys
import time

from dfapi import DF, proxy_log, tool_names

OUT = "/tmp/dfhunt/real"
os.makedirs(OUT, exist_ok=True)
MODEL = os.environ.get("HUNT_MODEL", "hunt-economy")


def usage_rows(i0: int) -> list[dict]:
    return [r for r in proxy_log(i0) if r["upstream"] == "real"]


def facts_for(d: DF, tid: str, i0: int, t0: float, extra: dict | None = None) -> dict:
    rows = usage_rows(i0)
    runs = d.runs(tid)
    msgs = (d.state(tid).get("values") or {}).get("messages") or []
    prov_in = sum((r.get("usage") or {}).get("prompt") or 0 for r in rows)
    prov_out = sum((r.get("usage") or {}).get("completion") or 0 for r in rows)
    prov_cached = sum((r.get("usage") or {}).get("cached") or 0 for r in rows)
    f = {
        "thread": tid, "wall_s": round(time.time() - t0, 1), "n_state_msgs": len(msgs),
        "tools": tool_names(d.messages(tid)),
        "proxy": {"calls": len(rows), "in": prov_in, "out": prov_out, "cached": prov_cached,
                  "statuses": sorted({r.get("status") for r in rows}, key=str), "max_prompt": max([(r.get("usage") or {}).get("prompt") or 0 for r in rows] or [0]),
                  "rows": [{k: r.get(k) for k in ("n", "n_messages", "n_tools", "usage", "latency_s", "status", "fault", "roles")} for r in rows]},
        "runs": [{k: r.get(k) for k in ("run_id", "status", "stop_reason", "total_input_tokens", "total_output_tokens", "llm_call_count", "lead_agent_tokens", "subagent_tokens", "middleware_tokens", "message_count")} for r in runs],
        "thread_usage": {k: v for k, v in d.token_usage(tid).items() if k != "context_usage"},
    }
    if any(r.get("auth_error") for r in rows):
        f["AUTH_ERROR"] = "the DeerFlow relay key may have expired"
    if extra:
        f.update(extra)
    return f


def save(name: str, f: dict):
    p = f"{OUT}/{name}-{int(time.time())}.json"
    json.dump(f, open(p, "w"), indent=1, ensure_ascii=False, default=str)
    print(name, json.dumps({k: f[k] for k in ("thread", "wall_s", "tools") if k in f}, ensure_ascii=False)[:800])
    print("  proxy", {k: v for k, v in f["proxy"].items() if k != "rows"}, "runs", f["runs"][:3], flush=True)
    if "AUTH_ERROR" in f:
        sys.exit(f["AUTH_ERROR"])


def one(d: DF, name: str, turns: list[str], ctx: dict | None = None, uploads: dict | None = None, label: str | None = None):
    tid = d.thread(label or name)
    if uploads:
        d.upload(tid, uploads)
    i0 = len(proxy_log())
    t0 = time.time()
    https = []
    for t in turns:
        r = d.wait(tid, DF.body(t, model=MODEL, extra_ctx=ctx or {}))
        https.append(r.status_code)
    f = facts_for(d, tid, i0, t0, {"http": https})
    save(name, f)
    return tid, f


DATA = (
    "Work in /mnt/user-data/workspace using bash and python3. Step by step: "
    "1) write gen.py that creates sales.csv with 2000 rows (date over 2025, region in N/S/E/W, product in A-F, units 1-50, price 5-200, seed 7) and run it; "
    "2) write analyze.py computing revenue per region per month, the top 3 products by revenue, and the month-over-month growth per region, saving results to results.json; run it; "
    "3) verify results.json by recomputing the total revenue a second, independent way with awk directly on sales.csv and compare to the python total; "
    "4) write report.md with sections Overview, Regional trends, Products, Growth, Data checks (include both totals); "
    "5) present report.md and results.json to me. Do not ask questions; finish all steps."
)

SUB = (
    "Use three subagents in parallel (one task call each) to research, with web_search and web_fetch: "
    "(a) the latest stable release of Python and two headline features, (b) the latest stable release of PostgreSQL and two headline features, "
    "(c) the latest stable release of Node.js LTS and two headline features. Each subagent must cite the URL it read. "
    "Then combine their answers into a table with columns project, version, features, source."
)


def sc_data(d: DF):
    one(d, "data", [DATA])


def sc_subagents(d: DF):
    one(d, "subagents", [SUB], ctx={"subagent_enabled": True, "max_concurrent_subagents": 3})


def sc_compaction(d: DF):
    turns = [
        "Remember these project facts exactly: codename BLUEHERON, budget 48210 USD, owner Priya Raman, deadline 2027-03-14. Reply only OK.",
    ]
    for i in range(1, 7):
        turns.append(
            f"Using bash, generate a file /mnt/user-data/workspace/log{i}.txt with python: 3000 lines like 'evt-{i}-<n> status=<ok|fail> latency=<ms>' (seed {i}). "
            f"Then read the whole file with read_file (not bash) and tell me how many fail lines it has and the max latency, verifying the count with grep -c."
        )
    turns.append("Without reading any files, tell me the project codename, budget, owner and deadline I gave you at the start, and list the fail count you reported for each log file.")
    tid, f = one(d, "compaction", turns)
    msgs = (d.state(tid).get("values") or {}).get("messages") or []
    final = [m for m in msgs if m.get("type") == "ai" and not m.get("tool_calls")]
    print("  final:", str(final[-1].get("content"))[:800] if final else None)


def sc_bigout(d: DF):
    one(d, "bigout", [
        "Run this exact bash command and then tell me the last line it printed: python3 -c \"import sys; [print('row', i, 'x'*200) for i in range(30000)]\"",
        "Now create /mnt/user-data/workspace/big.txt with python containing 200000 lines 'line <n>' and then use read_file on it and tell me the last line number you can see and whether the output was truncated.",
    ])


def sc_uploads(d: DF):
    csv = "id,name,score\n" + "\n".join(f"{i},user{i},{(i * 37) % 101}" for i in range(1, 501)) + "\n"
    notes = "# Notes\n\nThe passing score is 60. Scores above 95 are 'distinction'.\n"
    one(d, "uploads", [
        "I uploaded scores.csv and rules.md. Using python in the sandbox, count how many users passed and how many got distinction per the rules, "
        "write summary.md and a chart chart.png (matplotlib if available, otherwise skip the chart and say so), and present the files.",
    ], uploads={"scores.csv": csv.encode(), "rules.md": notes.encode()})


SC = {"data": sc_data, "subagents": sc_subagents, "compaction": sc_compaction, "bigout": sc_bigout, "uploads": sc_uploads}

if __name__ == "__main__":
    d = DF()
    for name in sys.argv[1:]:
        print("===", name, flush=True)
        SC[name](d)
