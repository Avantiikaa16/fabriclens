#!/usr/bin/env python3
"""Break the lab in known ways and check that `fabriclens check` names each fault.

Run from the project folder: PYTHONPATH=backend python3 scripts/check_diagnosis.py
Only the lab's own Service, policies and pods are changed. They are restored on exit.
"""

import sys
import time
from contextlib import contextmanager
from pathlib import Path

from fabriclens import lab, observe
from fabriclens.diagnostics import diagnose, diagnose_performance

MANIFEST = str(Path(__file__).resolve().parents[1] / "infrastructure/kubernetes/bench.yaml")


@contextmanager
def broken(*command: str):
    try:
        lab.kubectl(*command)
        time.sleep(3)  # let Cilium program the change
        yield
    finally:
        lab.kubectl("apply", "-f", MANIFEST)
        time.sleep(3)


def connectivity(**kw) -> list[str]:
    return [i.rule for i in diagnose(observe.observe(**{"source": "bench-client", **kw}))]


def performance() -> list[str]:
    result = lab.run_once(lab.placement()[lab.SERVER]["ip"], 1, tools=("tcp", "udp", "ping"))
    found = diagnose_performance(result["metrics"], lab.qdisc())
    return [f"{i.rule}/{i.confidence}" for i in found]


def patch(kind: str, path: str, value: str) -> tuple[str, ...]:
    return ("patch", kind, "bench-server", "--type=json",
            "-p", f'[{{"op":"replace","path":"{path}","value":{value}}}]')


failed = 0


def expect(name: str, got: list[str], want: list[str]) -> None:
    global failed
    failed += got != want
    print(f"{'ok  ' if got == want else 'FAIL'}  {name}: {got or 'nothing'}"
          + ("" if got == want else f", expected {want}"), flush=True)


expect("healthy lab, connectivity", connectivity(), [])
expect("healthy lab, performance", performance(), [])
expect("pod without permission", connectivity(source="outsider"), ["policy-denied"])
expect("Service that does not exist", connectivity(service="no-such-service"), ["service-missing"])
expect("wrong port", connectivity(port=81), ["wrong-service-port"])
with broken(*patch("svc", "/spec/selector", '{"role":"typo"}')):
    expect("Service selects no pod", connectivity(), ["selector-mismatch"])
with broken(*patch("svc", "/spec/ports/0/targetPort", "9999")):
    expect("wrong target port", connectivity(), ["wrong-target-port"])
with broken("delete", "networkpolicy", "allow-dns"):
    expect("DNS blocked by policy", connectivity()[:1], ["dns-failure"])
with lab.impaired(lab.Impairment(delay_ms=10), 60):
    expect("10 ms delay", performance(), ["high-latency/high"])
with lab.impaired(lab.Impairment(loss_pct=5), 60):
    got = performance()
    expect("5% loss", got, ["packet-loss/high", "tcp-retransmits/high"])
expect("healthy again, connectivity", connectivity(), [])
expect("healthy again, performance", performance(), [])
sys.exit(bool(failed))
