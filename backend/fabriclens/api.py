"""HTTP API and static frontend. Start with `fabriclens serve`; binds to localhost only.

Callers choose a test type and bounded numbers. There is no field for a host, pod or
command, so the API cannot be used to run arbitrary commands or reach other targets.
"""

from __future__ import annotations

import csv
import io
import json
import re
import signal
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import asdict
from pathlib import Path
from typing import Annotated, Literal

from fastapi import FastAPI, HTTPException, Query, Response
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, model_validator

from . import cluster, lab, netlab, netops, observe
from .diagnostics import diagnose, diagnose_performance
from .regression import METRICS, compare

RESULTS = cluster.ROOT / "results"
DIST = cluster.ROOT / "frontend/dist"
RESULT_ID = re.compile(r"(bench|paths|experiment|incident|routing|failover|capacity)-\d{8}T\d{6}Z")

app = FastAPI(title="FabricLens")
# Stops a malicious web page from reaching this API through DNS rebinding.
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "testserver"])


class RunRequest(BaseModel):
    model_config = {"extra": "forbid"}
    kind: Literal["bench", "paths", "experiment", "incident", "routing", "failover", "capacity"]
    runs: int = Field(5, ge=1, le=30)
    seconds: int = Field(1, ge=1, le=30)
    delay_ms: float = Field(0, ge=0, le=1000)
    jitter_ms: float = Field(0, ge=0, le=500)
    loss_pct: float = Field(0, ge=0, le=50)
    rate_mbit: float = Field(0, ge=0, le=100_000)
    workload: Literal["bench", "torch"] = "bench"
    demand: float = Field(50, gt=0, le=100_000)
    growth: float = Field(5, ge=0, le=100)

    def impairment(self) -> dict:
        return {k: getattr(self, k) for k in ("delay_ms", "jitter_ms", "loss_pct", "rate_mbit")}

    @model_validator(mode="after")
    def check(self) -> RunRequest:
        if self.kind == "experiment":
            lab.Impairment(**self.impairment())
        if self.kind not in ("failover", "capacity") and self.runs < 5:
            raise ValueError("comparisons need at least 5 runs")
        return self

    def command(self) -> list[str]:
        cli = [sys.executable, "-u", "-m", "fabriclens.cli"]
        if self.kind == "routing":
            return [*cli, "net", "incident", "--runs", str(self.runs)]
        if self.kind == "failover":
            return [*cli, "net", "failover", "--trials", str(min(self.runs, 20))]
        if self.kind == "capacity":
            return [*cli, "net", "capacity", "--demand", str(self.demand),
                    "--growth", str(self.growth)]
        args = [*cli, self.kind, "--runs", str(self.runs)]
        if self.kind != "incident":
            args += ["--seconds", str(self.seconds)]
        if self.kind == "experiment":
            args += ["--workload", self.workload]
            for name, value in self.impairment().items():
                args += [f"--{name.replace('_', '-')}", str(value)]
        return args

    def limit_seconds(self) -> int:
        per_run = {"incident": 420, "routing": 150, "failover": 120, "capacity": 60}.get(
            self.kind, 3 * (3 * self.seconds + 20))
        return 120 + self.runs * per_run


class Runner:
    """Runs one test at a time: concurrent tests would share and distort the same path."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.state: dict = {"status": "idle"}

    def start(self, request: RunRequest) -> dict:
        with self.lock:
            if self.state["status"] == "running":
                raise HTTPException(409, "A test is already running.")
            process = subprocess.Popen(request.command(), cwd=cluster.ROOT, text=True,
                                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            log: deque[str] = deque(maxlen=200)
            self.state = {"status": "running", "kind": request.kind, "started": time.time(),
                          "log": log, "result": None}
            state = self.state
        threading.Thread(target=self._watch, args=(process, state, request.limit_seconds()),
                         daemon=True).start()
        return self.view()

    @staticmethod
    def _watch(process: subprocess.Popen, state: dict, limit: int) -> None:
        # SIGINT, not SIGKILL: the command's own cleanup must still revert its changes.
        timer = threading.Timer(limit, process.send_signal, [signal.SIGINT])
        timer.start()
        for line in process.stdout:
            state["log"].append(line.rstrip())
            if match := RESULT_ID.search(line):
                state["result"] = match[0]
        process.wait()
        timed_out = not timer.is_alive()
        timer.cancel()
        # An unconfirmed experiment exits 1 but is still a finished, valid result.
        done = state["result"] is not None
        state["status"] = "finished" if done else "timed_out" if timed_out else "failed"

    def view(self) -> dict:
        return {**self.state, "log": list(self.state.get("log", []))}


runner = Runner()


def _load(result_id: str) -> dict:
    if not RESULT_ID.fullmatch(result_id):
        raise HTTPException(404, "No such result.")
    try:
        return json.loads((RESULTS / f"{result_id}.json").read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise HTTPException(404, "No such result.") from exc


def stages(doc: dict) -> dict[str, list[dict]]:
    """Raw runs by stage, whichever kind of result this is."""
    if "raw" in doc:
        return doc["raw"]
    if "legs" in doc:
        return {name: leg["runs"] for name, leg in doc["legs"].items()}
    return {"bench": doc["runs"]} if "runs" in doc else {}


@app.get("/api/cluster")
def cluster_state() -> dict:
    try:
        nodes = json.loads(lab.kubectl("get", "nodes", "-o", "json"))["items"]
        pods = json.loads(lab.kubectl("get", "pods", "-o", "json"))["items"]
        config = cluster.snapshot()
    except (lab.LabError, OSError) as exc:
        raise HTTPException(503, f"The lab cluster is not reachable. {exc}") from exc

    def ready(item: dict) -> bool:
        return any(c["type"] == "Ready" and c["status"] == "True"
                   for c in item["status"].get("conditions", []))

    return {
        "nodes": [{"name": n["metadata"]["name"], "ready": ready(n)} for n in nodes],
        "pods": [{"name": p["metadata"]["name"], "node": p["spec"].get("nodeName"),
                  "ready": ready(p)} for p in pods],
        "encryption": config.get(cluster.WIREGUARD) == "true",
        "impaired": any(v != "none" for k, v in config.items() if k.endswith("/qdisc")),
    }


@app.get("/api/metrics")
def metrics() -> dict:
    return {k: vars(v) for k, v in METRICS.items()}


@app.get("/api/results")
def results() -> list[dict]:
    out = []
    for path in RESULTS.glob("*.json"):
        if RESULT_ID.fullmatch(path.stem):
            doc = _load(path.stem)
            out.append({"id": path.stem, "kind": path.stem.split("-")[0],
                        "outcome": doc.get("outcome"), "workload": doc.get("workload"),
                        "impairment": doc.get("impairment"),
                        "conclusion": doc.get("conclusion"),
                        "approval": (doc.get("approval") or {}).get("recommendation")})
    return sorted(out, key=lambda r: r["id"].split("-")[1], reverse=True)


@app.get("/api/results/{result_id}")
def result(result_id: str) -> dict:
    doc = _load(result_id)
    report = RESULTS / f"{result_id}.md"
    if report.exists():
        doc["report"] = report.read_text(encoding="utf-8")
    return {**doc, "id": result_id, "stages": stages(doc)}


@app.get("/api/results/{result_id}/csv")
def result_csv(result_id: str) -> Response:
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["stage", "run", "time", "metric", "value", "unit"])
    for stage, runs in stages(_load(result_id)).items():
        for i, run in enumerate(runs, 1):
            for name, value in run["metrics"].items():
                # A missing value is an empty cell, never 0.
                writer.writerow([stage, i, run["time"], name, "" if value is None else value,
                                 METRICS[name].unit if name in METRICS else ""])
    return Response(out.getvalue(), media_type="text/csv", headers={
        "Content-Disposition": f'attachment; filename="{result_id}.csv"'})


@app.get("/api/compare")
def compare_results(baseline: str, candidate: str) -> list[dict]:
    a, b = _load(baseline), _load(candidate)
    if "runs" not in a or "runs" not in b:
        raise HTTPException(422, "Only two benchmark results can be compared.")
    if a["config"] != b["config"]:
        raise HTTPException(422, "These benchmarks used different settings.")
    return [c.to_dict() for c in compare(lab.as_samples(a["runs"]), lab.as_samples(b["runs"]))]


def _network() -> netlab.NetLab:
    network = netlab.NetLab()
    if not network.is_up():
        raise HTTPException(503, "The routing lab is not running. Start it with "
                                 "'fabriclens net deploy'.")
    return network


@app.get("/api/net")
def network_state() -> dict:
    try:
        network = _network()
        return {"routers": {r: {"asn": s["asn"], "host": network.intent.sites().get(r)}
                            for r, s in network.intent.routers.items()},
                "links": network.intent.doc["links"],
                "interfaces": network.interfaces(), "sessions": network.sessions(),
                "exits": {r: sorted(network.exits(r)) for r in network.intent.sites()}}
    except (lab.LabError, OSError) as exc:
        raise HTTPException(503, f"The routing lab is not readable. {exc}") from exc


@app.get("/api/net/routes/{router}")
def network_routes(router: str) -> list[dict]:
    network = _network()
    if router not in network.intent.routers:
        raise HTTPException(404, "No such router.")
    try:
        return network.routes(router)
    except lab.LabError as exc:
        raise HTTPException(503, str(exc)) from exc


@app.get("/api/net/checks")
def network_checks() -> list[dict]:
    network = _network()
    try:
        return netlab.validate(network, network.intent.policy)
    except lab.LabError as exc:
        raise HTTPException(503, str(exc)) from exc


def _idle() -> None:
    """Probes would distort a running measurement, and see its staged faults."""
    if runner.view()["status"] == "running":
        raise HTTPException(409, "A test is running. Try again when it has finished.")


@app.get("/api/net/advertised/{router}")
def network_advertised(router: str) -> dict[str, list[str]]:
    network = _network()
    if router not in network.intent.routers:
        raise HTTPException(404, "No such router.")
    try:
        return {p.peer: network.advertised(router, p.peer) for p in network.intent.ports[router]}
    except lab.LabError as exc:
        raise HTTPException(503, str(exc)) from exc


@app.get("/api/net/diagnose")
def network_diagnose() -> list[dict]:
    _idle()
    network = _network()
    try:
        return netops.diagnose(network, network.intent.policy)
    except lab.LabError as exc:
        raise HTTPException(503, str(exc)) from exc


@app.get("/api/net/capture/{router}/{peer}")
def network_capture(router: str, peer: str, what: Literal["bgp", "all"] = "bgp",
                    seconds: Annotated[int, Query(ge=1, le=10)] = 4) -> dict:
    network = _network()
    if peer not in {p.peer for p in network.intent.ports.get(router, [])}:
        raise HTTPException(404, "No such link.")
    try:
        lines = netops.capture(network, router, peer, what, seconds).splitlines()
    except lab.LabError as exc:
        raise HTTPException(503, str(exc)) from exc
    return {"seconds": seconds, "lines": lines[:400], "truncated": len(lines) > 400}


@app.get("/api/k8s/flows")
def kubernetes_flows() -> list[dict]:
    try:
        where = lab.placement()
        return observe.flows(sorted({p["node"] for p in where.values()}))
    except (lab.LabError, OSError, ValueError) as exc:
        raise HTTPException(503, f"Hubble is not readable. {exc}") from exc


@app.get("/api/k8s/diagnose/{source}")
def kubernetes_diagnose(source: Literal["bench-client", "outsider"]) -> dict:
    """Follow the path to the server Service and explain what blocks it."""
    _idle()
    try:
        seen = observe.observe(source)
    except (lab.LabError, OSError, ValueError) as exc:
        raise HTTPException(503, f"The lab cluster is not readable. {exc}") from exc
    return {"observed": asdict(seen), "incidents": [i.to_dict() for i in diagnose(seen)]}


@app.get("/api/k8s/performance")
def kubernetes_performance() -> dict:
    """One short real measurement between the benchmark pods, then the performance rules."""
    _idle()
    try:
        result = lab.run_once(lab.placement()[lab.SERVER]["ip"], 1)
        found = diagnose_performance(result["metrics"], lab.qdisc())
    except (lab.LabError, OSError, ValueError) as exc:
        raise HTTPException(503, f"The lab cluster is not readable. {exc}") from exc
    return {**result, "incidents": [i.to_dict() for i in found]}


@app.get("/api/hardware")
def hardware() -> list[dict]:
    """What this machine can and cannot test. Detected, never assumed."""
    devices = Path("/sys/class/infiniband")
    rdma = sorted(p.name for p in devices.iterdir()) if devices.is_dir() else []
    release = Path("/proc/sys/kernel/osrelease")
    modules = Path("/lib/modules") / release.read_text().strip() if release.exists() else None
    rxe = bool(modules and any(modules.rglob("rdma_rxe.ko*")))
    vfs = [str(p) for p in Path("/sys/class/net").glob("*/device/sriov_totalvfs")]
    gpu = Path("/proc/driver/nvidia").exists()
    return [
        {"feature": "RDMA device (InfiniBand or RoCE)", "available": bool(rdma),
         "evidence": ", ".join(rdma) or "no device in /sys/class/infiniband"},
        {"feature": "Software RDMA (Soft-RoCE)", "available": rxe,
         "evidence": "rdma_rxe module found" if rxe else "this kernel has no rdma_rxe module"},
        {"feature": "SR-IOV", "available": bool(vfs),
         "evidence": ", ".join(vfs) or "no network card reports virtual functions"},
        {"feature": "GPUDirect RDMA", "available": bool(gpu and rdma),
         "evidence": "needs an NVIDIA GPU driver and an RDMA device; "
                     f"driver {'found' if gpu else 'not found'}, "
                     f"RDMA device {'found' if rdma else 'not found'}"},
    ]


@app.get("/api/run")
def run_state() -> dict:
    return runner.view()


@app.post("/api/run", status_code=202)
def run_start(request: RunRequest) -> dict:
    return runner.start(request)


if DIST.is_dir():
    app.mount("/", StaticFiles(directory=DIST, html=True))
