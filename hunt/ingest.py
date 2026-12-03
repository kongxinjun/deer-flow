"""Insert a corpus directory through ``POST /documents/texts`` and wait for the pipeline.

    python hunt/ingest.py --base http://127.0.0.1:19621 --docs /tmp/lrseam/corpus/docs [--batch 20]
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lrapi import LR  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True)
    ap.add_argument("--docs", type=Path, required=True)
    ap.add_argument("--batch", type=int, default=20)
    ap.add_argument("--no-wait", action="store_true")
    args = ap.parse_args()
    lr = LR(args.base)
    files = sorted(args.docs.iterdir())
    start = time.time()
    for i in range(0, len(files), args.batch):
        part = files[i : i + args.batch]
        lr.insert_texts([f.read_text(encoding="utf-8") for f in part], [f.name for f in part])
    if args.no_wait:
        print(json.dumps({"submitted": len(files)}))
        return
    lr.wait_idle()
    print(json.dumps({"docs": len(files), "seconds": round(time.time() - start, 1), "status": lr.status_counts()}))


if __name__ == "__main__":
    main()
