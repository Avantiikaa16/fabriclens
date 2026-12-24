# Troubleshooting guide

Commands assume the project folder, inside Linux or WSL. `k` stands for
`kubectl --context kind-fabriclens -n fabriclens-bench`.

## Start here

| What you see | First command |
|---|---|
| The website does not load | `bash scripts/serve.sh`, and read its output |
| The site loads but shows a cluster problem | `bash scripts/wait-ready.sh` |
| A pod cannot reach a service | `fabriclens check` |
| Everything is slow | `fabriclens clear`, then `fabriclens check` |
| BGP sessions are down | `fabriclens net diagnose` |
| Setup fails | `bash scripts/preflight.sh` |

## A pod cannot reach a service

Work from the name to the process. Stop at the first step that fails.

| Step | Command | If it fails |
|---|---|---|
| 1. Name | `k exec bench-client -- dig +short bench-server.fabriclens-bench.svc.cluster.local` | Wrong name or namespace, or DNS is blocked by policy |
| 2. Service | `k get svc bench-server` | The Service is missing, or uses another port |
| 3. Backends | `k get endpointslices -l kubernetes.io/service-name=bench-server` | No endpoints: the selector matches no ready pod |
| 4. Process | `k exec bench-server -c tools -- ss -lnt` | Nothing listens on the target port |
| 5. Policy | `fabriclens check --source outsider` | Hubble names the reason, such as `POLICY_DENIED` |

**Timeout or refused?** This narrows it down quickly. *Refused* means that the packet arrived
and nothing listens there. *Timeout* means that the packet, or its answer, disappeared: think
of policy, routing or a firewall.

**Do not use ping on a Service address.** Cilium handles only the ports that a Service defines,
so ping gets no reply even when the Service works. Ping the pod address.

## The network is slow

1. **Is a fault still active?** `k exec bench-client -- tc qdisc show dev eth0`. The word `netem`
   means that one is. `fabriclens clear` removes it.
2. **Is it latency, loss or bandwidth?** `fabriclens check` measures all three.
3. **Is it the overlay?** `fabriclens paths` compares pods on one node with pods on two.
   If both are slow, the overlay is not the cause.
4. **Is encryption on?** The Overview page shows it. It costs a great deal on this kind of lab.
5. **Is it the laptop?** Close other programs and measure again. Without any change, throughput
   here drifts by tens of percent.

## BGP

| State | Meaning | Look at |
|---|---|---|
| `Established` | Working | Routes, if traffic is still wrong |
| `Active` or `Connect` | TCP to the neighbor does not work | The link, the address, a filter on port 179 |
| `Idle` | Not trying | The interface is down, or the neighbor is shut down |
| Flaps every few seconds | Keepalives are lost | Packet loss; capture BGP on the link |

A router can accept a new policy and not act on it. Compare the policy with real forwarding:
`fabriclens net validate` does both.

Capture packets from the **Routing network** page, or by hand from a container that shares
the router's network.

## Problems met while building this

| Symptom | Cause | Fix |
|---|---|---|
| Encryption reported as on, traffic still in clear text | Cilium reports WireGuard about 10 seconds before traffic uses it | Count bytes on `cilium_wg0`; do not trust the status |
| BGP policy accepted, traffic unchanged | `bgp route-map delay-timer 0` turns automatic updates off | Use 1, then a soft clear, then check forwarding |
| A harmless change looked harmful | Baseline measured minutes before the change, while the laptop drifted | Alternate the stages |
| The outage looked shorter than it was | Lost pings were counted, but ping also sends late | Use the timestamps from `ping -D` |
| Pods not ready after a break | WSL stops when idle and restarts the cluster on return | `bash scripts/wait-ready.sh` |
| Router links missing after a restart | Virtual cables do not survive it | `serve.sh` rebuilds the lab |

## Start over

```
bash scripts/teardown.sh        # deletes only the FabricLens cluster
bash scripts/setup.sh
fabriclens net deploy
```

Files in `results/` are kept.
