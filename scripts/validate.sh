#!/usr/bin/env bash
# Prove the lab works: placement, cross-node traffic, a real benchmark, a denied flow.
set -euo pipefail
cd "$(dirname "$0")/.."
source scripts/versions.env
k() { kubectl --context "kind-$CLUSTER" -n fabriclens-bench "$@"; }
node() { k get pod "$1" -o jsonpath='{.spec.nodeName}'; }

[ "$(node bench-client)" != "$(node bench-server)" ] || { echo "FAIL same node"; exit 1; }
echo "ok    client and server are on different nodes"
k exec bench-client -- nc -zw3 bench-server 5201
echo "ok    allowed: client reaches server by DNS name"

# Resolve first, so a DNS failure cannot pass for a policy denial.
# shellcheck disable=SC2016  # the pod's shell expands this, not ours
k exec outsider -- sh -c 'test -n "$(dig +short bench-server.fabriclens-bench.svc.cluster.local)"'
if k exec outsider -- nc -zw3 bench-server 5201; then
  echo "FAIL  outsider reached the server"; exit 1
fi
echo "ok    denied: outsider resolves the name but cannot connect"

mkdir -p results
out="results/validate-$(date -u +%Y%m%dT%H%M%SZ).json"
k exec bench-client -- iperf3 -c bench-server -t 5 --json > "$out"
echo "ok    measured iperf3 run saved to $out"
