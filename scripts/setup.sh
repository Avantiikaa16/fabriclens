#!/usr/bin/env bash
# Create the kind cluster, install Cilium and Hubble, and deploy the benchmark pods.
set -euo pipefail
cd "$(dirname "$0")/.."
source scripts/versions.env
bash scripts/preflight.sh
ctx="kind-$CLUSTER"

clusters=$(kind get clusters)
if ! grep -qx "$CLUSTER" <<<"$clusters"; then
  kind create cluster --config infrastructure/kubernetes/kind.yaml
fi
helm upgrade --install cilium cilium --repo https://helm.cilium.io --version "$CILIUM_VERSION" \
  --kube-context "$ctx" -n kube-system -f infrastructure/helm/cilium-values.yaml
kubectl --context "$ctx" -n kube-system rollout status ds/cilium --timeout=5m
kubectl --context "$ctx" wait --for=condition=Ready nodes --all --timeout=5m
kubectl --context "$ctx" -n kube-system rollout status deploy/hubble-relay --timeout=5m
docker build -q -t fabriclens/torch-comm:0.1 benchmarks/torch-comm
kind load docker-image fabriclens/torch-comm:0.1 --name "$CLUSTER" --nodes "$CLUSTER-worker,$CLUSTER-worker2"
kubectl --context "$ctx" apply -f infrastructure/kubernetes/bench.yaml -f infrastructure/kubernetes/torch.yaml
kubectl --context "$ctx" -n fabriclens-bench wait --for=condition=Ready pod --all --timeout=5m
bash scripts/validate.sh
