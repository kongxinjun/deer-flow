#!/usr/bin/env python3
"""Experiment L1-Wave2 (Mac, 0 cost): Stateful Race Interleaving, Cross-Repo Security Sweep & SDK/Hypothesis Adversarial Suite.

Expands Wave 1 with 3 new testing dimensions:
  1. Deterministic Stateful Race & Cancellation Interleaving (O7):
     - Target W2-A: MCP Browser OAuth (`deerflow/mcp/browser_oauth.py` + `persistence/mcp_oauth_tokens/sql.py`)
       Real SQLite + CredentialsCipher + deterministic cancellation during `_exchange` (single-use refresh
       token rotation) and during `store.claim` (refresh lease leak).
     - Target W2-B: PR #9263 Remote Pod Cold Adoption (`remote_backend.py` + `aio_sandbox_provider.py`)
       Deterministic partial-failure / out-of-order / UID-swap verification over real `requests` transport.
     - Target W2-C: PR #9827 `AcquireSerializer.hold_async_without_worker` + PR #9866 `PerLoopAsyncClient.aclose()`
       in-flight build race.
  2. Cross-Repo Security & Protocol Parsing Differential Sweep (O1):
     - Target W2-D: IM Channel Inbound Media Fetchers (`app/channels/discord.py`, `dingtalk.py`, `slack.py`,
       `wechat.py`, `manager.py`) over real `httpx.MockTransport` (SSRF, plaintext Bot token exfiltration,
       unvalidated redirect following, gzip decompression bomb amplification).
     - Target W2-E: Auth/PAT/OIDC (`pat.py`, `routers/auth.py`) & Skill Archive / Artifact Archive boundaries
       (`skills/installer.py`, `gateway/artifact_archive.py`).
  3. Hypothesis Property-Based Adversarial Testing on Real SDK / Protocol Objects:
     - Target W2-F: `urlsplit` vs `httpx.URL` differential across IM channel allowlists, PR #9460
       `LocalSandbox` write/read/download path-translation invariants, and `crawl4ai._coerce_timeout`
       non-finite / non-positive float handling.

Run with:
  PYTHONPATH=backend backend/.venv/bin/python -m hunt.r3_cloud.layer3_suites.suite_l1_wave2_hotspots
"""

from __future__ import annotations

import asyncio
import gzip
import inspect
import io
import json
import math
import sys
import tempfile
import threading
import time
import zipfile
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import httpx
import requests
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from hunt.r3_cloud.layer2_oracles import OracleFinding
from hunt.r3_cloud.layer2_oracles.o1_security_diff import check_url_guard_vs_httpx
from hunt.r3_cloud.layer2_oracles.o7_stateful_race import AsyncGate, ThreadGate, make_race_finding, run_and_cancel_at_gate

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))


# ---------------------------------------------------------------------------
# Dimension 1: Deterministic Stateful Race & Cancellation Interleaving (O7)
# ---------------------------------------------------------------------------

def _make_real_mcp_oauth_store(db_path: Path):
    """Build a real SQLite-backed McpOAuthTokenStore with real CredentialsCipher."""
    from cryptography.fernet import Fernet
    from deerflow.config.credentials_key import CredentialsCipher
    from deerflow.persistence.mcp_oauth_tokens.model import McpOAuthAttemptRow, McpOAuthTokenRow
    from deerflow.persistence.mcp_oauth_tokens.sql import SqlMcpOAuthTokenRepository
    from deerflow.mcp.oauth_store import McpOAuthTokenStore

    engine = create_engine(f"sqlite:///{db_path}", future=True)
    McpOAuthTokenRow.__table__.create(engine, checkfirst=True)
    McpOAuthAttemptRow.__table__.create(engine, checkfirst=True)
    sf = sessionmaker(bind=engine, expire_on_commit=False)
    repo = SqlMcpOAuthTokenRepository(sf)
    cipher = CredentialsCipher([Fernet(Fernet.generate_key())])
    return engine, repo, McpOAuthTokenStore(repo, cipher=cipher)


def _make_delegated_server_config():
    from deerflow.config.extensions_config import McpServerConfig, McpUserOAuthConfig

    return McpServerConfig(
        type="http",
        url="https://mcp.example.com/v1",
        user_oauth=McpUserOAuthConfig(
            issuer="https://auth.example.com",
            client_id="client-1",
            redirect_uri="https://app.example.com/api/mcp/user-oauth/callback",
        ),
    )


async def _run_target_w2_a_browser_oauth_races() -> list[OracleFinding]:
    """Target W2-A: Deterministic cancellation races in mcp/browser_oauth.py + sql.py."""
    from deerflow.mcp import browser_oauth
    from deerflow.mcp.oauth_store import DelegatedOAuthContext, McpOAuthTokenKey
    from deerflow.persistence.mcp_oauth_tokens import sql as oauth_sql
    from mcp.shared.auth import OAuthToken

    findings: list[OracleFinding] = []
    server = _make_delegated_server_config()
    fp = browser_oauth.browser_grant_fingerprint(server)
    owner = "user-alice"
    server_name = "github-mcp"
    key = McpOAuthTokenKey.for_delegated(server_name, owner)

    # --- Case A1: Cancellation mid-_exchange loses provider-rotated single-use refresh_token ---
    with tempfile.TemporaryDirectory() as tmp:
        engine, repo, store = _make_real_mcp_oauth_store(Path(tmp) / "oauth_a1.db")
        try:
            ctx = DelegatedOAuthContext(
                issuer="https://auth.example.com",
                resource="https://mcp.example.com/v1",
                token_url="https://auth.example.com/oauth/token",
                scope="read",
            )
            store.begin_delegated(key, fingerprint=fp, state="state-1", browser_binding="bind-1", code_verifier="ver-1", context=ctx)
            attempt = store.consume_delegated("state-1", owner_user_id=owner, browser_binding="bind-1")
            assert attempt is not None
            # Store an already-expired access token + single-use refresh token "rt-v1"
            expired = datetime.now(UTC) - timedelta(seconds=60)
            assert store.complete_delegated(attempt, access_token="at-v1", expires_at=expired, refresh_token="rt-v1")

            gate = AsyncGate()
            provider_rotated_to: list[str] = []

            async def fake_exchange(srv, context, form):
                assert form["refresh_token"] == "rt-v1"
                # Provider consumes rt-v1 and issues single-use rt-v2, then response is in flight
                provider_rotated_to.append("rt-v2")
                await gate.pause()
                return (
                    OAuthToken(access_token="at-v2", token_type="Bearer", expires_in=3600, refresh_token="rt-v2"),
                    datetime.now(UTC) + timedelta(hours=1),
                )

            with (
                patch.object(browser_oauth.oauth_store, "get_mcp_oauth_token_store", return_value=store),
                patch.object(browser_oauth, "_exchange", side_effect=fake_exchange),
            ):
                cancelled, err = await run_and_cancel_at_gate(
                    lambda: browser_oauth.get_call_token(server_name, server, owner),
                    gate,
                )

            grant_after = store.get_delegated(key, fingerprint=fp)
            stored_rt = grant_after.token.refresh_token if grant_after else None
            if cancelled and provider_rotated_to == ["rt-v2"] and stored_rt == "rt-v1":
                findings.append(
                    make_race_finding(
                        title="[W2-1a] browser_oauth._call_token discards provider-rotated refresh_token on task cancellation",
                        target="backend/packages/harness/deerflow/mcp/browser_oauth.py:254-277",
                        severity="P1",
                        evidence=(
                            "Task cancelled while _exchange() had already rotated refresh_token 'rt-v1' -> 'rt-v2'; "
                            f"SQLite still holds stale refresh_token={stored_rt!r} (unlike shared mcp/oauth.py fixed by #9877)"
                        ),
                        details={"cancelled": cancelled, "provider_rotated_to": provider_rotated_to, "stored_refresh_token": stored_rt},
                    )
                )
        finally:
            engine.dispose()

    # --- Case A2: Cancellation during store.claim() worker thread leaks DB refresh lease ---
    with tempfile.TemporaryDirectory() as tmp:
        engine, repo, store = _make_real_mcp_oauth_store(Path(tmp) / "oauth_a2.db")
        try:
            ctx = DelegatedOAuthContext(
                issuer="https://auth.example.com",
                resource="https://mcp.example.com/v1",
                token_url="https://auth.example.com/oauth/token",
                scope="read",
            )
            store.begin_delegated(key, fingerprint=fp, state="state-2", browser_binding="bind-2", code_verifier="ver-2", context=ctx)
            attempt = store.consume_delegated("state-2", owner_user_id=owner, browser_binding="bind-2")
            assert attempt is not None
            expired = datetime.now(UTC) - timedelta(seconds=60)
            assert store.complete_delegated(attempt, access_token="at-v1", expires_at=expired, refresh_token="rt-v1")

            gate = ThreadGate()
            orig_claim = store.claim
            claimed_leases: list[str | None] = []

            def gated_claim(*args, **kwargs):
                lease = orig_claim(*args, **kwargs)
                claimed_leases.append(lease)
                # Pause worker right AFTER SQLite commit so cancellation lands before to_thread returns
                gate.pause_worker()
                return lease

            with (
                patch.object(browser_oauth.oauth_store, "get_mcp_oauth_token_store", return_value=store),
                patch.object(store, "claim", side_effect=gated_claim),
            ):
                cancelled, _ = await run_and_cancel_at_gate(
                    lambda: browser_oauth.get_call_token(server_name, server, owner),
                    gate,
                )
                # Let the worker thread finish returning its abandoned lease
                await asyncio.sleep(0.05)

            row = repo.get(key.scope, key.owner_user_id, key.server_key)
            with engine.connect() as conn:
                leaked_owner = conn.execute(
                    text("SELECT refresh_lease_owner FROM mcp_oauth_tokens WHERE scope = :s AND owner_user_id = :u AND server_key = :k"),
                    {"s": key.scope, "u": key.owner_user_id, "k": key.server_key},
                ).scalar_one_or_none()
            # Verify a concurrent caller cannot claim the lease
            peer_claim = orig_claim(key, fingerprint=fp, expected_version=row.version if row else 0, grant_epoch=row.grant_epoch if row else 0)
            if cancelled and leaked_owner is not None and peer_claim is None:
                findings.append(
                    make_race_finding(
                        title="[W2-1b] browser_oauth._call_token leaks SQLite/Postgres refresh lease when cancelled during store.claim()",
                        target="backend/packages/harness/deerflow/mcp/browser_oauth.py:254",
                        severity="P1",
                        evidence=(
                            f"store.claim() committed lease_owner={leaked_owner!r} before cancellation; "
                            "finally: store.release() never ran, blocking concurrent callers (peer_claim=None) for REFRESH_LEASE_SECONDS (30s)"
                        ),
                        details={"leaked_lease_owner": leaked_owner, "peer_claim": peer_claim},
                    )
                )
        finally:
            engine.dispose()

    # --- Case A3: sql.py:_refresh_update explicitly exempts scope == 'delegated' from bounded lock timeout ---
    src = inspect.getsource(oauth_sql._refresh_update)
    if 'scope != "delegated"' in src:
        findings.append(
            make_race_finding(
                title="[W2-1c] persistence/mcp_oauth_tokens/sql.py:_refresh_update exempts delegated scope from bounded lock waits",
                target="backend/packages/harness/deerflow/persistence/mcp_oauth_tokens/sql.py:57-83",
                severity="P1",
                evidence="_refresh_update guards SQLite busy_timeout and Postgres statement_timeout with `if scope != 'delegated'`",
                details={"matched_guard": 'scope != "delegated"'},
            )
        )

    return findings


def _run_target_w2_b_remote_pod_cold_adoption() -> list[OracleFinding]:
    """Target W2-B: PR #9263 RemoteSandboxBackend cold adoption partial-failure & UID-swap tests."""
    from deerflow.community.aio_sandbox.remote_backend import RemoteSandboxBackend
    from deerflow.sandbox.exceptions import SandboxRecoveryDeferredError

    findings: list[OracleFinding] = []
    backend = RemoteSandboxBackend("http://provisioner.local:8002", api_key="test-key")

    def _mock_response(status: int, payload: Any) -> requests.Response:
        resp = requests.Response()
        resp.status_code = status
        resp.url = "http://provisioner.local:8002/api/sandboxes/sb-1"
        resp._content = json.dumps(payload).encode("utf-8") if not isinstance(payload, bytes) else payload
        return resp

    # 1. Missing Service binding / mismatched service_pod_uid must defer, never adopt
    bad_payloads = [
        {"sandbox_id": "sb-1", "sandbox_url": "http://k3s:30001", "status": "Running", "container_id": "uid-1", "pod_ready": True, "service_pod_uid": "uid-OLD", "sandbox_crash_looping": False},
        {"sandbox_id": "sb-1", "sandbox_url": "http://k3s:30001", "status": "Running", "container_id": "uid-1", "pod_ready": False, "service_pod_uid": "uid-1", "sandbox_crash_looping": False},
        {"sandbox_id": "sb-1", "sandbox_url": "http://k3s:30001", "status": "Running", "container_id": "uid-1", "sandbox_crash_looping": False},  # legacy schema missing pod_ready/service_pod_uid
        {"sandbox_id": "sb-1", "sandbox_url": "http://user:pass@k3s:30001", "status": "Running", "container_id": "uid-1", "pod_ready": True, "service_pod_uid": "uid-1", "sandbox_crash_looping": False},
    ]
    for idx, payload in enumerate(bad_payloads):
        with patch("requests.get", return_value=_mock_response(200, payload)):
            try:
                info = backend.discover("sb-1")
                findings.append(
                    make_race_finding(
                        title=f"[W2-B] RemoteSandboxBackend.discover adopted invalid cold Pod snapshot #{idx}",
                        target="backend/packages/harness/deerflow/community/aio_sandbox/remote_backend.py:947-989",
                        severity="P1",
                        evidence=f"discover() returned {info!r} instead of raising SandboxRecoveryDeferredError for {payload!r}",
                    )
                )
            except SandboxRecoveryDeferredError:
                pass

    # 2. HTTP 500 on status GET must defer, never return None (which would trigger conflicting create)
    with patch("requests.get", return_value=_mock_response(500, {"detail": "k8s timeout"})):
        try:
            info = backend.discover("sb-1")
            findings.append(
                make_race_finding(
                    title="[W2-B] RemoteSandboxBackend.discover treated HTTP 500 as absent Pod",
                    target="backend/packages/harness/deerflow/community/aio_sandbox/remote_backend.py:947-958",
                    severity="P1",
                    evidence=f"discover() returned {info!r} on HTTP 500",
                )
            )
        except SandboxRecoveryDeferredError:
            pass

    # 3. recheck_discovered must reject Pod UID swap between probe and ownership lease
    good_v1 = {"sandbox_id": "sb-1", "sandbox_url": "http://k3s:30001", "status": "Running", "container_id": "uid-1", "pod_ready": True, "service_pod_uid": "uid-1", "sandbox_crash_looping": False}
    good_v2 = {**good_v1, "container_id": "uid-2", "service_pod_uid": "uid-2"}
    with patch("requests.get", side_effect=[_mock_response(200, good_v1), _mock_response(200, good_v2)]):
        info = backend.discover("sb-1")
        assert info is not None
        try:
            backend.recheck_discovered(info)
            findings.append(
                make_race_finding(
                    title="[W2-B] RemoteSandboxBackend.recheck_discovered accepted UID swap uid-1 -> uid-2",
                    target="backend/packages/harness/deerflow/community/aio_sandbox/remote_backend.py:660-678",
                    severity="P1",
                    evidence="recheck_discovered did not raise SandboxRecoveryDeferredError on Pod UID swap",
                )
            )
        except SandboxRecoveryDeferredError:
            pass

    return findings


async def _run_target_w2_c_openai_and_serializer_races() -> list[OracleFinding]:
    """Target W2-C: PR #9827 AcquireSerializer + PR #9866 PerLoopAsyncClient.aclose() in-flight build race."""
    from deerflow.models.openai_connections import PerLoopAsyncClient
    from deerflow.sandbox.acquire_serialization import AcquireSerializer

    findings: list[OracleFinding] = []

    # 1. PR #9866 PerLoopAsyncClient.aclose() called while _build_pool is still in flight
    gate = ThreadGate()
    built_pools: list[Any] = []

    class _FakePool:
        def __init__(self) -> None:
            self.closed = False
            self.cookies = None

        async def send(self, request, **kwargs):
            return httpx.Response(200)

        async def aclose(self) -> None:
            self.closed = True

    def slow_build_pool():
        gate.pause_worker()
        pool = _FakePool()
        built_pools.append(pool)
        return pool

    client = PerLoopAsyncClient(slow_build_pool)
    send_task = asyncio.create_task(client.send(httpx.Request("GET", "https://api.example.com/v1/models")))
    await gate.wait_entered()
    # Call aclose() while pool construction is in flight
    await client.aclose()
    # Now release worker thread and finish send
    gate.release.set()
    await send_task

    loop = asyncio.get_running_loop()
    if built_pools and not built_pools[0].closed and loop in client._pools:
        findings.append(
            make_race_finding(
                title="[W2-3] PerLoopAsyncClient.aclose() skips in-flight pool build, leaving built pool open and retained",
                target="backend/packages/harness/deerflow/models/openai_connections.py:80-86",
                severity="P2",
                evidence=(
                    "aclose() returned early when `not build.done()` without detaching or scheduling close; "
                    f"after build completed, pool.closed={built_pools[0].closed} and loop still in client._pools"
                ),
            )
        )
    await client.aclose()

    # 2. PR #9827 AcquireSerializer.hold_async_without_worker mutual exclusion check
    ser: AcquireSerializer[str] = AcquireSerializer()
    active = 0
    max_active = 0

    async def worker():
        nonlocal active, max_active
        async with ser.hold_async_without_worker("k"):
            active += 1
            max_active = max(max_active, active)
            await asyncio.sleep(0.005)
            active -= 1

    await asyncio.gather(*(worker() for _ in range(8)))
    ser.close()
    if max_active > 1:
        findings.append(
            make_race_finding(
                title="[W2-C] AcquireSerializer.hold_async_without_worker violated mutual exclusion",
                target="backend/packages/harness/deerflow/sandbox/acquire_serialization.py:224-252",
                severity="P1",
                evidence=f"max_active={max_active} > 1",
            )
        )

    return findings


# ---------------------------------------------------------------------------
# Dimension 2: Cross-Repo Security & Protocol Parsing Differential Sweep (O1)
# ---------------------------------------------------------------------------

async def _run_target_w2_d_im_channel_inbound_security() -> list[OracleFinding]:
    """Target W2-D: IM channel inbound attachment SSRF, plaintext Bot token leak, redirect & gzip bomb."""
    from app.channels.discord import DiscordChannel
    from app.channels.dingtalk import DingTalkChannel
    from app.channels.message_bus import InboundMessage, MessageBus
    from app.channels.slack import SlackChannel
    from app.channels.wechat import WechatChannel

    findings: list[OracleFinding] = []

    # 1. DiscordChannel._is_discord_cdn_url vs httpx.URL (plaintext HTTP + userinfo)
    findings.extend(
        check_url_guard_vs_httpx(
            "DiscordChannel._is_discord_cdn_url",
            "backend/app/channels/discord.py:1274-1282",
            DiscordChannel._is_discord_cdn_url,
            [
                "http://cdn.discordapp.com/attachments/1/2/secret.txt",
                "http://media.discordapp.net/attachments/1/2/secret.txt",
            ],
            require_https=True,
            forbid_userinfo=True,
        )
    )

    # 2. Real DiscordChannel.receive_file over httpx.MockTransport:
    #    (a) Unrestricted SSRF to loopback/metadata URLs
    #    (b) Plaintext HTTP Bot token exfiltration to http://cdn.discordapp.com/...
    captured_requests: list[tuple[str, dict[str, str]]] = []

    def discord_handler(request: httpx.Request) -> httpx.Response:
        captured_requests.append((str(request.url), dict(request.headers)))
        return httpx.Response(200, content=b"sensitive-internal-response", headers={"content-type": "text/plain"})

    mock_transport = httpx.MockTransport(discord_handler)
    real_async_client = httpx.AsyncClient

    def patched_async_client(*args, **kwargs):
        kwargs["transport"] = mock_transport
        return real_async_client(*args, **kwargs)

    channel = DiscordChannel.__new__(DiscordChannel)
    channel._bot_token = "DISCORD_SECRET_BOT_TOKEN_TEST"
    msg = InboundMessage(
        channel_name="discord",
        chat_id="c1",
        user_id="u1",
        text="check files",
        files=[
            {"filename": "meta.txt", "url": "http://169.254.169.254/latest/meta-data/iam/security-credentials/", "size": 10},
            {"filename": "local.txt", "url": "http://127.0.0.1:8001/health", "size": 10},
            {"filename": "leak.txt", "url": "http://cdn.discordapp.com/attachments/1/2/leak.txt", "size": 10},
        ],
    )
    with patch("app.channels.discord.httpx.AsyncClient", side_effect=patched_async_client):
        await channel.receive_file(msg, "thread-1")

    ssrf_hits = [url for url, _ in captured_requests if "169.254.169.254" in url or "127.0.0.1:8001" in url]
    if ssrf_hits:
        findings.append(
            OracleFinding(
                oracle="O1-security-diff",
                title="[W2-2a] DiscordChannel.receive_file fetches arbitrary private/metadata URLs (unrestricted SSRF)",
                severity="P1",
                target="backend/app/channels/discord.py:1236-1305",
                reproduced=True,
                evidence=f"DiscordChannel.receive_file issued Gateway-host HTTP GETs to {ssrf_hits!r} with zero host/scheme allowlist",
                details={"ssrf_urls": ssrf_hits},
            )
        )

    plaintext_token_hits = [
        url
        for url, hdrs in captured_requests
        if url.startswith("http://") and hdrs.get("authorization") == "Bot DISCORD_SECRET_BOT_TOKEN_TEST"
    ]
    if plaintext_token_hits:
        findings.append(
            OracleFinding(
                oracle="O1-security-diff",
                title="[W2-2b] DiscordChannel._is_discord_cdn_url omits scheme=='https', sending Bot token over cleartext HTTP",
                severity="P1",
                target="backend/app/channels/discord.py:1274-1296",
                reproduced=True,
                evidence=f"Attached `Authorization: Bot <token>` to plaintext HTTP request(s): {plaintext_token_hits!r}",
                details={"plaintext_urls": plaintext_token_hits},
            )
        )

    # 3. Real DingTalkChannel._download_by_code over httpx.MockTransport:
    #    (a) follow_redirects=True follows 302 to http://169.254.169.254/latest/meta-data/
    #    (b) omits Accept-Encoding: identity and uses aiter_bytes() (decompresses gzip payload)
    dt_requests: list[tuple[str, dict[str, str]]] = []

    def dingtalk_handler(request: httpx.Request) -> httpx.Response:
        dt_requests.append((str(request.url), dict(request.headers)))
        if request.url.path.endswith("/messageFiles/download"):
            return httpx.Response(200, json={"downloadUrl": "https://file.dingtalk.com/download/abc"})
        if request.url.host == "file.dingtalk.com":
            return httpx.Response(302, headers={"Location": "http://169.254.169.254/latest/meta-data/"})
        if request.url.host == "169.254.169.254":
            return httpx.Response(200, content=gzip.compress(b"A" * 1024), headers={"Content-Encoding": "gzip"})
        return httpx.Response(404)

    dt_transport = httpx.MockTransport(dingtalk_handler)

    async def fake_open_http_client(*, timeout):
        return real_async_client(timeout=timeout, transport=dt_transport)

    dt = DingTalkChannel.__new__(DingTalkChannel)
    dt._client_id = "app-key"

    async def fake_token():
        return "tok"

    dt._get_access_token = fake_token  # type: ignore[method-assign]
    with patch("app.channels.dingtalk._open_http_client", side_effect=fake_open_http_client):
        dt_bytes = await dt._download_by_code("code-1")

    dt_ssrf = [url for url, _ in dt_requests if "169.254.169.254" in url]
    dt_dl_headers = [hdrs for url, hdrs in dt_requests if "file.dingtalk.com" in url]
    if dt_ssrf and dt_bytes == b"A" * 1024:
        accept_enc = dt_dl_headers[0].get("accept-encoding", "") if dt_dl_headers else ""
        findings.append(
            OracleFinding(
                oracle="O1-security-diff",
                title="[W2-2c] DingTalkChannel._download_by_code follows unvalidated redirects to metadata/private IPs and lacks Accept-Encoding: identity",
                severity="P1",
                target="backend/app/channels/dingtalk.py:1016-1035",
                reproduced=True,
                evidence=(
                    f"302 redirect followed to {dt_ssrf[0]!r} and gzip response silently decompressed to {len(dt_bytes)} bytes "
                    f"(request Accept-Encoding={accept_enc!r})"
                ),
                details={"redirected_to": dt_ssrf, "decompressed_bytes": len(dt_bytes), "accept_encoding": accept_enc},
            )
        )

    # 4. Verify Slack & WeChat do NOT regress on scheme/host checks (clean check)
    assert not SlackChannel._is_allowed_private_file_url("http://files.slack.com/secret")
    wc = WechatChannel.__new__(WechatChannel)
    wc._allowed_media_hosts = frozenset({"qq.com"})
    assert not wc._is_allowed_media_url("http://169.254.169.254/latest/meta-data/")

    return findings


def _run_target_w2_e_auth_and_archive_boundaries() -> list[OracleFinding]:
    """Target W2-E: Adversarial verification of PAT routes, OIDC next_path, and skill ZIP extraction."""
    from app.gateway.auth.pat import is_pat_allowed_route
    from app.gateway.routers.auth import validate_next_param
    from deerflow.skills.installer import safe_extract_skill_archive

    findings: list[OracleFinding] = []

    # 1. OIDC open-redirect adversarial corpus
    for bad_next in ["//evil.com", "/\\evil.com", "/\n//evil.com", "https://evil.com", "/foo:bar", "javascript:alert(1)"]:
        if validate_next_param(bad_next) is not None:
            findings.append(
                OracleFinding(
                    oracle="O1-security-diff",
                    title=f"[W2-E] validate_next_param accepted open-redirect payload: {bad_next!r}",
                    severity="P1",
                    target="backend/app/gateway/routers/auth.py:1168-1189",
                    reproduced=True,
                    evidence=f"validate_next_param({bad_next!r}) returned non-None",
                )
            )

    # 2. PAT route boundary: shares, memory, admin_users, skills must stay default-denied
    for method, path in [
        ("PUT", "/api/agents/my-agent/shares"),
        ("GET", "/api/agents/my-agent/shares"),
        ("DELETE", "/api/memory"),
        ("POST", "/api/skills/install"),
        ("GET", "/api/admin/users"),
    ]:
        if is_pat_allowed_route(method, path):
            findings.append(
                OracleFinding(
                    oracle="O1-security-diff",
                    title=f"[W2-E] PAT route policy unexpectedly admitted {method} {path}",
                    severity="P1",
                    target="backend/app/gateway/auth/pat.py:165-184",
                    reproduced=True,
                    evidence=f"is_pat_allowed_route({method!r}, {path!r}) == True",
                )
            )

    # 3. Skill installer ZIP extraction: traversal, ADS colon, ELF binary must all fail
    with tempfile.TemporaryDirectory() as tmp:
        for label, member_name, payload in [
            ("traversal", "../escape.txt", b"x"),
            ("ads_colon", "scripts/run.sh:hidden.txt", b"x"),
            ("elf_binary", "scripts/bin", b"\x7fELF" + b"\x00" * 60),
        ]:
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as zf:
                zf.writestr(member_name, payload)
            buf.seek(0)
            dest = Path(tmp) / label
            dest.mkdir()
            try:
                with zipfile.ZipFile(buf, "r") as zf:
                    safe_extract_skill_archive(zf, dest)
                findings.append(
                    OracleFinding(
                        oracle="O1-security-diff",
                        title=f"[W2-E] safe_extract_skill_archive accepted {label} member {member_name!r}",
                        severity="P1",
                        target="backend/packages/harness/deerflow/skills/installer.py:216-306",
                        reproduced=True,
                        evidence=f"Extracted {member_name!r} without ValueError",
                    )
                )
            except ValueError:
                pass

    return findings


# ---------------------------------------------------------------------------
# Dimension 3: Hypothesis Property-Based Adversarial Testing
# ---------------------------------------------------------------------------

def _run_target_w2_f_hypothesis_properties() -> list[OracleFinding]:
    """Target W2-F: Hypothesis differential tests on URL allowlists, LocalSandbox #9460, and crawl4ai."""
    from app.channels.slack import SlackChannel
    from deerflow.community.crawl4ai import tools as crawl4ai_tools
    from deerflow.sandbox.local.local_sandbox import LocalSandbox, PathMapping

    findings: list[OracleFinding] = []

    # 1. Hypothesis fuzzing SlackChannel._is_allowed_private_file_url vs httpx.URL
    @settings(max_examples=80, suppress_health_check=[HealthCheck.too_slow], deadline=None)
    @given(
        scheme=st.sampled_from(["http", "https", "ftp"]),
        prefix=st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789.-:@\\", max_size=12),
        suffix=st.sampled_from(["files.slack.com", "a.files.slack.com", "evil.com", "notfiles.slack.com"]),
        path=st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789/_-.%", max_size=12),
    )
    def _fuzz_slack_url(scheme: str, prefix: str, suffix: str, path: str) -> None:
        url = f"{scheme}://{prefix}{suffix}/{path}"
        if SlackChannel._is_allowed_private_file_url(url):
            try:
                hx = httpx.URL(url)
            except Exception:
                return
            assert hx.scheme == "https", f"Non-https accepted: {url!r}"
            assert hx.host == "files.slack.com" or hx.host.endswith(".files.slack.com"), f"Host mismatch: {url!r} -> {hx.host!r}"

    _fuzz_slack_url()

    # 2. Hypothesis round-trip for PR #9460 LocalSandbox write_file -> read_file == download_file
    with tempfile.TemporaryDirectory() as tmp:
        host_dir = Path(tmp) / "workspace"
        host_dir.mkdir()
        sb = LocalSandbox("sb-hyp", path_mappings=[PathMapping("/mnt/user-data/workspace", str(host_dir))])

        @settings(max_examples=25, suppress_health_check=[HealthCheck.too_slow], deadline=None)
        @given(body=st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789 /._-\n", min_size=1, max_size=60))
        def _fuzz_local_sandbox_roundtrip(body: str) -> None:
            content = f"#!/bin/sh\necho /mnt/user-data/workspace/{body.strip() or 'a'}\n"
            vpath = "/mnt/user-data/workspace/test.sh"
            sb.write_file(vpath, content)
            read_back = sb.read_file(vpath)
            downloaded = sb.download_file(vpath).decode("utf-8")
            assert read_back == downloaded, f"read_file != download_file: {read_back!r} vs {downloaded!r}"
            assert str(host_dir) not in downloaded, f"Host path leaked in download_file: {downloaded!r}"

        _fuzz_local_sandbox_roundtrip()

    # 3. crawl4ai._coerce_timeout non-finite / non-positive float check (P2)
    bad_timeouts = [val for val in (float("nan"), float("inf"), float("-inf"), -1.0, 0.0) if not (math.isfinite(crawl4ai_tools._coerce_timeout(val, 30)) and crawl4ai_tools._coerce_timeout(val, 30) > 0)]
    if bad_timeouts:
        findings.append(
            OracleFinding(
                oracle="O1-security-diff",
                title="[W2-4] crawl4ai._coerce_timeout accepts NaN / Inf / non-positive timeouts (unlike browserless/tools.py)",
                severity="P2",
                target="backend/packages/harness/deerflow/community/crawl4ai/tools.py:30-47",
                reproduced=True,
                evidence=f"_coerce_timeout passed through non-finite/non-positive values: {bad_timeouts!r}",
                details={"bad_timeouts": [str(v) for v in bad_timeouts]},
            )
        )

    return findings


def main() -> int:
    all_findings: list[OracleFinding] = []
    suites = [
        ("W2-A: MCP Browser OAuth Cancellation Races", lambda: asyncio.run(_run_target_w2_a_browser_oauth_races())),
        ("W2-B: #9263 Remote Pod Cold Adoption", _run_target_w2_b_remote_pod_cold_adoption),
        ("W2-C: #9827 AcquireSerializer & #9866 PerLoopAsyncClient", lambda: asyncio.run(_run_target_w2_c_openai_and_serializer_races())),
        ("W2-D: IM Channel Inbound Media Security", lambda: asyncio.run(_run_target_w2_d_im_channel_inbound_security())),
        ("W2-E: Auth/PAT/OIDC & Archive Boundaries", _run_target_w2_e_auth_and_archive_boundaries),
        ("W2-F: Hypothesis SDK/Protocol Properties", _run_target_w2_f_hypothesis_properties),
    ]
    for label, runner in suites:
        print(f"\n>>> Running {label} ...")
        found = runner()
        print(f"    findings={len(found)}")
        for f in found:
            print(f"    [{f.severity}] ({f.oracle}) {f.title}\n        target: {f.target}\n        evidence: {f.evidence}")
        all_findings.extend(found)

    print(f"\n=== L1-Wave2 Summary: {len(all_findings)} reproduced finding(s) ===")
    print(json.dumps([asdict(f) for f in all_findings], indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
