"""O3 Crash & Liveness Oracle.

Checks liveness invariants after SIGKILL / network partition / task cancellation:
  - No permanently wedged SSE/stream observers
  - No orphaned `running` runs/threads after owner crash
  - Completed tool results preserved across follow-up after crash (#9740)
  - Outbox `stale_sending` rows reclaimed cleanly without double-terminalization
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from . import OracleFinding


async def assert_bounded_completion(
    label: str,
    target: str,
    coro_factory: Callable[[], Awaitable[Any]],
    *,
    timeout_s: float = 5.0,
) -> OracleFinding | None:
    """Fail if an observer or recovery operation hangs beyond *timeout_s*."""
    try:
        await asyncio.wait_for(coro_factory(), timeout=timeout_s)
        return None
    except TimeoutError:
        return OracleFinding(
            oracle="O3-crash-liveness",
            title=f"Liveness hang (> {timeout_s}s): {label}",
            severity="P1",
            target=target,
            reproduced=True,
            evidence=f"Operation {label!r} did not settle within {timeout_s}s",
        )
