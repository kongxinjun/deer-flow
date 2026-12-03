"""Phase 2a: P1 on a graph built by a real LLM, for several servers and formatters.

    <c1-worktree>/backend/.venv/bin/python hunt/phase2/p2a_recall.py --worktree <c1-worktree> \
        --server cs1200=http://127.0.0.1:19631 --server cs600=http://127.0.0.1:19632 \
        --facts /tmp/lrseam2/corpus/facts.json --sample 120 --out /tmp/lrseam2/p2a.json

For every server, sampled question and mode it makes one raw ``/query/data``
call with DeerFlow's defaults (``top_k=60``, ``chunk_top_k`` unset) and records
whether a returned chunk holds the answer token (recall), its rank, the token's
character offset inside the chunk, and whether the token reaches the text the
tool hands the model (delivery) under two formatters run on the same payload:

* ``default``: ``normalize_retrieval_result(data)`` + ``format_result`` with
  800 characters per chunk and 8000 in total, i.e. ``main``;
* ``c1``: the same with ``query=`` and ``excerpt_chars=800`` (the prototype on
  the ``--worktree`` branch).

The worktree must be the C1 branch. Without ``query`` its formatter takes
``main``'s code path unchanged (the prototype only adds the keyword branch).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import re
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from gen_corpus import token_re  # noqa: E402


async def one(client_cls, base: str, q: dict, mode: str, sem: asyncio.Semaphore, fmt) -> dict:
    row = {"q": q["id"], "lang": q["lang"], "mode": mode}
    async with sem:
        client = client_cls(base_url=base, api_key=None, timeout=900)
        start = time.perf_counter()
        try:
            data = await client.query_data(q["question"], mode=mode, top_k=60, chunk_top_k=None)
        except Exception as exc:
            row["error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
            return row
        row["seconds"] = round(time.perf_counter() - start, 2)
    pat = token_re(q["core"])
    chunks = data.get("chunks") or []
    row["n_chunks"] = len(chunks)
    row["raw_chars"] = sum(len(c.get("content") or "") for c in chunks)
    rank = next((i for i, c in enumerate(chunks) if pat.search(c.get("content") or "")), None)
    row["rank"] = rank
    if rank is not None:
        content = chunks[rank]["content"].strip()
        row["offset"] = pat.search(content).start()
        row["chunk_len"] = len(content)
        row["right_file"] = chunks[rank].get("file_path") == q["file"]
    for name, text in fmt(data, q["question"]).items():
        row[f"delivered_{name}"] = bool(pat.search(text))
        row[f"chars_{name}"] = len(text)
    row["entries"] = len(re.findall(r"^\[\d+\] ", fmt(data, q["question"])["default"], re.M))
    return row


def summarize(rows: list[dict]) -> dict:
    out = {}
    for server in sorted({r["server"] for r in rows}):
        for lang in ("all", "en", "zh"):
            for mode in ("naive", "local", "global", "hybrid", "mix"):
                rs = [r for r in rows if r["server"] == server and r["mode"] == mode and (lang == "all" or r["lang"] == lang)]
                ok = [r for r in rs if "error" not in r]
                if not rs:
                    continue
                got = [r for r in ok if r["rank"] is not None]
                s = {
                    "n": len(rs),
                    "errors": len(rs) - len(ok),
                    "over_30s": sum(1 for r in ok if r["seconds"] > 30),
                    "recall": len(got),
                    "rank_median": statistics.median([r["rank"] for r in got]) if got else None,
                    "offset_median": statistics.median([r["offset"] for r in got]) if got else None,
                    "offset_gt_780": sum(1 for r in got if r["offset"] > 780),
                    "avg_chunks": round(statistics.mean([r["n_chunks"] for r in ok]), 1) if ok else 0,
                    "avg_raw_chars": round(statistics.mean([r["raw_chars"] for r in ok])) if ok else 0,
                    "avg_chars_default": round(statistics.mean([r["chars_default"] for r in ok])) if ok else 0,
                    "delivered_default": sum(1 for r in ok if r["delivered_default"]),
                    "delivered_c1": sum(1 for r in ok if r["delivered_c1"]),
                }
                out[f"{server}/{lang}/{mode}"] = s
    return out


async def run(args) -> dict:
    sys.path.insert(0, str(args.worktree / "backend/packages/harness"))
    from deerflow.community.lightrag.client import LightRAGClient
    from deerflow.community.lightrag.formatting import normalize_retrieval_result
    from deerflow.knowledge import format_result

    def fmt(data: dict, query: str) -> dict[str, str]:
        default, _ = format_result(normalize_retrieval_result(data), max_chars_per_chunk=800, max_total_chars=8000)
        c1, _ = format_result(normalize_retrieval_result(data, query=query, excerpt_chars=800), max_chars_per_chunk=800, max_total_chars=8000)
        return {"default": default, "c1": c1}

    facts = json.loads(args.facts.read_text())
    rng = random.Random(args.seed)
    sample = []
    for lang in ("en", "zh"):
        pool = [f for f in facts if f["lang"] == lang]
        sample += rng.sample(pool, min(args.sample // 2, len(pool)))
    modes = args.modes.split(",")
    rows: list[dict] = []
    for server in args.server:
        name, base = server.split("=", 1)
        sem = asyncio.Semaphore(args.concurrency)
        tasks = [one(LightRAGClient, base, q, mode, sem, fmt) for q in sample for mode in modes]
        start = time.time()
        for row in await asyncio.gather(*tasks):
            row["server"] = name
            rows.append(row)
        print(json.dumps({"server": name, "queries": len(tasks), "seconds": round(time.time() - start)}), flush=True)
    return {"sample": [q["id"] for q in sample], "rows": rows, "summary": summarize(rows)}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--worktree", type=Path, required=True)
    ap.add_argument("--server", action="append", required=True, help="name=base_url")
    ap.add_argument("--facts", type=Path, required=True)
    ap.add_argument("--sample", type=int, default=120)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--modes", default="naive,local,global,hybrid,mix")
    ap.add_argument("--concurrency", type=int, default=6)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    result = asyncio.run(run(args))
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=1))
    for key, s in result["summary"].items():
        if "/all/" in key:
            print(key, json.dumps(s))


if __name__ == "__main__":
    main()
