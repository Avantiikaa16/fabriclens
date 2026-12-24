import json
import time

import pytest
from fastapi.testclient import TestClient

from fabriclens import api, lab

RUN = {"time": "t", "errors": {}, "metrics": {"rtt_avg_ms": 0.3, "tcp_retransmits": None}}
A, B, C = (f"bench-20260101T00000{i}Z" for i in range(3))


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(api, "RESULTS", tmp_path)
    monkeypatch.setattr(api, "runner", api.Runner())
    for name, seconds in ((A, 1), (B, 1), (C, 2)):
        (tmp_path / f"{name}.json").write_text(
            json.dumps({"config": {"seconds": seconds}, "runs": [RUN] * 5}))
    (tmp_path / "secret.json").write_text("{}")
    return TestClient(api.app)


def test_list_detail_and_csv(client):
    assert [r["id"] for r in client.get("/api/results").json()] == [C, B, A]
    assert len(client.get(f"/api/results/{A}").json()["stages"]["bench"]) == 5
    rows = client.get(f"/api/results/{A}/csv").text.splitlines()
    assert "bench,1,t,rtt_avg_ms,0.3,ms" in rows
    assert "bench,1,t,tcp_retransmits,,segments" in rows


@pytest.mark.parametrize("bad", ["secret", "..%2Fsecret", "bench-1", "bench-20270101T000000Z"])
def test_unknown_results_are_404(client, bad):
    assert client.get(f"/api/results/{bad}").status_code == 404


def test_compare_requires_matching_settings(client):
    ok = client.get("/api/compare", params={"baseline": A, "candidate": B})
    assert ok.status_code == 200 and ok.json()[0]["metric"]
    assert client.get("/api/compare", params={"baseline": A, "candidate": C}).status_code == 422


@pytest.mark.parametrize("body", [
    {"kind": "shell"}, {"kind": "bench", "runs": 1000}, {"kind": "experiment"},
    {"kind": "experiment", "loss_pct": 99}, {"kind": "bench", "host": "example.com"},
    {"kind": "experiment", "delay_ms": "1; reboot"}, {"kind": "routing", "runs": 2},
    {"kind": "capacity", "demand": -5}, {"kind": "failover", "fault": "rm"}])
def test_bad_requests_start_nothing(client, body):
    assert client.post("/api/run", json=body).status_code == 422
    assert client.get("/api/run").json()["status"] == "idle"


def _finish(client):
    for _ in range(100):
        state = client.get("/api/run").json()
        if state["status"] != "running":
            return state
        time.sleep(0.1)
    raise AssertionError("run did not finish")


def test_run_lifecycle_allows_one_at_a_time(client, monkeypatch):
    script = f"import time; print('results/{A}.json', flush=True); time.sleep(1)"
    monkeypatch.setattr(api.RunRequest, "command", lambda self: [api.sys.executable, "-c", script])
    assert client.post("/api/run", json={"kind": "bench"}).status_code == 202
    assert client.post("/api/run", json={"kind": "bench"}).status_code == 409
    state = _finish(client)
    assert (state["status"], state["result"]) == ("finished", A)


def test_crashed_run_is_failed(client, monkeypatch):
    monkeypatch.setattr(api.RunRequest, "command",
                        lambda self: [api.sys.executable, "-c", "raise SystemExit('boom')"])
    client.post("/api/run", json={"kind": "bench"})
    state = _finish(client)
    assert state["status"] == "failed" and "boom" in state["log"][-1]


def test_unreachable_cluster_is_503_not_empty(client, monkeypatch):
    def down(*args, **kwargs):
        raise lab.LabError("connection refused")

    monkeypatch.setattr(lab, "kubectl", down)
    assert client.get("/api/cluster").status_code == 503


def test_foreign_host_header_is_rejected(client):
    assert client.get("/api/results", headers={"host": "evil.example"}).status_code == 400


def test_routing_lab_down_is_503(client, monkeypatch):
    monkeypatch.setattr(api.netlab.NetLab, "is_up", lambda self: False)
    for path in ("net", "net/checks", "net/routes/r1"):
        assert client.get(f"/api/{path}").status_code == 503


def test_unknown_router_is_404(client, monkeypatch):
    monkeypatch.setattr(api.netlab.NetLab, "is_up", lambda self: True)
    assert client.get("/api/net/routes/r9").status_code == 404


def test_hardware_report_gives_evidence_for_every_feature(client):
    assert all(f["evidence"] for f in client.get("/api/hardware").json())


@pytest.mark.parametrize("kind", ["routing", "failover", "capacity"])
def test_network_runs_map_to_fixed_commands(kind):
    command = api.RunRequest(kind=kind).command()
    assert command[4] == "net" and all(isinstance(a, str) for a in command)


@pytest.mark.parametrize("path", ["/api/k8s/diagnose/kube-dns", "/api/net/capture/r1/r2?what=host",
                                  "/api/net/capture/r1/r2?seconds=999"])
def test_probe_endpoints_reject_anything_outside_the_lab(client, path):
    assert client.get(path).status_code == 422


def test_probes_wait_for_a_running_test(client):
    api.runner.state = {"status": "running"}
    assert client.get("/api/k8s/performance").status_code == 409
