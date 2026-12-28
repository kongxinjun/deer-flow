"""O7 Stateful Race & Deterministic Cancellation Oracle.

Provides deterministic synchronization gates and cancellation injectors for
testing async state machines, SQLite/Postgres lease lifecycles, and partial
failure interleavings without flaky sleeps.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from . import OracleFinding


class ThreadGate:
    """Deterministic two-way barrier between an asyncio loop and a worker thread."""

    def __init__(self) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()

    def pause_worker(self, *, timeout: float = 5.0) -> None:
        self.entered.set()
        if not self.release.wait(timeout=timeout):
            raise TimeoutError("ThreadGate worker wait timed out")

    async def wait_entered(self, *, timeout: float = 5.0) -> None:
        deadline = asyncio.get_running_loop().time() + timeout
        while not self.entered.is_set():
            if asyncio.get_running_loop().time() >= deadline:
                raise TimeoutError("ThreadGate wait_entered timed out")
            await asyncio.sleep(0.005)


class AsyncGate:
    """Deterministic pause/resume gate for coroutines on the same event loop."""

    def __init__(self) -> None:
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def pause(self) -> None:
        self.entered.set()
        await self.release.wait()


@dataclass
class InterleavingTrace:
    """Records ordered state-transition events across concurrent tasks."""

    events: list[str] = field(default_factory=list)

    def record(self, event: str) -> None:
        self.events.append(event)


async def run_and_cancel_at_gate[T](
    coro_factory: Callable[[], Awaitable[T]],
    gate: AsyncGate | ThreadGate,
    *,
    release_after_cancel: bool = True,
    timeout: float = 5.0,
) -> tuple[bool, BaseException | None]:
    """Start *coro_factory()*, wait until it hits *gate*, cancel it, and settle.

    Returns ``(cancelled, exception)`` where ``cancelled`` is True if the task
    terminated with ``asyncio.CancelledError``.
    """
    task = asyncio.create_task(coro_factory())
    if isinstance(gate, ThreadGate):
        await gate.wait_entered(timeout=timeout)
    else:
        await asyncio.wait_for(gate.entered.wait(), timeout=timeout)

    task.cancel()
    if release_after_cancel:
        if isinstance(gate, ThreadGate):
            gate.release.set()
        else:
            gate.release.set()

    try:
        await asyncio.wait_for(task, timeout=timeout)
        return False, None
    except asyncio.CancelledError:
        return True, None
    except BaseException as exc:
        return False, exc


def make_race_finding(
    *,
    title: str,
    target: str,
    evidence: str,
    severity: str = "P1",
    details: dict[str, Any] | None = None,
) -> OracleFinding:
    return OracleFinding(
        oracle="O7-stateful-race",
        title=title,
        severity=severity,
        target=target,
        reproduced=True,
        evidence=evidence,
        details=details or {},
    )
