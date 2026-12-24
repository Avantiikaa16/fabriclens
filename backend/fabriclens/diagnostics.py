"""Deterministic diagnosis of connectivity and performance from observed facts.

Every Observation field defaults to None, meaning "not observed". A rule fires only
on positive evidence, and unobserved inputs are listed as limitations in the report.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, fields


@dataclass(frozen=True)
class Observation:
    service: str
    namespace: str
    port: int
    dns_status: str | None = None  # dig status, e.g. NOERROR, NXDOMAIN, SERVFAIL, TIMEOUT
    service_exists: bool | None = None
    service_ports: tuple[int, ...] | None = None
    ready_endpoints: int | None = None
    pods_matching_selector: int | None = None
    pod_listening_ports: tuple[int, ...] | None = None  # from `ss -lnt` in the pod
    target_port: int | None = None
    tcp_connect: str | None = None  # "ok", "refused" or "timeout"
    hubble_drop_reasons: tuple[str, ...] | None = None


@dataclass(frozen=True)
class Incident:
    rule: str
    symptom: str
    evidence: tuple[str, ...]
    probable_cause: str
    confidence: str  # high: evidence is specific to the cause; medium: alternatives remain
    limitations: tuple[str, ...]
    remediation: str
    verification: str

    def to_dict(self) -> dict:
        return asdict(self)


def diagnose(o: Observation) -> list[Incident]:
    """Return incidents, most upstream cause first. Empty means no rule matched, not healthy."""
    name = f"{o.service}.{o.namespace}.svc.cluster.local"
    missing = tuple(
        f"{f.name} was not observed" for f in fields(o) if getattr(o, f.name) is None)
    found: list[Incident] = []

    def add(rule, symptom, evidence, cause, confidence, fix, verify):
        found.append(Incident(rule, symptom, tuple(evidence), cause, confidence, missing, fix, verify))

    recheck = f"nc -zvw3 {name} {o.port}"

    if o.service_exists is False:
        add("service-missing", f"{name} is unreachable",
            [f"Service {o.namespace}/{o.service} does not exist", f"DNS status: {o.dns_status}"],
            "The Service is missing or the client uses the wrong name or namespace.", "high",
            "Create the Service or correct the client's hostname.", f"dig +short {name}")
    elif o.dns_status not in (None, "NOERROR"):
        dns_denied = "POLICY_DENIED" in (o.hubble_drop_reasons or ())
        add("dns-failure", f"{name} does not resolve", [f"DNS status: {o.dns_status}"]
            + (["Hubble recorded POLICY_DENIED drops"] if dns_denied else []),
            "Policy drops were seen; egress to kube-dns on port 53 may be blocked."
            if dns_denied else "Cluster DNS is failing or unreachable from the client.",
            "medium",
            "Allow egress to kube-dns on UDP and TCP 53, and check CoreDNS health.",
            f"dig +tries=1 +time=2 {name}")

    if o.service_ports is not None and o.port not in o.service_ports:
        add("wrong-service-port", f"port {o.port} is not served",
            [f"Service exposes {list(o.service_ports)}", f"client uses {o.port}"],
            "The client port does not match any Service port.", "high",
            "Correct the client port or the Service port.", recheck)

    if o.ready_endpoints == 0:
        if o.pods_matching_selector == 0:
            add("selector-mismatch", f"{name} has no backends",
                ["0 ready endpoints", "0 pods match the Service selector"],
                "The Service selector does not match any pod labels.", "high",
                "Align the Service selector with the pod labels.",
                f"kubectl get endpointslices -n {o.namespace} "
                f"-l kubernetes.io/service-name={o.service}")
        elif o.pods_matching_selector:
            add("backends-not-ready", f"{name} has no ready backends",
                ["0 ready endpoints", f"{o.pods_matching_selector} pods match the selector"],
                "Matching pods exist but are failing readiness.", "high",
                "Inspect pod readiness probes and events.",
                f"kubectl get pods -n {o.namespace} -o wide")

    if (o.target_port is not None and o.pod_listening_ports is not None
            and o.target_port not in o.pod_listening_ports):
        add("wrong-target-port", f"{name} forwards to a closed port",
            [f"targetPort is {o.target_port}", f"pod listens on {list(o.pod_listening_ports)}"],
            "The Service targetPort does not match the container's listening port.", "high",
            "Set targetPort to the port the process listens on.", recheck)

    # A port the Service lacks is not translated to a pod, so the bare Service address is
    # then dropped by policy too. That drop is an effect, and the wrong port is the cause.
    wrong_port = o.service_ports is not None and o.port not in o.service_ports
    denied = "POLICY_DENIED" in (o.hubble_drop_reasons or ())
    if o.tcp_connect == "timeout" and denied and not wrong_port:
        add("policy-denied", f"connections to {name}:{o.port} time out",
            ["TCP connect timed out", "Hubble recorded drops with reason POLICY_DENIED"],
            "A network policy denies this flow.", "high",
            "Add an explicit allow rule for this client, port and direction.", recheck)
    elif o.tcp_connect == "timeout" and not found:
        add("unexplained-timeout", f"connections to {name}:{o.port} time out",
            ["TCP connect timed out"],
            "Packets are dropped silently; policy, routing or an overloaded backend can do this.",
            "medium", "Collect Hubble drop reasons for this flow before changing anything.", recheck)
    return found


# Limits for pods in one lab cluster. A real network needs limits from its own baseline.
RTT_LIMIT_MS = 2.0
LOSS_LIMIT_PCT = 0.5
RETRANSMIT_LIMIT_PCT = 0.5


def diagnose_performance(metrics: dict[str, float | None], qdisc: str | None) -> list[Incident]:
    """Explain high latency, loss and retransmissions. Empty means no limit was exceeded."""
    names = ("rtt_avg_ms", "ping_loss_pct", "udp_loss_pct", "tcp_retransmit_pct")
    missing = tuple(f"{n} was not measured" for n in names if metrics.get(n) is None)
    if qdisc is None:
        missing += ("the sender's queueing discipline was not read",)
    rtt, ping_loss, udp_loss, resent = (metrics.get(n) for n in names)
    found: list[Incident] = []

    def add(rule: str, symptom: str, evidence: list[str], option: str, otherwise: str,
            fix: str) -> None:
        # `option` in the qdisc is direct proof that the sender itself was told to do this.
        proven = qdisc is not None and "netem" in qdisc and f" {option} " in f"{qdisc} "
        found.append(Incident(
            rule, symptom, (*evidence, f"sender qdisc: {qdisc or 'not read'}"),
            f"A netem rule on the sender's interface adds {option}." if proven else otherwise,
            "high" if proven else "medium", missing,
            "Remove the netem rule: fabriclens clear" if proven else fix,
            "Measure again and check that the value is back under its limit."))

    if rtt is not None and rtt > RTT_LIMIT_MS:
        add("high-latency", f"round-trip time is {rtt:.2f} ms",
            [f"ping average {rtt:.2f} ms, limit {RTT_LIMIT_MS} ms"], "delay",
            "Queueing, a longer path or a busy CPU adds delay.",
            "Compare idle and loaded latency, then check the path and CPU use.")
    losses = [f"{n} loss {v:.2f}%, limit {LOSS_LIMIT_PCT}%"
              for n, v in (("ping", ping_loss), ("UDP", udp_loss))
              if v is not None and v > LOSS_LIMIT_PCT]
    if losses:
        add("packet-loss", "packets are lost", losses, "loss",
            "A full queue, a failing link or a policy drops packets."
            if ping_loss is not None and ping_loss > LOSS_LIMIT_PCT else
            "Only the high-rate UDP test lost packets, so a queue or CPU limit is more likely "
            "than a bad link.",
            "Read interface drop counters and Hubble drop reasons along the path.")
    if resent is not None and resent > RETRANSMIT_LIMIT_PCT:
        add("tcp-retransmits", f"TCP resent {resent:.2f}% of its segments",
            [f"retransmitted {resent:.2f}%, limit {RETRANSMIT_LIMIT_PCT}%", *losses], "loss",
            "Loss on the path makes TCP resend." if losses else
            "TCP fills a queue faster than it drains; no loss shows without load.",
            "Find where packets drop first. For congestion, add capacity or reduce the load.")
    return found
