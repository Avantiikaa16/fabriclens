# FabricLens

FabricLens investigates network performance regressions in distributed AI workloads on
Kubernetes. It aims to answer four questions with evidence: did performance regress, what
changed, does that change alone reproduce the problem, and did reverting it fix it?

## Status

| Part | State |
|---|---|
| kind + Cilium + Hubble lab | Runs; `scripts/setup.sh` validates it |
| Network policies, allowed and denied traffic | Demonstrated, with Hubble evidence |
| TCP, UDP, ping and HTTP benchmarks, same node and across nodes | Run on the cluster |
| Impairment experiments with crash-safe cleanup | Run on the cluster |
| Regression statistics and CI gate | Implemented and unit tested |
| Kubernetes diagnosis rules | Named 8 of 8 faults staged on the live lab |
| Change ranking | Works from real cluster snapshots |
| PyTorch all-reduce and DDP benchmark (Gloo, CPU) | Runs across two worker nodes |
| Blind incident investigation | Confirmed the staged cause, cleared the decoy, verified recovery |
| API and web interface | Work against the live cluster |
| GitHub Actions workflow | Passes; builds and tests both labs on a clean machine |
| BGP routing lab: 4 routers, IPv4 and IPv6, policies, filtering, ECMP | Runs; 12 live checks pass |
| Routing investigation with fix verification and approval report | Confirmed a staged cause |
| Failover timing and capacity planning | Measured |
| Prometheus and Grafana | Run on the cluster, 6 of 6 sources scraped |
| Terraform | Not started |
| RDMA, SR-IOV, GPUDirect | Documented only; hardware or kernel support is missing |

In the main demonstration, two changes were made and PyTorch all-reduce slowed from 4.8 to 107 ms.
FabricLens tested each change alone, confirmed that WireGuard encryption was the cause, cleared
the other change, and verified recovery to 4.8 ms. See
[docs/RESULTS.md](docs/RESULTS.md) for every result, including inconclusive ones.

![Investigation page with measured data](docs/images/investigation.png)

![Live diagnosis of a blocked pod](docs/images/diagnostics.png)

![Grafana dashboard](docs/images/grafana.png)

## Try it

The decision core needs only Python 3.11 or newer:

```
pip install -e ".[dev]"
pytest -n auto
fabriclens gate baseline.json candidate.json
```

The gate exits with 0 for no regression, 1 for a regression, 2 for not enough evidence and
3 for bad input.

The lab needs Linux or WSL2 with Docker, kind, kubectl and Helm:

```
bash scripts/preflight.sh
bash scripts/setup.sh
pip install -e ".[api]"     # inside a virtual environment
(cd frontend && npm ci && npm run build)
bash scripts/serve.sh       # http://localhost:8080
bash scripts/monitoring.sh  # optional: Grafana at http://localhost:3000
fabriclens experiment --delay-ms 10
fabriclens check            # diagnose the live cluster
fabriclens net deploy       # the BGP router lab
fabriclens net incident
fabriclens clear        # remove any impairment by hand
bash scripts/teardown.sh
```

## How a verdict is reached

- **One run is one sample.** Iterations inside a run are correlated, so they are not counted
  as independent evidence.
- **A regression needs two things:** a rank test that passes after correcting for the number
  of metrics, and a median shift larger than that metric's threshold.
- **"No regression" also needs evidence.** If a shift as large as the threshold cannot be
  ruled out, the answer is `inconclusive`.
- **Correlation only ranks suspects.** A change is called the cause only after an A-B-A test:
  measure, apply the change alone, revert it, and measure again.
- **Missing data stays missing.** It is never recorded as zero.

Start with [docs/DEMO.md](docs/DEMO.md), a five-minute walkthrough, and
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). See also [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md),
[docs/ROUTING.md](docs/ROUTING.md) for the router lab, [docs/HPC.md](docs/HPC.md) for AI
networking, [docs/CONCEPTS.md](docs/CONCEPTS.md) for interview preparation, [docs/PLAN.md](docs/PLAN.md) for the roadmap and limits, and
[docs/PRIOR_ART.md](docs/PRIOR_ART.md) for how this relates to existing tools.
