#!/usr/bin/env bash
# CI only: load netem. Some GitHub runner kernels ship it in a separate package.
set -euo pipefail
if ! sudo modprobe sch_netem 2>/dev/null; then
  sudo apt-get update -q
  sudo apt-get install -yq "linux-modules-extra-$(uname -r)"
  sudo modprobe sch_netem
fi
echo "ok    sch_netem loaded on $(uname -r)"
