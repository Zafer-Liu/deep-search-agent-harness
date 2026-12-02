#!/usr/bin/env bash
# Clone the upstream repo and download weights for the reference Windows/WSL deployment.
set -euo pipefail
# Fixed checkout root; if moved, update the other WSL scripts and launcher config too.
ROOT=/mnt/d/dr-tulu2
REPO=$ROOT/repo
MODEL_DIR=$ROOT/models/DR-Tulu2-4B
VENV=$ROOT/hfenv

echo "[1/4] clone repo"
if [ ! -d "$REPO" ]; then
  git clone --depth 1 https://github.com/allenai/dr-tulu2 "$REPO"
else
  echo "repo already exists"
fi

echo "[2/4] python env + huggingface_hub"
if ! python3 -m venv --copies "$VENV" 2>/dev/null; then
  echo "venv module unavailable, installing python3.14-venv"
  apt-get update -qq || true
  apt-get install -y -qq python3.14-venv || apt-get install -y -qq python3-venv
  rm -rf "$VENV"
  python3 -m venv --copies "$VENV"
fi
"$VENV/bin/pip" install -q -U pip -i https://pypi.tuna.tsinghua.edu.cn/simple
"$VENV/bin/pip" install -q -U huggingface_hub -i https://pypi.tuna.tsinghua.edu.cn/simple
"$VENV/bin/pip" install -q hf_transfer -i https://pypi.tuna.tsinghua.edu.cn/simple \
  || echo "hf_transfer unavailable, proceeding without it"

echo "[3/4] check model availability on mirror"
curl -s -o /dev/null -w 'hf-mirror model api: %{http_code}\n' --max-time 20 \
  https://hf-mirror.com/api/models/allenai/DR-Tulu2-4B

echo "[4/4] download weights to $MODEL_DIR"
export HF_ENDPOINT=https://hf-mirror.com
if "$VENV/bin/python" -c "import hf_transfer" 2>/dev/null; then
  export HF_HUB_ENABLE_HF_TRANSFER=1
fi
mkdir -p "$MODEL_DIR"
"$VENV/bin/hf" download allenai/DR-Tulu2-4B --local-dir "$MODEL_DIR"
du -sh "$MODEL_DIR"
echo FETCH_MODEL_DONE
