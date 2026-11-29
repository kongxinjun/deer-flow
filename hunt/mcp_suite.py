"""Hostile MCP tool outputs with the fake model (DF_BASE :8102 with hunt/mcp_probe_server.py configured)."""
import json, os, time
from dfapi import DF, proxy_log
from fake_suite import check, dangling_tool_calls, state_messages

d = DF()
for label, steps in (("huge", "probe_huge"), ("boom", "probe_boom"), ("parallel", "probe_huge,probe_boom,probe_ok")):
    tid = d.thread(f"mcp-{label}")
    i0 = len(proxy_log())
    t0 = time.time()
    r = d.wait(tid, DF.body(f"[[fake:steps={steps};final=MCP-{label}]] go", model="hunt-fake"))
    rows = [x for x in proxy_log(i0) if x["upstream"] == "fake" and x["n_tools"]]
    msgs = state_messages(d, tid)
    tools = [(m.get("name"), len(str(m.get("content"))), str(m.get("content"))[:200], m.get("status")) for m in msgs if m.get("type") == "tool"]
    facts = {"thread": tid, "http": r.status_code, "wall": round(time.time() - t0, 1), "status": d.runs(tid)[0]["status"], "tool_msgs": tools,
             "next_prompt_chars": [x["prompt_chars"] for x in rows], "dangling": dangling_tool_calls(msgs)}
    print(json.dumps(facts, ensure_ascii=False)[:2500])
    check(f"mcp/{label}: prompt after tool stays bounded (<200k chars)", all(c < 200_000 for c in facts["next_prompt_chars"]), **{k: facts[k] for k in ("thread", "next_prompt_chars")})
    check(f"mcp/{label}: secret in exception not echoed", not any("sk-test-000000000000" in t[2] for t in tools), thread=tid)
