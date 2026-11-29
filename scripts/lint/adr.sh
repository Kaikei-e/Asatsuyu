#!/usr/bin/env bash
# ADR graph lint entry point (DocDag version pinned for CI install).
set -euo pipefail
readonly DOCDAG_VERSION="v0.8.0"
root="$(cd -P -- "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$root"
exec "$root/scripts/harness/asatsuyu-harness" lint adr "$@"
