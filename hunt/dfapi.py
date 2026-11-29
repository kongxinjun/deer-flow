"""Small DeerFlow Gateway client for hunt scenarios (register, threads, runs, SSE)."""

from __future__ import annotations

import json
import os
import time
import uuid
from typing import Any, Iterator

import httpx

BASE = os.environ.get("DF_BASE", "http://127.0.0.1:8101")
PROXY = os.environ.get("HUNT_PROXY", "http://127.0.0.1:8199")


class DF:
    def __init__(self, base: str = BASE, email: str | None = None, password: str = "Hunt-test-pass-1234"):
        self.base = base
        self.c = httpx.Client(base_url=base, timeout=httpx.Timeout(1800, connect=10), headers={"Origin": base})
        self.email = email or f"hunt-{uuid.uuid4().hex[:8]}@example.com"
        r = self.c.post("/api/v1/auth/register", json={"email": self.email, "password": password})
        if r.status_code >= 400:
            r = self.c.post("/api/v1/auth/login/local", data={"username": self.email, "password": password})
            r.raise_for_status()
        self.c.headers["X-CSRF-Token"] = self.c.cookies.get("csrf_token") or ""

    # --- threads -------------------------------------------------------
    def thread(self, label: str = "hunt") -> str:
        r = self.c.post("/api/threads", json={"metadata": {"label": label}})
        r.raise_for_status()
        return r.json()["thread_id"]

    def upload(self, tid: str, files: dict[str, bytes]) -> dict:
        r = self.c.post(f"/api/threads/{tid}/uploads", files=[("files", (n, d, "application/octet-stream")) for n, d in files.items()])
        r.raise_for_status()
        return r.json()

    def state(self, tid: str) -> dict:
        return self.c.get(f"/api/threads/{tid}/state").json()

    def messages(self, tid: str, limit: int = 200) -> Any:
        return self.c.get(f"/api/threads/{tid}/messages", params={"limit": limit}).json()

    def runs(self, tid: str) -> list:
        return self.c.get(f"/api/threads/{tid}/runs").json()

    def run(self, tid: str, rid: str) -> dict:
        return self.c.get(f"/api/threads/{tid}/runs/{rid}").json()

    def token_usage(self, tid: str) -> dict:
        return self.c.get(f"/api/threads/{tid}/token-usage").json()

    # --- runs ----------------------------------------------------------
    @staticmethod
    def body(prompt: str | list, model: str = "hunt-economy", thinking: bool = False, extra_ctx: dict | None = None, **kw) -> dict:
        msgs = prompt if isinstance(prompt, list) else [{"role": "user", "content": prompt}]
        b = {
            "assistant_id": kw.pop("assistant_id", "lead_agent"),
            "input": {"messages": msgs},
            "config": {"recursion_limit": 1000},
            "context": {"model_name": model, "thinking_enabled": thinking, **(extra_ctx or {})},
            "stream_mode": kw.pop("stream_mode", ["values", "messages-tuple", "custom", "updates"]),
        }
        b.update(kw)
        return b

    def wait(self, tid: str, body: dict) -> httpx.Response:
        return self.c.post(f"/api/threads/{tid}/runs/wait", json=body)

    def create(self, tid: str, body: dict) -> httpx.Response:
        return self.c.post(f"/api/threads/{tid}/runs", json=body)

    def cancel(self, tid: str, rid: str, **params) -> httpx.Response:
        return self.c.post(f"/api/threads/{tid}/runs/{rid}/cancel", params=params)

    def stream(self, tid: str, body: dict, max_events: int | None = None) -> Iterator[tuple[str, Any]]:
        with self.c.stream("POST", f"/api/threads/{tid}/runs/stream", json=body) as r:
            yield ("http", {"status": r.status_code, "headers": dict(r.headers)})
            yield from _sse(r, max_events)

    def join(self, tid: str, rid: str, headers: dict | None = None, max_events: int | None = None) -> Iterator[tuple[str, Any]]:
        with self.c.stream("GET", f"/api/threads/{tid}/runs/{rid}/join", headers=headers or {}) as r:
            yield ("http", {"status": r.status_code})
            yield from _sse(r, max_events)

    def wait_status(self, tid: str, rid: str, timeout: float = 600, done=("success", "error", "interrupted", "timeout", "cancelled")) -> dict:
        t0 = time.time()
        while time.time() - t0 < timeout:
            r = self.run(tid, rid)
            if r.get("status") in done:
                return r
            time.sleep(1)
        return self.run(tid, rid)


def _sse(r: httpx.Response, max_events: int | None) -> Iterator[tuple[str, Any]]:
    event, data, n = None, [], 0
    for line in r.iter_lines():
        if line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            data.append(line[5:].strip())
        elif line.startswith("id:"):
            pass
        elif line == "":
            if event or data:
                raw = "\n".join(data)
                try:
                    val = json.loads(raw) if raw else None
                except ValueError:
                    val = raw
                yield (event or "message", val)
                n += 1
                if max_events and n >= max_events:
                    return
            event, data = None, []


def proxy_rules(rules: list, reset: bool = False) -> dict:
    return httpx.post(f"{PROXY}/admin/rules", json={"rules": rules, "reset_counts": reset}).json()


def proxy_log(since: int = 0) -> list:
    return httpx.get(f"{PROXY}/admin/log", params={"since": since}).json()


def tool_names(msgs: Any) -> list[str]:
    out: list[str] = []

    def walk(node):
        if isinstance(node, dict):
            if node.get("type") == "tool" and isinstance(node.get("name"), str):
                out.append(node["name"])
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(msgs)
    return out
