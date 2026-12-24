# Prior art and what FabricLens reuses

Release data checked on 2026-12-23 through the GitHub API.

| Project | What it does well | What FabricLens does with it |
|---|---|---|
| [Cilium Hubble](https://github.com/cilium/hubble) | Flow visibility, drop reasons, DNS and L7 metrics | Uses it as the evidence source for flows and policy drops. No flow collector is written here. |
| [k8s-netperf](https://github.com/cloud-bulldozer/k8s-netperf) (v0.1.44) | Runs netperf, iperf3 and uperf across pod and host networks; has pass/fail validation | Treats it as an alternative benchmark driver. Its results would enter through the same `runs` file format. |
| [kube-perftest](https://github.com/stackhpc/kube-perftest) (0.1.0) | Operator for iperf, MPI PingPong, RDMA bandwidth and latency, fio, OpenFOAM and PyTorch model benchmarks | Follows its RDMA test selection. Its PyTorch test compares model performance, while ours times the communication itself. |
| [Chaos Mesh](https://github.com/chaos-mesh/chaos-mesh) (v2.8.10) | Rich fault injection through CRDs | Not a default dependency; see below. |

## The gap

These tools measure, observe or break a network. None of the documentation reviewed
describes the full loop FabricLens targets:

1. Detect a regression with a stated error rate.
2. List the configuration changes made since the last good run.
3. Reproduce a suspected change alone, in isolation.
4. Revert it and prove recovery with the same benchmark.

This was a review of documentation, not an exhaustive survey.

## Why netem runs in a lab pod instead of through Chaos Mesh

Chaos Mesh needs a privileged daemon on every node, and its documentation warns that
faults cannot be recovered if the controller loses contact with that daemon. FabricLens
needs only delay, loss, jitter and rate on one disposable pod. Running `tc` in that
pod's own network namespace needs `NET_ADMIN` on one pod, and deleting the pod always
removes the fault. Chaos Mesh is the better choice for multi-pod or scheduled faults.
