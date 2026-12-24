# The BGP routing lab

Four FRRouting routers in four autonomous systems, deployed by containerlab from
[network-lab/intent.json](../network-lab/intent.json).

```mermaid
flowchart LR
  h1[host h1] --- r1[r1<br/>AS 65001]
  r1 ---|100 Mbit/s, 2 ms| r2[r2<br/>AS 65002]
  r1 ---|40 Mbit/s, 5 ms| r3[r3<br/>AS 65003]
  r2 ---|100 Mbit/s, 2 ms| r4[r4<br/>AS 65004]
  r3 ---|40 Mbit/s, 5 ms| r4
  r4 --- h4[host h4]
```

```mermaid
flowchart LR
  I[intent.json] --> G[generate FRR configs]
  G --> S[each router checks syntax]
  S --> D[apply]
  D --> V[validate: sessions, prefixes, forwarding, reachability]
  D --> M[measure throughput and RTT]
  R[running configs] --> C[diff: what changed]
  M --> C
  C --> A[apply each suspect alone, then revert]
  A --> F[fix only the cause and measure again]
  F --> P[report and approval recommendation]
```

## Isolation

Lab nodes use network mode `none`: no management network, no route to the computer, and
private addresses only. containerlab itself runs in a privileged container, because creating
network namespaces requires it, and it uses the Docker socket. It is pinned by digest.

## Commands

```
fabriclens net deploy       # create and validate
fabriclens net validate     # compare the live network with the intent
fabriclens net failover     # break the main path four ways and time each outage
fabriclens net incident     # stage a bad change, find it, fix it, write a report
fabriclens net capacity     # measure link use and project growth
fabriclens net diagnose     # explain failed sessions, using tcpdump evidence
fabriclens net destroy
```

## Concepts

**Autonomous system and BGP.** An autonomous system (AS) is a network under one administration.
BGP is how they tell each other which prefixes they can reach. Neighbors open a TCP session on
port 179, exchange routes, then send only changes and keepalives.

**Advertise and withdraw.** A router advertises prefixes it can reach and withdraws them when
it no longer can. Neighbors then choose another path if they have one.

**How BGP picks a path.** The first steps, in order: highest *local preference*, then shortest
*AS path*. Local preference is private to one AS and controls traffic **leaving** it.
*Prepending* repeats your own AS number to make a path look longer, which influences traffic
**entering** your AS. It is only a hint: a neighbor's local preference wins over it.

**Prefix filtering.** Every session accepts only listed prefixes. r4 deliberately announces an
extra one, 192.168.99.0/24, and validation proves nobody accepts it. Missing filters are how
route leaks spread across the internet.

**ECMP.** With several equally good paths, a router splits traffic across them. It hashes each
flow's addresses and ports, so one flow stays on one path and packets stay in order. A single
large flow therefore cannot go faster than one path. An equal split across unequal links
also fills the smaller link first.

**Convergence.** The time until every router agrees on a new path. Detection usually dominates:

- *Interface down*: the router knows at once.
- *Silent failure*: the link looks healthy but drops packets. BGP notices only when the hold
  timer expires, 3 seconds here. The common default is 90 or 180 seconds.
- *BFD* sends small probes many times a second. Here, 3 missed probes at 100 ms means
  detection in about 300 ms, without making BGP itself chatty.

**Asymmetric routing.** The staged incident changes only r1, so traffic goes out through r3 and
returns through r2. RTT lands halfway between the two paths, which is a useful clue.

**Private AS numbers.** 64512 to 65534 are reserved for internal use, like 10.0.0.0/8.

## Lessons from building it

- **Accepted is not applied.** The routers accepted a new policy while traffic kept using the
  old path. The cause was `bgp route-map delay-timer 0`, which in FRR disables automatic
  updates. Every change is now confirmed in the kernel's routing table.
- **Measure time with timestamps.** Counting lost 10 ms probes understated outages, because ping
  was sending more slowly than asked.

## Limits

- Fixed link speeds make results repeatable, but they are chosen, not discovered.
- Four routers and twelve prefixes say nothing about convergence with a full internet table,
  which has around a million routes.
- Link delay and rate are emulated by `netem`. There is no optical layer, no hardware
  forwarding and no vendor operating system.
- There is no internal BGP, OSPF or IS-IS, and no route reflection.
