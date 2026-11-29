"""Queued Web message with an attachment while a run is active (fake model, DF_BASE :8102).

Usage: queued_attach.py [none|interrupt|rollback]   how the active run ends before the queue dispatches.
Checks the queued item's dispatch, the new run's human message, and the uploaded file.
"""
import json, os, subprocess, sys, time, uuid
from dfapi import DF

END = sys.argv[1] if len(sys.argv) > 1 else "none"
HOME = os.environ.get("HUNT_HOME", "/tmp/dfhunt/g2/home")
d = DF()
tid = d.thread(f"qattach-{END}")
r = d.create(tid, DF.body("[[fake:steps=write_file|write_file|write_file|write_file|write_file;delay=1.5;final=A-DONE]] A", model="hunt-fake"))
rid = r.json()["run_id"]
time.sleep(3)
inp = {"request_id": uuid.uuid4().hex, "text": "[[fake:steps=read_file;readpath=/mnt/user-data/uploads/notes.txt;final=B-DONE]] queued B with file", "mode": "queue", "context": {"model_name": "hunt-fake"}}
q = d.c.post(f"/api/threads/{tid}/runs/{rid}/inputs", data={"input": json.dumps(inp)}, files=[("files", ("notes.txt", b"queued attachment body QA-123\n", "text/plain"))])
print("queue http", q.status_code, q.text[:400])
if END != "none":
    time.sleep(1)
    c = d.cancel(tid, rid, action=END, wait="true")
    print("cancel", c.status_code)
t0 = time.time()
while time.time() - t0 < 90:
    runs = d.runs(tid)
    if len(runs) >= 2 and all(x["status"] not in ("pending", "running") for x in runs):
        break
    time.sleep(2)
runs = d.runs(tid)
inputs = d.c.get(f"/api/threads/{tid}/inputs").json()
msgs = (d.state(tid).get("values") or {}).get("messages") or []
humans = [(str(m.get("content"))[:120], (m.get("additional_kwargs") or {}).get("files")) for m in msgs if m.get("type") == "human" and "fake" in str(m.get("content"))]
tools = [(m.get("name"), str(m.get("content"))[:120]) for m in msgs if m.get("type") == "tool"]
uploads = subprocess.run(["find", HOME, "-path", f"*{tid}*", "-type", "f", "-not", "-name", "f_*"], capture_output=True, text=True).stdout.split()
print(json.dumps({"thread": tid, "end": END, "runs": [(x["status"], x["created_at"][11:19]) for x in runs], "inputs": str(inputs)[:800], "humans": humans, "tools": tools[-3:], "files_on_disk": [u.split(tid)[-1] for u in uploads]}, indent=1, ensure_ascii=False))
