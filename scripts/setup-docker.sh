#!/usr/bin/env bash
# Install Docker Engine + NVIDIA Container Toolkit in the dedicated `drtulu2`
# distro (Ubuntu 24.04 noble). Uses the Tsinghua mirror for apt.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive

echo "[0/8] switch apt to tuna mirror (noble)"
rm -rf /var/lib/apt/lists/*
if [ -f /etc/apt/sources.list.d/ubuntu.sources ] && [ ! -f /etc/apt/sources.list.d/ubuntu.sources.bak ]; then
  cp /etc/apt/sources.list.d/ubuntu.sources /etc/apt/sources.list.d/ubuntu.sources.bak
fi
cat > /etc/apt/sources.list.d/ubuntu.sources <<'EOF'
Types: deb
URIs: http://mirrors.tuna.tsinghua.edu.cn/ubuntu/
Suites: noble noble-updates noble-backports noble-security
Components: main restricted universe multiverse
EOF
if [ -s /etc/apt/sources.list ]; then mv /etc/apt/sources.list /etc/apt/sources.list.bak; fi

echo "[1/8] apt update"
apt-get update -qq || { echo "retrying apt update"; sleep 3; apt-get update -qq; }

echo "[2/8] install docker.io + deps"
apt-get install -y -qq docker.io gpg curl ca-certificates python3-pip python3-venv

echo "[3/8] add NVIDIA container toolkit repo"
mkdir -p /usr/share/keyrings /etc/apt/sources.list.d
curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey \
  | gpg --dearmor --yes -o /usr/share/keyrings/nvidia-container-toolkit-keyring.gpg
curl -fsSL https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list \
  | sed 's#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://#g' \
  > /etc/apt/sources.list.d/nvidia-container-toolkit.list

echo "[4/8] update + install nvidia-container-toolkit"
apt-get update -qq || { echo "retrying apt update"; sleep 3; apt-get update -qq; }
apt-get install -y -qq nvidia-container-toolkit

echo "[5/8] configure docker nvidia runtime"
nvidia-ctk runtime configure --runtime=docker

echo "[6/8] configure registry mirrors"
python3 - <<'PY'
import json, os
p = '/etc/docker/daemon.json'
os.makedirs('/etc/docker', exist_ok=True)
try:
    with open(p) as f:
        d = json.load(f)
except Exception:
    d = {}
d['registry-mirrors'] = [
    'https://docker.m.daocloud.io',
    'https://docker.1ms.run',
    'https://docker.1panel.live',
]
with open(p, 'w') as f:
    json.dump(d, f, indent=2)
print(json.dumps(d, indent=2))
PY

echo "[7/8] start docker"
if systemctl restart docker 2>/dev/null; then
  systemctl enable docker
else
  echo "systemd unavailable, starting dockerd manually"
  if ! pgrep -x dockerd >/dev/null; then
    nohup dockerd >/var/log/dockerd.log 2>&1 &
    sleep 6
  fi
fi

echo "[8/8] verify"
docker version --format 'server={{.Server.Version}}'
docker info --format 'mirrors={{json .RegistryConfig.Mirrors}}'
command -v docker
echo SETUP_DOCKER_DONE
