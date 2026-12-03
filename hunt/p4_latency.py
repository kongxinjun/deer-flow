"""P4: /query/data latency while LightRAG ingests, vs DeerFlow's 30 s default timeout.

    backend/.venv/bin/python hunt/p4_latency.py --lightrag /path/to/LightRAG --corpus /tmp/lrseam/corpus,/tmp/lrseam/corpus2 \
        [--max-async 2,4,8] [--concurrency 1,2,4,8] [--fake-port 18901] [--out /tmp/lrseam/p4.json]

For each MAX_ASYNC value: a fresh ``lightrag-server`` (fake LLM, fake
embedding) is started, the fake LLM gets per-kind latencies (``--delays``),
an idle baseline is measured, then the whole corpus is submitted and, while
the pipeline is busy, ``c`` DeerFlow clients (the real ``LightRAGClient``,
timeout raised to 600 s so the true latency is visible) issue unique queries
for ``--window`` seconds per concurrency level. Every query text is unique, so
the keyword cache never hides the LLM call. The script records latency
percentiles, how many exceeded 30 s, and the fake LLM's keyword-call queueing
(time between the HTTP request reaching LightRAG and the keyword call
reaching the LLM is not visible, so the LLM-side start time is reported).
"""

from __future__ import annotations

import argparse
import asyncio
import itertools
import json
import statistics
import subprocess
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
import seam  # noqa: E402,F401  (puts the harness package on sys.path)
from deerflow.community.lightrag.client import LightRAGClient  # noqa: E402

HERE = Path(__file__).resolve().parent


def pct(values: list[float], p: float) -> float | None:
    if not values:
        return None
    values = sorted(values)
    k = min(len(values) - 1, max(0, round(p / 100 * (len(values) - 1))))
    return round(values[k], 2)


async def load_phase(base: str, questions: list[str], concurrency: int, window: float, mode: str, counter) -> list[dict]:
    client = LightRAGClient(base_url=base, api_key=None, timeout=600)
    results: list[dict] = []
    stop_at = time.monotonic() + window

    async def worker(wid: int) -> None:
        while time.monotonic() < stop_at:
            q = f"{questions[next(counter) % len(questions)]} (ref {next(counter)})"
            start = time.monotonic()
            try:
                await client.query_data(q, mode=mode, top_k=60)
                ok = True
            except Exception as exc:  # noqa: BLE001
                ok = f"{type(exc).__name__}: {exc}"[:200]
            results.append({"c": concurrency, "latency": time.monotonic() - start, "ok": ok})

    await asyncio.gather(*(worker(i) for i in range(concurrency)))
    return results


def summarize(rows: list[dict]) -> dict:
    lat = [r["latency"] for r in rows if r["ok"] is True]
    return {
        "n": len(rows),
        "errors": sum(1 for r in rows if r["ok"] is not True),
        "p50": pct(lat, 50),
        "p95": pct(lat, 95),
        "p99": pct(lat, 99),
        "max": round(max(lat), 2) if lat else None,
        "over_30s": sum(1 for x in lat if x > 30),
        "over_30s_pct": round(100 * sum(1 for x in lat if x > 30) / len(lat), 1) if lat else None,
    }


def lr_python(lightrag: str) -> str:
    return str(Path(lightrag) / ".venv/bin/python")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--lightrag", required=True)
    ap.add_argument("--corpus", required=True, help="comma-separated corpus dirs (docs/ + questions.json)")
    ap.add_argument("--max-async", default="2,4,8")
    ap.add_argument("--concurrency", default="1,2,4,8")
    ap.add_argument("--window", type=float, default=90)
    ap.add_argument("--mode", default="mix")
    ap.add_argument("--port", type=int, default=19631)
    ap.add_argument("--fake-port", type=int, default=18901)
    ap.add_argument("--delays", default='{"extract": 8, "glean": 8, "summary": 2, "keywords": 1.0, "embed": 0.05}')
    ap.add_argument("--server-env", action="append", default=[], help="extra KEY=VALUE for lightrag-server")
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args()
    corpora = [Path(p) for p in args.corpus.split(",")]
    questions = [q["question"] for c in corpora for q in json.loads((c / "questions.json").read_text())]
    docs = [f for c in corpora for f in sorted((c / "docs").iterdir())]
    fake = f"http://127.0.0.1:{args.fake_port}"
    report: dict = {"delays": json.loads(args.delays), "window": args.window, "mode": args.mode, "runs": {}}
    counter = itertools.count()
    for m in [int(x) for x in args.max_async.split(",")]:
        name = f"p4_m{m}"
        base = f"http://127.0.0.1:{args.port}"
        subprocess.run(["rm", "-rf", f"/tmp/lrseam/{name}"], check=True)
        subprocess.run([lr_python(args.lightrag), str(HERE / "lrserver.py"), "start", "--name", name, "--port", str(args.port), "--fake-port", str(args.fake_port), "--lightrag", args.lightrag, "--max-async", str(m)] + [x for kv in args.server_env for x in ("--env", kv)], check=True)
        run: dict = {}
        try:
            httpx.post(f"{fake}/admin/config", json={"delay": json.loads(args.delays), "fail": {}})
            # Seed a small graph first so queries have something to find while idle.
            seed = docs[:6]
            httpx.post(f"{base}/documents/texts", json={"texts": [f.read_text() for f in seed], "file_sources": [f.name for f in seed]}, timeout=60)
            from lrapi import LR

            lr = LR(base)
            lr.wait_idle(timeout=1800)
            httpx.post(f"{fake}/admin/reset")
            idle = asyncio.run(load_phase(base, questions, 1, min(30, args.window), args.mode, counter))
            run["idle_c1"] = summarize(idle)
            rest = docs[6:]
            for i in range(0, len(rest), 25):
                part = rest[i : i + 25]
                httpx.post(f"{base}/documents/texts", json={"texts": [f.read_text() for f in part], "file_sources": [f.name for f in part]}, timeout=120)
            time.sleep(5)
            for c in [int(x) for x in args.concurrency.split(",")]:
                httpx.post(f"{fake}/admin/reset")
                busy_before = lr.pipeline().get("busy")
                rows = asyncio.run(load_phase(base, questions, c, args.window, args.mode, counter))
                stats = httpx.get(f"{fake}/admin/stats").json()
                kw = [x for x in stats["calls"] if x["kind"] == "keywords"]
                run[f"ingesting_c{c}"] = {
                    **summarize(rows),
                    "pipeline_busy": busy_before and lr.pipeline().get("busy"),
                    "llm_calls_in_window": stats["counts"],
                    "keyword_calls": len(kw),
                    "max_llm_inflight": stats["max_inflight"],
                }
                print(json.dumps({"max_async": m, "c": c, **run[f"ingesting_c{c}"]}), flush=True)
            run["status_after"] = lr.status_counts()
        finally:
            subprocess.run([lr_python(args.lightrag), str(HERE / "lrserver.py"), "stop", "--name", name])
            httpx.post(f"{fake}/admin/config", json={"delay": {}, "fail": {}})
        report["runs"][m] = run
    if args.out:
        args.out.write_text(json.dumps(report, indent=1))
    print(json.dumps(report, indent=1))


if __name__ == "__main__":
    main()
