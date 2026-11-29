#!/usr/bin/env bash
# Canonical lint gate entry point (CI-identical).
set -euo pipefail
root="$(cd -P -- "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$root"
exec "$root/scripts/harness/asatsuyu-harness" lint "$@"
