"""Deploy, configure and observe the routing lab.

All commands run inside the lab's own containers, which have no management network and
no route to the host. Router and interface names come from the intent file only.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from itertools import pairwise
from pathlib import Path

from . import netmodel
from .lab import LabError
from .netmodel import Intent, Policy
from .parsers import parse_iperf3, parse_ping

WORK = Path.home() / ".cache/fabriclens/network-lab"  # containerlab needs a real Linux path


def sh(*args: str, timeout: float = 30, stdin: str | None = None) -> str:
    try:
        done = subprocess.run(args, check=False, capture_output=True, text=True,
                              timeout=timeout, input=stdin)
    except subprocess.TimeoutExpired as exc:
        raise LabError(f"timed out after {timeout}s: {' '.join(args)}") from exc
    if done.returncode:
        raise LabError(f"{' '.join(args)}: {(done.stderr or done.stdout).strip()[-1500:]}")
    return done.stdout


class NetLab:
    def __init__(self, intent: Intent | None = None) -> None:
        self.intent = intent or Intent.load()

    def container(self, node: str) -> str:
        return f"clab-{self.intent.name}-{node}"

    def run(self, node: str, *args: str, **kw) -> str:
        return sh("docker", "exec", *(["-i"] if "stdin" in kw else []),
                  self.container(node), *args, **kw)

    def each(self, function, routers=None) -> list:
        """Run function(router) on all routers at once; raises if any fails."""
        routers = list(self.intent.routers if routers is None else routers)
        with ThreadPoolExecutor(max(1, len(routers))) as pool:
            return list(pool.map(function, routers))

    # Lifecycle

    def _containerlab(self, *args: str) -> str:
        # containerlab builds network namespaces, so its container is privileged. The lab
        # nodes it creates are not joined to any host or Docker network.
        return sh("docker", "run", "--rm", "--privileged", "--network", "host", "--pid", "host",
                  "-v", "/var/run/docker.sock:/var/run/docker.sock", "-v", "/run/netns:/run/netns",
                  "-v", f"{WORK}:{WORK}", "-w", str(WORK),
                  self.intent.doc["images"]["containerlab"], "containerlab", *args, timeout=240)

    def is_up(self) -> bool:
        names = sh("docker", "ps", "--format", "{{.Names}}").split()
        nodes = [*self.intent.routers, *self.intent.sites().values()]
        return all(self.container(n) in names for n in nodes)

    def deploy(self) -> None:
        """(Re)create the lab from the intent file and wait until it routes traffic."""
        self.destroy()
        WORK.mkdir(parents=True, exist_ok=True)
        for router in self.intent.routers:
            folder = WORK / router
            shutil.rmtree(folder, ignore_errors=True)
            folder.mkdir()
            (folder / "daemons").write_text(
                "bgpd=yes\nbfdd=yes\nvtysh_enable=yes\nzebra_options=\"-A 127.0.0.1\"\n"
                "bgpd_options=\"-A 127.0.0.1\"\nbfdd_options=\"-A 127.0.0.1\"\n")
            (folder / "vtysh.conf").write_text("service integrated-vtysh-config\n")
            (folder / "frr.conf").write_text(
                netmodel.render(self.intent, router, self.intent.policy))
        # JSON is valid YAML, which avoids a YAML dependency.
        (WORK / "topology.clab.yml").write_text(
            json.dumps(netmodel.containerlab_topology(self.intent), indent=1))
        self._containerlab("deploy", "-t", "topology.clab.yml", "--reconfigure")
        for router, ports in self.intent.ports.items():
            for p in ports:
                self.shape(router, p.peer)
        for host in self.intent.sites().values():
            self.run(host, "iperf3", "-s", "-D")
        self.wait_converged()

    def destroy(self) -> None:
        if (WORK / "topology.clab.yml").exists():
            self._containerlab("destroy", "-t", "topology.clab.yml", "--cleanup")

    def shape(self, router: str, peer: str, loss_pct: float = 0) -> None:
        """Set a link end to its intended speed and delay, plus optional loss."""
        p = next(p for p in self.intent.ports[router] if p.peer == peer)
        # About 50 ms of buffering at line rate: enough for TCP, without a huge queue.
        limit = max(50, int(p.mbit * 1e6 * 0.05 / 8 / 1500))
        self.run(router, "tc", "qdisc", "replace", "dev", p.name, "root", "netem",
                 "limit", str(limit), "delay", f"{p.delay_ms}ms", "rate", f"{p.mbit}mbit",
                 *(["loss", f"{loss_pct}%"] if loss_pct else []))

    def link(self, router: str, peer: str, up: bool) -> None:
        name = next(p.name for p in self.intent.ports[router] if p.peer == peer)
        self.run(router, "ip", "link", "set", name, "up" if up else "down")
        if up:  # Linux removes IPv6 addresses when an interface goes down; FRR restores them
            self.shape(router, peer)

    # Configuration

    def vtysh(self, router: str, command: str) -> str:
        return self.run(router, "vtysh", "-c", command)

    def running_policy(self) -> Policy:
        out: Policy = {}
        for part in self.each(lambda r: netmodel.parse_policy(
                r, self.vtysh(r, "show running-config"))):
            out |= part
        return out

    def check_syntax(self, router: str, config: str) -> None:
        """Ask the router's own parser. Raises LabError when it rejects the config."""
        self.run(router, "sh", "-c", "cat > /tmp/candidate.conf", stdin=config)
        self.run(router, "vtysh", "-C", "-f", "/tmp/candidate.conf")

    def apply(self, policy: Policy, wait: bool = True) -> list[str]:
        """Move the lab to `policy`. Validates every router before changing any."""
        running = self.running_policy()
        target = netmodel.full_policy(self.intent, policy)
        changed = sorted({p.split("/")[0] for p in target if running.get(p) != target[p]})
        configs = {r: netmodel.render(self.intent, r, policy) for r in changed}
        self.each(lambda r: self.check_syntax(r, configs[r]), changed)

        def reload(router: str) -> None:
            self.run(router, "python3", "/usr/lib/frr/frr-reload.py", "--reload",
                     "/tmp/candidate.conf", timeout=60)
            for family in ("ipv4", "ipv6"):  # re-evaluate policy now, without a session reset
                self.vtysh(router, f"clear bgp {family} unicast * soft")

        self.each(reload, changed)
        if wait:
            self.wait_converged(policy)
        after = self.running_policy()
        wrong = {p: after.get(p) for p in target if after.get(p) != target[p]}
        if wrong:
            raise LabError(f"routers did not accept the policy: {wrong}")
        return changed

    # Observation

    def sessions(self) -> list[dict]:
        def one(router: str) -> list[dict]:
            out = []
            doc = json.loads(self.vtysh(router, "show bgp summary json"))
            peers = {str(a): p.peer for p in self.intent.ports[router]
                     for a in (p.peer_v4, p.peer_v6)}
            for family, key in (("IPv4", "ipv4Unicast"), ("IPv6", "ipv6Unicast")):
                for address, s in (doc.get(key) or {}).get("peers", {}).items():
                    out.append({
                        "router": router, "peer": peers.get(address, address), "family": family,
                        "address": address, "asn": s.get("remoteAs"), "state": s.get("state"),
                        "uptime": s.get("peerUptime"), "received": s.get("pfxRcd"),
                        "sent": s.get("pfxSnt")})
            return out
        return [s for part in self.each(one) for s in part]

    def routes(self, router: str) -> list[dict]:
        """BGP table with every path, so rejected alternatives are visible too."""
        out = []
        for family in ("ipv4", "ipv6"):
            doc = json.loads(self.vtysh(router, f"show bgp {family} unicast json"))
            for prefix, paths in doc["routes"].items():
                for p in paths:
                    hops = [h["ip"] for h in p.get("nexthops", []) if h.get("scope") != "link-local"]
                    out.append({
                        "prefix": prefix, "via": self._peer(router, p.get("peerId", "")),
                        "next_hop": hops[0] if hops else None, "as_path": p.get("path", ""),
                        "local_pref": p.get("locPrf"), "best": bool(p.get("bestpath")),
                        "used": bool(p.get("bestpath") or p.get("multipath"))})
        return out

    def _peer(self, router: str, address: str) -> str:
        for p in self.intent.ports[router]:
            if address in (str(p.peer_v4), str(p.peer_v6)):
                return p.peer
        return "local"

    def advertised(self, router: str, peer: str) -> list[str]:
        p = next(p for p in self.intent.ports[router] if p.peer == peer)
        out = []
        for family, address in (("ipv4", p.peer_v4), ("ipv6", p.peer_v6)):
            doc = json.loads(self.vtysh(
                router, f"show bgp {family} unicast neighbors {address} advertised-routes json"))
            out += doc.get("advertisedRoutes", {})
        return sorted(out)

    def interfaces(self) -> list[dict]:
        out = []
        texts = self.each(lambda r: self.run(r, "ip", "-s", "-j", "link", "show"))
        for (router, ports), text in zip(self.intent.ports.items(), texts, strict=True):
            stats = {i["ifname"]: i for i in json.loads(text)}
            for p in ports:
                i = stats[p.name]
                rx, tx = i["stats64"]["rx"], i["stats64"]["tx"]
                out.append({"router": router, "peer": p.peer, "name": p.name,
                            "state": i["operstate"], "mbit": p.mbit, "delay_ms": p.delay_ms,
                            "tx_bytes": tx["bytes"], "rx_bytes": rx["bytes"],
                            "drops": rx["dropped"] + tx["dropped"],
                            "errors": rx["errors"] + tx["errors"]})
        return out

    def exits(self, router: str, family: str = "ipv4") -> set[str]:
        """Neighbors `router` forwards to for the other site, from the kernel table."""
        other = next(r for r in self.intent.sites() if r != router)
        prefix = str(self.intent.site(other)[0 if family == "ipv4" else 1])
        flag = [] if family == "ipv4" else ["-6"]
        found = json.loads(self.run(router, "ip", *flag, "-j", "route", "show", prefix) or "[]")
        hops = [h for route in found for h in (route.get("nexthops") or [route])]
        return {h["dev"].removeprefix("to-") for h in hops if "dev" in h}

    def reachable(self) -> dict[str, bool]:
        a, b = self.intent.sites()
        host, (v4, v6) = self.intent.sites()[a], self.intent.site(b)
        out = {}
        for family, address in (("IPv4", v4[10]), ("IPv6", v6[10])):
            try:
                self.run(host, "ping", "-c", "2", "-i", "0.1", "-W", "1", str(address))
                out[family] = True
            except LabError:
                out[family] = False
        return out

    def follows(self, policy: Policy) -> dict[str, tuple[bool, str]]:
        """Compare the exits in the kernel's routing table with what the policy implies."""
        out = {}
        for router in self.intent.sites():
            best, count = netmodel.expected_exits(self.intent, policy, router)
            for family in ("ipv4", "ipv6"):
                used = self.exits(router, family)
                out[f"{router} {family}"] = (
                    used <= best and len(used) == count,
                    (f"uses {', '.join(sorted(used)) or 'no exit'}; policy implies {count} of "
                    f"{', '.join(sorted(best)) or 'none'}"))
        return out

    def wait_converged(self, policy: Policy | None = None, timeout: float = 45) -> None:
        """Wait until sessions are up and traffic follows `policy` (default: the intent).

        Checking forwarding matters: a router can accept a policy and not act on it.
        """
        policy = self.intent.policy if policy is None else policy
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                if (all(s["state"] == "Established" for s in self.sessions())
                        and all(ok for ok, _ in self.follows(policy).values())):
                    return
            except (LabError, ValueError, KeyError):
                pass  # tables can be briefly unreadable while they change
            time.sleep(0.2)
        raise LabError(f"routing did not converge within {timeout}s")

    # Measurement

    def measure(self, seconds: int = 2, streams: int = 8) -> dict:
        """TCP throughput then RTT between the two sites, across the routers."""
        a, b = self.intent.sites()
        host, target = self.intent.sites()[a], str(self.intent.site(b)[0][10])
        metrics: dict[str, float | None] = {}
        errors: dict[str, str] = {}
        steps = (
            # The first second is discarded: it measures TCP slow start, not the path.
            ("tcp", parse_iperf3, ["iperf3", "-c", target, "-t", str(seconds), "-O", "1",
                                   "-P", str(streams), "--json"]),
            ("ping", parse_ping, ["ping", "-q", "-c", "20", "-i", "0.05", "-w", "5", target]))
        for name, parse, command in steps:
            try:
                metrics |= parse(self.run(host, *command, timeout=seconds + 20))
            except (LabError, ValueError) as exc:
                errors[name] = str(exc)
        return {"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "metrics": metrics, "errors": errors}


def validate(lab: NetLab, policy: Policy) -> list[dict]:
    """Check the running network against the intent. Each check carries its evidence."""
    intent, checks = lab.intent, []

    def add(name: str, ok: bool, evidence: str) -> None:
        checks.append({"check": name, "ok": ok, "evidence": evidence})

    running, want = lab.running_policy(), netmodel.full_policy(intent, policy)
    drift = {p: (want[p], running.get(p)) for p in want if want[p] != running.get(p)}
    add("Running configuration matches intent", not drift, str(drift) if drift else "no drift")

    sessions = lab.sessions()
    down = [f"{s['router']}-{s['peer']} {s['family']} {s['state']}" for s in sessions
            if s["state"] != "Established"]
    expected = 2 * sum(len(p) for p in intent.ports.values())
    add("All BGP sessions are established", not down and len(sessions) == expected,
        ", ".join(down) or f"{len(sessions)} of {expected} established")

    allowed = {x for family in intent.allowed() for x in family}
    for router in intent.routers:
        table = lab.routes(router)
        have = {r["prefix"] for r in table}
        learned = {r["prefix"] for r in table if r["via"] != "local"}
        missing, extra = sorted(allowed - have), sorted(learned - allowed)
        add(f"{router} has every expected prefix and nothing else", not missing and not extra,
            f"missing {missing}, unexpected {extra}" if missing or extra
            else f"{len(allowed)} prefixes")

    for name, (ok, evidence) in lab.follows(policy).items():
        add(f"{name} forwards as the policy implies", ok, evidence)
    for family, ok in lab.reachable().items():
        add(f"Sites reach each other over {family}", ok, "ping succeeded" if ok else "ping failed")
    return checks


def longest_gap(output: str, interval_ms: float, sent: int) -> float:
    """Longest silence in ms beyond the normal interval, from `ping -D` output.

    Uses the timestamps: ping often sends slower than asked, so counting lost probes
    would understate an outage. If replies never resume, the result is a lower bound.
    """
    seen = [(float(t), int(n)) for t, n in
            re.findall(r"\[(\d+\.\d+)\] .*icmp_seq=(\d+) ttl", output)]
    if not seen:
        return sent * interval_ms
    gaps = [(b[0] - a[0]) * 1000 - interval_ms for a, b in pairwise(seen)]
    unanswered = (sent - max(n for _, n in seen)) * interval_ms
    return round(max([0.0, unanswered, *gaps]), 1)
