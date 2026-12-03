"""Run the real DeerFlow lead agent on a question set and record what it did.

    <worktree>/backend/.venv/bin/python hunt/phase2/agent_run.py --worktree <worktree> \
        --config /tmp/lrseam2/agent/config-kb.yaml --questions q.json --label c1-before --repeat 1 \
        --out /tmp/lrseam2/runs [--workers 3]

The worktree decides the DeerFlow code under test (``main`` for "before", a
fix branch for "after"); the script imports ``deerflow`` from that worktree's
``backend/packages/harness``. Secrets (the model key and the Langfuse keys) are
read from the owner's DeerFlow ``.env`` at run time into this process's
environment only; nothing is written. Every run is one thread and one Langfuse
trace tagged ``hunt``, ``lightrag-seam`` and the label.

Per run it saves: the tool calls with their arguments, each tool result (and
whether it starts with ``Error:``), the final answer, token usage and time.
"""

from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import os
import sys
import time
import uuid
from pathlib import Path

DF_ENV = Path("/Users/zwx/LearnSpace/deer-flow/.env")
NEEDED = ("VOLCENGINE_API_KEY", "LANGFUSE_TRACING", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_BASE_URL")

PROMPT = {
    "en": "{q} Please answer from the knowledge base and cite your source.",
    "zh": "{q}请根据知识库回答，并注明出处。",
}


def load_env() -> None:
    for line in DF_ENV.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            if k.strip() in NEEDED:
                os.environ[k.strip()] = v.strip().strip('"').strip("'")
    os.environ["LANGFUSE_TRACING"] = "true"


def patch_tags(label: str) -> None:
    from deerflow.tracing import metadata as md

    original = md.build_langfuse_trace_metadata

    def with_tags(**kwargs):
        meta = original(**kwargs)
        if meta:
            meta["langfuse_tags"] = [*meta.get("langfuse_tags", []), "hunt", "lightrag-seam", label]
        return meta

    md.build_langfuse_trace_metadata = with_tags


def as_dict(msg) -> dict:
    if isinstance(msg, dict):
        return msg
    if hasattr(msg, "model_dump"):
        return msg.model_dump()
    return {"type": type(msg).__name__, "content": str(msg)}


def text_of(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(p.get("text", "") if isinstance(p, dict) else str(p) for p in content)
    return str(content)


def run_one(client, q: dict, label: str, repeat: int) -> dict:
    thread_id = str(uuid.uuid4())
    prompt = PROMPT[q["lang"]].format(q=q["question"])
    start = time.time()
    last_values = None
    error = None
    try:
        for event in client.stream(prompt, thread_id=thread_id):
            if event.type == "values":
                last_values = event.data
    except Exception as exc:  # recorded, the batch keeps going
        error = f"{type(exc).__name__}: {exc}"
    elapsed = time.time() - start
    messages = [as_dict(m) for m in (last_values or {}).get("messages", [])]
    calls, results, answer, usage = [], [], "", {"input": 0, "output": 0}
    for m in messages:
        kind = m.get("type")
        if kind == "ai":
            for tc in m.get("tool_calls") or []:
                calls.append({"name": tc.get("name"), "args": tc.get("args")})
            um = m.get("usage_metadata") or {}
            usage["input"] += um.get("input_tokens", 0) or 0
            usage["output"] += um.get("output_tokens", 0) or 0
            if not m.get("tool_calls"):
                answer = text_of(m.get("content"))
        elif kind == "tool":
            content = text_of(m.get("content"))
            results.append({"name": m.get("name"), "error": content.lstrip().startswith("Error:"), "chars": len(content), "content": content[:12000]})
    return {
        "label": label,
        "repeat": repeat,
        "qid": q["id"],
        "lang": q["lang"],
        "question": q["question"],
        "thread_id": thread_id,
        "elapsed": round(elapsed, 1),
        "error": error,
        "tool_calls": calls,
        "tool_results": results,
        "answer": answer,
        "usage": usage,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--worktree", type=Path, required=True)
    ap.add_argument("--config", type=Path, required=True)
    ap.add_argument("--questions", type=Path, required=True)
    ap.add_argument("--label", required=True)
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--model", default="deepseek-v4-1-flash-economy")
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--load-plugins", action="store_true", help="load config.yaml plugins the way the Gateway does at startup")
    args = ap.parse_args()

    sys.path.insert(0, str(args.worktree / "backend/packages/harness"))
    load_env()
    os.environ["DEER_FLOW_CONFIG_PATH"] = str(args.config)
    os.environ.setdefault("DEER_FLOW_HOME", "/tmp/lrseam2/dfhome")
    patch_tags(args.label)
    from deerflow.client import DeerFlowClient

    if args.load_plugins:
        # The embedded client does not load extensions; the Gateway does it in create_app().
        from deerflow.config import get_app_config
        from deerflow.extensions import set_loaded_extensions
        from deerflow.extensions.loader import load_extensions

        loaded, diagnostics = load_extensions(get_app_config().plugins)
        set_loaded_extensions(loaded)
        print(json.dumps({"plugins": [str(d) for d in diagnostics]}), flush=True)

    questions = json.loads(args.questions.read_text())
    if args.limit:
        questions = questions[: args.limit]
    out = args.out / f"{args.label}-r{args.repeat}.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)
    done = set()
    if out.exists():
        done = {json.loads(line)["qid"] for line in out.read_text().splitlines() if line.strip()}
    todo = [q for q in questions if q["id"] not in done]

    import threading

    local = threading.local()

    def worker(q):
        if not hasattr(local, "client"):
            local.client = DeerFlowClient(config_path=str(args.config), model_name=args.model)
        return run_one(local.client, q, args.label, args.repeat)

    with cf.ThreadPoolExecutor(args.workers) as pool, out.open("a") as fh:
        for row in pool.map(worker, todo):
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            fh.flush()
            print(json.dumps({k: row[k] for k in ("qid", "elapsed", "error")} | {"calls": [c["name"] for c in row["tool_calls"]], "answer": row["answer"][:120]}, ensure_ascii=False), flush=True)
    try:
        from langfuse import get_client

        get_client().flush()
    except Exception as exc:
        print(f"langfuse flush failed: {type(exc).__name__}", file=sys.stderr)


if __name__ == "__main__":
    main()
