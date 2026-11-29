"""Regenerate / edit-regenerate consistency with the fake model (DF_BASE default :8102)."""
import json, os, sys
from dfapi import DF
from fake_suite import check, dangling_tool_calls, dup_ids, state_messages

F = "hunt-fake"
d = DF(os.environ.get("DF_BASE", "http://127.0.0.1:8102"))


def ai_finals(msgs):
    return [m.get("content") for m in msgs if m.get("type") == "ai" and not m.get("tool_calls")]


def humans(msgs):
    return [str(m.get("content"))[-12:] for m in msgs if m.get("type") == "human" and "fake" in str(m.get("content"))]


def feed(tid):
    j = d.messages(tid)
    rows = j if isinstance(j, list) else j.get("data", j.get("messages", []))
    out = []
    for r in rows:
        c = r.get("content") if isinstance(r, dict) else None
        if isinstance(r, dict) and r.get("type") in ("ai", "human") and isinstance(c, str) and ("ANS" in c or "fake" in c):
            out.append((r.get("type"), c[-14:]))
    return out


def run_prepared(tid, prep, text):
    body = DF.body(prep["input"]["messages"] if prep["input"].get("messages") else text, model=F)
    body["input"] = prep["input"]
    body["checkpoint"] = prep["checkpoint"]
    body["metadata"] = prep["metadata"]
    return d.wait(tid, body)


for mode in ("regenerate", "edit"):
    tid = d.thread(f"regen-{mode}")
    d.wait(tid, DF.body("[[fake:steps=write_file;final=ANS-1]] turn one", model=F))
    d.wait(tid, DF.body("[[fake:steps=write_file|read_file;final=ANS-2]] turn two", model=F))
    msgs = state_messages(d, tid)
    if mode == "regenerate":
        last_ai = [m for m in msgs if m.get("type") == "ai" and not m.get("tool_calls")][-1]
        p = d.c.post(f"/api/threads/{tid}/runs/regenerate/prepare", json={"message_id": last_ai["id"]})
    else:
        h2 = [m for m in msgs if m.get("type") == "human" and "turn two" in str(m.get("content"))][-1]
        p = d.c.post(f"/api/threads/{tid}/runs/edit-regenerate/prepare", json={"human_message_id": h2["id"], "replacement_text": "[[fake:steps=ls;final=ANS-2-EDITED]] turn two edited"})
    if p.status_code != 200:
        check(f"{mode}: prepare succeeds", False, http=p.status_code, body=p.text[:400]); continue
    prep = p.json()
    if mode == "regenerate":
        # the fake keys off the directive, so change the final for the regenerated answer via the proxy? keep same plan
        pass
    r = run_prepared(tid, prep, None)
    msgs2 = state_messages(d, tid)
    facts = {"thread": tid, "prep_keys": list(prep), "input": str(prep["input"])[:300], "http": r.status_code, "body": r.text[:300] if r.status_code != 200 else None,
             "finals": ai_finals(msgs2), "humans": humans(msgs2), "n_before": len(msgs), "n_after": len(msgs2), "dangling": dangling_tool_calls(msgs2), "dups": dup_ids(msgs2),
             "feed": feed(tid), "runs": [(x.get("status"), x.get("metadata", {}).get("run_kind") or x.get("metadata", {}).get("regenerate_of")) for x in d.runs(tid)]}
    exp_finals = ["ANS-1", "ANS-2"] if mode == "regenerate" else ["ANS-1", "ANS-2-EDITED"]
    check(f"{mode}: state has exactly one answer per turn", facts["finals"] == exp_finals, **facts)
    check(f"{mode}: no dup ids / dangling", not facts["dups"] and not facts["dangling"], **facts)
    if mode == "edit":
        check("edit: old human text gone from state", not any("turn two" == h[-8:] for h in facts["humans"]) and len(facts["humans"]) == 2, **facts)
