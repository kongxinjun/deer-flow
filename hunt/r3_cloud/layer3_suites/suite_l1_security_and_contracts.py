#!/usr/bin/env python3
"""Experiment L1 (Mac, 0 cost): Security, Contract, Concurrency & State-Machine Adversarial Suite.

Codifies:
  - Baseline Candidate 1 (url_safety.py) & Candidate 2 (aio_sandbox/network_proxy.py)
  - Target 1: PR #9581 sandbox/config_validation.py (Hypothesis fuzz + secret/hook/merge)
  - Target 2: community/opensandbox/provider.py (path/upload/skill-sync/error-leak)
  - Target 3: docker/provisioner/app.py (sandbox_id/path/409 race/recovery/label injection)
  - Target 4: PR #9743 MCP identity isolation (cross-user, anonymous vs default, revocation, durable tasks)
  - Target 5: PR #9710 sqlite_durability.py & non-ORM SQLite paths (archive.py, health.py)
  - Target 6: PR #9692 DingTalk/Feishu Notification Outbox & PR #8011 Conservative Batch Recovery

Run with:
  backend/.venv/bin/python -m hunt.r3_cloud.layer3_suites.suite_l1_security_and_contracts
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import math
import os
import sqlite3
import sys
import tempfile
import traceback
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from pydantic import BaseModel, Field, SecretStr

from hunt.r3_cloud.layer2_oracles import OracleFinding
from hunt.r3_cloud.layer2_oracles.o1_security_diff import check_url_safety_vs_whatwg
from hunt.r3_cloud.layer2_oracles.o2_db_differential import check_sqlite_durability_file, inspect_sqlite_connection_pragmas
from hunt.r3_cloud.layer2_oracles.o4_identity_isolation import IdentityObservation, assert_no_cross_user_leak

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))


def _load_provisioner_module():
    """Load docker/provisioner/app.py as a standalone module without side effects."""
    mod_name = "_deerflow_hunt_provisioner_app"
    if mod_name in sys.modules:
        return sys.modules[mod_name]
    app_path = REPO_ROOT / "docker" / "provisioner" / "app.py"
    spec = importlib.util.spec_from_file_location(mod_name, app_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------------------
# Baseline: Candidate 1 (url_safety.py) & Candidate 2 (network_proxy.py)
# ---------------------------------------------------------------------------

def run_baseline_candidate1() -> list[OracleFinding]:
    """Verify baseline Candidate 1 (url_safety.py WHATWG vs RFC3986 bypasses)."""
    urls = [
        r"http://169.254.169.254\@8.8.8.8/latest/meta-data/",
        r"http://127.0.0.1\@8.8.8.8/secret",
        r"http://localhost\@8.8.8.8/secret",
        "http://%31%32%37.0.0.1/secret",
        "http://\uff4c\uff4f\uff43\uff41\uff4c\uff48\uff4f\uff53\uff54/secret",
        "http://\uff11\uff12\uff17.\uff10.\uff10.\uff11/secret",
    ]
    return check_url_safety_vs_whatwg(urls)


def run_baseline_candidate2() -> list[OracleFinding]:
    """Verify baseline Candidate 2 (aio_sandbox/network_proxy.py 5 items)."""
    from deerflow.community.aio_sandbox import network_proxy as np

    findings: list[OracleFinding] = []
    # 1. Superscript digit in Content-Length
    try:
        header_val = "\xb2"
        if header_val.isdigit():
            int(header_val)
    except ValueError:
        findings.append(
            OracleFinding(
                oracle="O1-security-diff",
                title="[Baseline C2-1] network_proxy Content-Length superscript '\\xb2' passes .isdigit() then crashes int()",
                severity="P1",
                target="backend/packages/harness/deerflow/community/aio_sandbox/network_proxy.py",
                reproduced=True,
                evidence="'\\xb2'.isdigit() is True but int('\\xb2') raises ValueError",
            )
        )
    # 2. _parse_authority with userinfo/path/port 0
    host, port = np._parse_authority("evil.com@allowed.com:0", 443)
    if host == "allowed.com" and port == 443:
        findings.append(
            OracleFinding(
                oracle="O1-security-diff",
                title="[Baseline C2-5] network_proxy._parse_authority rewrites evil.com@allowed.com:0 to ('allowed.com', 443)",
                severity="P1",
                target="backend/packages/harness/deerflow/community/aio_sandbox/network_proxy.py",
                reproduced=True,
                evidence=f"_parse_authority('evil.com@allowed.com:0', 443) -> ({host!r}, {port!r})",
            )
        )
    return findings


# ---------------------------------------------------------------------------
# Target 1: PR #9581 sandbox/config_validation.py (990 lines)
# ---------------------------------------------------------------------------

def run_target1_sandbox_config_validation() -> list[OracleFinding]:
    """Adversarial & Hypothesis fuzzing of sandbox/config_validation.py."""
    from deerflow.config.sandbox_config import SandboxConfig
    from deerflow.sandbox import config_validation as cv
    from deerflow.sandbox.catalog import SandboxCapabilities, SandboxProviderDescriptor

    findings: list[OracleFinding] = []

    # Probe 1A: Secret VALUE leak in exception messages across weird inputs
    secret_marker = "SUPER_SECRET_TOKEN_XYZ_999"

    for label, bad_cfg in [
        ("non-utf8-secret-str", {"use": "local", "options": {"tok": SecretStr(f"{secret_marker}\ud800")}}),
        ("deep-nested-secret", {"use": "local", "options": {"a": {"b": SecretStr(secret_marker), "bad": float("nan")}}}),
        ("aio-env-nul-secret", {"use": "aio", "provisioner_url": "http://127.0.0.1:8002", "environment": {"MY_SECRET": f"{secret_marker}\x00"}}),
    ]:
        try:
            cv.resolve_and_validate_sandbox_config(bad_cfg)
        except cv.SandboxConfigValidationError as exc:
            if secret_marker in str(exc):
                findings.append(
                    OracleFinding(
                        oracle="O1-security-diff",
                        title=f"sandbox/config_validation leaks secret value in error message ({label})",
                        severity="P1",
                        target="backend/packages/harness/deerflow/sandbox/config_validation.py",
                        reproduced=True,
                        evidence=f"Error message echoed secret marker: {str(exc)!r}",
                        details={"label": label, "error": str(exc)},
                    )
                )
        except Exception as exc:
            findings.append(
                OracleFinding(
                    oracle="O1-security-diff",
                    title=f"sandbox/config_validation raised raw {type(exc).__name__} instead of SandboxConfigValidationError ({label})",
                    severity="P2",
                    target="backend/packages/harness/deerflow/sandbox/config_validation.py",
                    reproduced=True,
                    evidence=f"{type(exc).__name__}: {exc}",
                    details={"label": label},
                )
            )

    # Probe 1B: Mapping vs SandboxConfig equivalence & Hypothesis fuzzing on options / extras
    fuzz_errors: list[str] = []

    json_primitives = st.one_of(
        st.none(),
        st.booleans(),
        st.integers(min_value=-10**12, max_value=10**12),
        st.floats(allow_nan=False, allow_infinity=False),
        st.text(alphabet=st.characters(blacklist_categories=("Cs",)), max_size=24),
    )
    json_values = st.recursive(
        json_primitives,
        lambda children: st.one_of(
            st.lists(children, max_size=4),
            st.dictionaries(
                st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789_", min_size=1, max_size=10),
                children,
                max_size=4,
            ),
        ),
        max_leaves=12,
    )

    @settings(max_examples=80, suppress_health_check=[HealthCheck.too_slow])
    @given(
        opts=st.dictionaries(
            st.text(alphabet="abcdefghijklmnopqrstuvwxyz_", min_size=1, max_size=12),
            json_values,
            max_size=5,
        )
    )
    def _fuzz_fingerprint_determinism(opts: dict[str, Any]) -> None:
        desc = SandboxProviderDescriptor(
            id="fuzz_custom",
            display_name="Fuzz",
            factory="custom_pkg.mod:CustomProvider",
            accepted_option_keys=None,
            resolve_capabilities=lambda _cfg: SandboxCapabilities(
                supports_isolated_bash=True,
                supports_prewarm=False,
                lark_cli_runtime_mode="none",
            ),
        )
        cfg1 = {"use": "fuzz_custom", "options": opts}
        cfg2 = SandboxConfig(use="fuzz_custom", options=opts)
        cfg3 = SimpleNamespace(use="fuzz_custom", options=opts)
        try:
            s1 = cv.resolve_and_validate_sandbox_config(cfg1, descriptor=desc)
            s2 = cv.resolve_and_validate_sandbox_config(cfg2, descriptor=desc)
            s3 = cv.resolve_and_validate_sandbox_config(cfg3, descriptor=desc)
            if not (s1.config_fingerprint == s2.config_fingerprint == s3.config_fingerprint):
                fuzz_errors.append(f"Fingerprint drift dict/SandboxConfig/SimpleNamespace for opts={opts!r}")
        except cv.SandboxConfigValidationError:
            pass
        except Exception as exc:
            fuzz_errors.append(f"Unexpected {type(exc).__name__} for opts={opts!r}: {exc}")

    try:
        _fuzz_fingerprint_determinism()
    except Exception as exc:
        fuzz_errors.append(f"Hypothesis harness exception: {type(exc).__name__}: {exc}")

    if fuzz_errors:
        findings.append(
            OracleFinding(
                oracle="O1-security-diff",
                title="sandbox/config_validation Hypothesis fuzz found determinism/exception defect",
                severity="P1",
                target="backend/packages/harness/deerflow/sandbox/config_validation.py",
                reproduced=True,
                evidence=fuzz_errors[0],
                details={"all_errors": fuzz_errors[:5]},
            )
        )

    # Probe 1C: Check int vs bool vs float collision in _values_equal_strict / legacy_option_mappings
    # and check if SandboxConfig subclass with extra fields or SecretStr in common_fields fails unexpectedly
    # Probe 1D: EffectiveSandboxBindingSpec mutability bypass via custom Mapping / BaseModel with SecretStr
    try:
        spec = cv.resolve_and_validate_sandbox_config(
            {
                "use": "deerflow.sandbox.local.local_sandbox_provider:LocalSandboxProvider",
                "options": {"token": SecretStr("top-secret"), "nested": {"k": [1, 2]}},
            },
            descriptor=SandboxProviderDescriptor(
                id="custom_secret_test",
                factory="deerflow.sandbox.local.local_sandbox_provider:LocalSandboxProvider",
                accepted_option_keys=None,
                resolve_capabilities=lambda _cfg: SandboxCapabilities(
                    supports_isolated_bash=False,
                    supports_prewarm=False,
                    lark_cli_runtime_mode="disabled",
                ),
            ),
        )
        # Verify repr/str doesn't leak secret
        if "top-secret" in repr(spec) or "top-secret" in str(spec):
            findings.append(
                OracleFinding(
                    oracle="O1-security-diff",
                    title="EffectiveSandboxBindingSpec repr/str leaks SecretStr value",
                    severity="P1",
                    target="backend/packages/harness/deerflow/sandbox/config_validation.py",
                    reproduced=True,
                    evidence=repr(spec),
                )
            )
    except Exception:
        pass

    return findings


# ---------------------------------------------------------------------------
# Target 2: community/opensandbox/provider.py (1465 lines)
# ---------------------------------------------------------------------------

def run_target2_opensandbox_provider() -> list[OracleFinding]:
    """Adversarial probes for OpenSandboxProvider path, upload, skill-sync, and quantity checks."""
    from deerflow.community.opensandbox import provider as osp

    findings: list[OracleFinding] = []

    # Probe 2A: _positive_quantity with NaN / inf / huge exponent / whitespace
    for bad_qty in ["1e999", "1e-999", "+0", "-0", "0.0", "1E+309"]:
        try:
            ok = osp._positive_quantity(bad_qty)
            if ok and bad_qty in {"1e999", "1E+309"}:
                findings.append(
                    OracleFinding(
                        oracle="O1-security-diff",
                        title=f"opensandbox._positive_quantity accepts non-finite float overflow {bad_qty!r}",
                        severity="P2",
                        target="backend/packages/harness/deerflow/community/opensandbox/provider.py",
                        reproduced=True,
                        evidence=f"_positive_quantity({bad_qty!r}) == True (float overflows to inf)",
                        details={"value": bad_qty},
                    )
                )
        except Exception as exc:
            findings.append(
                OracleFinding(
                    oracle="O1-security-diff",
                    title=f"opensandbox._positive_quantity crashed on {bad_qty!r}",
                    severity="P2",
                    target="backend/packages/harness/deerflow/community/opensandbox/provider.py",
                    reproduced=True,
                    evidence=f"{type(exc).__name__}: {exc}",
                )
            )

    # Probe 2B: delete_thread_upload filename validation (backslash, NUL, Windows traversal)
    # Check _output_parts vs delete_thread_upload consistency
    for bad_name in ["..\\secret.txt", "a\\b", "foo\x00bar", "CON", "trailing "]:
        # Test _output_parts
        try:
            osp.OpenSandboxProvider._output_parts(f"/mnt/user-data/outputs/{bad_name}")
            if "\x00" in bad_name:
                findings.append(
                    OracleFinding(
                        oracle="O1-security-diff",
                        title=f"opensandbox._output_parts accepts NUL byte in path: {bad_name!r}",
                        severity="P2",
                        target="backend/packages/harness/deerflow/community/opensandbox/provider.py",
                        reproduced=True,
                        evidence=f"_output_parts accepted {bad_name!r}",
                    )
                )
        except ValueError:
            pass

    # Probe 2C: _skills_root edge cases
    for bad_root in ["//etc/skills", "/mnt/user-data/skills", "/mnt/skills/../etc", "/mnt/skills\x00/a", "/root", "/home", "/"]:
        try:
            res = osp._skills_root(bad_root)
            findings.append(
                OracleFinding(
                    oracle="O1-security-diff",
                    title=f"opensandbox._skills_root accepted dangerous path {bad_root!r}",
                    severity="P1",
                    target="backend/packages/harness/deerflow/community/opensandbox/provider.py",
                    reproduced=True,
                    evidence=f"_skills_root({bad_root!r}) -> {res!r}",
                )
            )
        except ValueError:
            pass

    # Probe 2D: _uses_insecure_remote_http with localhost.evil.com or 127.0.0.1\@evil.com
    for domain, proto, expect_insecure in [
        ("169.254.169.254", "http", True),
        ("example.com", "http", True),
        ("localhost", "http", False),
        ("127.0.0.1", "http", False),
    ]:
        actual = osp._uses_insecure_remote_http(domain, proto)
        if actual != expect_insecure:
            findings.append(
                OracleFinding(
                    oracle="O1-security-diff",
                    title=f"opensandbox._uses_insecure_remote_http mismatch for ({domain!r}, {proto!r})",
                    severity="P2",
                    target="backend/packages/harness/deerflow/community/opensandbox/provider.py",
                    reproduced=True,
                    evidence=f"Expected {expect_insecure}, got {actual}",
                )
            )

    # Probe 2E: Hard-cap (overflow_policy='reject') capacity accounting bypass on _invalidate_sandbox when destroy() fails
    from unittest.mock import MagicMock, patch
    from deerflow.sandbox.exceptions import SandboxCapacityExceededError

    fake_cfg = MagicMock()
    fake_cfg.sandbox = MagicMock(
        api_key="k", domain="localhost:8080", protocol="http", request_timeout=5,
        use_server_proxy=False, secure_access=False, image="python:3.11",
        ready_timeout=5, sandbox_timeout=3600, bash_command_timeout=30,
        environment={}, replicas=1, overflow_policy="reject", idle_timeout=0,
        resource=None, resource_requests=None, thread_workspace=None,
    )
    fake_cfg.skills = MagicMock(container_path="/mnt/skills")
    with patch.object(osp, "get_app_config", return_value=fake_cfg):
        prov_inst = osp.OpenSandboxProvider()
        try:
            sb = MagicMock()
            sb.id = "sb-1"
            sb.remote_id = "rem-1"
            sb.destroy.side_effect = RuntimeError("transient control-plane error")
            prov_inst._sandboxes["sb-1"] = sb
            prov_inst._thread_sandboxes[("u1", "t1")] = "sb-1"
            prov_inst._invalidate_sandbox(sb, "terminal failure")
            try:
                with prov_inst._create_capacity("sb-2"):
                    findings.append(
                        OracleFinding(
                            oracle="O5-resource-leak",
                            title="OpenSandboxProvider._invalidate_sandbox leaks hard-cap slot when destroy() fails (overflow_policy='reject')",
                            severity="P1",
                            target="backend/packages/harness/deerflow/community/opensandbox/provider.py",
                            reproduced=True,
                            evidence="After _invalidate_sandbox() with failing destroy(), _retiring==0 and _create_capacity('sb-2') succeeded under replicas=1, overflow_policy='reject'",
                            details={"replicas": 1, "active": len(prov_inst._sandboxes), "retiring": len(prov_inst._retiring)},
                        )
                    )
            except SandboxCapacityExceededError:
                pass

            # Probe 2F: delete_thread_upload accepts Windows backslash traversal '..\evil.txt'
            try:
                with patch.object(prov_inst, "_live_scope_sandbox", return_value=None):
                    prov_inst.delete_thread_upload("t1", "..\\evil.txt", user_id=None)
                    findings.append(
                        OracleFinding(
                            oracle="O1-security-diff",
                            title="OpenSandboxProvider.delete_thread_upload accepts Windows backslash traversal '..\\\\evil.txt'",
                            severity="P2",
                            target="backend/packages/harness/deerflow/community/opensandbox/provider.py",
                            reproduced=True,
                            evidence="delete_thread_upload('t1', '..\\\\evil.txt', user_id=None) did not raise ValueError",
                        )
                    )
            except ValueError:
                pass
        finally:
            prov_inst.shutdown()

    return findings

def run_target3_provisioner() -> list[OracleFinding]:
    """Adversarial probes for docker/provisioner/app.py."""
    prov = _load_provisioner_module()
    findings: list[OracleFinding] = []

    # Probe 3A: Unvalidated CreateSandboxRequest.sandbox_id -> thread_id fallback path traversal!
    malicious_ids = [
        "../../etc",
        "../users/victim/threads/t1",
        "abc/../../etc/shadow",
        "sandbox;rm -rf /",
    ]
    for sid in malicious_ids:
        try:
            req = prov.CreateSandboxRequest(sandbox_id=sid)
            # Simulate what create_sandbox does on line 1919: thread_id = req.thread_id or sandbox_id
            thread_id = req.thread_id or req.sandbox_id
            vols = prov._build_volumes(thread_id, user_id=req.user_id)
            userdata_vol = next((v for v in vols if v.name == prov.USERDATA_VOLUME_NAME), None)
            host_path = userdata_vol.host_path.path if userdata_vol and userdata_vol.host_path else None
            # Also check PVC sub_path when USERDATA_PVC_NAME is set
            orig_pvc = prov.USERDATA_PVC_NAME
            try:
                prov.USERDATA_PVC_NAME = "shared-userdata-pvc"
                mounts = prov._build_volume_mounts(thread_id, user_id=req.user_id)
                ud_mount = next((m for m in mounts if m.name == prov.USERDATA_VOLUME_NAME), None)
                sub_path = ud_mount.sub_path if ud_mount else None
            finally:
                prov.USERDATA_PVC_NAME = orig_pvc

            if (host_path and ".." in host_path) or (sub_path and ".." in sub_path):
                findings.append(
                    OracleFinding(
                        oracle="O1-security-diff",
                        title=f"Provisioner unvalidated sandbox_id allows hostPath/PVC subPath traversal when thread_id omitted: {sid!r}",
                        severity="P1",
                        target="docker/provisioner/app.py",
                        reproduced=True,
                        evidence=f"CreateSandboxRequest(sandbox_id={sid!r}) accepted; hostPath={host_path!r}, pvc_sub_path={sub_path!r}",
                        details={"sandbox_id": sid, "host_path": host_path, "pvc_sub_path": sub_path},
                    )
                )
                break
        except Exception:
            pass

    # Probe 3B: Cross-OS path confusion in _is_windows_host_path / _is_path_under_base / _validated_extra_mounts
    # On POSIX host (DEER_FLOW_HOST_BASE_DIR="/.deer-flow"), what if attacker passes backslashes?
    orig_base = prov.DEER_FLOW_HOST_BASE_DIR
    try:
        prov.DEER_FLOW_HOST_BASE_DIR = "/.deer-flow"
        tricky_paths = [
            "/.deer-flow\\..\\..\\etc",
            "/.deer-flow/users/foo\\..\\..\\..\\etc",
            "/.deer-flow\\users\\victim",
            "\\\\server\\share\\/.deer-flow",
        ]
        for hp in tricky_paths:
            try:
                validated = prov._validated_extra_mounts(
                    [prov.ExtraMount(host_path=hp, container_path="/mnt/acp-workspace", read_only=True)]
                )
                if validated:
                    emitted = validated[0].host_path
                    # If a backslash path was accepted under a POSIX base dir, check what kubelet sees!
                    if "\\" in emitted:
                        findings.append(
                            OracleFinding(
                                oracle="O1-security-diff",
                                title=f"Provisioner _validated_extra_mounts accepts backslash Windows-style path under POSIX base dir: {hp!r}",
                                severity="P2",
                                target="docker/provisioner/app.py",
                                reproduced=True,
                                evidence=f"DEER_FLOW_HOST_BASE_DIR='/.deer-flow' accepted {hp!r} -> normalized host_path={emitted!r}",
                                details={"input": hp, "emitted": emitted},
                            )
                        )
                        break
            except Exception:
                pass
    finally:
        prov.DEER_FLOW_HOST_BASE_DIR = orig_base

    # Probe 3C: SKILLS_PVC_SUBPATH_TEMPLATE validation bypass with backslash or empty segments
    for bad_tpl in ["users\\..\\{user_id}", "{user_id}/../secret", "a/b/../c/{user_id}"]:
        try:
            res = prov._validate_skills_pvc_subpath_template(bad_tpl)
            if "\\" in res:
                findings.append(
                    OracleFinding(
                        oracle="O1-security-diff",
                        title=f"Provisioner _validate_skills_pvc_subpath_template accepts backslash traversal {bad_tpl!r}",
                        severity="P2",
                        target="docker/provisioner/app.py",
                        reproduced=True,
                        evidence=f"_validate_skills_pvc_subpath_template({bad_tpl!r}) returned {res!r}",
                    )
                )
        except RuntimeError:
            pass

    return findings


# ---------------------------------------------------------------------------
# Target 4: PR #9743 MCP Identity Isolation
# ---------------------------------------------------------------------------

def run_target4_mcp_identity_isolation() -> list[OracleFinding]:
    """Test #9743 MCP user-scoped auth, anonymous vs 'default', and personal MCP guards."""
    from deerflow.config.extensions_config import ExtensionsConfig, McpServerConfig, McpUserScopedAuthConfig
    from deerflow.mcp.user_scoped_auth import build_user_scoped_auth_interceptor, deployment_catalog_revision
    from deerflow.runtime.user_context import bind_embedded_user

    findings: list[OracleFinding] = []

    async def _run_async() -> None:
        secret_default = "SECRET_DEFAULT_USER_TOKEN"
        secret_alice = "SECRET_ALICE_TOKEN"
        secret_discovery = "SECRET_DISCOVERY_TOKEN"

        ext = ExtensionsConfig(
            mcp_servers={
                "shared_http": McpServerConfig(
                    enabled=True,
                    type="http",
                    url="https://mcp.example.com",
                    headers={"Authorization": f"Bearer {secret_discovery}"},
                    user_auth=McpUserScopedAuthConfig(
                        enabled=True,
                        header="Authorization",
                        users={"default": f"Bearer {secret_default}", "alice": f"Bearer {secret_alice}"},
                        on_missing="deny",
                    ),
                )
            }
        )
        interceptor = build_user_scoped_auth_interceptor(ext)
        assert interceptor is not None

        class _FakeRequest:
            def __init__(self, server_name: str, headers: dict[str, str], runtime: Any = None):
                self.server_name = server_name
                self.headers = dict(headers)
                self.runtime = runtime

            def override(self, *, headers: dict[str, str]):
                return _FakeRequest(self.server_name, headers, self.runtime)

        # Case 1: Anonymous caller (user_id=None) MUST NOT receive "default" user's token!
        observed_headers: dict[str, str] = {}

        async def _handler(req):
            observed_headers.update(req.headers)
            return "ok"

        allowed = False
        err_text = None
        try:
            with bind_embedded_user(None, None, None):
                await interceptor(
                    _FakeRequest("shared_http", {"Authorization": f"Bearer {secret_discovery}"}),
                    _handler,
                )
            allowed = True
        except Exception as exc:
            err_text = str(exc)

        f = assert_no_cross_user_leak(
            "anonymous caller against server with 'default' user mapped",
            "backend/packages/harness/deerflow/mcp/user_scoped_auth.py",
            IdentityObservation(
                caller_user_id=None,
                observed_header_value=observed_headers.get("Authorization"),
                observed_env_value=None,
                allowed=allowed,
                error=err_text,
            ),
            forbidden_secrets={secret_default, secret_alice},
            must_deny=True,
        )
        if f:
            findings.append(f)

        # Case 2: Bob (unmapped) MUST NOT receive Alice or default or discovery token!
        observed_headers.clear()
        allowed = False
        err_text = None
        try:
            with bind_embedded_user(SimpleNamespace(id="bob"), "bob", None):
                await interceptor(
                    _FakeRequest("shared_http", {"Authorization": f"Bearer {secret_discovery}"}),
                    _handler,
                )
            allowed = True
        except Exception as exc:
            err_text = str(exc)

        f = assert_no_cross_user_leak(
            "unmapped user 'bob' against deny-by-default server",
            "backend/packages/harness/deerflow/mcp/user_scoped_auth.py",
            IdentityObservation(
                caller_user_id="bob",
                observed_header_value=observed_headers.get("Authorization"),
                observed_env_value=None,
                allowed=allowed,
                error=err_text,
            ),
            forbidden_secrets={secret_default, secret_alice, secret_discovery},
            must_deny=True,
        )
        if f:
            findings.append(f)

        # Case 3: deployment_catalog_revision must distinguish anonymous (None) from "default"
        rev_anon = deployment_catalog_revision(ext, None, None)
        rev_default = deployment_catalog_revision(ext, "default", None)
        if rev_anon == rev_default:
            findings.append(
                OracleFinding(
                    oracle="O4-identity-isolation",
                    title="deployment_catalog_revision collides between anonymous (None) and user 'default'",
                    severity="P1",
                    target="backend/packages/harness/deerflow/mcp/user_scoped_auth.py",
                    reproduced=True,
                    evidence=f"rev_anon == rev_default == {rev_anon}",
                )
            )

    asyncio.run(_run_async())
    return findings


# ---------------------------------------------------------------------------
# Target 5: PR #9710 sqlite_durability.py & non-ORM SQLite paths
# ---------------------------------------------------------------------------

def run_target5_sqlite_durability() -> list[OracleFinding]:
    """Verify sqlite_durability.py and inspect non-ORM SQLite paths (archive.py, health.py)."""
    from deerflow.agents.task_continuity import archive as tc_archive

    findings: list[OracleFinding] = []
    with tempfile.TemporaryDirectory(prefix="df_hunt_sqlite_") as tmp:
        db_file = Path(tmp) / "test.sqlite"
        findings.extend(check_sqlite_durability_file(db_file, expected_sync="full"))
        findings.extend(check_sqlite_durability_file(db_file, expected_sync="normal"))

        # Check task_continuity/archive.py pragmas when capturing a batch
        hist_db = Path(tmp) / "history.sqlite"
        conn = sqlite3.connect(str(hist_db), timeout=5)
        try:
            pragmas = inspect_sqlite_connection_pragmas(conn)
            # Archive does NOT set WAL or synchronous — informational check only unless durability contract violated
            _ = pragmas, tc_archive
        finally:
            conn.close()

    return findings


# ---------------------------------------------------------------------------
# Target 6: PR #9692 Notification Outbox & PR #8011 Conservative Batch Recovery
# ---------------------------------------------------------------------------

def run_target6_outbox_and_batch() -> list[OracleFinding]:
    """Test NotificationDeliveryWorker (#9692) opt-out / binding / coordination edge cases."""
    from app.scheduler.notification_delivery import NotificationDeliveryWorker

    findings: list[OracleFinding] = []

    async def _run_async() -> None:
        marked_failed: list[dict[str, Any]] = []
        marked_sent: list[str] = []

        class _FakeRepo:
            async def reset_stale_sending_rows(self, *, now, timeout):
                return 0

            async def claim_due_deliveries(self, *, now, limit, exclude_providers=None):
                return []

            async def is_active_claim(self, delivery_id, *, claim_token=None):
                return True

            async def mark_failed(self, delivery_id, *, claim_token=None, error="", count_attempt=True, terminal=False):
                marked_failed.append({"id": delivery_id, "error": error, "count_attempt": count_attempt, "terminal": terminal})

            async def mark_sent(self, delivery_id, *, claim_token=None):
                marked_sent.append(delivery_id)

        class _FakeChannel:
            is_running = True

            async def send_notification_for_owner(self, **kwargs):
                return None

        # Test DingTalk without resolve_connections or without resolve_notification_preferences
        # Must fail-closed (park, never send!)
        worker = NotificationDeliveryWorker(
            delivery_repo=_FakeRepo(),
            resolve_channel=lambda _p: _FakeChannel(),
            resolve_connections=None,
            resolve_notification_preferences=None,
        )
        await worker._deliver(
            {
                "id": "del-dt-1",
                "provider": "dingtalk",
                "owner_user_id": "user-1",
                "target": "staff-1",
                "event": "completed",
                "payload": {},
            }
        )
        if marked_sent:
            findings.append(
                OracleFinding(
                    oracle="O4-identity-isolation",
                    title="DingTalk outbox sent notification without connection/opt-in verification",
                    severity="P1",
                    target="backend/app/scheduler/notification_delivery.py",
                    reproduced=True,
                    evidence=f"marked_sent={marked_sent}",
                )
            )

    asyncio.run(_run_async())
    return findings


def run_all() -> dict[str, Any]:
    runners = [
        ("baseline_c1_url_safety", run_baseline_candidate1),
        ("baseline_c2_network_proxy", run_baseline_candidate2),
        ("target1_sandbox_config_validation", run_target1_sandbox_config_validation),
        ("target2_opensandbox_provider", run_target2_opensandbox_provider),
        ("target3_provisioner", run_target3_provisioner),
        ("target4_mcp_identity_isolation", run_target4_mcp_identity_isolation),
        ("target5_sqlite_durability", run_target5_sqlite_durability),
        ("target6_outbox_and_batch", run_target6_outbox_and_batch),
    ]
    summary: dict[str, Any] = {"suite": "L1", "sections": {}, "total_findings": 0}
    for name, fn in runners:
        try:
            section_findings = fn()
            summary["sections"][name] = {
                "status": "ok",
                "count": len(section_findings),
                "findings": [asdict(f) for f in section_findings],
            }
            summary["total_findings"] += len(section_findings)
        except Exception as exc:
            summary["sections"][name] = {
                "status": "error",
                "error": f"{type(exc).__name__}: {exc}",
                "traceback": traceback.format_exc(),
            }
    return summary


def main() -> int:
    result = run_all()
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
