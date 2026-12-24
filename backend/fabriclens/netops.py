"""Operations on the routing lab: failover tests, diagnosis, investigation, capacity runs."""

from __future__ import annotations

import re
import time
from concurrent.futures import ThreadPoolExecutor
from statistics import median

from . import capacity, incident
from .lab import LabError, as_samples
from .netlab import NetLab, longest_gap, validate
from .netmodel import Policy, full_policy
from .regression import METRICS, Verdict, compare

PROBE_MS = 10
# fault: (description, seconds probed, extra policy)
FAULTS: dict[str, tuple[str, float, Policy]] = {
    "link-down": ("The r1-r2 interface goes down, so both routers notice at once", 3, {}),
    "withdraw": ("r4 stops advertising its routes to r2", 3, {}),
    "silent": ("The r1-r2 link drops every packet but stays up", 7, {}),
    "silent-bfd": ("Same silent failure, with BFD enabled on every router", 3,
                   {"r1/bfd": 1, "r2/bfd": 1, "r3/bfd": 1, "r4/bfd": 1}),
}
ROUTING_OPTIONS: dict[str, Policy] = {
    "Prefer r2": {"r1/local_pref/r2": 200, "r1/local_pref/r3": 100,
                  "r4/local_pref/r2": 200, "r4/local_pref/r3": 100},
    "Prefer r3": {"r1/local_pref/r2": 100, "r1/local_pref/r3": 200,
                  "r4/local_pref/r2": 100, "r4/local_pref/r3": 200},
    "Equal split (ECMP)": {"r1/local_pref/r2": 100, "r1/local_pref/r3": 100, "r1/multipath": 2,
                           "r4/local_pref/r2": 100, "r4/local_pref/r3": 100, "r4/multipath": 2},
}
# The staged incident: one harmful change and one that cannot matter while r2 is preferred.
INCIDENT: Policy = {"r1/local_pref/r3": 300, "r1/multipath": 2}


# Failover

def _inject(lab: NetLab, fault: str, policy: Policy) -> None:
    if fault == "link-down":
        lab.link("r1", "r2", up=False)
    elif fault == "withdraw":
        lab.apply({**policy, "r4/withdraw/r2": 1}, wait=False)
    else:
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(lambda ends: lab.shape(*ends, loss_pct=100),
                          (("r1", "r2"), ("r2", "r1"))))


def _repair(lab: NetLab, fault: str, policy: Policy) -> None:
    if fault == "link-down":
        lab.link("r1", "r2", up=True)
    elif fault == "withdraw":
        lab.apply(policy, wait=False)
    else:
        lab.shape("r1", "r2")
        lab.shape("r2", "r1")
    lab.wait_converged(policy)


def failover(lab: NetLab, fault: str, trials: int, log=print) -> dict:
    """Outage seen by a host sending a probe every 10 ms while the primary path fails."""
    text, seconds, extra = FAULTS[fault]
    policy = {**lab.intent.policy, **extra}
    a, b = lab.intent.sites()
    host, target = lab.intent.sites()[a], str(lab.intent.site(b)[0][10])
    count = int(seconds * 1000 / PROBE_MS)
    runs = []
    try:
        lab.apply(policy)
        for i in range(trials):
            before = lab.exits(a)
            with ThreadPoolExecutor(1) as pool:
                # `|| true`: ping exits 1 when replies are missing, which is the point here.
                probe = pool.submit(
                    lab.run, host, "sh", "-c",
                    f"ping -D -c {count} -i {PROBE_MS / 1000} -W 1 {target} || true",
                    timeout=seconds + 30)
                try:
                    time.sleep(0.8)
                    _inject(lab, fault, policy)
                    output = probe.result()
                    after = lab.exits(a)
                finally:
                    _repair(lab, fault, policy)
            run = {"outage_ms": longest_gap(output, PROBE_MS, count),
                   "exit_before": sorted(before), "exit_after": sorted(after),
                   "recovered": f"icmp_seq={count} ttl" in output,
                   "exit_restored": sorted(lab.exits(a))}
            log(f"{fault} {i + 1}/{trials} {run}", flush=True)
            runs.append(run)
    finally:
        lab.apply(lab.intent.policy)
    return {"fault": fault, "description": text, "probe_ms": PROBE_MS, "trials": runs,
            "median_outage_ms": median(r["outage_ms"] for r in runs),
            "always_recovered": all(r["recovered"] for r in runs)}


# Diagnosis

FILTERS = {"bgp": "tcp port 179", "all": ""}


def capture(lab: NetLab, router: str, peer: str, what: str = "bgp", seconds: int = 4) -> str:
    """tcpdump text from one end of a lab link. Stops by itself after `seconds` or 200 packets."""
    from .netlab import sh

    port = next(p for p in lab.intent.ports[router] if p.peer == peer)
    return sh("docker", "run", "--rm", "--network", f"container:{lab.container(router)}",
             lab.intent.doc["images"]["host"], "sh", "-c",
             f"timeout {int(seconds)} tcpdump -nn -v -l -c 200 -i {port.name} {FILTERS[what]} "
             "2>/dev/null; true", timeout=seconds + 20)


def capture_bgp(lab: NetLab, router: str, peer: str) -> dict[str, int]:
    """Count BGP packets by direction and message type on one link."""
    port = next(p for p in lab.intent.ports[router] if p.peer == peer)
    return count_bgp(capture(lab, router, peer), {str(port.v4.ip), str(port.v6.ip)})


def count_bgp(text: str, own: set[str]) -> dict[str, int]:
    counts = {"sent": 0, "received": 0, "update": 0, "keepalive": 0, "notification": 0}
    for line in text.splitlines():
        if m := re.search(r"([0-9a-f.:]+)\.\d+ > [0-9a-f.:]+\.\d+: ", line):
            counts["sent" if m[1] in own else "received"] += 1
        for kind in ("Update", "Keepalive", "Notification"):
            counts[kind.lower()] += len(re.findall(rf"\b{kind} Message", line))
    return counts


def diagnose(lab: NetLab, policy: Policy) -> list[dict]:
    """Explain sessions that are down and routes that are missing, from live evidence."""
    links = {(i["router"], i["peer"]): i for i in lab.interfaces()}
    down = {(s["router"], s["peer"]) for s in lab.sessions() if s["state"] != "Established"}
    pairs = sorted({tuple(sorted(x)) for x in down})
    found = [explain_session(a, b, links[a, b]["state"], links[b, a]["state"],
                             capture_bgp(lab, a, b)) for a, b in pairs]

    running, want = lab.running_policy(), full_policy(lab.intent, policy)
    for path in sorted(want):
        if running.get(path) != want[path]:
            router = path.split("/")[0]
            found.append({
                "symptom": f"{router} does not follow the intended routing policy",
                "evidence": [f"{path} is {running.get(path)} on the router, intent is {want[path]}"],
                "cause": "The router's configuration was changed outside the intent file.",
                "confidence": "high",
                "remediation": f"Restore {path} to {want[path]}, or update the intent file.",
                "verification": "fabriclens net validate"})
    return found


def explain_session(a: str, b: str, state_a: str, state_b: str, bgp: dict[str, int]) -> dict:
    evidence = [f"{a} interface {state_a}", f"{b} interface {state_b}",
                f"tcpdump on {a}: {bgp['sent']} BGP packets sent, {bgp['received']} received"]
    if "DOWN" in (state_a, state_b) or "LOWERLAYERDOWN" in (state_a, state_b):
        cause, confidence = "The link between the routers is down.", "high"
        fix = f"Bring the {a}-{b} interface back up and check who disabled it."
    elif bgp["received"] == 0:
        cause, confidence = "The link is up but packets do not get through.", "medium"
        fix = (f"Check loss and filtering on the {a}-{b} link. Enable BFD so that this kind "
               "of failure is detected faster.")
    elif bgp["notification"]:
        cause, confidence = "The routers reach each other but reject the session.", "medium"
        fix = "Compare AS numbers, addresses and timers on both routers."
    else:
        cause, confidence = "Packets flow, but the session is not up yet.", "low"
        fix = "Wait for the session to retry, then collect evidence again."
    return {"symptom": f"BGP session {a}-{b} is down", "evidence": evidence, "cause": cause,
            "confidence": confidence, "remediation": fix,
            "verification": "fabriclens net validate"}


# Investigation

def routing_incident(lab: NetLab, runs: int, log=print) -> dict:
    """Stage a bad routing change with a decoy, find it, fix it, and judge the fix."""
    base = dict(lab.intent.policy)
    problems = [c for c in validate(lab, base) if not c["ok"]]
    if problems:
        raise LabError(f"the lab does not match its intent: {problems}")
    raw: dict[str, list[dict]] = {}
    current = dict(base)

    def measure(label: str) -> dict:
        result = lab.measure()
        raw.setdefault(label, []).append(result)
        shown = {k: round(v / 1e6 if k.endswith("bps") else v, 1)
                 for k, v in result["metrics"].items() if k in METRICS and v is not None}
        log(f"{label} {len(raw[label])} {shown} {result['errors'] or ''}", flush=True)
        return as_samples([result])

    def block(label: str) -> dict:
        for _ in range(runs):
            measure(label)
        return as_samples(raw[label])

    def setter(path: str):
        def apply(value) -> None:
            current[path] = value
            lab.apply(current)
        return apply

    def snapshot() -> dict:
        return {f"routing/{k}": v for k, v in lab.running_policy().items()}

    try:
        healthy, before = block("healthy"), snapshot()
        current |= INCIDENT
        lab.apply(current)
        degraded, after = block("degraded"), snapshot()
        broken_checks = validate(lab, base)
        # Every changed setting can be replayed, so derive the setters from the diff.
        setters = {c.path: setter(c.path.removeprefix("routing/"))
                   for c in incident.diff(before, after)}
        report = incident.investigate(healthy, degraded, before, after, setters, measure, runs)

        # Fix only the confirmed cause and leave every other change in place.
        fixed = {**current, **INCIDENT}
        for path in report["conclusion"]["confirmed"]:
            fixed[path.removeprefix("routing/")] = before[path]
        lab.apply(fixed)
        verification = compare(healthy, block("fixed"), metrics=report["symptoms"] or None)

        options = {}
        for name, option in ROUTING_OPTIONS.items():
            lab.apply({**base, **option})
            samples = block(f"option:{name}")
            options[name] = {"policy": option,
                             "comparison": [c.to_dict() for c in compare(healthy, samples)]}
    finally:
        lab.apply(base)
    final_checks = validate(lab, base)
    return {"injected": INCIDENT, "rounds": runs, **report,
            "checks_during_incident": broken_checks,
            "verification": [c.to_dict() for c in verification],
            "options": options, "final_checks": final_checks,
            "approval": approval(report, verification, final_checks), "raw": raw}


def approval(report: dict, verification: list, checks: list[dict]) -> dict:
    """Recommend the fix only if every requirement is met. A person still decides."""
    confirmed = report["conclusion"]["confirmed"]
    healthy = (Verdict.NO_REGRESSION, Verdict.IMPROVEMENT)
    requirements = [
        ("A cause was reproduced alone and recovered when reverted", bool(confirmed)),
        ("With only that cause fixed, every symptom is back within its limit",
         bool(verification) and all(c.verdict in healthy for c in verification)),
        ("The network passes every validation check after the fix", all(c["ok"] for c in checks)),
    ]
    ok = all(met for _, met in requirements)
    changes = {c["path"]: c for c in report["changes"]}
    return {"recommendation": "approve" if ok else "do_not_approve",
            "change": [f"{p}: {changes[p]['after']} to {changes[p]['before']}" for p in confirmed],
            "requirements": [{"text": t, "met": m} for t, m in requirements]}


def markdown(doc: dict) -> str:
    """The incident report a reviewer reads."""
    def table(rows: list[dict]) -> list[str]:
        out = ["| Metric | Before | After | p | Verdict |", "|---|---|---|---|---|"]
        for r in rows:
            scale, unit = (1e6, "Mbit/s") if r["unit"] == "bit/s" else (1, r["unit"])
            a, b = (("not measured" if v is None else f"{v / scale:.2f} {unit}")
                    for v in (r["baseline_median"], r["candidate_median"]))
            p = "not tested" if r["p_value"] is None else f"{r['p_value']:.4f}"
            out.append(f"| {r['metric']} | {a} | {b} | {p} | {r['verdict']} |")
        return [*out, ""]

    approve = doc["approval"]
    lines = ["# Routing incident report", "",
             (f"**Recommendation: {approve['recommendation'].replace('_', ' ')}** "
              f"{'; '.join(approve['change']) or 'no change proposed'}"), "",
             *(f"- {'Met' if r['met'] else 'NOT met'}: {r['text']}"
               for r in approve["requirements"]), "",
             "The incident was staged on the lab. All numbers were measured.", "",
             "## What got worse", "", *table(doc["detection"]),
             "## What changed", "",
             *(f"- `{c['path']}`: {c['before']} to {c['after']}" for c in doc["changes"]), "",
             "## Suspects tested alone", ""]
    for s in doc["suspects"]:
        h = s["hypothesis"]
        lines += [f"### `{h['change']['path']}`", "", h["mechanism"], ""]
        if s["tested"]:
            lines += [f"Outcome: **{s['result']['outcome']}**. {s['result']['explanation']}", "",
                      "Applied:", "", *table(s["result"]["reproduction"]),
                      "Reverted:", "", *table(s["result"]["recovery"])]
    lines += ["## After fixing only the cause", "", *table(doc["verification"]),
              "## Alternative routing, compared with the healthy network", ""]
    for name, option in doc["options"].items():
        lines += [f"### {name}", "", *table(option["comparison"])]
    return "\n".join(lines)


# Capacity

def capacity_run(lab: NetLab, demand: float, growth_pct: float, log=print) -> dict:
    """Measure how each routing option spreads real traffic, then project growth."""
    a, b = lab.intent.sites()
    host, target = lab.intent.sites()[a], str(lab.intent.site(b)[0][10])
    links = [{"name": f"{x}-{y}", "ends": [x, y], "mbit": spec["mbit"]}
             for spec in lab.intent.doc["links"] for x, y in [spec["ends"]]]
    options = {}

    def counters() -> dict[str, int]:
        return {f"{i['router']}-{i['peer']}": i["tx_bytes"] for i in lab.interfaces()}

    try:
        for name, option in ROUTING_OPTIONS.items():
            lab.apply({**lab.intent.policy, **option})
            measured = []
            for load in (15, 30, 60, 90):
                start, t = counters(), time.monotonic()
                out = lab.run(host, "iperf3", "-c", target, "-u", "-P", "16", "-l", "1200",
                              "-b", f"{load * 1000 // 16}K", "-t", "2", "--json", timeout=30)
                end, elapsed = counters(), time.monotonic() - t
                got = capacity.udp_summary(out)
                rates = {k: (end[k] - start[k]) * 8 / 1e6 / got["seconds"] for k in end}
                measured.append({
                    "offered_mbit": load, "delivered_mbit": got["mbit"], "loss_pct": got["loss_pct"],
                    "window_s": round(elapsed, 2),
                    "links": {x["name"]: round(rates[x["name"]], 2) for x in links}})
                log(f"{name} {measured[-1]}", flush=True)
            options[name] = {"measured": measured, "shares": capacity.shares(measured)}
    finally:
        lab.apply(lab.intent.policy)
    return capacity.plan(links, options, demand, growth_pct)
