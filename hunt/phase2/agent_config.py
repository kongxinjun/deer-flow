"""Write a minimal DeerFlow config.yaml for the phase 2 agent runs.

    backend/.venv/bin/python hunt/phase2/agent_config.py --example <worktree>/config.example.yaml \
        --owner-config /path/to/config.yaml --model deepseek-v4-1-flash-economy \
        --lightrag http://127.0.0.1:19631 --out /tmp/lrseam2/agent/config-kb.yaml

Starts from the worktree's ``config.example.yaml`` (so ``config_version`` matches
the code under test), copies one model entry from the owner's config (its
``api_key`` stays a ``$VAR`` reference, resolved from the process environment at
run time), and keeps two tools: DDG ``web_search`` and the built-in LightRAG
``knowledge_search`` with DeerFlow's documented defaults. Memory, titles,
suggestions, input polish and summarization are off so repeated runs do not
leak into each other and every LLM call in a trace is the lead agent's.
"""

from __future__ import annotations

import argparse
from pathlib import Path

import yaml


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--example", type=Path, required=True)
    ap.add_argument("--owner-config", type=Path, required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument("--lightrag", required=True)
    ap.add_argument("--timeout", type=float, default=30, help="knowledge_search timeout; raised only to absorb provider rate limiting")
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    cfg = yaml.safe_load(args.example.read_text())
    owner = yaml.safe_load(args.owner_config.read_text())
    model = next(m for m in owner["models"] if m["name"] == args.model)
    if not str(model.get("api_key", "")).startswith("$"):
        raise SystemExit("refusing to copy a literal api_key; expected a $VAR reference")
    cfg["models"] = [model]
    web = next(t for t in cfg["tools"] if t["name"] == "web_search")
    cfg["tools"] = [
        web,
        {
            "name": "knowledge_search",
            "group": "knowledge",
            "use": "deerflow.community.lightrag.tools:knowledge_search_tool",
            "base_url": args.lightrag,
            "mode": "mix",
            "timeout": args.timeout,
            "top_k": 60,
            "max_chars_per_chunk": 800,
            "max_total_chars": 8000,
        },
    ]
    cfg["tool_groups"] = [g for g in cfg.get("tool_groups") or [] if g.get("name") in {"web", "knowledge"}] or [{"name": "web"}, {"name": "knowledge"}]
    cfg["knowledge_base"]["enabled"] = True
    cfg["memory"]["enabled"] = False
    cfg["memory"]["injection_enabled"] = False
    for key in ("title", "suggestions", "input_polish", "summarization"):
        cfg[key]["enabled"] = False
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False))
    print(args.out)


if __name__ == "__main__":
    main()
