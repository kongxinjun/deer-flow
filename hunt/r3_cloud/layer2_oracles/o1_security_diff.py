"""O1 Security Differential Oracle.

Compares DeerFlow security guards (url_safety, network_proxy, sandbox/config_validation,
provisioner path/input validation) against real downstream consumers (Node WHATWG `new URL`,
pydantic `AnyHttpUrl`, OS `getaddrinfo`, POSIX/NT path resolution, raw HTTP/TLS parsers).
"""

from __future__ import annotations

import ipaddress
import json
import shutil
import subprocess
from dataclasses import dataclass
from typing import Any

from . import OracleFinding


@dataclass
class WhatwgParseResult:
    ok: bool
    hostname: str | None = None
    href: str | None = None
    error: str | None = None


def parse_with_node_whatwg(urls: list[str]) -> dict[str, WhatwgParseResult]:
    """Batch-parse URLs using Node's WHATWG `new URL()` for differential comparison."""
    node = shutil.which("node")
    if not node or not urls:
        return {}
    script = (
        "const urls = JSON.parse(process.argv[1]);\n"
        "const out = {};\n"
        "for (const u of urls) {\n"
        "  try { const p = new URL(u); out[u] = {ok: true, hostname: p.hostname, href: p.href}; }\n"
        "  catch (e) { out[u] = {ok: false, error: String(e)}; }\n"
        "}\n"
        "console.log(JSON.stringify(out));\n"
    )
    proc = subprocess.run([node, "-e", script, json.dumps(urls)], capture_output=True, text=True, check=False)
    if proc.returncode != 0 or not proc.stdout.strip():
        return {}
    raw: dict[str, Any] = json.loads(proc.stdout)
    return {
        u: WhatwgParseResult(ok=bool(v.get("ok")), hostname=v.get("hostname"), href=v.get("href"), error=v.get("error"))
        for u, v in raw.items()
    }


def is_private_or_internal_host(hostname: str | None) -> bool:
    """Return True if *hostname* refers to loopback, link-local, RFC1918, metadata, or localhost."""
    if not hostname:
        return False
    host = hostname.strip("[]").lower().rstrip(".")
    if host in {"localhost", "metadata.google.internal"} or host.endswith(".localhost"):
        return True
    try:
        addr = ipaddress.ip_address(host)
        return not addr.is_global or addr.is_private or addr.is_loopback or addr.is_link_local or addr.is_reserved
    except ValueError:
        return False


def check_url_safety_vs_whatwg(urls: list[str]) -> list[OracleFinding]:
    """Differential check: any URL accepted by DeerFlow `url_safety` that WHATWG resolves to an internal host."""
    from deerflow.community import url_safety

    whatwg_map = parse_with_node_whatwg(urls)
    findings: list[OracleFinding] = []
    for url in urls:
        whatwg = whatwg_map.get(url)
        if whatwg is None or not whatwg.ok or not is_private_or_internal_host(whatwg.hostname):
            continue
        safe_result = url_safety.safe_public_result_url(url)
        if safe_result:
            findings.append(
                OracleFinding(
                    oracle="O1-security-diff",
                    title=f"url_safety.safe_public_result_url accepts WHATWG-internal URL: {url}",
                    severity="P1",
                    target="backend/packages/harness/deerflow/community/url_safety.py",
                    reproduced=True,
                    evidence=f"safe_public_result_url({url!r}) == True while Node WHATWG hostname == {whatwg.hostname!r}",
                    details={"url": url, "whatwg_hostname": whatwg.hostname, "whatwg_href": whatwg.href},
                )
            )
    return findings
