"""Deterministic OpenAI-compatible chat + embedding service for LightRAG.

Run with the LightRAG venv (it has fastapi + uvicorn):

    python hunt/fake_openai.py --port 18900 --vocab /tmp/lrseam/corpus/vocab.json

LightRAG talks to it through ``LLM_BINDING=openai`` and (optionally)
``EMBEDDING_BINDING=openai``. The chat side answers every prompt kind LightRAG
sends, as a pure function of the prompt, so runs are reproducible:

* entity extraction  -> one ``entity`` row per vocabulary name in the chunk and
  one ``relation`` row per adjacent pair of names inside a sentence;
* gleaning           -> ``<|COMPLETE|>``;
* keyword extraction -> JSON: low-level = vocabulary names in the query,
  high-level = the remaining content words of the query as one phrase;
* description summary-> sorted, de-duplicated join of the descriptions;
* anything else      -> a digest answer.

``fail_match`` (list of substrings) fails extraction/gleaning calls whose
prompt contains one of them; ``delay_match`` (substring -> seconds) delays
any call whose prompt contains the substring. Both are set the same way.

Latency and failures are configurable per prompt kind at runtime through
``POST /admin/config`` (``{"delay": {"extract": 2.0, "keywords": 0.2}, "fail": {"keywords": 0.5}}``)
and every call is recorded; ``GET /admin/stats`` returns counts and timings,
``POST /admin/reset`` clears them. Embeddings are character-trigram hashes
(``--dim``), so similar texts get a high cosine without any network.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import random
import re
import time
from collections import Counter

import numpy as np
import uvicorn
from fastapi import FastAPI, Request

TD = "<|#|>"
DONE = "<|COMPLETE|>"
SENTENCE_SPLIT = re.compile(r"(?<=[.!?。！？])\s*")
INPUT_RE = re.compile(r"---Input Text---\n```\n(.*?)\n```", re.S)
# v1.4.x puts the chunk in the system prompt: "Text:\n```\n<chunk>\n```".
LEGACY_INPUT_RE = re.compile(r"\nText:\n```\n(.*?)\n```", re.S)
QUERY_RE = re.compile(r"User Query:\s*(.*?)\n\n---Output---", re.S)
DESC_LIST_RE = re.compile(r"Description List:\n\n```\n(.*?)\n```", re.S)
STOP = set(
    "a an the of for to in on at by is are was were what which who whom whose how when where why does do did "
    "and or with from as that this these those be been it its into about please tell me find list give show "
    "can could would should there their they them our we you your i".split()
)

app = FastAPI()
STATE: dict = {
    "vocab": [],
    "dim": 256,
    "delay": {},
    "fail": {},
    "calls": [],
    "inflight": 0,
    "max_inflight": 0,
    "rng": random.Random(7),
    "fail_match": [],
    "delay_match": {},
}


def find_names(text: str) -> list[str]:
    hits = []
    for name in STATE["vocab"]:
        pat = (r"(?<![\w])" + re.escape(name) + r"(?![\w])") if name.isascii() else re.escape(name)
        for m in re.finditer(pat, text):
            hits.append((m.start(), m.end(), name))
    hits.sort(key=lambda h: (h[0], -(h[1] - h[0])))
    kept, last_end, seen = [], -1, []
    for s, e, n in hits:
        if s < last_end:
            continue
        kept.append(n)
        last_end = e
    for n in kept:
        if n not in seen:
            seen.append(n)
    return seen


def extraction_rows(chunk: str) -> list[str]:
    ents, rels = [], []
    for sent in SENTENCE_SPLIT.split(chunk):
        sent = sent.strip()
        if not sent:
            continue
        names = find_names(sent)
        for n in names:
            if n not in ents:
                ents.append(n)
        for a, b in zip(names, names[1:]):
            if a != b:
                rels.append((a, b, sent[:160]))
    digest = hashlib.md5(chunk.encode()).hexdigest()[:6]
    rows = [f"entity{TD}{n}{TD}concept{TD}{n} is discussed in passage {digest}." for n in ents]
    seen = set()
    for a, b, sent in rels:
        key = tuple(sorted((a, b)))
        if key in seen:
            continue
        seen.add(key)
        rows.append(f"relation{TD}{a}{TD}{b}{TD}related{TD}{a} relates to {b}: {sent}")
    return rows


def classify(messages: list[dict]) -> tuple[str, str]:
    system = "\n".join(m.get("content") or "" for m in messages if m.get("role") == "system" and isinstance(m.get("content"), str))
    users = [m.get("content") for m in messages if m.get("role") == "user"]
    prompt = users[-1] if users and isinstance(users[-1], str) else ""
    history = len(messages) > 2
    if history and "Based on the last extraction task" in prompt:
        return "glean", DONE
    m = INPUT_RE.search(prompt)
    if m and "Extract entities and relationships" in prompt:
        return "extract", "\n".join(extraction_rows(m.group(1)) + [DONE])
    legacy = LEGACY_INPUT_RE.findall(system)
    if legacy and "Extract entities and relationships" in prompt:
        return "extract", "\n".join(extraction_rows(legacy[-1]) + [DONE])
    if "high_level_keywords" in (prompt + system) and "User Query:" in prompt:
        q = QUERY_RE.search(prompt)
        query = q.group(1).strip() if q else prompt
        ll = find_names(query)
        rest = query
        for n in ll:
            rest = rest.replace(n, " ")
        words = [w for w in re.findall(r"[\w-]+", rest.lower()) if w not in STOP and len(w) > 2]
        hl = [" ".join(words)] if words else []
        return "keywords", json.dumps({"high_level_keywords": hl, "low_level_keywords": ll}, ensure_ascii=False)
    if "Description List:" in prompt:
        dl = DESC_LIST_RE.search(prompt)
        descs = []
        for line in (dl.group(1) if dl else "").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                descs.append(json.loads(line).get("description", line))
            except Exception:
                descs.append(line)
        return "summary", " | ".join(sorted(set(descs)))[:4000]
    return "answer", "ANSWER: " + ", ".join(sorted(find_names(system + "\n" + prompt)))


def embed(text: str, dim: int) -> np.ndarray:
    v = np.zeros(dim, dtype=np.float64)
    t = f"  {text.lower()}  "
    for i in range(len(t) - 2):
        h = int.from_bytes(hashlib.md5(t[i : i + 3].encode()).digest()[:4], "little")
        v[h % dim] += 1.0 if (h >> 31) & 1 else -1.0
    n = np.linalg.norm(v) or 1.0
    return (v / n).astype(np.float32)


async def _gate(kind: str, text: str = "") -> None:
    for marker, seconds in STATE["delay_match"].items():
        if marker in text:
            await asyncio.sleep(float(seconds))
    for marker in STATE["fail_match"]:
        if marker in text and kind in ("extract", "glean"):
            raise RuntimeError(f"injected failure for marker {marker}")
    STATE["inflight"] += 1
    STATE["max_inflight"] = max(STATE["max_inflight"], STATE["inflight"])
    try:
        delay = float(STATE["delay"].get(kind, STATE["delay"].get("*", 0.0)))
        if delay:
            await asyncio.sleep(delay)
        fail = float(STATE["fail"].get(kind, 0.0))
        if fail and STATE["rng"].random() < fail:
            raise RuntimeError(f"injected failure on {kind}")
    finally:
        STATE["inflight"] -= 1


@app.post("/v1/chat/completions")
async def chat(request: Request):
    body = await request.json()
    kind, answer = classify(body.get("messages") or [])
    start = time.time()
    text = "\n".join(m.get("content") for m in body.get("messages") or [] if isinstance(m.get("content"), str))
    try:
        await _gate(kind, text)
    except RuntimeError as exc:
        STATE["calls"].append({"kind": kind, "start": start, "end": time.time(), "ok": False})
        from fastapi.responses import JSONResponse

        return JSONResponse(status_code=500, content={"error": {"message": str(exc), "type": "server_error"}})
    STATE["calls"].append({"kind": kind, "start": start, "end": time.time(), "ok": True})
    if body.get("stream"):
        from fastapi.responses import StreamingResponse

        async def gen():
            chunk = {"id": "fake", "object": "chat.completion.chunk", "created": int(start), "model": body.get("model", "fake"), "choices": [{"index": 0, "delta": {"role": "assistant", "content": answer}, "finish_reason": None}]}
            yield f"data: {json.dumps(chunk)}\n\n"
            done = {**chunk, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}
            yield f"data: {json.dumps(done)}\n\n"
            yield "data: [DONE]\n\n"

        return StreamingResponse(gen(), media_type="text/event-stream")
    return {
        "id": "fake",
        "object": "chat.completion",
        "created": int(start),
        "model": body.get("model", "fake"),
        "choices": [{"index": 0, "message": {"role": "assistant", "content": answer}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    }


@app.post("/v1/embeddings")
async def embeddings(request: Request):
    body = await request.json()
    inputs = body.get("input")
    if isinstance(inputs, str):
        inputs = [inputs]
    dim = int(body.get("dimensions") or STATE["dim"])
    start = time.time()
    await _gate("embed")
    STATE["calls"].append({"kind": "embed", "start": start, "end": time.time(), "ok": True, "n": len(inputs)})
    data = []
    for i, text in enumerate(inputs):
        vec = embed(str(text), dim)
        value = base64.b64encode(vec.tobytes()).decode() if body.get("encoding_format") == "base64" else vec.tolist()
        data.append({"object": "embedding", "index": i, "embedding": value})
    return {"object": "list", "data": data, "model": body.get("model", "fake"), "usage": {"prompt_tokens": 1, "total_tokens": 1}}


@app.post("/admin/config")
async def admin_config(request: Request):
    body = await request.json()
    for key in ("delay", "fail", "delay_match"):
        if key in body:
            STATE[key] = dict(body[key])
    if "fail_match" in body:
        STATE["fail_match"] = list(body["fail_match"])
    if "vocab" in body:
        STATE["vocab"] = list(body["vocab"])
    return {k: STATE[k] for k in ("delay", "fail", "fail_match", "delay_match")} | {"vocab": len(STATE["vocab"])}


@app.post("/admin/reset")
async def admin_reset():
    STATE["calls"] = []
    STATE["max_inflight"] = STATE["inflight"]
    return {"ok": True}


@app.get("/admin/stats")
async def admin_stats():
    counts = Counter(c["kind"] for c in STATE["calls"])
    return {"counts": dict(counts), "max_inflight": STATE["max_inflight"], "inflight": STATE["inflight"], "calls": STATE["calls"]}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=18900)
    ap.add_argument("--vocab", default=None)
    ap.add_argument("--dim", type=int, default=256)
    args = ap.parse_args()
    if args.vocab:
        with open(args.vocab, encoding="utf-8") as fh:
            STATE["vocab"] = json.load(fh)
    STATE["dim"] = args.dim
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
