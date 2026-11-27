#!/usr/bin/env bash
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
python_bin=${PYTHON:-python3}
if [[ -z "${PYTHON:-}" ]] && ! "$python_bin" -c 'import sys' >/dev/null 2>&1; then
  python_bin=python
fi
exec "$python_bin" scripts/ci/release-train.py "$@"
