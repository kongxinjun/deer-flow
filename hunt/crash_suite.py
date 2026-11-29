"""Gateway crash / subagent-cancel scenarios with the fake model (Gateway on DF_BASE, default :8102).

Usage: crash_suite.py kill9 <workdir>    SIGKILL the Gateway mid-run, restart it, check recovery
       crash_suite.py subcancel          cancel a lead run while its subagents are busy
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time

import httpx

from dfapi import DF, proxy_log
from fake_suite import check, dangling_tool_calls, state_messages

BASE = os.environ.get("DF_BASE", "http://127.0.0.1:8102")
PORT = BASE.rsplit(":", 1)[1]
HERE = os.path.dirname(os.path.abspath(__file__))


def gw_pid() -> int | None:
    out = subprocess.run(["lsof", "-ti", f"tcp:{PORT}", "-sTCP:LISTEN"], capture_output=True, text=True).stdout.split()
    return int(out[0]) if out else None


def start_gw(workdir: str):
    log = open(f"{workdir}/gateway.log", "a")
    subprocess.Popen([f"{HERE}/gateway.sh", workdir, PORT], stdout=log, stderr=log, env={**os.environ, "HUNT_TRACING": "false"}, start_new_session=True)
    for _ in range(90):
        try:
            if httpx.get(f"{BASE}/health", timeout=2).status_code < 500:
                return
        except Exception:
            pass
        time.sleep(1)
    raise RuntimeError("gateway did not come back")


def sc_kill9(workdir: str):
    d = DF(BASE)
    tid = d.thread("kill9")
    d.wait(tid, DF.body("[[fake:steps=write_file;final=turn1]] t1", model="hunt-fake"))
    r = d.create(tid, DF.body("[[fake:steps=write_file|write_file|write_file|write_file|write_file|write_file|write_file|write_file;delay=1.5;final=never]] t2", model="hunt-fake"))
    rid = r.json()["run_id"]
    time.sleep(6)
    pid = gw_pid()
    os.kill(pid, signal.SIGKILL)
    time.sleep(2)
    start_gw(workdir)
    d2 = DF(BASE, email=d.email)
    t0 = time.time()
    st = None
    while time.time() - t0 < 180:
        st = d2.run(tid, rid)
        if st.get("status") not in ("pending", "running"):
            break
        time.sleep(3)
    facts = {"thread": tid, "run": rid, "status": st.get("status"), "after_s": round(time.time() - t0, 1), "error": st.get("error") or st.get("stop_reason")}
    check("kill9: orphaned run leaves running state within 180 s", st.get("status") not in ("pending", "running"), **facts)
    r3 = d2.wait(tid, DF.body("[[fake:steps=;final=after-crash]] t3", model="hunt-fake"))
    msgs = state_messages(d2, tid)
    finals = [m.get("content") for m in msgs if m.get("type") == "ai" and not m.get("tool_calls")]
    facts2 = {"thread": tid, "http": r3.status_code, "body": r3.text[:300] if r3.status_code != 200 else None, "finals": finals, "dangling": dangling_tool_calls(msgs), "n": len(msgs), "thread_status": d2.c.get(f"/api/threads/{tid}").json().get("status")}
    check("kill9: thread accepts a new run after restart", r3.status_code == 200 and "after-crash" in finals, **facts2)
    check("kill9: no dangling tool calls after recovery", not facts2["dangling"], **facts2)


def sc_subcancel():
    d = DF(BASE)
    tid = d.thread("subcancel")
    i0 = len(proxy_log())
    r = d.create(tid, DF.body("[[fake:steps=task*3;substeps=ls+ls+ls+ls+ls+ls;subdelay=2;final=lead-done]] go", model="hunt-fake", extra_ctx={"subagent_enabled": True}))
    rid = r.json()["run_id"]
    time.sleep(7)
    c = d.cancel(tid, rid, wait="true")
    t_cancel = time.time()
    st = d.wait_status(tid, rid, timeout=60)
    time.sleep(15)
    rows = proxy_log(i0)
    after = [x for x in rows if x["upstream"] == "fake" and x["t0"] > t_cancel + 1]
    bstate = d.c.get(f"/api/threads/{tid}/subagent-batches").json() if False else None
    subs = d.c.get(f"/api/threads/{tid}/subagents")
    facts = {"thread": tid, "cancel_http": c.status_code, "status": st.get("status"), "calls_total": len(rows), "calls_after_cancel": len(after), "subagents_http": subs.status_code, "subagents": subs.text[:600]}
    check("subcancel: no model calls >1 s after lead cancel", not after, **facts)
    msgs = state_messages(d, tid)
    check("subcancel: no dangling tool calls", not dangling_tool_calls(msgs), dangling=dangling_tool_calls(msgs), **facts)


if __name__ == "__main__":
    if sys.argv[1] == "kill9":
        sc_kill9(sys.argv[2])
    else:
        sc_subcancel()
