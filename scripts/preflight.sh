#!/usr/bin/env bash
# Report whether this Linux host can run the lab. Changes nothing.
set -uo pipefail
fail=0
ok()   { printf 'ok    %s\n' "$*"; }
warn() { printf 'warn  %s\n' "$*"; }
bad()  { printf 'FAIL  %s\n' "$*"; fail=1; }

[ "$(uname -s)" = Linux ] || { bad "Linux is required (on Windows, run inside WSL2)"; exit 1; }

for t in docker kind kubectl helm; do
  if command -v "$t" >/dev/null; then ok "$t found"; else bad "$t is not installed"; fi
done
if docker info >/dev/null 2>&1; then ok "Docker daemon reachable"; else bad "Docker daemon not reachable"; fi

kernel=$(uname -r)
if [ "$(printf '5.10\n%s\n' "$kernel" | sort -V | head -1)" = 5.10 ]; then
  ok "kernel $kernel"
else bad "kernel $kernel is older than 5.10, which Cilium needs"; fi
if [ -r /sys/kernel/btf/vmlinux ]; then ok "BTF available"; else warn "no kernel BTF"; fi

module() { [ -d "/sys/module/$1" ] || modinfo "$1" >/dev/null 2>&1 ||
           grep -q "/$1\.ko" "/lib/modules/$kernel/modules.builtin" 2>/dev/null; }
if module sch_netem; then ok "sch_netem available"; else bad "sch_netem missing: impairment experiments cannot run"; fi
if module rdma_rxe; then ok "rdma_rxe available"; else warn "rdma_rxe missing: the optional RDMA lab cannot run"; fi

mem=$(awk '/MemAvailable/ {print int($2/1048576)}' /proc/meminfo)
if [ "$mem" -ge 6 ]; then ok "${mem} GiB memory available"; else bad "${mem} GiB memory available; need 6"; fi
disk=$(df -Pk / | awk 'NR==2 {print int($4/1048576)}')
if [ "$disk" -ge 15 ]; then ok "${disk} GiB disk free"; else bad "${disk} GiB disk free; need 15"; fi
if [ "$(nproc)" -ge 4 ]; then ok "$(nproc) CPUs"
elif [ "$(nproc)" -ge 2 ]; then warn "$(nproc) CPUs: the lab runs, but measurements will be noisy; use 4 or more"
else bad "$(nproc) CPU; need 2"; fi
exit $fail
