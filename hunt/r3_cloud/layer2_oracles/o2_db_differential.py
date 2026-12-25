"""O2 Database Differential Oracle (SQLite normal/full vs Postgres 17).

Provides both local SQLite durability/pragma verification and a backend-agnostic
differential runner interface for comparing SQLite vs PostgreSQL state machines (G3).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import OracleFinding


@dataclass
class StateTransitionResult:
    backend: str
    ok: bool
    value: Any = None
    error_type: str | None = None
    error_message: str | None = None


def inspect_sqlite_connection_pragmas(conn: sqlite3.Connection) -> dict[str, Any]:
    cur = conn.cursor()
    try:
        cur.execute("PRAGMA journal_mode")
        journal_mode = cur.fetchone()[0]
        cur.execute("PRAGMA synchronous")
        synchronous = cur.fetchone()[0]
        cur.execute("PRAGMA foreign_keys")
        foreign_keys = cur.fetchone()[0]
        cur.execute("PRAGMA busy_timeout")
        busy_timeout = cur.fetchone()[0]
    finally:
        cur.close()
    return {
        "journal_mode": str(journal_mode).lower(),
        "synchronous": int(synchronous),
        "foreign_keys": int(foreign_keys),
        "busy_timeout": int(busy_timeout),
    }


def check_sqlite_durability_file(db_path: Path, expected_sync: str = "full") -> list[OracleFinding]:
    """Verify `apply_sqlite_synchronous` enforces WAL + requested synchronous level."""
    from deerflow.persistence.sqlite_durability import apply_sqlite_synchronous

    findings: list[OracleFinding] = []
    conn = sqlite3.connect(str(db_path))
    try:
        apply_sqlite_synchronous(conn, expected_sync)
        pragmas = inspect_sqlite_connection_pragmas(conn)
        expected_code = 2 if expected_sync == "full" else 1
        if pragmas["journal_mode"] != "wal" or pragmas["synchronous"] != expected_code:
            findings.append(
                OracleFinding(
                    oracle="O2-db-differential",
                    title="SQLite durability pragma mismatch after apply_sqlite_synchronous",
                    severity="P1",
                    target="backend/packages/harness/deerflow/persistence/sqlite_durability.py",
                    reproduced=True,
                    evidence=f"Expected WAL + sync={expected_code}, got {pragmas}",
                    details=pragmas,
                )
            )
    finally:
        conn.close()
    return findings


def compare_backend_outcomes(
    operation_name: str,
    sqlite_fn: Callable[[], Any],
    postgres_fn: Callable[[], Any],
) -> OracleFinding | None:
    """Run identical logical operations on SQLite and Postgres and flag semantic divergence."""

    def _run(label: str, fn: Callable[[], Any]) -> StateTransitionResult:
        try:
            return StateTransitionResult(backend=label, ok=True, value=fn())
        except Exception as exc:
            return StateTransitionResult(backend=label, ok=False, error_type=type(exc).__name__, error_message=str(exc))

    s_res = _run("sqlite", sqlite_fn)
    p_res = _run("postgres", postgres_fn)
    if s_res.ok != p_res.ok or (s_res.ok and s_res.value != p_res.value):
        return OracleFinding(
            oracle="O2-db-differential",
            title=f"SQLite vs Postgres divergence on {operation_name}",
            severity="P1",
            target="backend/packages/harness/deerflow/persistence/",
            reproduced=True,
            evidence=f"sqlite={s_res} vs postgres={p_res}",
            details={"operation": operation_name, "sqlite": str(s_res), "postgres": str(p_res)},
        )
    return None
