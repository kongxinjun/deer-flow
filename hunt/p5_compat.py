"""P5: does every LightRAG release DeerFlow claims (v1.4.9+) give DeerFlow the fields it reads?

    backend/.venv/bin/python hunt/p5_compat.py --lightrag /path/to/LightRAG \
        --versions 1.4.9=/tmp/lrseam/venv-1.4.9/bin/lightrag-server,...,main= \
        --corpus /tmp/lrseam/corpus [--fake-port 18903] [--out /tmp/lrseam/p5.json]

Each version gets a fresh file-storage server (fake LLM + fake embedding), the
same small corpus (three needle handbooks with their notes plus documents with
non-ASCII and bracketed names) and the same query cases. For every response it
records the envelope (HTTP code, ``status``, ``message``, ``metadata`` keys),
the chunk/reference field shapes DeerFlow consumes
(``chunks[].content/file_path/chunk_id/reference_id``,
``references[].reference_id/file_path``), whether ``chunk_top_k`` is honoured,
and what DeerFlow's tool finally returns (error text or number of cited
sources). ``main=`` means the checkout given by ``--lightrag``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
import seam  # noqa: E402

HERE = Path(__file__).resolve().parent


def shape(value) -> str:
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, (int, float)):
        return "num"
    if isinstance(value, str):
        return "str" if value else "str(empty)"
    if value is None:
        return "null"
    return type(value).__name__


def describe(body: dict) -> dict:
    data = body.get("data") if isinstance(body.get("data"), dict) else None
    out = {"status": body.get("status"), "message": body.get("message"), "top_keys": sorted(body), "metadata_keys": sorted((body.get("metadata") or {}).keys()) if isinstance(body.get("metadata"), dict) else None}
    if isinstance(body.get("metadata"), dict):
        out["failure_reason"] = body["metadata"].get("failure_reason")
    if data is None:
        out["data"] = shape(body.get("data"))
        return out
    chunks = data.get("chunks") or []
    refs = data.get("references") or []
    out["data_keys"] = sorted(data)
    out["n_chunks"] = len(chunks)
    out["chunk_field_shapes"] = sorted({f"{k}:{shape(v)}" for c in chunks for k, v in c.items()})
    out["ref_field_shapes"] = sorted({f"{k}:{shape(v)}" for r in refs for k, v in r.items()})
    ref_ids = {r.get("reference_id") for r in refs}
    out["chunk_ref_ids_join"] = all((c.get("reference_id") in ref_ids) or not c.get("reference_id") for c in chunks)
    out["chunks_without_file_path"] = sum(1 for c in chunks if not c.get("file_path"))
    out["dup_chunk_ids"] = len(chunks) - len({c.get("chunk_id") for c in chunks})
    return out


def cases(corpus: Path) -> list[dict]:
    qs = json.loads((corpus / "questions.json").read_text())[:3]
    out = []
    for q in qs:
        for mode in ("naive", "local", "global", "hybrid", "mix"):
            out.append({"name": f"q{q['id']}-{mode}", "query": q["question"], "mode": mode, "answer": q["answer"]})
    out.append({"name": "chunk_top_k=3-mix", "query": qs[0]["question"], "mode": "mix", "chunk_top_k": 3})
    out.append({"name": "chunk_top_k=3-naive", "query": qs[0]["question"], "mode": "naive", "chunk_top_k": 3})
    out.append({"name": "no-match-local", "query": "zzqx vvkp wwrt", "mode": "local"})
    out.append({"name": "no-match-naive", "query": "zzqx vvkp wwrt", "mode": "naive"})
    out.append({"name": "short-query", "query": "ab", "mode": "mix"})
    out.append({"name": "unicode-names", "query": "Saffron Lattice audit note ticket", "mode": "naive"})
    return out


async def run_version(name: str, exe: str, args, docs: list[Path], extra: list[tuple[str, str]]) -> dict:
    port = args.port
    tag = f"p5_{name.replace('.', '_')}"
    subprocess.run(["rm", "-rf", f"/tmp/lrseam/{tag}"], check=True)
    cmd = [str(Path(args.lightrag) / ".venv/bin/python"), str(HERE / "lrserver.py"), "start", "--name", tag, "--port", str(port), "--fake-port", str(args.fake_port), "--lightrag", args.lightrag]
    if exe:
        cmd += ["--exe", exe]
    subprocess.run(cmd, check=True)
    base = f"http://127.0.0.1:{port}"
    result: dict = {"cases": {}}
    try:
        async with httpx.AsyncClient(base_url=base, timeout=300) as http:
            r = await http.get("/health")
            health = r.json()
            result["core_version"] = health.get("core_version")
            result["api_version"] = health.get("api_version")
            r = await http.post("/documents/texts", json={"texts": [d.read_text() for d in docs], "file_sources": [d.name for d in docs]})
            result["insert_texts"] = r.status_code
            for fname, text in extra:
                r = await http.post("/documents/text", json={"text": text, "file_source": fname})
                result.setdefault("insert_extra", {})[fname] = r.status_code
            start = time.time()
            while time.time() - start < 600:
                p = (await http.get("/documents/pipeline_status")).json()
                if not p.get("busy"):
                    break
                await asyncio.sleep(1)
            await asyncio.sleep(2)
            for case in cases(Path(args.corpus)):
                body = {"query": case["query"], "mode": case["mode"], "top_k": 60}
                if "chunk_top_k" in case:
                    body["chunk_top_k"] = case["chunk_top_k"]
                r = await http.post("/query/data", json=body)
                try:
                    payload = r.json()
                except ValueError:
                    payload = {"_non_json": r.text[:200]}
                info = {"http": r.status_code, **(describe(payload) if isinstance(payload, dict) else {"payload": shape(payload)})}
                if "answer" in case and isinstance(payload.get("data"), dict):
                    info["needle_retrieved"] = any(case["answer"] in (c.get("content") or "") for c in payload["data"].get("chunks") or [])
                chain = await seam.chain(case["query"], base, mode=case["mode"], chunk_top_k=case.get("chunk_top_k"))
                info["deerflow"] = chain["error"] or f"ok: {len(chain['sources'])} sources, {len(chain['text'])} chars"
                if case["name"] == "unicode-names":
                    info["titles"] = sorted({s.title for s in chain["sources"]})
                result["cases"][case["name"]] = info
    finally:
        subprocess.run([str(Path(args.lightrag) / ".venv/bin/python"), str(HERE / "lrserver.py"), "stop", "--name", tag])
    return result


def diff(report: dict) -> dict:
    """Per case, the fields whose value differs between versions."""
    versions = list(report)
    out: dict = {}
    for case in report[versions[0]]["cases"]:
        fields = set()
        for v in versions:
            fields |= set(report[v]["cases"].get(case, {}))
        for f in sorted(fields):
            vals = {v: json.dumps(report[v]["cases"].get(case, {}).get(f), sort_keys=True, ensure_ascii=False) for v in versions}
            if len(set(vals.values())) > 1:
                out.setdefault(case, {})[f] = {v: json.loads(x) for v, x in vals.items()}
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--lightrag", required=True)
    ap.add_argument("--versions", required=True)
    ap.add_argument("--corpus", required=True)
    ap.add_argument("--port", type=int, default=19651)
    ap.add_argument("--fake-port", type=int, default=18903)
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args()
    corpus = Path(args.corpus)
    qs = json.loads((corpus / "questions.json").read_text())[:3]
    docs = []
    for q in qs:
        stem = q["doc"].removesuffix("-handbook.md")
        docs += sorted((corpus / "docs").glob(f"{stem}-*.md"))
    extra = [(n, f"Hostile name sample {i}. The Saffron Lattice audit note {i} records ticket hn-{i}-0001 for the Saffron Lattice.") for i, n in enumerate(["école.md", "a]b.md", "report (final).md", "数据手册.pdf"])]
    report = {}
    for item in args.versions.split(","):
        name, exe = item.split("=", 1)
        report[name] = asyncio.run(run_version(name, exe, args, docs, extra))
        print(json.dumps({"version": name, "core": report[name].get("core_version"), "api": report[name].get("api_version")}), flush=True)
    result = {"report": report, "diff": diff(report)}
    if args.out:
        args.out.write_text(json.dumps(result, indent=1, ensure_ascii=False))
    print(json.dumps(result["diff"], indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
