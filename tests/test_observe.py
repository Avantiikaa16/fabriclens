import json

import pytest

from fabriclens import lab, observe
from fabriclens.diagnostics import diagnose, diagnose_performance
from fabriclens.parsers import ParseError, parse_fortio, parse_iperf3

HEALTHY = {"rtt_avg_ms": 0.3, "ping_loss_pct": 0.0, "udp_loss_pct": 0.1, "tcp_retransmit_pct": 0.01}
PLAIN = "qdisc noqueue 0: root refcnt 2"


def rules(metrics, qdisc=PLAIN):
    return [(i.rule, i.confidence) for i in diagnose_performance({**HEALTHY, **metrics}, qdisc)]


def test_healthy_measurements_raise_nothing():
    assert rules({}) == []


@pytest.mark.parametrize("metrics,qdisc,expected", [
    ({"rtt_avg_ms": 10.4}, "qdisc netem 8001: root limit 100000 delay 10ms", ("high-latency", "high")),
    ({"rtt_avg_ms": 10.4}, PLAIN, ("high-latency", "medium")),
    ({"ping_loss_pct": 4.0}, "qdisc netem 8001: root loss 5%", ("packet-loss", "high")),
    # The rule found in the qdisc must be the one that explains the symptom.
    ({"ping_loss_pct": 4.0}, "qdisc netem 8001: root delay 10ms", ("packet-loss", "medium")),
    ({"tcp_retransmit_pct": 2.0}, PLAIN, ("tcp-retransmits", "medium"))])
def test_performance_rules(metrics, qdisc, expected):
    assert rules(metrics, qdisc) == [expected]


def test_unmeasured_values_are_limitations_not_zeros():
    found = diagnose_performance({"rtt_avg_ms": 50.0}, None)
    assert len(found) == 1
    assert "udp_loss_pct was not measured" in found[0].limitations


def fortio(codes, count):
    return json.dumps({"RetCodes": codes, "DurationHistogram": {
        "Count": count, "Percentiles": [{"Percentile": 50, "Value": 0.0004},
                                        {"Percentile": 99, "Value": 0.002}]}})


def test_fortio():
    good = parse_fortio(fortio({"200": 500}, 500))
    assert good == {"http_error_pct": 0, "http_p50_ms": 0.4, "http_p99_ms": 2.0}
    bad = parse_fortio(fortio({"200": 400, "-1": 100}, 500))
    assert bad == {"http_error_pct": 20, "http_p50_ms": None, "http_p99_ms": None}
    for text in ("", "[]", fortio({}, 0)):
        with pytest.raises(ParseError):
            parse_fortio(text)


def test_retransmit_share_needs_the_segment_size():
    doc = {"start": {"test_start": {"protocol": "TCP"}, "tcp_mss_default": 1000},
           "end": {"sum_received": {"bits_per_second": 1}, "sum_sent": {"retransmits": 5, "bytes": 1e6}}}
    assert parse_iperf3(json.dumps(doc))["tcp_retransmit_pct"] == 0.5
    del doc["start"]["tcp_mss_default"]
    assert parse_iperf3(json.dumps(doc))["tcp_retransmit_pct"] is None


DROP = {"source": {"pod_name": "outsider"}, "destination": {"pod_name": "bench-server"},
        "l4": {"TCP": {"source_port": 40000, "destination_port": 5201}}, "is_reply": False,
        "verdict": "DROPPED", "drop_reason_desc": "POLICY_DENIED"}


def test_flows_are_grouped_and_drops_come_first(monkeypatch):
    ok = {**DROP, "verdict": "FORWARDED", "source": {"labels": ["reserved:host"]}}
    monkeypatch.setattr(observe, "hubble", lambda *a: [ok, ok, ok, DROP])
    rows = observe.flows(["n1"])
    assert [(r["source"], r["verdict"], r["reason"], r["events"]) for r in rows] == [
        ("outsider", "DROPPED", "POLICY_DENIED", 1), ("host", "FORWARDED", None, 3)]


def test_observation_of_a_denied_pod_leads_to_the_policy_rule(monkeypatch):
    service = {"spec": {"ports": [{"port": 5201, "targetPort": 5201}], "selector": {"role": "server"}}}

    def kubectl(*args, timeout=30):
        text = " ".join(args)
        if "get svc" in text:
            return json.dumps(service)
        if "endpointslices" in text:
            return json.dumps({"items": [{"endpoints": [{"conditions": {"ready": True}}]}]})
        if "dig" in args:
            return ";; ->>HEADER<<- opcode: QUERY, status: NOERROR, id: 1"
        if "ss" in args:
            return "LISTEN 0 5 *:5201 *:*\nLISTEN 0 5 *:8080 *:*\n"
        if "nc" in args:
            raise lab.LabError("nc: connect to 10.0.0.1 port 5201 (tcp) timed out")
        return "pod/bench-server" if "pods" in args else "worker"

    monkeypatch.setattr(observe, "kubectl", kubectl)
    monkeypatch.setattr(observe, "hubble", lambda *a: [DROP])
    seen = observe.observe("outsider")
    assert seen.pod_listening_ports == (5201, 8080) and seen.ready_endpoints == 1
    assert [i.rule for i in diagnose(seen)] == ["policy-denied"]
    with pytest.raises(ValueError):
        observe.observe("bench-client; id")


@pytest.mark.parametrize("output,status", [
    (";; communications error to 10.96.0.10#53: timed out\n;; no servers could be reached", "TIMEOUT"),
    (";; ->>HEADER<<- opcode: QUERY, status: NXDOMAIN, id: 7", "NXDOMAIN"), ("", None)])
def test_dns_status(monkeypatch, output, status):
    monkeypatch.setattr(observe, "kubectl", lambda *a, **k: output)
    assert observe._dns_status("bench-client", "x") == status
