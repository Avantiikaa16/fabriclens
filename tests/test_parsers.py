"""Inputs here are hand-written in each tool's output format; they are not measurements."""

import json

import pytest

from fabriclens.parsers import ParseError, parse_iperf3, parse_ping


def iperf(protocol, end):
    return json.dumps({"start": {"test_start": {"protocol": protocol}}, "end": end})


def test_tcp_uses_receiver_rate():
    out = parse_iperf3(iperf("TCP", {
        "sum_sent": {"bits_per_second": 11e9, "retransmits": 7},
        "sum_received": {"bits_per_second": 10e9},
        "cpu_utilization_percent": {"host_total": 50.0, "remote_total": 60.0}}))
    assert out["tcp_throughput_bps"] == 10e9
    assert out["tcp_retransmits"] == 7
    assert out["cpu_receiver_pct"] == 60.0


def test_missing_retransmits_is_none_not_zero():
    out = parse_iperf3(iperf("TCP", {"sum_sent": {}, "sum_received": {"bits_per_second": 1.0}}))
    assert out["tcp_retransmits"] is None
    assert out["cpu_sender_pct"] is None


def test_udp_prefers_receiver_summary():
    out = parse_iperf3(iperf("UDP", {
        "sum": {"bits_per_second": 100.0, "packets": 10, "lost_percent": 0, "jitter_ms": 0},
        "sum_received": {"bits_per_second": 90.0, "packets": 9, "lost_percent": 10.0,
                         "jitter_ms": 0.2}}))
    assert (out["udp_throughput_bps"], out["udp_loss_pct"], out["udp_jitter_ms"]) == (90, 10, 0.2)


def test_old_udp_summary_does_not_report_sender_rate_as_throughput():
    out = parse_iperf3(iperf("UDP", {"sum": {
        "bits_per_second": 100.0, "packets": 10, "lost_percent": 1.0, "jitter_ms": 0.1}}))
    assert out["udp_throughput_bps"] is None
    assert out["udp_loss_pct"] == 1.0


@pytest.mark.parametrize("text", [
    "", "[]", '{"error": "unable to connect to server"}', iperf("TCP", {}), iperf("UDP", {}),
    iperf("SCTP", {})])
def test_unusable_iperf3_output_raises(text):
    with pytest.raises(ParseError):
        parse_iperf3(text)


def test_ping_iputils_and_busybox():
    a = parse_ping("10 packets transmitted, 9 received, 10% packet loss, time 9ms\n"
                   "rtt min/avg/max/mdev = 0.040/0.055/0.100/0.010 ms")
    b = parse_ping("4 packets transmitted, 4 packets received, 0% packet loss\n"
                   "round-trip min/avg/max = 0.1/0.2/0.3 ms")
    assert a["ping_loss_pct"] == pytest.approx(10) and a["rtt_avg_ms"] == 0.055
    assert b["ping_loss_pct"] == 0 and b["rtt_avg_ms"] == 0.2


def test_total_loss_has_no_rtt():
    out = parse_ping("5 packets transmitted, 0 received, 100% packet loss, time 4000ms")
    assert out["ping_loss_pct"] == 100 and out["rtt_avg_ms"] is None


def test_ping_without_summary_raises():
    with pytest.raises(ParseError):
        parse_ping("ping: bad address 'x'")
