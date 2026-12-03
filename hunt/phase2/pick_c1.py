"""Pick C1 agent questions: facts whose answer sits past the first 800 characters of its chunk.

    python hunt/phase2/pick_c1.py --storage /tmp/lrseam2/cs1200/rag_storage --facts /tmp/lrseam2/corpus/facts.json \
        --per-lang 12 --out /tmp/lrseam2/agent/c1_questions.json

Reads the server's ``kv_store_text_chunks.json`` (file backend) and, for each
fact, finds the chunks of its document that contain the core token and the
token's offset inside the stripped chunk text (what DeerFlow truncates). A
fact qualifies when every occurrence is past ``--min-offset`` characters, so
DeerFlow's head-of-chunk excerpt can never show it. Selection is seeded.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from gen_corpus import token_re  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--storage", type=Path, required=True)
    ap.add_argument("--facts", type=Path, required=True)
    ap.add_argument("--per-lang", type=int, default=12)
    ap.add_argument("--min-offset", type=int, default=800)
    ap.add_argument("--seed", type=int, default=3)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    chunks = json.loads((args.storage / "kv_store_text_chunks.json").read_text())
    by_file: dict[str, list[str]] = {}
    for c in chunks.values():
        by_file.setdefault(c.get("file_path"), []).append(c["content"].strip())
    facts = json.loads(args.facts.read_text())
    eligible = []
    for f in facts:
        pat = token_re(f["core"])
        offsets = [m.start() for text in by_file.get(f["file"], []) for m in pat.finditer(text)]
        lens = [len(text) for text in by_file.get(f["file"], []) if pat.search(text)]
        if offsets and min(offsets) > args.min_offset:
            eligible.append({**f, "offsets": offsets, "chunk_lens": lens})
    rng = random.Random(args.seed)
    picked = []
    for lang in ("en", "zh"):
        pool = [f for f in eligible if f["lang"] == lang]
        picked += rng.sample(pool, min(args.per_lang, len(pool)))
    args.out.write_text(json.dumps(picked, ensure_ascii=False, indent=1))
    print(json.dumps({"facts": len(facts), "eligible": {lang: sum(1 for f in eligible if f["lang"] == lang) for lang in ("en", "zh")}, "picked": len(picked)}))


if __name__ == "__main__":
    main()
