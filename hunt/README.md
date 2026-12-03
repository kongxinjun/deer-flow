# DeerFlow × LightRAG seam harness

Cross-project probes for the read-only LightRAG retrieval tool
(`deerflow.community.lightrag`) against a **real** `lightrag-server`
(file storage) with a **deterministic fake LLM**. This directory is hunt
tooling only; it is not meant for upstream.

## Pieces

| File | Venv | Role |
| --- | --- | --- |
| `fake_openai.py` | LightRAG | OpenAI-compatible `/v1/chat/completions` + `/v1/embeddings`. Answers LightRAG's extraction, gleaning, keyword and summary prompts as a pure function of the prompt. Per-kind latency/failure via `POST /admin/config`, call log via `GET /admin/stats`, `POST /admin/reset`. |
| `lrserver.py` | any | `start`/`stop` a `lightrag-server` under `$HUNT_TMP/<name>` (default `/tmp/lrseam`), chat model = the fake, embeddings = fake trigram hash or, with `--real-embedding`, the doubao embedding from `~/.config/lightrag/ark.env` (read at runtime, passed through the child env only, never written or printed). `--exe` runs another install (P5), `--env K=V` adds server settings. |
| `corpus.py` | any | Deterministic needle corpus: each question has one needle sentence with a unique answer token placed at a seeded offset in a long handbook, plus two distractor notes, a near-duplicate draft without the value and long hub documents. |
| `ingest.py` | any | Insert a docs dir through `POST /documents/texts` and wait until the pipeline is idle. |
| `lrapi.py` | any | Thin REST helpers (insert, delete, wait, list, `/query/data`). |
| `seam.py` | DeerFlow | The DeerFlow chain: `_search(query, with_sources=True)` → `prune_sources` → `sources_from_messages`, plus the legacy text path and the raw client. Only settings resolution is replaced. |
| `p1_recall.py` | DeerFlow | P1: needle rank in the raw response vs. presence in the model text, under several budget configurations (incl. a query-window prototype). |
| `p2_citations.py` | DeerFlow | P2: delete / re-insert / rename / merge while querying; every token-bearing citation is checked against the version log. |
| `p3_names.py` | DeerFlow | P3: hostile document names through LightRAG and the DeerFlow chain; writes a frontend fixture. |
| `frontend/*.test.ts` | frontend | P3 rendering through the real Markdown pipeline. Copy into `frontend/tests/unit/` and run `python3 ../scripts/pnpm.py exec rstest run tests/unit/<file>` (fixture path in `P3_FIXTURE`); delete the copy afterwards. |
| `p4_latency.py` | DeerFlow | P4: `/query/data` latency percentiles while a fresh server ingests, per MAX_ASYNC and client concurrency; `--server-env` passes server settings. |
| `p5_compat.py` | DeerFlow | P5: same corpus and queries against several released `lightrag-server` installs and main; diffs envelope and field shapes. |

## Properties

- **P1 evidence is not lost**: the needle chunk LightRAG returns must reach the text DeerFlow hands to the model.
- **P2 citations are real**: every cited excerpt exists in LightRAG at query time, in a processed document, while documents are deleted/re-uploaded concurrently.
- **P3 citations stay distinct and render**: hostile file names must not make two documents look identical, lose sources in `prune_sources`/`sources_from_messages`, or break the frontend renderer.
- **P4 queries survive ingestion**: `/query/data` latency under bulk ingestion with a slow fake LLM vs DeerFlow's 30 s timeout; LLM calls per query.
- **P5 compatibility claim**: v1.4.9+ field shape across released versions and main.

## Run

```bash
DF=$PWD                                    # deer-flow checkout with this hunt/ dir
LR=/path/to/LightRAG                       # LightRAG checkout with `uv sync --extra api --extra test`
(cd backend && uv sync)                    # DeerFlow venv
python3 hunt/corpus.py --out /tmp/lrseam/corpus
$LR/.venv/bin/python hunt/fake_openai.py --port 18900 --vocab /tmp/lrseam/corpus/vocab.json &
$LR/.venv/bin/python hunt/lrserver.py start --name p1 --port 19621 --lightrag $LR [--real-embedding]
$LR/.venv/bin/python hunt/ingest.py --base http://127.0.0.1:19621 --docs /tmp/lrseam/corpus/docs
backend/.venv/bin/python hunt/p1_recall.py --base http://127.0.0.1:19621 --corpus /tmp/lrseam/corpus
$LR/.venv/bin/python hunt/lrserver.py stop --name p1
```

Older releases for P5: `uv venv /tmp/lrseam/venv-X && uv pip install --python /tmp/lrseam/venv-X/bin/python "lightrag-hku[api]==X"`.
Run each fake service instance on its own port when probes overlap
(`--fake-port`), because latency/failure settings are global per instance.

Each probe prints JSON to stdout and documents its own arguments. Stop the
fake service and every server when done; delete `/tmp/lrseam`.

## Phase 2: real LLM (`hunt/phase2/`)

Real chat model and embeddings, real DeerFlow lead agent, Langfuse traces.
Secrets are read at run time from `~/.config/lightrag/ark.env` (LightRAG) and
the owner's DeerFlow `.env` (agent model, Langfuse); nothing is written.

| File | Venv | Role |
| --- | --- | --- |
| `gen_corpus.py` | any (httpx) | Long English/Chinese manuals, policies, runbooks and reports written by the real LLM around planted facts; keeps facts whose core token occurs only in their own document. |
| `ark_proxy.py` | LightRAG | Pass-through proxy for the rate-limited Ark account: caps chat concurrency, splits embedding batches, paces embedding inputs per minute (the account counts inputs, not requests) and retries 429/5xx. Point `LLM_BINDING_HOST` / `EMBEDDING_BINDING_HOST` and the agent model's `api_base` at it. |
| `p2a_recall.py` | C1 worktree | P1 on a real graph: recall, rank and offset of the answer chunk, delivery with `main`'s formatter and with the C1 excerpt, per mode and language. |
| `pick_c1.py` | any | C1 agent questions: answers past the first 800 characters of every chunk that holds them. |
| `agent_config.py` | DeerFlow | Minimal `config.yaml` from a worktree's example: one model from the owner's config (`$VAR` key), web search and LightRAG `knowledge_search`, memory/titles/suggestions off. |
| `agent_run.py` | DeerFlow worktree | Runs the lead agent through `DeerFlowClient`, tags each trace `hunt`, `lightrag-seam` and the label, records tool calls, results, answer and usage. `--load-plugins` loads extensions like the Gateway does. |
| `grade.py` | DeerFlow | Deterministic grading: answer token, cited source file and evidence, tool errors, "says error" / "says not found". |
| `lf_traces.py` | any (httpx) | Thread id to Langfuse trace link through `GET /api/public/v2/observations`. |

`lrserver.py start --real-llm` takes the chat model from `ark.env` (`LLM_*`, thinking off).
