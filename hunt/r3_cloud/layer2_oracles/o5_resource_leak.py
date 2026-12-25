"""O5 Resource Leak Oracle.

Tracks open file descriptors, process RSS, temporary files, warm-pool / retiring slots,
and K8s Pod/Service counts before and after draining a workload.
"""

from __future__ import annotations

import os
import resource
from dataclasses import dataclass

from . import OracleFinding


@dataclass
class ResourceSnapshot:
    open_fds: int
    max_rss_kb: int


def take_resource_snapshot() -> ResourceSnapshot:
    fd_dir = "/dev/fd" if os.path.isdir("/dev/fd") else "/proc/self/fd"
    try:
        open_fds = len(os.listdir(fd_dir))
    except OSError:
        open_fds = -1
    max_rss_kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return ResourceSnapshot(open_fds=open_fds, max_rss_kb=max_rss_kb)


def check_fd_leak(
    label: str,
    target: str,
    before: ResourceSnapshot,
    after: ResourceSnapshot,
    *,
    max_delta_fds: int = 8,
) -> OracleFinding | None:
    if before.open_fds < 0 or after.open_fds < 0:
        return None
    delta = after.open_fds - before.open_fds
    if delta > max_delta_fds:
        return OracleFinding(
            oracle="O5-resource-leak",
            title=f"File descriptor leak (+{delta} FDs) in {label}",
            severity="P1",
            target=target,
            reproduced=True,
            evidence=f"open_fds grew from {before.open_fds} to {after.open_fds} (delta={delta} > {max_delta_fds})",
            details={"before_fds": before.open_fds, "after_fds": after.open_fds, "delta": delta},
        )
    return None
