"""Drive DeerFlow's LightRAG chain against a live server, without an agent.

Run with the DeerFlow backend venv (``backend/.venv/bin/python``). The chain is
exactly what the ``knowledge_search`` tool runs for a graph tool call:

    _search(query, with_sources=True)          -> (model text, artifact)
    prune_sources(text, artifact)             -> what survives a budget pass
    sources_from_messages([tool message])     -> what the Gateway/frontend reads

``_settings_or_error`` is replaced so each call can use its own settings
instead of ``config.yaml``; everything after settings resolution is the real
DeerFlow code path (client, normalization, formatting, citations).
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend/packages/harness"))

from deerflow.community.lightrag import tools as lr_tools  # noqa: E402
from deerflow.community.lightrag.client import LightRAGClient  # noqa: E402
from deerflow.community.lightrag.formatting import format_retrieval_result, normalize_retrieval_result  # noqa: E402
from deerflow.knowledge.sources import prune_sources, sources_from_messages  # noqa: E402

DEFAULTS: dict[str, Any] = {"mode": "mix", "timeout": 30, "top_k": 60, "chunk_top_k": None, "max_chars_per_chunk": 800, "max_total_chars": 8000}


def settings(base_url: str, **overrides: Any):
    return lr_tools._settings_from_extra({"base_url": base_url, **DEFAULTS, **overrides})


async def chain(query: str, base_url: str, **overrides: Any) -> dict[str, Any]:
    """Run the graph-tool path and return every intermediate the probes check."""
    s = settings(base_url, **overrides)
    original = lr_tools._settings_or_error
    lr_tools._settings_or_error = lambda: (s, None)
    try:
        result = await lr_tools._search(query, with_sources=True)
        legacy = await lr_tools._search(query, with_sources=False)
    finally:
        lr_tools._settings_or_error = original
    if isinstance(result, str):
        return {"error": result, "text": result, "artifact": None, "sources": [], "legacy": legacy}
    text, artifact = result
    pruned_text, pruned_artifact = prune_sources(text, artifact)
    sources = sources_from_messages([{"type": "tool", "content": pruned_text, "artifact": pruned_artifact}])
    return {"error": None, "text": text, "artifact": artifact, "pruned_text": pruned_text, "pruned_artifact": pruned_artifact, "sources": sources, "legacy": legacy}


async def raw(query: str, base_url: str, *, mode: str = "mix", top_k: int = 60, chunk_top_k: int | None = None, timeout: float = 600) -> dict:
    client = LightRAGClient(base_url=base_url, api_key=None, timeout=timeout)
    return await client.query_data(query, mode=mode, top_k=top_k, chunk_top_k=chunk_top_k)


__all__ = ["chain", "raw", "settings", "format_retrieval_result", "normalize_retrieval_result", "prune_sources", "sources_from_messages"]
