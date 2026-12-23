#!/usr/bin/env bash
# GUARDS=scripts/ci/release-train.py,scripts/ci/pr-fast-select.py
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
exec "${PYTHON:-python}" scripts/tests/test-release-train.py
