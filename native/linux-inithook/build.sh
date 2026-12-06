#!/usr/bin/env bash
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
out="${1:-$here/../../src/qsick/inithook.node}"
include="${NODE_INCLUDE_DIR:-/usr/include/node}"

g++ -std=c++17 -O2 -fPIC -shared \
  -fvisibility=hidden \
  -I"$include" \
  "$here/inithook.cc" \
  -o "$out" \
  -ldl \
  -Wl,--allow-shlib-undefined

echo "built $out"
