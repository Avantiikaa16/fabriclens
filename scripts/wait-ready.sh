#!/usr/bin/env bash
# Wait until the lab is usable, for example after WSL or Docker restarted.
set -euo pipefail
# shellcheck source=scripts/versions.env
source "$(dirname "$0")/versions.env"
k() { kubectl --context "kind-$CLUSTER" "$@"; }
for _ in $(seq 60); do
  # Right after boot the API server refuses connections, then briefly denies access.
  if k get nodes >/dev/null 2>&1; then break; fi
  sleep 2
done
k wait --for=condition=Ready nodes --all --timeout=2m
k -n kube-system rollout status ds/cilium --timeout=3m
k -n fabriclens-bench wait --for=condition=Ready pod --all --timeout=2m
