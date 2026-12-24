"""Intent model of the routing lab: addressing, FRR config generation and validation.

Everything is derived from network-lab/intent.json. Nothing here touches a network.

Policy is a flat map so that it can be diffed, and each entry applied, on its own:
  <router>/local_pref/<neighbor>   integer, preference for routes learned from neighbor
  <router>/prepend/<neighbor>      times to prepend our AS on routes sent to neighbor
  <router>/withdraw/<neighbor>     1 stops advertising anything to neighbor
  <router>/multipath               maximum equal-cost paths, 1 when absent
  <router>/bfd                     1 enables fast failure detection
"""

from __future__ import annotations

import ipaddress as ip
import json
import re
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
Policy = dict[str, int]
DEFAULTS = {"local_pref": 100, "prepend": 0, "withdraw": 0, "multipath": 1, "bfd": 0}
LIMITS = {"local_pref": (0, 1000), "prepend": (0, 5), "withdraw": (0, 1),
          "multipath": (1, 8), "bfd": (0, 1)}


@dataclass(frozen=True)
class Port:
    """One end of a router link."""

    router: str
    peer: str
    name: str
    v4: ip.IPv4Interface
    v6: ip.IPv6Interface
    peer_v4: ip.IPv4Address
    peer_v6: ip.IPv6Address
    mbit: float
    delay_ms: float


class Intent:
    def __init__(self, doc: dict) -> None:
        self.doc = doc
        self.name: str = doc["name"]
        self.routers: dict[str, dict] = doc["routers"]
        self.policy: Policy = dict(doc["policy"])
        self.ports: dict[str, list[Port]] = {r: [] for r in self.routers}
        for link in doc["links"]:
            a, b = sorted(link["ends"], key=lambda r: self.routers[r]["id"])
            low, high = self.routers[a]["id"], self.routers[b]["id"]
            v4 = ip.IPv4Network(f"10.0.{low * 16 + high}.0/30")
            v6 = ip.IPv6Network(f"fd00:0:{low}{high}::/64")
            for me, peer, i, j in ((a, b, 1, 2), (b, a, 2, 1)):
                self.ports[me].append(Port(
                    me, peer, f"to-{peer}",
                    ip.IPv4Interface(f"{v4[i]}/30"), ip.IPv6Interface(f"{v6[i]}/64"),
                    v4[j], v6[j], link["mbit"], link["delay_ms"]))

    @classmethod
    def load(cls) -> Intent:
        return cls(json.loads((ROOT / "network-lab/intent.json").read_text(encoding="utf-8")))

    def loopback(self, router: str) -> tuple[str, str]:
        i = self.routers[router]["id"]
        return f"10.255.0.{i}/32", f"fd00:ff::{i}/128"

    def site(self, router: str) -> tuple[ip.IPv4Network, ip.IPv6Network] | None:
        n = self.routers[router].get("site")
        return (ip.IPv4Network(f"10.{n}.0.0/24"),
                ip.IPv6Network(f"fd00:{n}::/64")) if n else None

    def sites(self) -> dict[str, str]:
        """{router: host} for every router with a host network behind it."""
        return {r: f"h{spec['site']}" for r, spec in self.routers.items() if spec.get("site")}

    def allowed(self) -> tuple[list[str], list[str]]:
        """Every prefix any router may accept, for IPv4 and IPv6."""
        v4, v6 = [], []
        for r in self.routers:
            lo4, lo6 = self.loopback(r)
            v4.append(lo4)
            v6.append(lo6)
            if site := self.site(r):
                v4.append(str(site[0]))
                v6.append(str(site[1]))
        return v4, v6


def get(policy: Policy, path: str) -> int:
    return policy.get(path, DEFAULTS[path.split("/")[1]])


def check_policy(intent: Intent, policy: Policy) -> list[str]:
    """Problems in a policy, before any config is generated from it."""
    problems = []
    for path, value in policy.items():
        parts = path.split("/")
        per_neighbor = len(parts) == 3
        if parts[0] not in intent.routers or len(parts) not in (2, 3) or parts[1] not in DEFAULTS:
            problems.append(f"{path}: unknown setting")
        elif per_neighbor != (parts[1] in ("local_pref", "prepend", "withdraw")):
            problems.append(f"{path}: wrong form for this setting")
        elif per_neighbor and parts[2] not in {p.peer for p in intent.ports[parts[0]]}:
            problems.append(f"{path}: {parts[2]} is not a neighbor of {parts[0]}")
        elif type(value) is not int or not LIMITS[parts[1]][0] <= value <= LIMITS[parts[1]][1]:
            problems.append(f"{path}: {value!r} is outside {LIMITS[parts[1]]}")
    return problems


def render(intent: Intent, router: str, policy: Policy) -> str:
    """FRR configuration for one router."""
    if problems := check_policy(intent, policy):
        raise ValueError("; ".join(problems))
    spec, ports = intent.routers[router], intent.ports[router]
    lo4, lo6 = intent.loopback(router)
    site = intent.site(router)
    multipath, bfd = get(policy, f"{router}/multipath"), get(policy, f"{router}/bfd")
    out = ["frr defaults traditional", f"hostname {router}", "log syslog informational",
           "service integrated-vtysh-config", "!"]

    out += ["interface lo", f" ip address {lo4}", f" ipv6 address {lo6}", "exit", "!"]
    for p in ports:
        out += [f"interface {p.name}", f" ip address {p.v4}", f" ipv6 address {p.v6}",
                "exit", "!"]
    if site:
        out += ["interface to-host", f" ip address {site[0][1]}/24",
                f" ipv6 address {site[1][1]}/64", "exit", "!"]
    if leak := spec.get("leak"):
        out += [f"ip route {leak} Null0", "!"]

    out += ["bgp route-map delay-timer 1", f"router bgp {spec['asn']}",
            f" bgp router-id {lo4.split('/')[0]}", " no bgp default ipv4-unicast",
            " bgp bestpath as-path multipath-relax", " timers bgp 1 3"]
    for p in ports:
        asn = intent.routers[p.peer]["asn"]
        for address in (p.peer_v4, p.peer_v6):
            out += [f" neighbor {address} remote-as {asn}",
                    f" neighbor {address} description {p.peer}",
                    f" neighbor {address} timers connect 1",
                    f" neighbor {address} advertisement-interval 0"]
            if bfd:
                out.append(f" neighbor {address} bfd profile fast")
    for family, i in (("ipv4", 0), ("ipv6", 1)):
        out += [" !", f" address-family {family} unicast", f"  network {(lo4, lo6)[i]}"]
        if site:
            out.append(f"  network {site[i]}")
        if leak and family == "ipv4":
            out.append(f"  network {leak}")
        for p in ports:
            address = (p.peer_v4, p.peer_v6)[i]
            out += [f"  neighbor {address} activate",
                    f"  neighbor {address} soft-reconfiguration inbound",
                    f"  neighbor {address} route-map IN-{p.peer}-{family} in",
                    f"  neighbor {address} route-map OUT-{p.peer} out"]
        out += [f"  maximum-paths {multipath}", " exit-address-family"]
    out += ["exit", "!"]

    v4, v6 = intent.allowed()
    out += [f"ip prefix-list ALLOWED4 seq {5 * n} permit {x}" for n, x in enumerate(v4, 1)]
    out += [f"ipv6 prefix-list ALLOWED6 seq {5 * n} permit {x}" for n, x in enumerate(v6, 1)]
    out.append("!")
    for p in ports:
        for family, match in (("ipv4", "ip address prefix-list ALLOWED4"),
                              ("ipv6", "ipv6 address prefix-list ALLOWED6")):
            out += [f"route-map IN-{p.peer}-{family} permit 10", f" match {match}",
                    f" set local-preference {get(policy, f'{router}/local_pref/{p.peer}')}",
                    "exit", "!"]
        action = "deny" if get(policy, f"{router}/withdraw/{p.peer}") else "permit"
        out.append(f"route-map OUT-{p.peer} {action} 10")
        if n := get(policy, f"{router}/prepend/{p.peer}"):
            out.append(f" set as-path prepend {' '.join([str(spec['asn'])] * n)}")
        out += ["exit", "!"]
    if bfd:
        out += ["bfd", " profile fast", "  detect-multiplier 3", "  receive-interval 100",
                "  transmit-interval 100", " exit", "exit", "!"]
    return "\n".join([*out, "end", ""])


def parse_policy(router: str, config: str) -> Policy:
    """Recover the policy from a router's running configuration.

    This is what makes "what changed" evidence: it reads what the router runs, not what
    an operator believes was deployed.
    """
    policy: Policy = {}
    for m in re.finditer(r"^route-map IN-(\w+)-ipv4 permit 10\n(.*?)^exit", config, re.MULTILINE | re.DOTALL):
        pref = re.search(r"set local-preference (\d+)", m[2])
        policy[f"{router}/local_pref/{m[1]}"] = (
            int(pref[1]) if pref else DEFAULTS["local_pref"])
    for m in re.finditer(r"^route-map OUT-(\w+) (permit|deny) 10\n(.*?)^exit", config, re.MULTILINE | re.DOTALL):
        path = re.search(r"set as-path prepend ([\d ]+)", m[3])
        policy[f"{router}/prepend/{m[1]}"] = len(path[1].split()) if path else 0
        policy[f"{router}/withdraw/{m[1]}"] = int(m[2] == "deny")
    paths = re.search(r"^ +maximum-paths (\d+)", config, re.MULTILINE)
    policy[f"{router}/multipath"] = int(paths[1]) if paths else 1
    policy[f"{router}/bfd"] = int(bool(re.search(r"^ neighbor \S+ bfd", config, re.MULTILINE)))
    return policy


def full_policy(intent: Intent, policy: Policy) -> Policy:
    """`policy` with every default written out, in the form parse_policy returns."""
    out = {}
    for router, ports in intent.ports.items():
        paths = [f"{router}/multipath", f"{router}/bfd"]
        paths += [f"{router}/{k}/{p.peer}" for p in ports
                  for k in ("local_pref", "prepend", "withdraw")]
        out |= {path: get(policy, path) for path in paths}
    return out


def expected_exits(intent: Intent, policy: Policy, router: str) -> tuple[set[str], int]:
    """Neighbors `router` should use for the other site, and how many of them at once.

    Follows BGP's order: highest local preference, then shortest AS path.
    """
    other = next(r for r in intent.sites() if r != router)
    ranked: dict[tuple[int, int], set[str]] = {}
    for p in intent.ports[router]:
        if get(policy, f"{other}/withdraw/{p.peer}") or get(policy, f"{p.peer}/withdraw/{router}"):
            continue
        prepends = (get(policy, f"{other}/prepend/{p.peer}")
                    + get(policy, f"{p.peer}/prepend/{router}"))
        key = (-get(policy, f"{router}/local_pref/{p.peer}"), prepends)
        ranked.setdefault(key, set()).add(p.peer)
    best = ranked[min(ranked)] if ranked else set()
    return best, min(len(best), get(policy, f"{router}/multipath"))


def containerlab_topology(intent: Intent) -> dict:
    """Topology file content. Network mode "none" leaves nodes no path out of the lab."""
    images = intent.doc["images"]
    nodes: dict[str, dict] = {
        r: {"kind": "linux", "image": images["router"], "network-mode": "none",
            "sysctls": {"net.ipv4.ip_forward": 1, "net.ipv6.conf.all.forwarding": 1,
                        "net.ipv6.conf.all.disable_ipv6": 0,
                        # Hash on ports too, so parallel flows can use different paths.
                        "net.ipv4.fib_multipath_hash_policy": 1,
                        "net.ipv6.fib_multipath_hash_policy": 1},
            "binds": [f"{r}/daemons:/etc/frr/daemons", f"{r}/frr.conf:/etc/frr/frr.conf",
                      f"{r}/vtysh.conf:/etc/frr/vtysh.conf"]}
        for r in intent.routers}
    links = [{"endpoints": [f"{a}:to-{b}", f"{b}:to-{a}"]}
             for a, b in (link["ends"] for link in intent.doc["links"])]
    for router, host in intent.sites().items():
        v4, v6 = intent.site(router)
        nodes[host] = {
            "kind": "linux", "image": images["host"], "network-mode": "none",
            "cmd": "sleep infinity", "sysctls": {"net.ipv6.conf.all.disable_ipv6": 0},
            "exec": [f"ip address add {v4[10]}/24 dev eth1",
                     f"ip address add {v6[10]}/64 dev eth1 nodad",
                     f"ip route add default via {v4[1]}",
                     f"ip -6 route add default via {v6[1]}"]}
        links.append({"endpoints": [f"{router}:to-host", f"{host}:eth1"]})
    return {"name": intent.name, "topology": {"nodes": nodes, "links": links}}
