#!/usr/bin/env sh
set -eu
THOZHA_ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
THOZHA_PYTHON="$THOZHA_ROOT/openjarvis/.venv/bin/python"
if [ ! -x "$THOZHA_PYTHON" ]; then
    THOZHA_PYTHON=python3
fi
exec "$THOZHA_PYTHON" "$THOZHA_ROOT/scripts/platform/thozha.py" "$@"
