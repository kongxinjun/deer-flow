#!/usr/bin/env bash
# Layer 1 Infra: Ephemeral single-VM GCP lifecycle manager for DeerFlow R3 Cloud hunts.
#
# Hard safety invariants:
#   1. NEVER touch or delete `gcp-us-la` (only instances prefixed with `deerflow-hunt-` are manageable).
#   2. Enforces global quota `CPUS_ALL_REGIONS` remaining >= 8 vCPU before creation.
#   3. Refuses parallel multi-VM creation: at most ONE `deerflow-hunt-*` VM may exist at a time.
#   4. Caps machine types to <=8 vCPU (`n2-standard-8` or `e2-standard-8`).
#   5. Embeds `shutdown -h +180` self-destruct fuse in the VM startup script.
#   6. `--destroy` automatically verifies zero residue via `instances list` + `disks list`.

set -euo pipefail

PROJECT_ID="${GCP_PROJECT_ID:-project-7a0b6129-1bf0-4799-b41}"
ZONE="${GCP_ZONE:-us-west2-a}"
MACHINE_TYPE="${GCP_MACHINE_TYPE:-n2-standard-8}"
BOOT_DISK_SIZE_GB="${GCP_BOOT_DISK_SIZE_GB:-100}"
BOOT_DISK_TYPE="${GCP_BOOT_DISK_TYPE:-pd-ssd}"
PROTECTED_INSTANCE="gcp-us-la"
INSTANCE_PREFIX="deerflow-hunt-"
MIN_FREE_VCPUS=8
AUTO_SHUTDOWN_MINUTES=180

ACTION=""
PROVISIONING_MODEL="SPOT"
DRY_RUN=0
INSTANCE_NAME=""

usage() {
  cat <<'EOF'
Usage: gcp_ephemeral.sh <command> [options]

Commands:
  --create              Create ONE ephemeral <=8 vCPU VM (deerflow-hunt-<ts>)
  --destroy <name>      Delete an ephemeral deerflow-hunt-* VM and verify zero residue
  --verify-clean        Verify only protected instances (e.g. gcp-us-la) remain

Options:
  --name <name>         Override instance name (must start with deerflow-hunt-)
  --machine <type>      n2-standard-8 (default) or e2-standard-8 (<=8 vCPU only)
  --zone <zone>         GCP zone (default: us-west2-a)
  --spot                Use Spot VM provisioning (default)
  --on-demand           Use Standard/on-demand provisioning
  --dry-run             Validate quota/policy and print exact gcloud commands without mutating GCP
  -h, --help            Show this help
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --create) ACTION="create"; shift ;;
    --destroy) ACTION="destroy"; INSTANCE_NAME="${2:-}"; shift 2 ;;
    --verify-clean) ACTION="verify-clean"; shift ;;
    --name) INSTANCE_NAME="${2:-}"; shift 2 ;;
    --machine) MACHINE_TYPE="${2:-}"; shift 2 ;;
    --zone) ZONE="${2:-}"; shift 2 ;;
    --spot) PROVISIONING_MODEL="SPOT"; shift ;;
    --on-demand) PROVISIONING_MODEL="STANDARD"; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "ERROR: Unknown argument: $1" >&2; usage; exit 2 ;;
  esac
done

if [[ -z "$ACTION" ]]; then
  echo "ERROR: Must specify --create, --destroy <name>, or --verify-clean" >&2
  usage
  exit 2
fi

validate_machine_type() {
  case "$MACHINE_TYPE" in
    n2-standard-8|e2-standard-8|n2-standard-4|e2-standard-4)
      ;;
    *)
      echo "ERROR: Refused machine type '$MACHINE_TYPE'. Only <=8 vCPU types (n2-standard-8, e2-standard-8, n2-standard-4, e2-standard-4) are permitted." >&2
      exit 1
      ;;
  esac
}

validate_instance_name() {
  local name="$1"
  if [[ "$name" == "$PROTECTED_INSTANCE" ]]; then
    echo "ERROR: Refused operation on protected instance '$PROTECTED_INSTANCE'." >&2
    exit 1
  fi
  if [[ "$name" != "${INSTANCE_PREFIX}"* ]]; then
    echo "ERROR: Instance name '$name' MUST start with '${INSTANCE_PREFIX}'." >&2
    exit 1
  fi
  if [[ ! "$name" =~ ^deerflow-hunt-[a-z0-9-]{1,40}$ ]]; then
    echo "ERROR: Instance name '$name' contains invalid characters." >&2
    exit 1
  fi
}

check_quota_and_singleton() {
  echo "[preflight] Checking global CPUS_ALL_REGIONS quota on project ${PROJECT_ID}..."
  local quota_line
  quota_line="$(gcloud compute project-info describe --project="$PROJECT_ID" --format=json 2>/dev/null \
    | python3 -c 'import json,sys; d=json.load(sys.stdin); q=[x for x in d.get("quotas",[]) if x.get("metric")=="CPUS_ALL_REGIONS"]; print(int(q[0]["usage"]), int(q[0]["limit"])) if q else None' 2>/dev/null || true)"

  if [[ -z "$quota_line" ]]; then
    if [[ "$DRY_RUN" -eq 1 ]]; then
      echo "[dry-run] Could not query live gcloud quota (offline/unauth); would require CPUS_ALL_REGIONS remaining >= ${MIN_FREE_VCPUS}."
    else
      echo "ERROR: Failed to read CPUS_ALL_REGIONS quota from gcloud." >&2
      exit 1
    fi
  else
    local usage limit remaining
    usage="$(echo "$quota_line" | awk '{print int($1)}')"
    limit="$(echo "$quota_line" | awk '{print int($2)}')"
    remaining=$(( limit - usage ))
    echo "[preflight] CPUS_ALL_REGIONS: usage=${usage}, limit=${limit}, remaining=${remaining} (need >= ${MIN_FREE_VCPUS})"
    if (( remaining < MIN_FREE_VCPUS )); then
      echo "ERROR: Insufficient global vCPU quota (${remaining} < ${MIN_FREE_VCPUS}). Aborting." >&2
      exit 1
    fi
  fi

  echo "[preflight] Checking for existing ${INSTANCE_PREFIX}* instances (singleton enforcement)..."
  local existing
  existing="$(gcloud compute instances list --project="$PROJECT_ID" \
    --filter="name ~ '^${INSTANCE_PREFIX}'" --format='value(name)' 2>/dev/null || true)"
  if [[ -n "$existing" ]]; then
    echo "ERROR: Refusing parallel VM creation; ephemeral instance(s) already exist:" >&2
    echo "$existing" >&2
    exit 1
  fi
}

verify_clean() {
  echo "[verify-clean] Listing instances in ${PROJECT_ID}:"
  local instances disks stray_instances stray_disks
  instances="$(gcloud compute instances list --project="$PROJECT_ID" --format='table(name,zone,machineType.basename(),status)' 2>/dev/null || true)"
  disks="$(gcloud compute disks list --project="$PROJECT_ID" --format='table(name,zone,sizeGb,type.basename(),status)' 2>/dev/null || true)"
  echo "$instances"
  echo "[verify-clean] Listing disks in ${PROJECT_ID}:"
  echo "$disks"

  stray_instances="$(gcloud compute instances list --project="$PROJECT_ID" --filter="name ~ '^${INSTANCE_PREFIX}'" --format='value(name)' 2>/dev/null || true)"
  stray_disks="$(gcloud compute disks list --project="$PROJECT_ID" --filter="name ~ '^${INSTANCE_PREFIX}'" --format='value(name)' 2>/dev/null || true)"

  if [[ -n "$stray_instances" || -n "$stray_disks" ]]; then
    echo "ERROR: Residue detected! stray_instances='${stray_instances}' stray_disks='${stray_disks}'" >&2
    exit 1
  fi
  echo "[verify-clean] OK: zero ${INSTANCE_PREFIX}* instances or disks remain."
}

startup_script_content() {
  cat <<EOF
#!/usr/bin/env bash
set -euxo pipefail
# Hard self-destruct fuse: auto power-off after ${AUTO_SHUTDOWN_MINUTES} minutes.
shutdown -h +${AUTO_SHUTDOWN_MINUTES} "DeerFlow R3 ephemeral hunt VM auto-shutdown fuse"
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y --no-install-recommends curl git ca-certificates jq docker.io docker-compose-v2
systemctl enable --now docker
EOF
}

case "$ACTION" in
  create)
    validate_machine_type
    if [[ -z "$INSTANCE_NAME" ]]; then
      INSTANCE_NAME="${INSTANCE_PREFIX}$(date -u +%Y%m%d-%H%M%S)"
    fi
    validate_instance_name "$INSTANCE_NAME"
    check_quota_and_singleton

    EXTRA_FLAGS=()
    if [[ "$PROVISIONING_MODEL" == "SPOT" ]]; then
      EXTRA_FLAGS+=(--provisioning-model=SPOT --instance-termination-action=DELETE)
    else
      EXTRA_FLAGS+=(--provisioning-model=STANDARD)
    fi

    CMD=(
      gcloud compute instances create "$INSTANCE_NAME"
      --project="$PROJECT_ID"
      --zone="$ZONE"
      --machine-type="$MACHINE_TYPE"
      --image-family=ubuntu-2404-lts-amd64
      --image-project=ubuntu-os-cloud
      --boot-disk-size="${BOOT_DISK_SIZE_GB}GB"
      --boot-disk-type="$BOOT_DISK_TYPE"
      --boot-disk-auto-delete
      --labels="purpose=deerflow-r3-hunt,ephemeral=true"
      --metadata="startup-script=$(startup_script_content)"
      "${EXTRA_FLAGS[@]}"
    )

    if [[ "$DRY_RUN" -eq 1 ]]; then
      echo "[dry-run] Validated create plan:"
      echo "  project=${PROJECT_ID} zone=${ZONE} name=${INSTANCE_NAME} machine=${MACHINE_TYPE} model=${PROVISIONING_MODEL} fuse=+${AUTO_SHUTDOWN_MINUTES}m"
      printf '  cmd: %q ' "${CMD[@]}"
      echo
      exit 0
    fi

    "${CMD[@]}"
    echo "[create] Created ${INSTANCE_NAME} with +${AUTO_SHUTDOWN_MINUTES}m auto-shutdown fuse."
    ;;

  destroy)
    if [[ -z "$INSTANCE_NAME" ]]; then
      echo "ERROR: --destroy requires an instance name." >&2
      exit 2
    fi
    validate_instance_name "$INSTANCE_NAME"

    CMD=(
      gcloud compute instances delete "$INSTANCE_NAME"
      --project="$PROJECT_ID"
      --zone="$ZONE"
      --delete-disks=all
      --quiet
    )

    if [[ "$DRY_RUN" -eq 1 ]]; then
      echo "[dry-run] Would destroy ${INSTANCE_NAME} and verify clean:"
      printf '  cmd: %q ' "${CMD[@]}"
      echo
      exit 0
    fi

    "${CMD[@]}"
    verify_clean
    ;;

  verify-clean)
    if [[ "$DRY_RUN" -eq 1 ]]; then
      echo "[dry-run] Would run gcloud compute instances list and disks list for project=${PROJECT_ID} checking zero '${INSTANCE_PREFIX}*' residue (never touching '${PROTECTED_INSTANCE}')."
      exit 0
    fi
    verify_clean
    ;;
esac
