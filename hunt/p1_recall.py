"""P1: does the needle chunk LightRAG retrieves reach the text DeerFlow gives the model?

    backend/.venv/bin/python hunt/p1_recall.py --base http://127.0.0.1:19622 --corpus /tmp/lrseam/corpus \
        [--modes naive,local,global,hybrid,mix] [--out /tmp/lrseam/p1.json]

For every question and mode it records, from one raw ``/query/data`` call:
the rank of the first chunk that contains the answer token, the answer's
character offset inside that chunk, the chunk count and characters returned.
It then runs DeerFlow's own formatting (``normalize_retrieval_result`` +
``format_result``, the exact ``_search(with_sources=True)`` path) on the same
payload under several budget configurations and checks whether the answer
token is in the model-visible text. The default configuration is also run
through the live ``seam.chain`` once per query to prove the offline
re-formatting matches the real tool output.

Loss reasons for a retrieved-but-not-delivered needle:
  * ``cut``  - the chunk was emitted but the answer sits past ``max_chars_per_chunk``;
  * ``rank`` - the chunk was skipped because the total budget ran out first.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import seam  # noqa: E402
from deerflow.knowledge import format_result  # noqa: E402
from deerflow.knowledge.contract import KnowledgeSource, RetrievalHit, RetrievalResult  # noqa: E402

STOP = set("a an the of for to in on at by is are was what which who how and or with from as that this it its".split())

CONFIGS = {
    "default_800x8000": {"max_chars_per_chunk": 800, "max_total_chars": 8000},
    "per_chunk_2000x8000": {"max_chars_per_chunk": 2000, "max_total_chars": 8000},
    "per_chunk_4000x8000": {"max_chars_per_chunk": 4000, "max_total_chars": 8000},
    "uncut_x8000": {"max_chars_per_chunk": 100_000, "max_total_chars": 8000},
    "default_800x16000": {"max_chars_per_chunk": 800, "max_total_chars": 16000},
    "window_800x8000": {"max_chars_per_chunk": 800, "max_total_chars": 8000, "window": True},
}


def query_window(content: str, query: str, size: int) -> str:
    """Prototype: the ``size``-char window with the most query-term hits (lexical)."""
    if len(content) <= size:
        return content
    terms = {w for w in re.findall(r"\w+", query.lower()) if w not in STOP and len(w) > 2}
    low = content.lower()
    positions = sorted(m.start() for t in terms for m in re.finditer(r"\b" + re.escape(t) + r"\b", low))
    if not positions:
        return content[:size]
    best_start, best = 0, -1
    for p in positions:
        start = max(0, min(p - size // 4, len(content) - size))
        score = sum(1 for q in positions if start <= q < start + size)
        if score > best:
            best, best_start = score, start
    # Snap to a sentence/whitespace boundary so the excerpt does not open mid-word.
    snap = content.rfind(". ", max(0, best_start - 120), best_start + 1)
    if snap != -1:
        best_start = snap + 2
    return content[best_start : best_start + size]


def deerflow_text(data: dict, query: str, cfg: dict) -> str:
    normalized = seam.normalize_retrieval_result(data)
    if cfg.get("window"):
        hits = []
        for hit in normalized.hits:
            content = query_window(hit.content, query, cfg["max_chars_per_chunk"])
            source = None
            if hit.source is not None:
                source = KnowledgeSource(provider="lightrag", title=hit.source.title, excerpt=content)
            hits.append(RetrievalHit(content=content, source=source))
        normalized = RetrievalResult(hits=hits)
    text, _ = format_result(normalized, max_chars_per_chunk=cfg["max_chars_per_chunk"], max_total_chars=cfg["max_total_chars"])
    return text


async def run(args) -> dict:
    questions = json.loads((args.corpus / "questions.json").read_text())
    if args.limit:
        questions = questions[: args.limit]
    rows = []
    for q in questions:
        for mode in args.modes:
            row = {"q": q["id"], "mode": mode}
            try:
                data = await seam.raw(q["question"], args.base, mode=mode, top_k=args.top_k, chunk_top_k=args.chunk_top_k)
            except Exception as exc:
                row["error"] = f"{type(exc).__name__}: {exc}"
                rows.append(row)
                continue
            chunks = data.get("chunks") or []
            row["n_chunks"] = len(chunks)
            row["raw_chars"] = sum(len(c.get("content") or "") for c in chunks)
            rank = next((i for i, c in enumerate(chunks) if q["answer"] in (c.get("content") or "")), None)
            row["rank"] = rank
            if rank is not None:
                row["offset"] = chunks[rank]["content"].strip().index(q["answer"])
                row["chunk_len"] = len(chunks[rank]["content"])
            row["delivered"] = {}
            for name, cfg in CONFIGS.items():
                text = deerflow_text(data, q["question"], cfg)
                row["delivered"][name] = q["answer"] in text
                if name == "default_800x8000":
                    row["delivered_chars"] = len(text)
                    row["entries"] = len(re.findall(r"^\[\d+\] ", text, re.M))
            if args.live_check:
                live = await seam.chain(q["question"], args.base, mode=mode, top_k=args.top_k, chunk_top_k=args.chunk_top_k)
                row["live_default"] = q["answer"] in live["text"]
                row["live_legacy"] = q["answer"] in live["legacy"]
            rows.append(row)
    return {"rows": rows, "summary": summarize(rows)}


def summarize(rows: list[dict]) -> dict:
    out = {}
    for mode in sorted({r["mode"] for r in rows}):
        rs = [r for r in rows if r["mode"] == mode and "error" not in r]
        retrieved = [r for r in rs if r["rank"] is not None]
        s = {
            "queries": len(rs),
            "errors": sum(1 for r in rows if r["mode"] == mode and "error" in r),
            "retrieved": len(retrieved),
            "rank_median": statistics.median([r["rank"] for r in retrieved]) if retrieved else None,
            "rank_le_7": sum(1 for r in retrieved if r["rank"] <= 7),
            "offset_gt_800": sum(1 for r in retrieved if r["offset"] > 780),
            "avg_raw_chars": round(statistics.mean([r["raw_chars"] for r in rs])) if rs else 0,
            "avg_delivered_chars": round(statistics.mean([r["delivered_chars"] for r in rs])) if rs else 0,
            "avg_chunks": round(statistics.mean([r["n_chunks"] for r in rs]), 1) if rs else 0,
            "avg_entries": round(statistics.mean([r["entries"] for r in rs]), 1) if rs else 0,
        }
        for name in CONFIGS:
            s[f"delivered:{name}"] = sum(1 for r in rs if r["delivered"][name])
        default_lost = [r for r in retrieved if not r["delivered"]["default_800x8000"]]
        s["lost_default"] = len(default_lost)
        s["lost_reason_cut"] = sum(1 for r in default_lost if r["rank"] < r["entries"])
        s["lost_reason_rank"] = sum(1 for r in default_lost if r["rank"] >= r["entries"])
        if any("live_default" in r for r in rs):
            s["live_matches_offline"] = all(r["live_default"] == r["delivered"]["default_800x8000"] for r in rs if "live_default" in r)
            s["delivered:legacy_text_path"] = sum(1 for r in rs if r.get("live_legacy"))
        out[mode] = s
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True)
    ap.add_argument("--corpus", type=Path, required=True)
    ap.add_argument("--modes", default="naive,local,global,hybrid,mix")
    ap.add_argument("--top-k", type=int, default=60)
    ap.add_argument("--chunk-top-k", type=int, default=None)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--live-check", action="store_true")
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args()
    args.modes = args.modes.split(",")
    result = asyncio.run(run(args))
    if args.out:
        args.out.write_text(json.dumps(result, indent=1))
    print(json.dumps(result["summary"], indent=1))


if __name__ == "__main__":
    main()
