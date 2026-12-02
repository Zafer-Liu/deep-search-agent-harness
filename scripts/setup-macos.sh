#!/bin/sh
# Install the harness into a dedicated macOS Python environment.
set -eu

project_dir=$(CDPATH= cd -P -- "$(dirname -- "$0")/.." && pwd -P)
venv_dir=${DRTULU_VENV_DIR:-"$project_dir/.venv"}
bootstrap_python=${DRTULU_BOOTSTRAP_PYTHON:-python3}

if [ "$(uname -s)" != Darwin ]; then
    printf '%s\n' '[setup] This installer is for macOS.' >&2
    exit 1
fi

case "$venv_dir" in
    /*) ;;
    *) printf '%s\n' '[setup] DRTULU_VENV_DIR must be an absolute path.' >&2; exit 1 ;;
esac

python="$venv_dir/bin/python"
if [ ! -x "$python" ]; then
    if [ -e "$venv_dir" ] || [ -L "$venv_dir" ]; then
        printf '[setup] %s exists but does not contain a usable macOS virtual environment.\n' "$venv_dir" >&2
        printf '%s\n' '[setup] Choose an unused directory with DRTULU_VENV_DIR.' >&2
        exit 1
    fi
    if ! command -v "$bootstrap_python" >/dev/null 2>&1 ||
        ! "$bootstrap_python" -I -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then
        printf '%s\n' '[setup] Install Python 3.11+ or set DRTULU_BOOTSTRAP_PYTHON to its path.' >&2
        exit 1
    fi
    printf '[setup] Creating Python environment at %s\n' "$venv_dir"
    "$bootstrap_python" -m venv "$venv_dir"
fi

if ! "$python" -I -c 'import sys; sys.exit(sys.version_info < (3, 11) or sys.prefix == sys.base_prefix)'; then
    printf '%s\n' '[setup] The target must be a macOS virtual environment with Python 3.11+.' >&2
    exit 1
fi

printf '%s\n' '[setup] Installing Deep Search Agent Harness in the virtual environment...'
"$python" -I -m pip install -e "$project_dir"
printf '%s\n' '[setup] Python environment ready. Configure a model endpoint using docs/macos.md.'
