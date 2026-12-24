#!/usr/bin/env bash
# Start the FabricLens web interface at http://localhost:8080. Stop with Ctrl+C.
set -euo pipefail
cd "$(dirname "$0")/.."
export PATH="$HOME/.local/bin:$PATH" PYTHONPATH=backend PYTHONDONTWRITEBYTECODE=1
python="${FABRICLENS_PYTHON:-$HOME/.venvs/fabriclens/bin/python}"
[ -x "$python" ] || python=python3
[ -d frontend/dist ] || echo "note: no frontend build; run 'npm ci && npm run build' in frontend/"
# Router lab links do not survive a restart of WSL or Docker, so rebuild the lab if needed.
if ! "$python" -c 'import sys; from fabriclens.netlab import NetLab; sys.exit(not NetLab().is_up())'; then
  "$python" -m fabriclens.cli net deploy || echo "note: the routing lab did not start"
fi
exec "$python" -m fabriclens.cli serve "$@"
