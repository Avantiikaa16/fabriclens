"""Read configuration snapshots from the lab, and set the changes it can reproduce."""

from __future__ import annotations

import json
import subprocess
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import lab
from .lab import LabError, kubectl

ROOT = Path(__file__).resolve().parents[2]
RANKS = ("torch-rank-0", "torch-rank-1")
WIREGUARD = "cilium/enable-wireguard"
TRAINER_CPU = "pod/trainer/resources/limits/cpu"
CILIUM = ("-n", "kube-system", "-l", "k8s-app=cilium", "--field-selector=status.phase=Running")
SETTLE_SECONDS = 15


def snapshot() -> dict[str, str]:
    """Flat {path: value} view of the configuration that can affect the workload."""
    out: dict[str, str] = {}
    config = json.loads(kubectl("-n", "kube-system", "get", "cm", "cilium-config", "-o", "json"))
    for key, value in config["data"].items():
        out[f"cilium/{key}"] = value
    for pod in json.loads(kubectl("get", "pods", "-o", "json"))["items"]:
        role = pod["metadata"]["labels"].get("role", pod["metadata"]["name"])
        spec = pod["spec"]["containers"][0]
        found = {"image": spec["image"]}
        for kind, values in (spec.get("resources") or {}).items():
            if isinstance(values, dict):
                found |= {f"resources/{kind}/{k}": v for k, v in values.items()}
        for key, value in (pod["metadata"].get("annotations") or {}).items():
            if key.startswith("kubernetes.io/"):
                found[f"annotations/{key}"] = value
        out |= {f"pod/{role}/{k}": v for k, v in found.items()}
    for policy in json.loads(kubectl("get", "networkpolicies", "-o", "json"))["items"]:
        out[f"networkpolicy/{policy['metadata']['name']}/spec"] = json.dumps(
            policy["spec"], sort_keys=True)
    for role, pod in (("client", lab.BENCH_POD), ("trainer", lab.TRAINER_POD)):
        out[f"pod/{role}/qdisc"] = "netem" if "netem" in lab.qdisc(pod=pod) else "none"
    return out


def _generation() -> str:
    return kubectl("-n", "kube-system", "get", "ds", "cilium", "-o",
                   "jsonpath={.metadata.generation}")


def encrypted_bytes() -> int:
    """Bytes sent through the WireGuard interface of the client's node. No interface: 0."""
    agent = kubectl("get", "pods", *CILIUM[:-1],
                    "--field-selector=status.phase=Running,spec.nodeName="
                    + lab.placement()[lab.CLIENT]["node"], "-o", "name").split()[0]
    return int(kubectl("-n", "kube-system", "exec", agent, "-c", "cilium-agent", "--", "sh", "-c",
                       "cat /sys/class/net/cilium_wg0/statistics/tx_bytes 2>/dev/null || echo 0"))


def path_is_encrypted() -> bool:
    """Send 200 kB between the pods and see whether it left through WireGuard."""
    target = lab.placement()[lab.SERVER]["ip"]
    before = encrypted_bytes()
    kubectl("exec", lab.CLIENT, "--", "ping", "-q", "-c", "200", "-i", "0.005", "-s", "1000",
            "-w", "5", target)
    return encrypted_bytes() - before >= 200_000


def set_wireguard(value: str | None) -> None:
    """Install Cilium with the baseline values, plus WireGuard when value is "true".

    The agents restart even if nothing changed, and the wait afterwards is the same. Every
    leg of an experiment therefore starts from an equally disturbed, equally settled network.
    """
    generation = _generation()
    versions = dict(line.split("=", 1) for line in
                    (ROOT / "scripts/versions.env").read_text().split())
    command = ["helm", "upgrade", "cilium", "cilium", "--repo", "https://helm.cilium.io",
               "--version", versions["CILIUM_VERSION"], "--kube-context", "kind-fabriclens",
               "-n", "kube-system", "-f", str(ROOT / "infrastructure/helm/cilium-values.yaml")]
    if value == "true":
        command += ["--set", "encryption.enabled=true", "--set", "encryption.type=wireguard"]
    try:
        done = subprocess.run(command, check=False, capture_output=True, text=True, timeout=90)
    except subprocess.TimeoutExpired as exc:
        raise LabError("helm upgrade timed out") from exc
    if done.returncode:
        raise LabError(f"helm upgrade: {done.stderr.strip()}")
    if _generation() == generation:
        kubectl("-n", "kube-system", "rollout", "restart", "ds/cilium")
    kubectl("-n", "kube-system", "rollout", "status", "ds/cilium", "--timeout=3m", timeout=200)
    restarted = time.monotonic()

    # Trust what the agents run, not what was requested.
    want = "Wireguard" if value == "true" else "Disabled"
    agents = kubectl("get", "pods", *CILIUM, "-o", "name").split()
    for agent in agents:
        for _ in range(15):
            try:
                status = kubectl("-n", "kube-system", "exec", agent, "-c", "cilium-agent", "--",
                                 "cilium-dbg", "encrypt", "status")
            except LabError as exc:
                status = str(exc)
            if want in status:
                break
            time.sleep(1)
        else:
            raise LabError(f"{agent} does not report encryption {want}: {status}")

    # The agents report WireGuard about 10 seconds before pod traffic uses it.
    wanted = value == "true"
    while path_is_encrypted() != wanted:
        if time.monotonic() - restarted > 90:
            raise LabError(f"pod traffic is {'not' if wanted else 'still'} encrypted after 90 s")
        time.sleep(1)
    time.sleep(max(0, SETTLE_SECONDS - (time.monotonic() - restarted)))


def set_trainer_cpu(value: str | None) -> None:
    if value is None:
        raise LabError("a CPU limit cannot be removed from a running pod")
    patch = json.dumps({"spec": {"containers": [
        {"name": "tools", "resources": {"limits": {"cpu": value}}}]}})
    for pod in RANKS:
        kubectl("patch", "pod", pod, "--subresource", "resize", "--patch", patch)
        for _ in range(30):
            applied = kubectl("get", "pod", pod, "-o",
                              "jsonpath={.status.containerStatuses[?(@.name=='tools')].resources.limits.cpu}")
            if applied == value:
                break
            time.sleep(0.5)
        else:
            raise LabError(f"{pod} still runs with CPU limit {applied}")


# Only changes listed here can be reproduced. Others are reported as untested suspects.
SETTERS: dict[str, Callable[[str | None], None]] = {
    WIREGUARD: set_wireguard,
    TRAINER_CPU: set_trainer_cpu,
}


def run_torch(iterations: int = 30) -> dict[str, float]:
    """One all-reduce and DDP run with one rank on each worker node."""
    master = kubectl("get", "pod", RANKS[0], "-o", "jsonpath={.status.podIP}")

    def rank(i: int) -> str:
        return kubectl("exec", RANKS[i], "--", "env", f"RANK={i}", "WORLD_SIZE=2",
                       f"MASTER_ADDR={master}", "MASTER_PORT=29500", "python", "/bench.py",
                       "--sizes", "4194304", "--iterations", str(iterations),
                       "--timeout-s", "60", timeout=90)

    with ThreadPoolExecutor(2) as pool:
        output, _ = pool.map(rank, (0, 1))  # unpacking raises if either rank failed
    doc = json.loads(output.strip().splitlines()[-1])
    nodes = {r["node"] for r in doc["environment"]["ranks"]}
    if len(nodes) != 2:
        raise LabError(f"ranks are not on two nodes: {nodes}")
    return doc["metrics"]


def torch_once() -> dict:
    result: dict = {"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "metrics": {}, "errors": {}}
    try:
        result["metrics"] = run_torch()
    except (LabError, ValueError, KeyError, IndexError) as exc:
        result["errors"]["torch"] = str(exc)
    return result


def measure_once(server_ip: str) -> dict:
    """iperf3 and ping, then PyTorch. Sequential so they do not compete."""
    result = lab.run_once(server_ip, seconds=1, tools=("tcp", "ping"))
    torch = torch_once()
    result["metrics"].update(torch["metrics"])
    result["errors"].update(torch["errors"])
    return result
