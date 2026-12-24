"""Collect live evidence from the Kubernetes lab: connectivity facts and Hubble flows."""

from __future__ import annotations

import json
import re
from collections import Counter

from .diagnostics import Observation
from .lab import LabError, kubectl

NAMESPACE = "fabriclens-bench"
SOURCES = ("bench-client", "outsider")


def _agent(node: str) -> str:
    out = kubectl("-n", "kube-system", "get", "pods", "-l", "k8s-app=cilium", "-o", "name",
                  f"--field-selector=status.phase=Running,spec.nodeName={node}").split()
    if not out:
        raise LabError(f"no Cilium agent runs on {node}")
    return out[0]


def hubble(node: str, *args: str) -> list[dict]:
    """Flows seen by one node, oldest first."""
    out = kubectl("-n", "kube-system", "exec", _agent(node), "-c", "cilium-agent", "--",
                  "hubble", "observe", "-o", "json", *args)
    return [d["flow"] for d in map(json.loads, out.splitlines()) if "flow" in d]


def flow_row(flow: dict) -> dict:
    """The parts of a flow that people read. Ports of replies are the client's, so skip them."""
    def end(side: str) -> str:
        e = flow.get(side) or {}
        if e.get("pod_name"):
            return e["pod_name"]
        labels = [x.removeprefix("reserved:") for x in e.get("labels", []) if "reserved:" in x]
        return labels[0] if labels else (flow.get("IP") or {}).get(side, "unknown")

    protocol, l4 = next(iter((flow.get("l4") or {}).items()), ("unknown", {}))
    reply = flow.get("is_reply") is True
    return {"source": end("source"), "destination": end("destination"),
            "protocol": protocol.removesuffix("v4").removesuffix("v6"),
            "port": None if reply else l4.get("destination_port"), "reply": reply,
            "verdict": flow.get("verdict", "UNKNOWN"),
            "reason": flow.get("drop_reason_desc") if flow.get("verdict") == "DROPPED" else None}


def flows(nodes: list[str], last: int = 300) -> list[dict]:
    """Recent flows of the lab namespace, grouped, most frequent first.

    Hubble reports events, not packets, and a cross-node flow is seen by both nodes.
    """
    seen: Counter[tuple] = Counter()
    for node in nodes:
        for flow in hubble(node, "--namespace", NAMESPACE, "--last", str(last)):
            seen[tuple(flow_row(flow).items())] += 1
    rows = [{**dict(key), "events": n} for key, n in seen.items()]
    return sorted(rows, key=lambda r: (r["verdict"] != "DROPPED", -r["events"]))


def _tcp_connect(pod: str, host: str, port: int) -> str | None:
    try:
        kubectl("exec", pod, "--", "nc", "-zvw3", host, str(port))
        return "ok"
    except LabError as exc:
        text = str(exc).lower()
    if "refused" in text:
        return "refused"
    return "timeout" if "timed out" in text or "in progress" in text else None


def _dns_status(pod: str, name: str) -> str | None:
    # dig exits with an error after a timeout and explains it on stdout, so keep the output.
    text = kubectl("exec", pod, "--", "sh", "-c", 'dig +tries=1 +time=2 "$1" || true', "dig", name)
    if re.search("timed out|no servers", text):
        return "TIMEOUT"
    match = re.search(r"status: (\w+)", text)
    return match[1] if match else None


def observe(source: str, service: str = "bench-server", port: int = 5201) -> Observation:
    """Look at every hop between a lab pod and a Service, then try to connect."""
    if source not in SOURCES:
        raise ValueError(f"source must be one of {SOURCES}")
    name = f"{service}.{NAMESPACE}.svc.cluster.local"
    facts: dict = {"dns_status": _dns_status(source, name)}
    found = kubectl("get", "svc", service, "--ignore-not-found", "-o", "json")
    facts["service_exists"] = bool(found.strip())
    target = port
    if facts["service_exists"]:
        spec = json.loads(found)["spec"]
        facts["service_ports"] = tuple(sorted({p["port"] for p in spec["ports"]}))
        wanted = next((p for p in spec["ports"] if p["port"] == port), None)
        if wanted and isinstance(wanted.get("targetPort"), int):
            target = facts["target_port"] = wanted["targetPort"]
        slices = json.loads(kubectl("get", "endpointslices", "-l",
                                    f"kubernetes.io/service-name={service}", "-o", "json"))
        ends = [e for s in slices["items"] for e in s.get("endpoints") or []]
        facts["ready_endpoints"] = sum(
            (e.get("conditions") or {}).get("ready") is not False for e in ends)
        selector = ",".join(f"{k}={v}" for k, v in (spec.get("selector") or {}).items())
        if selector:
            pods = kubectl("get", "pods", "-l", selector, "-o", "name").split()
            facts["pods_matching_selector"] = len(pods)
            if pods:
                sockets = kubectl("exec", pods[0], "--", "ss", "-Hlnt")
                facts["pod_listening_ports"] = tuple(sorted(
                    {int(m) for m in re.findall(r":(\d+)\s+\S+:\*", sockets)}))
    facts["tcp_connect"] = _tcp_connect(source, name, port)
    node = kubectl("get", "pod", source, "-o", "jsonpath={.spec.nodeName}")
    drops = hubble(node, "--from-pod", f"{NAMESPACE}/{source}", "--verdict", "DROPPED",
                   "--since", "15s")
    facts["hubble_drop_reasons"] = tuple(sorted({
        r["reason"] for r in map(flow_row, drops) if r["reason"] and r["port"] in (target, 53)}))
    return Observation(service=service, namespace=NAMESPACE, port=port, **facts)
