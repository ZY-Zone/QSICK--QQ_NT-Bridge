#!/usr/bin/env bash
# Launch QSICK in pure-protocol signature mode (no QQNT hook/client needed).
set -u
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
exec "$ROOT/start.sh" signature
