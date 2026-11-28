#!/bin/sh
set -eu

ROOT=$(CDPATH='' cd "$(dirname "$0")" && pwd)
cd "$ROOT/experiments/finder_log"
ENV_DIR=.venv
if [ ! -x "$ENV_DIR/bin/python" ]; then
    python3.12 -m venv "$ENV_DIR"
fi
"$ENV_DIR/bin/python" -m pip install -q -r requirements.txt

case "${1:-}" in
    --web)
        shift
        exec "$ENV_DIR/bin/python" web_demo.py "$@"
        ;;
    --audit)
        shift
        exec "$ENV_DIR/bin/python" web_audit.py "$@"
        ;;
esac
if [ "$#" -eq 0 ]; then
    set -- --out "$(mktemp -d)/demo-output"
fi
exec "$ENV_DIR/bin/python" demo.py "$@"
