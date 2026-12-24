"""Parse benchmark tool output into metric dictionaries.

Rule used throughout: a value the tool did not report is None, never 0.
"""

from __future__ import annotations

import json
import re


class ParseError(ValueError):
    """The tool output is unusable, so the sample must be discarded, not zeroed."""


def parse_iperf3(text: str) -> dict[str, float | None]:
    """Parse `iperf3 --json` client output (TCP or UDP)."""
    try:
        doc = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ParseError(f"iperf3 output is not JSON: {exc}") from exc
    if not isinstance(doc, dict):
        raise ParseError("iperf3 output is not a JSON object")
    if doc.get("error"):
        raise ParseError(f"iperf3 reported: {doc['error']}")

    end = doc.get("end") or {}
    protocol = ((doc.get("start") or {}).get("test_start") or {}).get("protocol", "").upper()
    cpu = end.get("cpu_utilization_percent") or {}
    out: dict[str, float | None] = {
        "cpu_sender_pct": cpu.get("host_total"),
        "cpu_receiver_pct": cpu.get("remote_total"),
    }

    if protocol == "TCP":
        received = end.get("sum_received") or {}
        if received.get("bits_per_second") is None:
            raise ParseError("iperf3 TCP result has no receiver throughput")
        out["tcp_throughput_bps"] = received["bits_per_second"]
        # Absent on platforms without TCP_INFO: stays None.
        sent = end.get("sum_sent") or {}
        out["tcp_retransmits"] = sent.get("retransmits")
        # The count alone means little: 600 is nothing at 10 Gbit/s and a disaster at 1 Mbit/s.
        mss = (doc.get("start") or {}).get("tcp_mss_default")
        segments = (sent.get("bytes") or 0) / mss if mss else 0
        out["tcp_retransmit_pct"] = (
            100 * out["tcp_retransmits"] / segments
            if segments and out["tcp_retransmits"] is not None else None)
    elif protocol == "UDP":
        # sum_received exists in newer iperf3; `sum` is the older combined summary.
        # `sum.bits_per_second` is the SENDER rate, so it is not used as throughput.
        received = end.get("sum_received") or {}
        summary = received if received.get("packets") else (end.get("sum") or {})
        if not summary.get("packets"):
            raise ParseError("iperf3 UDP result has no packets")
        out["udp_throughput_bps"] = received.get("bits_per_second")
        out["udp_jitter_ms"] = summary.get("jitter_ms")
        out["udp_loss_pct"] = summary.get("lost_percent")
    else:
        raise ParseError(f"unknown iperf3 protocol {protocol!r}")
    return out


_PING_COUNTS = re.compile(r"(\d+) packets transmitted, (\d+) (?:packets )?received")
_PING_RTT = re.compile(r"(?:rtt|round-trip) [\w/]+ = ([\d.]+)/([\d.]+)/([\d.]+)(?:/([\d.]+))?")


def parse_ping(text: str) -> dict[str, float | None]:
    """Parse iputils or busybox ping summaries. Total loss gives RTT None, not 0."""
    counts = _PING_COUNTS.search(text)
    if not counts or int(counts[1]) == 0:
        raise ParseError("ping output has no packet summary")
    sent, received = int(counts[1]), int(counts[2])
    rtt = _PING_RTT.search(text)
    return {
        "ping_loss_pct": 100.0 * (sent - received) / sent,
        "rtt_min_ms": float(rtt[1]) if rtt else None,
        "rtt_avg_ms": float(rtt[2]) if rtt else None,
        "rtt_max_ms": float(rtt[3]) if rtt else None,
    }


def parse_fortio(text: str) -> dict[str, float | None]:
    """Parse `fortio load -json -` output. Latency is None if any request failed.

    A failed request can return faster than a good one, so mixing them would flatter it.
    """
    try:
        doc = json.loads(text)
        total = doc["DurationHistogram"]["Count"]
        good = doc["RetCodes"].get("200", 0)
        found = {p["Percentile"]: p["Value"] * 1000
                 for p in doc["DurationHistogram"].get("Percentiles") or []}
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ParseError(f"fortio output is not usable: {exc}") from exc
    if not total:
        raise ParseError("fortio sent no requests")
    clean = good == total
    return {"http_error_pct": 100 * (total - good) / total,
            "http_p50_ms": found.get(50) if clean else None,
            "http_p99_ms": found.get(99) if clean else None}
