"""Diff network configuration snapshots and rank changes against observed symptoms.

A ranked change is a HYPOTHESIS. Only fabriclens.investigate, which reproduces
the change in isolation and reverts it, may call something a cause.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass

THROUGHPUT = frozenset({"tcp_throughput_bps", "udp_throughput_bps"})
LATENCY = frozenset({"rtt_avg_ms", "http_p50_ms", "http_p99_ms"})
LOSS = frozenset({"udp_loss_pct", "ping_loss_pct", "tcp_retransmits"})
JITTER = frozenset({"udp_jitter_ms"})
COLLECTIVE = frozenset({"allreduce_p50_ms", "ddp_step_p50_ms"})

# (path pattern, metrics the change can plausibly worsen, mechanism)
RULES: list[tuple[re.Pattern[str], frozenset[str], str]] = [
    (re.compile(r"^cilium/(enable-wireguard|enable-ipsec|encrypt-node)$"),
     THROUGHPUT | LATENCY | COLLECTIVE,
     "Pod traffic encryption adds per-packet CPU work and header overhead."),
    (re.compile(r"^cilium/(routing-mode|tunnel-protocol)$"),
     THROUGHPUT | LATENCY | COLLECTIVE,
     "Encapsulation adds headers and per-packet processing compared with native routing."),
    (re.compile(r"(^cilium/mtu$|/mtu$)"),
     THROUGHPUT | LOSS | COLLECTIVE,
     "A smaller MTU means more packets per byte; a mismatched MTU can drop large packets."),
    (re.compile(r"/annotations/kubernetes\.io/(egress|ingress)-bandwidth$"),
     THROUGHPUT | COLLECTIVE | JITTER | LATENCY,
     "The CNI bandwidth manager paces pod traffic to the annotated rate."),
    (re.compile(r"^(networkpolicy|ciliumnetworkpolicy)/.*/l7$"),
     LATENCY,
     "L7 policy redirects matching traffic through the Envoy proxy."),
    (re.compile(r"/qdisc$"),
     THROUGHPUT | LATENCY | LOSS | JITTER | COLLECTIVE,
     "A queueing discipline can delay, drop or shape traffic."),
    (re.compile(r"/sysctl/net\.ipv4\.tcp_"),
     THROUGHPUT | COLLECTIVE | frozenset({"tcp_retransmits"}),
     "TCP buffer or congestion-control settings bound the achievable window."),
    (re.compile(r"/resources/limits/cpu$"),
     THROUGHPUT | LATENCY | COLLECTIVE,
     "CPU throttling delays packet processing and gradient reduction."),
    (re.compile(r"^routing/\w+/(local_pref|prepend|withdraw)/"),
     THROUGHPUT | LATENCY | COLLECTIVE,
     "Route preference can move traffic to a path with less capacity or more delay."),
    (re.compile(r"^routing/\w+/multipath$"),
     THROUGHPUT | LATENCY | COLLECTIVE,
     "Multipath spreads flows over every equally preferred path, including slower ones."),
]


@dataclass(frozen=True)
class Change:
    path: str
    before: str | None
    after: str | None


@dataclass(frozen=True)
class Hypothesis:
    change: Change
    explained: tuple[str, ...]
    unexplained: tuple[str, ...]
    mechanism: str
    score: float

    def to_dict(self) -> dict:
        return asdict(self)


def diff(before: dict[str, str], after: dict[str, str]) -> list[Change]:
    """Diff two flat {path: value} snapshots. None means the path was absent."""
    return [
        Change(p, before.get(p), after.get(p))
        for p in sorted(before.keys() | after.keys())
        if before.get(p) != after.get(p)
    ]


def rank(changes: list[Change], regressed: set[str]) -> tuple[list[Hypothesis], list[Change]]:
    """Return (ranked hypotheses, changes no rule links to these symptoms).

    Unlinked changes are returned rather than dropped: the rule table is not complete.
    Score is Jaccard overlap, so a change that explains everything vaguely does not
    beat one whose expected footprint matches what was measured.
    """
    hypotheses, unlinked = [], []
    for change in changes:
        rule = next((r for r in RULES if r[0].search(change.path)), None)
        explained = (rule[1] & regressed) if rule else frozenset()
        if not explained:
            unlinked.append(change)
            continue
        hypotheses.append(Hypothesis(
            change=change,
            explained=tuple(sorted(explained)),
            unexplained=tuple(sorted(regressed - explained)),
            mechanism=rule[2],
            score=round(len(explained) / len(rule[1] | regressed), 3),
        ))
    hypotheses.sort(key=lambda h: (-h.score, h.change.path))
    return hypotheses, unlinked
