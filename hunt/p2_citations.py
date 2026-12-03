"""P2: every citation DeerFlow emits names content LightRAG really held at query time.

    backend/.venv/bin/python hunt/p2_citations.py --base http://127.0.0.1:19641 --fake http://127.0.0.1:18902 \
        --vocab /tmp/lrseam/corpus/vocab.json [--cycles 20] [--workers 4] [--out /tmp/lrseam/p2.json]

A mutator walks three document names through versions: insert version k
(unique token per version), wait until processed, then delete it (optionally
with its LLM cache) and wait until it is gone, then insert version k+1 under
the same name. Between cycles it renames and merges graph entities through
the REST API, so local/global retrieval walks edited graph objects. Meanwhile
``--workers`` tasks run the DeerFlow chain (``seam.chain``) in rotating modes.

Each emitted source is checked against the mutator log:
  * misattributed - the excerpt's version token belongs to another file name;
  * stale         - its version was fully deleted before the query started;
  * premature     - its version was submitted after the query finished;
  * unknown       - the excerpt carries no known token (unexpected evidence).
Sources from the static background corpus carry no token and are ignored.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import re
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
import seam  # noqa: E402

TOKEN_RE = re.compile(r"\b(seam[a-z])-v(\d+)-(\d{4})\b")


def doc_text(entity: str, person: str, place: str, name_key: str, version: int, rng: random.Random) -> tuple[str, str]:
    token = f"seam{name_key}-v{version}-{rng.randint(1000, 9999)}"
    lines = [
        f"The {entity} near {place} keeps its current access phrase in this record.",
        f"{person} confirmed that the access phrase of the {entity} is {token}.",
        f"Operators at {place} rotate the access phrase of the {entity} after each audit.",
    ]
    return " ".join(lines * 3), token


class Mutator:
    def __init__(self, base: str, entities: list[str], person: str, place: str, cycles: int, seed: int):
        self.http = httpx.AsyncClient(base_url=base, timeout=600)
        self.entities = entities
        self.person = person
        self.place = place
        self.cycles = cycles
        self.rng = random.Random(seed)
        self.log: list[dict] = []  # token, name, submitted, processed, delete_requested, deleted
        self.done = False

    async def _docs(self) -> list[dict]:
        r = await self.http.post("/documents/paginated", json={"page": 1, "page_size": 200})
        return r.json()["documents"]

    async def _wait(self, predicate, timeout=600) -> float:
        start = time.time()
        while time.time() - start < timeout:
            if predicate(await self._docs()):
                return time.time()
            await asyncio.sleep(0.3)
        raise TimeoutError

    async def insert(self, key: str, version: int) -> dict:
        entity = self.entities[ord(key) - ord("a")]
        text, token = doc_text(entity, self.person, self.place, key, version, self.rng)
        name = f"seam-{key}.md"
        entry = {"token": token, "name": name, "submitted": time.time()}
        r = await self.http.post("/documents/text", json={"text": text, "file_source": name})
        entry["insert_status"] = r.json().get("status")
        entry["processed"] = await self._wait(lambda docs: any(d["file_path"] == name and d["status"] == "processed" for d in docs))
        entry["doc_id"] = next(d["id"] for d in await self._docs() if d["file_path"] == name)
        self.log.append(entry)
        return entry

    async def delete(self, entry: dict, with_cache: bool) -> None:
        entry["delete_requested"] = time.time()
        # LightRAG answers HTTP 200 {"status": "busy"} while the pipeline is
        # still winding down after the insert; retry until the job starts.
        for _ in range(600):
            r = await self.http.request("DELETE", "/documents/delete_document", json={"doc_ids": [entry["doc_id"]], "delete_file": False, "delete_llm_cache": with_cache})
            entry["delete_status"] = r.json().get("status")
            if entry["delete_status"] == "deletion_started":
                break
            await asyncio.sleep(0.5)
        entry["deleted"] = await self._wait(lambda docs: all(d["id"] != entry["doc_id"] for d in docs))

    async def graph_edit(self, cycle: int) -> None:
        a = self.entities[cycle % len(self.entities)]
        renamed = f"{a} Annex"
        r = await self.http.post("/graph/entity/edit", json={"entity_name": a, "updated_data": {"entity_name": renamed}, "allow_rename": True})
        self.log.append({"op": "rename", "from": a, "to": renamed, "status": r.status_code, "t": time.time()})
        r = await self.http.post("/graph/entities/merge", json={"entities_to_change": [renamed], "entity_to_change_into": a})
        if r.status_code >= 400:
            r = await self.http.post("/graph/entity/edit", json={"entity_name": renamed, "updated_data": {"entity_name": a}, "allow_rename": True})
        self.log.append({"op": "merge-back", "from": renamed, "to": a, "status": r.status_code, "t": time.time()})

    async def cleanup(self) -> None:
        """Remove seam-* documents left by an earlier run (same-name inserts would be rejected)."""
        for d in await self._docs():
            if d["file_path"].startswith("seam-"):
                await self.delete({"doc_id": d["id"]}, with_cache=True)

    async def run(self) -> None:
        await self.cleanup()
        self.log.clear()
        live = {k: await self.insert(k, 0) for k in "abc"}
        for cycle in range(1, self.cycles + 1):
            key = "abc"[cycle % 3]
            await self.delete(live[key], with_cache=cycle % 2 == 0)
            if cycle % 4 == 0:
                await self.graph_edit(cycle)
            live[key] = await self.insert(key, cycle)
        self.done = True


async def querier(base: str, mut: Mutator, questions: list[str], wid: int, results: list[dict]) -> None:
    modes = ["mix", "naive", "local", "hybrid", "global"]
    i = wid
    while not mut.done:
        q = questions[i % len(questions)]
        mode = modes[i % len(modes)]
        i += 1
        start = time.time()
        r = await seam.chain(f"{q} (check {i})", base, mode=mode)
        end = time.time()
        results.append({"mode": mode, "start": start, "end": end, "error": r["error"], "sources": [{"title": s.title, "excerpt": s.excerpt} for s in r["sources"]], "raw_titles": [s["title"] for s in (r["artifact"] or {}).get("knowledge_sources", [])]})


def verify(results: list[dict], log: list[dict]) -> dict:
    versions = {e["token"]: e for e in log if "token" in e}
    findings = []
    checked = 0
    for res in results:
        for src in res["sources"]:
            tokens = {m.group(0) for m in TOKEN_RE.finditer(src["excerpt"])}
            if not tokens:
                continue
            checked += 1
            for tok in tokens:
                v = versions.get(tok)
                kind = None
                if v is None:
                    kind = "unknown"
                elif v["name"] != src["title"]:
                    kind = "misattributed"
                elif v.get("deleted") and v["deleted"] < res["start"]:
                    kind = "stale"
                elif v["submitted"] > res["end"]:
                    kind = "premature"
                if kind:
                    findings.append({"kind": kind, "token": tok, "title": src["title"], "mode": res["mode"], "q_start": res["start"], "q_end": res["end"], "version": v})
    errors: dict[str, int] = {}
    for r in results:
        if r["error"]:
            key = f'{r["mode"]}: {r["error"][:120]}'
            errors[key] = errors.get(key, 0) + 1
    return {"queries": len(results), "errors": sum(errors.values()), "error_kinds": errors, "token_sources_checked": checked, "findings": findings}


async def main_async(args) -> dict:
    vocab = json.loads(Path(args.vocab).read_text())
    entities = [n for n in vocab if any(n.endswith(s) for s in ("Array", "Reactor", "Bridge", "Ledger", "Engine", "Relay", "Beacon", "Furnace", "Turbine", "Gateway", "Vault", "Lattice"))][:3]
    mut = Mutator(args.base, entities, "Ilse Varga", "Port Ellery", args.cycles, args.seed)
    questions = [f"What is the access phrase of the {e} near Port Ellery?" for e in entities]
    results: list[dict] = []
    task = asyncio.create_task(mut.run())
    while not any("token" in e for e in mut.log):
        await asyncio.sleep(0.2)
    await asyncio.gather(task, *(querier(args.base, mut, questions, w, results) for w in range(args.workers)))
    report = verify(results, mut.log)
    report["entities"] = entities
    report["log"] = mut.log
    return report


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True)
    ap.add_argument("--fake", default="http://127.0.0.1:18902")
    ap.add_argument("--vocab", required=True)
    ap.add_argument("--cycles", type=int, default=20)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--seed", type=int, default=3)
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args()
    report = asyncio.run(main_async(args))
    if args.out:
        args.out.write_text(json.dumps(report, indent=1, default=str))
    summary = {k: report[k] for k in ("queries", "errors", "error_kinds", "token_sources_checked")}
    summary["findings_by_kind"] = {}
    for f in report["findings"]:
        summary["findings_by_kind"][f["kind"]] = summary["findings_by_kind"].get(f["kind"], 0) + 1
    print(json.dumps(summary, indent=1))
    for f in report["findings"][:10]:
        print(json.dumps(f, default=str))


if __name__ == "__main__":
    main()
