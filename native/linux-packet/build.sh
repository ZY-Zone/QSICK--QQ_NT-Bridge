#!/usr/bin/env bash
set -eu
cd "$(dirname "$0")/../.."
g++ -std=c++17 -O2 -fPIC -shared -fvisibility=hidden \
  -I/usr/include/node \
  -o src/qsick/packet_observer.node \
  native/linux-packet/packet_observer.cc \
  -ldl
echo "built src/qsick/packet_observer.node"
