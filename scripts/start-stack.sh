#!/usr/bin/env bash
# Start the DR-Tulu2 stack inside the `drtulu2` WSL distro.
# Idempotent: skips components that are already running.
set -euo pipefail
# Fixed checkout root for the reference WSL deployment; keep it aligned with the launcher config.
ROOT=/mnt/d/dr-tulu2
MODEL_DIR=$ROOT/models/DR-Tulu2-4B
CLIENT=$ROOT/repo/drtulu2-client
DEMO=$ROOT/demo

log() { echo "[start-stack] $*"; }
mkdir -p "$ROOT/logs"

# 1. Docker daemon
if ! docker info >/dev/null 2>&1; then
  if ! pgrep -x dockerd >/dev/null; then
    log "starting dockerd"
    nohup dockerd > /var/log/dockerd.log 2>&1 &
  fi
  for i in $(seq 1 60); do docker info >/dev/null 2>&1 && break; sleep 1; done
fi
docker info >/dev/null 2>&1 || { echo "dockerd failed to start; see /var/log/dockerd.log" >&2; exit 1; }

# 2. vLLM model server (port 8000)
if docker ps --format '{{.Image}}' | grep -q '^drtulu2-inference'; then
  log "vLLM already running"
else
  log "starting vLLM (weights load in ~2-3 minutes)"
  docker rm -f $(docker ps -aq --filter ancestor=drtulu2-inference) 2>/dev/null || true
  cd "$CLIENT"
  nohup ./launch_model.sh docker "$MODEL_DIR" \
    --gpu-memory-utilization 0.65 --max-model-len 131072 \
    > "$ROOT/logs/model.log" 2>&1 &
  log "model log: $ROOT/logs/model.log"
fi

# 3. Demo tools: local BM25 search + webterminal (127.0.0.1:1214)
if docker ps --format '{{.Names}}' | grep -qx 'drtulu2-demo-tools'; then
  log "demo tools already running"
else
  log "starting demo tools on 127.0.0.1:1214"
  docker rm -f drtulu2-demo-tools >/dev/null 2>&1 || true
  docker run -d --name drtulu2-demo-tools -p 127.0.0.1:1214:8000 \
    -v "$DEMO/corpus.jsonl:/corpus/corpus.jsonl:ro" \
    -v "$DEMO/bm25:/index:ro" \
    -e DRTULU2_CORPUS=/corpus/corpus.jsonl \
    -e DRTULU2_INDEX=/index \
    drtulu2-services:local
fi

log "waiting for tool endpoints..."
for i in $(seq 1 120); do
  if curl -sf http://127.0.0.1:1214/health >/dev/null 2>&1; then
    log "tools ready: http://127.0.0.1:1214"
    break
  fi
  sleep 1
done
log "done. model endpoint: http://127.0.0.1:8000/v1  (ready when model.log shows 'Application startup complete')"
