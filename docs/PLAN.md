# Implementation plan

Each milestone has an exit test. A milestone is complete only when its exit test has
passed on a real cluster and the output is saved in `results/`.

| # | Milestone | Exit test |
|---|---|---|
| 0 | Decision core: parsing, statistics, correlation, A-B-A logic, diagnosis rules, CI gate | Unit tests pass |
| 1 | kind + Cilium + Hubble lab | `scripts/validate.sh` passes: cross-node traffic, a real iperf3 run, one denied flow |
| 2 | Benchmark runner and API | The API runs a genuine cross-node benchmark and stores it |
| 3 | PyTorch workload on the cluster | Two ranks on different nodes complete all-reduce and DDP |
| 4 | Snapshots and impairments | netem measurably degrades the workload; cleanup is proven after a killed run |
| 5 | Full investigation loop | A real configuration change is detected, ranked, reproduced, reverted and verified |
| 6 | Prometheus, Grafana, Hubble evidence | Dashboards show measured data, with gaps shown as gaps |
| 7 | Frontend, centred on investigations | An investigation can be followed from symptom to verified fix |
| 8 | Optional: Soft-RoCE, Terraform | Capability detection passes; paid resources need explicit approval |

Status on 2026-12-24: milestones 0 to 7 have passed their exit tests. The lab was also deleted
and rebuilt from nothing in 5 minutes with downloaded images already cached, and GitHub Actions
builds it on a clean machine with nothing cached. Milestone 8 is
open: Terraform has not been started, and Soft-RoCE needs a different kernel on this laptop. The
kernel of the GitHub runner does have the `rdma_rxe` module, so that lab could run there.

Added on 2026-12-23: the BGP routing lab, failover timing, capacity planning and routing
investigation are complete and measured. The full loop, including a verified fix, works there.

## Regressions to investigate

These are real configuration changes, not only synthetic faults:

- WireGuard encryption turned on.
- A restrictive `kubernetes.io/egress-bandwidth` annotation left on a pod.
- A lowered pod MTU.
- An L7 network policy that sends traffic through Envoy.
- netem delay and loss, as a positive control with a known answer.
- An unrelated change, as a negative control that must **not** be blamed.

## Environment findings (2026-12-23)

| Item | Finding |
|---|---|
| Host | Windows 11 Home, 16 cores, 31 GB RAM, 33 GB disk free |
| WSL2, kubectl, kind, Helm | Missing at first; now installed (Ubuntu 24.04) |
| Docker | Missing at first; now installed in Ubuntu |
| WSL2 kernel 6.6 branch | Has netem, eBPF, BTF and VXLAN; Soft-RoCE is not enabled |
| WSL2 kernel 6.18 branch | Same, and Soft-RoCE is available as a module |

The two kernel rows come from Microsoft's published kernel configs. The installed kernel,
6.18.58.1, was then checked directly: netem, WireGuard and BTF are present, but the
`rdma_rxe` module is **missing**. The Soft-RoCE lab therefore needs a newer or custom WSL2
kernel, or a Linux VM.

## Known limits of a kind lab

- Both "nodes" are containers sharing one kernel and one CPU. Cross-node traffic never
  touches a physical link, so absolute throughput says nothing about real hardware.
  Relative changes between runs on the same host are the valid result.
- Heavy host load adds noise. The gate then reports `inconclusive` instead of guessing.
- GPUDirect RDMA, InfiniBand, SR-IOV and hardware RoCE cannot be tested here.
