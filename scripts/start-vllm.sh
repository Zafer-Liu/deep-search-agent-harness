#!/usr/bin/env bash
# Idempotent detached launcher for DR-Tulu2-4B vLLM inside WSL2 (`drtulu2` distro).
# Caches model weights once onto native WSL ext4 (/var/lib/drtulu2/models/DR-Tulu2-4B)
# to avoid slow 9P p9_client_rpc mmap stalls on /mnt/d, and mounts a persistent vLLM
# compilation cache volume for fast subsequent startups.
set -euo pipefail

HOST_BIND="${1:-0.0.0.0}"
GPU_UTIL="${2:-0.65}"
MAX_LEN="${3:-131072}"
START_DEMO="${4:-0}"

# Fixed checkout root for weights and logs in the reference WSL deployment.
# When relocating the checkout, update vllm_autostart paths as well.
ROOT="/mnt/d/dr-tulu2"
SRC_MODEL_DIR="$ROOT/models/DR-Tulu2-4B"
EXT4_MODEL_DIR="/var/lib/drtulu2/models/DR-Tulu2-4B"
EXT4_STAMP="$EXT4_MODEL_DIR/.synced_from_drvf"
DEMO="$ROOT/demo"
STATUS_FILE="$ROOT/logs/launcher.status"
MODEL_LOG="$ROOT/logs/model.log"

# Serialize startup with stop-stack.sh, but do not lock the log follower.
exec 9>/run/lock/drtulu2-stack.lock
flock -x 9

mkdir -p "$ROOT/logs"
echo "STARTING_DOCKERD" > "$STATUS_FILE"

# 1. Ensure dockerd is up
if ! docker info >/dev/null 2>&1; then
  if ! pgrep -x dockerd >/dev/null 2>&1; then
    nohup dockerd > /var/log/dockerd.log 2>&1 </dev/null 9>&- &
  fi
  for _ in $(seq 1 45); do
    docker info >/dev/null 2>&1 && break
    sleep 1
  done
fi

if ! docker info >/dev/null 2>&1; then
  echo "ERROR:dockerd failed to start; see /var/log/dockerd.log" > "$STATUS_FILE"
  exit 1
fi

# 2. One-time sync of model weights from 9P (/mnt/d) -> fast WSL native ext4
MODEL_DIR="$SRC_MODEL_DIR"
if [ -d "$SRC_MODEL_DIR" ]; then
  if [ ! -f "$EXT4_STAMP" ]; then
    echo "SYNCING_MODEL_EXT4" > "$STATUS_FILE"
    mkdir -p "$EXT4_MODEL_DIR"
    cp -a "$SRC_MODEL_DIR/." "$EXT4_MODEL_DIR/"
    date -u +"%Y-%m-%dT%H:%M:%SZ" > "$EXT4_STAMP"
  fi
  MODEL_DIR="$EXT4_MODEL_DIR"
fi

echo "STARTING_VLLM" > "$STATUS_FILE"

# 3. Ensure vLLM container is running (detached)
EXISTING_ID=$(docker ps -q --filter ancestor=drtulu2-inference | head -n 1 || true)
if [ -n "$EXISTING_ID" ]; then
  CONTAINER_ID="$EXISTING_ID"
else
  OLD_IDS=$(docker ps -aq --filter ancestor=drtulu2-inference || true)
  if [ -n "$OLD_IDS" ]; then
    docker rm -f $OLD_IDS >/dev/null 2>&1 || true
  fi
  if ! CONTAINER_ID=$(docker run -d --rm \
    --name drtulu2-vllm \
    --network host \
    --ipc=host \
    --gpus "${DOCKER_GPUS:-device=0}" \
    -v "$MODEL_DIR:/model:ro" \
    -v drtulu2-vllm-cache:/root/.cache/vllm \
    drtulu2-inference /model \
    --host "$HOST_BIND" \
    --gpu-memory-utilization "$GPU_UTIL" \
    --max-model-len "$MAX_LEN" 2>"$MODEL_LOG"); then
    ERR_LINE=$(tail -n 3 "$MODEL_LOG" | tr '\n' ' ')
    echo "ERROR:docker run failed: $ERR_LINE" > "$STATUS_FILE"
    exit 1
  fi
fi

# 4. Optionally start local demo tools (:1214)
if [ "$START_DEMO" = "1" ]; then
  if ! docker ps --format '{{.Names}}' | grep -qx 'drtulu2-demo-tools'; then
    docker rm -f drtulu2-demo-tools >/dev/null 2>&1 || true
    docker run -d --name drtulu2-demo-tools -p 127.0.0.1:1214:8000 \
      -v "$DEMO/corpus.jsonl:/corpus/corpus.jsonl:ro" \
      -v "$DEMO/bm25:/index:ro" \
      -e DRTULU2_CORPUS=/corpus/corpus.jsonl \
      -e DRTULU2_INDEX=/index \
      drtulu2-services:local >/dev/null
  fi
fi

echo "TRIGGERED:$CONTAINER_ID" > "$STATUS_FILE"
flock -u 9
exec 9>&-

# Keep streaming container logs into model.log and keep WSL2 distro alive while container runs
exec docker logs -f "$CONTAINER_ID" > "$MODEL_LOG" 2>&1
