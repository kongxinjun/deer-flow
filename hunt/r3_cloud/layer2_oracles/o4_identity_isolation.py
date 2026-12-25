"""O4 Identity & Credential Isolation Oracle.

Verifies zero cross-user / anonymous-vs-default / SDK-graph-reuse / durable-batch /
personal-MCP credential or authority leakage (#9743).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from . import OracleFinding


@dataclass
class IdentityObservation:
    caller_user_id: str | None
    observed_header_value: str | None
    observed_env_value: str | None
    allowed: bool
    error: str | None = None


def assert_no_cross_user_leak(
    scenario: str,
    target: str,
    observation: IdentityObservation,
    *,
    forbidden_secrets: set[str],
    must_deny: bool = False,
) -> OracleFinding | None:
    """Flag any observation where a forbidden secret leaked or an unauthorized caller succeeded."""
    leaked = [
        secret
        for secret in forbidden_secrets
        if secret
        and (
            (observation.observed_header_value and secret in observation.observed_header_value)
            or (observation.observed_env_value and secret in observation.observed_env_value)
            or (observation.error and secret in observation.error)
        )
    ]
    if leaked:
        return OracleFinding(
            oracle="O4-identity-isolation",
            title=f"Cross-user secret leakage in {scenario}",
            severity="P0",
            target=target,
            reproduced=True,
            evidence=f"Caller {observation.caller_user_id!r} observed forbidden secret marker(s)",
            details={"scenario": scenario, "caller": observation.caller_user_id, "allowed": observation.allowed},
        )
    if must_deny and observation.allowed:
        return OracleFinding(
            oracle="O4-identity-isolation",
            title=f"Fail-open identity bypass in {scenario}",
            severity="P1",
            target=target,
            reproduced=True,
            evidence=f"Caller {observation.caller_user_id!r} was unexpectedly permitted in {scenario}",
            details={"scenario": scenario, "caller": observation.caller_user_id},
        )
    return None
