# DeerFlow live bug-hunt harness (2026-11-28)

Investigation harness only; never part of an upstream PR. It drives a real
Gateway over HTTP/SSE with either the real relay or a scripted fake model.
No secrets live here: keys are read at runtime from the owner's `.env`.

| File | Purpose |
| --- | --- |
| `llm_proxy.py` | OpenAI-compatible proxy: `/real/*` relays to the Ark endpoint (client `Authorization` passed through), `/fake/chat/completions` is a scripted model driven by `[[fake:steps=...]]`; fault injection via `POST /admin/rules`; per-call log at `GET /admin/log` |
| `make_config.py` | Builds an isolated config from the owner's `config.yaml` (adds `hunt-economy`, `hunt-pro`, `hunt-fake`; local or AIO sandbox) |
| `gateway.sh` | Starts an isolated Gateway (`<workdir> <port>`), Langfuse tag `env:$HUNT_TAG` via `DEER_FLOW_ENV` |
| `dfapi.py` | Gateway client: register, threads, uploads, runs, SSE, join, cancel |
| `fake_suite.py` | Fake-model invariants: usage accounting, cancel/rollback, multitask, join/reconnect, model faults, load + RSS |
| `crash_suite.py` | SIGKILL the Gateway mid-run and check orphan recovery; cancel a lead run with busy subagents |
| `real_suite.py` | Real-model long tasks: data pipeline, subagents, compaction, big outputs, uploads |
| `wait_disconnect.py` | Finding 1 repro: client disconnect on `/runs/wait` vs `/runs/stream` |
| `mini_disc.py`, `mini_disc2.py` | Finding 1 root cause: `request.is_disconnected()` behind `BaseHTTPMiddleware` |
| `compaction_fake.py`, `compaction_stats.py` | Finding 2: deterministic compaction thrash probe and per-kind call breakdown |
| `batch_usage.py`, `regen_suite.py`, `queued_attach.py`, `delete_active.py`, `dead_sandbox.py`, `mcp_suite.py`, `mcp_probe_server.py` | Other probes (all passed or by design; see report) |
| `lf.py`, `lf_analyze.py` | Langfuse public API reader (v2 observations by session) and trace analyzer |
| `traces/` | Exported evidence (Langfuse observations without io, run facts, logs); secrets stripped |
| `REPORT-2026-11-28.md` | The report |

Typical setup (outside the repo tree, never inside it):

```bash
W=/Users/zwx/LearnSpace/deerflow-eval/hunt-1128   # Docker Desktop cannot bind-mount /private/tmp
backend/.venv/bin/python hunt/make_config.py /Users/zwx/LearnSpace/deer-flow/config.yaml $W/config.yaml --sandbox aio
backend/.venv/bin/python hunt/llm_proxy.py --port 8199 &
hunt/gateway.sh $W 8101 &                      # traced; HUNT_TRACING=false for fake-only gateways
cd hunt && ../backend/.venv/bin/python fake_suite.py usage cancel multitask join faults
```

Pitfalls met on this run: restarting the proxy cuts in-flight real calls; two
Gateways sharing one AIO container prefix adopt and destroy each other's
sandboxes (memory ownership store); the proxy must request
`Accept-Encoding: identity` or non-streaming calls (memory, title, summary)
break on gzip bytes.
