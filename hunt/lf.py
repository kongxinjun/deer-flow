"""Langfuse Cloud reader for hunt runs. Keys are read at runtime from the owner's .env.

Usage:
  lf.py thread <thread_id> [--io] [--out file.json]   observations for one DeerFlow thread
  lf.py summary <thread_id>                            per-generation token table
Exports strip known secret shapes (bearer tokens, sk-/pk-lf keys, api_key fields).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time

import httpx

ENV_FILE = os.environ.get("DF_ENV_FILE", "/Users/zwx/LearnSpace/deer-flow/.env")


def _creds() -> tuple[str, str, str]:
    vals = {}
    for line in open(ENV_FILE):
        line = line.strip()
        if line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        if k.startswith("LANGFUSE_"):
            vals[k] = v.strip().strip('"').strip("'")
    return vals["LANGFUSE_BASE_URL"].rstrip("/"), vals["LANGFUSE_PUBLIC_KEY"], vals["LANGFUSE_SECRET_KEY"]


def client() -> httpx.Client:
    base, pk, sk = _creds()
    return httpx.Client(base_url=base, auth=(pk, sk), timeout=120)


def _page(c: httpx.Client, path: str, params: dict) -> list:
    out, cursor = [], None
    while True:
        p = dict(params)
        if cursor:
            p["cursor"] = cursor
        r = c.get(path, params=p)
        if r.status_code in (401, 403):
            sys.exit(f"Langfuse auth failed ({r.status_code}); the cloud keys may be invalid")
        r.raise_for_status()
        j = r.json()
        out += j.get("data", [])
        cursor = (j.get("meta") or {}).get("cursor")
        if not cursor or not j.get("data"):
            return out


def traces_for_session(c: httpx.Client, session_id: str) -> list[str]:
    roots = _page(c, "/api/public/v2/observations", {"sessionId": session_id, "limit": 1000, "fields": "core,basic"})
    return sorted({o["traceId"] for o in roots})


def observations(c: httpx.Client, trace_id: str, io: bool = False) -> list:
    fields = "core,basic,usage,time" + (",io" if io else "")
    return _page(c, "/api/public/v2/observations", {"traceId": trace_id, "limit": 1000, "fields": fields})


SECRET_RES = [
    (re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]{12,}"), "Bearer <redacted>"),
    (re.compile(r"\b(sk|pk)-lf-[A-Za-z0-9\-]{8,}"), "<redacted-lf-key>"),
    (re.compile(r'(?i)("?(api[_-]?key|secret|password|token)"?\s*[:=]\s*)"[^"]{6,}"'), r'\1"<redacted>"'),
]


def strip_secrets(obj):
    s = json.dumps(obj, ensure_ascii=False)
    for rx, rep in SECRET_RES:
        s = rx.sub(rep, s)
    for k in ("VOLCENGINE_API_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_PUBLIC_KEY"):
        v = os.environ.get(k)
        if v and len(v) > 8:
            s = s.replace(v, "<redacted>")
    return json.loads(s)


def thread_dump(thread_id: str, io: bool, wait_s: int = 90) -> dict:
    c = client()
    t0 = time.time()
    tids: list[str] = []
    while time.time() - t0 < wait_s:
        tids = traces_for_session(c, thread_id)
        if tids:
            break
        time.sleep(10)
    return {"thread_id": thread_id, "traces": {t: observations(c, t, io) for t in tids}}


def summary(dump: dict) -> list[dict]:
    rows = []
    for tid, obs in dump["traces"].items():
        for o in sorted(obs, key=lambda o: o.get("startTime") or ""):
            u = o.get("usageDetails") or {}
            rows.append({
                "trace": tid[:8], "type": o.get("type"), "name": o.get("name"), "start": (o.get("startTime") or "")[11:19],
                "in": u.get("input"), "cache": u.get("input_cache_read"), "out": u.get("output"),
                "lat": o.get("latency"), "level": o.get("level"), "parent": (o.get("parentObservationId") or "")[:8], "id": (o.get("id") or "")[:8],
            })
    return rows


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd")
    ap.add_argument("thread")
    ap.add_argument("--io", action="store_true")
    ap.add_argument("--out")
    a = ap.parse_args()
    d = thread_dump(a.thread, a.io)
    if a.out:
        json.dump(strip_secrets(d), open(a.out, "w"), ensure_ascii=False, indent=1)
    if a.cmd == "summary":
        for r in summary(d):
            if r["type"] in ("GENERATION", "TOOL") or r["level"] in ("ERROR", "WARNING"):
                print(r)
    print("traces:", len(d["traces"]), "observations:", sum(len(v) for v in d["traces"].values()), file=sys.stderr)
