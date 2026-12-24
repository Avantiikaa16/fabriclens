"""Run real benchmarks and bounded impairments in the lab's own pods.

Pods, namespace and commands are fixed here: callers choose numbers, never targets or
shell text. The kubectl context is always the kind cluster, so a different current
context cannot redirect an experiment to another cluster.
"""

from __future__ import annotations

import json
import subprocess
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from .parsers import ParseError, parse_fortio, parse_iperf3, parse_ping
from .regression import Samples

KUBECTL = ("kubectl", "--context", "kind-fabriclens", "-n", "fabriclens-bench")
CLIENT, SERVER, LOCAL = "bench-client", "bench-server", "bench-local"
Pod = tuple[str, ...]  # arguments of `kubectl exec` that select a pod, and its container
BENCH_POD: Pod = (CLIENT,)
TRAINER_POD: Pod = ("torch-rank-0", "-c", "netem")
PIDFILE = "/tmp/fabriclens-watchdog.pid"
MAX_SECONDS = 600


class LabError(RuntimeError):
    pass


def kubectl(*args: str, timeout: float = 30) -> str:
    try:
        done = subprocess.run([*KUBECTL, *args], check=False, capture_output=True, text=True,
                              timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise LabError(f"timed out after {timeout}s: kubectl {' '.join(args)}") from exc
    if done.returncode:
        raise LabError(f"kubectl {' '.join(args)}: {done.stderr.strip() or done.stdout.strip()}")
    return done.stdout


Kubectl = Callable[..., str]


@dataclass(frozen=True)
class Impairment:
    """Egress impairment on the client pod's eth0. Zero means that effect is off."""

    delay_ms: float = 0
    jitter_ms: float = 0
    loss_pct: float = 0
    rate_mbit: float = 0

    def __post_init__(self) -> None:
        limits = {"delay_ms": 1000, "jitter_ms": 500, "loss_pct": 50, "rate_mbit": 100_000}
        for name, top in limits.items():
            if not 0 <= getattr(self, name) <= top:
                raise ValueError(f"{name} must be between 0 and {top}")
        if not (self.delay_ms or self.loss_pct or self.rate_mbit):
            raise ValueError("set at least one of delay, loss or rate")
        if self.jitter_ms > self.delay_ms:
            raise ValueError("jitter cannot exceed delay")

    def netem(self) -> list[str]:
        # The default 1000 packet queue would overflow and add loss nobody asked for.
        args = ["limit", "100000"]
        if self.delay_ms:
            args += ["delay", f"{self.delay_ms}ms"]
            if self.jitter_ms:
                args += [f"{self.jitter_ms}ms"]
        if self.loss_pct:
            args += ["loss", f"{self.loss_pct}%"]
        if self.rate_mbit:
            args += ["rate", f"{self.rate_mbit}mbit"]
        return args

    def expected_symptoms(self) -> set[str]:
        """Declared before measuring, so the test cannot be fitted to the result."""
        out = set()
        if self.delay_ms:
            out.add("rtt_avg_ms")
        if self.jitter_ms:
            out.add("udp_jitter_ms")
        if self.loss_pct:
            out.add("udp_loss_pct")
        if self.rate_mbit:
            out.add("tcp_throughput_bps")
        return out


def qdisc(run: Kubectl = kubectl, pod: Pod = BENCH_POD) -> str:
    return run("exec", *pod, "--", "tc", "qdisc", "show", "dev", "eth0").strip()


def clear(run: Kubectl = kubectl, pod: Pod = BENCH_POD) -> None:
    """Stop the watchdog and remove netem, then prove that it is gone. Idempotent."""
    script = (f"[ -f {PIDFILE} ] && kill $(cat {PIDFILE}) 2>/dev/null; rm -f {PIDFILE}; "
              "tc qdisc del dev eth0 root 2>/dev/null; true")
    run("exec", *pod, "--", "sh", "-c", script)
    if "netem" in qdisc(run, pod):
        raise LabError("netem is still present after cleanup")


@contextmanager
def impaired(spec: Impairment, max_seconds: int, run: Kubectl = kubectl,
             pod: Pod = BENCH_POD) -> Iterator[None]:
    """Apply `spec`, and remove it on exit.

    Cleanup has two independent paths: the `finally` here, and a watchdog inside the pod
    that removes netem after max_seconds even if this process is killed. The watchdog is
    armed first, so there is no moment when an impairment exists without one.
    """
    if not 1 <= max_seconds <= MAX_SECONDS:
        raise ValueError(f"max_seconds must be between 1 and {MAX_SECONDS}")
    if run("get", "pod", pod[0], "-o", "jsonpath={.spec.hostNetwork}").strip() == "true":
        raise LabError("refusing to impair a pod that uses the host network")
    if "netem" in qdisc(run, pod):
        raise LabError("an impairment is already active; run `fabriclens clear` first")
    watchdog = (f"setsid sh -c 'echo $$ > {PIDFILE}; sleep {max_seconds}; "
                f"tc qdisc del dev eth0 root; rm -f {PIDFILE}' >/dev/null 2>&1 </dev/null &")
    try:
        run("exec", *pod, "--", "sh", "-c", watchdog)
        run("exec", *pod, "--", "tc", "qdisc", "add", "dev", "eth0", "root", "netem",
            *spec.netem())
        yield
        if "netem" not in qdisc(run, pod):
            raise LabError("the watchdog removed the impairment early; results are invalid")
    finally:
        clear(run, pod)


def run_once(server_ip: str, seconds: int = 2, run: Kubectl = kubectl,
             tools: tuple[str, ...] = ("tcp", "udp", "ping", "http")) -> dict:
    """One sample: TCP, UDP, ping, then HTTP. Sequential so they do not compete.

    A failed tool adds an entry to `errors` and leaves its metrics absent.
    """
    limit = seconds + 25
    # A fixed 1200 byte payload avoids fragmentation inside the VXLAN tunnel.
    steps = [
        ("tcp", parse_iperf3, ["iperf3", "-c", server_ip, "-t", str(seconds), "--json"]),
        ("udp", parse_iperf3, ["iperf3", "-c", server_ip, "-u", "-b", "200M", "-l", "1200",
                               "-t", str(seconds), "--json"]),
        ("ping", parse_ping, ["ping", "-q", "-c", "50", "-i", "0.02", "-w", "15", server_ip]),
        # Below saturation, so this measures latency rather than how fast fortio can go.
        ("http", parse_fortio, ["fortio", "load", "-quiet", "-qps", "500", "-c", "4", "-p", "50,99",
                                "-r", "0.0001", "-t", f"{seconds}s", "-json", "-",
                                f"http://{server_ip}:8080/echo"]),
    ]
    metrics: dict[str, float | None] = {}
    errors: dict[str, str] = {}
    for name, parse, command in steps:
        if name not in tools:
            continue
        try:
            found = parse(run("exec", CLIENT, "--", *command, timeout=limit))
        except (LabError, ParseError) as exc:
            errors[name] = str(exc)
            continue
        if name == "udp":  # do not overwrite the CPU figures of the TCP test
            found = {k: v for k, v in found.items() if k.startswith("udp_")}
        metrics.update(found)
    return {"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "metrics": metrics, "errors": errors}


def placement(run: Kubectl = kubectl) -> dict:
    out = {}
    for pod in (CLIENT, SERVER, LOCAL):
        doc = json.loads(run("get", "pod", pod, "-o", "json"))
        out[pod] = {"node": doc["spec"]["nodeName"], "ip": doc["status"]["podIP"]}
    return out


def as_samples(runs: list[dict]) -> Samples:
    names = {k for r in runs for k in r["metrics"]}
    return {n: [r["metrics"].get(n) for r in runs] for n in sorted(names)}
