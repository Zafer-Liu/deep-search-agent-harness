#!/bin/sh
# Start the harness on macOS; the model server is managed separately.
set -eu

project_dir=$(CDPATH= cd -P -- "$(dirname -- "$0")" && pwd -P)
venv_dir=${DRTULU_VENV_DIR:-"$project_dir/.venv"}

if [ "$(uname -s)" != Darwin ]; then
    printf '%s\n' '[start] This launcher is for macOS. See docs/deployment.md for other systems.' >&2
    exit 1
fi

case "$venv_dir" in
    /*) ;;
    *) printf '%s\n' '[start] DRTULU_VENV_DIR must be an absolute path.' >&2; exit 1 ;;
esac

python="$venv_dir/bin/python"
if [ ! -x "$python" ]; then
    printf '[start] No macOS virtual environment found at %s\n' "$venv_dir" >&2
    printf 'From the project root, run: sh ./scripts/setup-macos.sh\n' >&2
    exit 1
fi

exec "$python" -I -X utf8 -m drtulu_agent --work-dir "$project_dir" --no-autostart "$@"
