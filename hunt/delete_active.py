"""Delete a thread while its run is active (fake model, DF_BASE :8102, local sandbox under DEER_FLOW_HOME)."""
import json, os, subprocess, time
from dfapi import DF, proxy_log

HOME = os.environ.get("HUNT_HOME", "/tmp/dfhunt/g2/home")
d = DF()
tid = d.thread("delete-active")
r = d.create(tid, DF.body("[[fake:steps=write_file|write_file|write_file|write_file|write_file|write_file;delay=1.5;final=AFTER-DELETE]] slow", model="hunt-fake"))
rid = r.json()["run_id"]
time.sleep(4)
i0 = len(proxy_log())
dl = d.c.delete(f"/api/threads/{tid}")
t_del = time.time()
time.sleep(15)
calls_after = [x for x in proxy_log(i0) if x["upstream"] == "fake" and x["t0"] > t_del + 1 and x["n_tools"]]
run = d.c.get(f"/api/threads/{tid}/runs/{rid}")
dirs = subprocess.run(["find", HOME, "-type", "d", "-name", tid], capture_output=True, text=True).stdout.split()
files = subprocess.run(["find", *dirs, "-type", "f"], capture_output=True, text=True).stdout.split() if dirs else []
thread = d.c.get(f"/api/threads/{tid}")
r2 = d.wait(tid, DF.body("[[fake:steps=;final=x]] again", model="hunt-fake"))
print(json.dumps({"thread": tid, "delete_http": dl.status_code, "delete_body": dl.text[:200], "lead_calls_after_delete": len(calls_after),
                  "run_http": run.status_code, "run": run.text[:200], "thread_get": thread.status_code, "dirs_left": dirs, "files_left": files[:10], "new_run_on_deleted_thread": (r2.status_code, r2.text[:150])}, indent=1))
