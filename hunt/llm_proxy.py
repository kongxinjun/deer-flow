"""OpenAI-compatible LLM proxy for DeerFlow bug hunting.

Two upstreams behind one port:

* ``/real/...`` forwards to the real relay (``HUNT_UPSTREAM``, default the Ark
  plan endpoint). The client's ``Authorization`` header is passed through, so
  this process never reads or stores a key.
* ``/fake/chat/completions`` is a scripted model. A directive in the first
  user message drives it, e.g. ``[[fake:steps=write_file,bash|read_file;delay=2]]``:
  each ``|``-separated step is one model turn that emits the listed tool calls
  (``tool*3`` repeats a call); after the last step it answers ``final``.
  Requests without tools (title, memory, summary) get a short plain answer.

Fault injection (``POST /admin/rules``) applies to either upstream:
``{"rules": [{"upstream": "real", "on_calls": [3], "action": "http_500"}]}``.
Actions: ``http_500``, ``http_429``, ``delay:<s>``, ``hang``, ``stream_cut``,
``bad_json``, ``empty``. ``GET /admin/log`` returns one row per request
(upstream, model, message count, prompt chars, tool count, status, latency,
usage) so token growth can be checked without the provider's dashboard.

Run: ``python hunt/llm_proxy.py --port 8199``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import time
import uuid
from typing import Any

import httpx
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

UPSTREAM = os.environ.get("HUNT_UPSTREAM", "https://ark.cn-beijing.volces.com/api/plan/v3").rstrip("/")
STATE: dict[str, Any] = {"rules": [], "calls": {"real": 0, "fake": 0}, "log": []}
_client = httpx.AsyncClient(timeout=httpx.Timeout(900, connect=30))
_DIRECTIVE = re.compile(r"\[\[fake:(.*?)\]\]", re.S)


def _summarize(body: dict) -> dict:
    msgs = body.get("messages") or []
    chars = 0
    for m in msgs:
        c = m.get("content")
        if isinstance(c, str):
            chars += len(c)
        elif isinstance(c, list):
            chars += sum(len(p.get("text", "")) for p in c if isinstance(p, dict))
        for tc in m.get("tool_calls") or []:
            chars += len(json.dumps(tc))
    return {
        "model": body.get("model"),
        "n_messages": len(msgs),
        "prompt_chars": chars,
        "n_tools": len(body.get("tools") or []),
        "tools": [t.get("function", {}).get("name") for t in body.get("tools") or []],
        "stream": bool(body.get("stream")),
        "roles": "".join((m.get("role") or "?")[0] for m in msgs),
    }


def _pick_rule(upstream: str, n: int) -> str | None:
    for r in STATE["rules"]:
        if r.get("upstream", "real") not in (upstream, "any"):
            continue
        if "on_calls" in r and n not in r["on_calls"]:
            continue
        if "every_nth" in r and n % int(r["every_nth"]) != 0:
            continue
        if r.get("remaining") is not None:
            if r["remaining"] <= 0:
                continue
            r["remaining"] -= 1
        return r["action"]
    return None


async def _apply_pre(action: str | None) -> Response | None:
    if not action:
        return None
    if action == "http_500":
        return JSONResponse({"error": {"message": "injected upstream failure", "type": "server_error"}}, status_code=500)
    if action == "http_429":
        return JSONResponse({"error": {"message": "injected rate limit", "type": "rate_limit"}}, status_code=429)
    if action.startswith("delay:"):
        await asyncio.sleep(float(action.split(":", 1)[1]))
        return None
    if action == "hang":
        await asyncio.sleep(3600)
    if action == "bad_json":
        return Response("{not json", media_type="application/json")
    if action == "empty":
        return Response(b"", media_type="application/json")
    return None


async def real(request: Request) -> Response:
    path = request.path_params["path"]
    raw = await request.body()
    try:
        body = json.loads(raw) if raw else {}
    except ValueError:
        body = {}
    STATE["calls"]["real"] += 1
    n = STATE["calls"]["real"]
    row = {"upstream": "real", "n": n, "path": path, "t0": time.time(), **_summarize(body)}
    STATE["log"].append(row)
    action = _pick_rule("real", n)
    row["fault"] = action
    early = await _apply_pre(action)
    if early is not None:
        row["status"] = early.status_code
        row["latency_s"] = round(time.time() - row["t0"], 2)
        return early
    headers = {k: v for k, v in request.headers.items() if k.lower() in ("authorization", "content-type", "accept")}
    # Ask for an uncompressed body: raw bytes are relayed without Content-Encoding.
    headers["accept-encoding"] = "identity"
    if body.get("stream"):
        body.setdefault("stream_options", {"include_usage": True})
        raw = json.dumps(body).encode()
    req = _client.build_request(request.method, f"{UPSTREAM}/{path}", content=raw, headers=headers)
    resp = await _client.send(req, stream=True)
    row["status"] = resp.status_code
    if resp.status_code in (401, 403):
        row["auth_error"] = True

    async def gen():
        cut_after = 3 if action == "stream_cut" else None
        chunks = 0
        buf = b""
        try:
            async for chunk in resp.aiter_raw():
                buf += chunk
                chunks += 1
                yield chunk
                if cut_after is not None and chunks >= cut_after:
                    raise RuntimeError("injected stream cut")
        finally:
            await resp.aclose()
            row["latency_s"] = round(time.time() - row["t0"], 2)
            row["usage"] = _extract_usage(buf)

    return StreamingResponse(gen(), status_code=resp.status_code, media_type=resp.headers.get("content-type"))


def _extract_usage(buf: bytes) -> dict | None:
    text = buf.decode("utf-8", "replace")
    usage = None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("data:"):
            line = line[5:].strip()
        if '"usage"' not in line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if obj.get("usage"):
            usage = obj["usage"]
    if usage is None:
        try:
            usage = json.loads(text).get("usage")
        except ValueError:
            pass
    if not usage:
        return None
    details = usage.get("prompt_tokens_details") or {}
    return {
        "prompt": usage.get("prompt_tokens"),
        "completion": usage.get("completion_tokens"),
        "cached": details.get("cached_tokens"),
    }


SUBPLAN: dict = {}
FAKEOPTS: dict = {}


def _fake_args(tool: str, i: int, tag: str) -> dict:
    if tool == "write_file":
        return {"description": "fake write", "path": f"/mnt/user-data/workspace/{tag}_{i}.txt", "content": f"{tag} file {i}\n"}
    if tool == "read_file":
        return {"description": "fake read", "path": (FAKEOPTS.get("readpath") or f"/mnt/user-data/workspace/{tag}_0.txt").replace("{i}", str(i // 100))}
    if tool == "bash":
        return {"description": "fake bash", "command": f"sleep 2; echo {tag}-{i}"}
    if tool == "ls":
        return {"description": "fake ls", "path": "/mnt/user-data/workspace"}
    if tool == "web_search":
        return {"query": f"{tag} query {i}"}
    if tool == "batch_task":
        sub = SUBPLAN.get("steps", "ls")
        n = int(SUBPLAN.get("items", 3))
        args = {"title": f"{tag} batch", "subagent_type": "general-purpose",
                "items": [{"key": f"k{j}", "prompt": f"[[fake:steps={sub};delay={SUBPLAN.get('delay', 0)};final=item {j} done;tag=b{j}]] item {j}"} for j in range(n)]}
        if SUBPLAN.get("continuation"):
            args["continuation"] = "[[fake:steps=;final=CONT-DONE]] combine the batch results"
        return args
    if tool == "task":
        sub = SUBPLAN.get("steps", "ls")
        return {"description": f"sub {i}", "prompt": f"[[fake:steps={sub};delay={SUBPLAN.get('delay', 0)};final=sub {i} done;tag=s{i}]] subtask {i}", "subagent_type": "general-purpose"}
    return {}


def _fake_plan(body: dict) -> tuple[list[list[str]], dict, int]:
    """Plan from the LAST user message carrying a directive, plus its index."""
    msgs = body.get("messages") or []
    for idx in range(len(msgs) - 1, -1, -1):
        m = msgs[idx]
        if m.get("role") != "user":
            continue
        c = m.get("content")
        if isinstance(c, list):
            c = " ".join(p.get("text", "") for p in c if isinstance(p, dict))
        found = _DIRECTIVE.findall(c or "")
        if found:
            opts = dict(kv.split("=", 1) for kv in found[-1].split(";") if "=" in kv)
            steps = []
            for step in (opts.get("steps") or "").split("|"):
                calls = []
                for tok in filter(None, step.split(",")):
                    name, _, rep = tok.partition("*")
                    calls += [name.strip()] * int(rep or 1)
                if calls:
                    steps.append(calls)
            return steps, opts, idx
    return [], {}, 0


async def fake(request: Request) -> Response:
    body = await request.json()
    STATE["calls"]["fake"] += 1
    n = STATE["calls"]["fake"]
    row = {"upstream": "fake", "n": n, "t0": time.time(), **_summarize(body)}
    STATE["log"].append(row)
    action = _pick_rule("fake", n)
    row["fault"] = action
    early = await _apply_pre(action)
    if early is not None:
        row["status"] = early.status_code
        return early
    msgs = body.get("messages") or []
    steps, opts, last_user = _fake_plan(body)
    FAKEOPTS.clear()
    FAKEOPTS.update(opts)
    SUBPLAN.clear()
    if opts.get("substeps"):
        SUBPLAN.update(steps=opts["substeps"].replace("+", "|"), delay=opts.get("subdelay", 0), items=opts.get("items", 3), continuation=opts.get("cont"))
    if opts.get("delay"):
        await asyncio.sleep(float(opts["delay"]))
    done = sum(1 for m in msgs[last_user:] if m.get("role") == "assistant")
    tag = opts.get("tag", "f")
    tool_calls = []
    text = ""
    if not body.get("tools"):
        text = opts.get("aux", "Fake auxiliary answer.")
    elif done < len(steps):
        for i, name in enumerate(steps[done]):
            tool_calls.append({"id": f"call_{uuid.uuid4().hex[:12]}", "type": "function", "function": {"name": name, "arguments": json.dumps(_fake_args(name, done * 100 + i, tag))}})
    else:
        text = opts.get("final", "FAKE-DONE")
        if opts.get("bigfinal"):
            text += " " + ("x" * int(opts["bigfinal"]))
    prompt_tokens = max(1, row["prompt_chars"] // 4)
    usage = {"prompt_tokens": prompt_tokens, "completion_tokens": 10, "total_tokens": prompt_tokens + 10}
    row["status"] = 200
    row["usage"] = {"prompt": prompt_tokens, "completion": 10, "cached": 0}
    row["emitted_tools"] = [tc["function"]["name"] for tc in tool_calls]
    cid = f"chatcmpl-{uuid.uuid4().hex[:10]}"
    msg: dict[str, Any] = {"role": "assistant", "content": text}
    if tool_calls:
        msg["tool_calls"] = tool_calls
    finish = "tool_calls" if tool_calls else "stop"
    if not body.get("stream"):
        return JSONResponse({"id": cid, "object": "chat.completion", "created": int(time.time()), "model": body.get("model"), "choices": [{"index": 0, "message": msg, "finish_reason": finish}], "usage": usage})

    async def gen():
        base = {"id": cid, "object": "chat.completion.chunk", "created": int(time.time()), "model": body.get("model")}
        yield f"data: {json.dumps({**base, 'choices': [{'index': 0, 'delta': {'role': 'assistant', 'content': ''}}]})}\n\n"
        if text:
            for k in range(0, len(text), 400):
                yield f"data: {json.dumps({**base, 'choices': [{'index': 0, 'delta': {'content': text[k:k + 400]}}]})}\n\n"
                if action == "stream_cut":
                    raise RuntimeError("injected stream cut")
        for i, tc in enumerate(tool_calls):
            d = {"tool_calls": [{"index": i, "id": tc["id"], "type": "function", "function": tc["function"]}]}
            yield f"data: {json.dumps({**base, 'choices': [{'index': 0, 'delta': d}]})}\n\n"
        yield f"data: {json.dumps({**base, 'choices': [{'index': 0, 'delta': {}, 'finish_reason': finish}]})}\n\n"
        yield f"data: {json.dumps({**base, 'choices': [], 'usage': usage})}\n\n"
        yield "data: [DONE]\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream")


async def admin_rules(request: Request) -> Response:
    if request.method == "POST":
        data = await request.json()
        STATE["rules"] = data.get("rules", [])
        if data.get("reset_counts"):
            STATE["calls"] = {"real": 0, "fake": 0}
    return JSONResponse({"rules": STATE["rules"], "calls": STATE["calls"]})


async def admin_log(request: Request) -> Response:
    since = int(request.query_params.get("since", 0))
    return JSONResponse(STATE["log"][since:])


async def admin_clear(request: Request) -> Response:
    STATE["log"].clear()
    return JSONResponse({"ok": True})


app = Starlette(
    routes=[
        Route("/real/{path:path}", real, methods=["POST", "GET"]),
        Route("/fake/chat/completions", fake, methods=["POST"]),
        Route("/admin/rules", admin_rules, methods=["GET", "POST"]),
        Route("/admin/log", admin_log, methods=["GET"]),
        Route("/admin/clear", admin_clear, methods=["POST"]),
    ]
)

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8199)
    uvicorn.run(app, host="127.0.0.1", port=ap.parse_args().port, log_level="warning")
