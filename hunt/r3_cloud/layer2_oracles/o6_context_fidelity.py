"""O6 Context Fidelity Oracle.

Verifies invariants for #9709 (ContextBudget overflow recovery, fallback window
tightening, reasoning_content accounting, and SSE event ordering).
"""

from __future__ import annotations

from typing import Any

from . import OracleFinding


def check_sse_sequence_invariants(events: list[dict[str, Any]], *, target: str = "backend/app/gateway/") -> list[OracleFinding]:
    """Verify SSE frame ordering: no events after terminal `end`/`error` without a new run."""
    findings: list[OracleFinding] = []
    seen_terminal = False
    for idx, ev in enumerate(events):
        ev_type = ev.get("event")
        if seen_terminal and ev_type not in {"metadata", "ping"}:
            findings.append(
                OracleFinding(
                    oracle="O6-context-fidelity",
                    title=f"SSE frame emitted after terminal event at index {idx}",
                    severity="P1",
                    target=target,
                    reproduced=True,
                    evidence=f"Observed event {ev_type!r} after terminal frame in SSE stream",
                    details={"index": idx, "event": ev},
                )
            )
            break
        if ev_type in {"end", "error"}:
            seen_terminal = True
    return findings


def check_budget_monotonicity(budgets: list[int], *, target: str) -> OracleFinding | None:
    """Verify post-overflow retry budgets strictly shrink rather than stalling or expanding."""
    for i in range(1, len(budgets)):
        if budgets[i] >= budgets[i - 1]:
            return OracleFinding(
                oracle="O6-context-fidelity",
                title="Post-overflow retry context budget failed to tighten monotonically",
                severity="P1",
                target=target,
                reproduced=True,
                evidence=f"Retry budget sequence {budgets} did not strictly decrease at step {i}",
                details={"budgets": budgets},
            )
    return None
