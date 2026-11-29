"""Does a thread recover when its AIO sandbox container dies?

Usage: dead_sandbox.py [between_runs|mid_run] [model]
Gateway at DF_BASE (AIO sandbox, container prefix dfhunt-aio). Default model hunt-fake,
whose bash step runs `sleep 2; echo <tag>-<i>`.
between_runs: turn 1 runs bash (container starts), the container is docker-killed,
              turn 2 runs bash on the same thread.
mid_run:      one run with several bash steps; the container is killed during step 2.
Prints every bash tool result so the outcome is visible without the model's summary.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time

from dfapi import DF, tool_names

MODE = sys.argv[1] if len(sys.argv) > 1 else "between_runs"
MODEL = sys.argv[2] if len(sys.argv) > 2 else "hunt-fake"


def containers_for(tid: str) -> list[str]:
    out = []
    for n in subprocess.run(["docker", "ps", "--format", "{{.Names}}"], capture_output=True, text=True).stdout.split():
        if n.startswith("dfhunt-aio") and tid in subprocess.run(["docker", "inspect", "-f", "{{json .Mounts}}", n], capture_output=True, text=True).stdout:
            out.append(n)
    return out


def bash_results(d: DF, tid: str) -> list[str]:
    msgs = (d.state(tid).get("values") or {}).get("messages") or []
    return [str(m.get("content"))[:160] for m in msgs if m.get("type") == "tool" and m.get("name") == "bash"]


def main():
    d = DF()
    tid = d.thread(f"dead-sandbox-{MODE}")
    facts: dict = {"thread": tid, "mode": MODE}
    if MODE == "between_runs":
        r1 = d.wait(tid, DF.body("[[fake:steps=bash;final=T1;tag=one]] t1" if MODEL == "hunt-fake" else "Run `echo one` with bash and reply with its output.", model=MODEL))
        cts = containers_for(tid)
        facts["turn1"] = {"http": r1.status_code, "containers": cts, "bash": bash_results(d, tid)}
        for c in cts:
            subprocess.run(["docker", "kill", c], capture_output=True)
        time.sleep(2)
        t0 = time.time()
        r2 = d.wait(tid, DF.body("[[fake:steps=bash|bash|bash;final=T2;tag=two]] t2" if MODEL == "hunt-fake" else "Run `echo two` with bash and reply with its output.", model=MODEL))
        facts["turn2"] = {"http": r2.status_code, "wall_s": round(time.time() - t0, 1), "containers_after": containers_for(tid), "bash": bash_results(d, tid)[len(facts["turn1"]["bash"]):]}
        r3 = d.wait(tid, DF.body("[[fake:steps=bash;final=T3;tag=three]] t3" if MODEL == "hunt-fake" else "Run `echo three` with bash and reply with its output.", model=MODEL))
        facts["turn3"] = {"http": r3.status_code, "containers_after": containers_for(tid), "bash": bash_results(d, tid)[-1:]}
    else:
        r = d.create(tid, DF.body("[[fake:steps=bash|bash|bash|bash|bash;final=MID;tag=mid]] m", model=MODEL))
        rid = r.json()["run_id"]
        cts = []
        for _ in range(60):
            cts = containers_for(tid)
            if cts and len(bash_results(d, tid)) >= 1:
                break
            time.sleep(0.5)
        for c in cts:
            subprocess.run(["docker", "kill", c], capture_output=True)
        st = d.wait_status(tid, rid, timeout=300)
        facts["run"] = {"status": st.get("status"), "killed": cts, "containers_after": containers_for(tid), "bash": bash_results(d, tid), "tools": tool_names(d.messages(tid))}
        r2 = d.wait(tid, DF.body("[[fake:steps=bash;final=NEXT;tag=next]] n", model=MODEL))
        facts["next_turn"] = {"http": r2.status_code, "containers_after": containers_for(tid), "bash": bash_results(d, tid)[-1:]}
    print(json.dumps(facts, indent=1, ensure_ascii=False))
    json.dump(facts, open(f"/tmp/dfhunt/dead-sandbox-{MODE}-{int(time.time())}.json", "w"), indent=1)


if __name__ == "__main__":
    main()
