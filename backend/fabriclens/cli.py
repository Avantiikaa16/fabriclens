"""Command line: gate (CI check), bench, experiment, incident and clear.

Gate exit codes: 0 no regression proven, 1 regression, 2 not enough evidence, 3 bad input.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

from . import cluster, incident, lab, observe
from .diagnostics import diagnose, diagnose_performance
from .investigate import Outcome, reproduce
from .regression import METRICS, Samples, Verdict, compare


def load(path: str) -> tuple[Samples, dict]:
    doc = json.loads(Path(path).read_text(encoding="utf-8"))
    runs = doc["runs"]
    if not runs:
        raise ValueError(f"{path}: no runs")
    names = {k for run in runs for k in run["metrics"]} & METRICS.keys()
    # A metric missing from one run stays None so it cannot be mistaken for 0.
    return {n: [run["metrics"].get(n) for run in runs] for n in names}, doc.get("config", {})


def gate(args: argparse.Namespace) -> int:
    try:
        base, base_cfg = load(args.baseline)
        cand, cand_cfg = load(args.candidate)
        if base_cfg != cand_cfg:
            raise ValueError(f"test configs differ, not comparable: {base_cfg} vs {cand_cfg}")
        rows = compare(base, cand)
        if not rows:
            raise ValueError("no known metrics to compare")
    except (OSError, KeyError, TypeError, AttributeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 3

    if args.json:
        print(json.dumps([r.to_dict() for r in rows], indent=2))
    else:
        for r in rows:
            scale, suffix = (100, "%") if r.threshold_kind == "relative" else (1, f" {r.unit}")
            shift = "n/a" if r.worsening is None else f"{r.worsening * scale:+.1f}{suffix}"
            p = "n/a" if r.p_value is None else f"{r.p_value:.4f}"
            print(f"{r.verdict.value:<18} {r.metric:<20} worse by {shift:<14} p={p} {r.note}")

    verdicts = {r.verdict for r in rows}
    if Verdict.REGRESSION in verdicts:
        return 1
    return 2 if verdicts & {Verdict.INCONCLUSIVE, Verdict.INSUFFICIENT_DATA} else 0


def _save(kind: str, doc: dict) -> Path:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    path = Path("results") / f"{kind}-{stamp}.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    return path


def _measure(args: argparse.Namespace, where: dict, label: str, count: int) -> list[dict]:
    runs = []
    for i in range(count):
        result = lab.run_once(where[lab.SERVER]["ip"], args.seconds)
        shown = {k: round(v, 3) for k, v in result["metrics"].items()
                 if v is not None and k in METRICS}
        print(f"{label} {i + 1}/{count} {shown} {result['errors'] or ''}", flush=True)
        runs.append(result)
    return runs


def _config(args: argparse.Namespace, where: dict) -> dict:
    return {"runs": args.runs, "seconds": args.seconds,
            "same_node": where[lab.CLIENT]["node"] == where[lab.SERVER]["node"]}


def bench(args: argparse.Namespace) -> int:
    where = lab.placement()
    runs = _measure(args, where, "bench", args.runs)
    print(_save("bench", {"config": _config(args, where), "placement": where, "runs": runs}))
    return 0


def paths(args: argparse.Namespace) -> int:
    """Same node against different nodes, alternating so that drift affects both alike."""
    where = lab.placement()
    raw: dict[str, list[dict]] = {"same_node": [], "cross_node": []}
    for _ in range(args.runs):
        for label, server in (("same_node", lab.LOCAL), ("cross_node", lab.SERVER)):
            raw[label] += _measure(args, {lab.SERVER: where[server]}, label, 1)
    rows = compare(*(lab.as_samples(raw[k]) for k in ("same_node", "cross_node")))
    print(_save("paths", {"config": {"runs": args.runs, "seconds": args.seconds},
                          "placement": where, "comparison": [r.to_dict() for r in rows],
                          "raw": raw}))
    return 0


def check(args: argparse.Namespace) -> int:
    """Diagnose the live lab from one pod: connectivity first, then performance."""
    found = diagnose(observe.observe(args.source))
    if not found and args.source == lab.CLIENT:
        result = lab.run_once(lab.placement()[lab.SERVER]["ip"], 1)
        found = diagnose_performance(result["metrics"], lab.qdisc())
    print(json.dumps([i.to_dict() for i in found], indent=2) if found
          else "no rule matched: the checks found nothing wrong")
    return 1 if found else 0


def experiment(args: argparse.Namespace) -> int:
    spec = lab.Impairment(args.delay_ms, args.jitter_ms, args.loss_pct, args.rate_mbit)
    where = lab.placement()
    legs: dict[str, dict] = {}

    torch = args.workload == "torch"
    pod = lab.TRAINER_POD if torch else lab.BENCH_POD

    def measure(leg: str) -> dict:
        state = lab.qdisc(pod=pod)
        runs = [cluster.torch_once()] if torch else _measure(args, where, leg, 1)
        if torch:
            print(leg, runs[0]["metrics"], runs[0]["errors"] or "", flush=True)
        entry = legs.setdefault(leg, {"qdisc": [], "runs": []})
        entry["qdisc"].append(state)
        entry["runs"] += runs
        return lab.as_samples(runs)

    symptoms = {"allreduce_p50_ms", "ddp_step_p50_ms"} if torch else spec.expected_symptoms()
    result = reproduce(symptoms, measure, lambda: lab.impaired(spec, args.max_seconds, pod=pod),
                       rounds=args.runs)
    doc = result.to_dict()
    del doc["samples"]  # the raw runs in `legs` hold the same data with timestamps
    path = _save("experiment", {"config": _config(args, where), "placement": where,
                                "design": "interleaved", "workload": args.workload,
                                "impairment": vars(spec), **doc, "legs": legs})
    for name, rows in (("reproduction", result.reproduction), ("recovery", result.recovery)):
        for r in rows:
            print(f"{name:<13} {r.metric:<20} {r.baseline_median} -> {r.candidate_median} "
                  f"{r.unit}: {r.verdict.value}")
    print(f"{result.outcome.value}: {result.explanation}\n{path}")
    return 0 if result.outcome is Outcome.CONFIRMED else 1


def staged_incident(args: argparse.Namespace) -> int:
    """Stage a two-change incident on the lab, then investigate it blind."""
    injected = {cluster.WIREGUARD: "true", cluster.TRAINER_CPU: "4"}
    where = lab.placement()
    before = cluster.snapshot()
    if before.get(cluster.WIREGUARD) == "true" or before["pod/client/qdisc"] != "none":
        raise lab.LabError("the lab is not in its baseline state; run scripts/setup.sh")
    if before.get(cluster.TRAINER_CPU) in (None, injected[cluster.TRAINER_CPU]):
        raise lab.LabError("trainer pods lack the baseline CPU limit; run scripts/setup.sh")
    raw: dict[str, list[dict]] = {}

    def measure(label: str) -> dict:
        result = cluster.measure_once(where[lab.SERVER]["ip"])
        raw.setdefault(label, []).append(result)
        shown = {k: round(v, 2) for k, v in result["metrics"].items()
                 if v is not None and k in METRICS}
        print(f"{label} {len(raw[label])} {shown} {result['errors'] or ''}", flush=True)
        return lab.as_samples([result])

    def block(label: str) -> dict:
        for _ in range(args.runs):
            measure(label)
        return lab.as_samples(raw[label])

    try:
        cluster.set_wireguard(before.get(cluster.WIREGUARD))  # the same restart as later stages
        healthy = block("healthy")
        for path, value in injected.items():
            cluster.SETTERS[path](value)
        after = cluster.snapshot()
        degraded = block("degraded")
        report = incident.investigate(healthy, degraded, before, after, cluster.SETTERS,
                                      measure, args.runs)
    finally:
        for path in injected:
            cluster.SETTERS[path](before.get(path))
    leftover = [c.path for c in incident.diff(before, cluster.snapshot())]
    path = _save("incident", {"injected": injected, "placement": where, "rounds": args.runs,
                              "restored": not leftover, "leftover": leftover,
                              **report, "raw": raw})
    print(json.dumps(report["conclusion"], indent=2))
    print(f"lab restored: {not leftover} {leftover}\n{path}")
    found = report["conclusion"]
    return 0 if found["confirmed"] or found["confirmed_together"] else 1


def net(args: argparse.Namespace) -> int:
    from . import netlab, netops

    network = netlab.NetLab()
    policy = network.intent.policy
    if args.action == "deploy":
        network.deploy()
    elif args.action == "destroy":
        network.destroy()
        return 0
    elif args.action == "failover":
        faults = [netops.failover(network, f, args.trials) for f in args.fault or netops.FAULTS]
        for f in faults:
            print(f"{f['fault']:<12} median outage {f['median_outage_ms']:.0f} ms")
        print(_save("failover", {"faults": faults}))
        return 0 if all(f["always_recovered"] for f in faults) else 1
    elif args.action == "incident":
        doc = netops.routing_incident(network, args.runs)
        path = _save("routing", doc)
        path.with_suffix(".md").write_text(netops.markdown(doc), encoding="utf-8")
        print(json.dumps({**doc["conclusion"], "approval": doc["approval"]}, indent=2))
        print(path)
        return 0 if doc["approval"]["recommendation"] == "approve" else 1
    elif args.action == "capacity":
        doc = netops.capacity_run(network, args.demand, args.growth)
        print("\n".join(doc["recommendations"]))
        print(_save("capacity", doc))
        return 0
    elif args.action == "diagnose":
        print(json.dumps(netops.diagnose(network, policy), indent=2))
        return 0
    checks = netlab.validate(network, policy)
    for c in checks:
        print(f"{'ok  ' if c['ok'] else 'FAIL'}  {c['check']}: {c['evidence']}")
    return 0 if all(c["ok"] for c in checks) else 1


def serve(args: argparse.Namespace) -> int:
    import uvicorn  # optional dependency: the gate must work without it

    print(f"FabricLens: http://localhost:{args.port}", flush=True)
    uvicorn.run("fabriclens.api:app", host="127.0.0.1", port=args.port, log_level="warning")
    return 0


def clear(_: argparse.Namespace) -> int:
    for pod in (lab.BENCH_POD, lab.TRAINER_POD):
        lab.clear(pod=pod)
    print("no impairment active")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="fabriclens")
    sub = parser.add_subparsers(dest="command", required=True)
    g = sub.add_parser("gate", help="fail CI on a network performance regression")
    g.add_argument("baseline")
    g.add_argument("candidate")
    g.add_argument("--json", action="store_true")
    g.set_defaults(func=gate)
    b = sub.add_parser("bench", help="run a real benchmark between the lab pods")
    e = sub.add_parser("experiment", help="baseline, impair, revert and verify recovery")
    s = sub.add_parser("paths", help="compare same-node with cross-node traffic")
    s.set_defaults(func=paths)
    for p in (b, e, s):
        p.add_argument("--runs", type=int, choices=range(1, 31), default=5, metavar="1-30")
        p.add_argument("--seconds", type=int, choices=range(1, 31), default=2, metavar="1-30")
    b.set_defaults(func=bench)
    for flag in ("--delay-ms", "--jitter-ms", "--loss-pct", "--rate-mbit"):
        e.add_argument(flag, type=float, default=0)
    e.add_argument("--workload", choices=("bench", "torch"), default="bench",
                   help="measure network tools, or a PyTorch all-reduce, under the impairment")
    e.add_argument("--max-seconds", type=int, default=90,
                   help="the in-pod watchdog removes each round's impairment after this long")
    e.set_defaults(func=experiment)
    # With 7 runs the bootstrap interval of a median no longer reaches the single most
    # extreme run, so one outlier cannot decide a verdict.
    i = sub.add_parser("incident", help="stage a real incident and investigate it blind")
    i.add_argument("--runs", type=int, choices=range(5, 31), default=7, metavar="5-30")
    i.set_defaults(func=staged_incident)
    n = sub.add_parser("net", help="the BGP routing lab")
    n.set_defaults(func=net)
    actions = n.add_subparsers(dest="action", required=True)
    for name, text in (("deploy", "create the lab and validate it"), ("destroy", "remove the lab"),
                       ("validate", "check the running network against the intent"),
                       ("diagnose", "explain failed sessions and policy drift")):
        actions.add_parser(name, help=text)
    f = actions.add_parser("failover", help="measure the outage caused by each kind of failure")
    f.add_argument("--fault", action="append",
                   choices=("link-down", "withdraw", "silent", "silent-bfd"))
    f.add_argument("--trials", type=int, choices=range(1, 21), default=3, metavar="1-20")
    q = actions.add_parser("incident", help="stage a bad routing change and investigate it")
    q.add_argument("--runs", type=int, choices=range(5, 31), default=5, metavar="5-30")
    c = actions.add_parser("capacity", help="measure link use and project growth")
    c.add_argument("--demand", type=float, default=50, help="current demand in Mbit/s (assumed)")
    c.add_argument("--growth", type=float, default=5, help="percent per month (assumed)")
    v = sub.add_parser("serve", help="start the API and web interface on localhost")
    v.add_argument("--port", type=int, default=8080)
    v.set_defaults(func=serve)
    k = sub.add_parser("check", help="diagnose the live Kubernetes lab")
    k.add_argument("--source", choices=observe.SOURCES, default=lab.CLIENT)
    k.set_defaults(func=check)
    sub.add_parser("clear", help="remove any impairment").set_defaults(func=clear)
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except (lab.LabError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
