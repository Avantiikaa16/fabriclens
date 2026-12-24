# Architecture

FabricLens has two labs that never touch each other, and one program that tests both. The
router lab is described in [ROUTING.md](ROUTING.md).

## The Kubernetes lab

```mermaid
flowchart TB
  subgraph laptop[One computer, one Linux kernel]
    subgraph cp[control-plane node]
      api[Kubernetes API]
      prom[Prometheus] --> graf[Grafana]
    end
    subgraph w1[worker node]
      server[bench-server<br/>iperf3 and HTTP]
      t0[torch-rank-0]
      c1[Cilium agent and Hubble]
    end
    subgraph w2[worker2 node]
      client[bench-client]
      local[bench-local<br/>iperf3 and HTTP]
      out[outsider]
      t1[torch-rank-1]
      c2[Cilium agent and Hubble]
    end
    client -->|cross-node test, VXLAN| server
    client -->|same-node test| local
    t0 <-->|all-reduce, VXLAN| t1
    out -. denied by policy .-x server
    prom -. scrapes .-> c1
    prom -. scrapes .-> c2
  end
```

The control-plane node runs a Cilium agent too; it is left out of the drawing.

## The program

```mermaid
flowchart LR
  browser[Browser] -->|localhost only| fapi[FastAPI]
  cli[Command line, CI] --> core
  fapi -->|fixed commands,<br/>bounded numbers| core
  subgraph core[Python package]
    measure[Measure<br/>lab, cluster, netlab] --> decide[Decide<br/>regression]
    decide --> suspect[Rank changes<br/>correlate]
    suspect --> prove[Reproduce and revert<br/>investigate, incident]
    look[Look<br/>observe] --> explain[Explain<br/>diagnostics]
  end
  measure --> k8s[Kubernetes lab]
  look --> k8s
  measure --> routers[Router lab]
  core --> files[(results/*.json)]
```

## Decisions worth explaining

| Decision | Reason |
|---|---|
| Results are JSON files, not a database | One user and a few hundred results. Files can be read, compared and committed |
| The API has no field for a host, pod or command | A caller cannot aim a test at anything outside the lab |
| One test at a time | Two tests would share a path and spoil each other |
| Fault cleanup has two independent paths | The program removes the fault; if it is killed, a timer inside the pod does |
| Fault injection runs in a helper container | The PyTorch container keeps no privileges |
| Prometheus has a fixed list of targets | It then needs no access to the Kubernetes API |
| Diagnosis uses fixed rules, not a language model | The same evidence always gives the same answer, and each rule can be tested |
