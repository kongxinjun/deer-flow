"""Layer 2: Seven zero-false-positive verification oracles (O1–O7)."""

from dataclasses import dataclass, field
from typing import Any


@dataclass
class OracleFinding:
    oracle: str
    title: str
    severity: str  # P0 | P1 | P2
    target: str
    reproduced: bool
    evidence: str
    details: dict[str, Any] = field(default_factory=dict)


__all__ = ["OracleFinding"]
