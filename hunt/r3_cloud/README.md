# DeerFlow R3 Cloud 5-Layer Testing Framework (`hunt/r3_cloud/`)

Modular 5-layer bug-hunting harness maintained strictly on `fork/hunt/r3-cloud` (never touches upstream production code).

## Architecture

1. **`layer0_radar/`** — `radar.py`: Scans recent `origin/main` large PRs (>100 LOC), indexes all nested `AGENTS.md` contracts, and runs 3D GitHub dedup (`gh` Open PRs / Closed PRs / Issues).
2. **`layer1_infra/`** — Ephemeral cloud infrastructure templates with hard safety guards:
   - `gcp_ephemeral.sh`: Single-VM <=8 vCPU lifecycle manager (`CPUS_ALL_REGIONS` >= 8 preflight, singleton check, explicit `gcp-us-la` protection, `+180m` auto-shutdown fuse, `--destroy` residue verification).
   - `stack_ha.yaml`: Nginx + 2×Gateway + Postgres 17 + Redis 7 + Toxiproxy Compose stack for GCP G1.
   - `colab_vllm_target.py`: Minimal <=30 min Colab vLLM burst runner for C1 (`#9709` real 400 overflow).
3. **`layer2_oracles/`** — Six zero-false-positive oracles (`O1`–`O6`):
   - `o1_security_diff.py`, `o2_db_differential.py`, `o3_crash_liveness.py`, `o4_identity_isolation.py`, `o5_resource_leak.py`, `o6_context_fidelity.py`.
4. **`layer3_suites/`** — Executable hunt suites:
   - `suite_l1_security_and_contracts.py` (Mac local, 0 cost)
   - `suite_g1_ha_chaos.py`, `suite_g2_k3s_sandbox.py`, `suite_g3_db_diff.py`, `suite_g4_mcp_outbox.py` (GCP 8c VM, `--dry-run` verified)
   - `suite_c1_colab_vllm.py` (Colab GPU <=30 min burst, `--dry-run` verified)
5. **`layer4_triage/`** — `triage.py`: 3D dedup + owning `AGENTS.md` chain extraction + evidence bundle generator.

## Quick Verification Commands

```bash
# Layer 0 Radar
backend/.venv/bin/python -m hunt.r3_cloud.layer0_radar.radar --days 7 --min-loc 100

# Layer 1 Infra dry-run & syntax checks (zero cloud spend)
bash -n hunt/r3_cloud/layer1_infra/gcp_ephemeral.sh
bash hunt/r3_cloud/layer1_infra/gcp_ephemeral.sh --create --spot --dry-run
backend/.venv/bin/python -c "import yaml; yaml.safe_load(open('hunt/r3_cloud/layer1_infra/stack_ha.yaml')); print('yaml ok')"
backend/.venv/bin/python hunt/r3_cloud/layer1_infra/colab_vllm_target.py --dry-run

# Layer 3 L1 local deep-dive
backend/.venv/bin/python -m hunt.r3_cloud.layer3_suites.suite_l1_security_and_contracts
```
