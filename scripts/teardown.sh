#!/usr/bin/env bash
# Delete only the FabricLens kind cluster.
set -euo pipefail
source "$(dirname "$0")/versions.env"
kind delete cluster --name "$CLUSTER"
