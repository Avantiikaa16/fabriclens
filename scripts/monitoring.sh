#!/usr/bin/env bash
# Install Prometheus and Grafana, then prove that every target is scraped.
set -euo pipefail
cd "$(dirname "$0")/.."
source scripts/versions.env
k() { kubectl --context "kind-$CLUSTER" "$@"; }
k create namespace monitoring --dry-run=client -o yaml | k apply -f - >/dev/null
k -n monitoring create configmap grafana-dashboard --dry-run=client -o yaml \
  --from-file=fabriclens.json=infrastructure/grafana/dashboard.json | k apply -f -
k apply -f infrastructure/kubernetes/monitoring.yaml
k -n monitoring rollout status deploy/prometheus --timeout=5m
k -n monitoring rollout status deploy/grafana --timeout=5m

query() { curl -sfG --data-urlencode "query=$1" http://127.0.0.1:9090/api/v1/query; }
for _ in $(seq 30); do
  up=$(query 'sum(up)' | grep -oE '"[0-9]+"\]' | tr -dc 0-9 || true)
  if [ "${up:-0}" = 6 ]; then break; fi
  sleep 2
done
[ "${up:-0}" = 6 ] || { echo "FAIL  ${up:-0} of 6 targets are scraped"; exit 1; }
echo "ok    Prometheus scrapes 6 of 6 targets: http://localhost:9090"
curl -sSf --retry 20 --retry-delay 2 --retry-all-errors http://127.0.0.1:3000/api/health >/dev/null
echo "ok    Grafana dashboard: http://localhost:3000"
