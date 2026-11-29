"""Fake-LLM scenarios against a live Gateway: lifecycle and accounting invariants.

Usage: fake_suite.py <scenario> [...]   scenarios: usage, cancel, multitask, join, faults, load
Each scenario prints a JSON fact line per case and a PASS/FAIL per invariant.
The fake model's usage is deterministic (prompt_tokens = prompt chars // 4,
completion_tokens = 10), so Gateway token counters can be checked exactly
against the proxy log.
"""

from __future__ import annotations

import json
import sys
import threading
import time

from dfapi import DF, proxy_log, proxy_rules, tool_names

FAKE = "hunt-fake"
RESULTS: list[dict] = []


def check(name: str, ok: bool, **facts):
    RESULTS.append({"check": name, "ok": bool(ok), **facts})
    print(("PASS " if ok else "FAIL ") + name, json.dumps(facts, default=str)[:600], flush=True)


def calls_since(i0: int, upstream: str = "fake") -> list[dict]:
    return [r for r in proxy_log(i0) if r["upstream"] == upstream]


def state_messages(d: DF, tid: str) -> list[dict]:
    return (d.state(tid).get("values") or {}).get("messages") or []


def dangling_tool_calls(msgs: list[dict]) -> list[str]:
    called, answered = [], set()
    for m in msgs:
        for tc in m.get("tool_calls") or []:
            called.append(tc.get("id"))
        if m.get("type") == "tool":
            answered.add(m.get("tool_call_id"))
    return [c for c in called if c not in answered]


def dup_ids(msgs: list[dict]) -> list[str]:
    seen, dups = set(), []
    for m in msgs:
        i = m.get("id")
        if i in seen:
            dups.append(i)
        seen.add(i)
    return dups


# --------------------------------------------------------------------------- usage
def sc_usage(d: DF):
    for label, prompt, ctx in (
        ("lead-3calls", "[[fake:steps=write_file*2|read_file;final=U1]] go", {}),
        ("subagent-2", "[[fake:steps=task*2;final=U2]] go", {"subagent_enabled": True}),
    ):
        tid = d.thread(f"usage-{label}")
        i0 = len(proxy_log())
        r = d.wait(tid, DF.body(prompt, model=FAKE, extra_ctx=ctx))
        time.sleep(3)
        rows = calls_since(i0)
        tool_rows = [x for x in rows if x["n_tools"]]
        exp_in = sum(x["usage"]["prompt"] for x in rows)
        exp_in_tools = sum(x["usage"]["prompt"] for x in tool_rows)
        exp_out = sum(x["usage"]["completion"] for x in rows)
        runs = d.runs(tid)
        tu = d.token_usage(tid)
        run = runs[0] if runs else {}
        facts = {
            "thread": tid, "http": r.status_code, "proxy_calls": len(rows), "proxy_tool_calls": len(tool_rows),
            "proxy_in_all": exp_in, "proxy_in_tool_calls": exp_in_tools, "proxy_out_all": exp_out,
            "run_in": run.get("total_input_tokens"), "run_out": run.get("total_output_tokens"),
            "run_llm_calls": run.get("llm_call_count"), "lead": run.get("lead_agent_tokens"), "sub": run.get("subagent_tokens"),
            "mw": run.get("middleware_tokens"), "thread_usage": {k: v for k, v in tu.items() if k != "context_usage"},
            "tools": tool_names(d.messages(tid)),
        }
        check(f"usage/{label}: run input tokens == proxy-observed prompt tokens", run.get("total_input_tokens") in (exp_in, exp_in_tools), **facts)
        check(f"usage/{label}: llm_call_count == proxy calls", run.get("llm_call_count") in (len(rows), len(tool_rows)), **facts)


# --------------------------------------------------------------------------- cancel
def sc_cancel(d: DF):
    for action in ("interrupt", "rollback"):
        tid = d.thread(f"cancel-{action}")
        d.wait(tid, DF.body("[[fake:steps=write_file;final=first]] first turn", model=FAKE))
        before = state_messages(d, tid)
        r = d.create(tid, DF.body("[[fake:steps=write_file|write_file|write_file|write_file|write_file|write_file;delay=1.5;final=never]] slow", model=FAKE))
        rid = r.json()["run_id"]
        time.sleep(5)
        c = d.cancel(tid, rid, action=action, wait="true")
        st = d.wait_status(tid, rid, timeout=60)
        msgs = state_messages(d, tid)
        facts = {"thread": tid, "cancel_http": c.status_code, "status": st.get("status"), "n_before": len(before), "n_after": len(msgs), "dangling": dangling_tool_calls(msgs), "dups": dup_ids(msgs)}
        check(f"cancel/{action}: run ends interrupted", st.get("status") in ("interrupted", "cancelled"), **facts)
        if action == "rollback":
            check("cancel/rollback: state back to pre-run messages", [m.get("id") for m in msgs] == [m.get("id") for m in before], **facts)
        check(f"cancel/{action}: no duplicated message ids", not facts["dups"], **facts)
        # follow-up must work and see consistent history
        i0 = len(proxy_log())
        r2 = d.wait(tid, DF.body("[[fake:steps=;final=after-cancel]] next", model=FAKE))
        rows = calls_since(i0)
        msgs2 = state_messages(d, tid)
        last_ai = [m for m in msgs2 if m.get("type") == "ai"][-1:]
        facts2 = {"thread": tid, "http": r2.status_code, "roles_sent": [x["roles"] for x in rows if x["n_tools"]], "last_ai": (last_ai[0].get("content") if last_ai else None), "dangling": dangling_tool_calls(msgs2)}
        check(f"cancel/{action}: follow-up run succeeds", r2.status_code == 200 and last_ai and "after-cancel" in str(last_ai[0].get("content")), **facts2)


# --------------------------------------------------------------------------- multitask
def sc_multitask(d: DF):
    for strategy in ("reject", "enqueue", "interrupt", "rollback"):
        tid = d.thread(f"mt-{strategy}")
        a = d.create(tid, DF.body("[[fake:steps=write_file|write_file|write_file|write_file;delay=1.5;final=A-DONE]] A", model=FAKE)).json()
        time.sleep(3)
        rb = d.create(tid, DF.body("[[fake:steps=;final=B-DONE]] B", model=FAKE, multitask_strategy=strategy))
        b = rb.json() if rb.status_code < 300 else {}
        sa = d.wait_status(tid, a["run_id"], timeout=120)
        sb = d.wait_status(tid, b["run_id"], timeout=120) if b.get("run_id") else {}
        msgs = state_messages(d, tid)
        humans = [str(m.get("content"))[-3:] for m in msgs if m.get("type") == "human" and "fake" in str(m.get("content"))]
        finals = [str(m.get("content")) for m in msgs if m.get("type") == "ai" and not m.get("tool_calls")]
        facts = {"thread": tid, "b_http": rb.status_code, "b_body": str(rb.json())[:200] if rb.status_code >= 300 else None, "A": sa.get("status"), "B": sb.get("status"), "humans": humans, "finals": finals, "dangling": dangling_tool_calls(msgs), "dups": dup_ids(msgs)}
        exp = {
            "reject": rb.status_code == 409 and sa.get("status") == "success",
            "enqueue": sa.get("status") == "success" and sb.get("status") == "success" and finals[-2:] == ["A-DONE", "B-DONE"],
            "interrupt": sa.get("status") == "interrupted" and sb.get("status") == "success" and "B-DONE" in finals and "A-DONE" not in finals,
            "rollback": sa.get("status") in ("interrupted", "cancelled", "error") and sb.get("status") == "success" and "A-DONE" not in finals and " A" not in humans,
        }[strategy]
        check(f"multitask/{strategy}: expected outcome", exp, **facts)
        check(f"multitask/{strategy}: no dangling/dup", not facts["dangling"] and not facts["dups"], **facts)


# --------------------------------------------------------------------------- join / reconnect
def sc_join(d: DF):
    tid = d.thread("join")
    body = DF.body("[[fake:steps=write_file|write_file|write_file|write_file;delay=1;final=JOIN-DONE]] j", model=FAKE, on_disconnect="continue")
    first: list = []
    rid = None
    last_id = None
    with d.c.stream("POST", f"/api/threads/{tid}/runs/stream", json=body) as r:
        loc = r.headers.get("content-location", "")
        rid = loc.rstrip("/").split("/")[-1] if loc else None
        ev, data, eid = None, [], None
        for line in r.iter_lines():
            if line.startswith("event:"):
                ev = line[6:].strip()
            elif line.startswith("id:"):
                eid = line[3:].strip()
            elif line.startswith("data:"):
                data.append(line[5:].strip())
            elif line == "" and (ev or data):
                first.append((eid, ev))
                last_id = eid or last_id
                ev, data = None, []
                if len(first) >= 6:
                    break
    hdr = {"Last-Event-ID": last_id} if last_id else {}
    rest = [(e, v) for e, v in d.join(tid, rid, headers=hdr)]
    evs = [e for e, _ in rest]
    msgs = state_messages(d, tid)
    finals = [m.get("content") for m in msgs if m.get("type") == "ai" and not m.get("tool_calls")]
    facts = {"thread": tid, "run": rid, "first_events": first, "last_id": last_id, "join_events": evs[:5] + ["..."] + evs[-3:], "n_join": len(evs), "finals": finals, "status": d.run(tid, rid).get("status") if rid else None}
    check("join: reconnect stream ends with end event", "end" in evs, **facts)
    vals = [v for e, v in rest if e == "values" and isinstance(v, dict)]
    last_vals = vals[-1]["messages"][-1].get("content") if vals and vals[-1].get("messages") else None
    check("join: last values event carries final answer", last_vals == "JOIN-DONE", last_vals=last_vals, **facts)


# --------------------------------------------------------------------------- model faults
def sc_faults(d: DF):
    cases = [
        ("http500-always", [{"upstream": "fake", "action": "http_500"}]),
        ("http429-once", [{"upstream": "fake", "action": "http_429", "remaining": 1}]),
        ("stream-cut-always", [{"upstream": "fake", "action": "stream_cut"}]),
        ("bad-json-always", [{"upstream": "fake", "action": "bad_json"}]),
        ("http500-on-2nd", [{"upstream": "fake", "on_calls": [2], "action": "http_500"}]),
    ]
    for label, rules in cases:
        proxy_rules(rules, reset=True)
        tid = d.thread(f"fault-{label}")
        i0 = len(proxy_log())
        t0 = time.time()
        events = []
        try:
            for e, v in d.stream(tid, DF.body("[[fake:steps=write_file;final=FAULT-DONE;bigfinal=0]] f", model=FAKE)):
                if e in ("error", "end", "http"):
                    events.append((e, str(v)[:300]))
        except Exception as ex:  # noqa: BLE001
            events.append(("client-exc", repr(ex)[:200]))
        proxy_rules([])
        elapsed = round(time.time() - t0, 1)
        rs = d.runs(tid)
        msgs = state_messages(d, tid)
        rows = calls_since(i0)
        finals = [m.get("content") for m in msgs if m.get("type") == "ai" and not m.get("tool_calls")]
        facts = {"thread": tid, "elapsed": elapsed, "status": rs[0].get("status") if rs else None, "stop_reason": rs[0].get("stop_reason") if rs else None,
                 "events": events, "proxy_calls": [(x["n"], x.get("fault"), x.get("status")) for x in rows], "finals": [str(f)[:120] for f in finals], "n_msgs": len(msgs), "dangling": dangling_tool_calls(msgs)}
        recoverable = label in ("http429-once",)
        if recoverable:
            check(f"faults/{label}: recovers to success", facts["status"] == "success" and "FAULT-DONE" in finals, **facts)
        else:
            surfaced = any(e == "error" for e, _ in events) or facts["status"] == "error"
            check(f"faults/{label}: failure surfaced as error (not success)", surfaced and facts["status"] != "success", **facts)
        check(f"faults/{label}: no dangling tool calls", not facts["dangling"], **facts)


# --------------------------------------------------------------------------- load
def sc_load(d: DF, n_threads: int = 20, rounds: int = 3):
    import subprocess

    def rss():
        pid = subprocess.run(["lsof", "-ti", "tcp:8101", "-sTCP:LISTEN"], capture_output=True, text=True).stdout.split()
        out = subprocess.run(["ps", "-o", "rss=", "-p", pid[0]], capture_output=True, text=True).stdout.strip() if pid else "0"
        return int(out or 0) // 1024

    rss0 = rss()
    lat, errs = [], []
    for rnd in range(rounds):
        tids = [d.thread(f"load-{rnd}-{i}") for i in range(n_threads)]

        def go(t):
            t0 = time.time()
            r = d.wait(t, DF.body("[[fake:steps=write_file|read_file;final=LOAD]] l", model=FAKE))
            lat.append(time.time() - t0)
            if r.status_code != 200:
                errs.append((t, r.status_code, r.text[:200]))

        ths = [threading.Thread(target=go, args=(t,)) for t in tids]
        [t.start() for t in ths]
        [t.join() for t in ths]
        bad = []
        for t in tids:
            rs = d.runs(t)
            if not rs or rs[0].get("status") != "success":
                bad.append((t, rs[0].get("status") if rs else None))
        print(json.dumps({"round": rnd, "rss_mb": rss(), "p50": sorted(lat)[len(lat) // 2], "max": max(lat), "errs": errs[-3:], "bad": bad[:3]}), flush=True)
    check("load: all runs success", not errs, errs=errs[:5])
    check("load: gateway RSS growth < 200 MB", rss() - rss0 < 200, rss0=rss0, rss1=rss())


SC = {"usage": sc_usage, "cancel": sc_cancel, "multitask": sc_multitask, "join": sc_join, "faults": sc_faults, "load": sc_load}

if __name__ == "__main__":
    d = DF()
    for name in sys.argv[1:] or list(SC):
        print(f"=== {name}", flush=True)
        try:
            SC[name](d)
        except Exception as ex:  # noqa: BLE001
            import traceback

            traceback.print_exc()
            check(f"{name}: scenario crashed", False, exc=repr(ex))
    out = f"/tmp/dfhunt/fake-{int(time.time())}.json"
    json.dump(RESULTS, open(out, "w"), indent=1, default=str)
    print("saved", out, "fails:", sum(1 for r in RESULTS if not r["ok"]))
