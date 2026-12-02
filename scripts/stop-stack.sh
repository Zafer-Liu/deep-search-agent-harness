#!/usr/bin/env bash
# Stop only the DR-Tulu2 containers; keep dockerd, images and volumes intact.
set -euo pipefail

log() { printf '[stop-stack] %s\n' "$*"; }
fail() { log "$*" >&2; exit 1; }

log 'Checking the startup lock (up to 10 seconds)...'
exec 9>/run/lock/drtulu2-stack.lock
flock -w 10 9 || fail 'Startup still holds the lock. Retry when startup finishes.'

for tool in curl python3; do
  command -v "$tool" >/dev/null || fail "$tool is required to stop the containers."
done

# Local socket only: no Docker CLI, proxy, or network connection is needed.
docker_api() {
  local seconds=$1
  shift
  curl --noproxy '*' --unix-socket /var/run/docker.sock --max-time "$seconds" -fsS "$@"
}

log 'Checking the local Docker socket...'
if ! docker_api 3 http://localhost/_ping >/dev/null 2>&1; then
  if pgrep -x dockerd >/dev/null || pgrep -f '(^|/)containerd-shim[^ ]* ' >/dev/null; then
    fail 'Docker is unreachable; cannot confirm the model is stopped.'
  fi
  log 'Local Docker is not running; nothing to stop.'
  exit 0
fi

list_ids() {
  docker_api 4 --get --data-urlencode "filters=$1" http://localhost/containers/json |
    python3 -I -c 'import json, sys; print("\n".join(c["Id"] for c in json.load(sys.stdin)))'
}

target_ids() {
  list_ids '{"ancestor":["drtulu2-inference"]}' || return 1
  list_ids '{"name":["^/drtulu2-demo-tools$"]}'
}

log 'Looking for running DR-Tulu2 containers...'
running=$(target_ids) || fail 'Unable to list DR-Tulu2 containers.'
if [[ -z "$running" ]]; then
  log 'No DR-Tulu2 model or demo containers are running.'
  exit 0
fi

while IFS= read -r id; do
  [[ -n "$id" ]] || continue
  [[ "$id" =~ ^[0-9a-f]{64}$ ]] || fail 'Docker returned an invalid container ID.'
  log "Stopping container ${id:0:12} (up to 15 seconds)..."
  if ! docker_api 15 --request POST "http://localhost/containers/$id/stop?t=10" >/dev/null; then
    log 'The stop request did not confirm success; checking the container state.' >&2
  fi
done <<< "$running"

running=$(target_ids) || fail 'Unable to verify that DR-Tulu2 containers stopped.'
[[ -z "$running" ]] || fail 'DR-Tulu2 containers are still running.'
log 'DR-Tulu2 model and demo containers stopped; Docker remains running.'
