"""P3: hostile document names through LightRAG -> DeerFlow citations -> frontend fixture.

    backend/.venv/bin/python hunt/p3_names.py --base http://127.0.0.1:19621 --out /tmp/lrseam/p3.json

1. Inserts one small document per hostile name through ``POST /documents/text``
   (``file_source``) and records whether LightRAG accepted it and the
   ``file_path`` its chunks carry.
2. Runs DeerFlow's chain with a budget large enough for every hit and checks:
   two different documents whose citation labels look the same once rendered
   (NFC, zero-width/bidi controls removed, whitespace collapsed); sources lost
   by ``prune_sources`` / ``sources_from_messages``; citations the prune regex
   cannot parse; documents demoted to "Unattributed content".
3. Writes a frontend fixture: the tool message (content + artifact) and an
   assistant answer that copies every citation verbatim, for
   ``hunt/frontend/p3-citations.test.tsx``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import unicodedata
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
import seam  # noqa: E402

NAMES = {
    "bracket": "a]b.md",
    "paren": "a(b).md",
    "cr": "a\rb.md",
    "ls": "a b.md",
    "ps": "a b.md",
    "nel": "a\u0085b.md",
    "rlo": "‮gnp.exe.md",
    "zw": "re​port.md",
    "plain_report": "report.md",
    "long1": "L" * 600 + "-one.md",
    "long2": "L" * 600 + "-two.md",
    "sep": "a<SEP>b.md",
    "unknown_source": "unknown_source",
    "unknown_word": "Unknown",
    "unknown_doc": "Unknown Document",
    "nfc": unicodedata.normalize("NFC", "école.md"),
    "nfd": unicodedata.normalize("NFD", "école.md"),
    "backtick": "a`b.md",
    "html": "<img src=x onerror=alert(1)>.md",
    "star": "x*y*z.md",
    "citation_like": "[citation:x](#knowledge-source-" + "0" * 32 + ").md",
    "backslash_end": "end\\",
    "autolink": "<https://evil.example/x>.md",
    "bare_url": "https://evil.example/report.md",
    "www": "www.evil.example.md",
    "email": "ops@evil.example.md",
    "dollar": "budget$2024.md",
    "footnote": "[^1].md",
    "tilde": "a~~b~~.md",
    "lt_tag": "a<b>c.md",
}
INVISIBLE = re.compile("[​-‏‪-‮⁦-⁩﻿\u0085]")
PRUNE_RE = re.compile(r"\[citation:((?:\\.|[^\]\\])*)\]\(#knowledge-source-([a-f0-9]{32})\)")


def looks(title: str) -> str:
    return re.sub(r"\s+", " ", INVISIBLE.sub("", unicodedata.normalize("NFC", title))).strip()


async def main_async(args) -> dict:
    report: dict = {"insert": {}, "checks": {}}
    async with httpx.AsyncClient(base_url=args.base, timeout=120) as http:
        for key, name in NAMES.items():
            text = f"Hostile name sample {key}. The Saffron Lattice audit note {key} records ticket hn-{key}-0001 for the Saffron Lattice."
            r = await http.post("/documents/text", json={"text": text, "file_source": name})
            body = r.json()
            report["insert"][key] = {"http": r.status_code, "status": body.get("status") if isinstance(body, dict) else None, "detail": str(body.get("detail") or body.get("message") or "")[:160] if isinstance(body, dict) else ""}
    from lrapi import LR

    LR(args.base).wait_idle(timeout=600)
    raw = await seam.raw("Saffron Lattice audit note ticket", args.base, mode="naive", top_k=60, chunk_top_k=60)
    by_key = {}
    for chunk in raw.get("chunks", []):
        m = re.search(r"Hostile name sample (\w+)\.", chunk["content"])
        if m:
            by_key[m.group(1)] = chunk.get("file_path")
    report["stored_file_path"] = {k: by_key.get(k) for k in NAMES}
    chain = await seam.chain("Saffron Lattice audit note ticket", args.base, mode="naive", top_k=60, chunk_top_k=60, max_total_chars=200_000, max_chars_per_chunk=2000)
    text, artifact = chain["text"], chain["artifact"]
    sources = artifact["knowledge_sources"]
    kept = {s.id for s in chain["sources"]}
    per_key = {}
    for entry in re.split(r"\n\n(?=\[\d+\] )", text):
        m = re.search(r"Hostile name sample (\w+)\.", entry)
        if not m:
            continue
        head = entry.split("\n", 1)[0]
        cite = PRUNE_RE.search(head)
        per_key[m.group(1)] = {"header": head, "parsed": bool(cite), "id": cite.group(2) if cite else None, "unattributed": "Unattributed content" in head}
    for key, info in per_key.items():
        src = next((s for s in sources if s["id"] == info["id"]), None)
        info["title"] = src["title"] if src else None
        info["kept_by_sources_from_messages"] = info["id"] in kept
    report["per_key"] = per_key
    groups: dict[str, list[str]] = {}
    for key, info in per_key.items():
        if info["title"]:
            groups.setdefault(looks(info["title"]), []).append(key)
    report["checks"]["lookalike_groups"] = {k: v for k, v in groups.items() if len(v) > 1}
    report["checks"]["demoted_to_unattributed"] = [k for k, i in per_key.items() if i["unattributed"]]
    report["checks"]["not_parsed"] = [k for k, i in per_key.items() if not i["parsed"] and not i["unattributed"]]
    report["checks"]["lost_by_sources_from_messages"] = [k for k, i in per_key.items() if i["id"] and not i["kept_by_sources_from_messages"]]
    report["checks"]["prune_changed_text"] = chain["pruned_text"] != text
    answer = "Findings:\n\n" + "\n".join(f"- Note {key} {seam_cite}" for key, seam_cite in ((k, PRUNE_RE.search(i["header"]).group(0)) for k, i in per_key.items() if i["parsed"]))
    fixture = {"tool": {"type": "tool", "name": "knowledge_search", "tool_call_id": "call-p3", "content": text, "artifact": artifact}, "answer": answer, "expected_badges": sum(1 for i in per_key.values() if i["parsed"]), "keys": list(per_key)}
    Path(args.fixture).write_text(json.dumps(fixture, ensure_ascii=False))
    return report


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True)
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--fixture", default="/tmp/lrseam/p3_fixture.json")
    args = ap.parse_args()
    report = asyncio.run(main_async(args))
    if args.out:
        args.out.write_text(json.dumps(report, indent=1, ensure_ascii=False))
    print(json.dumps({"insert": {k: v for k, v in report["insert"].items() if v["status"] != "success"}, "stored_file_path_changed": {k: v for k, v in report["stored_file_path"].items() if v != NAMES[k]}, "checks": report["checks"]}, indent=1, ensure_ascii=True))


if __name__ == "__main__":
    main()
