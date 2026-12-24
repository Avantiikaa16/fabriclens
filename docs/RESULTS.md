# Measured results

Measured on 2026-12-23 and 24 on a kind cluster (Kubernetes 1.36.4, Cilium 1.20.6, VXLAN) in WSL2
on one laptop with an Intel Core Ultra 7 155H. Client and server ran on different worker
nodes. Both nodes share one kernel, so absolute speeds do not describe real network hardware.

Raw data for every experiment is in `results/`, including the ones that did not confirm.

## Network policy

| Flow | Result | Evidence |
|---|---|---|
| Client to server, port 5201 | Allowed | TCP connect succeeded |
| Outsider to server, port 5201 | Denied | Connect failed; Hubble logged `Policy denied DROPPED` |
| Outsider to cluster DNS | Allowed | Name resolved; Hubble logged `EGRESS ALLOWED` |

## Impairment experiments

Values are medians.

| Impairment | Design | Metric | Baseline | Impaired | Reverted | Outcome |
|---|---|---|---|---|---|---|
| 10 ms delay | Blocks, 5 runs | RTT | 0.36 ms | 10.36 ms | 0.34 ms | Confirmed and recovered |
| 1 Gbit/s limit | Blocks, 5 runs | TCP throughput | 12.08 Gbit/s | 0.95 Gbit/s | 12.21 Gbit/s | Inconclusive |
| 1 Gbit/s limit | Blocks, 10 runs | TCP throughput | 11.91 Gbit/s | 0.95 Gbit/s | 10.64 Gbit/s | "Not recovered": misleading, see below |
| 1 Gbit/s limit | Interleaved, 10 rounds | TCP throughput | 9.57 Gbit/s | 0.95 Gbit/s | 9.61 Gbit/s | Inconclusive |

The bandwidth limit clearly reduced throughput in all three experiments. Recovery is not
*proven* in any of them: run to run noise is too large to rule out a remaining 10% loss.
The 10 ms delay was measured with the older block design. Its effect, about 29 times the
baseline, is far larger than the drift described next.

## Routing incident: confirmed, fixed and verified

The lab is described in [ROUTING.md](ROUTING.md). `fabriclens net incident --runs 5` raised r1's
preference for routes from r3, which moves traffic to the slower path, and enabled multipath
as a decoy. Medians of 5 runs; full report: `results/routing-20261223T233903Z.md`.

| Stage | TCP throughput | RTT |
|---|---|---|
| Healthy | 99.3 Mbit/s | 8.3 ms |
| Incident | 40.6 Mbit/s | 14.3 ms |
| Preference change alone | 42.2 Mbit/s | 14.3 ms |
| Preference change reverted | 99.2 Mbit/s | 8.3 ms |

The preference change was confirmed as the cause, the decoy was cleared, and performance returned
with only the cause fixed. The recommendation was to approve the fix. Throughput slightly above
the 40 Mbit/s link speed is a measurement effect of draining queued packets in a short test.

Unlike the Kubernetes lab, this lab has fixed link speeds far below what the laptop
can handle, so throughput varied by about 1% between runs instead of tens of percent.

## Failover

Time without replies between the hosts when the main path fails, 5 trials each. Traffic moved
to r3 and recovered in all 20 trials.

| Failure | Median outage | Range |
|---|---|---|
| Link goes down | 136 ms | 126 to 137 ms |
| Routes withdrawn | 64 ms | 55 to 76 ms |
| Silent packet loss, 3 s BGP hold timer | 2636 ms | 2148 to 3119 ms |
| Silent packet loss, with BFD | 401 ms | 396 to 424 ms |

## Capacity

Link shares were measured. Demand (50 Mbit/s) and growth (5% a month) are **assumptions**.

| Routing | Most demand before a link passes 80% | Time left |
|---|---|---|
| Prefer r2 | 77.5 Mbit/s | 9.0 months |
| Equal split | 60.3 Mbit/s | 3.8 months |
| Prefer r3 | 31.2 Mbit/s | Already exceeded |

The equal split reached the highest TCP throughput, about 139 Mbit/s, yet suits planned growth
less than preferring r2, because the smaller link fills first. How flows divide is
partly chance: r1-r3 carried between 38% and 69% of the traffic in different runs.

## Kubernetes incident: confirmed, with a decoy cleared

`fabriclens incident --runs 7` turned on WireGuard and lowered the trainer CPU limit from 8 to 4
cores, then investigated without being told. It took 25 minutes. Raw data:
`results/incident-20261224T053922Z.json`. Medians of 7 runs:

| Stage | All-reduce, 4 MiB | DDP step | TCP throughput | RTT |
|---|---|---|---|---|
| Healthy | 4.8 ms | 10.5 ms | 11.7 Gbit/s | 0.38 ms |
| Incident, both changes | 107 ms | 122 ms | 0.26 Gbit/s | 1.14 ms |
| WireGuard alone: baseline | 5.0 ms | 10.5 ms | 11.8 Gbit/s | 0.37 ms |
| WireGuard alone: applied | 113 ms | 116 ms | 0.28 Gbit/s | 1.04 ms |
| WireGuard alone: reverted | 4.8 ms | 10.3 ms | 11.8 Gbit/s | 0.35 ms |
| CPU limit alone: applied | 4.9 ms | 10.0 ms | 12.1 Gbit/s | 0.37 ms |

- **WireGuard is the cause.** Alone it reproduced all four symptoms (p = 0.002 each), and all
  four met the strict "no regression" limit after it was reverted.
- **The CPU limit is cleared.** It can account for at most 7% of the incident. Two of its
  metrics are inconclusive at the strict 15% limit, so this rests on the rule described next.
- **Why WireGuard costs this much here was not measured.** Do not expect the same on real servers.

### The 20% rule

An effect counts as gone when the upper 95% bound of what is left is at most 20% of the original
slowdown. On a noisy laptop, a 20-fold slowdown can be plainly gone while a 15% one still
cannot be excluded. The rule and its limit were added after the first attempt below and before
the data above was collected. Results that depend on it say so.

### What the first attempt got wrong

The first run was inconclusive and contradicted itself: TCP was slow in the incident but fast
with WireGuard alone. A timed test on 2026-12-24 explained it. After every Cilium agent reported
`Encryption: Wireguard`:

| Seconds after the switch | Bytes through the encrypted interface | TCP throughput |
|---|---|---|
| 2 to 8 | None | 7 to 10 Gbit/s |
| 11 and later | All test traffic | 0.2 to 0.4 Gbit/s |

So traffic crossed the nodes **unencrypted for about 10 seconds while the status said
encrypted**, and the TCP test ran inside that gap. The output of this timed test was not saved.
The workflow now counts encrypted bytes before it measures, restarts and settles the agents in
every stage, and retests changes together when no single one explains every symptom.

## Same node or different nodes

`fabriclens paths --runs 7`, alternating between the two. Raw data: `results/paths-*.json`.

| Metric | Same node | Different nodes | Verdict |
|---|---|---|---|
| TCP throughput | 28.6 Gbit/s | 14.5 Gbit/s | Worse |
| RTT | 0.085 ms | 0.23 ms | Worse |
| HTTP p50 | 0.29 ms | 0.38 ms | Worse |
| HTTP p99 | 0.57 ms | 0.64 ms | Inconclusive |
| UDP loss at 200 Mbit/s | 0% | 0% | No regression |
| TCP retransmits | 634 segments | 1 segment | Better |

The higher retransmit count on one node was not explained; it is under 0.1% of the segments.
This is the cost of the overlay network in software. No physical link is involved.

## Network delay and PyTorch

A 10 ms delay on one training pod raised all-reduce from 5.3 to 24.2 ms and the DDP step from
13.3 to 28.0 ms (7 rounds, `results/experiment-20261224T055009Z.json`). Both recovered under the
20% rule. A repeat started from the website agreed, with at most 16% of the slowdown remaining.

## Diagnosis on real faults

`scripts/check_diagnosis.py` breaks the lab in eight ways and checks the answer: a denied pod, a
missing Service, a wrong port, a wrong selector, a wrong target port, blocked DNS, 10 ms delay and
5% loss. All were named correctly, and a healthy lab raised nothing. The first attempts failed
and exposed two bugs in the rules, now fixed. The "backends not ready" and "unexplained
timeout" rules have only unit tests.

## Repeated on another machine

GitHub Actions run 51540280590 repeated part of this on a clean 2-CPU virtual machine. All
diagnosis checks passed there. Median TCP was 31.6 Gbit/s on the same node and 15.5 across nodes.
With one trial per failure, outages were 133, 59, 2502 and 352 ms, in the order of the failover
table, and the routing incident again ended with a recommendation to approve the fix.
The Kubernetes incident itself was not repeated there.

## First attempt at the Kubernetes incident (superseded)

`fabriclens incident --runs 7` turned on WireGuard encryption and lowered the trainer CPU
limit from 8 to 4 cores, then investigated without being told what had changed. Raw data:
`results/incident-20261223T231447Z.json`. **It did not confirm a cause.** The section above explains why.

| Stage, medians of 7 runs | All-reduce, 4 MiB | DDP step | TCP throughput |
|---|---|---|---|
| Healthy | 5.7 ms | 15.0 ms | 12.1 Gbit/s |
| Incident, both changes | 166.5 ms | 203.7 ms | 0.22 Gbit/s |
| WireGuard alone: baseline | 4.8 ms | 10.2 ms | 13.3 Gbit/s |
| WireGuard alone: applied | 193.7 ms | 163.9 ms | 9.7 Gbit/s |
| WireGuard alone: reverted | 5.3 ms | 11.7 ms | 6.1 Gbit/s |
| CPU limit alone: applied | 4.1 ms | 9.2 ms | 14.6 Gbit/s |

What the data supports:

- The regression was detected, and both changes were found and ranked equally.
- WireGuard alone reproduced the all-reduce and DDP slowdown on this host (p = 0.002).
- The CPU limit showed no sign of an effect, but noise prevented formally clearing it.

What it does not support:

- **Recovery was not proven.** Medians returned close to baseline, but baseline runs vary by
  more than the 15% limit being tested.
- **The TCP collapse to 0.22 Gbit/s is unexplained.** Neither change alone reproduced it.
  The combination was not retested, which is a gap in the workflow.
- **The comparison had a flaw.** The reverted stage is measured just after the Cilium agents
  restart, and the baseline stage is not. The low reverted TCP figure may come from that.
- **Why all-reduce suffers so much more than iperf3 is unknown.** Outdated pod MTU was tested
  as an explanation and rejected: newly created pods were equally slow.

## Drift, and why experiments are interleaved

The third experiment reported that removing the limit did not restore throughput, although
`tc` showed no impairment left. To find out why, 24 one-second TCP runs were made with no
impairment. The medians of consecutive groups of 8 were 7.4, 10.3 and 10.5 Gbit/s.

So the host itself drifted by about 40%. Measuring each stage as one block had turned
that drift into a false finding. Experiments now measure baseline, impaired and reverted
back to back in every round, so drift affects all three alike.

The same applies to `fabriclens gate`: comparing against a baseline recorded on another day
or machine can report drift as a regression. Measure both versions in the same job.

The drift runs were printed, not saved, so they are the one result here without a raw file.

## Cleanup after a crash

An experiment process was killed with `kill -9` while a 50 ms delay was active. The delay
was still present right after the kill, and the watchdog inside the pod had removed it when
checked after its 10 second deadline.
