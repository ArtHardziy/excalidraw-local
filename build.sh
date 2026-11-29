#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
mkdir -p .build-tmp
export TMPDIR="$PWD/.build-tmp"
npm ci --no-audit --no-fund
npm run build
