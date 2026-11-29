"""Does a client disconnect from /runs/wait (or /runs/stream) cancel the run (on_disconnect default 'cancel')?

Usage: DF_BASE=... wait_disconnect.py [wait|stream] [cancel|continue|default]
A child process opens the request and is SIGKILLed after 4 s; the parent then polls the run.
"""
import json, multiprocessing as mp, os, signal, sys, time
from dfapi import DF

EP = sys.argv[1] if len(sys.argv) > 1 else "wait"
POL = sys.argv[2] if len(sys.argv) > 2 else "default"


def child(email, tid, q):
    d = DF(email=email)
    body = DF.body("[[fake:steps=write_file|write_file|write_file|write_file|write_file|write_file|write_file|write_file;delay=1.5;final=SHOULD-NOT-FINISH]] slow", model="hunt-fake")
    if POL != "default":
        body["on_disconnect"] = POL
    q.put("start")
    if EP == "wait":
        d.wait(tid, body)
    else:
        for _ in d.stream(tid, body):
            pass


if __name__ == "__main__":
    d = DF()
    tid = d.thread(f"disc-{EP}-{POL}")
    q = mp.Queue()
    p = mp.Process(target=child, args=(d.email, tid, q))
    p.start(); q.get(); time.sleep(4)
    os.kill(p.pid, signal.SIGKILL); p.join()
    t_kill = time.time()
    rid = d.runs(tid)[0]["run_id"]
    st = d.wait_status(d and tid, rid, timeout=60)
    msgs = (d.state(tid).get("values") or {}).get("messages") or []
    finals = [m.get("content") for m in msgs if m.get("type") == "ai" and not m.get("tool_calls")]
    print(json.dumps({"endpoint": EP, "on_disconnect": POL, "thread": tid, "run": rid, "status": st.get("status"), "ended_after_kill_s": round(time.time() - t_kill, 1), "finals": finals, "tool_msgs": sum(1 for m in msgs if m.get("type") == "tool")}))


def retry_after_timeout():
    """A client with a 4 s timeout gives up on /runs/wait and retries on the same thread."""
    import httpx
    d = DF()
    tid = d.thread("disc-retry")
    body = DF.body("[[fake:steps=write_file|write_file|write_file|write_file|write_file|write_file;delay=1.5;final=FIRST-ATTEMPT]] slow", model="hunt-fake")
    try:
        d.c.post(f"/api/threads/{tid}/runs/wait", json=body, timeout=4)
    except httpx.TimeoutException:
        pass
    r2 = d.wait(tid, DF.body("[[fake:steps=;final=RETRY]] retry", model="hunt-fake"))
    time.sleep(12)
    runs = [(x["status"], x["created_at"][11:19]) for x in d.runs(tid)]
    print(json.dumps({"thread": tid, "retry_http": r2.status_code, "retry_body": r2.text[:300], "runs": runs}))
